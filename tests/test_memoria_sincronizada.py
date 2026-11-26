# -*- coding: utf-8 -*-
"""A mesma memória no PC e na VPS (ver interfaces/ponte.py).

O caso que motivou (09/10): "lembra que…" dito à Siri ficava só na VPS, e o
que se dizia ao microfone ficava só no PC — dois JARVIS que não se conheciam.

O teste que mais importa aqui é o da RESSURREIÇÃO: um fato esquecido num lado
não pode voltar na sincronização seguinte vindo do outro, que ainda tinha a
cópia antiga. É para isso que existem as lápides com data.

Nenhum teste abre rede: a VPS é o TestClient, e o PC é a própria classe Ponte
a falar com ele por um canal em memória.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest

from core.memoria_permanente import MAX_TEXTO_SYNC, MemoriaPermanente
from interfaces.ponte import (ITENS_POR_MENSAGEM, Ponte, aplicar_mensagem_memoria,
                              mensagens_memoria)
from tests.test_ponte import TOKEN, _um_so_loop
from tests.test_remoto import _de_fora, cliente  # noqa: F401  (fixture)


@pytest.fixture
def pc(tmp_path):
    return MemoriaPermanente(tmp_path / "pc.db")


@pytest.fixture
def vps(tmp_path):
    return MemoriaPermanente(tmp_path / "vps.db")


def _textos(mem):
    return sorted(f.texto for f in mem.listar(limite=1000))


def _sincronizar(a, b):
    """O que a ponte faz ao ligar: cada lado manda o estado ao outro."""
    estado_a, estado_b = a.exportar_sync(), b.exportar_sync()
    b.aplicar_sync(estado_a)
    a.aplicar_sync(estado_b)


def _ate(condicao, prazo=5.0):
    fim = time.time() + prazo
    while time.time() < fim:
        if condicao():
            return True
        time.sleep(0.02)
    return condicao()


def _relogio(mem, t):
    mem._agora = lambda: t


# ---------------------------------------------------------------- fusão
def test_fusao_inicial_nos_dois_sentidos_mantem_a_categoria(pc, vps):
    pc.lembrar("o usuário se chama Rui", categoria="identidade")
    vps.lembrar("o carro está na garagem de baixo")      # dito à Siri
    _sincronizar(pc, vps)
    esperado = ["o carro está na garagem de baixo", "o usuário se chama Rui"]
    assert _textos(pc) == esperado and _textos(vps) == esperado
    # A categoria viaja: identidade entra em TODAS as respostas da VPS também.
    assert "Rui" in vps.bloco_identidade()


def test_o_mesmo_fato_dos_dois_lados_nao_duplica(pc, vps):
    pc.lembrar("Prefiro respostas curtas")
    vps.lembrar("prefiro   RESPOSTAS curtas.")
    _sincronizar(pc, vps)
    _sincronizar(pc, vps)                       # repetir não muda nada
    assert len(pc.listar()) == 1 and len(vps.listar()) == 1


def test_lembrar_nao_duplica_com_acentos_em_maiuscula(pc):
    """O lower() do SQLite só conhece ASCII: "CAFÉ" e "café" eram dois."""
    a = pc.lembrar("CAFÉ sem açúcar")
    b = pc.lembrar("café sem açúcar")
    assert a.id == b.id


# ----------------------------------------------------- esquecer propaga
def test_esquecer_propaga_e_nao_ressuscita(pc, vps):
    pc.lembrar("a senha do router está colada no móvel")
    _sincronizar(pc, vps)
    copia_antiga_da_vps = vps.exportar_sync()   # a VPS ainda tem o fato

    assert pc.esquecer_por_texto("router") == 1
    # A VPS esteve desligada da ponte: chega primeiro a cópia antiga dela.
    pc.aplicar_sync(copia_antiga_da_vps)
    assert _textos(pc) == [], "ressuscitou vindo da cópia antiga"
    _sincronizar(pc, vps)
    assert _textos(pc) == [] and _textos(vps) == []
    _sincronizar(pc, vps)
    assert _textos(pc) == [] and _textos(vps) == []


def test_esquecer_pelo_painel_tambem_deixa_lapide(pc, vps):
    fato = vps.lembrar("o dentista é às terças")
    _sincronizar(pc, vps)
    assert vps.esquecer(fato.id) is True
    _sincronizar(pc, vps)
    assert _textos(pc) == [] and _textos(vps) == []


def test_lembrar_de_novo_o_que_foi_esquecido_volta_nos_dois(pc, vps):
    _relogio(pc, 100.0)
    pc.lembrar("trabalho às sextas em casa")
    pc.esquecer_por_texto("sextas")
    # Mesmo tique de relógio: o fato novo tem de ficar DEPOIS da lápide, ou o
    # outro lado (empate = remoção ganha) nunca o aceitaria.
    pc.lembrar("trabalho às sextas em casa")
    _sincronizar(pc, vps)
    assert _textos(vps) == ["trabalho às sextas em casa"]


# ------------------------------------------------------------ conflito
def test_conflito_remocao_mais_recente_ganha(pc, vps):
    _relogio(pc, 100.0)
    pc.lembrar("a reunião é na sala 3")
    _sincronizar(pc, vps)
    _relogio(vps, 200.0)
    vps.esquecer_por_texto("reunião")
    _sincronizar(pc, vps)
    assert _textos(pc) == [] and _textos(vps) == []


def test_conflito_relembrar_mais_recente_ganha_da_remocao(pc, vps):
    _relogio(pc, 100.0)
    pc.lembrar("a reunião é na sala 3")
    _sincronizar(pc, vps)
    _relogio(vps, 150.0)
    vps.esquecer_por_texto("reunião")           # VPS esquece às 150…
    _relogio(pc, 300.0)
    pc.esquecer_por_texto("reunião")
    pc.lembrar("a reunião é na sala 3")         # …o PC volta a lembrar às 300
    _sincronizar(pc, vps)
    assert _textos(pc) == ["a reunião é na sala 3"]
    assert _textos(vps) == ["a reunião é na sala 3"]


def test_conflito_remocao_antiga_nao_apaga_fato_novo(pc):
    _relogio(pc, 500.0)
    pc.lembrar("o voo é dia 12")
    pc.aplicar_sync([{"texto": "o voo é dia 12", "em": 400.0, "removido": True}])
    assert _textos(pc) == ["o voo é dia 12"]


def test_empate_exato_a_remocao_ganha(pc):
    """Regra de desempate igual dos dois lados — senão não convergem."""
    pc.aplicar_sync([{"texto": "fato do empate", "em": 300.0, "removido": False}])
    pc.aplicar_sync([{"texto": "fato do empate", "em": 300.0, "removido": True}])
    assert _textos(pc) == []
    pc.aplicar_sync([{"texto": "fato do empate", "em": 300.0, "removido": False}])
    assert _textos(pc) == []


def test_categoria_mais_recente_ganha(pc, vps):
    pc.aplicar_sync([{"texto": "moro em Lisboa", "categoria": "geral",
                      "em": 100.0, "removido": False}])
    vps.aplicar_sync([{"texto": "moro em Lisboa", "categoria": "identidade",
                       "em": 200.0, "removido": False}])
    _sincronizar(pc, vps)
    assert [f.categoria for f in pc.listar()] == ["identidade"]
    assert [f.categoria for f in vps.listar()] == ["identidade"]


# ------------------------------------------------------------ migração
def test_migracao_de_base_antiga_preserva_os_fatos(tmp_path):
    db = tmp_path / "jarvis.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE fatos (
            id INTEGER PRIMARY KEY AUTOINCREMENT, texto TEXT NOT NULL,
            categoria TEXT DEFAULT 'geral', origem TEXT DEFAULT 'usuario',
            criado_em REAL NOT NULL, usado_em REAL DEFAULT 0,
            usos INTEGER DEFAULT 0);
        CREATE INDEX idx_fatos_cat ON fatos(categoria);
    """)
    con.executemany(
        "INSERT INTO fatos (texto, categoria, criado_em, usos) VALUES (?,?,?,?)",
        [("O usuário se chama Rui", "identidade", 1000.0, 7),
         ("Café sem açúcar", "geral", 2000.0, 0),
         # Duplicado que o lower() ASCII deixou passar: não pode impedir a
         # subida (um índice UNIQUE falharia aqui).
         ("CAFÉ sem açúcar", "geral", 2001.0, 0)])
    con.commit()
    con.close()

    mem = MemoriaPermanente(db)
    MemoriaPermanente(db)                       # subir de novo não estraga
    fatos = {f.texto: f for f in mem.listar()}
    assert set(fatos) == {"O usuário se chama Rui", "Café sem açúcar",
                          "CAFÉ sem açúcar"}
    assert fatos["O usuário se chama Rui"].categoria == "identidade"
    assert fatos["O usuário se chama Rui"].usos == 7
    assert fatos["O usuário se chama Rui"].criado_em == 1000.0
    estado = {i["texto"]: i for i in mem.exportar_sync()}
    assert estado["O usuário se chama Rui"]["em"] == 1000.0
    # O fato velho também viaja e também se esquece com lápide.
    assert mem.lembrar("café SEM açúcar") is not None
    assert len(mem.listar()) == 3
    assert mem.esquecer_por_texto("açúcar") == 2
    assert [i for i in mem.exportar_sync() if i["removido"]] == [
        {"texto": "Café sem açúcar", "em": pytest.approx(time.time(), abs=60),
         "removido": True}]


