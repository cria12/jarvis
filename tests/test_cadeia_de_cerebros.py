"""Cadeia de cérebros e ponte estável (11/11).

O QUE SE VIU: o 1.º turno do PC levou 20,7 s (RAM a paginar), o PC devolveu
"Ainda estou a pensar…" e a VPS passou isso à Siri — com um modelo dela pronto
a responder em segundos. E a ponte caía com 1006 de minuto a minuto, sempre
num múltiplo de 25 s (o intervalo do ping).

O QUE SE PROVA AQUI: o caminho da resposta nunca fica calado (PC → VPS →
frase honesta), não há duas respostas, a VPS não finge o que é do PC, e as
quedas da ponte contam-se. Nada disto toca na rede: o PC é um dublê do outro
lado do WebSocket do TestClient, e a única ligação real é em loopback.
"""
from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager

import pytest

from tests.test_ponte import TOKEN, _um_so_loop
from tests.test_remoto import _de_fora, cliente  # noqa: F401  (fixture)

PERGUNTA = "quem pintou a Mona Lisa?"
DA_VPS = "são vinte e duas horas"            # a resposta do _LoopFalso


@contextmanager
def _como_vps(app_mod):
    """Modo servidor (sem áudio): este JARVIS é a VPS."""
    class _Audio:
        habilitado = False

    app_mod._cfg.audio = _Audio()
    try:
        yield
    finally:
        del app_mod._cfg.audio


@pytest.fixture
def prazos_curtos(monkeypatch, cliente):  # noqa: F811
    """O PC tem 0,3 s para responder: o teste de um PC lento não leva 3,5 s."""
    _http, app_mod = cliente
    monkeypatch.setattr(app_mod, "PRAZO_PC_MIN_S", 0.3)
    monkeypatch.setenv("JARVIS_RESERVA_VPS_S", "7.9")
    return cliente


def _pc(ws, respostas, recebidos):
    """Faz de PC: guarda tudo o que a VPS manda e responde aos pedidos pela
    ordem de `respostas` (None = fica calado, como um PC a paginar)."""
    respostas = list(respostas)
    try:
        while True:
            msg = ws.receive_json()
            recebidos.append(msg)
            if "id" in msg and respostas:
                resposta = respostas.pop(0)
                if resposta is not None:
                    ws.send_json({"id": msg["id"], "corpo": resposta})
    except Exception:
        pass                                   # a ligação fechou: fim do teste


def _com_pc(http, app_mod, respostas):
    """(ws, recebidos) com um PC dublê a atender numa thread."""
    recebidos: list = []
    ws = http.websocket_connect("/api/ponte", headers=TOKEN)
    return ws, recebidos, respostas


def _perguntar(http, texto=PERGUNTA, limite=8, **extra):
    return _de_fora(http, "/api/falar", headers=TOKEN,
                    json={"texto": texto, "rapido": True, "falar": False,
                          "limite_s": limite, **extra})


def _esperar(condicao, prazo=3.0):
    fim = time.time() + prazo
    while time.time() < fim:
        if condicao():
            return True
        time.sleep(0.02)
    return condicao()


def _linhas(app_mod, trecho):
    return [e["texto"] for e in app_mod._log if trecho in e["texto"]]


# ------------------------------------------------------------ PC a tempo
def test_pc_rapido_responde_o_pc_e_a_vps_fica_calada(cliente):  # noqa: F811
    http, app_mod = cliente
    recebidos: list = []
    with _como_vps(app_mod), _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        threading.Thread(target=_pc, daemon=True, args=(
            ws, [{"ok": True, "texto": "Leonardo da Vinci."}], recebidos)).start()
        r = _perguntar(http)
    corpo = r.json()
    assert corpo["texto"] == "Leonardo da Vinci.", "sem prefixo: o PC respondeu"
    assert corpo["ok"] is True and corpo["respondeu"] == "pc"
    assert r.headers["x-jarvis-respondeu"] == "pc"
    assert app_mod._loop_voz.recebidos == [], "a VPS não pode responder também"
    # Com limite 8, o PC tem 3,5 s e ficam 4,5 s para a VPS.
    assert 2.5 <= recebidos[0]["corpo"]["limite_s"] <= 3.5
    assert not [m for m in recebidos if m.get("tipo") == "abandonar"]
    assert _linhas(app_mod, "respondeu: pc")


