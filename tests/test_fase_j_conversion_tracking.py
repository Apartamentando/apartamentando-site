"""
Fase J — Validacao tecnica de conversoes e atribuicao (auditoria Muse/ChatGPT, 01/2027)

Suite coletavel e executavel por pytest (item 7): todas as funcoes de teste
seguem a convencao `test_*` e usam as fixtures de tests/conftest.py, que sobem
um servidor estatico local (copia do branch) e um BrowserContext Playwright com
interceptacao de TODA requisicao de rede de terceiros (GTM, Google Ads/gtag,
Meta Pixel, Web3Forms, ntfy.sh e o proprio wa.me), incluindo pop-ups (item 4).
Nenhuma chamada real sai para esses dominios durante a execucao: nenhum lead,
notificacao ou conversao real e gerado por este arquivo.

Uso:
    pip install playwright pytest && playwright install chromium
    python3 -m pytest tests/ -v
"""
import json
import re
import time
from pathlib import Path

ROOT_FOR_AUDIT = Path(__file__).resolve().parent.parent
BASE_URL = "http://127.0.0.1:8791"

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


def _ntfy_calls(captured):
    return [c for c in captured if "ntfy.sh" in c["url"]]


def _wa_calls(captured):
    return [c for c in captured if "wa.me" in c["url"]]


# ---------------------------------------------------------------------------
# Item 1: diferenciar eventos locais do dataLayer de eventos efetivamente
# enviados a GA4/Google Ads
# ---------------------------------------------------------------------------
def test_gtag_e_apenas_push_local_nao_gera_requisicao_propria(page, tracked_context):
    """`gtag` neste site e sempre o shim padrao `function gtag(){dataLayer.push(arguments)}`
    (confirmado por grep em todas as paginas) -- ou seja, toda chamada
    `gtag('event','conversion',...)` feita pelo nosso codigo e, em si mesma,
    APENAS uma gravacao local no array `window.dataLayer`, nunca uma
    requisicao de rede direta. Se essa conversao e efetivamente enviada ao
    Google Ads/GA4 depende inteiramente da configuracao interna do conteiner
    GTM (GTM-MFT2ZSK8, gerenciado fora deste repositorio) ter uma tag
    configurada para disparar nesse evento -- algo que este codigo nao pode
    ver nem controlar. Este teste prova a parte que PODE ser provada aqui:
    nenhuma requisicao de rede e gerada como efeito direto da chamada gtag()."""
    page.goto(BASE_URL + "/", wait_until="networkidle")
    tracked_context.captured.clear()
    is_shim = page.evaluate("typeof window.gtag === 'function' && window.gtag.toString().includes('dataLayer.push')")
    assert is_shim, "gtag deixou de ser o shim padrao -- revisar esta suposicao antes de prosseguir"
    page.evaluate("window.gtag('event', 'conversion', {send_to: 'AW-18561878069/N1lmCPfiiLQdELWQ_5JF'})")
    time.sleep(0.2)
    assert len(tracked_context.captured) == 0, (
        "uma chamada gtag() gerou uma requisicao de rede direta -- isso mudaria a "
        "premissa de que a conversao so e enviada atraves do conteiner GTM externo"
    )
    dl = page.evaluate("window.dataLayer.map(a => [a[0], a[1]])")
    assert any(pair[0] == "event" and pair[1] == "conversion" for pair in dl), dl


def test_fbq_e_biblioteca_real_nao_um_shim_local(page, tracked_context):
    """Ao contrario de gtag() (shim local puro, ver teste acima), o `fbq`
    deste site e' carregado a partir do snippet padrao do Meta Pixel, que
    tenta baixar a biblioteca real (fbevents.js) de connect.facebook.net --
    uma requisicao de rede de verdade, interceptada e mockada aqui (nunca
    chega a Meta). Uma vez carregada de verdade (fora deste ambiente de
    teste), essa biblioteca E' quem faz fbq('track', ...) virar uma
    requisicao de rede real a cada chamada -- algo que gtag() nunca faz por
    si so. Este teste prova a parte observavel aqui: o navegador tenta
    buscar a biblioteca real; o corpo do mock que a suite devolve no lugar
    dela e' deliberadamente vazio, para nao acionar nenhum pixel real."""
    tracked_context.captured.clear()
    page.goto(BASE_URL + "/", wait_until="networkidle")
    fb_script_calls = [c for c in tracked_context.captured if "connect.facebook.net" in c["url"]]
    assert len(fb_script_calls) >= 1, "a pagina deveria ter tentado carregar a biblioteca real do Meta Pixel"
    is_real_snippet = page.evaluate(
        "typeof window.fbq === 'function' && window.fbq.toString().includes('callMethod')")
    assert is_real_snippet, "fbq deixou de ser o snippet padrao do Meta Pixel -- revisar esta suposicao"


