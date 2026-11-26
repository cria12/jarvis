# -*- coding: utf-8 -*-
"""Recursos portados do OpenJarvis: doutor, skills, agendador, resumo, pesquisa.

O que os testes travam: cada peça falha ISOLADA (uma skill quebrada, um feed
morto, um cron impossível), o cron entende o que uma pessoa escreve, e
nenhum dos modos novos fura os que já existiam.
"""
from __future__ import annotations

import io
import json
import time
from datetime import datetime
from pathlib import Path

import pytest


# ================================================================= skills
def _skill(pasta: Path, nome: str, corpo: str, frontmatter: str = "") -> Path:
    d = pasta / nome
    d.mkdir(parents=True, exist_ok=True)
    fm = frontmatter or f"name: {nome}\ndescription: uma skill de {nome}"
    (d / "SKILL.md").write_text(f"---\n{fm}\n---\n{corpo}\n", encoding="utf-8")
    return d


def test_skill_valida_carrega_e_casa_por_gatilho(tmp_path):
    from core.skills import GerenciadorSkills

    _skill(tmp_path, "contratos", "Leia a cláusula de multa primeiro.",
           "name: contratos\ndescription: como ler contratos\n"
           "metadata:\n  jarvis:\n    gatilhos: [contrato, multa, locação]")
    g = GerenciadorSkills(tmp_path)
    assert list(g.skills) == ["contratos"] and g.problemas == []
    assert [s.nome for s in g.relevantes("qual a multa do contrato?")] == ["contratos"]
    assert g.relevantes("oi, tudo bem?") == []
    assert "cláusula de multa" in g.bloco_para_prompt("qual a multa?")


def test_sem_gatilhos_a_descricao_vira_gatilho(tmp_path):
    from core.skills import GerenciadorSkills

    _skill(tmp_path, "python", "Explique devagar.",
           "name: python\ndescription: como explicar código python")
    g = GerenciadorSkills(tmp_path)
    assert "python" in g.skills["python"].gatilhos
    assert "como" not in g.skills["python"].gatilhos, "palavra de ruído não é gatilho"


def test_acento_e_caixa_nao_atrapalham(tmp_path):
    from core.skills import GerenciadorSkills

    _skill(tmp_path, "loc", "x", "name: loc\ndescription: y\n"
                                 "metadata:\n  jarvis:\n    gatilhos: [locação]")
    g = GerenciadorSkills(tmp_path)
    assert g.relevantes("A LOCACAO venceu") and g.relevantes("a locação venceu")


def test_skill_quebrada_nao_derruba_as_outras(tmp_path):
    from core.skills import GerenciadorSkills

    _skill(tmp_path, "boa", "ok")
    (tmp_path / "ruim").mkdir()
    (tmp_path / "ruim" / "SKILL.md").write_text("sem frontmatter nenhum", encoding="utf-8")
    (tmp_path / "semnome").mkdir()
    (tmp_path / "semnome" / "SKILL.md").write_text("---\ndescription: x\n---\ncorpo",
                                                   encoding="utf-8")
    g = GerenciadorSkills(tmp_path)
    assert list(g.skills) == ["boa"]
    assert len(g.problemas) == 2
    assert any("frontmatter" in p["motivo"] for p in g.problemas)
    assert any("obrigat" in p["motivo"] for p in g.problemas)


def test_no_maximo_duas_skills_por_pergunta(tmp_path):
    from core.skills import GerenciadorSkills

    for n in ("a", "b", "c"):
        _skill(tmp_path, n, "x", f"name: {n}\ndescription: y\n"
                                 "metadata:\n  jarvis:\n    gatilhos: [comum]")
    assert len(GerenciadorSkills(tmp_path).relevantes("algo comum")) == 2


