"""Lembretes como se falam: hora relativa, com dia, antes ou depois do pedido."""
from __future__ import annotations

import pytest

# ------------------------------------------- lembretes como se falam (01/10)
@pytest.mark.parametrize("fala,minutos,objetivo", [
    ("me lembra daqui a 10 minutos de beber água", 10, "beber água"),
    ("me lembra de beber água daqui a 10 minutos", 10, "beber água"),
    ("daqui a 10 minutos me lembra de beber água", 10, "beber água"),
    ("Jarvis, me lembra em meia hora de tirar o bolo", 30, "tirar o bolo"),
    ("me lembra daqui a duas horas de ir buscar a Ana", 120, "ir buscar a Ana"),
    ("me lembra daqui a uma hora e meia de sair", 90, "sair"),
    ("me avisa daqui a 5 min que acabou o tempo", 5, "acabou o tempo"),
])
def test_lembrete_relativo(fala, minutos, objetivo):
    """Visto a 01/10: "me lembra daqui a 10 minutos de beber água" caía num
    comando do catálogo, que pedia o modo edição."""
    import datetime as dt

    from core.tools import detectar_agendamento

    tipo, quando, o = detectar_agendamento(fala)
    alvo = dt.datetime.fromisoformat(quando)
    esperado = dt.datetime.now() + dt.timedelta(minutes=minutos)
    assert tipo == "once" and o == objetivo
    assert abs((alvo - esperado).total_seconds()) <= 61


@pytest.mark.parametrize("fala,hora,dias,objetivo", [
    ("me lembra amanhã às 9 de ligar pro João", "09:00", 1, "ligar pro João"),
    ("quero que você me lembre amanhã às 7 de acordar", "07:00", 1, "acordar"),
    ("lembra-me depois de amanhã às 10 da manhã de pagar a conta", "10:00", 2, "pagar a conta"),
    ("me lembra de ver o episódio 10 às 21h30", "21:30", None, "ver o episódio 10"),
    ("me lembra de ligar pra mãe às 8 da noite", "20:00", None, "ligar pra mãe"),
])
def test_lembrete_com_hora(fala, hora, dias, objetivo):
    import datetime as dt

    from core.tools import detectar_agendamento

    tipo, quando, o = detectar_agendamento(fala)
    alvo = dt.datetime.fromisoformat(quando)
    assert tipo == "once" and o == objetivo and alvo.strftime("%H:%M") == hora
    if dias is not None:
        assert alvo.date() == dt.date.today() + dt.timedelta(days=dias)


@pytest.mark.parametrize("fala", [
    "me lembra de comprar pão",               # sem hora: é outra coisa
    "lembra que eu gosto de café",            # memória, não agenda
    "eu disse que ia lembrar ele às 9",       # conversa
    "você lembra do que eu disse às 9?",
])
def test_nao_e_lembrete(fala):
    from core.tools import detectar_agendamento

    assert detectar_agendamento(fala) is None