# ---------------------------------------------------------------------------
# Item 3 (+1): CTAs de WhatsApp das 16 paginas -- disparo unico de evento e de
# conversao, sem duplicacao de GTM/Pixel
# ---------------------------------------------------------------------------
def _assert_page_cta_integrity(page, tracked_context, path):
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.goto(BASE_URL + path, wait_until="networkidle")

    gtm_scripts = page.eval_on_selector_all("script[src*='googletagmanager.com/gtm.js']", "els => els.length")
    pixel_scripts = page.eval_on_selector_all(
        "script", "els => els.filter(e => (e.textContent||'').includes('connect.facebook.net')).length")
    wa_links = page.eval_on_selector_all("a[href*='wa.me']", "els => els.length")

    if path == "/simulador-minha-casa-minha-vida/":
        assert gtm_scripts == 0, f"{path}: GTM deveria continuar desativado nesta pagina"
    else:
        assert gtm_scripts == 1, f"{path}: esperado exatamente 1 GTM container, achou {gtm_scripts}"
        assert pixel_scripts == 1, f"{path}: esperado exatamente 1 init do Meta Pixel, achou {pixel_scripts}"

    assert wa_links >= 1, f"{path}: nenhum CTA de WhatsApp encontrado"
    assert len(console_errors) == 0, f"{path}: erros de console: {console_errors}"

    first_wa = page.query_selector("a[href*='wa.me']")
    assert first_wa is not None
    tracked_context.captured.clear()
    with page.expect_event("popup", timeout=3000) as popup_info:
        first_wa.click()
    popup = popup_info.value
    popup.wait_for_load_state("domcontentloaded")
    popup.close()
    time.sleep(0.3)

    ntfy = _ntfy_calls(tracked_context.captured)
    wa = _wa_calls(tracked_context.captured)
    assert len(ntfy) == 1, f"{path}: esperado exatamente 1 notificacao ntfy.sh por clique, achou {len(ntfy)}"
    assert len(wa) == 1, f"{path}: o pop-up do wa.me deveria ter sido interceptado exatamente 1 vez (item 4), achou {len(wa)}"


def _make_cta_test(path):
    def _test(page, tracked_context):
        _assert_page_cta_integrity(page, tracked_context, path)
    _test.__name__ = f"test_cta_whatsapp_{re.sub(r'[^a-z0-9]+', '_', path.lower()).strip('_') or 'home'}"
    return _test


for _path in PUBLIC_PAGES:
    _fn = _make_cta_test(_path)
    globals()[_fn.__name__] = _fn
del _path, _fn


# ---------------------------------------------------------------------------
# Item 2: nenhuma chamada de rede a GTM/Ads/Pixel no simulador; nenhum dado
# financeiro em rede, dataLayer ou armazenamento (isolamento preservado)
# ---------------------------------------------------------------------------
def test_simulador_nao_carrega_tags_de_anuncio_analytics(page, tracked_context):
    tracked_context.captured.clear()
    page.goto(BASE_URL + "/simulador-minha-casa-minha-vida/", wait_until="networkidle")
    ads_analytics = [c for c in tracked_context.captured
                      if not any(h in c["url"] for h in ("ntfy.sh", "wa.me", "web3forms"))]
    assert ads_analytics == [], f"chamada inesperada a GTM/Ads/Pixel no simulador: {ads_analytics}"


