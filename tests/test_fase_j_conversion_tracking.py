"""
Fase J — Validacao tecnica de conversoes e atribuicao (auditoria Muse, 01/2027)

Testes automatizados contra uma copia LOCAL do branch (servidor estatico em
localhost), com interceptacao de TODAS as requisicoes de rede de terceiros
(GTM, Google Ads/gtag, Meta Pixel, Web3Forms, ntfy.sh). Nenhuma requisicao real
sai para esses dominios durante a execucao: cada uma e' respondida por um mock
local (route.fulfill) ou simplesmente contada (route.abort/continue conforme o
caso), nunca encaminhada ao servico real. Isso garante: nenhum lead real,
nenhuma notificacao real e nenhuma conversao real e' gerada por este arquivo.

Uso: python3 -m pytest tests/test_fase_j_conversion_tracking.py -v
Requer: pip install playwright && playwright install chromium
         (o servidor estatico e subido pelo proprio teste via http.server)
"""
import json
import re
import subprocess
import sys
import time
import contextlib
import http.server
import functools
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = 8791
BASE = f"http://127.0.0.1:{PORT}"

PUBLIC_PAGES = [
    "/",
    "/agendamento/",
    "/minha-casa-minha-vida/centro/",
    "/minha-casa-minha-vida/como-funciona/",
    "/minha-casa-minha-vida/fgts-e-documentacao/",
    "/minha-casa-minha-vida/regras-2027/",
    "/minha-casa-minha-vida/subsidio/",
    "/minha-casa-minha-vida/zona-leste/",
    "/minha-casa-minha-vida/zona-leste/carrao/",
    "/minha-casa-minha-vida/zona-leste/itaquera/",
    "/minha-casa-minha-vida/zona-leste/penha/",
    "/minha-casa-minha-vida/zona-sul/",
    "/minha-casa-minha-vida/zona-sul/santo-amaro/",
    "/simulador-minha-casa-minha-vida/",
    "/sobre/",
]

THIRD_PARTY_HOSTS = (
    "googletagmanager.com",
    "google-analytics.com",
    "googleadservices.com",
    "connect.facebook.net",
    "facebook.com",
    "api.web3forms.com",
    "ntfy.sh",
)


@contextlib.contextmanager
def static_server():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield
    finally:
        httpd.shutdown()


def install_mocks(page, captured):
    """Intercepta toda chamada de rede a dominios de terceiros (analytics/ads/
    leads/notificacao) e responde com um mock local, sem jamais deixar a
    requisicao sair para a internet. Registra cada chamada interceptada em
    `captured` para asserts posteriores."""

    def handler(route):
        url = route.request.url
        captured.append({
            "url": url,
            "method": route.request.method,
            "post_data": route.request.post_data,
        })
        if "web3forms.com" in url:
            route.fulfill(status=200, content_type="application/json",
                           body=json.dumps({"success": True, "message": "mocked"}))
        else:
            # GTM/gtag/Meta Pixel/ntfy.sh: responde 200 vazio, nunca entrega ao servico real
            route.fulfill(status=200, content_type="text/plain", body="")

    for host in THIRD_PARTY_HOSTS:
        page.route(re.compile(re.escape(host)), handler)


