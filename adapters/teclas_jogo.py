# -*- coding: utf-8 -*-
"""Teclas SEGURADAS para jogos (core/jogo.py): W durante 1,2 s, A+Espaço…

Diferente de adapters/teclado.py (texto) e de adapters/sistema.py (atalhos
de uma tecla): um jogo precisa de teclas PREMIDAS durante um tempo, e lê-as
pelo código físico (scan code) — o Roblox, como muitos jogos, ignora o
código virtual. Por isso SendInput com KEYEVENTF_SCANCODE.

O ÚNICO ponto que tecla de verdade é `_enviar` (o conftest proíbe-o nos
testes). Tudo o que se carregou é sempre largado — também numa exceção.
"""
from __future__ import annotations

import ctypes
import sys
import time
from typing import Callable, Iterable, List

EH_WINDOWS = sys.platform == "win32"
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

# Códigos físicos (conjunto 1) das teclas que os atalhos usam.
SCAN = {"w": 0x11, "a": 0x1E, "s": 0x1F, "d": 0x20, "e": 0x12, "q": 0x10,
        "f": 0x21, "r": 0x13, "espaco": 0x39, "shift": 0x2A, "ctrl": 0x1D}


def _enviar(scans: Iterable[int], soltar: bool) -> None:
    from adapters.teclado import INPUT_KEYBOARD, _INPUT, _INPUTUNION, _KEYBDINPUT

    bandeiras = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if soltar else 0)
    eventos = [_INPUT(type=INPUT_KEYBOARD,
                      u=_INPUTUNION(ki=_KEYBDINPUT(wVk=0, wScan=s, dwFlags=bandeiras,
                                                   time=0, dwExtraInfo=0)))
               for s in scans]
    if not eventos:
        return
    vetor = (_INPUT * len(eventos))(*eventos)
    ctypes.WinDLL("user32", use_last_error=True).SendInput(
        len(eventos), vetor, ctypes.sizeof(_INPUT))


def segurar(teclas: List[str], segundos: float, *,
            pode_continuar: Callable[[], bool] = lambda: True,
            enviar: Callable = None, dormir: Callable[[float], None] = time.sleep,
            passo: float = 0.05) -> bool:
    """Prime `teclas`, espera `segundos` (a verificar `pode_continuar` a cada
    passo) e larga. False se foi interrompido a meio. Larga SEMPRE."""
    enviar = enviar or _enviar
    scans = [SCAN[t] for t in teclas if t in SCAN]
    if not scans:
        return True
    enviar(scans, False)
    try:
        restante = max(0.0, float(segundos))
        while restante > 0:
            if not pode_continuar():
                return False
            dormir(min(passo, restante))
            restante -= passo
        return True
    finally:
        enviar(list(reversed(scans)), True)


def premir(teclas: List[str], enviar: Callable = None) -> None:
    """Carrega e DEIXA carregado (a condução contínua solta depois)."""
    scans = [SCAN[t] for t in teclas if t in SCAN]
    if scans:
        (enviar or _enviar)(scans, False)


def soltar(teclas: List[str], enviar: Callable = None) -> None:
    scans = [SCAN[t] for t in teclas if t in SCAN]
    if scans:
        (enviar or _enviar)(list(reversed(scans)), True)


def largar_tudo(enviar: Callable = None) -> None:
    """"Para!": solta todas as teclas que os atalhos alguma vez usam."""
    (enviar or _enviar)(list(SCAN.values()), True)