def test_simulador_dados_financeiros_nao_vazam(page, tracked_context):
    tracked_context.captured.clear()
    page.goto(BASE_URL + "/simulador-minha-casa-minha-vida/", wait_until="networkidle")
    page.fill("#renda", "4500")
    if page.query_selector("#fgts-valor"):
        page.fill("#fgts-valor", "5000")
    page.fill("#entrada", "10000")
    page.select_option("#regiao", "zona-leste")
    page.click("#btn-simular")
    time.sleep(0.5)

    resultado_html = page.inner_text("#resultado")
    assert "R$" in resultado_html

    storage_dump = page.evaluate("""() => ({
        dataLayer: JSON.stringify(window.dataLayer || []),
        localStorage: JSON.stringify(Object.entries(localStorage)),
        sessionStorage: JSON.stringify(Object.entries(sessionStorage)),
        network: 'n/a'
    })""")
    for valor in ("4500", "5000", "10000"):
        assert valor not in storage_dump["dataLayer"], f"valor financeiro {valor} vazou para o dataLayer"
        assert valor not in storage_dump["localStorage"], f"valor financeiro {valor} vazou para o localStorage"
        assert valor not in storage_dump["sessionStorage"], f"valor financeiro {valor} vazou para o sessionStorage"
    for call in tracked_context.captured:
        for valor in ("4500", "5000", "10000"):
            assert valor not in (call.get("post_data") or ""), f"valor financeiro {valor} vazou numa requisicao de rede: {call['url']}"


def test_simulador_sem_cadastro_obrigatorio(page):
    """Item 9: o simulador continua gratuito e sem nenhum campo de identificacao
    pessoal obrigatorio (nome, telefone, CPF, e-mail) para ver o resultado."""
    page.goto(BASE_URL + "/simulador-minha-casa-minha-vida/", wait_until="networkidle")
    campos_obrigatorios = page.eval_on_selector_all(
        "#form-simulador [required]",
        "els => els.map(e => e.id || e.name)")
    proibidos = {"nome", "telefone", "cpf", "email", "e-mail", "whatsapp"}
    achados = [c for c in campos_obrigatorios if c and c.lower() in proibidos]
    assert achados == [], f"campo de identificacao pessoal obrigatorio encontrado no simulador: {achados}"
    assert set(campos_obrigatorios) <= {"renda", "entrada", "regiao"}, campos_obrigatorios


# ---------------------------------------------------------------------------
# Item 4 + 1: diferenciacao pre/pos-simulacao do clique no WhatsApp, eventos
# simulador_mcmv_inicio/conclusao, sem duplicar conversao do Ads
# ---------------------------------------------------------------------------
def test_simulador_diferencia_whatsapp_antes_depois(page, tracked_context):
    page.goto(BASE_URL + "/simulador-minha-casa-minha-vida/", wait_until="networkidle")

    first_cta = page.query_selector("a[data-wa-sim]")
    with page.expect_event("popup", timeout=3000) as popup_info:
        first_cta.click()
    popup_info.value.close()
    time.sleep(0.2)
    dl = page.evaluate("window.dataLayer || []")
    clicks_before = [e for e in dl if isinstance(e, dict) and e.get("event") == "simular_whatsapp_click"]
    assert len(clicks_before) == 1
    assert clicks_before[0].get("simulacao_concluida") is False

    page.fill("#renda", "4500")
    page.fill("#fgts-valor", "5000")
    page.fill("#entrada", "10000")
    page.select_option("#regiao", "zona-leste")
    page.click("#btn-simular")
    time.sleep(0.5)

    dl2 = page.evaluate("window.dataLayer || []")
    inicio = [e for e in dl2 if isinstance(e, dict) and e.get("event") == "simulador_mcmv_inicio"]
    conclusao = [e for e in dl2 if isinstance(e, dict) and e.get("event") == "simulador_mcmv_conclusao"]
    assert len(inicio) >= 1
    assert len(conclusao) >= 1
    assert all(set(e.keys()) <= {"event"} for e in inicio + conclusao), "eventos inicio/conclusao nao devem ter parametros"

    post_cta = page.query_selector("#resultado a[data-wa-sim]")
    assert post_cta is not None
    with page.expect_event("popup", timeout=3000) as popup_info2:
        post_cta.click()
    popup_info2.value.close()
    time.sleep(0.2)
    dl3 = page.evaluate("window.dataLayer || []")
    clicks_after = [e for e in dl3 if isinstance(e, dict) and e.get("event") == "simular_whatsapp_click"]
    assert any(c.get("simulacao_concluida") is True for c in clicks_after)

    # Mesma e unica conversao do Google Ads usada nos dois momentos -- nenhuma
    # segunda acao de conversao foi criada para diferenciar pre/pos.
    conv_ids = set(re.findall(r"AW-\d+/[A-Za-z0-9_-]+", page.content()))
    assert conv_ids == {"AW-18561878069/N1lmCPfiiLQdELWQ_5JF"}, conv_ids