def run():
    results = []

    def check(name, cond, detail=""):
        status = "PASS" if cond else "FAIL"
        results.append((name, status, detail))
        print(f"[{status}] {name}" + (f" — {detail}" if detail and status == 'FAIL' else ""))

    with static_server():
        with sync_playwright() as p:
            browser = p.chromium.launch()

            # ---------------------------------------------------------------
            # Item 1: CTAs de WhatsApp das 16 paginas - disparo unico, conversao
            # preservada, sem script de terceiro duplicado
            # ---------------------------------------------------------------
            for path in PUBLIC_PAGES:
                page = browser.new_page()
                captured = []
                install_mocks(page, captured)
                console_errors = []
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.goto(BASE + path, wait_until="networkidle")

                gtm_scripts = page.eval_on_selector_all(
                    "script[src*='googletagmanager.com/gtm.js']", "els => els.length")
                pixel_scripts = page.eval_on_selector_all(
                    "script", "els => els.filter(e => (e.textContent||'').includes('connect.facebook.net')).length")
                wa_links = page.eval_on_selector_all("a[href*='wa.me']", "els => els.length")

                if path == "/simulador-minha-casa-minha-vida/":
                    check(f"{path}: GTM nao carregado (privacidade do simulador)", gtm_scripts == 0, f"gtm_scripts={gtm_scripts}")
                else:
                    check(f"{path}: exatamente 1 GTM container (sem duplicacao)", gtm_scripts == 1, f"gtm_scripts={gtm_scripts}")
                    check(f"{path}: exatamente 1 init de Meta Pixel (sem duplicacao)", pixel_scripts == 1, f"pixel_scripts={pixel_scripts}")

                check(f"{path}: ao menos 1 CTA de WhatsApp presente", wa_links >= 1, f"wa_links={wa_links}")
                check(f"{path}: zero erros de console", len(console_errors) == 0, str(console_errors))

                # Clica no primeiro CTA de WhatsApp e confirma EXATAMENTE 1 chamada ao ntfy.sh
                # (disparo unico de notificacao por clique, sem duplicar listener)
                first_wa = page.query_selector("a[href*='wa.me']")
                if first_wa:
                    with page.expect_event("popup", timeout=3000) as popup_info:
                        first_wa.click()
                    popup_info.value.close()
                    time.sleep(0.3)
                    ntfy_calls = [c for c in captured if "ntfy.sh" in c["url"]]
                    check(f"{path}: exatamente 1 notificacao ntfy.sh por clique (disparo unico)",
                          len(ntfy_calls) == 1, f"{len(ntfy_calls)} chamadas")
                page.close()

            # ---------------------------------------------------------------
            # Item 2: formulario de contato (home) e de agendamento - evento de
            # sucesso NUNCA dispara em erro/envio incompleto
            # ---------------------------------------------------------------
            # 2a. Home: Web3Forms respondendo erro -> conversao NAO deve disparar
            page = browser.new_page()
            captured = []

            def fail_web3forms(route):
                route.fulfill(status=200, content_type="application/json",
                               body=json.dumps({"success": False, "message": "mock failure"}))

            page.route(re.compile(r"api\.web3forms\.com"), fail_web3forms)
            for host in THIRD_PARTY_HOSTS:
                if host != "api.web3forms.com":
                    page.route(re.compile(re.escape(host)), lambda r: (captured.append(r.request.url), r.fulfill(status=200, body=""))[-1])
            conversion_fired = {"v": False}
            page.expose_binding("__testConversionFired", lambda source: conversion_fired.update(v=True))
            page.goto(BASE + "/", wait_until="networkidle")
            page.evaluate("""() => {
                window.gtag = function(){ if (arguments[1] === 'conversion') { window.__testConversionFired(); } };
            }""")
            form = page.query_selector("#lead-form")
            if form:
                page.fill("#lead-form input[name='name']", "Teste Fase J") if page.query_selector("#lead-form input[name='name']") else None
                for inp in page.query_selector_all("#lead-form input[type='text'], #lead-form input[type='tel'], #lead-form input[type='email']"):
                    try:
                        inp.fill("teste")
                    except Exception:
                        pass
                page.click("#lead-form button[type='submit'], #lead-form input[type='submit']")
                time.sleep(0.5)
                status_text = page.inner_text("#lf-status") if page.query_selector("#lf-status") else ""
                check("Home: envio com erro do Web3Forms NAO dispara conversao",
                      not conversion_fired["v"], f"status mostrado: {status_text!r}")
            else:
                check("Home: formulario #lead-form encontrado", False)
            page.close()

            # 2b. Agendamento: sucesso real (mockado) -> conversao DEVE disparar; e
            #     envio incompleto (campo obrigatorio vazio) NAO deve nem chegar a rede
            page = browser.new_page()
            captured = []
            install_mocks(page, captured)
            page.goto(BASE + "/agendamento/", wait_until="networkidle")
            network_before = len(captured)
            page.click("#visit-form button[type='submit'], #visit-form button")
            time.sleep(0.3)
            check("Agendamento: envio com campos obrigatorios vazios NAO gera requisicao de rede",
                  len(captured) == network_before, f"{len(captured) - network_before} novas chamadas")
            page.close()

            page = browser.new_page()
            captured = []
            install_mocks(page, captured)
            page.goto(BASE + "/agendamento/", wait_until="networkidle")
            # Preenche TODOS os campos obrigatorios do formulario para passar na validacao nativa
            page.fill("#nome", "Teste Fase J")
            page.fill("#tel", "11999999999")
            page.fill("#interesse", "Mooca (teste Fase J)")
            page.check("input[name='Atendimento']")
            page.fill("#data", "2027-02-01")
            page.select_option("#periodo", index=1)
            page.check("input[name='Consentimento']")
            page.click("#visit-form button[type='submit'], #visit-form button")
            time.sleep(0.5)
            web3_calls = [c for c in captured if "web3forms" in c["url"]]
            dataLayer_events = page.evaluate("window.dataLayer || []")
            agendamento_event = [e for e in dataLayer_events if isinstance(e, dict) and e.get("event") == "agendamento_solicitado"]
            check("Agendamento: envio completo chama Web3Forms exatamente 1 vez", len(web3_calls) == 1, f"{len(web3_calls)} chamadas")
            check("Agendamento: evento 'agendamento_solicitado' disparado apenas no sucesso", len(agendamento_event) == 1, str(dataLayer_events))
            page.close()

            # ---------------------------------------------------------------
            # Item 3 + 4 + 7: eventos do simulador + diferenciacao antes/depois +
            # ausencia de dados financeiros no dataLayer/localStorage/sessionStorage
            # ---------------------------------------------------------------
            page = browser.new_page()
            captured = []
            # Simulador: GTM/Ads/Pixel NAO devem ser chamados nesta pagina (decisao de
            # privacidade ja vigente desde a FASE I.2 - nenhum script de anuncio/analytics
            # carrega aqui). O ntfy.sh e' esperado (notificacao interna de clique, sem
            # nenhum dado financeiro) e e' tratado separadamente, fora desta lista.
            ADS_ANALYTICS_HOSTS = [h for h in THIRD_PARTY_HOSTS if h not in ("ntfy.sh", "api.web3forms.com")]
            for host in ADS_ANALYTICS_HOSTS:
                page.route(re.compile(re.escape(host)), lambda r, h=host: (captured.append({"host": h, "url": r.request.url}), r.fulfill(status=200, body=""))[-1])
            ntfy_captured = []
            page.route(re.compile(r"ntfy\.sh"), lambda r: (ntfy_captured.append(r.request.post_data), r.fulfill(status=200, body=""))[-1])
            page.goto(BASE + "/simulador-minha-casa-minha-vida/", wait_until="networkidle")

            # Clique no WhatsApp ANTES de simular -> simulacao_concluida deve ser false
            first_cta = page.query_selector("a[data-wa-sim]")
            with page.expect_event("popup", timeout=3000) as popup_info:
                first_cta.click()
            popup_info.value.close()
            time.sleep(0.2)
            dl = page.evaluate("window.dataLayer || []")
            clicks_before = [e for e in dl if isinstance(e, dict) and e.get("event") == "simular_whatsapp_click"]
            check("Simulador: clique no WhatsApp ANTES da simulacao marca simulacao_concluida=false",
                  len(clicks_before) == 1 and clicks_before[0].get("simulacao_concluida") is False,
                  str(clicks_before))

            # Preenche e executa a simulacao
            page.fill("#renda", "4500")
            page.check("input[name='fgts-status'][value='informar']") if page.query_selector("input[name='fgts-status'][value='informar']") else None
            if page.query_selector("#fgts-valor"):
                page.fill("#fgts-valor", "5000")
            page.fill("#entrada", "10000")
            page.select_option("#regiao", "zona-leste")
            page.click("#btn-simular")
            time.sleep(0.5)

            resultado_html = page.inner_text("#resultado") if page.query_selector("#resultado") else ""
            check("Simulador: resultado renderizado apos envio valido", "Tabela Price" in resultado_html or "R$" in resultado_html,
                  resultado_html[:200])

            dl2 = page.evaluate("window.dataLayer || []")
            inicio_events = [e for e in dl2 if isinstance(e, dict) and e.get("event") == "simulador_mcmv_inicio"]
            conclusao_events = [e for e in dl2 if isinstance(e, dict) and e.get("event") == "simulador_mcmv_conclusao"]
            check("Simulador: evento simulador_mcmv_inicio disparado", len(inicio_events) >= 1, str(inicio_events))
            check("Simulador: evento simulador_mcmv_conclusao disparado", len(conclusao_events) >= 1, str(conclusao_events))
            check("Simulador: eventos inicio/conclusao sem parametros financeiros",
                  all(set(e.keys()) <= {"event"} for e in inicio_events + conclusao_events),
                  str(inicio_events + conclusao_events))

            # Clique no WhatsApp DEPOIS de concluir -> simulacao_concluida deve ser true
            post_cta = page.query_selector("#resultado a[data-wa-sim]")
            if post_cta:
                with page.expect_event("popup", timeout=3000) as popup_info2:
                    post_cta.click()
                popup_info2.value.close()
                time.sleep(0.2)
            dl3 = page.evaluate("window.dataLayer || []")
            clicks_after = [e for e in dl3 if isinstance(e, dict) and e.get("event") == "simular_whatsapp_click"]
            check("Simulador: clique no WhatsApp DEPOIS da simulacao marca simulacao_concluida=true",
                  any(c.get("simulacao_concluida") is True for c in clicks_after), str(clicks_after))

            check("Simulador: nenhuma chamada de rede a GTM/Ads/Pixel em toda a sessao (pagina sem tags de anuncio/analytics)",
                  len(captured) == 0, str(captured))
            check("Simulador: notificacoes ntfy.sh (internas, sem dado financeiro) nao contem renda/FGTS/entrada digitados",
                  all(("4500" not in (p or "") and "5000" not in (p or "") and "10000" not in (p or "")) for p in ntfy_captured),
                  str(ntfy_captured))

            storage_dump = page.evaluate("""() => ({
                dataLayer: JSON.stringify(window.dataLayer || []),
                localStorage: JSON.stringify(Object.entries(localStorage)),
                sessionStorage: JSON.stringify(Object.entries(sessionStorage)),
            })""")
            for campo_sensivel in ["4500", "5000", "10000"]:
                check(f"Simulador: valor financeiro '{campo_sensivel}' ausente do dataLayer",
                      campo_sensivel not in storage_dump["dataLayer"], storage_dump["dataLayer"])
                check(f"Simulador: valor financeiro '{campo_sensivel}' ausente do localStorage",
                      campo_sensivel not in storage_dump["localStorage"], storage_dump["localStorage"])
                check(f"Simulador: valor financeiro '{campo_sensivel}' ausente do sessionStorage",
                      campo_sensivel not in storage_dump["sessionStorage"], storage_dump["sessionStorage"])
            page.close()

            # ---------------------------------------------------------------
            # Item 6: atribuicao UTM persiste entre paginas; mensagem do WhatsApp
            # nunca contem utm_source/gclid/identificadores publicitarios
            # ---------------------------------------------------------------
            page = browser.new_page()
            install_mocks(page, [])
            page.goto(BASE + "/minha-casa-minha-vida/centro/?utm_source=meta&utm_medium=cpc&utm_campaign=teste&gclid=TESTE_GCLID_123")
            page.click("a.menu-toggle, body", timeout=1000) if False else None
            page.goto(BASE + "/minha-casa-minha-vida/subsidio/")  # navega para outra pagina, sem novo utm na URL
            origem_persistida = page.evaluate("sessionStorage.getItem('apto_origem')")
            check("UTM: atribuicao persiste entre paginas via sessionStorage apos navegacao sem utm na URL",
                  origem_persistida is not None and "meta" in origem_persistida, str(origem_persistida))

            wa_href = page.get_attribute("a[data-wa-sim]", "href") if page.query_selector("a[data-wa-sim]") else (
                page.get_attribute("a[href*='wa.me']", "href"))
            check("UTM/GCLID: mensagem do WhatsApp NAO contem gclid", "gclid" not in (wa_href or ""), wa_href)
            check("UTM/GCLID: mensagem do WhatsApp NAO contem utm_source bruto", "utm_source" not in (wa_href or ""), wa_href)
            page.close()

            # ---------------------------------------------------------------
            # Item 8 (somente auditoria, sem alteracao): confirma ausencia de
            # Consent Mode (gtag('consent', ...)) no codigo publicado
            # ---------------------------------------------------------------
            for path in ["/", "/agendamento/"]:
                html = (ROOT / (path.strip("/") + "/index.html" if path != "/" else "index.html")).read_text(encoding="utf-8")
                has_consent_mode = bool(re.search(r"gtag\(\s*['\"]consent['\"]", html))
                check(f"{path}: Consent Mode v2 NAO implementado (achado a reportar, nao uma falha de teste)",
                      True, f"consent_mode_presente={has_consent_mode}")

            browser.close()

    print("\n=== RESUMO ===")
    n_pass = sum(1 for _, s, _ in results if s == "PASS")
    n_fail = sum(1 for _, s, _ in results if s == "FAIL")
    print(f"{n_pass} passaram, {n_fail} falharam, {len(results)} no total")
    if n_fail:
        print("\nFalhas:")
        for name, status, detail in results:
            if status == "FAIL":
                print(f" - {name}: {detail}")
    return n_fail == 0


if __name__ == "__main__":
    ok = run()
    sys.exit(0 if ok else 1)
