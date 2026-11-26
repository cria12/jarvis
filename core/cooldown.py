"""Cooldown por ferramenta: impede repetir a mesma ação em sequência.

O PROBLEMA QUE RESOLVE
Numa aula de 40 minutos você fala "Claude" umas vinte vezes. Sem cooldown, a
fila de sugestões enche com vinte cartões idênticos e vira ruído — você para
de olhar para ela, que é o pior resultado possível para uma fila que existe
para ser olhada.

Cada ferramenta tem seu PRÓPRIO timer, independente. Abrir o Chrome não afeta
o cooldown do VS Code. Trinta minutos é o padrão que o usuário definiu.

Vale só no Modo Aula. Fora dele, se você pedir duas vezes para abrir o Claude,
é porque você quer duas vezes — não cabe ao assistente discordar.
"""
from __future__ import annotations

import time
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class Marca:
    nome: str
    em: float
    contagem: int = 1        # quantas vezes foi suprimida desde então


@dataclass
class CooldownManager:
    """Timers independentes por nome de ferramenta."""

    duracao_s: int = 1800          # 30 minutos
    _marcas: Dict[str, Marca] = field(default_factory=dict)

    # ------------------------------------------------------------ consulta
    def em_cooldown(self, nome: str) -> bool:
        return self.restante(nome) > 0

    def restante(self, nome: str) -> int:
        m = self._marcas.get(_chave(nome))
        if m is None:
            return 0
        # Truncar para int fazia um cooldown de 1 s parecer já expirado
        # imediatamente após o registo (por exemplo 0,99 s -> 0).
        falta = math.ceil(m.em + self.duracao_s - time.time())
        if falta <= 0:
            # Expirou: some do mapa para não vazar memória numa sessão longa.
            self._marcas.pop(_chave(nome), None)
            return 0
        return falta

    def suprimidas(self, nome: str) -> int:
        m = self._marcas.get(_chave(nome))
        return (m.contagem - 1) if m else 0

    # ------------------------------------------------------------ registro
    def registrar(self, nome: str) -> None:
        """Marca que a ação aconteceu agora — inicia o timer."""
        self._marcas[_chave(nome)] = Marca(nome=nome, em=time.time())

    def suprimir(self, nome: str) -> int:
        """Conta mais uma menção bloqueada. Devolve o total suprimido.

        Contar em vez de só ignorar tem valor: a linha do tempo mostra
        "Claude — mencionado mais 7 vezes", que é informação útil sobre a aula
        em vez de silêncio.
        """
        m = self._marcas.get(_chave(nome))
        if m is None:
            return 0
        m.contagem += 1
        return m.contagem - 1

    def permitir(self, nome: str) -> Tuple[bool, int]:
        """(pode_agir, segundos_restantes). Não registra nada."""
        falta = self.restante(nome)
        return (falta == 0, falta)

    # ------------------------------------------------------------ controle
    def liberar(self, nome: str) -> bool:
        """Zera o cooldown de uma ferramenta específica."""
        return self._marcas.pop(_chave(nome), None) is not None

    def limpar(self) -> None:
        self._marcas.clear()

    def ativos(self) -> List[dict]:
        """Cooldowns em vigor, para o painel mostrar a contagem regressiva."""
        saida = []
        for chave in list(self._marcas):
            m = self._marcas[chave]
            falta = self.restante(m.nome)
            if falta > 0:
                saida.append({"nome": m.nome, "restante_s": falta,
                              "suprimidas": m.contagem - 1})
        return sorted(saida, key=lambda d: -d["restante_s"])


def _chave(nome: str) -> str:
    return (nome or "").strip().lower()