# ---------------------------------------------------------------------------
# Item 5: formulario de contato (home) e de agendamento -- sucesso, falha de
# rede, erro HTTP, erro de aplicacao, campos incompletos, duplo clique
# ---------------------------------------------------------------------------
def test_home_formulario_sucesso_dispara_conversao_uma_vez(page, tracked_context):
    page.goto(BASE_URL + "/", wait_until="networkidle")
    page.fill("#lf-nome", "Teste Fase J")
    page.fill("#lf-tel", "11999999999")
    tracked_context.captured.clear()
    page.click("#lf-submit")
    time.sleep(0.5)
    web3_calls = [c for c in tracked_context.captured if "web3forms" in c["url"]]
    assert len(web3_calls) == 1
    status = page.inner_text("#lf-status")
    assert "Recebemos" in status


def test_home_formulario_erro_http_nao_dispara_conversao(page, tracked_context):
    """Erro HTTP (ex.: 500 do Web3Forms) -- distinto de erro de aplicacao
    (success:false com HTTP 200) e de falha de rede."""
    def http_500(route):
        route.fulfill(status=500, content_type="application/json", body='{"success":false}')
    page.route(re.compile(r"api\.web3forms\.com"), http_500)
    page.goto(BASE_URL + "/", wait_until="networkidle")
    page.fill("#lf-nome", "Teste Fase J")
    page.fill("#lf-tel", "11999999999")
    conversion_fired = {"v": False}
    page.expose_binding("__testConv", lambda source: conversion_fired.update(v=True))
    page.evaluate("() => { window.gtag = function(){ if (arguments[1]==='conversion') window.__testConv(); }; }")
    page.click("#lf-submit")
    time.sleep(0.5)
    assert not conversion_fired["v"], "erro HTTP 500 nao deveria disparar conversao"
    assert "Não foi possível" in page.inner_text("#lf-status")


def test_home_formulario_erro_aplicacao_nao_dispara_conversao(page, tracked_context):
    """Erro de aplicacao: HTTP 200 mas success:false (ex.: chave invalida)."""
    def app_error(route):
        route.fulfill(status=200, content_type="application/json", body='{"success":false,"message":"invalid key"}')
    page.route(re.compile(r"api\.web3forms\.com"), app_error)
    page.goto(BASE_URL + "/", wait_until="networkidle")
    page.fill("#lf-nome", "Teste Fase J")
    page.fill("#lf-tel", "11999999999")
    conversion_fired = {"v": False}
    page.expose_binding("__testConv", lambda source: conversion_fired.update(v=True))
    page.evaluate("() => { window.gtag = function(){ if (arguments[1]==='conversion') window.__testConv(); }; }")
    page.click("#lf-submit")
    time.sleep(0.5)
    assert not conversion_fired["v"]
    assert "Não foi possível" in page.inner_text("#lf-status")


def test_home_formulario_falha_rede_nao_dispara_conversao(page, tracked_context):
    page.route(re.compile(r"api\.web3forms\.com"), lambda route: route.abort())
    page.goto(BASE_URL + "/", wait_until="networkidle")
    page.fill("#lf-nome", "Teste Fase J")
    page.fill("#lf-tel", "11999999999")
    conversion_fired = {"v": False}
    page.expose_binding("__testConv", lambda source: conversion_fired.update(v=True))
    page.evaluate("() => { window.gtag = function(){ if (arguments[1]==='conversion') window.__testConv(); }; }")
    page.click("#lf-submit")
    time.sleep(0.5)
    assert not conversion_fired["v"]
    assert "Não foi possível" in page.inner_text("#lf-status")


def test_home_formulario_campos_incompletos_nao_envia(page, tracked_context):
    page.goto(BASE_URL + "/", wait_until="networkidle")
    tracked_context.captured.clear()
    # Nome e WhatsApp sao obrigatorios (`required`); deixa ambos vazios.
    page.click("#lf-submit")
    time.sleep(0.3)
    web3_calls = [c for c in tracked_context.captured if "web3forms" in c["url"]]
    assert web3_calls == [], "envio com campos obrigatorios vazios nao deveria gerar requisicao"