def test_skill_longa_e_cortada_para_caber_no_prompt(tmp_path):
    from core.skills import MAX_CHARS_INJETADOS, GerenciadorSkills

    _skill(tmp_path, "longa", "z" * 10000, "name: longa\ndescription: q\n"
                                            "metadata:\n  jarvis:\n    gatilhos: [q]")
    bloco = GerenciadorSkills(tmp_path).bloco_para_prompt("q")
    assert len(bloco) < MAX_CHARS_INJETADOS + 200


def test_as_skills_do_projeto_carregam():
    from core.skills import GerenciadorSkills

    g = GerenciadorSkills(Path(__file__).resolve().parent.parent / "skills")
    assert g.problemas == [], g.problemas
    assert "numeros-falados" in g.skills


# ============================================================== agendador
def test_cron_entende_o_que_uma_pessoa_escreve():
    from core.agendador import proxima_cron

    base = datetime(2026, 9, 14, 19, 30)                       # segunda
    assert proxima_cron("0 8 * * 1-5", base) == datetime(2026, 9, 15, 8, 0)
    assert proxima_cron("*/15 * * * *", base) == datetime(2026, 9, 14, 19, 45)
    assert proxima_cron("0 0 * * 0", base) == datetime(2026, 9, 20, 0, 0)   # domingo
    assert proxima_cron("0 9 * * 6,0", base) == datetime(2026, 9, 19, 9, 0)


@pytest.mark.parametrize("ruim", ["0 8 * *", "61 * * * *", "0 25 * * *", "0 8 30 2 *", "a b c d e"])
def test_cron_invalido_e_recusado_nao_adivinhado(ruim):
    from core.agendador import proxima_cron

    with pytest.raises(ValueError):
        proxima_cron(ruim, datetime(2026, 9, 14, 12, 0))


def test_tarefa_e_persistida_e_sobrevive_ao_reinicio(tmp_path):
    from core.agendador import Agendador

    db = tmp_path / "agenda.db"
    t = Agendador(db).criar("resumo do dia", "cron", "0 8 * * *")
    assert Agendador(db).obter(t.id).pergunta == "resumo do dia"


def test_tarefa_vencida_e_executada_e_reagendada(tmp_path):
    from core.agendador import Agendador

    rodadas = []
    ag = Agendador(tmp_path / "a.db", executor=lambda p, f: rodadas.append(p) or "ok")
    t = ag.criar("verifique o Ollama", "interval", "3600")
    # força o vencimento
    import sqlite3
    con = sqlite3.connect(tmp_path / "a.db")
    con.execute("UPDATE tarefas SET proxima=? WHERE id=?", (time.time() - 1, t.id))
    con.commit(); con.close()

    resultados = ag.tique()
    assert rodadas == ["verifique o Ollama"] and resultados[0]["ok"] is True
    depois = ag.obter(t.id)
    assert depois.execucoes == 1 and depois.estado == "ativa"
    assert depois.proxima > time.time() + 3500, "reagendada a partir de AGORA"


def test_once_conclui_e_nao_roda_de_novo(tmp_path):
    from core.agendador import Agendador
    import sqlite3

    rodadas = []
    ag = Agendador(tmp_path / "a.db", executor=lambda p, f: rodadas.append(p))
    t = ag.criar("lembrete: dentista", "once", "2999-01-01T09:00")
    con = sqlite3.connect(tmp_path / "a.db")
    con.execute("UPDATE tarefas SET proxima=? WHERE id=?", (time.time() - 1, t.id))
    con.commit(); con.close()
    ag.tique(); ag.tique()
    assert rodadas == ["lembrete: dentista"]
    assert ag.obter(t.id).estado == "concluida"


def test_executor_que_estoura_nao_mata_o_laco(tmp_path):
    from core.agendador import Agendador
    import sqlite3

    def explode(p, f):
        raise RuntimeError("boom")

    ag = Agendador(tmp_path / "a.db", executor=explode)
    t = ag.criar("x", "interval", "3600")
    con = sqlite3.connect(tmp_path / "a.db")
    con.execute("UPDATE tarefas SET proxima=? WHERE id=?", (time.time() - 1, t.id))
    con.commit(); con.close()
    r = ag.tique()
    assert r[0]["ok"] is False and "boom" in r[0]["resultado"]
    assert ag.obter(t.id).estado == "ativa", "uma falha não pausa a tarefa"