def test_prazo_do_pc_deixa_tempo_a_vps():
    from interfaces import app as app_mod

    assert app_mod._prazo_do_pc(8) == pytest.approx(3.5)      # Siri
    assert app_mod._prazo_do_pc(40) == pytest.approx(35.5)    # WhatsApp: sem pressa
    # Um limite pequeno não deixa o PC sem hipótese nenhuma.
    assert app_mod._prazo_do_pc(3) == app_mod.PRAZO_PC_MIN_S


# ------------------------------------------------------------- PC lento
def test_pc_lento_a_vps_responde_e_o_pc_larga_o_turno(prazos_curtos):
    """O caso de 11/11: o PC a paginar não responde no prazo dele."""
    http, app_mod = prazos_curtos
    recebidos: list = []
    with _como_vps(app_mod), _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        threading.Thread(target=_pc, daemon=True,
                         args=(ws, [None], recebidos)).start()
        t0 = time.time()
        r = _perguntar(http)
        demorou = time.time() - t0
        assert _esperar(lambda: any(m.get("tipo") == "abandonar" for m in recebidos))
    corpo = r.json()
    assert corpo["texto"] == "Sem o PC: " + DA_VPS
    assert corpo["ok"] is True and corpo["respondeu"] == "vps"
    assert demorou < 3, "não esperou o limite inteiro pelo PC"
    assert len(app_mod._loop_voz.recebidos) == 1, "uma resposta só"
    largar = [m for m in recebidos if m.get("tipo") == "abandonar"]
    assert largar == [{"tipo": "abandonar", "texto": PERGUNTA}]
    assert _linhas(app_mod, "respondeu: vps") and "não respondeu a tempo" in \
        _linhas(app_mod, "respondeu: vps")[-1]


def test_resposta_atrasada_do_pc_nao_vira_segunda_resposta(prazos_curtos):
    http, app_mod = prazos_curtos
    recebidos: list = []

    def pc_atrasado(ws):
        primeiro = ws.receive_json()
        recebidos.append(primeiro)
        recebidos.append(ws.receive_json())            # o "abandonar"
        ws.send_json({"id": primeiro["id"],
                      "corpo": {"ok": True, "texto": "resposta velha do PC"}})
        segundo = ws.receive_json()
        recebidos.append(segundo)
        ws.send_json({"id": segundo["id"], "corpo": {"ok": True, "texto": "nova"}})

    with _como_vps(app_mod), _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        pc = threading.Thread(target=pc_atrasado, args=(ws,), daemon=True)
        pc.start()
        r1 = _perguntar(http)
        r2 = _perguntar(http, "e a Gioconda, onde está?")
        pc.join(timeout=5)
    assert r1.json()["texto"] == "Sem o PC: " + DA_VPS
    # A resposta velha não acordou o pedido seguinte.
    assert r2.json()["texto"] == "nova" and r2.json()["respondeu"] == "pc"


# ------------------------------------------------ PC responde, mas não é resposta
@pytest.mark.parametrize("do_pc", [
    {"ok": False, "texto": "Ainda estou a pensar. Diga \"e então\" daqui a uns segundos.",
     "erro": "prazo esgotado"},
    {"ok": False, "texto": "Não consigo responder agora: o modelo de linguagem "
                           "não está a responder. Tente de novo daqui a pouco."},
    {"ok": False, "erro": "o PC falhou: URLError"},
    {"ok": True, "texto": ""},
])
def test_pc_com_ok_falso_ou_erro_a_vps_responde(cliente, do_pc):  # noqa: F811
    http, app_mod = cliente
    recebidos: list = []
    with _como_vps(app_mod), _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        threading.Thread(target=_pc, daemon=True,
                         args=(ws, [do_pc], recebidos)).start()
        r = _perguntar(http)
        assert _esperar(lambda: any(m.get("tipo") == "abandonar" for m in recebidos))
    corpo = r.json()
    assert corpo["texto"] == "Sem o PC: " + DA_VPS
    assert corpo["respondeu"] == "vps" and corpo["ok"] is True
    assert "Ainda estou a pensar" not in corpo["texto"]