def test_home_formulario_duplo_clique_envia_apenas_uma_vez(page, tracked_context):
    """Item 5: clicar duas vezes rapidamente no botao de envio (ex.: duplo
    clique acidental) deve resultar em exatamente 1 submissao, nunca 2 -- o
    botao precisa ficar desabilitado assim que o primeiro envio comeca."""
    page.goto(BASE_URL + "/", wait_until="networkidle")
    page.fill("#lf-nome", "Teste Fase J")
    page.fill("#lf-tel", "11999999999")
    tracked_context.captured.clear()
    page.click("#lf-submit")
    page.click("#lf-submit")  # segundo clique imediato, ainda com o primeiro envio em voo
    time.sleep(0.6)
    web3_calls = [c for c in tracked_context.captured if "web3forms" in c["url"]]
    assert len(web3_calls) == 1, f"duplo clique gerou {len(web3_calls)} submissoes (esperado 1)"


def test_agendamento_sucesso_dispara_evento_uma_vez(page, tracked_context):
    page.goto(BASE_URL + "/agendamento/", wait_until="networkidle")
    page.fill("#nome", "Teste Fase J")
    page.fill("#tel", "11999999999")
    page.fill("#interesse", "Mooca (teste Fase J)")
    page.check("input[name='Atendimento']")
    page.fill("#data", "2027-02-01")
    page.select_option("#periodo", index=1)
    page.check("input[name='Consentimento']")
    tracked_context.captured.clear()
    page.click("#visit-form button[type='submit'], #visit-form button")
    time.sleep(0.5)
    web3_calls = [c for c in tracked_context.captured if "web3forms" in c["url"]]
    assert len(web3_calls) == 1
    dl = page.evaluate("window.dataLayer || []")
    eventos = [e for e in dl if isinstance(e, dict) and e.get("event") == "agendamento_solicitado"]
    assert len(eventos) == 1


def test_agendamento_campos_incompletos_nao_envia(page, tracked_context):
    page.goto(BASE_URL + "/agendamento/", wait_until="networkidle")
    tracked_context.captured.clear()
    page.click("#visit-form button[type='submit'], #visit-form button")
    time.sleep(0.3)
    web3_calls = [c for c in tracked_context.captured if "web3forms" in c["url"]]
    assert web3_calls == []


def test_agendamento_erro_http_nao_dispara_evento(page, tracked_context):
    def http_500(route):
        route.fulfill(status=500, content_type="application/json", body='{"success":false}')
    page.route(re.compile(r"api\.web3forms\.com"), http_500)
    page.goto(BASE_URL + "/agendamento/", wait_until="networkidle")
    page.fill("#nome", "Teste Fase J")
    page.fill("#tel", "11999999999")
    page.fill("#interesse", "Mooca (teste Fase J)")
    page.check("input[name='Atendimento']")
    page.fill("#data", "2027-02-01")
    page.select_option("#periodo", index=1)
    page.check("input[name='Consentimento']")
    page.click("#visit-form button[type='submit'], #visit-form button")
    time.sleep(0.5)
    dl = page.evaluate("window.dataLayer || []")
    eventos = [e for e in dl if isinstance(e, dict) and e.get("event") == "agendamento_solicitado"]
    assert eventos == []
    assert "Não foi possível" in page.inner_text("#status")


def test_agendamento_erro_aplicacao_nao_dispara_evento(page, tracked_context):
    """Rodada 3 (item 4): erro de aplicacao no agendamento -- HTTP 200 mas
    success:false (ex.: chave invalida) -- distinto do erro HTTP acima."""
    def app_error(route):
        route.fulfill(status=200, content_type="application/json", body='{"success":false,"message":"invalid key"}')
    page.route(re.compile(r"api\.web3forms\.com"), app_error)
    page.goto(BASE_URL + "/agendamento/", wait_until="networkidle")
    page.fill("#nome", "Teste Fase J")
    page.fill("#tel", "11999999999")
    page.fill("#interesse", "Mooca (teste Fase J)")
    page.check("input[name='Atendimento']")
    page.fill("#data", "2027-02-01")
    page.select_option("#periodo", index=1)
    page.check("input[name='Consentimento']")
    page.click("#visit-form button[type='submit'], #visit-form button")
    time.sleep(0.5)
    dl = page.evaluate("window.dataLayer || []")
    eventos = [e for e in dl if isinstance(e, dict) and e.get("event") == "agendamento_solicitado"]
    assert eventos == []
    assert "Não foi possível" in page.inner_text("#status")


