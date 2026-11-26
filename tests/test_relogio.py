# -*- coding: utf-8 -*-
"""Hora e data vêm do relógio, não do modelo.

O caso real: às 13:57 de 25/09 o JARVIS respondeu "18 horas e 41 minutos,
quinta-feira, 24 de setembro" — a resposta certa de ONTEM, copiada do
histórico da conversa pelo modelo. Estes testes existem para que uma
pergunta de hora nunca mais chegue perto do modelo.
"""
from __future__ import annotations

import time

import pytest

from core import relogio

# 25/09/2026, 13:57 — uma sexta-feira. Instante fixo: teste de relógio que
# depende da hora em que corre é teste que falha à meia-noite.
INSTANTE = time.mktime((2026, 9, 25, 13, 57, 0, 0, 0, -1))


@pytest.mark.parametrize("frase", [
    "que horas são", "que horas são?", "Que horas são agora?", "que hora é",
    "qual é a hora", "qual a hora agora", "hora certa", "horas?",
    "me diz que horas são", "diz as que horas são",
])
def test_detecta_pergunta_de_hora(frase):
    assert relogio.detectar(frase) == "hora"


@pytest.mark.parametrize("frase", [
    "que dia é hoje", "que dia é hoje?", "qual é a data de hoje", "qual a data",
    "que data é hoje", "em que dia estamos", "hoje é que dia",
    "que dia da semana é hoje",
])
def test_detecta_pergunta_de_data(frase):
    assert relogio.detectar(frase) == "data"


@pytest.mark.parametrize("frase", [
    "que horas abre a farmácia",          # não é pedido de hora
    "quantas horas faltam para o jogo",
    "a reunião é a que horas",
    "horas extras no contrato",
    "que dia é o aniversário da Ana",
    "liga a tv",
    "",
])
def test_nao_sequestra_perguntas_com_a_palavra(frase):
    """"Horas" numa frase não é pedido de hora. Um detector guloso trocaria
    uma pergunta sobre o documento por uma leitura do relógio."""
    assert relogio.detectar(frase) is None


def test_resposta_vem_do_relogio():
    assert relogio.responder("hora", INSTANTE) == "São 13 horas e 57 minutos."
    assert relogio.responder("data", INSTANTE) == \
        "Hoje é sexta-feira, 25 de setembro de 2026."


def test_hora_falada_trata_singular_e_hora_cheia():
    uma_e_um = time.mktime((2026, 9, 25, 1, 1, 0, 0, 0, -1))
    assert relogio.responder("hora", uma_e_um) == "São uma hora e um minuto."
    cheia = time.mktime((2026, 9, 25, 15, 0, 0, 0, 0, -1))
    assert relogio.responder("hora", cheia) == "São 15 horas em ponto."


def test_ancora_do_prompt_tem_data_e_proibe_copiar_o_historico():
    a = relogio.ancora(INSTANTE)
    assert "13:57" in a and "25 de setembro de 2026" in a
    assert "nunca repita" in a


# --------------------------------------------------- dentro do orquestrador
def test_hora_nao_passa_pelo_modelo(tmp_path, monkeypatch):
    """A frase velha estava no histórico; o modelo repetiu-a. Com o detector,
    o modelo nem é chamado — logo não tem o que repetir."""
    from tests.test_voice import montar_assistente

    monkeypatch.setattr(
        relogio, "_agora",
        lambda instante=None: time.localtime(INSTANTE if instante is None else instante))
    a = montar_assistente(tmp_path, "São 18 horas e 41 minutos, quinta-feira.")
    eventos = list(a.ask("Jarvis, que horas são?"))
    assert a.llm.completou is False, "o modelo não devia ter sido chamado"
    assert eventos[-1].timings.get("modo") == "relogio"
    assert eventos[-1].text == "São 13 horas e 57 minutos."


def test_prompt_de_qualquer_pergunta_leva_a_data(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "ok")
    assert "Agora são" in a._fatos("o que tenho amanhã?")


def test_modo_rapido_pede_resposta_curta_e_nao_herda(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "ok")
    assert "duas frases" not in a._fatos("x")
    a.modo_rapido = True
    assert "duas frases" in a._fatos("x")


@pytest.mark.parametrize("frase,tipo", [
    ("que dia é amanhã?", "amanha"), ("que dia foi ontem?", "ontem"),
    ("amanhã é que dia?", "amanha"), ("qual é a data de amanhã", "amanha"),
])
def test_amanha_e_ontem_vem_do_relogio(frase, tipo):
    """"que dia é amanhã?" ia ao modelo, que respondia com a data de HOJE."""
    from core import relogio

    assert relogio.detectar(frase) == tipo


def test_amanha_na_virada_do_mes():
    import time as _t

    from core import relogio

    ultimo_dia = _t.mktime((2026, 9, 30, 12, 0, 0, 0, 0, -1))
    assert relogio.responder("amanha", ultimo_dia) == "Amanhã é quinta-feira, 1 de outubro de 2026."
    assert relogio.responder("ontem", ultimo_dia) == "Ontem foi terça-feira, 29 de setembro de 2026."