def test_turno_do_pc_que_falha_chega_com_ok_falso(cliente):  # noqa: F811
    """A guarda é estrutural: o aviso de um turno falhado ou interrompido não
    é resposta, e é o `ok` — não o texto — que o diz à VPS."""
    http, app_mod = cliente

    def interrompido(texto, falar=True, rapido=False):
        app_mod._difundir({"tipo": "transcricao", "texto": texto})
        app_mod._difundir({"tipo": "interrompido"})

    app_mod._loop_voz.processar_texto = interrompido
    corpo = _perguntar(http).json()
    assert corpo["ok"] is False and "interrompido" in corpo["texto"]
    assert corpo["respondeu"] == "pc"            # sem modo servidor: é o PC


# ------------------------------------------------- o que só o PC sabe fazer
def test_pedido_do_pc_com_pc_lento_nao_e_fingido_pela_vps(cliente, monkeypatch):  # noqa: F811
    http, app_mod = cliente
    monkeypatch.setattr(app_mod, "FOLGA_PONTE_S", 0.1)
    recebidos: list = []
    with _como_vps(app_mod), _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        threading.Thread(target=_pc, daemon=True,
                         args=(ws, [None], recebidos)).start()
        r = _perguntar(http, "abre a calculadora", limite=2)
    corpo = r.json()
    assert "abrir programas" in corpo["texto"] and "preciso do PC" in corpo["texto"]
    assert "não respondeu a tempo" in corpo["texto"]
    assert corpo["ok"] is False and corpo["respondeu"] == "vps"
    assert app_mod._loop_voz.recebidos == [], "o modelo da VPS nem foi chamado"
    assert not corpo["texto"].startswith("Sem o PC"), "a frase já o diz"
    # O turno do PC NÃO é largado: a calculadora pode estar a abrir.
    assert not [m for m in recebidos if m.get("tipo") == "abandonar"]


def test_pedido_do_pc_passa_o_que_o_pc_disse_mesmo_incompleto(cliente):  # noqa: F811
    """"Ainda estou a pensar… diga 'e então'" do PC é verdade, e o "e então"
    vai buscar o resto ao PC — a VPS não o troca por uma resposta inventada."""
    http, app_mod = cliente
    recebidos: list = []
    aviso = "Ainda estou a pensar. Diga \"e então\" daqui a uns segundos."
    with _como_vps(app_mod), _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        threading.Thread(target=_pc, daemon=True, args=(
            ws, [{"ok": False, "texto": aviso}], recebidos)).start()
        r = _perguntar(http, "procura pdf desta semana")
    corpo = r.json()
    assert corpo["texto"] == aviso and corpo["ok"] is False
    assert corpo["respondeu"] == "pc"
    # Só o PC o faz: recebe o prazo todo (menos a folga), não os 3,5 s.
    assert recebidos[0]["corpo"]["limite_s"] > 6
    assert app_mod._loop_voz.recebidos == []


# ------------------------------------------------------ o modelo da VPS fora
def _loop_com_erro(app_mod, erro):
    def falha(texto, falar=True, rapido=False):
        app_mod._loop_voz.recebidos.append((texto, falar))
        app_mod._difundir({"tipo": "transcricao", "texto": texto})
        app_mod._difundir({"tipo": "erro", "texto": erro})

    app_mod._loop_voz.processar_texto = falha


def test_llm_da_vps_recusado_diz_porque_em_portugues(cliente):  # noqa: F811
    from adapters.llm_ollama import SEM_CREDITOS

    http, app_mod = cliente
    _loop_com_erro(app_mod, f"LLMRecusado: {SEM_CREDITOS}")
    with _como_vps(app_mod):
        corpo = _perguntar(http).json()
    assert corpo["texto"].startswith("Não consigo responder agora: acabaram os créditos")
    assert corpo["ok"] is False and corpo["respondeu"] == "vps"
    assert "LLMRecusado" not in corpo["texto"]


