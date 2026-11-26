"""Histórico: retenção, resumos de sessão e "o que falámos hoje?".

Base SQLite em tmp_path, relógio de mentira, modelo de mentira. A memória
permanente é a de verdade (no mesmo ficheiro), para provar que a retenção
não toca nos fatos nem nas lápides.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from core import historico as h
from core.config import HistoricoCfg
from core.memoria_permanente import MemoriaPermanente
from core.memory import ConversationMemory

DIA = 86400.0


def _turno(db, papel, texto, quando):
    with closing(sqlite3.connect(db)) as con:
        con.execute("INSERT INTO turns (session_id, role, content, created_at) "
                    "VALUES ('voz', ?, ?, ?)", (papel, texto, quando))
        con.commit()


def _conversa(db, quando, *falas):
    for i, (p, r) in enumerate(falas):
        _turno(db, "user", p, quando + i * 60)
        _turno(db, "assistant", r, quando + i * 60 + 5)


@pytest.fixture
def db(tmp_path):
    caminho = tmp_path / "jarvis.db"
    ConversationMemory(caminho)          # cria a tabela turns
    return caminho


def _contar(db, tabela):
    with closing(sqlite3.connect(db)) as con:
        return con.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


# ------------------------------------------------------------ retenção
def test_retencao_apaga_turnos_velhos_e_deixa_fatos_e_lapides(db):
    mem = MemoriaPermanente(db)
    fica = mem.lembrar("O utilizador chama-se Tiago")
    vai = mem.lembrar("O café preferido é o do Joaquim")
    assert mem.esquecer(vai.id)                    # deixa a lápide
    agora = time.time()
    _conversa(db, agora - 40 * DIA, ("como está o tempo", "sol"))
    _conversa(db, agora - 1 * DIA, ("põe música", "a tocar"))
    h.guardar(db, h.Bloco([h.Turno(1, "user", "x", agora - 40 * DIA)]), "velho", "recuo")

    feito = h.aplicar_retencao(db, 30, agora)
    assert feito == {"turnos": 2, "resumos": 1}
    assert _contar(db, "turns") == 2
    assert _contar(db, "resumos_sessao") == 0
    # A memória permanente fica como estava: o fato vivo e a lápide.
    assert [f.texto for f in mem.listar()] == ["O utilizador chama-se Tiago"]
    assert _contar(db, "fatos_removidos") == 1
    assert mem.obter(fica.id) is not None
    # O índice de pesquisa acompanha: o turno apagado já não aparece.
    assert not mem.procurar("tempo")
    assert mem.procurar("música")


def test_retencao_zero_e_para_sempre(db):
    _conversa(db, time.time() - 400 * DIA, ("olá", "olá"))
    assert h.aplicar_retencao(db, 0) == {"turnos": 0, "resumos": 0}
    assert _contar(db, "turns") == 2


def test_vigia_aplica_no_arranque_e_depois_uma_vez_por_dia(db):
    relogio = SimpleNamespace(t=time.time())
    cfg = HistoricoCfg(retencao_dias=7, resumos=False)
    vigia = h.VigiaHistorico(db, cfg=lambda: cfg, relogio=lambda: relogio.t)
    _conversa(db, relogio.t - 10 * DIA, ("a", "b"))
    assert vigia.passo()["retencao"] == {"turnos": 2, "resumos": 0}
    _conversa(db, relogio.t - 10 * DIA, ("c", "d"))
    relogio.t += 3600
    assert vigia.passo()["retencao"] is None          # ainda não passou um dia
    relogio.t += DIA
    assert vigia.passo()["retencao"]["turnos"] == 2
    # A definição do painel vale sem reiniciar: o cfg é lido a cada passo.
    cfg.retencao_dias = 0
    relogio.t += 2 * DIA
    assert vigia.passo()["retencao"] is None


# -------------------------------------------------------------- blocos
def test_sessoes_partem_nas_pausas_longas_e_so_resumem_fechadas(db):
    agora = time.time()
    _conversa(db, agora - 5 * 3600, ("que horas são", "são 9"), ("e o tempo", "sol"))
    _conversa(db, agora - 600, ("abre o spotify", "aberto"))
    fechados, aberto = h.blocos_pendentes(db, 1800, agora)
    assert len(fechados) == 1 and fechados[0].n_falas == 2
    assert aberto is not None and aberto.n_falas == 1
    assert h.resumir_fechados(db, 1800, agora=agora) == 1
    # Já resumido: um reinício não resume duas vezes.
    assert h.resumir_fechados(db, 1800, agora=agora) == 0
    assert h.resumir_fechados(db, 1800, agora=agora + 3600) == 1


# -------------------------------------------------------------- resumir
def _bloco():
    t0 = time.time()
    return h.Bloco([h.Turno(1, "user", "Como está o tempo na Aveiro?", t0),
                    h.Turno(2, "assistant", "Sol, 22 graus.", t0 + 2),
                    h.Turno(3, "user", "E amanhã o tempo na Aveiro?", t0 + 60),
                    h.Turno(4, "assistant", "Chuva.", t0 + 62),
                    h.Turno(5, "user", "Marca dentista às 15h", t0 + 120),
                    h.Turno(6, "assistant", "Marcado.", t0 + 122)])


def test_resumo_do_modelo_vigiado():
    vistos = []

    def gerar(msgs):
        vistos.append(msgs)
        return "<think>hmm</think> Falaram do tempo na Aveiro e de marcar o dentista."

    texto, origem = h.resumir(_bloco(), gerar)
    assert origem == "modelo"
    assert texto == "Falaram do tempo na Aveiro e de marcar o dentista."
    assert "Utilizador: Como está o tempo" in vistos[0][1]["content"]


@pytest.mark.parametrize("resposta", ["", "ok", "Desculpe, não posso resumir isso.",
                                      "x" * 900, None])
def test_resumo_mau_recua_para_os_topicos(resposta):
    def gerar(_m):
        if resposta is None:
            raise ConnectionError("ollama em baixo")
        return resposta

    texto, origem = h.resumir(_bloco(), gerar)
    assert origem == "recuo"
    assert texto == "3 turnos sobre: tempo, aveiro, marca, dentista"


def test_modelo_que_demora_recua_no_prazo():
    def lento(_m):
        time.sleep(2)
        return "tarde demais"

    t0 = time.perf_counter()
    texto, origem = h.resumir(_bloco(), lento, prazo_s=0.2)
    assert origem == "recuo" and time.perf_counter() - t0 < 1.5


def test_vigia_nao_resume_com_um_turno_a_correr(db):
    agora = time.time()
    _conversa(db, agora - 3 * 3600, ("olá", "olá"))
    ocupado = SimpleNamespace(v=True)
    vigia = h.VigiaHistorico(db, cfg=lambda: HistoricoCfg(), ocupado=lambda: ocupado.v,
                             gerar=lambda m: "Cumprimentos trocados entre os dois.")
    assert vigia.passo()["resumos"] == 0
    ocupado.v = False
    assert vigia.passo()["resumos"] == 1
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT origem FROM resumos_sessao").fetchone()[0] == "modelo"


# ------------------------------------------------------------ a pergunta
@pytest.mark.parametrize("frase,dias", [
    ("o que falámos hoje?", 0), ("O que é que falamos ontem", 1),
    ("do que conversámos hoje", 0), ("sobre o que falamos anteontem?", 2),
    ("resume a conversa de ontem", 1), ("faz um resumo das conversas de hoje", 0),
])
def test_detecta_a_pergunta(frase, dias):
    assert h.detectar(frase) == dias


@pytest.mark.parametrize("frase", ["resumo do dia", "o que falamos sobre o contrato",
                                   "fala comigo hoje", "apaga o meu histórico"])
def test_nao_rouba_outras_falas(frase):
    assert h.detectar(frase) is None


def test_responde_o_que_falamos_ontem_e_hoje(db):
    agora = datetime.now().replace(hour=18, minute=0, second=0, microsecond=0).timestamp()
    ontem_9h = (datetime.fromtimestamp(agora) - timedelta(days=1)).replace(hour=9).timestamp()
    _conversa(db, ontem_9h, ("como está o tempo na Aveiro", "sol"),
              ("e o tempo amanhã", "chuva"))
    _conversa(db, agora - 300, ("abre o spotify", "aberto"))
    consulta = h.ConsultaHistorico(db, gerar=lambda m: "Falámos do tempo na Aveiro.",
                                   cfg=HistoricoCfg(), relogio=lambda: agora)
    ontem = consulta.responder(1)
    assert ontem == "Ontem falámos uma vez: às 09:00, Falámos do tempo na Aveiro."
    hoje = consulta.responder(0)
    assert hoje.startswith("Hoje falámos uma vez: desde as 17:55, 1 turno sobre: spotify")
    assert consulta.responder(2).startswith("Anteontem não conversámos")


def test_organizador_responde_antes_das_notas(tmp_path):
    from core.organizador import Organizador

    db = tmp_path / "jarvis.db"
    ConversationMemory(db)
    org = Organizador(tmp_path, db, memoria=MemoriaPermanente(db),
                      historico_cfg=HistoricoCfg())
    eventos = list(org.tratar(None, "o que falámos hoje?"))
    assert any("ainda não conversámos" in (getattr(e, "text", "") or "") for e in eventos)


# ------------------------------------------------------------ privacidade
def test_apagar_historico_leva_os_resumos_e_exportar_mostra_os(db, tmp_path):
    from core.privacidade import Privacidade

    agora = time.time()
    _conversa(db, agora - 3 * 3600, ("olá", "olá"))
    h.resumir_fechados(db, 1800, agora=agora)
    priv = Privacidade(tmp_path, db)
    assert priv.dados()["resumos_sessao"][0]["texto"].startswith("1 turno")
    priv.apagar_historico()
    assert _contar(db, "resumos_sessao") == 0 and _contar(db, "turns") == 0