def test_data_no_passado_e_intervalo_curto_sao_recusados(tmp_path):
    from core.agendador import Agendador

    ag = Agendador(tmp_path / "a.db")
    with pytest.raises(ValueError, match="passou"):
        ag.criar("x", "once", "2000-01-01T00:00")
    with pytest.raises(ValueError, match="mínimo"):
        ag.criar("x", "interval", "5")


def test_pausar_e_retomar(tmp_path):
    from core.agendador import Agendador

    ag = Agendador(tmp_path / "a.db")
    t = ag.criar("x", "cron", "0 8 * * *")
    assert ag.pausar(t.id) and ag.obter(t.id).proxima is None
    assert ag.vencidas(time.time() + 10 ** 9) == [], "pausada nunca vence"
    assert ag.retomar(t.id) and ag.obter(t.id).proxima is not None


@pytest.mark.parametrize("fala,tipo,valor", [
    ("me lembre as 15 de ligar pro Joao", "once", None),
    ("todo dia as 8 faca o resumo do dia", "cron", "0 8 * * *"),
    ("todo dia às 8h30 faça o resumo", "cron", "30 8 * * *"),
    ("a cada 2 horas verifique o Ollama", "interval", "7200"),
    ("a cada 30 minutos me diga as horas", "interval", "1800"),
])
def test_a_fala_vira_agendamento(fala, tipo, valor):
    from core.tools import detectar_agendamento

    r = detectar_agendamento(fala)
    assert r is not None and r[0] == tipo
    if valor:
        assert r[1] == valor


@pytest.mark.parametrize("fala", ["abre o Chrome", "que horas são?",
                                  "lembre que meu editor é o VS Code", "modo aula"])
def test_agendamento_nao_sequestra_outras_ordens(fala):
    from core.tools import detectar_agendamento

    assert detectar_agendamento(fala) is None


def test_lembrete_disparado_pelo_relogio_e_dito_sem_llm(tmp_path):
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from test_voice import montar_assistente

    a = montar_assistente(tmp_path, "isto NÃO deve aparecer", com_contexto=False)
    ev = list(a.ask("lembrete: ligar pro João"))
    final = [e for e in ev if e.kind == "done"][-1]
    assert final.text == "Lembrete: ligar pro João"
    assert not a.llm.completou, "o lembrete passou pelo LLM"


# =========================================================== resumo do dia
def test_secao_data_fala_a_data_por_extenso():
    from core.resumo_dia import secao_data

    s = secao_data(datetime(2026, 9, 14, 8, 5))
    assert "Bom dia" in s.texto and "segunda-feira" in s.texto
    assert "14 de setembro" in s.texto and "8 horas e 05" in s.texto


def test_agenda_txt_le_so_linhas_uteis(tmp_path):
    from core.resumo_dia import secao_agenda

    p = tmp_path / "agenda.txt"
    p.write_text("# comentário\n14:00 dentista\n\n09h30 reunião\nsem hora\n", encoding="utf-8")
    s = secao_agenda(str(p))
    assert s.ok and len(s.itens) == 3
    assert s.itens[0]["hora"] == "09:30", "ordenado por hora"
    assert "3 compromissos" in s.texto


def test_agenda_ics_so_pega_o_dia_de_hoje(tmp_path):
    from datetime import date

    from core.resumo_dia import secao_agenda

    p = tmp_path / "cal.ics"
    p.write_text(
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:20260914T140000\nSUMMARY:Dentista\n"
        "END:VEVENT\nBEGIN:VEVENT\nDTSTART:20260915T090000\nSUMMARY:Outro dia\n"
        "END:VEVENT\nEND:VCALENDAR\n", encoding="utf-8")
    s = secao_agenda(str(p), hoje=date(2026, 9, 14))
    assert [e["titulo"] for e in s.itens] == ["Dentista"]
    assert s.itens[0]["hora"] == "14:00"


