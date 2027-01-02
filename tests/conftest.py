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
import re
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


def _default_handler(captured):
    def handler(route):
        req = route.request
        captured.append({"url": req.url, "method": req.method, "post_data": req.post_data})
        if "web3forms.com" in req.url:
            route.fulfill(status=200, content_type="application/json",
                           body=json.dumps({"success": True, "message": "mocked"}))
        elif "wa.me" in req.url:
            # Nunca deixa o pop-up do WhatsApp carregar a pagina real, nem no
            # clique nem em qualquer redirecionamento que ela faria.
            route.fulfill(status=200, content_type="text/html", body="<html><body>mock wa.me</body></html>")
        else:
            route.fulfill(status=200, content_type="text/plain", body="")
    return handler


@pytest.fixture
def tracked_context(browser):
    """BrowserContext com interceptacao de TODOS os dominios de terceiros (item 4),
    incluindo pop-ups. `captured` acumula toda chamada interceptada, nesta ordem,
    tanto de paginas quanto de pop-ups abertos a partir delas."""
    ctx = browser.new_context()
    captured = []
    handler = _default_handler(captured)
    for host in THIRD_PARTY_HOSTS:
        ctx.route(re.compile(re.escape(host)), handler)
    ctx.captured = captured  # atalho para os testes lerem
    yield ctx
    ctx.close()


@pytest.fixture
def page(tracked_context):
    p = tracked_context.new_page()
    yield p
    p.close()