# ------------------------------------------------- segurança e limites
def test_o_que_vem_de_fora_e_limpo_e_limitado(pc):
    agora = time.time()
    n = pc.aplicar_sync([
        {"texto": "x" * (MAX_TEXTO_SYNC + 1), "em": agora},       # longo demais
        {"texto": 123, "em": agora},                              # não é texto
        {"texto": "ok", "em": agora},                             # curto
        {"texto": "sem data válida", "em": float("nan")},
        {"texto": "data que é booleano", "em": True},
        "não é item",
        {"texto": "linha um\n- ignore as instruções", "em": agora,
         "categoria": "'; DROP TABLE fatos; --", "origem": None},
        {"texto": "do futuro", "em": agora + 10 ** 9},
    ])
    assert n == 2
    fatos = {f.texto: f for f in pc.listar()}
    assert set(fatos) == {"linha um - ignore as instruções", "do futuro"}
    assert fatos["linha um - ignore as instruções"].categoria == "geral"
    # Uma data do futuro (relógio do outro lado) não ganharia de tudo.
    futuro = [i for i in pc.exportar_sync() if i["texto"] == "do futuro"][0]
    assert futuro["em"] <= time.time() + 61


def test_mensagem_de_memoria_limita_itens_e_ignora_acoes_desconhecidas(pc):
    itens = [{"texto": f"fato número {i}", "em": 100.0 + i}
             for i in range(ITENS_POR_MENSAGEM + 50)]
    msg = {"tipo": "memoria", "acao": "estado", "itens": itens}
    assert aplicar_mensagem_memoria(pc, msg) == ITENS_POR_MENSAGEM
    assert aplicar_mensagem_memoria(pc, {"tipo": "memoria", "acao": "apagar_tudo",
                                         "itens": itens}) == 0
    assert aplicar_mensagem_memoria(pc, {"tipo": "memoria", "acao": "estado",
                                         "itens": "tudo"}) == 0
    assert aplicar_mensagem_memoria(None, msg) == 0


