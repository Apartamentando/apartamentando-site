#!/usr/bin/env python3
"""
Submissao de URLs ao protocolo IndexNow (Bing, Yandex, Seznam, Naver etc.).

Uso:
  # Envia so as URLs de paginas HTML/sitemap alteradas/adicionadas/removidas/renomeadas
  # entre dois commits (tipicamente: ultimo commit ja notificado -> commit recem publicado)
  python3 scripts/indexnow_submit.py --mode changed --base <sha_antigo> --head <sha_novo>

  # Envia todas as URLs do sitemap.xml (usado na execucao manual / primeiro envio /
  # recuperacao de uma falha anterior sem precisar saber o range exato de commits)
  python3 scripts/indexnow_submit.py --mode all

  # Teste local sem chamar a API (so mostra o que seria enviado)
  python3 scripts/indexnow_submit.py --mode all --dry-run

Este script NUNCA deve interromper a publicacao do site: qualquer falha de rede,
indisponibilidade do servico IndexNow ou erro HTTP e tratada e reportada, mas por
padrao o script sempre termina com exit code 0 (a flag --strict, usada so em testes
manuais, faz o exit code refletir sucesso/falha).

Para uso em CI, o script tambem escreve uma linha `status=<valor>` no arquivo apontado
por $GITHUB_OUTPUT (quando definido), permitindo que o workflow decida se deve avancar
o marcador de "ultimo commit notificado" (so em status de sucesso) ou deixa-lo parado
para que a proxima execucao (automatica ou manual) tente novamente o mesmo intervalo -
isso e o que torna uma falha recuperavel sem intervencao manual no conteudo do repo.

Valores possiveis de `status`:
  sent                -> IndexNow aceitou a submissao (HTTP 200/202)
  nothing_to_notify    -> nao havia nenhuma URL nova/alterada/removida no intervalo
  key_not_reachable    -> arquivo de validacao ainda nao acessivel publicamente (retry depois)
  http_error           -> IndexNow respondeu com um erro HTTP (400/403/422/429/outro)
  network_error        -> falha de rede ao contatar o IndexNow
  config_error         -> erro ao determinar host/chave/diff (problema de configuracao)

Uma submissao aceita (HTTP 200/202) so significa que o IndexNow recebeu o aviso;
NAO e garantia de que a pagina foi de fato indexada pelos motores de busca.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

REPO_ROOT = Path(__file__).resolve().parent.parent
SITEMAP_PATH = REPO_ROOT / "sitemap.xml"
SITEMAP_REPO_RELATIVE = "sitemap.xml"
CNAME_PATH = REPO_ROOT / "CNAME"
DEFAULT_ENDPOINT = "https://api.indexnow.org/indexnow"

# Caminhos que nunca devem ser tratados como paginas publicas, mesmo que mudem
# junto com HTML no mesmo commit (infra do proprio robo de notificacao, nao paginas
# do site).
IGNORED_PATH_PREFIXES = (
    ".github/",
    "scripts/",
)
IGNORED_FILENAMES = {
    "404.html",
}

# git diff --name-status: A=added C=copied D=deleted M=modified R=renamed
DIFF_FILTER = "ACDMR"

# Aceita um SHA git completo ou abreviado (>=7 chars) ou o literal "HEAD".
# Usado para validar --base/--head antes de repassa-los ao git, em linha com as
# boas praticas de seguranca do GitHub Actions (nunca confiar cegamente em valor
# dinamico vindo de fora, mesmo que aqui o subprocess ja use argv - nao shell -
# entao nao ha risco de injecao de shell, so de referencias ambiguas/invalidas).
REV_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def validate_rev(value: str, label: str) -> str:
    if value == "HEAD":
        return value
    if not REV_RE.match(value):
        raise ValueError(f"{label} nao parece um SHA git valido: {value!r}")
    return value


def log(msg: str) -> None:
    print(f"[indexnow] {msg}", flush=True)


def write_github_output(status: str) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    try:
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.write(f"status={status}\n")
    except OSError as exc:  # noqa: BLE001 - nunca deve derrubar o script por isso
        log(f"Aviso: nao foi possivel escrever em GITHUB_OUTPUT: {exc}")


def finish(status: str, strict: bool, hard_error: bool) -> int:
    write_github_output(status)
    if hard_error:
        log(f"::warning::IndexNow - status final = {status}")
    return (1 if (strict and hard_error) else 0)


def read_host() -> str:
    if CNAME_PATH.exists():
        host = CNAME_PATH.read_text(encoding="utf-8").strip()
        if host:
            return host
    urls = parse_sitemap_text(SITEMAP_PATH.read_text(encoding="utf-8")) if SITEMAP_PATH.exists() else []
    if urls:
        return urlparse(urls[0]).netloc
    raise RuntimeError("Nao foi possivel determinar o host (CNAME ausente e sitemap vazio/ausente).")


def discover_key(explicit_key: str | None) -> tuple[str, Path]:
    """Retorna (chave, caminho_do_arquivo). Prioriza --key; senao procura na raiz
    um arquivo <chave>.txt cujo nome bate com o padrao aceito pelo IndexNow
    (8 a 128 caracteres hex/letras/digitos). O valor da chave nunca e logado."""
    key_pattern = re.compile(r"^[a-zA-Z0-9-]{8,128}$")
    if explicit_key:
        if not key_pattern.match(explicit_key):
            raise ValueError("Chave informada nao bate com o formato aceito pelo IndexNow.")
        path = REPO_ROOT / f"{explicit_key}.txt"
        if not path.exists():
            raise FileNotFoundError(f"Arquivo de validacao {path.name} nao encontrado na raiz do site.")
        return explicit_key, path

    candidates = []
    for p in REPO_ROOT.glob("*.txt"):
        stem = p.stem
        if key_pattern.match(stem) and len(stem) >= 32:
            candidates.append(p)
    if not candidates:
        raise FileNotFoundError("Nenhum arquivo de validacao <chave>.txt encontrado na raiz do site.")
    if len(candidates) > 1:
        raise RuntimeError(
            "Mais de um arquivo de chave IndexNow encontrado na raiz: "
            f"{[p.name for p in candidates]}. Remova a chave antiga antes de prosseguir."
        )
    path = candidates[0]
    content = path.read_text(encoding="utf-8").strip()
    if content != path.stem:
        raise ValueError(f"O conteudo de {path.name} nao corresponde ao nome do arquivo (chave invalida).")
    return path.stem, path


def parse_sitemap_text(xml_text: str, *, strict: bool = False) -> list[str]:
    """Faz o parse de um sitemap.xml. Por padrao (strict=False, usado para o
    sitemap HISTORICO de um commit base) um XML ausente/invalido so resulta em
    lista vazia - aceitavel, pois so estamos comparando um estado passado.
    Com strict=True (usado para o sitemap ATUAL, que decide o que de fato sera
    enviado em modo 'all') um XML malformado levanta excecao em vez de ser
    silenciosamente tratado como 'sitemap vazio' - isso evita que um sitemap
    corrompido resulte em 'nothing_to_notify' e avance o marcador escondendo o
    problema."""
    if not xml_text or not xml_text.strip():
        if strict:
            raise ValueError("sitemap.xml esta vazio.")
        return []
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        if strict:
            raise ValueError(f"sitemap.xml malformado: {exc}") from exc
        return []
    return [
        loc.text.strip()
        for loc in root.findall("sm:url/sm:loc", ns)
        if loc.text and loc.text.strip()
    ]


def read_sitemap_urls(*, strict: bool = False) -> list[str]:
    if not SITEMAP_PATH.exists():
        if strict:
            raise FileNotFoundError("sitemap.xml nao encontrado na raiz do site.")
        return []
    return parse_sitemap_text(SITEMAP_PATH.read_text(encoding="utf-8"), strict=strict)


def git_show(ref: str, repo_path: str) -> str | None:
    """Retorna o conteudo de repo_path em ref, ou None se o arquivo nao existir
    nesse ref (ex.: sitemap.xml ainda nao existia naquele commit) ou o ref for
    invalido."""
    try:
        result = subprocess.run(
            ["git", "show", f"{ref}:{repo_path}"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def only_host_urls(urls: list[str] | set[str], host: str) -> set[str]:
    return {u for u in urls if urlparse(u).netloc == host}


def path_to_url(host: str, repo_relative_path: str) -> str | None:
    """Converte um caminho de arquivo do repositorio (ex.: minha-casa-minha-vida/subsidio/index.html)
    na URL canonica publicada (ex.: https://host/minha-casa-minha-vida/subsidio/)."""
    p = Path(repo_relative_path)

    if p.name in IGNORED_FILENAMES:
        return None
    if any(repo_relative_path.startswith(prefix) for prefix in IGNORED_PATH_PREFIXES):
        return None
    if p.suffix != ".html":
        return None

    if p.name == "index.html":
        url_path = "/" if str(p.parent) == "." else f"/{p.parent.as_posix()}/"
    else:
        url_path = f"/{p.as_posix()}"

    return f"https://{host}{url_path}"


def changed_urls_from_files(host: str, base: str, head: str) -> set[str]:
    """URLs derivadas de arquivos HTML adicionados/copiados/removidos/modificados/
    renomeados entre base e head. Para remocoes e renomeacoes, inclui tanto a URL
    antiga (para o motor de busca descobrir o 404/redirecionamento) quanto a nova
    quando aplicavel."""
    try:
        diff = subprocess.run(
            ["git", "diff", "--name-status", "-M", f"--diff-filter={DIFF_FILTER}", f"{base}..{head}"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"git diff falhou: {exc.stderr}") from exc

    urls: set[str] = set()
    for line in diff.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0]
        if status.startswith("R") or status.startswith("C"):
            # R100\told_path\tnew_path  (ou C100\tsrc\tdest)
            if len(parts) >= 3:
                old_path, new_path = parts[1], parts[2]
                for p in (old_path, new_path):
                    u = path_to_url(host, p)
                    if u:
                        urls.add(u)
        else:
            # A / D / M -> status\tpath
            if len(parts) >= 2:
                u = path_to_url(host, parts[1])
                if u:
                    urls.add(u)
    return urls


def sitemap_added_removed(host: str, base: str, current_urls: set[str]) -> tuple[set[str], set[str]]:
    """Compara o sitemap.xml no commit base com o sitemap.xml ATUAL (ja lido e
    validado uma unica vez em main(), com validacao estrita - ver current_urls),
    para pegar URLs que entraram ou sairam do sitemap mesmo sem alteracao direta
    no HTML correspondente (ex.: pagina so removida da lista, ou adicionada
    apontando para algo gerado por outro processo).

    O sitemap BASE (historico) e lido de forma tolerante (strict=False): um
    commit antigo pode nao ter sitemap.xml, ou pode ter um formato diferente -
    isso nao deve impedir a comparacao, so resulta em "nenhuma URL antiga para
    comparar" nesse ponto. Ja o sitemap ATUAL e sempre o que main() validou com
    strict=True antes de chamar qualquer coisa - nunca e relido aqui, para que a
    mesma validacao estrita valha tanto no modo 'all' quanto no modo 'changed'."""
    old_text = git_show(base, SITEMAP_REPO_RELATIVE)
    old_urls = only_host_urls(parse_sitemap_text(old_text) if old_text else [], host)
    new_urls = only_host_urls(current_urls, host)
    added = new_urls - old_urls
    removed = old_urls - new_urls
    return added, removed


def changed_urls(host: str, base: str, head: str, current_urls: set[str]) -> list[str]:
    urls: set[str] = set()
    urls |= changed_urls_from_files(host, base, head)
    added, removed = sitemap_added_removed(host, base, current_urls)
    urls |= added
    urls |= removed
    return sorted(only_host_urls(urls, host))


def verify_key_reachable(key_location: str, expected_key: str, timeout: int = 10) -> bool:
    try:
        with urllib.request.urlopen(key_location, timeout=timeout) as resp:
            if resp.status != 200:
                log(f"Arquivo de validacao respondeu HTTP {resp.status} em {key_location}.")
                return False
            body = resp.read().decode("utf-8", errors="replace").strip()
            if body != expected_key:
                log("Arquivo de validacao acessivel, mas o conteudo nao bate com a chave esperada.")
                return False
            return True
    except Exception as exc:  # noqa: BLE001 - qualquer falha de rede/HTTP aqui so vira log
        log(f"Nao foi possivel verificar o arquivo de validacao ({key_location}): {exc}")
        return False


def submit(endpoint: str, host: str, key: str, key_location: str, urls: list[str], timeout: int = 15):
    payload = json.dumps(
        {"host": host, "key": key, "keyLocation": key_location, "urlList": urls}
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001 - erro de rede: tratado, nunca derruba o deploy
        return None, str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["changed", "all"], default="changed")
    parser.add_argument("--base", help="SHA/ref antigo (obrigatorio no modo 'changed')")
    parser.add_argument("--head", default="HEAD", help="SHA/ref novo (default: HEAD)")
    parser.add_argument("--key", help="Forca uma chave especifica (default: autodetecta <chave>.txt na raiz)")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--dry-run", action="store_true", help="Mostra o que seria enviado, sem chamar a API")
    parser.add_argument("--skip-verify", action="store_true", help="Pula a checagem publica do arquivo de chave (uso em teste local sem deploy)")
    parser.add_argument("--strict", action="store_true", help="Reflete sucesso/falha no exit code (uso em testes/recuperacao manual)")
    args = parser.parse_args()

    try:
        args.head = validate_rev(args.head, "--head")
        if args.base:
            args.base = validate_rev(args.base, "--base")
        host = read_host()
        key, key_path = discover_key(args.key)
        # Validacao ESTRITA do sitemap atual, feita uma unica vez aqui - vale
        # igualmente para os modos 'all' e 'changed'. Um sitemap.xml ausente ou
        # malformado nunca mais deve ser tratado silenciosamente como "sitemap
        # vazio" (o que poderia produzir um falso "nothing_to_notify" e avancar
        # o marcador escondendo o problema) em NENHUM dos dois modos.
        current_sitemap_urls = set(only_host_urls(read_sitemap_urls(strict=True), host))
    except Exception as exc:  # noqa: BLE001
        log(f"ERRO de configuracao: {exc}")
        return finish("config_error", args.strict, hard_error=True)

    key_location = f"https://{host}/{key_path.name}"

    if args.mode == "all":
        urls_set = set(current_sitemap_urls)
        if args.base:
            # Mesmo em envio completo, se ha um commit base conhecido (marcador
            # anterior ou valor informado manualmente), tambem calculamos o que
            # foi removido/renomeado desde entao - senao um reenvio completo
            # (que so reflete o sitemap ATUAL) perderia para sempre o aviso de
            # URLs excluidas que ainda nao tinham sido notificadas.
            try:
                urls_set |= set(changed_urls(host, args.base, args.head, current_sitemap_urls))
            except Exception as exc:  # noqa: BLE001
                log(f"ERRO ao calcular URLs removidas/renomeadas desde {args.base}: {exc}")
                return finish("config_error", args.strict, hard_error=True)
        urls = sorted(urls_set)
    else:
        if not args.base:
            log("ERRO: --base e obrigatorio no modo 'changed'.")
            return finish("config_error", args.strict, hard_error=True)
        try:
            urls = changed_urls(host, args.base, args.head, current_sitemap_urls)
        except Exception as exc:  # noqa: BLE001
            log(f"ERRO ao calcular URLs alteradas: {exc}")
            return finish("config_error", args.strict, hard_error=True)

    log(f"Host: {host}")
    log(f"Chave: (oculta) arquivo={key_path.name}")
    log(f"Modo: {args.mode}")

    if not urls:
        log("Nenhuma URL para notificar nesse intervalo.")
        return finish("nothing_to_notify", args.strict, hard_error=False)

    log(f"URLs a notificar ({len(urls)}):")
    for u in urls:
        log(f"  - {u}")

    if args.dry_run:
        log("Dry-run: nenhuma chamada HTTP foi feita.")
        return finish("sent", args.strict, hard_error=False)

    if not args.skip_verify:
        if not verify_key_reachable(key_location, key):
            log(
                "Arquivo de validacao nao esta acessivel publicamente ainda "
                "(pode ser por causa do delay do GitHub Pages). "
                "Envio ao IndexNow cancelado nesta execucao, sem falhar o deploy; "
                "sera retentado na proxima execucao (automatica ou manual)."
            )
            return finish("key_not_reachable", args.strict, hard_error=True)

    status, body = submit(args.endpoint, host, key, key_location, urls)
    if status is None:
        log(f"Falha de rede ao contatar o IndexNow (servico pode estar indisponivel): {body}")
        log("Isso NAO interrompe a publicacao do site; sera retentado na proxima execucao.")
        return finish("network_error", args.strict, hard_error=True)

    if status in (200, 202):
        log(f"IndexNow aceitou a submissao (HTTP {status}). Isso nao garante indexacao imediata.")
        return finish("sent", args.strict, hard_error=False)

    log(f"HTTP {status} inesperado/erro. Resposta: {body}")
    log("Isso NAO interrompe a publicacao do site; sera retentado na proxima execucao.")
    return finish("http_error", args.strict, hard_error=True)


if __name__ == "__main__":
    sys.exit(main())
