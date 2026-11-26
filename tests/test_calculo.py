"""Contas do cálculo, nunca do modelo (ver core/calculo.py)."""
from __future__ import annotations

import pytest

from core.calculo import responder


@pytest.mark.parametrize("fala,resposta", [
    ("quanto é 37 vezes 12?", "37 vezes 12 é 444."),
    ("quanto é 15% de 240?", "15% de 240 é 36."),
    ("quanto é 15 por cento de 80", "15 por cento de 80 é 12."),
    ("Jarvis, quanto é dois mais dois?", "Dois mais dois é 4."),
    ("calcula 1.500 dividido por 4", "1.500 dividido por 4 é 375."),
    ("quanto é 3,5 mais 1,25", "3,5 mais 1,25 é 4,75."),
    ("quanto são 3 vezes 4 mais 2", "3 vezes 4 mais 2 é 14."),
    ("quanto é 12 ao quadrado", "12 ao quadrado é 144."),
    ("quanto é a raiz quadrada de 144", "A raiz quadrada de 144 é 12."),
    ("quanto é cento e vinte mais 5", "Cento e vinte mais 5 é 125."),
    ("quanto é 10 dividido por 0", "Não dá para dividir por zero."),
])
def test_contas(fala, resposta):
    assert responder(fala) == resposta


@pytest.mark.parametrize("fala", [
    "quanto é o dólar hoje?", "quanto é que custa um iPhone?", "quanto é 7",
    "que horas são?", "quem foi Einstein?", "quanto é 2 elevado a 1000",
])
def test_o_que_nao_e_conta_segue_o_caminho_normal(fala):
    assert responder(fala) is None


def test_a_conta_nem_chega_ao_modelo(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "quatro百 quarenta e quatro")
    final = [e for e in a.ask("quanto é 37 vezes 12?") if e.kind == "done"][-1]
    assert final.text == "37 vezes 12 é 444."
