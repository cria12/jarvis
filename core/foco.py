"""Temporizador de foco ("foco de 25 minutos"), com pausa e "quanto falta?".

UM SÓ FOCO DE CADA VEZ, EM MEMÓRIA
Não vai para a base: um foco é coisa de agora, e um JARVIS reiniciado a meio
de um foco de 25 minutos não deve ressuscitá-lo meia hora depois a dizer
"acabou". Quem quer um aviso que sobreviva a reinícios tem os lembretes.

O FIM AVISA POR DOIS CAMINHOS
`notificar(texto)` é ligado pelo loop de voz (ver core/organizador.py): fala
no PC e manda para o WhatsApp pelo mesmo `avisar` dos lembretes. Quem está
concentrado pode ter tirado os auscultadores — e quem pediu o foco pela Siri
nem está ao pé do alto-falante.

RELÓGIO MONOTÓNICO
time.monotonic e não time.time: acertar o relógio do Windows (ou o NTP) a
meio de um foco não pode encurtá-lo nem esticá-lo.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Callable, Optional

DURACAO_PADRAO_MIN = 25
MAX_MIN = 240

_UNIDADES = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "três": 3, "tres": 3,
             "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9}
_DEZENAS = {"dez": 10, "quinze": 15, "vinte": 20, "trinta": 30, "quarenta": 40,
            "cinquenta": 50, "sessenta": 60, "noventa": 90}


def numero_falado(texto: str) -> Optional[int]:
    """"25", "vinte e cinco", "quarenta", "meia hora" (30), "uma hora" (60)."""
    t = (texto or "").strip().lower()
    if t.isdigit():
        return int(t)
    if t in ("meia hora", "meia"):
        return 30
    total = 0
    for parte in re.split(r"\s+e\s+|\s+", t):
        if parte in _DEZENAS:
            total += _DEZENAS[parte]
        elif parte in _UNIDADES:
            total += _UNIDADES[parte]
        elif parte:
            return None
    return total or None


_NUM = (r"\d{1,3}|(?:dez|quinze|vinte|trinta|quarenta|cinquenta|sessenta|noventa)"
        r"(?:\s+e\s+(?:um|uma|dois|duas|tr[êe]s|quatro|cinco|seis|sete|oito|nove))?"
        r"|um|uma|dois|duas|tr[êe]s|quatro|cinco|seis|sete|oito|nove")
_FIM = r"\s*[.!?]*\s*$"

PADRAO_INICIAR = re.compile(
    r"^\s*(?P<verbo>(?:come[çc]a|come[çc]ar|inicia|iniciar|liga|ligar|ativa|ativar|faz|fazer|"
    r"quero|p[õo]e|marca)\s+(?:um\s+|uma\s+|o\s+|a\s+)?)?"
    r"(?P<tipo>(?:modo|sess[ãa]o|temporizador|bloco)\s+(?:de\s+)?)?"
    r"(?P<nome>foco|pomodoro|concentra[çc][ãa]o)"
    r"(?:\s+(?:de|por|com)\s+(?:(?P<n>" + _NUM + r")\s*(?P<u>minutos?|min|horas?|h)\b"
    r"|(?P<meia>meia\s+hora)))?"
    r"(?:\s+(?:para|pra|em|no|na|sobre)\s+(?P<tema>.+?))?" + _FIM,
    re.IGNORECASE,
)
PADRAO_PAUSAR = re.compile(
    r"^\s*(?:paus[ae]r?|suspend[ae]r?)\s+(?:o\s+)?(?:foco|pomodoro|temporizador)" + _FIM,
    re.IGNORECASE)
PADRAO_RETOMAR = re.compile(
    r"^\s*(?:retom[ae]r?|continu[ae]r?|reinici[ae]r?|despaus[ae]r?)\s+(?:o\s+)?"
    r"(?:foco|pomodoro|temporizador)" + _FIM, re.IGNORECASE)
PADRAO_CANCELAR = re.compile(
    r"^\s*(?:cancel[ae]r?|par[ae]r?|termin[ae]r?|acab[ae]r?|encerr[ae]r?|desliga|desligar)"
    r"\s+(?:o\s+)?(?:modo\s+)?(?:foco|pomodoro|temporizador)" + _FIM, re.IGNORECASE)
PADRAO_QUANTO_FALTA = re.compile(
    r"^\s*(?:quanto\s+(?:tempo\s+)?(?:falta|resta|ainda\s+falta)"
    r"(?:\s+(?:no|do|ao|para\s+o\s+fim\s+do|pro\s+fim\s+do)\s+(?:foco|pomodoro))?"
    r"|como\s+(?:vai|est[áa])\s+o\s+(?:foco|pomodoro))" + _FIM,
    re.IGNORECASE)


def detectar(texto: str, ativo: bool = False):
    """(acao, argumento) ou None.

    "quanto falta?" sozinho só é do foco QUANDO HÁ UM FOCO: sem ele, é uma
    pergunta qualquer ("quanto falta para o Natal?" nem chega a casar, mas
    "quanto falta?" a seguir a uma conversa sobre uma viagem não é nosso).
    """
    t = (texto or "").strip()
    if not t:
        return None
    if PADRAO_PAUSAR.match(t):
        return ("pausar", None)
    if PADRAO_RETOMAR.match(t):
        return ("retomar", None)
    if PADRAO_CANCELAR.match(t):
        return ("cancelar", None)
    m = PADRAO_QUANTO_FALTA.match(t)
    if m:
        explicito = re.search(r"foco|pomodoro", t, re.IGNORECASE) is not None
        if ativo or explicito:
            return ("quanto_falta", None)
        return None
    m = PADRAO_INICIAR.match(t)
    if m:
        # "foco no Chrome" é PÔR A JANELA À FRENTE (tools.PADRAO_FOCO), não um
        # temporizador. "foco" nu seguido de um alvo, sem duração, sem verbo
        # e sem "modo/sessão", fica para o detetor de janelas.
        nu = (not m.group("verbo") and not m.group("tipo")
              and m.group("nome").lower() == "foco"
              and not m.group("n") and not m.group("meia"))
        if nu and m.group("tema"):
            return None
        if m.group("meia"):
            minutos = 30
        elif m.group("n"):
            n = numero_falado(m.group("n"))
            if n is None:
                return None
            minutos = n * 60 if m.group("u").lower().startswith("h") else n
        else:
            minutos = DURACAO_PADRAO_MIN
        return ("iniciar", (minutos, (m.group("tema") or "").strip()))
    return None


def _duracao_txt(segundos: float) -> str:
    s = max(0, int(round(segundos)))
    m, s = divmod(s, 60)
    if m and s:
        return f"{m} minuto{'s' if m != 1 else ''} e {s} segundo{'s' if s != 1 else ''}"
    if m:
        return f"{m} minuto{'s' if m != 1 else ''}"
    return f"{s} segundo{'s' if s != 1 else ''}"


class Foco:
    """O temporizador. `criar_timer(segundos, funcao)` é trocável nos testes
    (devolve algo com .start() e .cancel(), como threading.Timer)."""

    def __init__(self, notificar: Optional[Callable[[str], object]] = None,
                 relogio: Callable[[], float] = time.monotonic,
                 criar_timer=None):
        self.notificar = notificar
        self._relogio = relogio
        self._criar_timer = criar_timer or (lambda s, f: threading.Timer(s, f))
        self._trava = threading.Lock()
        self._timer = None
        self._fim: Optional[float] = None          # instante do fim (a correr)
        self._restante_pausado: Optional[float] = None
        self.minutos = 0
        self.tema = ""
        self._geracao = 0                           # invalida timers antigos
        # Quem quer saber que o foco mudou (o app liga-o ao WebSocket: a
        # pílula mostra o tempo a descer). Recebe para_json() + "evento".
        self.ao_mudar: Optional[Callable[[dict], object]] = None

    # ----------------------------------------------------------- estado
    @property
    def ativo(self) -> bool:
        return self._fim is not None or self._restante_pausado is not None

    @property
    def pausado(self) -> bool:
        return self._restante_pausado is not None

    def restante(self) -> float:
        if self._restante_pausado is not None:
            return self._restante_pausado
        if self._fim is None:
            return 0.0
        return max(0.0, self._fim - self._relogio())

    def para_json(self) -> dict:
        return {"ativo": self.ativo, "pausado": self.pausado,
                "minutos": self.minutos, "tema": self.tema,
                "restante_s": round(self.restante(), 1)}

    # ---------------------------------------------------------- comandos
    def iniciar(self, minutos: int, tema: str = "") -> str:
        if not 1 <= int(minutos) <= MAX_MIN:
            return f"Um foco tem de ter entre 1 e {MAX_MIN} minutos."
        with self._trava:
            substituiu = self.ativo
            self._parar_timer()
            self.minutos, self.tema = int(minutos), (tema or "")[:80]
            self._armar(self.minutos * 60.0)
        self._avisar_mudanca("iniciar")
        sobre = f" em {self.tema}" if self.tema else ""
        antes = "Troquei o foco anterior. " if substituiu else ""
        return (f"{antes}Foco de {self.minutos} minutos{sobre} a começar. "
                f"Aviso quando acabar.")

    def pausar(self) -> str:
        with self._trava:
            if not self.ativo:
                return "Não há nenhum foco a correr."
            if self.pausado:
                return "O foco já está em pausa."
            self._restante_pausado = self.restante()
            self._fim = None
            self._parar_timer()
        self._avisar_mudanca("pausar")
        return f"Foco em pausa. Faltam {_duracao_txt(self._restante_pausado)}."

    def retomar(self) -> str:
        with self._trava:
            if not self.pausado:
                return ("O foco não está em pausa." if self.ativo
                        else "Não há nenhum foco para retomar.")
            resto = self._restante_pausado
            self._restante_pausado = None
            self._armar(resto)
        self._avisar_mudanca("retomar")
        return f"Foco retomado. Faltam {_duracao_txt(resto)}."

    def cancelar(self) -> str:
        with self._trava:
            if not self.ativo:
                return "Não há nenhum foco a correr."
            self._parar_timer()
            self._fim = self._restante_pausado = None
        self._avisar_mudanca("cancelar")
        return "Foco cancelado."

    def quanto_falta(self) -> str:
        if not self.ativo:
            return "Não há nenhum foco a correr."
        pausa = " (em pausa)" if self.pausado else ""
        return f"Faltam {_duracao_txt(self.restante())} de foco{pausa}."

    # ---------------------------------------------------------- internos
    def _avisar_mudanca(self, evento: str) -> None:
        """Fora da trava, e engolindo erros: um cliente do WebSocket lento ou
        caído não pode atrasar nem estragar o foco."""
        if self.ao_mudar is None:
            return
        try:
            self.ao_mudar(dict(self.para_json(), evento=evento))
        except Exception:
            pass

    def _armar(self, segundos: float) -> None:
        self._geracao += 1
        geracao = self._geracao
        self._fim = self._relogio() + segundos
        self._timer = self._criar_timer(segundos, lambda: self._acabou(geracao))
        try:
            self._timer.daemon = True
        except Exception:
            pass
        self._timer.start()

    def _parar_timer(self) -> None:
        self._geracao += 1
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
        self._timer = None

    def _acabou(self, geracao: int) -> None:
        with self._trava:
            # Um timer cancelado pode já ter disparado (corrida entre cancel
            # e a thread dele): a geração diz se ele ainda é o foco de agora.
            if geracao != self._geracao or self._fim is None:
                return
            self._fim = None
            self._timer = None
            minutos, tema = self.minutos, self.tema
        self._avisar_mudanca("fim")
        sobre = f" em {tema}" if tema else ""
        texto = f"Acabou o foco de {minutos} minutos{sobre}. Hora de uma pausa."
        if self.notificar is not None:
            try:
                self.notificar(texto)
            except Exception:
                pass             # o aviso falhar não pode matar a thread do timer

    def responder(self, acao: str, arg) -> str:
        if acao == "iniciar":
            minutos, tema = arg
            return self.iniciar(minutos, tema)
        return {"pausar": self.pausar, "retomar": self.retomar,
                "cancelar": self.cancelar, "quanto_falta": self.quanto_falta}[acao]()
