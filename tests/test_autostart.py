# -*- coding: utf-8 -*-
"""O vigilante: queda e TRAVAMENTO reiniciam; arranque lento não."""
from __future__ import annotations

import subprocess

import pytest

import autostart


class _FilhoPreso:
    """Processo que nunca sai sozinho — até ser morto."""

    def __init__(self):
        self.morto = False
        self.pid = 0

    def wait(self, timeout=None):
        if self.morto:
            return 1
        raise subprocess.TimeoutExpired("x", timeout)

    def kill(self):
        self.morto = True


@pytest.fixture
def rapido(monkeypatch):
    monkeypatch.setattr(autostart, "INTERVALO_SONDA_S", 0)
    monkeypatch.setattr(autostart, "_matar_arvore", lambda f: f.kill())


def test_servidor_que_para_de_responder_e_reiniciado(rapido, monkeypatch):
    respostas = iter([(True, "")] + [(False, "painel não responde")] * 10)
    monkeypatch.setattr(autostart, "_saude", lambda porta: next(respostas))
    filho = _FilhoPreso()
    codigo, motivo = autostart._esperar_ou_travar(filho, 8765)
    assert filho.morto and codigo != 0
    assert "não responde" in motivo


def test_arranque_lento_nao_e_travamento(rapido, monkeypatch):
    """Antes da primeira resposta, falhar é normal: os modelos estão a
    carregar. Só o limite de arranque conta."""
    monkeypatch.setattr(autostart, "LIMITE_ARRANQUE_S", 10 ** 6)
    chamadas = {"n": 0}

    def saude(porta):
        chamadas["n"] += 1
        if chamadas["n"] > 20:
            filho.morto = True           # sai sozinho, com código 1
        return False, "painel não responde"

    monkeypatch.setattr(autostart, "_saude", saude)
    filho = _FilhoPreso()
    codigo, motivo = autostart._esperar_ou_travar(filho, 8765)
    assert motivo == "", "não foi o vigilante que o matou"


def test_uma_falha_isolada_nao_reinicia(rapido, monkeypatch):
    seq = [(True, ""), (False, "x"), (True, ""), (False, "x"), (True, "")]
    respostas = iter(seq)

    def saude(porta):
        try:
            return next(respostas)
        except StopIteration:
            filho.morto = True
            return True, ""

    monkeypatch.setattr(autostart, "_saude", saude)
    filho = _FilhoPreso()
    codigo, motivo = autostart._esperar_ou_travar(filho, 8765)
    assert motivo == ""


def test_turno_preso_conta_como_travado(monkeypatch):
    import io
    import json

    class _R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(autostart, "urlopen", lambda url, timeout: _R(
        json.dumps({"turno_s": autostart.LIMITE_TURNO_S + 1}).encode()))
    bom, motivo = autostart._saude(8765)
    assert not bom and "turno preso" in motivo
