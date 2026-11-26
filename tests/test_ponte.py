"""Ponte PC ⇄ VPS: a Siri pela VPS chega ao PC (ver interfaces/ponte.py).

Visto a 01/10: pela Siri, "procura o contrato" e "modo de transcrição" não
podiam funcionar — o pedido chegava à VPS, que não tem os arquivos nem o
teclado do PC.
"""
from __future__ import annotations

import json
import threading
import asyncio
from contextlib import contextmanager

import pytest

from tests.test_remoto import _de_fora, cliente  # noqa: F401  (fixture)

TOKEN = {"x-jarvis-token": "token-de-teste"}


def test_pedido_para_pc_desligado_falha_sem_esperar_o_prazo(cliente):
    """Queda da ponte não pode prender a Siri até expirar o timeout inteiro."""
    _http, app_mod = cliente

    class _Ws:
        async def send_json(self, _msg):
            return None

    async def verificar():
        ws = _Ws()
        app_mod._ponte = ws
        app_mod._ponte_envio = asyncio.Lock()
        pedido = asyncio.create_task(app_mod._pedir_ao_pc("falar", {}, prazo=30))
        await asyncio.sleep(0)
        assert app_mod._ponte_pedidos
        app_mod._falhar_pedidos_da_ponte(ws)
        return await pedido

    assert asyncio.run(verificar()) is None


@contextmanager
def _um_so_loop(http, app_mod):
    """Como em produção: a ponte e o pedido da Siri no MESMO event loop. Fora
    de um `with`, o TestClient abre um loop por pedido, e o WebSocket da ponte
    ficaria preso ao loop de outro pedido. O arranque (aquecer modelos) é
    saltado deixando o loop de voz a None enquanto se entra."""
    voz = app_mod._loop_voz
    app_mod._loop_voz = None
    with http:
        app_mod._loop_voz = voz
        try:
            yield
        finally:
            app_mod._loop_voz = None
    app_mod._loop_voz = voz


def _pc_falso(ws, respostas, recebidos):
    """Faz de PC: responde a cada pedido reencaminhado pela VPS."""
    for resposta in respostas:
        msg = ws.receive_json()
        recebidos.append(msg)
        ws.send_json({"id": msg["id"], "corpo": resposta})


def test_com_o_pc_ligado_a_siri_e_respondida_pelo_pc(cliente):
    http, app_mod = cliente
    recebidos = []
    with _um_so_loop(http, app_mod), http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        pc = threading.Thread(target=_pc_falso, args=(
            ws, [{"ok": True, "texto": "Achei 2 arquivos: contrato.pdf…"}], recebidos))
        pc.start()
        r = _de_fora(http, "/api/falar", headers=TOKEN,
                     json={"texto": "procura o contrato", "rapido": True, "limite_s": 8})
        pc.join(timeout=5)
    assert r.json()["texto"].startswith("Achei 2 arquivos")
    assert recebidos[0]["rota"] == "falar"
    assert recebidos[0]["corpo"]["texto"] == "procura o contrato"
    # O PC responde dentro de um prazo MENOR, para sobrar ida e volta.
    assert recebidos[0]["corpo"]["limite_s"] < 8
    assert app_mod._loop_voz.recebidos == [], "a VPS não pode responder também"


def test_sem_pc_a_vps_responde_sozinha(cliente):
    http, app_mod = cliente
    assert app_mod._ponte is None
    r = _de_fora(http, "/api/falar", headers=TOKEN, json={"texto": "que horas são"})
    assert r.json()["texto"] == "são vinte e duas horas"


def test_a_tv_pela_siri_vai_para_o_pc(cliente):
    http, app_mod = cliente
    recebidos = []
    with _um_so_loop(http, app_mod), http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        pc = threading.Thread(target=_pc_falso, args=(
            ws, [{"ok": True, "texto": "TV da sala sem som"}], recebidos))
        pc.start()
        r = _de_fora(http, "/api/casa", headers=TOKEN, json={"verbo": "mudo"})
        pc.join(timeout=5)
    assert r.json()["texto"] == "TV da sala sem som"
    assert recebidos[0]["rota"] == "casa"


