# -*- coding: utf-8 -*-
"""Atuação: Comando (volante -1..1, acelerador -1..1, travão de mão) → teclas.

Num teclado o volante é tudo ou nada. Para "meio volante" usa-se modulação
sigma-delta: a cada quadro soma-se |volante| a um acumulador e a tecla só
desce quando ele passa de 1 — com volante 0,3 a 30 quadros/s, A fica em baixo
~9 vezes por segundo, espalhadas. O carro do jogo suaviza o resto.

Só manda eventos quando o conjunto de teclas MUDA, e solta tudo em `largar`.
O SendInput real está em adapters/teclas_jogo.py (o conftest proíbe-o).
"""
from __future__ import annotations

from typing import Callable, Dict, Iterable, Optional, Set

from piloto.driving_logic import Comando


class _SigmaDelta:
    def __init__(self):
        self.acc = 0.0

    def passo(self, magnitude: float) -> bool:
        m = max(0.0, min(1.0, magnitude))
        if m >= 0.97:
            self.acc = 0.0
            return True
        if m <= 0.0:
            self.acc = 0.0
            return False
        self.acc += m
        if self.acc >= 1.0:
            self.acc -= 1.0
            return True
        return False


class Controlador:
    def __init__(self, teclas: Dict[str, str],
                 premir: Optional[Callable[[Iterable[str]], None]] = None,
                 soltar: Optional[Callable[[Iterable[str]], None]] = None):
        if premir is None or soltar is None:
            from adapters import teclas_jogo

            premir, soltar = teclas_jogo.premir, teclas_jogo.soltar
        from adapters.teclas_jogo import SCAN

        desconhecidas = [t for t in teclas.values() if t not in SCAN]
        if desconhecidas:
            raise ValueError(f"teclas sem scan code: {desconhecidas} (válidas: {sorted(SCAN)})")
        self.t = teclas
        self._premir, self._soltar = premir, soltar
        self._volante = _SigmaDelta()
        self._acel = _SigmaDelta()
        self.em_baixo: Set[str] = set()

    def aplicar(self, c: Comando) -> Set[str]:
        quer: Set[str] = set()
        if self._volante.passo(abs(c.volante)):
            quer.add(self.t["direita"] if c.volante > 0 else self.t["esquerda"])
        if self._acel.passo(abs(c.acelerador)):
            quer.add(self.t["acelerar"] if c.acelerador > 0 else self.t["travar"])
        if c.travao_mao:
            quer.add(self.t["travao_mao"])
        self._mudar(quer)
        return quer

    def _mudar(self, quer: Set[str]) -> None:
        sair = sorted(self.em_baixo - quer)
        entrar = sorted(quer - self.em_baixo)
        if sair:
            self._soltar(sair)
        if entrar:
            self._premir(entrar)
        self.em_baixo = set(quer)

    def largar(self) -> None:
        todas = sorted(set(self.t.values()) | self.em_baixo)
        try:
            self._soltar(todas)
        finally:
            self.em_baixo = set()
