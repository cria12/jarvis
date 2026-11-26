"""Horário escolar (core/horario.py + horario.yaml). Na cópia pública o
horario.yaml é um EXEMPLO (troque pelo seu); estes testes conferem-no."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from core import horario, info_agora

QUINTA = datetime(2026, 10, 22, 11, 40)       # a meio de Educação Visual


@pytest.fixture
def h():
    return horario.carregar()


def _r(frase, agora=QUINTA):
    pedido = horario.detectar(frase, agora.date())
    assert pedido is not None, frase
    return horario.responder(pedido, agora)


def test_o_ficheiro_do_projeto_carrega_e_tem_a_semana(h):
    assert h is not None
    assert [len(h.aulas(date(2026, 10, 19 + i))) for i in range(7)] == [4, 4, 4, 4, 4, 0, 0]


def test_aulas_de_hoje():
    r = _r("quais são as aulas de hoje?")
    assert r.startswith("Hoje, quinta-feira, há 4 aulas: às 8 e 30, Inglês na B2;")
    assert r.endswith("Cidadania e Desenvolvimento na A1. Acaba às 13 e 10.")


def test_amanha_e_dia_da_semana():
    assert _r("que aulas tenho amanhã?").startswith("Amanhã, sexta-feira, há 4 aulas")
    assert "TIC na sala INT" in _r("qual o meu horário de quarta?")
    assert _r("tenho aulas no sábado?") == "No sábado não há aulas."


def test_agora_e_a_seguir():
    assert _r("Jarvis, que aula tenho agora?") == (
        "Agora é Educação Visual na D1, até às 12 e 15. A seguir, às 12 e 20, "
        "Cidadania e Desenvolvimento na A1.")
    assert _r("qual é a próxima aula?") == "A próxima é às 12 e 20: Cidadania e Desenvolvimento na A1."
    assert _r("que aula tenho agora?", datetime(2026, 10, 22, 19, 0)) == \
        "Por hoje as aulas já acabaram."


def test_entrar_e_sair_sem_dizer_aula():
    assert _r("a que horas saio na terça?") == \
        "Na terça-feira a última aula é Francês na B2, e acaba às 13 e 10."
    assert _r("a que horas entro amanhã?").endswith("às 8 e 30: Português na A1.")


def test_aulas_por_turnos_dizem_as_duas():
    r = _r("aulas de segunda")
    assert "Ciências Naturais na C1 ou Físico-Química na C2 (conforme o turno)" in r
    assert r.startswith("Na segunda-feira há 4 aulas: às 8 e 30, Matemática na A1;")


@pytest.mark.parametrize("frase", [
    "entra em modo aula", "sair da aula", "estou em aula",
    "a escola do meu irmão fica onde?", "a que horas acaba o jogo?",
    "me explica isto", "vai chover amanhã?",
])
def test_o_que_nao_e_horario(frase):
    assert horario.detectar(frase, QUINTA.date()) is None


def test_na_vps_responde_pelo_info_agora():
    assert info_agora.detectar("quais são as aulas de amanhã?")[0] == "aulas"
    assert info_agora.detectar("vai chover amanhã?")[0] == "tempo"


def test_o_bom_dia_traz_as_aulas_e_sai_as_7_30(monkeypatch):
    from core import bom_dia

    monkeypatch.setattr(info_agora, "tempo", lambda *a, **k: "Faz 18 graus.")
    monkeypatch.setattr(info_agora, "secao_noticias", lambda cfg: None)
    texto = bom_dia.montar_mensagem(agora=datetime(2026, 10, 23, 7, 30), nome="Tiago")
    assert "📚 Aulas de hoje:\n• 08:30 Português na A1" in texto
    assert texto.rstrip().endswith("Acaba às 15:05.")
    monkeypatch.delenv("JARVIS_BOM_DIA", raising=False)
    assert bom_dia.HORA_PADRAO == "07:30"


def test_no_fim_de_semana_o_bom_dia_nao_fala_de_aulas(monkeypatch):
    from core import bom_dia

    monkeypatch.setattr(info_agora, "tempo", lambda *a, **k: "")
    monkeypatch.setattr(info_agora, "secao_noticias", lambda cfg: None)
    assert "Aulas" not in bom_dia.montar_mensagem(agora=datetime(2026, 10, 24, 7, 30), nome="")


def test_no_assistente_do_pc_nao_passa_pelo_modelo(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    final = [e for e in a.ask("quais são as aulas de sábado?") if e.kind == "done"][-1]
    assert "sábado" in final.text and final.text.endswith("não há aulas.")


def test_amanha_sem_aulas_leva_a_virgula():
    assert _r("quais são as aulas de amanhã?", datetime(2026, 10, 23, 9, 0)) == \
        "Amanhã, sábado, não há aulas."


def test_preposicao_da_sala():
    assert horario._onde("sala INT") == " na sala INT"
    assert horario._onde("ginásio") == " no ginásio"
    assert horario._onde("biblioteca") == " na biblioteca"
    assert horario._onde("C8") == " na C8" and horario._onde("2") == " na sala 2"