def test_a_ponte_exige_o_token(cliente):
    http, _ = cliente
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with http.websocket_connect("/api/ponte") as ws:
            ws.receive_json()


def test_parear_troca_o_codigo_pelo_token(cliente):
    http, app_mod = cliente
    from core.remoto import criar_codigo

    pasta = app_mod._cfg.paths.database.parent
    codigo = criar_codigo(pasta)
    assert _de_fora(http, "/api/ponte/parear", json={"codigo": "000000"}).status_code == 401
    r = _de_fora(http, "/api/ponte/parear", json={"codigo": codigo})
    assert r.status_code == 200 and r.json()["token"] == "token-de-teste"
    # Uso único.
    assert _de_fora(http, "/api/ponte/parear", json={"codigo": codigo}).status_code == 401


# ---------------------------------------------------------- o lado do PC
class _WsFalso:
    def __init__(self):
        self.enviados = []

    def send(self, texto):
        self.enviados.append(json.loads(texto))


def test_o_pc_atende_pelo_proprio_localhost(tmp_path, monkeypatch):
    from interfaces.ponte import Ponte

    p = Ponte(tmp_path, porta_local=8765)
    pedidos = []
    monkeypatch.setattr(p, "pedir_local", lambda rota, corpo, timeout:
                        pedidos.append((rota, corpo)) or {"ok": True, "texto": "feito"})
    ws = _WsFalso()
    p._atender(ws, {"id": "abc", "rota": "falar", "corpo": {"texto": "transcrever"}})
    assert pedidos == [("/api/falar", {"texto": "transcrever"})]
    assert ws.enviados == [{"id": "abc", "corpo": {"ok": True, "texto": "feito"}}]


def test_rota_que_nao_existe_nao_chega_ao_pc(tmp_path, monkeypatch):
    """A VPS só pode pedir o que o celular já podia: falar e a TV."""
    from interfaces.ponte import Ponte

    p = Ponte(tmp_path)
    monkeypatch.setattr(p, "pedir_local", lambda *a: pytest.fail("não podia"))
    ws = _WsFalso()
    p._atender(ws, {"id": "x", "rota": "desligar", "corpo": {}})
    assert ws.enviados[0]["corpo"]["ok"] is False