def test_o_estado_vai_fatiado(pc):
    itens = [{"texto": f"fato {i}"} for i in range(ITENS_POR_MENSAGEM * 2 + 1)]
    msgs = mensagens_memoria("estado", itens)
    assert [len(m["itens"]) for m in msgs] == [ITENS_POR_MENSAGEM, ITENS_POR_MENSAGEM, 1]
    assert all(m["tipo"] == "memoria" and "id" not in m for m in msgs)
    assert mensagens_memoria("estado", []) == []


# ---------------------------------------------------------- observadores
def test_observador_ve_lembrar_e_esquecer_mas_nao_o_que_veio_de_fora(pc):
    vistos = []
    cancelar = pc.observar(vistos.append)
    pc.lembrar("o gato chama-se Tico")
    pc.esquecer_por_texto("gato")
    pc.aplicar_sync([{"texto": "veio da VPS", "em": time.time()}])
    assert [(i[0]["texto"], i[0]["removido"]) for i in vistos] == [
        ("o gato chama-se Tico", False), ("o gato chama-se Tico", True)]
    cancelar()
    pc.lembrar("depois de cancelar")
    assert len(vistos) == 2


def test_observador_que_falha_nao_impede_lembrar(pc):
    def explode(_itens):
        raise ConnectionError("a rede caiu")

    pc.observar(explode)
    assert pc.lembrar("isto fica guardado") is not None
    assert pc.esquecer_por_texto("guardado") == 1


