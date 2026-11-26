# -*- coding: utf-8 -*-
"""Hora e data: respondidas pelo relógio, nunca pelo modelo.

O CASO QUE MOTIVOU ISTO
    Perguntado "que horas são?" às 13:57 de 25 de setembro, o JARVIS respondeu
    "São 18 horas e 41 minutos, quinta-feira, 24 de setembro". A frase era de
    ONTEM: o plugin de hora a tinha produzido certinha às 18:41, ela ficou no
    histórico da conversa, e hoje o modelo viu a mesma pergunta no contexto e
    repetiu a resposta em vez de chamar a ferramenta.

    O modelo não tinha como perceber o erro: a data atual não entrava em lado
    nenhum do prompt. Ele não estava a mentir; estava cego.

A REGRA
    Hora e data são FACTOS do relógio. Não há o que interpretar, e errar custa
    caro — é a primeira coisa que alguém pergunta a um assistente de voz, e a
    resposta errada destrói a confiança em todas as outras. Então:

      1. pergunta direta sobre hora/data -> detector, resposta do relógio,
         sem modelo no caminho (e em ~0 ms, o que importa para a Siri);
      2. qualquer outra pergunta -> o prompt recebe a data de agora como
         âncora, para "amanhã", "hoje à noite" e "daqui a três dias" terem
         referência.
"""
from __future__ import annotations

import re
import time
import unicodedata
from typing import Optional

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
        "sexta-feira", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]


def _normalizar(texto: str) -> str:
    sem = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in sem if not unicodedata.combining(c)).lower().strip()


# Só perguntas DIRETAS. "Que horas abre a farmácia?" e "quantas horas faltam
# para o jogo?" não são pedidos de hora — são perguntas com a palavra "horas".
# Por isso cada padrão ancora no início ou exige a forma interrogativa inteira.
PADRAO_HORA = re.compile(
    r"^(?:(?:me\s+)?(?:diz|diga|fala)\s+)?(?:as\s+)?"
    r"(?:que\s+horas?\s+(?:sao|e|e\s+agora|sao\s+agora|tem)"
    r"|qual\s+(?:e\s+)?a\s+hora(?:\s+agora)?"
    r"|horas?\s*\??$"
    r"|(?:a\s+)?hora\s+(?:atual|agora|certa))"
    r"\s*\??\s*$")

PADRAO_DATA = re.compile(
    r"^(?:(?:me\s+)?(?:diz|diga|fala)\s+)?"
    r"(?:que\s+dia\s+(?:e\s+)?(?:hoje|e\s+hoje)"
    r"|qual\s+(?:e\s+)?a\s+data(?:\s+de\s+hoje|\s+hoje)?"
    r"|que\s+data\s+(?:e\s+)?(?:hoje|e\s+hoje)"
    r"|(?:em\s+)?que\s+dia\s+(?:da\s+semana\s+)?(?:estamos|e\s+hoje)"
    r"|hoje\s+e\s+que\s+dia)"
    r"\s*\??\s*$")


# "que dia é amanhã?" ia para o modelo, que chamava o plugin de HORA e
# respondia com a data de hoje (visto ao vivo, 28/09). Amanhã e ontem são
# tão factos do relógio como hoje.
PADRAO_DATA_RELATIVA = re.compile(
    r"^(?:(?:me\s+)?(?:diz|diga|fala)\s+)?"
    r"(?:que\s+(?:dia|data)\s+(?:e|sera|foi|era)\s+(?P<a>amanha|ontem)"
    r"|(?P<b>amanha|ontem)\s+(?:e|sera|foi|era)\s+que\s+dia"
    r"|qual\s+(?:e\s+)?a\s+data\s+de\s+(?P<c>amanha|ontem))"
    r"\s*\??\s*$")


def detectar(texto: str) -> Optional[str]:
    """'hora', 'data', 'amanha', 'ontem' ou None."""
    frase = _normalizar(texto).rstrip(".!")
    if PADRAO_HORA.search(frase):
        return "hora"
    if PADRAO_DATA.search(frase):
        return "data"
    m = PADRAO_DATA_RELATIVA.search(frase)
    if m:
        return m.group("a") or m.group("b") or m.group("c")
    return None


def _agora(instante: Optional[float] = None) -> time.struct_time:
    return time.localtime(instante if instante is not None else time.time())


def data_por_extenso(instante: Optional[float] = None) -> str:
    a = _agora(instante)
    return f"{DIAS[a.tm_wday]}, {a.tm_mday} de {MESES[a.tm_mon - 1]} de {a.tm_year}"


def hora_por_extenso(instante: Optional[float] = None) -> str:
    """Por extenso porque é FALADA: "14:05" o TTS leria "catorze dois pontos
    zero cinco"."""
    a = _agora(instante)
    if a.tm_min == 0:
        return f"{a.tm_hour} horas em ponto" if a.tm_hour != 1 else "uma hora em ponto"
    horas = "uma hora" if a.tm_hour == 1 else f"{a.tm_hour} horas"
    minutos = "um minuto" if a.tm_min == 1 else f"{a.tm_min} minutos"
    return f"{horas} e {minutos}"


def responder(tipo: str, instante: Optional[float] = None) -> str:
    if tipo == "hora":
        return f"São {hora_por_extenso(instante)}."
    base = instante if instante is not None else time.time()
    if tipo == "amanha":
        return f"Amanhã é {data_por_extenso(base + 86400)}."
    if tipo == "ontem":
        return f"Ontem foi {data_por_extenso(base - 86400)}."
    return f"Hoje é {data_por_extenso(instante)}."


def ancora(instante: Optional[float] = None) -> str:
    """A linha que entra no prompt. Curta: é contexto, não conversa."""
    a = _agora(instante)
    return (f"Agora são {a.tm_hour:02d}:{a.tm_min:02d} de "
            f"{data_por_extenso(instante)}. Use isto para qualquer referência "
            f"a hoje, amanhã ou horários; nunca repita horas ou datas que "
            f"aparecem em mensagens antigas da conversa.")