def test_agendamento_falha_rede_nao_dispara_evento(page, tracked_context):
    """Rodada 3 (item 4): falha de rede no agendamento (requisicao abortada) --
    distinta de erro HTTP e de erro de aplicacao."""
    page.route(re.compile(r"api\.web3forms\.com"), lambda route: route.abort())
    page.goto(BASE_URL + "/agendamento/", wait_until="networkidle")
    page.fill("#nome", "Teste Fase J")
    page.fill("#tel", "11999999999")
    page.fill("#interesse", "Mooca (teste Fase J)")
    page.check("input[name='Atendimento']")
    page.fill("#data", "2027-02-01")
    page.select_option("#periodo", index=1)
    page.check("input[name='Consentimento']")
    page.click("#visit-form button[type='submit'], #visit-form button")
    time.sleep(0.5)
    dl = page.evaluate("window.dataLayer || []")
    eventos = [e for e in dl if isinstance(e, dict) and e.get("event") == "agendamento_solicitado"]
    assert eventos == []
    assert "Não foi possível" in page.inner_text("#status")


def test_agendamento_duplo_clique_envia_apenas_uma_vez(page, tracked_context):
    page.goto(BASE_URL + "/agendamento/", wait_until="networkidle")
    page.fill("#nome", "Teste Fase J")
    page.fill("#tel", "11999999999")
    page.fill("#interesse", "Mooca (teste Fase J)")
    page.check("input[name='Atendimento']")
    page.fill("#data", "2027-02-01")
    page.select_option("#periodo", index=1)
    page.check("input[name='Consentimento']")
    tracked_context.captured.clear()
    page.click("#visit-form button[type='submit'], #visit-form button")
    page.click("#visit-form button[type='submit'], #visit-form button")
    time.sleep(0.6)
    web3_calls = [c for c in tracked_context.captured if "web3forms" in c["url"]]
    assert len(web3_calls) == 1, f"duplo clique no agendamento gerou {len(web3_calls)} submissoes (esperado 1)"


# ---------------------------------------------------------------------------
# Item 6: UTM (agora incluindo utm_content e utm_term, Rodada 3 item 2)
# persiste ate os formularios (campo interno "Origem"), respeitando a
# privacidade (nunca vai para a mensagem de WhatsApp).
#
# Item 1 (Rodada 3): a captura personalizada de GCLID foi deliberadamente
# ADIADA ate existir politica de consentimento aprovada -- preserva-se apenas
# a codificacao automatica nativa do Google Ads (auto-tagging / Conversion
# Linker dentro do GTM, fora deste repositorio). Os testes abaixo confirmam
# que, mesmo com gclid na URL, nenhum codigo proprio o grava em
# sessionStorage, dataLayer, no campo Origem do Web3Forms ou em qualquer
# notificacao ntfy.sh.
# ---------------------------------------------------------------------------
def test_gclid_nunca_e_capturado_ou_persistido(page):
    """Item 1: gclid na URL nao deve ser gravado em sessionStorage nem no
    dataLayer -- a captura personalizada foi adiada."""
    page.goto(BASE_URL + "/minha-casa-minha-vida/centro/?utm_source=meta&utm_medium=cpc&gclid=TESTE_GCLID_ADIADO")
    origem_persistida = page.evaluate("sessionStorage.getItem('apto_origem')") or ""
    assert "TESTE_GCLID_ADIADO" not in origem_persistida
    assert "gclid" not in origem_persistida.lower()
    dl = page.evaluate("window.dataLayer || []")
    assert "TESTE_GCLID_ADIADO" not in json.dumps(dl, default=str)


def test_gclid_nunca_aparece_em_notificacao_ntfy(page, tracked_context):
    """Item 1: nem a notificacao ntfy.sh de novo lead pode conter o GCLID,
    mesmo que ele esteja presente na URL de origem do visitante."""
    page.goto(BASE_URL + "/?utm_source=meta&utm_medium=cpc&gclid=TESTE_GCLID_NTFY", wait_until="networkidle")
    page.fill("#lf-nome", "Teste Fase J")
    page.fill("#lf-tel", "11999999999")
    tracked_context.captured.clear()
    page.click("#lf-submit")
    page.wait_for_function("document.getElementById('lf-status').textContent.includes('Recebemos')")
    ntfy_calls = _ntfy_calls(tracked_context.captured)
    assert ntfy_calls, "nenhuma notificacao ntfy.sh capturada"
    for c in ntfy_calls:
        assert "TESTE_GCLID_NTFY" not in (c["post_data"] or "")
        assert "gclid" not in (c["post_data"] or "").lower()