def test_agenda_ausente_nao_derruba_o_resumo():
    from core.resumo_dia import secao_agenda

    s = secao_agenda("C:/nao/existe.txt")
    assert s.ok is False and s.texto == ""


def test_feed_morto_nao_derruba_as_noticias(monkeypatch):
    from core import resumo_dia

    rss = (b'<?xml version="1.0"?><rss><channel><title>Canal</title>'
           b'<item><title>Primeira &amp; boa</title></item>'
           b'<item><title>Segunda</title></item></channel></rss>')

    class Resp:
        def __init__(self, dados): self.dados = dados
        def read(self): return self.dados
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def urlopen(req, timeout=0):
        url = req.full_url if hasattr(req, "full_url") else req
        if "morto" in url:
            raise OSError("fora do ar")
        return Resp(rss)

    monkeypatch.setattr(resumo_dia.urllib.request, "urlopen", urlopen)
    s = resumo_dia.secao_noticias([{"nome": "Vivo", "url": "http://vivo/rss"},
                                   {"nome": "Morto", "url": "http://morto/rss"}])
    assert s.ok is True                                  # um feed vivo basta
    assert [m["titulo"] for m in s.itens] == ["Primeira & boa", "Segunda"]
    assert "Canal" not in s.texto, "o título do CANAL não é manchete"


def test_resumo_inteiro_nao_estoura_quando_tudo_falha(monkeypatch):
    from core import resumo_dia
    from core.config import ResumoCfg

    def morto(*a, **k):
        raise OSError("sem internet")

    monkeypatch.setattr(resumo_dia.urllib.request, "urlopen", morto)
    cfg = type("C", (), {"resumo": ResumoCfg(cidade="Lugar", agenda="",
                                              feeds=[])})()
    r = resumo_dia.montar(cfg)
    assert "Bom" in r.texto() or "Boa" in r.texto()      # a data sempre sai
    assert any(not s.ok for s in r.secoes)


# ========================================================== pesquisa profunda
def test_citacoes_ficam_no_painel_e_somem_da_fala():
    from core.pesquisa import Fonte, Pesquisa

    p = Pesquisa(tema="x", fontes=[Fonte(1, "web", "A", "t", "u", "s"),
                                   Fonte(2, "documento", "B", "t", "c", "s")])
    p.resposta = "O LanceDB é embutido [1] e usa Arrow [2]. Fim [1]."
    assert p.resposta_falada == "O LanceDB é embutido e usa Arrow. Fim."
    assert [f.n for f in p.citadas()] == [1, 2]


def test_decompor_cai_para_o_tema_se_o_modelo_nao_devolver_json():
    from core.pesquisa import decompor

    class LLM:
        def stream(self, m, stop_flag=None):
            yield "não sei responder isso"
    assert decompor(LLM(), "LanceDB") == ["LanceDB"]


def test_decompor_le_o_json_mesmo_com_texto_em_volta():
    from core.pesquisa import decompor

    class LLM:
        def stream(self, m, stop_flag=None):
            yield 'Claro! {"perguntas": ["o que é", "como funciona", "prós e contras", "d", "e"]}'
    assert decompor(LLM(), "x") == ["o que é", "como funciona", "prós e contras", "d"]


def test_coletar_nao_duplica_e_respeita_o_teto():
    from core.pesquisa import MAX_FONTES, coletar

    class Chunk:
        def __init__(self, i): self.file_name, self.text, self.source_path = f"doc{i}", "t", f"p{i % 3}"

    class R:
        def retrieve(self, q):
            return type("Res", (), {"confident": True, "chunks": [Chunk(i) for i in range(10)]})()
    fontes = coletar(R(), None, ["a", "b", "c", "d"], por_pergunta_docs=10)
    assert len(fontes) <= MAX_FONTES
    assert len({f.referencia for f in fontes}) == len(fontes), "sem duplicata"


