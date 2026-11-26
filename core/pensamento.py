# -*- coding: utf-8 -*-
"""Separa o RACIOCÍNIO da RESPOSTA em modelos que pensam em voz alta.

O DeepSeek-R1 emite o raciocínio dentro de `<think>...</think>` antes da
resposta. Isso é útil para depurar e péssimo para o usuário: aqui a resposta
vira ÁUDIO, e o assistente passaria trinta segundos falando "o usuário está
perguntando sobre… deixe-me considerar…" antes de dizer qualquer coisa útil.

POR QUE UMA MÁQUINA DE ESTADOS E NÃO UM re.sub NO FINAL

Porque o texto chega em pedaços. O fluxo de voz corta a resposta em frases e
manda cada uma para o TTS assim que ela fecha — esperar o texto inteiro para
então limpar as tags devolveria a latência de ~4 s que o streaming existe para
evitar. Pior: a abertura `<think>` costuma chegar partida entre dois tokens
(`<`, `think>`), então nem "vejo a tag no pedaço" funciona.

O filtro consome token a token, segura o que pode ser o começo de uma tag e só
libera o que tem certeza de que é resposta.

DUAS FORMAS, O MESMO PROBLEMA
Versões recentes do Ollama devolvem o raciocínio num campo separado
(`message.thinking`) em vez de embutido no texto. As duas coisas convivem no
mesmo parque de modelos e de versões, então tratamos as duas: o campo, quando
existe, e a tag, sempre.
"""
from __future__ import annotations

import re
from typing import Iterator, Tuple

ABRE = "<think>"
FECHA = "</think>"

# Para limpar texto que já chegou inteiro (respostas não-streaming).
# DOTALL porque o raciocínio tem várias linhas; non-greedy para não engolir
# tudo entre o primeiro <think> e o último </think> quando há dois blocos.
BLOCO = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
# Bloco aberto e nunca fechado: acontece quando a geração é interrompida no
# meio do raciocínio (barge-in). Sem isto, o resto viraria fala.
ABERTO = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)


def limpar(texto: str) -> str:
    """Devolve só a resposta, sem os blocos de raciocínio."""
    if not texto:
        return ""
    return ABERTO.sub("", BLOCO.sub("", texto)).strip()


def separar(texto: str) -> Tuple[str, str]:
    """Devolve (resposta, raciocínio) de um texto já completo."""
    if not texto:
        return "", ""
    pensamentos = [m.group(0) for m in BLOCO.finditer(texto)]
    cru = "\n".join(pensamentos)
    for tag in (ABRE, FECHA):
        cru = re.sub(re.escape(tag), "", cru, flags=re.IGNORECASE)
    return limpar(texto), cru.strip()


class FiltroPensamento:
    """Remove `<think>...</think>` de um fluxo de tokens, sem esperar o fim.

    Uso:
        filtro = FiltroPensamento()
        for token in stream:
            for limpo in filtro.push(token):
                ...
        resto = filtro.flush()

    O raciocínio removido fica em `.pensamento`, para o modo de depuração.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._dentro = False
        self.pensamento = ""

    def push(self, token: str) -> Iterator[str]:
        """Consome um pedaço e devolve o que já é seguramente resposta."""
        if not token:
            return
        self._buffer += token
        while self._buffer:
            if self._dentro:
                fim = self._acha(FECHA)
                if fim < 0:
                    # Ainda dentro do raciocínio. Guarda tudo menos um rabo do
                    # tamanho da tag de fechamento, que pode estar chegando
                    # partido entre dois tokens.
                    corte = max(0, len(self._buffer) - len(FECHA))
                    self.pensamento += self._buffer[:corte]
                    self._buffer = self._buffer[corte:]
                    return
                self.pensamento += self._buffer[:fim]
                self._buffer = self._buffer[fim + len(FECHA):]
                self._dentro = False
                continue

            inicio = self._acha(ABRE)
            if inicio < 0:
                # Segura um rabo que possa ser o começo de "<think>" partido
                # entre tokens. É este pedaço que impede o "<" de vazar para
                # o TTS e virar um "menor que" falado em voz alta.
                seguro = len(self._buffer) - self._maior_prefixo_de_tag()
                if seguro > 0:
                    saida, self._buffer = self._buffer[:seguro], self._buffer[seguro:]
                    yield saida
                return
            if inicio > 0:
                yield self._buffer[:inicio]
            self._buffer = self._buffer[inicio + len(ABRE):]
            self._dentro = True

    def flush(self) -> str:
        """O que sobrou no fim. Vazio se a geração parou dentro do raciocínio."""
        resto, self._buffer = self._buffer, ""
        if self._dentro:
            # Interrompido no meio de pensar: nada disso é resposta.
            self.pensamento += resto
            return ""
        return resto

    # ------------------------------------------------------------ internos
    def _acha(self, tag: str) -> int:
        return self._buffer.lower().find(tag)

    def _maior_prefixo_de_tag(self) -> int:
        """Quantos caracteres do fim do buffer podem ser um `<think>` nascendo."""
        baixo = self._buffer.lower()
        for n in range(min(len(ABRE) - 1, len(baixo)), 0, -1):
            if baixo.endswith(ABRE[:n]):
                return n
        return 0
