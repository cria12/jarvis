"""Servidor MCP (interfaces/mcp_jarvis.py): JSON-RPC por stdio, dados em tmp_path."""
import importlib.util
import io
import json
import os
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

from core.agendador import Agendador
from core.memoria_permanente import MemoriaPermanente
from core.produtividade import Notas
from interfaces.mcp_jarvis import ServidorMCP

RAIZ = Path(__file__).resolve().parent.parent


class HttpFalso:
    def __init__(self, resposta=None, erro=None):
        self.pedidos = []
        self.resposta = resposta if resposta is not None else {"ok": True}
        self.erro = erro

    def __call__(self, url, corpo, timeout):
        self.pedidos.append((url, corpo))
        if self.erro is not None:
            raise self.erro
        return self.resposta


@pytest.fixture
def servidor(tmp_path):
    s = ServidorMCP(pasta=tmp_path, url="http://127.0.0.1:8765", http=HttpFalso())
    return s


def _chamar(s, nome, args=None, id_=1):
    r = s.tratar({"jsonrpc": "2.0", "id": id_, "method": "tools/call",
                  "params": {"name": nome, "arguments": args or {}}})
    assert r["id"] == id_ and "result" in r, r
    return r["result"]["content"][0]["text"], r["result"]["isError"]


# =============================================================== protocolo
def test_initialize_e_lista(servidor):
    r = servidor.tratar({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "teste", "version": "1"}}})
    assert r["result"]["protocolVersion"] == "2025-06-18"
    assert r["result"]["serverInfo"]["name"] == "jarvis"
    assert "tools" in r["result"]["capabilities"]
    assert servidor.tratar({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert servidor.iniciado
    nomes = {t["name"] for t in servidor.tratar(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
    assert {"adicionar_lembrete", "listar_lembretes", "adicionar_nota", "procurar_notas",
            "listar_notas", "marcar_habito", "ver_habitos", "iniciar_foco", "estado_foco",
            "cancelar_foco", "mostrar_mensagem"} <= nomes
    # Nada que execute coisas no PC por esta porta.
    assert not any("comando" in n or "abrir" in n or "rotina" in n for n in nomes)


def test_listas_so_com_o_modulo(servidor):
    tem = importlib.util.find_spec("core.listas") is not None
    assert ("adicionar_a_lista" in servidor.ferramentas) is tem


def test_versao_desconhecida_responde_a_nossa(servidor):
    r = servidor.tratar({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                         "params": {"protocolVersion": "1999-01-01"}})
    assert r["result"]["protocolVersion"] == "2025-06-18"


@pytest.mark.parametrize("linha, codigo", [
    ("{isto não é json", -32700),
    ('{"jsonrpc": "2.0", "id": 3, "method": "metodo/inexistente"}', -32601),
    ('{"jsonrpc": "1.0", "id": 4, "method": "ping"}', -32600),
    ('{"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "rm_rf"}}', -32602),
])
def test_erros_de_protocolo(servidor, linha, codigo):
    r = json.loads(servidor.tratar_linha(linha))
    assert r["error"]["code"] == codigo


def test_ping_e_linha_vazia(servidor):
    assert json.loads(servidor.tratar_linha('{"jsonrpc":"2.0","id":9,"method":"ping"}')) == \
        {"jsonrpc": "2.0", "id": 9, "result": {}}
    assert servidor.tratar_linha("   ") is None


# =============================================================== ferramentas
def test_notas(servidor, tmp_path):
    texto, erro = _chamar(servidor, "adicionar_nota", {"texto": "comprar pilhas AA"})
    assert not erro and "comprar pilhas AA" in texto
    texto, _ = _chamar(servidor, "procurar_notas", {"termo": "pilhas"})
    assert "comprar pilhas AA" in texto
    assert "comprar pilhas AA" in _chamar(servidor, "listar_notas", {})[0]
    # Na mesma base que o JARVIS lê (jarvis.db da pasta de dados).
    assert [n.texto for n in Notas(MemoriaPermanente(tmp_path / "jarvis.db")).listar()] == \
        ["comprar pilhas AA"]


def test_argumento_em_falta_e_erro_da_ferramenta(servidor):
    texto, erro = _chamar(servidor, "adicionar_nota", {})
    assert erro and "texto" in texto


def test_habitos(servidor):
    texto, _ = _chamar(servidor, "marcar_habito", {"nome": "ler"})
    assert texto == "Hábito ler marcado. Sequência: 1 dia(s) seguidos."
    assert "já estava marcado" in _chamar(servidor, "marcar_habito", {"nome": "ler"})[0]
    assert "- ler: 1 dia(s) seguidos" in _chamar(servidor, "ver_habitos", {})[0]


def test_lembretes_vao_para_a_agenda_do_jarvis(servidor, tmp_path):
    texto, erro = _chamar(servidor, "adicionar_lembrete",
                          {"texto": "beber água", "quando": "daqui a 20 minutos"})
    assert not erro and "beber água" in texto
    _chamar(servidor, "adicionar_lembrete", {"texto": "reunião", "quando": "2099-01-01T09:30"})
    tarefas = Agendador(tmp_path / "agenda.db").listar()
    assert {t.pergunta for t in tarefas} == {"lembrete: beber água", "lembrete: reunião"}
    assert "beber água" in _chamar(servidor, "listar_lembretes")[0]
    texto, erro = _chamar(servidor, "adicionar_lembrete", {"texto": "x", "quando": "um dia"})
    assert erro and "não percebi" in texto


def test_mostrar_mensagem_vai_ao_painel(servidor):
    texto, erro = _chamar(servidor, "mostrar_mensagem", {"texto": "Testes verdes."})
    assert not erro
    assert servidor.http.pedidos == [("http://127.0.0.1:8765/api/mostrar",
                                      {"texto": "Testes verdes.", "origem": "Claude"})]


def test_jarvis_desligado_e_erro_legivel(tmp_path):
    s = ServidorMCP(pasta=tmp_path, http=HttpFalso(erro=urllib.error.URLError("recusado")))
    texto, erro = _chamar(s, "mostrar_mensagem", {"texto": "olá"})
    assert erro and "não está de pé" in texto
    texto, erro = _chamar(s, "iniciar_foco", {"minutos": 25})
    assert erro and "não está a correr" in texto


def test_foco_vai_pela_frase_falada(tmp_path):
    http = HttpFalso({"ok": True, "texto": "Foco de 25 minutos a começar."})
    s = ServidorMCP(pasta=tmp_path, url="http://127.0.0.1:8765", http=http)
    texto, erro = _chamar(s, "iniciar_foco", {"minutos": 25, "tema": "relatório"})
    assert not erro and texto == "Foco de 25 minutos a começar."
    url, corpo = http.pedidos[0]
    assert url.endswith("/api/falar")
    assert corpo["texto"] == "foco de 25 minutos para relatório" and corpo["falar"] is False
    assert _chamar(s, "iniciar_foco", {"minutos": 0})[1] is True


# ============================================================ por pipes
def test_servir_por_fluxos(servidor):
    entrada = io.BytesIO(b"\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).encode(),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode(),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}).encode(),
    ]) + b"\n")
    saida = io.BytesIO()
    servidor.servir(entrada, saida)
    linhas = saida.getvalue().decode("utf-8").splitlines()
    assert [json.loads(l)["id"] for l in linhas] == [1, 2]   # a notificação não responde


def test_processo_real_por_stdio(tmp_path):
    """`python -m interfaces.mcp_jarvis` de verdade, a falar por pipes."""
    pedidos = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "adicionar_nota", "arguments": {"texto": "nota pelo MCP ção"}}},
    ]
    ambiente = dict(os.environ, JARVIS_MCP_DADOS=str(tmp_path),
                    JARVIS_MCP_URL="http://127.0.0.1:9", PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-m", "interfaces.mcp_jarvis"], cwd=RAIZ,
                       input="".join(json.dumps(p, ensure_ascii=False) + "\n"
                                     for p in pedidos).encode("utf-8"),
                       capture_output=True, timeout=60, env=ambiente)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    respostas = [json.loads(l) for l in r.stdout.decode("utf-8").splitlines()]
    assert [x["id"] for x in respostas] == [1, 2, 3]      # stdout só tem protocolo
    assert respostas[2]["result"]["isError"] is False
    assert "nota pelo MCP ção" in respostas[2]["result"]["content"][0]["text"]
    assert [n.texto for n in Notas(MemoriaPermanente(tmp_path / "jarvis.db")).listar()] == \
        ["nota pelo MCP ção"]