@pytest.mark.parametrize("erro", [
    "ConnectError: [Errno 111] Connection refused",
    "ReadTimeout: timed out",
    "ResponseError: model 'qwen3:1.7b' not found (status code: 404)",
    "ResponseError: llama runner process has terminated (status code: 500)",
])
def test_llm_da_vps_indisponivel_nao_le_o_erro_cru(cliente, erro):  # noqa: F811
    from adapters.llm_ollama import INDISPONIVEL

    http, app_mod = cliente
    _loop_com_erro(app_mod, erro)
    with _como_vps(app_mod):
        corpo = _perguntar(http).json()
    assert corpo["texto"] == INDISPONIVEL
    assert corpo["ok"] is False
    assert any(erro in e["texto"] for e in app_mod._log), "o cru fica no registo"


def test_erro_de_programacao_continua_a_vista():
    from adapters.llm_ollama import frase_de_indisponivel

    assert frase_de_indisponivel("KeyError: 'x'") == ""
    assert frase_de_indisponivel("") == ""


def test_pc_falha_e_a_vps_tambem_a_frase_e_da_vps_sem_prefixo(cliente):  # noqa: F811
    """Os dois cérebros fora: nem vazio, nem "Sem o PC:" à frente de um erro."""
    http, app_mod = cliente
    _loop_com_erro(app_mod, "ConnectError: [Errno 111] Connection refused")
    with _como_vps(app_mod), _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        threading.Thread(target=_pc, daemon=True, args=(
            ws, [{"ok": False, "erro": "o PC falhou: URLError"}], [])).start()
        corpo = _perguntar(http).json()
    assert corpo["texto"].startswith("Não consigo responder agora")
    assert corpo["ok"] is False and corpo["respondeu"] == "vps"


def test_resposta_vazia_nunca_chega_vazia(cliente):  # noqa: F811
    http, app_mod = cliente

    def vazio(texto, falar=True, rapido=False):
        app_mod._difundir({"tipo": "transcricao", "texto": texto})
        app_mod._difundir({"tipo": "resposta", "texto": ""})

    app_mod._loop_voz.processar_texto = vazio
    corpo = _perguntar(http).json()
    assert corpo["texto"] == app_mod.SEM_RESPOSTA and corpo["ok"] is False


# ------------------------------------------------------- quem respondeu
def test_sem_ponte_a_vps_responde_sem_prefixo(cliente):  # noqa: F811
    """O PC desligado é o estado normal de metade do dia: nada de ruído."""
    http, app_mod = cliente
    with _como_vps(app_mod):
        r = _perguntar(http)
    assert r.json()["texto"] == DA_VPS and r.json()["respondeu"] == "vps"
    assert _linhas(app_mod, "respondeu: vps")


def test_o_atalho_recebe_quem_respondeu_no_cabecalho_nao_no_dicionario(cliente):  # noqa: F811
    """A Siri lê o dicionário inteiro a quem o mostra: uma chave só."""
    http, app_mod = cliente
    with _como_vps(app_mod):
        r = _de_fora(http, "/api/falar", json={"texto": PERGUNTA, "rapido": True},
                     headers={**TOKEN, "user-agent": "Shortcuts/1 CFNetwork"})
    assert r.json() == {"texto": DA_VPS}
    assert r.headers["x-jarvis-respondeu"] == "vps"


def test_e_entao_vai_a_quem_ficou_a_dever_a_resposta(cliente):  # noqa: F811
    """A VPS respondeu no lugar do PC e passou do prazo: o "e então" é dela."""
    http, app_mod = cliente
    recebidos: list = []
    pronto = threading.Event()
    pronto.set()
    app_mod._atrasado = {"eco": True, "texto": "Foi um físico alemão.", "parcial": "",
                         "pedido": "quem foi Einstein?", "alvo": "quem foi einstein?",
                         "pronto": pronto}
    with _como_vps(app_mod), _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        threading.Thread(target=_pc, daemon=True, args=(
            ws, [{"ok": True, "texto": "não sei do que fala"}], recebidos)).start()
        corpo = _perguntar(http, "e então?").json()
    assert corpo["texto"] == "Foi um físico alemão." and corpo["respondeu"] == "vps"
    assert recebidos == [], "o PC não tinha nada a ver com isto"


