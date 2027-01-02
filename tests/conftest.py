"""
Fixtures compartilhadas da suite Fase J. Sobem um servidor estatico local
(copia do branch) e um browser Playwright unicos para toda a sessao de
testes, e expoem um BrowserContext por teste com a interceptacao de rede de
terceiros ja instalada no CONTEXTO INTEIRO (nao so na pagina principal) --
isso garante que qualquer pop-up aberto a partir de uma pagina do contexto
(por exemplo, o pop-up do wa.me ao clicar num CTA de WhatsApp com
target="_blank") tambem tem suas requisicoes interceptadas e jamais chega a
um servidor real.
"""
import functools
import http.server
import json
import threading
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = 8791
BASE_URL = f"http://127.0.0.1:{PORT}"

# Dominios de terceiros que NUNCA devem receber uma requisicao real durante os
# testes. wa.me esta incluido de proposito (item 4 da Fase J): mesmo o
# pop-up que abre ao clicar num CTA de WhatsApp e interceptado, nunca chega a
# carregar a pagina real do WhatsApp.
THIRD_PARTY_HOSTS = (
    "googletagmanager.com",
    "google-analytics.com",
    "googleadservices.com",
    "connect.facebook.net",
    "facebook.com",
    "api.web3forms.com",
    "ntfy.sh",
    "wa.me",
)


@pytest.fixture(scope="session")
def base_url():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield BASE_URL
    finally:
        httpd.shutdown()


@pytest.fixture(scope="session")
def playwright_instance():
    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="session")
def browser(playwright_instance, base_url):
    b = playwright_instance.chromium.launch()
    yield b
    b.close()


LOCAL_HOSTS = ("127.0.0.1", "localhost")

# Recursos estaticos de terceiros que nao sao rastreamento/conversao (fontes
# do Google Fonts) - nao fazem parte da auditoria de conversoes, mas o site
# depende deles para renderizar corretamente. Mockados com uma resposta
# minima valida (nunca abortados, para nao gerar erro de console), e NAO
# entram em `captured` (nao sao relevantes para as asserções de
# conversao/tracking/privacidade desta suite).
STATIC_ASSET_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")


def _universal_handler(captured):
    """Handler unico registrado para **todas** as requisicoes do contexto
    (item 4, Rodada 3: bloquear por padrao qualquer requisicao externa
    desconhecida durante os testes, nao so os dominios ja catalogados).

    - requisicoes para o servidor estatico local (127.0.0.1:PORT): liberadas.
    - requisicoes de fontes (STATIC_ASSET_HOSTS): mockadas silenciosamente,
      sem entrar em `captured` (nao sao rastreamento).
    - requisicoes para um dos THIRD_PARTY_HOSTS conhecidos (rastreamento/
      conversao): mockadas e registradas em `captured`.
    - qualquer outra requisicao de rede (dominio nao catalogado, nao local,
      nao fonte): abortada por padrao - nunca sai uma chamada real
      desconhecida durante os testes.
    """
    def handler(route):
        req = route.request
        url = req.url

        if any(h in url for h in LOCAL_HOSTS):
            route.continue_()
            return

        if any(h in url for h in STATIC_ASSET_HOSTS):
            route.fulfill(status=200, content_type="text/css", body="/* mocked font asset */")
            return

        captured.append({"url": url, "method": req.method, "post_data": req.post_data})

        if "web3forms.com" in url:
            route.fulfill(status=200, content_type="application/json",
                           body=json.dumps({"success": True, "message": "mocked"}))
        elif "wa.me" in url:
            # Nunca deixa o pop-up do WhatsApp carregar a pagina real, nem no
            # clique nem em qualquer redirecionamento que ela faria.
            route.fulfill(status=200, content_type="text/html", body="<html><body>mock wa.me</body></html>")
        elif any(h in url for h in THIRD_PARTY_HOSTS):
            route.fulfill(status=200, content_type="text/plain", body="")
        else:
            # Dominio desconhecido / nao catalogado: bloqueado por padrao.
            route.abort()
    return handler


@pytest.fixture
def tracked_context(browser):
    """BrowserContext com interceptacao universal de rede (item 4, Rodada 3):
    um unico handler cobre TODA requisicao do contexto, incluindo pop-ups
    (por exemplo o pop-up do wa.me ao clicar num CTA de WhatsApp com
    target="_blank"). Dominios conhecidos sao mockados; qualquer dominio
    desconhecido e bloqueado por padrao (abort), nunca liberado por omissao.
    `captured` acumula toda chamada de terceiro interceptada (mockada ou
    bloqueada), nesta ordem."""
    ctx = browser.new_context()
    captured = []
    ctx.route("**/*", _universal_handler(captured))
    ctx.captured = captured  # atalho para os testes lerem
    yield ctx
    ctx.close()


@pytest.fixture
def page(tracked_context):
    p = tracked_context.new_page()
    yield p
    p.close()