# ===================================================== a rota do painel
def test_api_mostrar_difunde_sem_turno(monkeypatch, tmp_path):
    """/api/mostrar põe o texto no painel e no registo, sem passar pelo
    assistente (pelo /api/falar o texto viraria pergunta)."""
    from fastapi.testclient import TestClient

    import interfaces.app as app_mod

    class _CfgFalso:
        class paths:
            database = tmp_path / "jarvis.db"

    monkeypatch.setattr(app_mod, "_cfg", _CfgFalso())
    monkeypatch.setattr(app_mod, "_loop_voz", None)
    monkeypatch.setattr(app_mod, "_asyncio_loop", None)     # nenhum painel ligado
    http = TestClient(app_mod.app, client=("127.0.0.1", 50000))
    r = http.post("/api/mostrar", json={"texto": "  Testes\nverdes. ", "origem": "Claude<x>"},
                  headers={"host": "127.0.0.1:8765"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert http.post("/api/mostrar", json={}, headers={"host": "127.0.0.1:8765"}).status_code == 400
    assert any(e.get("tipo") == "log" and e.get("texto") == "Claudex: Testes verdes."
               for e in app_mod._log)


@pytest.mark.skipif(importlib.util.find_spec("core.listas") is None,
                    reason="core/listas.py não existe neste ramo")
def test_listas_direto_na_memoria(servidor):
    texto, erro = _chamar(servidor, "adicionar_a_lista", {"item": "pão", "lista": "compras"})
    assert not erro, texto
    texto, erro = _chamar(servidor, "ver_lista", {"lista": "compras"})
    assert not erro and "pão" in texto