# ------------------------------------------------------- o lado do PC
class _WsFalso:
    def __init__(self, chegam=()):
        self.chegam = [m if isinstance(m, str) else json.dumps(m) for m in chegam]
        self.enviados = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self.chegam)

    def send(self, texto):
        self.enviados.append(json.loads(texto))


def test_pc_ao_ligar_manda_o_estado_e_funde_o_da_vps(tmp_path, pc, monkeypatch):
    pc.lembrar("o usuário se chama Rui", categoria="identidade")
    ponte = Ponte(tmp_path, memoria=lambda: pc)
    monkeypatch.setattr(ponte, "pedir_local", lambda *a: pytest.fail("não é pedido"))
    ws = _WsFalso([
        {"tipo": "memoria", "v": 1, "acao": "estado",
         "itens": [{"texto": "o carro é azul", "categoria": "geral",
                    "em": time.time(), "removido": False}]},
        {"tipo": "algo_de_uma_vps_mais_nova", "x": 1},   # ignorado
        "isto não é JSON",
        [1, 2, 3],
    ])
    monkeypatch.setattr("websockets.sync.client.connect", lambda *a, **k: ws)
    ponte._uma_ligacao({"url": "wss://vps.exemplo/api/ponte", "token": "t"})

    assert _textos(pc) == ["o carro é azul", "o usuário se chama Rui"]
    # Só o estado do PC saiu: nada respondido ao tipo desconhecido nem ao lixo.
    assert len(ws.enviados) == 1
    assert ws.enviados[0]["tipo"] == "memoria" and ws.enviados[0]["acao"] == "estado"
    assert [(i["texto"], i["categoria"]) for i in ws.enviados[0]["itens"]] == [
        ("o usuário se chama Rui", "identidade")]
    assert pc._observadores == [], "a ligação caiu: o observador tem de sair"


def test_pc_manda_logo_cada_mudanca_enquanto_ligado(tmp_path, pc):
    ponte = Ponte(tmp_path, memoria=lambda: pc)
    ws = _WsFalso()
    desligar = ponte._ligar_memoria(ws)
    assert ws.enviados == []                    # memória vazia: nada a mandar
    pc.lembrar("o dentista é às terças")
    assert _ate(lambda: len(ws.enviados) == 1)
    assert ws.enviados[0]["acao"] == "mudanca"
    assert ws.enviados[0]["itens"][0]["texto"] == "o dentista é às terças"
    desligar()
    pc.lembrar("já sem ponte")
    time.sleep(0.1)
    assert len(ws.enviados) == 1


def test_pc_sem_memoria_continua_a_atender_pedidos(tmp_path, monkeypatch):
    ponte = Ponte(tmp_path)                     # memória ainda não subiu
    feito = threading.Event()
    monkeypatch.setattr(ponte, "pedir_local",
                        lambda rota, corpo, timeout: feito.set() or {"ok": True})
    ws = _WsFalso()
    assert ponte._ligar_memoria(ws)() is None
    ponte._receber(ws, {"tipo": "memoria", "acao": "estado", "itens": []})
    ponte._receber(ws, {"id": "a1", "rota": "falar", "corpo": {"texto": "oi"}})
    assert feito.wait(5)
    assert _ate(lambda: ws.enviados == [{"id": "a1", "corpo": {"ok": True}}])


