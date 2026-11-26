"""Temporizadores: "defina um temporizador de 1 minuto", "timer de 1 hora e meia".

POR QUE ISTO EXISTE (25/11/2026)
A suite de QA pediu "defina um temporizador de 1 minuto" e o JARVIS respondeu
"Pronto, ele começou!" — sem temporizador nenhum: só havia o FOCO (um de cada
vez, em minutos) e os lembretes (com texto e hora). O LLM inventou a ação. E
"1 hora e meia" caía no catálogo de comandos.

DIFERENÇAS PARA O FOCO
  * vários ao mesmo tempo ("um de 5 e outro de 10 minutos" são dois pedidos);
  * segundos ("timer de 90 segundos"), horas, "e meia", "e meio";
  * o fim diz "acabou o temporizador de X", não "hora de uma pausa".
Como o foco, ficam em memória: um JARVIS reiniciado não ressuscita um
temporizador de cozinha de há duas horas. Quem quer sobreviver a reinícios
tem os lembretes.
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from core.foco import _NUM, numero_falado

MAX_S = 24 * 3600

_UNID = r"(?P<u>horas?|h|minutos?|min|mins|segundos?|seg|s)"
_PARTE = re.compile(r"(?P<n>" + _NUM + r")\s*" + _UNID + r"\b(?P<meia>\s+e\s+mei[ao])?",
                    re.IGNORECASE)
_NOME = r"(?:temporizador|timer|contador|alarme|cronometro\s+regressivo)"


def _sem_acento(t: str) -> str:
    t = unicodedata.normalize("NFKD", str(t or ""))
    return "".join(c for c in t if not unicodedata.combining(c)).lower().strip()


def duracao_falada(texto: str) -> Optional[int]:
    """Segundos de "1 hora e meia", "dois minutos e trinta segundos",
    "meia hora", "90 segundos". None se não houver duração."""
    t = _sem_acento(texto)
    total = 0.0
    achou = False
    if re.search(r"\bmeia\s+hora\b", t):
        total += 1800
        achou = True
        t = re.sub(r"\bmeia\s+hora\b", " ", t)
    for m in _PARTE.finditer(t):
        n = numero_falado(m.group("n"))
        if n is None:
            continue
        u = m.group("u").lower()
        base = 3600 if u.startswith("h") else 60 if u.startswith("m") else 1
        total += n * base
        if m.group("meia"):
            total += base / 2
        achou = True
    if not achou:
        return None
    return int(round(total))


PADRAO_CRIAR = re.compile(
    r"^\s*(?:(?:defin[ae]|definir|p[oõ]e|por|coloca|colocar|cria|criar|crie|inicia|iniciar"
    r"|liga|ligar|marca|marcar|ativa|ativar|faz|fazer|quero|configura|configurar|programa"
    r"|programar|bota|mete)\s+(?:(?:-?me\s+)|(?:pra\s+mim\s+))?)?"
    r"(?:um|uma|o|a)?\s*" + _NOME + r"\s+(?:de|para|por|com|em)\s+(?P<dur>.+?)\s*[.!?]*\s*$",
    re.IGNORECASE)
PADRAO_CANCELAR = re.compile(
    r"^\s*(?:cancel[ae]r?|par[ae]r?|desliga[r]?|apag[ae]r?|tira[r]?|remove[r]?)\s+"
    r"(?:o\s+|os\s+|todos\s+os\s+)?" + _NOME + r"(?:es|s)?" + r"\s*[.!?]*\s*$", re.IGNORECASE)
PADRAO_QUANTO = re.compile(
    r"^\s*(?:quanto\s+(?:tempo\s+)?(?:falta|resta)(?:\s+(?:no|do|para\s+o)\s+" + _NOME
    + r")?|como\s+(?:vai|esta)\s+o\s+" + _NOME + r"|(?:quais|que)\s+" + _NOME
    + r"(?:es|s)?\s+(?:tenho|estao|ha))\s*[.!?]*\s*$", re.IGNORECASE)


def detectar(texto: str, ativo: bool = False) -> Optional[Tuple[str, object]]:
    """("criar", segundos) | ("cancelar", None) | ("quanto_falta", None) | None."""
    t = _sem_acento(texto)
    t = re.sub(r"^\s*(?:(?:ei|hey|ok|o)\s+)?jarvis\b[\s,;:!.-]*", "", t)
    if not t:
        return None
    m = PADRAO_CRIAR.match(t)
    if m:
        s = duracao_falada(m.group("dur"))
        return ("criar", s) if s else None
    if ativo and PADRAO_CANCELAR.match(t):
        return ("cancelar", None)
    m = PADRAO_QUANTO.match(t)
    if m:
        explicito = re.search(_NOME, t) is not None
        if ativo or explicito:
            return ("quanto_falta", None)
    return None


def duracao_txt(segundos: float) -> str:
    """3661 -> "1 hora, 1 minuto e 1 segundo"; 5400 -> "1 hora e 30 minutos"."""
    s = max(0, int(round(segundos)))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    partes = []
    if h:
        partes.append(f"{h} hora{'s' if h != 1 else ''}")
    if m:
        partes.append(f"{m} minuto{'s' if m != 1 else ''}")
    if s or not partes:
        partes.append(f"{s} segundo{'s' if s != 1 else ''}")
    if len(partes) == 1:
        return partes[0]
    return ", ".join(partes[:-1]) + " e " + partes[-1]


@dataclass
class _Timer:
    id: int
    duracao_s: int
    fim: float
    timer: object


class Temporizadores:
    """Vários temporizadores. `criar_timer(segundos, fn)` é trocável nos
    testes (devolve algo com .start() e .cancel(), como threading.Timer)."""

    def __init__(self, notificar: Optional[Callable[[str], object]] = None,
                 relogio: Callable[[], float] = time.monotonic, criar_timer=None):
        self.notificar = notificar
        self._relogio = relogio
        self._criar_timer = criar_timer or (lambda s, f: threading.Timer(s, f))
        self._trava = threading.Lock()
        self._ativos: Dict[int, _Timer] = {}
        self._proximo = 1
        self.ao_mudar: Optional[Callable[[dict], object]] = None

    @property
    def ativo(self) -> bool:
        return bool(self._ativos)

    def para_json(self) -> dict:
        agora = self._relogio()
        with self._trava:
            lista = sorted(self._ativos.values(), key=lambda t: t.fim)
        return {"temporizadores": [
            {"id": t.id, "duracao_s": t.duracao_s,
             "restante_s": round(max(0.0, t.fim - agora), 1)} for t in lista]}

    def criar(self, segundos: int) -> str:
        segundos = int(segundos)
        if not 1 <= segundos <= MAX_S:
            return "Um temporizador tem de ter entre 1 segundo e 24 horas."
        with self._trava:
            tid = self._proximo
            self._proximo += 1
            tm = self._criar_timer(segundos, lambda: self._acabou(tid))
            try:
                tm.daemon = True
            except Exception:
                pass
            self._ativos[tid] = _Timer(tid, segundos, self._relogio() + segundos, tm)
            outros = len(self._ativos) - 1
        tm.start()
        self._avisar_mudanca("criar")
        extra = f" Tens mais {outros} a correr." if outros else ""
        return f"Temporizador de {duracao_txt(segundos)} a contar.{extra}"

    def cancelar(self) -> str:
        with self._trava:
            lista = list(self._ativos.values())
            self._ativos.clear()
        if not lista:
            return "Não há nenhum temporizador a correr."
        for t in lista:
            try:
                t.timer.cancel()
            except Exception:
                pass
        self._avisar_mudanca("cancelar")
        if len(lista) == 1:
            return f"Cancelei o temporizador de {duracao_txt(lista[0].duracao_s)}."
        return f"Cancelei os {len(lista)} temporizadores."

    def quanto_falta(self) -> str:
        agora = self._relogio()
        with self._trava:
            lista = sorted(self._ativos.values(), key=lambda t: t.fim)
        if not lista:
            return "Não há nenhum temporizador a correr."
        if len(lista) == 1:
            return f"Faltam {duracao_txt(lista[0].fim - agora)}."
        partes = [f"{duracao_txt(t.fim - agora)} no de {duracao_txt(t.duracao_s)}"
                  for t in lista]
        return "Faltam " + "; ".join(partes) + "."

    def responder(self, acao: str, arg) -> str:
        if acao == "criar":
            return self.criar(int(arg))
        return {"cancelar": self.cancelar, "quanto_falta": self.quanto_falta}[acao]()

    def _acabou(self, tid: int) -> None:
        with self._trava:
            t = self._ativos.pop(tid, None)
        if t is None:
            return                       # cancelado entretanto
        self._avisar_mudanca("fim")
        texto = f"Acabou o temporizador de {duracao_txt(t.duracao_s)}."
        if self.notificar is not None:
            try:
                self.notificar(texto)
            except Exception:
                pass

    def _avisar_mudanca(self, evento: str) -> None:
        if self.ao_mudar is None:
            return
        try:
            self.ao_mudar(dict(self.para_json(), evento=evento))
        except Exception:
            pass