# --------------------------------------------- queda invisível (2–3 s a religar)
def test_pedido_durante_a_religacao_espera_pelo_pc(cliente):  # noqa: F811
    http, app_mod = cliente
    respostas: dict = {}
    with _como_vps(app_mod), _um_so_loop(http, app_mod):
        app_mod._ponte_caiu_em = time.monotonic()        # caiu agora mesmo

        def siri():
            respostas["r"] = _perguntar(http).json()

        pedido = threading.Thread(target=siri, daemon=True)
        pedido.start()
        time.sleep(0.3)                                  # o PC a voltar
        with http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
            threading.Thread(target=_pc, daemon=True, args=(
                ws, [{"ok": True, "texto": "Leonardo da Vinci."}], [])).start()
            pedido.join(timeout=6)
    assert respostas["r"]["texto"] == "Leonardo da Vinci."
    assert respostas["r"]["respondeu"] == "pc"


def test_pc_fora_ha_muito_nao_faz_ninguem_esperar(cliente):  # noqa: F811
    http, app_mod = cliente
    app_mod._ponte_caiu_em = time.monotonic() - 60
    with _como_vps(app_mod):
        t0 = time.time()
        corpo = _perguntar(http).json()
    assert time.time() - t0 < 1
    assert corpo["texto"] == DA_VPS, "sem prefixo: o PC não era esperado"


# ------------------------------------------------------ o PC larga o turno
def test_abandonar_pedido_acorda_quem_espera_e_larga_o_turno(cliente):  # noqa: F811
    _http, app_mod = cliente
    largados = []
    app_mod._loop_voz.abandonar = lambda texto: largados.append(texto) or "turno"
    pend = {"eco": True, "texto": "", "parcial": "Leonardo", "pedido": PERGUNTA,
            "alvo": PERGUNTA.lower(), "pronto": threading.Event()}
    outro = {"eco": True, "texto": "", "parcial": "", "pedido": "outra",
             "alvo": "outra", "pronto": threading.Event()}
    app_mod._aguardando.extend([pend, outro])
    app_mod._atrasado = pend
    assert app_mod.abandonar_pedido(PERGUNTA) == "turno"
    assert largados == [PERGUNTA]
    assert pend["pronto"].is_set() and pend.get("falhou") is True
    assert app_mod._atrasado is None and pend not in app_mod._aguardando
    assert not outro["pronto"].is_set(), "só a pergunta com este texto"
    assert app_mod.abandonar_pedido("") == ""


def test_ponte_do_pc_larga_o_turno_quando_a_vps_avisa(tmp_path):
    import interfaces.ponte as ponte_mod

    largados, linhas = [], []
    feito = threading.Event()

    def largar(texto):
        largados.append(texto)
        feito.set()
        return "turno"

    p = ponte_mod.Ponte(tmp_path, emitir=lambda t, n: linhas.append(t),
                        abandonar=largar)
    p._receber(None, {"tipo": ponte_mod.TIPO_ABANDONAR, "texto": PERGUNTA})
    assert feito.wait(2) and largados == [PERGUNTA]
    assert _esperar(lambda: any("larguei o turno" in t for t in linhas))
    # Um aviso sem texto, ou de um tipo que este PC não conhece, é ignorado.
    p._receber(None, {"tipo": ponte_mod.TIPO_ABANDONAR, "texto": ""})
    p._receber(None, {"tipo": "coisa-nova"})
    time.sleep(0.05)
    assert largados == [PERGUNTA]


# ----------------------------------------------------------- ponte estável
def test_os_dois_pings_nao_batem_juntos():
    """11/11: com 25 s nos dois lados a ponte caía sempre num múltiplo de 25 s.
    O ping do PC é curto (o fluxo nunca fica calado) e o da VPS tem outro
    período (os dois relógios não coincidem a cada ciclo)."""
    import interfaces.ponte as ponte_mod

    assert ponte_mod.PING_S <= 10
    assert ponte_mod.PING_SERVIDOR_S != ponte_mod.PING_S
    assert ponte_mod.PING_SERVIDOR_S % ponte_mod.PING_S != 0
    assert ponte_mod.PING_PRAZO_S >= 60          # o soluço de rede de 10/10


