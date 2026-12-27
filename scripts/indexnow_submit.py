#!/usr/bin/env python3
"""
Submissao de URLs ao protocolo IndexNow (Bing, Yandex, Seznam, Naver etc.).

Uso:
  # Envia so as URLs de paginas HTML alteradas/adicionadas/removidas entre dois commits
  python3 scripts/indexnow_submit.py --mode changed --base <sha_antigo> --head <sha_novo>

  # Envia todas as URLs do sitemap.xml (usado na execucao manual / primeiro envio)
  python3 scripts/indexnow_submit.py --mode all

  # Teste local sem chamar a API (so mostra o que seria enviado)
  python3 scripts/indexnow_submit.py --mode all --dry-run

Este script NUNCA deve interromper a publicacao do site: qualquer falha de rede,
indisponibilidade do servico IndexNow ou erro HTTP e tratada e reportada, mas o
script sempre termina com exit code 0 (a menos que --strict seja usado, o que so
faz sentido em testes manuais).

Uma submissao aceita (HTTP 200/202) so significa que o IndexNow recebeu o aviso;
NAO e garantia de que a pagina foi de fato indexada pelos motores de busca.
"""
from __future__ import annotations

import argparse
import json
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
CNAME_PATH = REPO_ROOT / "CNAME"
DEFAULT_ENDPOINT = "https://api.indexnow.org/indexnow"

# Caminhos que nunca devem ser tratados como paginas publicas, mesmo que mudem
# junto com HTML no mesmo commit.
IGNORED_PATH_PREFIXES = (
    ".github/",
    "scripts/",
)
IGNORED_FILENAMES = {
    "404.html",
}


def log(msg: str) -> None:
    print(f"[indexnow] {msg}", flush=True)


def read_host() -> str:
    if CNAME_PATH.exists():
        host = CNAME_PATH.read_text(encoding="utf-8").strip()
        if host:
            return host
    # fallback: deriva do primeiro <loc> do sitemap
    urls = read_sitemap_urls()
    if urls:
        return urlparse(urls[0]).netloc
    raise RuntimeError("Nao foi possivel determinar o host (CNAME ausente e sitemap vazio).")


def discover_key(explicit_key: str | None) -> tuple[str, Path]:
    """Retorna (chave, caminho_do_arquivo). Prioriza --key/env; senao procura
    na raiz um arquivo <chave>.txt cujo nome bate com o padrao aceito pelo
    IndexNow (8 a 128 caracteres hex/letras/digitos)."""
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
        raise FileNotFoundError(
            "Nenhum arquivo de validacao <chave>.txt encontrado na raiz do site."
        )
    if len(candidates) > 1:
        raise RuntimeError(
            "Mais de um arquivo de chave IndexNow encontrado na raiz: "
            f"{[p.name for p in candidates]}. Remova a chave antiga antes de prosseguir."
        )
    path = candidates[0]
    content = path.read_text(encoding="utf-8").strip()
    if content != path.stem:
        raise ValueError(
            f"O conteudo de {path.name} nao corresponde ao nome do arquivo (chave invalida)."
        )
    return path.stem, path


def read_sitemap_urls() -> list[str]:
    if not SITEMAP_PATH.exists():
        return []
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    tree = ElementTree.parse(SITEMAP_PATH)
    return [
        loc.text.strip()
        for loc in tree.getroot().findall("sm:url/sm:loc", ns)
        if loc.text and loc.text.strip()
    ]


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
        if str(p.parent) == ".":
            url_path = "/"
        else:
            url_path = f"/{p.parent.as_posix()}/"
    else:
        url_path = f"/{p.as_posix()}"

    return f"https://{host}{url_path}"


def changed_urls(host: str, base: str, head: str) -> list[str]:
    try:
        diff = subprocess.run(
            ["git", "diff", "--name-status", "--diff-filter=ACMR", f"{base}..{head}"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"git diff falhou: {exc.stderr}") from exc

    urls: list[str] = []
    seen: set[str] = set()
    for line in diff.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status, file_path = parts[0], parts[-1]
        if status.startswith("D"):
            # arquivo removido: ainda vale avisar o IndexNow para recrawl
            # (o path original ja veio em file_path quando diff-filter inclui D,
            # mas aqui filtramos D do diff-filter acima; mantido por clareza)
            continue
        url = path_to_url(host, file_path)
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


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
        {
            "host": host,
            "key": key,
            "keyLocation": key_location,
            "urlList": urls,
        }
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
    parser.add_argument("--strict", action="store_true", help="Retorna exit code != 0 em caso de erro (uso apenas em testes manuais)")
    args = parser.parse_args()

    try:
        host = read_host()
        key, key_path = discover_key(args.key)
    except Exception as exc:  # noqa: BLE001
        log(f"ERRO de configuracao: {exc}")
        return 1 if args.strict else 0

    key_location = f"https://{host}/{key_path.name}"

    if args.mode == "all":
        urls = read_sitemap_urls()
    else:
        if not args.base:
            log("ERRO: --base e obrigatorio no modo 'changed'.")
            return 1 if args.strict else 0
        try:
            urls = changed_urls(host, args.base, args.head)
        except Exception as exc:  # noqa: BLE001
            log(f"ERRO ao calcular URLs alteradas: {exc}")
            return 1 if args.strict else 0

    if not urls:
        log("Nenhuma URL para notificar. Encerrando sem chamar o IndexNow.")
        return 0

    log(f"Host: {host}")
    log(f"Chave: {key} (arquivo: {key_path.name})")
    log(f"Modo: {args.mode}")
    log(f"URLs a notificar ({len(urls)}):")
    for u in urls:
        log(f"  - {u}")

    if args.dry_run:
        log("Dry-run: nenhuma chamada HTTP foi feita.")
        return 0

    if not args.skip_verify:
        if not verify_key_reachable(key_location, key):
            log(
                "Arquivo de validacao nao esta acessivel publicamente ainda "
                "(pode ser por causa do delay do GitHub Pages). "
                "Envio ao IndexNow cancelado nesta execucao, sem falhar o deploy."
            )
            return 1 if args.strict else 0

    status, body = submit(args.endpoint, host, key, key_location, urls)
    if status is None:
        log(f"Falha de rede ao contatar o IndexNow (servico pode estar indisponivel): {body}")
        log("Isso NAO interrompe a publicacao do site.")
        return 1 if args.strict else 0

    if status in (200, 202):
        log(f"IndexNow aceitou a submissao (HTTP {status}). Isso nao garante indexacao imediata.")
    elif status == 400:
        log(f"HTTP 400 - payload invalido. Resposta: {body}")
        return 1 if args.strict else 0
    elif status == 403:
        log(f"HTTP 403 - chave invalida ou arquivo de validacao incorreto. Resposta: {body}")
        return 1 if args.strict else 0
    elif status == 422:
        log(f"HTTP 422 - URL(s) nao pertencem ao host declarado. Resposta: {body}")
        return 1 if args.strict else 0
    elif status == 429:
        log("HTTP 429 - limite de requisicoes atingido. Tentar novamente mais tarde.")
        return 1 if args.strict else 0
    else:
        log(f"HTTP {status} inesperado. Resposta: {body}")
        return 1 if args.strict else 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