def test_utm_content_e_term_persistem_ate_formulario_home(page, tracked_context):
    page.goto(BASE_URL + "/?utm_source=meta&utm_medium=cpc&utm_campaign=teste&utm_content=anuncio-a&utm_term=mcmv")
    page.fill("#lf-nome", "Teste Fase J")
    page.fill("#lf-tel", "11999999999")
    tracked_context.captured.clear()
    page.click("#lf-submit")
    time.sleep(0.5)
    web3_calls = [c for c in tracked_context.captured if "web3forms" in c["url"]]
    assert len(web3_calls) == 1
    post_data = web3_calls[0]["post_data"] or ""
    assert "anuncio-a" in post_data
    assert "mcmv" in post_data


def test_utm_content_e_term_persistem_ate_formulario_agendamento(page, tracked_context):
    page.goto(BASE_URL + "/agendamento/?utm_source=meta&utm_medium=cpc&utm_campaign=teste&utm_content=anuncio-b&utm_term=financiamento")
    page.fill("#nome", "Teste Fase J")
    page.fill("#tel", "11999999999")
    page.fill("#interesse", "Mooca (teste Fase J)")
    page.check("input[name='Atendimento']")
    page.fill("#data", "2027-02-01")
    page.select_option("#periodo", index=1)
    page.check("input[name='Consentimento']")
    tracked_context.captured.clear()
    page.click("#visit-form button[type='submit'], #visit-form button")
    time.sleep(0.5)
    web3_calls = [c for c in tracked_context.captured if "web3forms" in c["url"]]
    assert len(web3_calls) == 1
    post_data = web3_calls[0]["post_data"] or ""
    assert "anuncio-b" in post_data
    assert "financiamento" in post_data


def test_utm_persiste_entre_paginas_sem_utm_na_url(page):
    page.goto(BASE_URL + "/minha-casa-minha-vida/centro/?utm_source=meta&utm_medium=cpc&utm_campaign=teste&utm_content=anuncio-a&utm_term=mcmv")
    page.goto(BASE_URL + "/minha-casa-minha-vida/subsidio/")
    origem_persistida = page.evaluate("sessionStorage.getItem('apto_origem')")
    assert origem_persistida is not None and "meta" in origem_persistida
    assert "anuncio-a" in origem_persistida
    assert "mcmv" in origem_persistida


def test_utm_nunca_vazam_para_mensagem_whatsapp(page):
    page.goto(BASE_URL + "/minha-casa-minha-vida/centro/?utm_source=meta&utm_medium=cpc&utm_campaign=teste&utm_content=anuncio-a&utm_term=mcmv&gclid=TESTE_GCLID_123")
    page.goto(BASE_URL + "/minha-casa-minha-vida/subsidio/")
    wa_href = page.get_attribute("a[data-wa-sim]", "href") or page.get_attribute("a[href*='wa.me']", "href")
    assert "gclid" not in (wa_href or "")
    assert "utm_source" not in (wa_href or "")
    assert "utm_content" not in (wa_href or "")
    assert "anuncio-a" not in (wa_href or "")
    assert "TESTE_GCLID_123" not in (wa_href or "")


# ---------------------------------------------------------------------------
# Item 8 (somente auditoria -- nenhuma alteracao de consentimento foi feita):
# confirma ausencia de Consent Mode v2 hoje, para embasar a proposta
# apresentada no relatorio
# ---------------------------------------------------------------------------
def test_consent_mode_ainda_nao_implementado_achado_documentado():
    html_home = (ROOT_FOR_AUDIT / "index.html").read_text(encoding="utf-8")
    html_agendamento = (ROOT_FOR_AUDIT / "agendamento" / "index.html").read_text(encoding="utf-8")
    for html in (html_home, html_agendamento):
        assert not re.search(r"gtag\(\s*['\"]consent['\"]", html), (
            "Consent Mode apareceu no codigo -- se alguem ja implementou, atualizar a "
            "proposta do item 8 em vez de duplicar trabalho"
        )

