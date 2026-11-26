# -*- coding: utf-8 -*-
"""Testes e trabalhos (core/avaliacoes.py, 11/11).

O caso: o Tiago diz "tenho teste de Matemática na sexta" ao PC, e o JARVIS
tem de guardar a data CERTA, lembrá-lo de estudar, contar os dias no bom dia
do WhatsApp (que é a VPS a montar) e responder "quando é o teste de Física?"
também pela Siri. Sem o modelo: datas são uma tabela.

O dia de referência é quarta-feira, 11 de novembro de 2026, às 9h.
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from core import avaliacoes as av
from core.agendador import Agendador
from tests.test_remoto import cliente  # noqa: F401  (fixture)

QUARTA = date(2026, 11, 11)
AGORA = datetime(2026, 11, 11, 9, 0)


@pytest.fixture(autouse=True)
def _relogio(monkeypatch):
    """O relógio dos testes é quarta, 9h — também para o agendador, que
    recusa "essa data já passou" pelo relógio verdadeiro (corrido depois das
    18h, o lembrete de hoje às 18h falhava) e para a VPS (info_agora)."""
    import core.agendador as agendador_mod
    from core import info_agora

    monkeypatch.setattr(av, "agora", lambda: AGORA)
    monkeypatch.setattr(info_agora, "agora_local", lambda: AGORA.astimezone())
    monkeypatch.setattr(agendador_mod, "time", SimpleNamespace(
        time=lambda: AGORA.timestamp(), strftime=time.strftime, localtime=time.localtime))


@pytest.fixture
def loja(tmp_path):
    lj = av.Avaliacoes(tmp_path / "avaliacoes.json")
    lj.ligar_agendador(Agendador(tmp_path / "agenda.db"))
    return lj


def _d(texto, hoje=QUARTA):
    return av.detectar(texto, hoje)


def _diz(lj, texto, hoje=QUARTA):
    pedido = _d(texto, hoje)
    assert pedido is not None, texto
    return av.responder(pedido, lj, hoje=hoje)


# ================================================================ datas
@pytest.mark.parametrize("fala,esperado", [
    ("na sexta", date(2026, 11, 13)),
    ("sexta-feira", date(2026, 11, 13)),
    ("amanhã", date(2026, 11, 12)),
    ("depois de amanhã", date(2026, 11, 13)),
    ("hoje", QUARTA),
    ("dia 20", date(2026, 11, 20)),
    ("no dia vinte e cinco", date(2026, 11, 25)),
    ("dia 5", date(2026, 12, 5)),                       # o dia 5 deste mês já passou
    ("dia 31", date(2026, 12, 31)),                     # novembro não tem 31
    ("20 de novembro", date(2026, 11, 20)),
    ("a 3 de março", date(2027, 3, 3)),                 # março já passou este ano
    ("18/11", date(2026, 11, 18)),
    ("na próxima segunda", date(2026, 11, 16)),
    ("segunda que vem", date(2026, 11, 16)),
    ("sexta da próxima semana", date(2026, 11, 20)),
    ("daqui a uma semana", date(2026, 11, 18)),
    ("daqui a 3 dias", date(2026, 11, 14)),
    ("daqui a duas semanas", date(2026, 11, 25)),
])
def test_datas_relativas_a_hoje(fala, esperado):
    assert av.resolver_data(av._sem_acento(fala), QUARTA) == (esperado, False)


def test_o_dia_da_semana_de_hoje_e_o_da_semana_que_vem():
    """"Tenho teste na quarta", dito numa quarta: se fosse hoje dizia-se
    "hoje". "Esta quarta" é que é hoje."""
    assert _d("tenho teste de Matemática na quarta")["data"] == date(2026, 11, 18)
    assert _d("tenho teste de Matemática esta quarta")["data"] == QUARTA
    sexta = date(2026, 11, 13)
    assert _d("tenho teste de Matemática na sexta", sexta)["data"] == date(2026, 11, 20)


def test_proxima_semana_sem_dia_nao_e_data():
    assert av.resolver_data("na proxima semana", QUARTA) == (None, True)
    p = _d("tenho teste de Matemática na próxima semana")
    assert p["acao"] == "adicionar" and p["data"] is None and p["data_vaga"]


def test_ao_fim_do_ano_o_dia_vira_o_ano():
    assert av.resolver_data("dia 3", date(2026, 12, 20)) == (date(2027, 1, 3), False)
    assert av.resolver_data("10 de janeiro", date(2026, 12, 20)) == (date(2027, 1, 10), False)


# ============================================================== detetar
@pytest.mark.parametrize("fala,acao,tipo,discs", [
    ("Jarvis, tenho teste de Matemática na sexta", "adicionar", "teste", ["Matemática"]),
    ("tenho teste de português dia 20", "adicionar", "teste", ["Português"]),
    ("tenho um trabalho de História para entregar dia 25", "adicionar", "trabalho",
     ["História"]),
    ("apresentação de Inglês na terça", "adicionar", "apresentacao", ["Inglês"]),
    ("vou ter exame nacional de matemática a 20 de junho", "adicionar", "exame",
     ["Matemática"]),
    ("tenho de entregar o trabalho de história daqui a uma semana", "adicionar",
     "trabalho", ["História"]),
    ("há teste de francês na segunda", "adicionar", "teste", ["Francês"]),
    ("tenho mini-teste de ciências 18/11", "adicionar", "teste", ["Ciências Naturais"]),
    ("lembra-me que tenho teste de mat na sexta", "adicionar", "teste", ["Matemática"]),
    ("anota que tenho teste de geografia dia 3 de dezembro", "adicionar", "teste",
     ["Geografia"]),
    ("tenho teste de matemática e de português na sexta", "adicionar", "teste",
     ["Matemática", "Português"]),
    ("tenho teste de cidadania e desenvolvimento amanhã", "adicionar", "teste",
     ["Cidadania e Desenvolvimento"]),
    ("tenho teste de física e química dia 20", "adicionar", "teste", ["Físico-Química"]),
    ("que testes tenho?", "listar", "teste", []),
    ("o que tenho para entregar esta semana?", "listar", "trabalho", []),
    ("tenho algum teste esta semana?", "listar", "teste", []),
    ("quais são os meus trabalhos?", "listar", "trabalho", []),
    ("quando é o teste de Física?", "quando", "teste", ["Físico-Química"]),
    ("que dia é o teste de Física?", "quando", "teste", ["Físico-Química"]),
    ("quantos dias faltam para o teste de matemática?", "quando", "teste", ["Matemática"]),
    ("tenho teste de Matemática na sexta?", "quando", "teste", ["Matemática"]),
    ("já fiz o teste de Matemática", "feito", "teste", ["Matemática"]),
    ("entreguei o trabalho de história", "feito", "trabalho", ["História"]),
    ("o teste de matemática já passou", "feito", "teste", ["Matemática"]),
    ("marca o teste de matemática como feito", "feito", "teste", ["Matemática"]),
    ("cancela o trabalho de História", "remover", "trabalho", ["História"]),
    ("esquece o teste de história", "remover", "teste", ["História"]),
    ("o teste de Química passou para quinta", "mudar", "teste", ["Físico-Química"]),
    ("adiaram o teste de inglês para dia 27", "mudar", "teste", ["Inglês"]),
])
def test_detecta_as_falas(fala, acao, tipo, discs):
    p = _d(fala)
    assert p is not None, fala
    assert (p["acao"], p["tipo"], p["disciplinas"]) == (acao, tipo, discs)


def test_disciplina_fora_do_horario_fica_como_se_disse():
    assert _d("tenho teste de condução dia 5")["disciplinas"] == ["Condução"]


@pytest.mark.parametrize("fala", [
    "tenho trabalho amanhã",                 # o emprego, não a escola
    "tenho uma apresentação amanhã",
    "tenho um teste para ti",
    "faz um teste ao microfone",
    "teste de som",
    "isto é um teste",
    "vou estudar para o teste de matemática",
    "tenho de estudar para o teste de matemática de sexta",
    "que aulas tenho amanhã?",
    "vai chover amanhã?",
    "que horas são?",
])
def test_nao_e_teste_nem_trabalho(fala):
    assert _d(fala) is None


@pytest.mark.parametrize("fala", [
    "me lembra às 18 de estudar para o teste de matemática",   # lembrete com hora
    "me lembra daqui a 10 minutos do trabalho de história",
    "manda mensagem ao pai a dizer que tenho teste amanhã",    # recado
    "cancela o lembrete do teste de matemática",               # é do agendador
])
def test_nao_rouba_lembretes_nem_mensagens(fala):
    assert _d(fala) is None


def test_os_outros_detetores_continuam_donos_das_frases_deles():
    from core import horario, look_do_dia, relogio
    from core.tools import detectar_agendamento

    assert horario.detectar("que aulas tenho na sexta?", QUARTA) is not None
    assert look_do_dia.detectar("o que visto para as aulas?") is not None
    assert relogio.detectar("que dia é hoje?") is not None
    assert detectar_agendamento("me lembra às 18 de estudar para o teste") is not None


def test_anota_que_tenho_teste_nao_vira_nota():
    from core.organizador import _de_outro_modulo

    assert _de_outro_modulo("anota que tenho teste de geografia dia 3 de dezembro")
    assert not _de_outro_modulo("anota que o carro está na garagem")


# ============================================================ lembretes
def test_lembretes_do_teste_tres_dias_antes_vespera_e_manha():
    horas = av.horarios_de_lembrete("teste", date(2026, 11, 20), AGORA)
    assert horas == [datetime(2026, 11, 17, 18, 0), datetime(2026, 11, 19, 18, 0),
                     datetime(2026, 11, 20, 7, 45)]


def test_tres_dias_ja_passados_vira_dois_dias_antes():
    """Anotado na quarta o teste de sexta: estuda-se hoje à tarde."""
    horas = av.horarios_de_lembrete("teste", date(2026, 11, 13), AGORA)
    assert horas == [datetime(2026, 11, 11, 18, 0), datetime(2026, 11, 12, 18, 0),
                     datetime(2026, 11, 13, 7, 45)]


def test_lembretes_no_passado_nao_se_marcam():
    noite = datetime(2026, 11, 12, 20, 0)
    assert av.horarios_de_lembrete("teste", date(2026, 11, 13), noite) == [
        datetime(2026, 11, 13, 7, 45)]
    assert av.horarios_de_lembrete("teste", QUARTA, AGORA) == []


def test_trabalho_tem_um_lembrete_dois_dias_antes():
    assert av.horarios_de_lembrete("trabalho", date(2026, 11, 25), AGORA) == [
        datetime(2026, 11, 23, 18, 0)]
    # Já sem os dois dias: a véspera.
    assert av.horarios_de_lembrete("apresentacao", date(2026, 11, 12), AGORA) == [
        datetime(2026, 11, 11, 18, 0)]


def test_adicionar_confirma_e_marca_no_agendador(loja):
    texto = _diz(loja, "Jarvis, tenho teste de Matemática na sexta")
    assert texto == ("Anotei: teste de Matemática na sexta, dia 13. "
                     "Vou lembrar-te de estudar hoje, amanhã e sexta de manhã.")
    tarefas = loja.agendador.listar("ativa")
    assert [t.valor for t in tarefas] == ["2026-11-11T18:00", "2026-11-12T18:00",
                                          "2026-11-13T07:45"]
    assert all(t.pergunta.startswith("lembrete: ") for t in tarefas)
    assert tarefas[-1].pergunta == "lembrete: hoje é o teste de Matemática. Boa sorte!"


def test_trabalho_confirma_o_dia_do_lembrete(loja):
    assert _diz(loja, "tenho um trabalho de História para entregar dia 25") == (
        "Anotei: trabalho de História para entregar na quarta, dia 25. Lembro-te na segunda.")
    (t,) = loja.agendador.listar("ativa")
    assert t.pergunta == "lembrete: o trabalho de História é para entregar na quarta, dia 25."


def test_riscar_e_cancelar_cancelam_os_lembretes(loja):
    _diz(loja, "tenho teste de Matemática na sexta")
    _diz(loja, "tenho um trabalho de História para entregar dia 25")
    assert len(loja.agendador.listar("ativa")) == 4
    assert _diz(loja, "já fiz o teste de Matemática") == (
        "Boa! Risquei o teste de Matemática e cancelei os lembretes de estudo.")
    assert _diz(loja, "cancela o trabalho de História") == (
        "Cancelei o trabalho de História e o lembrete.")
    assert loja.agendador.listar("ativa") == []
    assert len(loja.agendador.listar("cancelada")) == 4
    assert loja.itens(QUARTA) == []


def test_mudar_a_data_troca_os_lembretes(loja):
    _diz(loja, "tenho teste de Química dia 20")
    texto = _diz(loja, "o teste de Química passou para sexta")
    assert texto == ("Mudei: o teste de Físico-Química passa para sexta, dia 13. "
                     "Vou lembrar-te de estudar hoje, amanhã e sexta de manhã.")
    (item,) = loja.itens(QUARTA)
    assert item["data"] == "2026-11-13"
    assert [t.valor for t in loja.agendador.listar("ativa")] == [
        "2026-11-11T18:00", "2026-11-12T18:00", "2026-11-13T07:45"]
    assert len(loja.agendador.listar("cancelada")) == 3


def test_o_teste_de_sexta_passou_para_segunda(loja):
    _diz(loja, "tenho teste de Matemática na sexta")
    assert "segunda, dia 16" in _diz(loja, "o teste de sexta passou para segunda")
    assert [i["data"] for i in loja.itens(QUARTA)] == ["2026-11-16"]


def test_o_mesmo_teste_duas_vezes_nao_duplica(loja):
    _diz(loja, "tenho teste de Matemática na sexta")
    assert _diz(loja, "tenho teste de matemática sexta-feira") == (
        "Já tinha anotado: teste de Matemática na sexta, dia 13.")
    assert len(loja.itens(QUARTA)) == 1
    assert len(loja.agendador.listar("ativa")) == 3


def test_sem_data_ou_sem_disciplina_pergunta_e_nao_guarda(loja):
    assert _diz(loja, "tenho teste de matemática") == (
        "Para quando é o teste de Matemática? Diz, por exemplo: tenho teste de "
        "Matemática na sexta.")
    assert _diz(loja, "tenho teste amanhã").startswith("De que disciplina é o teste?")
    assert _diz(loja, "tenho teste de matemática na próxima semana").startswith(
        "Em que dia é o teste de Matemática?")
    assert loja.itens(QUARTA) == []


def test_ja_nao_ha_tempo_para_lembretes(loja):
    assert _diz(loja, "tenho teste de Matemática hoje") == (
        "Anotei: teste de Matemática hoje. Já não vou a tempo de lembretes de estudo. "
        "Boa sorte!")


def test_na_vps_nao_ha_lembretes(tmp_path):
    lj = av.Avaliacoes(tmp_path / "avaliacoes.json")          # sem agendador
    texto = _diz(lj, "tenho teste de Matemática na sexta")
    assert texto.endswith("Os lembretes de estudo marca-os o PC quando se ligar.")
    assert lj._itens[0]["lembretes"] is None, "fica por marcar, para o PC"


# ============================================================ respostas
def test_listar_e_quando(loja):
    _diz(loja, "tenho teste de Matemática na sexta")
    _diz(loja, "apresentação de Inglês na terça")
    _diz(loja, "tenho um trabalho de História para entregar dia 25")
    assert _diz(loja, "que testes tenho?") == "Tens teste de Matemática na sexta, dia 13."
    assert _diz(loja, "o que tenho para entregar?") == (
        "Tens 2: apresentação de Inglês na terça, dia 17; e trabalho de História para "
        "entregar na quarta, dia 25.")
    assert _diz(loja, "o que tenho para entregar esta semana?") == (
        "Esta semana, não tens nada para entregar.")
    assert _diz(loja, "quando é o teste de matemática?") == (
        "O teste de Matemática é na sexta, dia 13: faltam 2 dias.")
    assert _diz(loja, "quando é o teste de Física?") == (
        "Não tenho nenhum teste de Físico-Química anotado.")
    assert _diz(loja, "tenho teste de Matemática na sexta?") == (
        "Sim: teste de Matemática na sexta, dia 13.")


def test_sem_disciplina_e_com_dois_pergunta_qual(loja):
    _diz(loja, "tenho teste de Matemática na sexta")
    _diz(loja, "tenho teste de Português dia 20")
    assert "Qual deles?" in _diz(loja, "já fiz o teste")
    assert len(loja.itens(QUARTA)) == 2


# ========================================================== guardar
def test_grava_em_json_atomico_e_rele(tmp_path, loja):
    _diz(loja, "tenho teste de Matemática na sexta")
    dados = json.loads((tmp_path / "avaliacoes.json").read_text(encoding="utf-8"))
    assert dados["v"] == 1 and dados["itens"][0]["disciplina"] == "Matemática"
    assert not list(tmp_path.glob(".avaliacoes-*")), "nada de ficheiros temporários"
    outra = av.Avaliacoes(tmp_path / "avaliacoes.json")
    assert [i["disciplina"] for i in outra.itens(QUARTA)] == ["Matemática"]


def test_expira_um_dia_depois_da_data(loja):
    _diz(loja, "tenho teste de Matemática na sexta")
    sabado, domingo = date(2026, 11, 14), date(2026, 11, 15)
    assert loja.itens(sabado) == []               # já passou: não se lista
    assert len(loja._itens) == 1                  # mas ainda se guarda um dia
    loja.itens(domingo)
    assert loja._itens == []


def test_ficheiro_estragado_nao_impede_de_subir(tmp_path):
    (tmp_path / "avaliacoes.json").write_text("{isto não é json", encoding="utf-8")
    assert av.Avaliacoes(tmp_path / "avaliacoes.json").itens(QUARTA) == []


# ========================================================== bom dia
def test_secao_do_bom_dia_com_a_contagem(loja):
    _diz(loja, "tenho teste de Matemática na sexta")
    _diz(loja, "tenho um trabalho de História para entregar hoje")
    _diz(loja, "tenho exame de Geografia dia 30")       # fora dos 14 dias
    _diz(loja, "apresentação de Inglês dia 24")
    assert av.secao_bom_dia(loja, QUARTA) == (
        "📝 Testes e trabalhos\n"
        "• História (trabalho) — hoje!\n"
        "• Matemática (teste) — sexta, faltam 2 dias\n"
        "• Inglês (apresentação) — terça, 24/11, faltam 13 dias")
    assert av.secao_bom_dia(av.Avaliacoes(loja.arquivo.parent / "vazia.json"), QUARTA) == ""


def test_falado_so_os_proximos_tres_dias(loja):
    _diz(loja, "tenho teste de Matemática amanhã")
    _diz(loja, "apresentação de Inglês na terça")
    assert av.falado_proximos(loja, QUARTA) == "Atenção: teste de Matemática amanhã."


def test_bom_dia_do_whatsapp_tem_a_secao_depois_das_aulas(tmp_path, monkeypatch):
    from core import bom_dia, horario, info_agora

    monkeypatch.setattr(info_agora, "tempo", lambda *a, **k: "Sol na Aveiro.")
    monkeypatch.setattr(info_agora, "secao_noticias", lambda cfg: None)
    lj = av.loja(tmp_path)
    lj.adicionar("teste", "Matemática", date(2026, 11, 13))
    cfg = SimpleNamespace(paths=SimpleNamespace(database=tmp_path / "jarvis.db"), resumo=None)
    texto = bom_dia.montar_mensagem(cfg, None, AGORA, nome="Tiago")
    blocos = texto.split("\n\n")
    aulas = [i for i, b in enumerate(blocos) if b.startswith("📚")]
    aval = [i for i, b in enumerate(blocos) if b.startswith(av.TITULO)]
    assert aval and blocos[aval[0]] == ("📝 Testes e trabalhos\n"
                                        "• Matemática (teste) — sexta, faltam 2 dias")
    if horario.carregar() is not None and aulas:
        assert aval[0] == aulas[0] + 1
    # Sem nada guardado, a secção não existe.
    vazio = SimpleNamespace(paths=SimpleNamespace(database=tmp_path / "v" / "j.db"), resumo=None)
    assert av.TITULO not in bom_dia.montar_mensagem(vazio, None, AGORA, nome="Tiago")


# ============================================================ VPS
def test_na_vps_pelo_info_agora(tmp_path, monkeypatch):
    from core import info_agora

    monkeypatch.setattr(info_agora, "agora_local", lambda: AGORA.astimezone())
    cfg = SimpleNamespace(paths=SimpleNamespace(database=tmp_path / "jarvis.db"))
    pedido = info_agora.detectar("Jarvis, tenho teste de Matemática amanhã")
    assert pedido[0] == "avaliacoes", "ganha do 'amanhã' do tempo"
    assert info_agora.responder(pedido, cfg).startswith(
        "Anotei: teste de Matemática amanhã, dia 12.")
    pedido = info_agora.detectar("quando é o teste de matemática?")
    assert info_agora.responder(pedido, cfg) == "O teste de Matemática é amanhã, dia 12."
    assert info_agora.detectar("vai chover amanhã?")[0] == "tempo"
    assert info_agora.detectar("que aulas tenho amanhã?")[0] == "aulas"
    # O resumo falado da VPS também o diz.
    monkeypatch.setattr(info_agora, "tempo", lambda *a, **k: "")
    monkeypatch.setattr(info_agora, "secao_noticias", lambda cfg: None)
    assert "Atenção: teste de Matemática amanhã." in info_agora.resumo_sem_pc(
        cfg, None, AGORA.astimezone())


def test_na_vps_com_a_ponte_as_mudancas_vao_ao_pc(tmp_path, monkeypatch):
    from interfaces import app as app_mod

    monkeypatch.setattr(app_mod, "_sou_a_vps", lambda: True)
    monkeypatch.setattr(app_mod, "_cfg", SimpleNamespace(
        paths=SimpleNamespace(database=tmp_path / "jarvis.db")))
    monkeypatch.setattr(app_mod, "_loop_voz", None)
    monkeypatch.setattr(app_mod, "_difundir", lambda *_a: None)
    monkeypatch.setattr(app_mod, "_ponte", object())          # ponte de pé
    assert app_mod._info_na_vps("tenho teste de Matemática na sexta") is None
    assert app_mod._info_na_vps("que testes tenho?") == "Não tens testes anotados."
    monkeypatch.setattr(app_mod, "_ponte", None)              # PC desligado
    assert app_mod._info_na_vps("tenho teste de Matemática na sexta").startswith("Anotei:")
    assert [i["disciplina"] for i in av.loja(tmp_path).itens()] == ["Matemática"]


# ============================================================ PC
def test_no_pc_sem_o_modelo(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "resposta do modelo", com_contexto=False)
    a.agendador = Agendador(tmp_path / "agenda.db")
    eventos = list(a.ask("Jarvis, tenho teste de Matemática na sexta"))
    frases = " ".join(e.text for e in eventos if e.kind == "sentence")
    assert "Anotei: teste de Matemática na sexta, dia 13." in frases
    assert "Vou lembrar-te de estudar hoje, amanhã e sexta de manhã." in frases
    assert not a.llm.completou, "não passa pelo modelo"
    assert len(a.agendador.listar("ativa")) == 3
    eventos = list(a.ask("já fiz o teste de Matemática"))
    assert any("Risquei" in e.text for e in eventos if e.kind == "sentence")
    assert a.agendador.listar("ativa") == []
    assert not a.llm.completou


def test_no_pc_marca_como_feito_nao_vai_para_as_listas(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "resposta do modelo", com_contexto=False)
    list(a.ask("tenho teste de Matemática na sexta"))
    frases = " ".join(e.text for e in a.ask("marca o teste de matemática como feito")
                      if e.kind == "sentence")
    assert frases.startswith("Boa! Risquei o teste de Matemática")


def test_no_pc_o_resumo_do_dia_fala_dos_proximos(tmp_path, monkeypatch):
    from core import resumo_dia
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "resposta do modelo", com_contexto=False)
    list(a.ask("tenho teste de Matemática amanhã"))
    monkeypatch.setattr(resumo_dia, "montar", lambda cfg, assistente=None: resumo_dia.Resumo(
        secoes=[resumo_dia.Secao("data", "Hoje é quarta-feira."),
                resumo_dia.Secao("tempo", "Sol.")]))
    texto = " ".join(e.text for e in a._resumo_do_dia(time.time()) if e.kind == "sentence")
    assert "Sol. Atenção: teste de Matemática amanhã." in texto


# ========================================================= sincronizar
def _par(tmp_path):
    pc = av.Avaliacoes(tmp_path / "pc" / "avaliacoes.json",
                       agendador=Agendador(tmp_path / "pc" / "agenda.db"))
    vps = av.Avaliacoes(tmp_path / "vps" / "avaliacoes.json")
    return pc, vps


def test_item_da_vps_chega_ao_pc_e_ganha_lembretes(tmp_path):
    pc, vps = _par(tmp_path)
    vps.adicionar("teste", "Matemática", date(2026, 11, 13))       # pela Siri, PC desligado
    assert pc.fundir(vps.exportar_sync()) == 1
    (item,) = pc.itens(QUARTA)
    assert item["disciplina"] == "Matemática"
    assert len(pc.agendador.listar("ativa")) == 3
    assert pc.fundir(vps.exportar_sync()) == 0, "a mesma lista outra vez não muda nada"
    assert len(pc.agendador.listar("ativa")) == 3


def test_cancelar_no_pc_nao_ressuscita_e_cancela_na_vps(tmp_path):
    pc, vps = _par(tmp_path)
    item, _novo, _h = pc.adicionar("trabalho", "História", date(2026, 11, 25))
    vps.fundir(pc.exportar_sync())
    pc.marcar(item["id"], "removido")
    assert pc.agendador.listar("ativa") == []
    # A VPS ainda tem a cópia antiga e manda-a primeiro: não ressuscita.
    assert pc.fundir(vps.exportar_sync()) == 0
    assert pc.itens(QUARTA) == []
    vps.fundir(pc.exportar_sync())
    assert vps.itens(QUARTA) == []


def test_mudanca_mais_recente_ganha_e_reagenda(tmp_path):
    pc, vps = _par(tmp_path)
    item, _n, _h = pc.adicionar("teste", "Matemática", date(2026, 11, 20))
    vps.fundir(pc.exportar_sync())
    time.sleep(0.01)
    vps.mudar_data(item["id"], date(2026, 11, 13))                 # "passou para sexta"
    pc.fundir(vps.exportar_sync())
    assert pc.itens(QUARTA)[0]["data"] == "2026-11-13"
    assert [t.valor for t in pc.agendador.listar("ativa")] == [
        "2026-11-11T18:00", "2026-11-12T18:00", "2026-11-13T07:45"]


def test_o_que_vem_de_fora_e_validado(tmp_path):
    pc, _vps = _par(tmp_path)
    lixo = [{"id": "x" * 100, "tipo": "teste", "data": "2026-11-13"},
            {"id": "ok1", "tipo": "festa", "data": "2026-11-13", "em": 1},
            {"id": "ok2", "tipo": "teste", "data": "amanhã", "em": 1},
            {"id": "ok3", "tipo": "teste", "data": "2026-11-01", "em": 1},   # já expirou
            "nem é um dicionário",
            {"id": "ok4", "tipo": "teste", "disciplina": "M" * 500, "data": "2026-11-13",
             "estado": "ativo", "em": 1, "lembretes": ["roubado"]}]
    assert pc.fundir(lixo) == 1
    (item,) = pc._itens
    assert item["id"] == "ok4" and len(item["disciplina"]) == av.MAX_DISCIPLINA
    assert "roubado" not in (item["lembretes"] or [])


def test_observador_ve_mudancas_locais_e_nao_as_fundidas(tmp_path):
    pc, vps = _par(tmp_path)
    vistos = []
    cancelar = pc.observar(vistos.append)
    pc.adicionar("teste", "Matemática", date(2026, 11, 13))
    assert len(vistos) == 1 and vistos[0][0]["disciplina"] == "Matemática"
    assert "lembretes" not in vistos[0][0], "os ids do agendador não saem daqui"
    vps.adicionar("teste", "Português", date(2026, 11, 20))
    pc.fundir(vps.exportar_sync())
    assert len(vistos) == 1, "o que veio de fora não volta para lá (sem eco)"
    cancelar()
    pc.adicionar("exame", "Geografia", date(2026, 11, 30))
    assert len(vistos) == 1


def test_mensagem_da_ponte(tmp_path):
    from interfaces.ponte import (TIPO_AVALIACOES, aplicar_mensagem_avaliacoes,
                                  mensagem_avaliacoes)

    pc, vps = _par(tmp_path)
    vps.adicionar("teste", "Matemática", date(2026, 11, 13))
    msg = json.loads(json.dumps(mensagem_avaliacoes(vps.exportar_sync())))
    assert msg["tipo"] == TIPO_AVALIACOES == "avaliacoes" and msg["v"] == 1
    assert aplicar_mensagem_avaliacoes(pc, msg) == 1
    assert aplicar_mensagem_avaliacoes(pc, {"tipo": "memoria", "itens": []}) == 0
    assert aplicar_mensagem_avaliacoes(None, msg) == 0


class _WsFalso:
    def __init__(self, chegam=()):
        self.chegam = [json.dumps(m) for m in chegam]
        self.enviados = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self.chegam)

    def send(self, texto):
        self.enviados.append(json.loads(texto))


def _ate(condicao, prazo=5.0):
    fim = time.time() + prazo
    while time.time() < fim:
        if condicao():
            return True
        time.sleep(0.02)
    return condicao()


def test_ponte_do_pc_manda_ao_ligar_funde_o_da_vps_e_cada_mudanca(tmp_path, monkeypatch):
    from interfaces.ponte import Ponte

    pc, vps = _par(tmp_path)
    pc.adicionar("trabalho", "História", date(2026, 11, 25))
    vps.adicionar("teste", "Matemática", date(2026, 11, 13))
    ponte = Ponte(tmp_path)
    ponte.obter_avaliacoes = lambda: pc
    ws = _WsFalso([{"tipo": "avaliacoes", "v": 1, "itens": vps.exportar_sync()}])
    monkeypatch.setattr("websockets.sync.client.connect", lambda *a, **k: ws)
    monkeypatch.setattr(ponte, "pedir_local", lambda *a: pytest.fail("não é pedido"))
    ponte._uma_ligacao({"url": "wss://vps.exemplo/api/ponte", "token": "t"})

    enviados = [m for m in ws.enviados if m.get("tipo") == "avaliacoes"]
    assert [i["disciplina"] for i in enviados[0]["itens"]] == ["História"]
    assert sorted(i["disciplina"] for i in pc.itens(QUARTA)) == ["História", "Matemática"]
    assert pc._observadores == [], "a ligação caiu: o observador sai"

    ws2 = _WsFalso()
    desligar = ponte._ligar_avaliacoes(ws2)
    n = len(ws2.enviados)
    pc.adicionar("exame", "Geografia", date(2026, 11, 30))
    assert _ate(lambda: len(ws2.enviados) == n + 1)
    assert "Geografia" in [i["disciplina"] for i in ws2.enviados[-1]["itens"]]
    desligar()


def test_ponte_sem_lista_vazia_nao_manda_nada(tmp_path):
    from interfaces.ponte import Ponte

    ponte = Ponte(tmp_path)
    ws = _WsFalso()
    assert ponte._ligar_avaliacoes(ws)() is None            # sem lista ligada
    ponte.obter_avaliacoes = lambda: av.Avaliacoes(tmp_path / "vazia.json")
    ponte._ligar_avaliacoes(ws)()
    assert ws.enviados == []


def test_vps_manda_a_sua_ao_ligar_e_recebe_a_do_pc(cliente, tmp_path):
    from tests.test_ponte import TOKEN, _um_so_loop

    http, app_mod = cliente
    vps = av.loja(tmp_path)                                     # a pasta de dados da VPS
    vps.adicionar("teste", "Português", date(2026, 11, 20))     # anotado sem o PC
    pc, _ = _par(tmp_path / "outro")
    pc.adicionar("teste", "Matemática", date(2026, 11, 13))
    app_mod._ponte_envio = None
    with _um_so_loop(http, app_mod), \
            http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        msgs = []
        while not any(m.get("tipo") == "avaliacoes" for m in msgs):
            msgs.append(ws.receive_json())
        da_vps = next(m for m in msgs if m.get("tipo") == "avaliacoes")
        assert [i["disciplina"] for i in da_vps["itens"]] == ["Português"]
        ws.send_json({"tipo": "avaliacoes", "v": 1, "itens": pc.exportar_sync()})
        assert _ate(lambda: len(vps.itens(QUARTA)) == 2)
        # Uma mudança feita na VPS (a Siri com o PC a falhar) segue logo.
        vps.adicionar("exame", "Geografia", date(2026, 11, 30))
        msg = ws.receive_json()
        assert msg["tipo"] == "avaliacoes" and len(msg["itens"]) == 3
    assert _ate(lambda: vps._observadores == [])
