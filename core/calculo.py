"""Contas simples: do cálculo, nunca do modelo.

Visto a 01/10: "quanto é 37 vezes 12?" saiu "quatro百 quarenta e quatro" — o
modelo meteu um caractere chinês no meio do número —, e "15% de 240" levou
17 s no primeiro pedido do dia. Uma conta tem UMA resposta certa, e calculá-la
custa microssegundos. O modelo fica para o que não é conta.

Só reconhece o que é inequivocamente uma conta ("quanto é", "calcula",
"quanto dá") com números e operações; o resto segue o caminho normal.
"""
from __future__ import annotations

import ast
import math
import operator
import re
from typing import Optional

PEDIDO = re.compile(
    r"^\s*(?:(?:ei\s+)?jarvis[,\s]+)?"
    r"(?:quanto\s+(?:é|e|dá|da|fica|são|sao)|calcul[ae]|faz(?:\s+a\s+conta)?|qual\s+(?:é\s+)?o\s+resultado\s+de)"
    r"\s+(?P<expr>.+?)\s*[?!.]*\s*$",
    re.IGNORECASE,
)

_UNIDADES = {"zero": 0, "um": 1, "uma": 1, "dois": 2, "duas": 2, "três": 3, "tres": 3,
             "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9,
             "dez": 10, "onze": 11, "doze": 12, "treze": 13, "catorze": 14,
             "quatorze": 14, "quinze": 15, "dezesseis": 16, "dezasseis": 16,
             "dezessete": 17, "dezassete": 17, "dezoito": 18, "dezenove": 19,
             "dezanove": 19, "vinte": 20, "trinta": 30, "quarenta": 40,
             "cinquenta": 50, "sessenta": 60, "setenta": 70, "oitenta": 80,
             "noventa": 90, "cem": 100, "cento": 100, "duzentos": 200,
             "trezentos": 300, "quatrocentos": 400, "quinhentos": 500,
             "seiscentos": 600, "setecentos": 700, "oitocentos": 800,
             "novecentos": 900, "mil": 1000}
_PALAVRA_NUM = "|".join(sorted(_UNIDADES, key=len, reverse=True))
# "vinte e cinco", "cento e dois": palavras-número ligadas por "e".
NUMERO_POR_EXTENSO = re.compile(
    rf"\b(?:{_PALAVRA_NUM})(?:\s+e\s+(?:{_PALAVRA_NUM}))*\b", re.IGNORECASE)

# A ordem importa: as expressões mais longas primeiro ("dividido por" antes
# de "por"; "elevado a" antes de "a").
OPERADORES = [
    (re.compile(r"\s*(?:por\s+cento|%)\s+de\s+", re.I), " % "),
    (re.compile(r"\s*dividid[oa]\s+por\s+|\s*÷\s*|\s*/\s*|\s+sobre\s+", re.I), " / "),
    (re.compile(r"\s*(?:vezes|multiplicad[oa]\s+por)\s+|\s*[×*]\s*|\s+x\s+", re.I), " * "),
    (re.compile(r"\s*(?:mais)\s+|\s*\+\s*", re.I), " + "),
    (re.compile(r"\s*(?:menos)\s+|\s+-\s+", re.I), " - "),
    (re.compile(r"\s*elevad[oa]\s+(?:a|ao|à)\s+|\s*\^\s*", re.I), " ** "),
]
QUADRADO = re.compile(r"\s+(?:ao\s+quadrado)\b", re.I)
CUBO = re.compile(r"\s+(?:ao\s+cubo)\b", re.I)
RAIZ = re.compile(r"^\s*(?:a\s+)?raiz\s+quadrada\s+de\s+", re.I)

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg,
        ast.UAdd: operator.pos}


def _por_extenso(m: re.Match) -> str:
    total = 0
    for parte in re.split(r"\s+e\s+", m.group(0).lower()):
        total = total * 1000 if parte == "mil" and total else total + _UNIDADES[parte]
    return str(total)


def _numero(txt: str) -> str:
    """"1.000" (milhar) -> 1000; "1,5" -> 1.5."""
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", txt):
        return txt.replace(".", "")
    return txt.replace(",", ".")


def _avaliar(no):
    if isinstance(no, ast.Expression):
        return _avaliar(no.body)
    if isinstance(no, ast.Constant) and isinstance(no.value, (int, float)):
        return no.value
    if isinstance(no, ast.BinOp) and type(no.op) in _OPS:
        a, b = _avaliar(no.left), _avaliar(no.right)
        if isinstance(no.op, ast.Pow) and abs(b) > 100:
            raise ValueError("expoente grande demais")
        return _OPS[type(no.op)](a, b)
    if isinstance(no, ast.UnaryOp) and type(no.op) in _OPS:
        return _OPS[type(no.op)](_avaliar(no.operand))
    raise ValueError("não é uma conta")


def _formatar(valor: float) -> str:
    if abs(valor - round(valor)) < 1e-9:
        n = int(round(valor))
        return f"{n:,}".replace(",", ".") if abs(n) >= 10000 else str(n)
    texto = f"{valor:.4f}".rstrip("0").rstrip(".")
    return texto.replace(".", ",")


def calcular(expr: str) -> Optional[float]:
    """Avalia a conta falada. None se não for uma conta que se saiba fazer."""
    e = (expr or "").strip()
    raiz = bool(RAIZ.match(e))
    if raiz:
        e = RAIZ.sub("", e)
    # "por cento" antes dos números por extenso: "cento" também é 100.
    e = re.sub(r"\s*por\s+cento\b", "%", e, flags=re.I)
    e = NUMERO_POR_EXTENSO.sub(_por_extenso, e)
    for padrao, simbolo in OPERADORES:
        e = padrao.sub(simbolo, e)
    # Depois dos operadores: o "*" de "**" seria apanhado pelo das vezes.
    e = QUADRADO.sub(" ** 2", e)
    e = CUBO.sub(" ** 3", e)
    e = re.sub(r"\d[\d.,]*", lambda m: _numero(m.group(0).rstrip(".,")), e)
    # "15 % 240" é PERCENTAGEM, não resto da divisão.
    e = re.sub(r"([\d.]+)\s*%\s*([\d.]+)", r"(\1 / 100 * \2)", e)
    if not re.fullmatch(r"[\d.\s+\-*/()]+", e) or not re.search(r"\d", e):
        return None
    if not re.search(r"[+\-*/]", e) and not raiz:
        return None                  # só um número: não é conta
    try:
        valor = float(_avaliar(ast.parse(e, mode="eval")))
    except ZeroDivisionError:
        return float("nan")
    except (SyntaxError, ValueError, TypeError, OverflowError):
        return None
    if raiz:
        if valor < 0:
            return None
        valor = math.sqrt(valor)
    return valor


def responder(fala: str) -> Optional[str]:
    """A resposta falada para "quanto é …", ou None se não for conta."""
    m = PEDIDO.match(fala or "")
    if m is None:
        return None
    expr = m.group("expr").strip()
    valor = calcular(expr)
    if valor is None:
        return None
    if math.isnan(valor):
        return "Não dá para dividir por zero."
    return f"{expr[:1].upper()}{expr[1:]} é {_formatar(valor)}."
