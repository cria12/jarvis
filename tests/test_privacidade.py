"""Exportar e apagar (core/privacidade.py) — só em tmp_path."""
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from core import privacidade as pv
from core.agendador import Agendador
from core.memoria_permanente import MemoriaPermanente
from core.memory import ConversationMemory
from core.organizador import Organizador
from core.privacidade import Privacidade
from core.produtividade import Habitos, Notas
from core.rotinas import Rotinas

sys.path.insert(0, str(Path(__file__).parent))
from test_voice import montar_assistente  # noqa: E402


class Relogio:
    def __init__(self, t=1_792_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def mundo(tmp_path):
    """Uma pasta de dados com um pouco de tudo."""
    db = tmp_path / "jarvis.db"
    conversa = ConversationMemory(db, "voz")
    conversa.add("user", "quem pintou a Mona Lisa?")
    conversa.add("assistant", "Leonardo da Vinci.")
    mem = MemoriaPermanente(db)
    mem.lembrar("eu gosto de café")
    Notas(mem).anotar("comprar pilhas")
    Habitos(mem, hoje=lambda: date(2026, 10, 22)).marcar("ler")
    Rotinas(mem).criar("começar o dia", ["abre o Spotify", "abre o Gmail"])
    agenda = Agendador(tmp_path / "agenda.db")
    agenda.criar("lembrete: beber água", "interval", "3600")
    (tmp_path / "token.txt").write_text("SEGREDO-NAO-EXPORTAR", encoding="utf-8")
    relogio = Relogio()
    return Privacidade(tmp_path, db, memoria=mem, agendador=agenda, relogio=relogio)


def _turnos(db):
    with closing(sqlite3.connect(db)) as con:
        return con.execute("SELECT COUNT(*) FROM turns").fetchone()[0]


@pytest.mark.parametrize("fala, acao", [
    ("exporta os meus dados", "exportar"), ("exportar todos os meus dados", "exportar"),
    ("apaga o meu histórico", "apagar_historico"),
    ("limpa o histórico de conversas", "apagar_historico"),
    ("apaga as nossas conversas", "apagar_historico"),
    ("apaga a memória", "apagar_memoria"), ("limpa a tua memória toda", "apagar_memoria"),
    ("esquece tudo sobre mim", "apagar_memoria"),
])
def test_detecta(fala, acao):
    assert pv.detectar(fala) == acao


@pytest.mark.parametrize("fala", ["apaga a nota sobre pilhas", "esquece que gosto de café",
                                  "o histórico de Portugal", "exporta o vídeo"])
def test_nao_detecta(fala):
    assert pv.detectar(fala) is None


def test_exporta_tudo_legivel_e_sem_segredos(mundo, tmp_path):
    destino = mundo.exportar()
    assert destino.parent == tmp_path / "exportacoes"
    assert destino.name.endswith(".json") and destino.name[:4] == "2026"
    bruto = destino.read_text(encoding="utf-8")
    dados = json.loads(bruto)
    assert [f["texto"] for f in dados["memoria"]] == ["eu gosto de café"]
    assert [n["texto"] for n in dados["notas"]] == ["comprar pilhas"]
    assert dados["habitos"]["ler"]["dias"] == ["2026-10-22"]
    assert dados["rotinas"] == {"começar o dia": ["abre o Spotify", "abre o Gmail"]}
    assert dados["agendamentos"][0]["pergunta"] == "lembrete: beber água"
    assert [h["texto"] for h in dados["historico"]] == ["quem pintou a Mona Lisa?",
                                                        "Leonardo da Vinci."]
    assert "SEGREDO" not in bruto


def test_segunda_exportacao_do_dia_nao_apaga_a_primeira(mundo):
    a = mundo.exportar()
    b = mundo.exportar()
    assert a != b and a.exists() and b.exists()


def test_apagar_historico_com_confirmacao_e_copia(mundo, tmp_path):
    pergunta = mundo.responder("apagar_historico")
    assert "2 mensagens" in pergunta and "confirmo" in pergunta
    assert mundo.aguardando and _turnos(mundo.db) == 2
    texto = mundo.confirmar("confirmo")
    assert texto.startswith("Apaguei 2 mensagens do histórico")
    assert _turnos(mundo.db) == 0
    [copia] = list((tmp_path / "backups").glob("jarvis-*.db"))
    assert _turnos(copia) == 2                       # a cópia tem tudo
    assert [f.texto for f in mundo.memoria.listar()] == ["eu gosto de café"]


def test_sim_solto_nao_apaga(mundo):
    mundo.responder("apagar_historico")
    assert "confirmo" in mundo.confirmar("sim")
    assert not mundo.aguardando and _turnos(mundo.db) == 2


def test_outra_conversa_cancela_e_nao_e_engolida(mundo):
    mundo.responder("apagar_historico")
    assert mundo.confirmar("que horas são?") is None
    assert not mundo.aguardando and _turnos(mundo.db) == 2


def test_pedido_expira(mundo):
    mundo.responder("apagar_memoria")
    mundo._relogio.t += pv.JANELA_CONFIRMACAO_S + 1
    assert not mundo.aguardando


def test_apagar_memoria_deixa_lapides_e_poupa_notas(mundo):
    assert "Isto apaga o fato que guardei" in mundo.responder("apagar_memoria")
    assert mundo.confirmar("sim, apaga").startswith("Esqueci 1 fato.")
    assert mundo.memoria.listar() == []
    # A lápide é o que leva o "esquece" à VPS pela ponte.
    assert {"texto": "eu gosto de café", "removido": True} in [
        {"texto": i["texto"], "removido": i["removido"]} for i in mundo.memoria.exportar_sync()]
    assert [n.texto for n in Notas(mundo.memoria).listar()] == ["comprar pilhas"]
    assert Rotinas(mundo.memoria).listar()


def test_vazio_nao_pergunta(tmp_path):
    p = Privacidade(tmp_path, tmp_path / "jarvis.db", memoria=MemoriaPermanente(tmp_path / "jarvis.db"))
    assert p.responder("apagar_memoria") == "A memória já está vazia."
    assert not p.aguardando


def test_pelo_assistente(tmp_path):
    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    a.memoria = MemoriaPermanente(a.cfg.paths.database)
    a.memoria.lembrar("eu gosto de café")
    a.memory.add("user", "olá")
    a.organizador = Organizador(tmp_path, a.cfg.paths.database, memoria=a.memoria)

    def final(fala):
        return [e for e in a.ask(fala) if e.kind == "done"][-1]

    pergunta = final("Jarvis, apaga o meu histórico")
    # Não foi o "esquece…" da memória (que apagaria fatos com "histórico").
    assert pergunta.timings["modo"] == "privacidade" and "confirmo" in pergunta.text
    assert final("confirmo").text.startswith("Apaguei")
    assert _turnos(a.cfg.paths.database) == 0
    assert [f.texto for f in a.memoria.listar()] == ["eu gosto de café"]
    exportado = final("exporta os meus dados")
    assert "exportacoes" in exportado.text
    assert list((tmp_path / "exportacoes").glob("*.json"))
