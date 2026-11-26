"""Barge-in com eco (28/10): com as colunas do monitor ao pé do SoloCast, o
JARVIS ouvia-se a si próprio e calava-se a meio de cada resposta. Sem micro
real: quadros sintéticos de 512 amostras a um nível conhecido."""
from __future__ import annotations

import numpy as np

from tests.test_voice_loop import montar_loop


def _quadro(dbfs: float) -> bytes:
    amp = 32768.0 * 10 ** (dbfs / 20.0)
    t = np.arange(512)
    return (amp * np.sqrt(2) * np.sin(2 * np.pi * 220 * t / 16000)).astype(np.int16).tobytes()


def _loop(tmp_path, monkeypatch):
    loop, _ = montar_loop(tmp_path, [], monkeypatch)
    loop.cfg.audio.barge_in_margem_db = 8.0
    return loop


def test_a_propria_voz_nas_colunas_nao_o_interrompe(tmp_path, monkeypatch):
    loop = _loop(tmp_path, monkeypatch)
    eco = [loop._acima_do_eco(_quadro(-30 + (i % 3))) for i in range(40)]
    assert not any(eco)                                   # 1,3 s de eco: nunca "acima"


def test_o_tiago_a_falar_perto_do_micro_interrompe(tmp_path, monkeypatch):
    loop = _loop(tmp_path, monkeypatch)
    for _ in range(20):
        loop._acima_do_eco(_quadro(-32))
    assert loop._acima_do_eco(_quadro(-18))               # 14 dB acima do eco


def test_com_auscultadores_qualquer_voz_interrompe(tmp_path, monkeypatch):
    loop = _loop(tmp_path, monkeypatch)
    for _ in range(15):
        loop._acima_do_eco(_quadro(-62))                  # o silêncio da sala
    assert loop._acima_do_eco(_quadro(-35))


def test_enquanto_aprende_o_eco_nao_interrompe(tmp_path, monkeypatch):
    loop = _loop(tmp_path, monkeypatch)
    assert not loop._acima_do_eco(_quadro(-10))           # 1º quadro: ainda não sabe o eco


def test_margem_zero_desliga_a_guarda(tmp_path, monkeypatch):
    loop = _loop(tmp_path, monkeypatch)
    loop.cfg.audio.barge_in_margem_db = 0
    assert loop._acima_do_eco(_quadro(-40))