def test_pesquisa_profunda_e_um_modo_explicito():
    from core.tools import detectar_modo

    assert detectar_modo("pesquisa profunda sobre LanceDB") == ("pesquisa_profunda", "LanceDB")
    assert detectar_modo("pesquisa o LanceDB") is None       # busca normal, rápida
    assert detectar_modo("resumo do dia") == ("resumo_dia", None)
    assert detectar_modo("resumo do contrato") is None


# ================================================================= doutor
def test_doutor_nunca_derruba_e_relata_cada_item(tmp_path, monkeypatch):
    from core import doutor
    from core.config import load_config

    cfg = load_config()

    def estoura(cfg):
        raise RuntimeError("quebrou")

    monkeypatch.setattr(doutor, "VERIFICACOES", [("Ollama e modelo", estoura),
                                                  ("Ambiente (.env)", doutor._env)])
    rel = doutor.diagnosticar(cfg)
    assert len(rel.itens) == 2
    assert rel.itens[0].estado == "erro" and "quebrou" in rel.itens[0].detalhe
    assert rel.itens[1].estado == "ok"
    assert "1 ok" in rel.texto() and "1 erros" in rel.texto()
    assert rel.saudavel is False


def test_doutor_filtra_por_nome():
    from core import doutor
    from core.config import load_config

    rel = doutor.diagnosticar(load_config(), apenas=["ambiente"])
    assert [i.nome for i in rel.itens] == ["Ambiente (.env)"]


# ------------------------------------------------- o período do dia na hora
@pytest.mark.parametrize("fala,hora,ordem", [
    ("me lembra às 8 da noite de ligar pro João", 20, "ligar pro João"),
    ("me lembre às 3 da tarde de tomar o remédio", 15, "tomar o remédio"),
    ("me lembra às 12 da noite de desligar a TV", 0, "desligar a TV"),
    ("me lembra às 7 da manhã de correr", 7, "correr"),
    ("me lembre às 10 de dar comida ao gato", 10, "dar comida ao gato"),
])
def test_periodo_do_dia_muda_a_hora_e_sai_da_ordem(fala, hora, ordem):
    """"às 8 da noite" virava 08:00, e o "da noite" entrava no lembrete."""
    from core.tools import detectar_agendamento

    tipo, quando, o = detectar_agendamento(fala)
    assert tipo == "once"
    assert datetime.fromisoformat(quando).hour == hora
    assert o == ordem


def test_todo_dia_da_noite():
    from core.tools import detectar_agendamento

    assert detectar_agendamento("todo dia às 9 da noite faça o resumo do dia") == \
        ("cron", "0 21 * * *", "faça o resumo do dia")


def test_lembrete_nao_entregue_tenta_de_novo(tmp_path):
    """Descartado por fila cheia, o lembrete ficava "concluída" — o painel
    mostrava como feito um aviso que ninguém ouviu."""
    from core.agendador import REPETIR_EM_S, TENTATIVAS_LEMBRETE, Agendador
    import sqlite3

    def fila_cheia(p, f):
        raise RuntimeError("fila cheia: a tarefa não foi entregue")

    ag = Agendador(tmp_path / "a.db", executor=fila_cheia)
    t = ag.criar("Lembrete: ligar pro João", "once",
                 datetime.fromtimestamp(time.time() + 3600).isoformat(timespec="minutes"))
    for tentativa in range(TENTATIVAS_LEMBRETE):
        con = sqlite3.connect(tmp_path / "a.db")
        con.execute("UPDATE tarefas SET proxima=? WHERE id=?", (time.time() - 1, t.id))
        con.commit(); con.close()
        antes = time.time()
        assert ag.tique()[0]["ok"] is False
        tarefa = ag.obter(t.id)
        if tentativa < TENTATIVAS_LEMBRETE - 1:
            assert tarefa.estado == "ativa"
            assert tarefa.proxima >= antes + REPETIR_EM_S - 1
    assert ag.obter(t.id).estado == "concluida", "desiste depois de N tentativas"
