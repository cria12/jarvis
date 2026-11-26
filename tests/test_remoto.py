# -*- coding: utf-8 -*-
"""Acesso remoto: o token, quem ele barra e o casamento pergunta-resposta.

O teste que importa aqui é o NEGATIVO. Abrir o servidor para a rede local é a
única mudança deste projeto que aumenta a superfície de ataque, então o que
precisa estar provado não é "o celular consegue", e sim "quem não tem o token
não consegue" — e que o localhost continua entrando sem atrito, para não
quebrar o painel.
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from core.remoto import confere, exige_token, token_atual


# ------------------------------------------------------------------- o token
def test_token_nasce_sozinho_e_persiste(tmp_path):
    primeiro = token_atual(tmp_path)
    assert len(primeiro) >= 32
    assert token_atual(tmp_path) == primeiro      # não muda a cada chamada
    assert (tmp_path / "token.txt").read_text(encoding="utf-8").strip() == primeiro


def test_ambiente_sobrepoe_o_arquivo(tmp_path, monkeypatch):
    token_atual(tmp_path)
    monkeypatch.setenv("JARVIS_TOKEN", "escolhido-a-mao")
    assert token_atual(tmp_path) == "escolhido-a-mao"


def test_sem_criar_nao_inventa_token(tmp_path):
    assert token_atual(tmp_path, criar=False) == ""


def test_confere_recusa_vazio_e_errado(tmp_path):
    bom = token_atual(tmp_path)
    assert confere(bom, bom) is True
    assert confere(bom, "") is False
    assert confere(bom, None) is False
    assert confere(bom, bom[:-1]) is False
    assert confere("", "qualquer") is False       # servidor sem token não libera


@pytest.mark.parametrize("host,exige", [
    ("127.0.0.1", False), ("localhost", False), ("::1", False),
    ("192.168.0.15", True), ("10.0.0.2", True), ("", True),
])
def test_so_o_proprio_pc_dispensa_token(host, exige):
    assert exige_token(host) is exige


# -------------------------------------------------------------- os endpoints
class _LoopFalso:
    """Dublê do VoiceLoop: registra o que recebeu e emite os eventos do turno."""

    def __init__(self, app_mod, resposta="são vinte e duas horas"):
        self.recebidos = []
        self._app = app_mod
        self._resposta = resposta
        self.assistant = _AssistenteFalso()

    class estado:
        value = "ouvindo"

    class saude:
        @staticmethod
        def para_json():
            return {}

    def processar_texto(self, texto, falar=True, rapido=False):
        self.recebidos.append((texto, falar))
        self.rapido = rapido
        # Imita o loop real: eco da transcrição, depois a resposta.
        self._app._difundir({"tipo": "transcricao", "texto": texto})
        self._app._difundir({"tipo": "resposta", "texto": self._resposta})

    def abandonar(self, texto):
        return ""


class _AssistenteFalso:
    class _Seg:
        def permite(self, capacidade):
            return True, ""

    class _Disp:
        nomes = ["TV da sala"]

        def para_json(self):
            return [{"nome": "TV da sala", "host": "192.168.0.9", "porta": 1926,
                     "versao": 6, "pareado": True, "mac": "AA", "wol": True}]

        def executar(self, acao):
            self.ultima = acao
            return {"ok": True, "texto": f"{acao.aparelho} ligada"}

    seguranca = _Seg()
    dispositivos = _Disp()


@pytest.fixture
def cliente(tmp_path, monkeypatch):
    from interfaces import app as app_mod

    monkeypatch.setenv("JARVIS_TOKEN", "token-de-teste")
    app_mod._loop_voz = _LoopFalso(app_mod)
    app_mod._aguardando.clear()
    # A ponte de um teste anterior não entra neste: uma queda "recente"
    # faria o pedido esperar pelo PC e ganhar o prefixo "Sem o PC:".
    app_mod._ponte = None
    app_mod._ponte_caiu_em = 0.0
    app_mod._ponte_quedas.clear()
    app_mod._atrasado = None

    class _CfgFalso:
        class paths:
            database = tmp_path / "jarvis.db"

    app_mod._cfg = _CfgFalso()
    yield TestClient(app_mod.app), app_mod
    app_mod._loop_voz = None
    # E não sai deste: outros ficheiros montam o app sem esta fixture.
    app_mod._ponte = None
    app_mod._ponte_caiu_em = 0.0
    app_mod._atrasado = None


def _de_fora(cliente_http, rota, **kw):
    """TestClient chega como 'testclient', que não é localhost — é exatamente
    o caso do celular, e é assim que o teste exercita a exigência do token."""
    return cliente_http.post(rota, **kw)


def test_difundir_fecha_coroutine_se_o_loop_fechar_na_hora_de_agendar(cliente,
                                                                        monkeypatch):
    """Não vaza coroutine se o shutdown vencer a corrida contra o envio."""
    _http, app_mod = cliente
    criada = []

    def falhar(coro, _loop):
        criada.append(coro)
        raise RuntimeError("Event loop is closed")

    class _Loop:
        def is_closed(self):
            return False

    monkeypatch.setattr(app_mod.asyncio, "run_coroutine_threadsafe", falhar)
    monkeypatch.setattr(app_mod, "_asyncio_loop", _Loop())
    app_mod._difundir({"tipo": "log", "texto": "a desligar"})
    assert len(criada) == 1
    assert criada[0].cr_frame is None


def test_pedido_sem_token_e_recusado(cliente):
    http, _ = cliente
    r = _de_fora(http, "/api/falar", json={"texto": "que horas são"})
    assert r.status_code == 401


def test_pedido_com_token_errado_e_recusado(cliente):
    http, _ = cliente
    r = _de_fora(http, "/api/falar", json={"texto": "oi"},
                 headers={"x-jarvis-token": "chute"})
    assert r.status_code == 401


def test_pedido_com_token_passa_e_devolve_a_resposta(cliente):
    http, app_mod = cliente
    r = _de_fora(http, "/api/falar", json={"texto": "que horas são", "limite_s": 5},
                 headers={"x-jarvis-token": "token-de-teste"})
    assert r.status_code == 200
    assert r.json()["texto"] == "são vinte e duas horas"
    assert app_mod._loop_voz.recebidos == [("que horas são", True)]


def test_token_na_query_nao_vale(cliente):
    """`?token=` fica no histórico do Safari e em capturas de ecrã. Já valeu;
    deixou de valer de propósito."""
    http, _ = cliente
    r = _de_fora(http, "/api/falar?token=token-de-teste", json={"texto": "oi"})
    assert r.status_code == 401


def test_falar_falso_deixa_a_resposta_so_no_texto(cliente):
    http, app_mod = cliente
    _de_fora(http, "/api/falar", json={"texto": "oi", "falar": False},
             headers={"x-jarvis-token": "token-de-teste"})
    assert app_mod._loop_voz.recebidos == [("oi", False)]


def test_texto_vazio_e_rejeitado(cliente):
    http, _ = cliente
    r = _de_fora(http, "/api/falar", json={"texto": "   "},
                 headers={"x-jarvis-token": "token-de-teste"})
    assert r.status_code == 400


@pytest.mark.parametrize("limite", ["em breve", None, 0, -1, "nan", "inf"])
def test_limite_invalido_e_rejeitado_sem_erro_interno(cliente, limite):
    http, _ = cliente
    r = _de_fora(http, "/api/falar", json={"texto": "oi", "limite_s": limite},
                 headers={"x-jarvis-token": "token-de-teste"})
    assert r.status_code == 400
    assert r.json()["erro"] == "limite_s inválido"


def test_resposta_de_outro_turno_nao_e_capturada(cliente):
    """Sem o eco da transcrição, um pedido do celular roubaria a resposta de
    uma pergunta feita na frente do PC. Aqui o eco nunca vem com o texto
    certo, então o pedido tem de estourar o tempo em vez de mentir."""
    http, app_mod = cliente

    def so_fala_outra_coisa(texto, falar=True, rapido=False):
        app_mod._difundir({"tipo": "transcricao", "texto": "pergunta do dono"})
        app_mod._difundir({"tipo": "resposta", "texto": "resposta do dono"})

    app_mod._loop_voz.processar_texto = so_fala_outra_coisa
    r = _de_fora(http, "/api/falar",
                 json={"texto": "pergunta do celular", "limite_s": 0.6},
                 headers={"x-jarvis-token": "token-de-teste"})
    assert r.json()["ok"] is False
    # Nunca a resposta alheia. Esgotado o prazo, vem um aviso — não vazio,
    # porque vazio a Siri lê como erro.
    assert "resposta do dono" not in r.json()["texto"]
    assert "pensar" in r.json()["texto"]


def test_casa_lista_e_age(cliente):
    http, _ = cliente
    cab = {"x-jarvis-token": "token-de-teste"}
    r = http.get("/api/casa", headers=cab)
    assert r.json()["aparelhos"][0]["nome"] == "TV da sala"

    r = http.post("/api/casa", json={"verbo": "ligar"}, headers=cab)
    assert r.json() == {"ok": True, "texto": "TV da sala ligada"}


def test_casa_sem_token_e_recusada(cliente):
    http, _ = cliente
    assert http.get("/api/casa").status_code == 401
    assert http.post("/api/casa", json={"verbo": "ligar"}).status_code == 401


def test_casa_recusa_verbo_vazio(cliente):
    http, _ = cliente
    r = http.post("/api/casa", json={}, headers={"x-jarvis-token": "token-de-teste"})
    assert r.status_code == 400


def test_casa_respeita_o_portao_de_seguranca(cliente):
    http, app_mod = cliente

    class _Negando:
        def permite(self, cap):
            return False, "isso exige o modo edição"

    app_mod._loop_voz.assistant.seguranca = _Negando()
    r = http.post("/api/casa", json={"verbo": "desligar"},
                  headers={"x-jarvis-token": "token-de-teste"})
    assert r.status_code == 403
    assert "edição" in r.json()["erro"]


# ------------------------------------------------------------- código curto
def test_codigo_tem_seis_digitos_e_vale_uma_vez_certo(tmp_path):
    from core.remoto import conferir_codigo, criar_codigo

    codigo = criar_codigo(tmp_path)
    assert len(codigo) == 6 and codigo.isdigit()
    assert conferir_codigo(tmp_path, codigo) is True
    assert conferir_codigo(tmp_path, "000000") is False


def test_codigo_morre_apos_tentativas(tmp_path):
    """Seis dígitos só são seguros se a força bruta for impossível: 10
    chances em um milhão não é chance."""
    from core.remoto import MAX_TENTATIVAS, conferir_codigo, criar_codigo

    codigo = criar_codigo(tmp_path)
    for _ in range(MAX_TENTATIVAS):
        conferir_codigo(tmp_path, "999999")
    assert conferir_codigo(tmp_path, codigo) is False, (
        "o código certo não pode sobreviver ao limite de tentativas")


def test_codigo_expira(tmp_path, monkeypatch):
    import core.remoto as r

    codigo = r.criar_codigo(tmp_path)
    agora = __import__("time").time()
    monkeypatch.setattr(r.time, "time", lambda: agora + r.VALIDADE_CODIGO_S + 1)
    assert r.conferir_codigo(tmp_path, codigo) is False


def test_codigo_inexistente_nao_libera(tmp_path):
    from core.remoto import conferir_codigo

    assert conferir_codigo(tmp_path, "123456") is False
    assert conferir_codigo(tmp_path, "") is False


def test_codigo_nao_abre_a_api(cliente, tmp_path):
    """O código é só para o arranque. Se ele valesse na API, teríamos trocado
    um segredo de 43 caracteres por um de 6 — e sem perceber."""
    from core.remoto import criar_codigo

    http, app_mod = cliente
    codigo = criar_codigo(app_mod._cfg.paths.database.parent)
    r = http.post(f"/api/falar?token={codigo}", json={"texto": "oi"})
    assert r.status_code == 401
    r = http.post(f"/api/casa?c={codigo}", json={"verbo": "ligar"})
    assert r.status_code == 401


def test_codigo_abre_a_pagina_do_celular(cliente):
    from core.remoto import criar_codigo

    http, app_mod = cliente
    codigo = criar_codigo(app_mod._cfg.paths.database.parent)
    assert TestClient(app_mod.app).get("/celular?c=000000").status_code == 401
    assert http.get(f"/celular?c={codigo}").status_code == 200


def test_codigo_so_abre_uma_vez_e_o_cookie_segura_o_resto(cliente):
    """A página mostra o token inteiro: o código que a abriu tem de morrer
    logo. Recarregar continua a funcionar pelo cookie que ela deixou."""
    from core.remoto import criar_codigo

    http, app_mod = cliente
    codigo = criar_codigo(app_mod._cfg.paths.database.parent)
    r = http.get(f"/c/{codigo}")
    assert r.status_code == 200
    assert "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower()

    estranho = TestClient(app_mod.app)            # outro aparelho, sem cookie
    assert estranho.get(f"/c/{codigo}").status_code == 401
    assert http.get("/celular").status_code == 200        # o dono, pelo cookie
    assert http.get("/api/log").status_code == 200


# ---------------------------------------------------------------- Tailscale
def test_le_ip_e_nome_do_tailscale(monkeypatch):
    import json
    import subprocess

    from core import remoto

    saida = {"BackendState": "Running",
             "Self": {"TailscaleIPs": ["100.101.102.103", "fd7a:115c::1"],
                      "DNSName": "desktop-1pn9j3j.tail1234.ts.net."}}

    class R:
        stdout = json.dumps(saida).encode()

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    ts = remoto.endereco_tailscale()
    assert ts == {"ip": "100.101.102.103",
                  "nome": "desktop-1pn9j3j.tail1234.ts.net", "ligado": True}


def test_tailscale_ausente_devolve_vazio(monkeypatch):
    import subprocess

    from core import remoto

    def falha(*a, **k):
        raise FileNotFoundError("tailscale")

    monkeypatch.setattr(subprocess, "run", falha)
    assert remoto.endereco_tailscale() == {}


def test_pagina_prefere_tailscale_e_nao_ensina_ditado():
    """O Tailscale serve em casa e fora; o nome local só em casa. E a página
    não pode mandar usar "Ditar Texto": com a Siri, dá "Ocorreu um erro"."""
    from interfaces.pagina_celular import montar

    html = montar("192.168.1.189", 8765, "T", [], nome_rede="jarvis.local",
                  fora_de_casa="pc.tail1234.ts.net")
    assert "http://pc.tail1234.ts.net:8765/api/falar" in html
    assert "Pedir Entrada" in html
    assert "Não use &ldquo;Ditar Texto&rdquo;" in html


# ------------------------------------------------ modo rápido e prazo (Siri)
def test_rapido_chega_ao_loop(cliente):
    http, app_mod = cliente
    http.post("/api/falar", json={"texto": "oi", "rapido": True, "limite_s": 5},
              headers={"x-jarvis-token": "token-de-teste"})
    assert app_mod._loop_voz.rapido is True


def test_prazo_devolve_o_que_ja_foi_escrito(cliente):
    """A Siri desiste e mostra "Ocorreu um erro". O servidor tem de vencer a
    Siri: no fim do prazo devolve as frases completas que já tiver."""
    http, app_mod = cliente

    def lento(texto, falar=True, rapido=False):
        app_mod._difundir({"tipo": "transcricao", "texto": texto})
        app_mod._difundir({"tipo": "token", "texto": "Einstein foi um físico. "})
        app_mod._difundir({"tipo": "token", "texto": "Nasceu em Ulm e"})
        # ...e a resposta nunca termina dentro do prazo

    app_mod._loop_voz.processar_texto = lento
    r = http.post("/api/falar", json={"texto": "quem foi Einstein", "limite_s": 0.5},
                  headers={"x-jarvis-token": "token-de-teste"})
    assert r.json()["texto"] == 'Einstein foi um físico. Diga "e então" para o resto.'
    assert r.json()["ok"] is False, "cortada pelo prazo não é resposta completa"


def test_prazo_sem_nada_escrito_avisa_em_vez_de_vazio():
    from interfaces.app import _resposta_no_prazo

    assert "pensar" in _resposta_no_prazo("")
    assert _resposta_no_prazo("Olá. Tudo") == 'Olá. Diga "e então" para o resto.'
    assert _resposta_no_prazo("sem ponto nenhum") == \
        'sem ponto nenhum… Diga "e então" para o resto.'


# ------------------------------------------------------------------ o porteiro
# Até aqui só as rotas do celular conferiam o token; o resto do painel — o
# WebSocket inclusive — respondia a qualquer aparelho do Wi-Fi. Estes testes
# percorrem rotas que NUNCA tiveram conferência própria: se passarem, é o
# porteiro que as está segurando.
@pytest.mark.parametrize("metodo,rota", [
    ("get", "/"), ("get", "/api/memoria"), ("get", "/api/agenda"),
    ("post", "/api/agenda"), ("get", "/api/seguranca"), ("get", "/api/voz"),
    ("post", "/api/perfis/qualquer"), ("get", "/rota/que/nao/existe"),
])
def test_rotas_do_painel_exigem_token_de_fora(cliente, metodo, rota):
    http, _ = cliente
    assert getattr(http, metodo)(rota).status_code == 401


def test_websocket_de_fora_sem_token_e_recusado(cliente):
    from starlette.websockets import WebSocketDisconnect

    http, _ = cliente
    with pytest.raises(WebSocketDisconnect) as erro:
        with http.websocket_connect("/ws") as ws:
            ws.receive_json()
    assert erro.value.code == 1008


def test_websocket_de_fora_com_token_entra(cliente):
    http, _ = cliente
    with http.websocket_connect("/ws", headers={"x-jarvis-token": "token-de-teste"}) as ws:
        assert ws.receive_json()["tipo"] in ("estado", "metricas")


@pytest.fixture
def local(cliente):
    """O próprio PC: endereço de origem 127.0.0.1 e Host local."""
    _, app_mod = cliente
    return TestClient(app_mod.app, base_url="http://127.0.0.1:8765",
                      client=("127.0.0.1", 50000)), app_mod


def test_painel_local_entra_sem_token(local):
    http, _ = local
    assert http.get("/api/log").status_code == 200
    with http.websocket_connect("ws://127.0.0.1:8765/ws",
                               headers={"origin": "http://127.0.0.1:8765"}) as ws:
        assert ws.receive_json()["tipo"] in ("estado", "metricas")


def test_site_qualquer_no_navegador_do_pc_e_barrado(local):
    """Qualquer página aberta no navegador deste PC alcança 127.0.0.1. Sem a
    conferência da Origin, um site mandava o JARVIS abrir programas."""
    from starlette.websockets import WebSocketDisconnect

    http, _ = local
    r = http.post("/api/falar", json={"texto": "abre o cmd"},
                  headers={"origin": "https://site-malicioso.example"})
    assert r.status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with http.websocket_connect(
                "ws://127.0.0.1:8765/ws",
                headers={"origin": "https://site-malicioso.example"}) as ws:
            ws.receive_json()


def test_dns_rebinding_e_barrado(cliente):
    """evil.com passa a resolver para 127.0.0.1: a origem e o Host "batem",
    mas o Host não é um nome local."""
    _, app_mod = cliente
    http = TestClient(app_mod.app, base_url="http://evil.example:8765",
                      client=("127.0.0.1", 50000))
    r = http.get("/api/memoria", headers={"origin": "http://evil.example:8765"})
    assert r.status_code == 403


def test_turno_que_falha_responde_logo_ao_celular(cliente):
    """Sem isto, um erro (Ollama fora do prazo) deixava o celular à espera
    até o prazo acabar, e ele recebia "ainda estou a pensar"."""
    http, app_mod = cliente

    def falha(texto, falar=True, rapido=False):
        app_mod._difundir({"tipo": "transcricao", "texto": texto})
        app_mod._difundir({"tipo": "erro", "texto": "ReadTimeout: o Ollama não respondeu"})

    app_mod._loop_voz.processar_texto = falha
    import time as _t

    t0 = _t.time()
    r = http.post("/api/falar", json={"texto": "oi", "limite_s": 8},
                  headers={"x-jarvis-token": "token-de-teste"})
    assert _t.time() - t0 < 3
    # 11/11: quem ouve recebe a frase em português; o erro cru ("ReadTimeout…")
    # fica no registo. E o ok diz a verdade: isto não é uma resposta.
    assert "modelo de linguagem não está a responder" in r.json()["texto"]
    assert "ReadTimeout" not in r.json()["texto"]
    assert r.json()["ok"] is False
    assert any("ReadTimeout" in e["texto"] for e in app_mod._log[-4:])


def test_cookie_e_secure_atras_de_https(cliente):
    """Domínio público (Cloudflare -> Traefik -> JARVIS): o proxy avisa que a
    ligação original era HTTPS, e o cookie não pode viajar em HTTP simples."""
    from core.remoto import criar_codigo

    http, app_mod = cliente
    codigo = criar_codigo(app_mod._cfg.paths.database.parent)
    r = http.get(f"/c/{codigo}", headers={"x-forwarded-proto": "https"})
    assert "secure" in r.headers["set-cookie"].lower()


# ------------------------------------------- resposta que passa do prazo
class _LoopLento(_LoopFalso):
    """Ecoa logo, mas só responde 0,6 s depois — mais do que o prazo."""

    def processar_texto(self, texto, falar=True, rapido=False):
        self.recebidos.append((texto, falar))
        self._app._difundir({"tipo": "transcricao", "texto": texto})

        def depois():
            import time as _t
            _t.sleep(0.6)
            self._app._difundir({"tipo": "resposta", "texto": self._resposta})

        threading.Thread(target=depois, daemon=True).start()


def _lento(cliente):
    http, app_mod = cliente
    app_mod._loop_voz = _LoopLento(app_mod, resposta="Einstein foi um físico.")
    app_mod._atrasado = None
    return http, app_mod


def _falar(http, texto, limite):
    return http.post("/api/falar", json={"texto": texto, "limite_s": limite},
                     headers={"x-jarvis-token": "token-de-teste"}).json()


def test_e_entao_busca_a_resposta_atrasada_sem_recomecar(cliente):
    """Antes: "pergunte de novo" recomeçava do zero e voltava a passar do
    prazo no CPU da VPS. Agora a resposta atrasada fica guardada."""
    http, app_mod = _lento(cliente)
    r = _falar(http, "quem foi Einstein?", 0.2)
    assert r["ok"] is False and "e então" in r["texto"]
    r = _falar(http, "e então?", 3)
    assert r["ok"] is True and r["texto"] == "Einstein foi um físico."
    assert app_mod._loop_voz.recebidos == [("quem foi Einstein?", True)], \
        "não pode gerar a resposta outra vez"


def test_repetir_a_pergunta_tambem_busca_a_atrasada(cliente):
    http, app_mod = _lento(cliente)
    _falar(http, "quem foi Einstein?", 0.2)
    r = _falar(http, "quem foi Einstein?", 3)
    assert r["ok"] is True and r["texto"] == "Einstein foi um físico."
    assert len(app_mod._loop_voz.recebidos) == 1


def test_e_entao_sem_nada_pendente_e_pergunta_normal(cliente):
    http, app_mod = cliente
    app_mod._atrasado = None
    r = _falar(http, "e então?", 3)
    assert app_mod._loop_voz.recebidos == [("e então?", True)]


def test_pergunta_nova_abandona_a_atrasada(cliente):
    """O "deixa de funcionar": a atrasada seguia a ocupar a VPS e cada nova
    pergunta passava também do prazo atrás dela, até a fila encher."""
    http, app_mod = _lento(cliente)
    abandonados = []
    app_mod._loop_voz.abandonar = lambda texto: abandonados.append(texto) or "turno"
    _falar(http, "quem foi Einstein?", 0.2)
    _falar(http, "que horas são?", 0.2)
    assert abandonados == ["quem foi Einstein?"]
    assert app_mod._atrasado["alvo"] == "que horas são?", "só a mais recente fica"


def test_pergunta_recusada_responde_logo_e_nao_fica_pendente(cliente):
    http, app_mod = cliente
    app_mod._atrasado = None
    app_mod._loop_voz.processar_texto = lambda *a, **k: False
    import time as _t
    t0 = _t.monotonic()
    r = _falar(http, "que horas são?", 3)
    assert _t.monotonic() - t0 < 1, "não pode esperar o prazo por nada"
    assert r["ok"] is False and "ocupado" in r["texto"]
    assert app_mod._atrasado is None and not app_mod._aguardando


@pytest.mark.parametrize("cabecalho,pista", [
    ({"x-jarvis-token": "COLAR_TOKEN"}, "COLAR_TOKEN"),
    ({}, "não mandou o token"),
    ({"x-jarvis-token": "outro-token"}, "Token errado"),
])
def test_recusa_explica_no_campo_que_a_siri_mostra(cliente, cabecalho, pista):
    """Visto a 01/10: o atalho ficou com COLAR_TOKEN e a Siri não mostrava
    nada — a resposta só tinha "erro", e o atalho lê "texto"."""
    http, _ = cliente
    r = _de_fora(http, "/api/falar", json={"texto": "oi"}, headers=cabecalho)
    assert r.status_code == 401
    assert pista in r.json()["texto"]


def test_o_app_atalhos_recebe_so_o_texto(cliente):
    """A Siri lia "Texto… erro, ok? True" quando o atalho mostrava tudo."""
    http, _ = cliente
    r = _de_fora(http, "/api/falar", json={"texto": "que horas são", "limite_s": 3},
                 headers={"x-jarvis-token": "token-de-teste",
                          "user-agent": "BackgroundShortcutRunner/5037.109 CFNetwork"})
    assert r.status_code == 200
    assert list(r.json()) == ["texto"]