def test_parear_grava_a_ponte_sem_mostrar_o_token(tmp_path, monkeypatch):
    import io

    from interfaces import ponte

    class _Resposta(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(ponte.urllib.request, "urlopen", lambda req, timeout=0: _Resposta(
        json.dumps({"ok": True, "token": "abcdefghijk-segredo"}).encode()))
    ok, msg = ponte.parear(tmp_path, "https://jarvis.exemplo.com", "123456")
    assert ok and "segredo" not in msg
    assert ponte.ler(tmp_path) == {"url": "wss://jarvis.exemplo.com/api/ponte",
                                   "token": "abcdefghijk-segredo"}


# ------------------------------------------- PC desligado: a VPS não finge
@pytest.mark.parametrize("pedido,rotulo", [
    ("abre a calculadora", "abrir programas"),
    ("a TV está ligada?", "a TV"),
    ("Jarvis, modo ditado", "o ditado"),
    ("procura pdf desta semana", "procurar arquivos"),
    # "vai chover amanhã?" a VPS já responde ela mesma (core/info_agora.py);
    # o resultado de um jogo continua a ser pesquisa.
    ("quanto ficou o jogo do Benfica?", "pesquisar na internet"),
    ("notícias do Benfica", "pesquisar na internet"),
    ("Jarvis, mensagem para Tiago", "mensagens"),
])
def test_sem_pc_a_vps_diz_que_precisa_do_pc(cliente, pedido, rotulo):
    """Visto a 01/10 com o PC fora: "abre a calculadora" -> "Vou abrir a
    calculadora."; "a TV está ligada?" -> "A TV está ligada." — inventado."""
    http, app_mod = cliente

    class _Audio:
        habilitado = False

    app_mod._cfg.audio = _Audio()
    try:
        r = _de_fora(http, "/api/falar", headers=TOKEN, json={"texto": pedido})
    finally:
        del app_mod._cfg.audio
    assert rotulo in r.json()["texto"] and "preciso do PC" in r.json()["texto"]
    assert app_mod._loop_voz.recebidos == [], "nem chegou ao modelo"


def test_sem_pc_a_conversa_continua_na_vps(cliente):
    http, app_mod = cliente

    class _Audio:
        habilitado = False

    app_mod._cfg.audio = _Audio()
    try:
        r = _de_fora(http, "/api/falar", headers=TOKEN,
                     json={"texto": "quem pintou a Mona Lisa?"})
    finally:
        del app_mod._cfg.audio
    assert "preciso do PC" not in r.json()["texto"]
    assert app_mod._loop_voz.recebidos


def test_no_pc_nada_e_recusado(cliente):
    """O PC TEM estas funções: a recusa é só da VPS."""
    http, app_mod = cliente
    r = _de_fora(http, "/api/falar", headers=TOKEN, json={"texto": "abre a calculadora"})
    assert "preciso do PC" not in r.json()["texto"]


# ------------------------------------------- ligação mais resistente (18/10)
def test_queda_de_uma_ligacao_que_esteve_de_pe_volta_ja(tmp_path, monkeypatch):
    """A queda (1006/1011) chega como exceção; não pode fazer a espera
    crescer até 60 s como as falhas seguidas."""
    import interfaces.ponte as ponte_mod

    (tmp_path / ponte_mod.ARQUIVO).write_text(
        '{"url": "wss://vps.exemplo/api/ponte", "token": "t"}', encoding="utf-8")
    p = ponte_mod.Ponte(tmp_path)
    esperas, chamadas = [], []

    def ligar(cfg):
        chamadas.append(1)
        p._chegou_a_ligar = True               # esteve de pé e caiu
        raise ConnectionError("1006")

    def esperar(segundos):
        esperas.append(segundos)
        if len(esperas) >= 5:
            p._parar.set()
        return p._parar.is_set()

    monkeypatch.setattr(p, "_ligar", ligar)
    monkeypatch.setattr(p._parar, "wait", esperar)
    p._laco()
    assert esperas == [ponte_mod.ESPERA_MIN_S] * 5


def test_falhas_seguidas_continuam_a_esperar_mais(tmp_path, monkeypatch):
    import interfaces.ponte as ponte_mod

    (tmp_path / ponte_mod.ARQUIVO).write_text(
        '{"url": "wss://vps.exemplo/api/ponte", "token": "t"}', encoding="utf-8")
    p = ponte_mod.Ponte(tmp_path)
    esperas = []

    def esperar(segundos):
        esperas.append(segundos)
        if len(esperas) >= 4:
            p._parar.set()
        return p._parar.is_set()

    monkeypatch.setattr(p, "_ligar", lambda cfg: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(p._parar, "wait", esperar)
    p._laco()
    assert esperas == [2.0, 4.0, 8.0, 16.0]


def test_dns_em_baixo_liga_pelo_ultimo_ip(tmp_path, monkeypatch):
    import socket

    import interfaces.ponte as ponte_mod

    p = ponte_mod.Ponte(tmp_path)
    tentativas = []

    def uma(cfg, ip=None):
        tentativas.append(ip)
        if ip is None:
            raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(p, "_uma_ligacao", uma)
    with pytest.raises(socket.gaierror):
        p._ligar({})                           # sem IP conhecido: falha honesta
    p._ultimo_ip = "203.0.113.7"
    p._ligar({})
    assert tentativas == [None, None, "203.0.113.7"]
