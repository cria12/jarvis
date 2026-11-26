# -*- coding: utf-8 -*-
"""Abrir um jogo do Roblox pela voz e o MODO JOGO (atalhos de condução).

O PEDIDO (24/10): "faz a parte de abrir o jogo e de jogar por mim".

ABRIR: "abre o How To Drift" → o link `roblox://placeId=…`
(o protocolo que o Roblox regista no Windows), com o jogo escolhido entre os
que o Tiago jogou ultimamente (core/treinador_jogos.py lê os registos). É o
mesmo que carregar em "Jogar": nada de automatizar.

"JOGAR POR MIM":
  - 24/10: atalhos de voz que carregam nas teclas ("drift à esquerda" =
    W + A + Espaço); 24/10 à tarde, condução contínua (acelerador carregado).
  - 27/10: "tudo isso para ele dirigir sozinho" → PILOTO AUTOMÁTICO por
    visão (pacote piloto/, num processo à parte): lê a estrada no ecrã e
    conduz. Liga com o modo jogo; "para" ou "eu conduzo" larga tudo, e um
    atalho manual também lhe tira o volante.
  - DESLIGADO até "liga o modo jogo" e uma confirmação: as regras do Roblox
    proíbem automatizar o jogo e a conta pode ser banida (dito ao Tiago; ele
    aceitou a 24/10). Só tecla com o Roblox À FRENTE, nunca mais de 6 s, e
    "para" solta tudo. Volta a desligado a cada arranque do JARVIS.
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

DURACAO_MAX_S = 6.0


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFD", (t or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn").strip(" .!?,")


# ------------------------------------------------------------ abrir o jogo
_ABRIR = re.compile(
    r"^\s*(?:(?:voc[êe]\s+|tu\s+)?(?:pode|podes|consegue|consegues)\s+)?"
    r"(?:abr[ae]|abrir|inici[ae]r?|entr[ae]r?\s+n[oa]|jog[ae]r?|lan[çc][ae]r?|"
    r"come[çc][ae]r?|p[õo]e|bota)\s+(?:o\s+|a\s+)?(?:jogo\s+)?(?P<nome>.+?)"
    r"(?:\s+no\s+roblox)?\s*[.!?]*\s*$", re.IGNORECASE)


def link_do_jogo(place_id: str) -> str:
    # Medido a 24/10 no Roblox da Store do Tiago: "roblox://experiences/start?
    # placeId=" não entrava no jogo; "roblox://placeId=" entrou (registo:
    # "Joining game … place 91374382281493 … referral_page:DeepLink").
    return f"roblox://placeId={place_id}"


def escolher_jogo(nome_dito: str, recentes: List[Tuple[str, str]]) -> Optional[Tuple[str, str]]:
    """(placeId, nome) do jogo recente cujo nome bate com o que foi dito.

    "how to drift", "o how to", "como fazer drift" (o Tiago chama-lhe assim)
    → "How To Drift 🏁 [NEW RACES]". Precisa de partilhar uma palavra que
    conte — "abre o Spotify" nunca vira um jogo."""
    from core.treinador_jogos import _palavras

    dito = _palavras(nome_dito) | ({"drift"} if "drift" in _norm(nome_dito) else set())
    if not dito:
        return None
    melhor, pontos = None, 0
    for pid, nome in recentes:
        comum = dito & _palavras(nome)
        if len(comum) > pontos:
            melhor, pontos = (pid, nome), len(comum)
    return melhor


# ------------------------------------------------------------ atalhos
@dataclass
class Atalho:
    nome: str
    teclas: List[str]
    segundos: float
    frase: str


# Sem acentos (o _norm tira-os antes): "à" chega como "a".
_LADO = r"(?:(?:a|para\s+a|pra|pro\s+lado)\s+)?"
ATALHOS: List[Tuple[re.Pattern, Atalho]] = [
    # 24/10, ao vivo: "vai pra frente", "agora vira a direita", "comece a
    # dirigir o carro" não eram nenhum atalho — e o modelo fingia ("Vou para
    # frente"). Agora a forma como o Tiago fala.
    (re.compile(r"^(?:(?:faz|da|fazer)\s+(?:um\s+)?drift|drifta|drift)\s+" + _LADO + r"esquerda$"),
     Atalho("drift_esquerda", ["w", "a", "espaco"], 0.7, "Drift à esquerda.")),
    (re.compile(r"^(?:(?:faz|da|fazer)\s+(?:um\s+)?drift|drifta|drift)\s+" + _LADO + r"direita$"),
     Atalho("drift_direita", ["w", "d", "espaco"], 0.7, "Drift à direita.")),
    (re.compile(r"^(?:(?:faz|da|fazer|comeca\s+a\s+fazer)\s+(?:um\s+)?drift|drifta|drift)$"),
     Atalho("drift", ["w", "espaco"], 0.6, "Drift.")),
    (re.compile(r"^(?:acelera|acelerar|vai|pisa)\s+(?:muito|a\s+fundo|tudo|no\s+fundo|com\s+tudo)$"),
     Atalho("acelera_muito", ["w"], 5.0, "A fundo.")),
    (re.compile(r"^(?:(?:vai|anda|segue|acelera|siga)\s+(?:(?:pra|para\s+a?|em)\s+)?frente"
                r"|(?:pra|para\s+a)\s+frente|frente|acelera|acelerar|vai|anda|pisa"
                r"|(?:comeca|comece|comecar)\s+a\s+(?:dirigir|conduzir|andar|correr)(?:\s+o\s+carro)?"
                r"|(?:dirige|conduz|corre)(?:\s+o\s+carro)?|arranca)$"),
     Atalho("acelera", ["w"], 0.0, "A acelerar. Diz trava para parar.")),
    (re.compile(r"^(?:(?:vai|anda|mais|acelera)\s+)?(?:devagar|devagarinho|com\s+calma|mais\s+lento)$"),
     Atalho("devagar", ["w"], 0.0, "Devagar.")),
    (re.compile(r"^(?:trava|travar|travao|freia|frear|marcha\s+atras|re|para\s+o\s+carro"
                r"|(?:vai|anda)\s+(?:pra|para)\s+tras|pra\s+tras|tras)$"),
     Atalho("trava", ["s"], 1.0, "A travar.")),
    (re.compile(r"^(?:(?:vira|vai|curva|dobra|vire)\s+)?" + _LADO + r"esquerda$"),
     Atalho("vira_esquerda", ["w", "a"], 0.35, "Esquerda.")),
    (re.compile(r"^(?:(?:vira|vai|curva|dobra|vire)\s+)?" + _LADO + r"direita$"),
     Atalho("vira_direita", ["w", "d"], 0.35, "Direita.")),
    (re.compile(r"^(?:sobe|subir|aumenta)\s+(?:a\s+)?marcha$|^marcha\s+acima$|^mete\s+a\s+proxima$"),
     Atalho("marcha_acima", ["e"], 0.08, "Marcha acima.")),
    (re.compile(r"^(?:desce|descer|baixa|reduz)\s+(?:a\s+)?marcha$|^marcha\s+abaixo$"),
     Atalho("marcha_abaixo", ["q"], 0.08, "Marcha abaixo.")),
    (re.compile(r"^(?:salta|pula|saltar|pular)$"),
     Atalho("salta", ["espaco"], 0.1, "Salto.")),
]
PARAR = re.compile(r"^(?:para|parar|solta|soltar|chega|stop|larga|pare)(?:\s+tudo)?$")
LIGAR = re.compile(
    r"^(?:(?:liga|ligar|ativa|ativar|entra\s+(?:em|no)|entrar\s+(?:em|no)|bora|abre|inicia)\s+)?"
    r"(?:o\s+)?modo\s+(?:de\s+)?jogo$"
    r"|^(?:joga|jogue|jogar|dirige|conduz)\s+(?:por|pra|para)\s+mim$")
DESLIGAR = re.compile(r"^(?:desliga|desligar|desativa|desativar|sai\s+do|sair\s+do)\s+(?:o\s+)?modo\s+(?:de\s+)?jogo$")
SIM = re.compile(r"^(?:sim|sim,?\s+liga|liga|confirmo|pode|aceito|ok|bora|claro)$")
AVISO = ("Atenção: as regras do Roblox proíbem automatizar o jogo, e a conta pode "
         "ser banida. No modo jogo eu conduzo sozinho pela imagem do ecrã, só com o "
         "Roblox à frente, e largo tudo quando disseres para. Confirmas?")
# "agora vira a direita", "ok acelera", "e trava", "vai pra frente ai".
_ANTES = re.compile(r"^(?:(?:agora|entao|e|ok|tipo|pode|por\s+favor|bora|vai\s+la|anda\s+la)[,\s]+)+")
_DEPOIS = re.compile(r"[,\s]+(?:ai|agora|ja|por\s+favor|rapido|o\s+carro)$")


def _limpo(texto: str) -> str:
    from core.generator import remover_vocativo

    t = _norm(remover_vocativo(texto or ""))
    t = _DEPOIS.sub("", _ANTES.sub("", t)).strip()
    return t


def atalho_de(texto: str) -> Optional[Atalho]:
    t = _limpo(texto)
    for padrao, at in ATALHOS:
        if padrao.match(t):
            return at
    return None


class Condutor:
    """Condução CONTÍNUA (24/10: "o carro anda, mas fica a bater em tudo").

    Antes, cada "acelera" era W durante 2,5 s às cegas, e o comando seguinte
    chegava ~7 s depois. Agora o acelerador fica carregado (ou a pulsar, em
    "devagar") até "trava"/"para", e "esquerda"/"direita"/"drift" são TOQUES
    por cima dele. Segurança: nunca mais de LIMITE_S seguidos, e tudo solta
    se o Roblox deixar de estar à frente.
    """

    LIMITE_S = 30.0
    PULSO_S = 0.35          # "devagar": W carregado/solto em alternância

    def __init__(self, a_frente: Callable[[], bool], premir: Callable, soltar: Callable,
                 relogio: Callable[[], float] = time.monotonic,
                 dormir: Callable[[float], None] = time.sleep):
        self._a_frente = a_frente
        self._premir = premir
        self._soltar = soltar
        self._relogio = relogio
        self._dormir = dormir
        self._trava = threading.Lock()
        self.acelerando = False
        self.devagar = False
        self._w_em_baixo = False
        self._ate = 0.0
        self._fio: Optional[threading.Thread] = None

    # ---------------------------------------------------- acelerador
    def acelerar(self, devagar: bool = False) -> None:
        with self._trava:
            self.acelerando, self.devagar = True, devagar
            self._ate = self._relogio() + self.LIMITE_S
        if self._fio is None or not self._fio.is_alive():
            self._fio = threading.Thread(target=self._laco, name="modo-jogo-acelerador",
                                         daemon=True)
            self._fio.start()

    def _w(self, em_baixo: bool) -> None:
        if em_baixo != self._w_em_baixo:
            (self._premir if em_baixo else self._soltar)(["w"])
            self._w_em_baixo = em_baixo

    def _laco(self) -> None:
        pulso_ate, ligado = 0.0, True
        try:
            while True:
                with self._trava:
                    ativo, devagar, ate = self.acelerando, self.devagar, self._ate
                agora = self._relogio()
                if not ativo or agora >= ate or not self._a_frente():
                    with self._trava:
                        self.acelerando = False
                    return
                if devagar:
                    if agora >= pulso_ate:
                        ligado, pulso_ate = not ligado, agora + self.PULSO_S
                    self._w(ligado)
                else:
                    self._w(True)
                self._dormir(0.03)
        finally:
            self._w(False)

    # ---------------------------------------------------- toques
    def toque(self, teclas: List[str], segundos: float) -> None:
        """Carrega `teclas` por `segundos` SEM largar o acelerador."""
        def corre():
            self._premir(teclas)
            try:
                fim = self._relogio() + min(segundos, DURACAO_MAX_S)
                while self._relogio() < fim and self._a_frente():
                    self._dormir(0.02)
            finally:
                self._soltar(teclas)

        threading.Thread(target=corre, name="modo-jogo-toque", daemon=True).start()

    def parar(self, travar: bool = False) -> None:
        with self._trava:
            self.acelerando = False
        if self._fio is not None and self._fio.is_alive():
            self._fio.join(timeout=1.0)
        self._w(False)
        if travar and self._a_frente():
            self.toque(["s"], 0.6)


class ModoJogo:
    """O estado (ligado? a confirmar?) e o que cada atalho faz."""

    def __init__(self, roblox_a_frente: Optional[Callable[[], bool]] = None,
                 roblox_aberto: Optional[Callable[[], bool]] = None,
                 condutor: Optional[Condutor] = None, largar: Optional[Callable] = None,
                 piloto=None, nome_do_jogo: Optional[Callable[[], str]] = None):
        self.ligado = False
        self._piloto = piloto
        self._nome_do_jogo = nome_do_jogo or _nome_do_jogo_real
        self.a_confirmar = False
        self._roblox_a_frente = roblox_a_frente or roblox_em_foco
        self._roblox_aberto = roblox_aberto or _roblox_aberto_real
        self._largar = largar
        if condutor is None:
            from adapters import teclas_jogo

            condutor = Condutor(self._roblox_a_frente, teclas_jogo.premir, teclas_jogo.soltar)
        self.condutor = condutor

    @property
    def aguardando(self) -> bool:
        return self.a_confirmar

    @property
    def piloto(self):
        if self._piloto is None:
            from piloto.voice_control import PilotoAutomatico

            self._piloto = PilotoAutomatico(largar=self._largar or _largar_real)
        return self._piloto

    @property
    def a_pilotar(self) -> bool:
        return self._piloto is not None and self._piloto.ativo

    def _ligar_piloto(self) -> str:
        if self.a_pilotar:
            return "O piloto automático já está a conduzir."
        # 28/10: o piloto conduziu a LOJA do "Drive A Kukirin" (trotinete, menus)
        # como se fosse a estrada do How To Drift. Só arranca num jogo de
        # conduzir, e avisa quando o jogo não é o que foi afinado.
        try:
            nome = (self._nome_do_jogo() or "").strip()
        except Exception:
            nome = ""
        falado = _nome_falado(nome)
        if nome and not JOGO_DE_CONDUZIR.search(nome):
            return (f"O jogo aberto é {falado}, que não é de conduzir. O piloto automático "
                    "só conduz em jogos de corrida e drift; os comandos de voz continuam.")
        self.condutor.parar()
        self.piloto.iniciar()
        frase = ("Piloto automático ATIVADO. Eu conduzo pela imagem do ecrã, só com o "
                 "Roblox à frente. Diz para, ou eu conduzo, para eu largar tudo.")
        if not nome:
            frase += " Não sei que jogo está aberto: se não for de carros, diz para."
        elif not JOGO_AFINADO.search(nome):
            frase += (f" Atenção: só o afinei no How To Drift; no {falado} pode conduzir mal. "
                      "Fecha os menus antes, que eu não os distingo da estrada.")
        return frase

    def tratar(self, texto: str) -> Optional[str]:
        from piloto.voice_control import DESLIGAR_PILOTO, LIGAR_PILOTO

        t = _limpo(texto)
        if self.a_confirmar:
            self.a_confirmar = False
            if SIM.match(t):
                self.ligado = True
                return "Modo jogo ligado. " + self._ligar_piloto()
            return "Ok, o modo jogo fica desligado."
        if LIGAR.match(t) or LIGAR_PILOTO.match(t):
            if self.ligado:
                return self._ligar_piloto() if LIGAR_PILOTO.match(t) or not self.a_pilotar \
                    else "O modo jogo já está ligado."
            self.a_confirmar = True
            return AVISO
        if DESLIGAR.match(t):
            self.ligado = False
            self.parar()
            return "Modo jogo desligado."
        if DESLIGAR_PILOTO.match(t) and self.ligado:
            self.parar()
            return ("Piloto automático DESATIVADO. Os comandos continuam: acelera, "
                    "esquerda, direita, drift, trava.")
        if not self.ligado:
            # 24/10: com o modo desligado, "vai pra frente" ia ao modelo, que
            # respondia "Vou para frente" sem fazer nada. Com o Roblox aberto,
            # um atalho diz como ligar — nunca finge.
            if atalho_de(t) is not None and self._roblox_aberto():
                return ("O modo jogo está desligado, por isso não carreguei em nada. "
                        "Diz: modo jogo — e eu passo a carregar nas teclas.")
            return None
        if PARAR.match(t):
            self.parar()
            return "Parei."
        at = atalho_de(t)
        if at is None:
            return None
        if not self._roblox_a_frente():
            return "Põe o Roblox à frente primeiro; só carrego nas teclas com o jogo aberto."
        if self.a_pilotar:
            # Um comando manual tira o volante ao piloto (nunca os dois juntos).
            self._piloto.parar()
            self._executar(at)
            return "Piloto desligado, conduzes tu. " + at.frase
        self._executar(at)
        return at.frase

    def _executar(self, at: Atalho) -> None:
        c = self.condutor
        if at.nome in ("acelera", "acelera_muito"):
            c.acelerar(devagar=False)
        elif at.nome == "devagar":
            c.acelerar(devagar=True)
        elif at.nome == "trava":
            c.parar(travar=True)
        else:
            # Curva, drift, marcha, salto: um toque por cima do acelerador.
            teclas = [k for k in at.teclas if not (k == "w" and c.acelerando)]
            c.toque(teclas, at.segundos)

    def parar(self) -> None:
        if self._piloto is not None:
            try:
                self._piloto.parar()
            except Exception:
                pass
        self.condutor.parar()
        try:
            (self._largar or _largar_real)()
        except Exception:
            pass


# Jogos em que o piloto pode tentar conduzir, e o único em que foi afinado.
JOGO_DE_CONDUZIR = re.compile(
    r"drift|\brac(?:e|es|ing)\b|corrida|\bcars?\b|carro|\bdriv(?:e|ing)\b|\bkart|"
    r"highway|estrada|tuning|motorista|\bbikes?\b|scooter|kukirin", re.IGNORECASE)
JOGO_AFINADO = re.compile(r"how\s+to\s+drift", re.IGNORECASE)


def _nome_do_jogo_real() -> str:
    from core import treinador_jogos as tj

    jogo = tj.jogo_atual()
    return jogo.nome if jogo is not None else ""


def _nome_falado(nome: str) -> str:
    from core.treinador_jogos import Jogo

    return Jogo("Roblox", nome).nome_falado if nome else "o jogo"


def _largar_real() -> None:
    from adapters import teclas_jogo

    teclas_jogo.largar_tudo()


def _roblox_aberto_real() -> bool:
    from core.treinador_jogos import roblox_aberto

    return roblox_aberto()


def roblox_em_foco() -> bool:
    """A janela da frente é do Roblox?"""
    try:
        import ctypes
        from ctypes import wintypes

        import psutil

        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        return "roblox" in psutil.Process(pid.value).name().lower()
    except Exception:
        return False


# ------------------------------------------------------------ abrir: fluxo
def tratar_abrir(texto: str, abrir: Optional[Callable[[str], None]] = None,
                 recentes: Optional[Callable[[], List[Tuple[str, str]]]] = None) -> Optional[str]:
    """"abre o How To Drift" → abre o jogo; None se não é um jogo recente."""
    from core.generator import remover_vocativo

    m = _ABRIR.match(remover_vocativo(texto or "").strip())
    if not m:
        return None
    if recentes is None:
        from core import treinador_jogos as tj

        def recentes():
            return [(pid, tj.nome_do_jogo(pid)) for pid in tj.places_recentes()[:8]]
    try:
        lista = [(p, n) for p, n in recentes() if n]
    except Exception:
        lista = []
    jogo = escolher_jogo(m.group("nome"), lista)
    if jogo is None:
        return None
    if abrir is None:
        from adapters.sistema import abrir_no_sistema

        abrir = abrir_no_sistema
    try:
        abrir(link_do_jogo(jogo[0]))
    except Exception:
        return "Não consegui abrir o Roblox."
    from core.treinador_jogos import Jogo

    return f"A abrir o {Jogo('Roblox', jogo[1]).nome_falado} no Roblox."