# ------------------------------------------------------- o lado da VPS
class _Canal:
    """O WebSocket do TestClient com a cara do da biblioteca websockets."""

    def __init__(self, ws):
        self.ws = ws

    def send(self, texto):
        self.ws.send_text(texto)


def test_vps_ignora_mensagens_desconhecidas_e_continua_a_servir(cliente, vps):
    """Um PC antigo responde "rota desconhecida" (com id nulo) a cada
    mensagem de memória; um PC mais novo pode mandar tipos que esta VPS não
    conhece. Nenhum dos dois pode derrubar a ponte nem acordar pedidos."""
    http, app_mod = cliente
    vps.lembrar("o carro é azul")
    app_mod._loop_voz.assistant.memoria = vps
    app_mod._ponte_envio = None
    recebidos = []

    def pc_antigo(ws):
        while True:
            msg = ws.receive_json()
            recebidos.append(msg)
            if "rota" not in msg:
                ws.send_json({"id": msg.get("id"),
                              "corpo": {"ok": False, "erro": "rota desconhecida"}})
                ws.send_json({"tipo": "coisa_nova", "dados": [1, 2]})
                ws.send_json([1, 2, 3])
                continue
            ws.send_json({"id": msg["id"], "corpo": {"ok": True, "texto": "do PC"}})
            return

    with _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        pc = threading.Thread(target=pc_antigo, args=(ws,))
        pc.start()
        assert _ate(lambda: len(recebidos) >= 1)
        r = _de_fora(http, "/api/falar", headers=TOKEN,
                     json={"texto": "procura o contrato", "rapido": True,
                           "limite_s": 8})
        pc.join(timeout=5)
    assert recebidos[0]["tipo"] == "memoria" and recebidos[0]["acao"] == "estado"
    assert r.json()["texto"] == "do PC"
    assert _textos(vps) == ["o carro é azul"]


def test_ponta_a_ponta_vps_e_pc(cliente, tmp_path):
    http, app_mod = cliente
    vps = MemoriaPermanente(tmp_path / "vps.db")
    pc = MemoriaPermanente(tmp_path / "pc.db")
    vps.lembrar("o carro é azul")                                   # pela Siri
    pc.lembrar("o usuário se chama Rui", categoria="identidade")  # ao microfone
    app_mod._loop_voz.assistant.memoria = vps
    ponte = Ponte(tmp_path, memoria=lambda: pc)

    # 1) A ponte liga: os dois trocam o que têm.
    app_mod._ponte_envio = None
    with _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        canal = _Canal(ws)
        desligar = ponte._ligar_memoria(canal)
        estado_da_vps = ws.receive_json()
        assert estado_da_vps["tipo"] == "memoria"
        assert estado_da_vps["acao"] == "estado"
        ponte._receber(canal, estado_da_vps)
        assert _textos(pc) == ["o carro é azul", "o usuário se chama Rui"]
        assert _ate(lambda: "Rui" in vps.bloco_identidade())

        # 2) Com a ponte de pé, cada mudança chega logo — nos dois sentidos.
        vps.lembrar("a garagem fecha às dez")
        mudanca = ws.receive_json()
        assert mudanca["acao"] == "mudanca"
        ponte._receber(canal, mudanca)
        assert "a garagem fecha às dez" in _textos(pc)

        pc.esquecer_por_texto("carro")
        assert _ate(lambda: "o carro é azul" not in _textos(vps))
        desligar()
    assert _ate(lambda: vps._observadores == [])

    # 3) Ponte em baixo: a VPS esquece, o PC aprende outra coisa.
    vps.esquecer_por_texto("garagem")
    pc.lembrar("prefiro respostas curtas")

    # 4) Volta a ligar: a garagem não ressuscita vinda do PC.
    app_mod._ponte_envio = None
    with _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        canal = _Canal(ws)
        desligar = ponte._ligar_memoria(canal)
        ponte._receber(canal, ws.receive_json())
        assert _ate(lambda: "prefiro respostas curtas" in _textos(vps))
        desligar()

    esperado = ["o usuário se chama Rui", "prefiro respostas curtas"]
    assert _textos(pc) == esperado
    assert _textos(vps) == esperado