def test_queda_sem_quadro_de_fecho_e_contada_no_pc(tmp_path):
    """Loopback com websockets a sério: o servidor corta o TCP sem fechar o
    WebSocket (o que o PC vê como 1006) e a ponte regista código, duração e
    quedas por hora."""
    import socket

    from websockets.sync.server import serve

    import interfaces.ponte as ponte_mod

    def cortar(ws):
        ws.recv()                                   # a agenda que o PC manda
        ws.socket.shutdown(socket.SHUT_RDWR)        # sem quadro de fecho

    (tmp_path / "contatos.json").write_text(
        json.dumps({"contatos": [{"nome": "Papai", "numero": "351929000000"}]}),
        encoding="utf-8")
    linhas = []
    p = ponte_mod.Ponte(tmp_path, emitir=lambda t, n: linhas.append(t))
    with serve(cortar, "127.0.0.1", 0) as servidor:
        porta = servidor.socket.getsockname()[1]
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        cfg = {"url": f"ws://127.0.0.1:{porta}/api/ponte", "token": "t"}
        for _ in range(2):
            with pytest.raises(Exception):
                p._uma_ligacao(cfg)
        servidor.shutdown()
    quedas = [t for t in linhas if "desligada" in t]
    assert len(quedas) == 2
    assert "código 1006" in quedas[0] and "durou" in quedas[0]
    assert "1 queda na última hora" in quedas[0]
    assert "2 quedas na última hora" in quedas[1]
    estado = p.estado()
    assert estado["ligada"] is False and estado["quedas_1h"] == 2
    assert estado["ultima_queda"]["codigo"] == 1006
    assert estado["ping_s"] == ponte_mod.PING_S


def test_quedas_com_mais_de_uma_hora_deixam_de_contar(tmp_path):
    import interfaces.ponte as ponte_mod

    p = ponte_mod.Ponte(tmp_path)
    p._quedas[:] = [time.time() - 3700, time.time() - 100]
    assert p.quedas_na_ultima_hora() == 1


def test_a_vps_conta_as_quedas_e_diz_porque(cliente):  # noqa: F811
    http, app_mod = cliente
    with _um_so_loop(http, app_mod):
        with http.websocket_connect("/api/ponte", headers=TOKEN):
            estado = http.get("/api/ponte", headers=TOKEN).json()
            assert estado["ligada"] is True and estado["quedas_1h"] == 0
            assert "ligada_ha_s" in estado
        assert _esperar(lambda: app_mod._ponte is None)
        estado = http.get("/api/ponte", headers=TOKEN).json()
    assert estado == {"ligada": False, "quedas_1h": 1}
    linha = _linhas(app_mod, "o PC desligou-se")[-1]
    assert "código 1000" in linha and "durou" in linha
    assert "1 queda na última hora" in linha


def test_aviso_do_pc_que_falha_nao_derruba_a_ponte(cliente, monkeypatch):  # noqa: F811
    """Antes, qualquer exceção no laço saía por um `except: pass` e o uvicorn
    cortava o TCP sem quadro de fecho — um 1006 feito em casa."""
    http, app_mod = cliente

    async def rebenta(msg):
        raise OSError("disco cheio")

    monkeypatch.setattr(app_mod, "_aviso_do_pc", rebenta)
    with _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        ws.send_json({"tipo": "contatos", "v": 1, "itens": []})
        threading.Thread(target=_pc, daemon=True, args=(
            ws, [{"ok": True, "texto": "ainda cá estou"}], [])).start()
        r = _perguntar(http)
    assert r.json()["texto"] == "ainda cá estou"
    assert _linhas(app_mod, "aviso do PC falhou (OSError)")


def test_agenda_repetida_a_cada_ligacao_nao_enche_o_registo(cliente):  # noqa: F811
    """11/11: "contactos: 44 vindos do PC" a cada religação empurrava para
    fora do registo as linhas que explicavam as quedas."""
    http, app_mod = cliente
    agenda = {"tipo": "contatos", "v": 1,
              "itens": [{"nome": "Papai", "numero": "351929000000", "apelidos": []}]}
    outra = {"tipo": "contatos", "v": 1,
             "itens": agenda["itens"] + [{"nome": "Mamãe", "numero": "351914000000"}]}
    with _um_so_loop(http, app_mod):
        for msg, linhas in ((agenda, 1), (agenda, 1), (outra, 2)):
            with http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
                ws.send_json(msg)
                threading.Thread(target=_pc, daemon=True, args=(
                    ws, [{"ok": True, "texto": "ok"}], [])).start()
                _perguntar(http)                 # a agenda já foi tratada
            assert len(_linhas(app_mod, "contactos:")) == linhas
