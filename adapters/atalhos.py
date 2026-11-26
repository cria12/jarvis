# -*- coding: utf-8 -*-
"""Carregar-para-falar: segurar uma tecla e falar.

    Ctrl Direito premido  -> COMANDO: o trecho vai ao assistente sem precisar
                             de dizer "Jarvis" e sem esperar o silêncio do VAD
                             (começa ao premir, acaba ao largar).
    Alt Direito premido   -> DITADO: o trecho é transcrito, polido
                             (core/ditado_polido.py) e colado na janela em foco.

POR QUE SONDAGEM (GetAsyncKeyState) E NÃO UM HOOK (WH_KEYBOARD_LL)

O hook de baixo nível parece o certo — avisa a cada tecla, ao milissegundo —,
mas põe o JARVIS NO CAMINHO DE CADA TECLA DO PC. O Windows chama o callback
antes de entregar a tecla a qualquer programa; em Python esse callback precisa
do GIL, e o GIL é disputado pelo laço do microfone, pelo VAD e pelo streaming
do modelo. Cada tecla de cada programa passaria a esperar pelo Python. E se o
callback demorar mais que o LowLevelHooksTimeout, o Windows 7+ DESINSTALA o
hook em silêncio: o carregar-para-falar morreria sem um erro, à espera de
alguém reparar. Um hook que falha deixa o teclado da pessoa lento; uma
sondagem que falha só deixa de ouvir a tecla.

A sondagem não toca no teclado de ninguém: lê o estado das teclas quando
quer. E sai de graça, pelo mesmo motivo do Ctrl+Alt+D do jarvis_ditado.py: o
laço do microfone JÁ acorda a cada quadro de 32 ms, e é nele que se pergunta
"a tecla está em baixo?". Sem thread nova, sem laço de mensagens. A resolução
de 32 ms é folgada: um toque com menos de 250 ms é ignorado de propósito.

NÃO ENGOLE AS TECLAS. Ctrl e Alt continuam a funcionar em todo o lado. Por
isso as regras:
  * toque curto (< minimo_ms): nada — é o Ctrl de um atalho a meio;
  * outra tecla (ou clique) enquanto a tecla está premida: é um ATALHO
    (Ctrl+C, AltGr+2 para o @ no teclado português, Ctrl+clique) e a gravação
    é cancelada até as teclas serem largadas;
  * Alt largado sozinho abre o menu da janela em foco em muitos programas — e
    o Ctrl+V do ditado iria para o menu. Ao começar a ouvir com um Alt, manda-
    se uma tecla sem função (vk 0xE8, a "máscara de menu", a mesma técnica do
    AutoHotkey) para o Windows não tratar aquele Alt como um Alt sozinho.

Respeita o mudo (com o microfone desligado não há o que gravar: avisa) e o
ecrã bloqueado (as teclas do ecrã de bloqueio não são para o JARVIS).
"""
from __future__ import annotations

import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, List, Optional

# Nomes do config -> códigos de tecla virtual do Windows.
TECLAS: Dict[str, int] = {
    "ctrl_direito": 0xA3, "ctrl_esquerdo": 0xA2,
    "alt_direito": 0xA5, "alt_esquerdo": 0xA4, "altgr": 0xA5,
    "shift_direito": 0xA1, "shift_esquerdo": 0xA0,
    "win_direito": 0x5C, "menu": 0x5D, "aplicacoes": 0x5D,
    "scroll_lock": 0x91, "pause": 0x13, "insert": 0x2D,
    **{f"f{n}": 0x6F + n for n in range(1, 25)},       # F1 = 0x70 … F24 = 0x87
}
TECLAS_ALT = {0x12, 0xA4, 0xA5}
# Modificadores e teclas de estado: premê-los junto NÃO é um atalho (o AltGr
# do teclado português chega como Ctrl Esquerdo + Alt Direito, por exemplo).
MODIFICADORES = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5,
                 0x5B, 0x5C, 0x14, 0x90, 0x91}
VK_MASCARA = 0xE8          # sem função atribuída: só serve de "outra tecla"
# Fora da varredura de atalhos: a máscara (somos nós), VK_PACKET (texto
# unicode sintético) e 0xFF (reservado; alguns teclados reportam-no preso).
_NAO_E_ATALHO = MODIFICADORES | {VK_MASCARA, 0xE7, 0xFF}

COMANDO, DITADO = "comando", "ditado"


def vk_da_tecla(nome) -> Optional[int]:
    """"ctrl_direito" -> 0xA3; "" / "nenhuma" -> None (modo desligado)."""
    if nome is None:
        return None
    if isinstance(nome, int):
        return nome or None
    nome = str(nome).strip().lower().replace(" ", "_").replace("-", "_")
    if nome in ("", "nenhuma", "nenhum", "desligado", "off", "none"):
        return None
    if nome.startswith("0x"):
        try:
            return int(nome, 16) or None
        except ValueError:
            return None
    return TECLAS.get(nome)


@dataclass
class Trecho:
    """O áudio entre premir e largar (mais o preroll e a cauda)."""
    modo: str
    audio: bytes
    duracao_s: float


class Atalhos:
    """Máquina de estados do carregar-para-falar. Sem Windows dentro dela:
    quem lê as teclas, mascara o menu, toca o bipe e vê o ecrã bloqueado é
    injetado — nos testes, dublês; em produção, `criar_atalhos`.

    O laço do microfone chama `passo(quadro)` a cada volta. Enquanto
    `ocupado`, o quadro é desta classe e não vai ao VAD.
    """

    def __init__(self, vk_comando: Optional[int], vk_ditado: Optional[int], *,
                 estado: Callable[[int], bool],
                 minimo_s: float = 0.25, max_s: float = 120.0,
                 preroll_quadros: int = 6, cauda_s: float = 0.2,
                 mascarar: Optional[Callable[[], None]] = None,
                 bloqueado: Optional[Callable[[], bool]] = None,
                 emitir: Optional[Callable[[dict], None]] = None,
                 ao_comecar: Optional[Callable[[str], bool]] = None,
                 som: Optional[Callable[[str], None]] = None,
                 relogio: Callable[[], float] = time.monotonic):
        self.vks: Dict[str, int] = {}
        if vk_comando:
            self.vks[COMANDO] = vk_comando
        if vk_ditado and vk_ditado != vk_comando:
            self.vks[DITADO] = vk_ditado
        self._estado = estado
        self.minimo_s = minimo_s
        self.max_s = max_s
        self.cauda_s = cauda_s
        self._mascarar = mascarar
        self._bloqueado = bloqueado or (lambda: False)
        self._emitir = emitir or (lambda e: None)
        self.ao_comecar = ao_comecar
        self._som = som
        self._relogio = relogio
        # O preroll: quem prime a tecla e fala ao mesmo tempo come a primeira
        # sílaba sem ele (a mesma razão do preroll do TurnDetector).
        self._preroll: Deque[bytes] = deque(maxlen=max(0, preroll_quadros))
        self._quadros: List[bytes] = []
        self._modo: Optional[str] = None
        self._desde = 0.0
        self._duracao = 0.0
        self._anunciado = False
        self._cauda_ate: Optional[float] = None
        self._esperar_largar = False

    # ---------------------------------------------------------------- estado
    @property
    def ocupado(self) -> bool:
        """O quadro é do carregar-para-falar (não vai ao VAD nem ao barge-in).

        Só depois do mínimo: até lá pode ser um Ctrl de atalho, e a escuta
        normal não pode perder áudio por causa dele."""
        return self._anunciado or self._cauda_ate is not None

    @property
    def modo(self) -> Optional[str]:
        return self._modo if self._anunciado else None

    def _premida(self, vk: int) -> bool:
        try:
            return bool(self._estado(vk))
        except Exception:
            return False

    def _atalho_em_curso(self) -> bool:
        """Há outra tecla (ou botão do rato) premida além das nossas?"""
        nossas = set(self.vks.values())
        for vk in range(0x01, 0xFF):
            if vk in _NAO_E_ATALHO or vk in nossas:
                continue
            if self._premida(vk):
                return True
        return False

    def _reiniciar(self, esperar_largar: bool = False) -> None:
        self._modo = None
        self._quadros = []
        self._anunciado = False
        self._cauda_ate = None
        self._esperar_largar = esperar_largar

    def _guardar(self, quadro: Optional[bytes]) -> None:
        if quadro:
            self._preroll.append(quadro)

    # ------------------------------------------------------------------ passo
    def passo(self, quadro: Optional[bytes], mudo: bool = False) -> Optional[Trecho]:
        """Uma volta do laço do microfone. Devolve o Trecho quando ele fecha."""
        agora = self._relogio()
        if not self.vks:
            return None

        if self._cauda_ate is not None:             # largou: a última sílaba
            if quadro:
                self._quadros.append(quadro)
            if agora >= self._cauda_ate:
                return self._fechar()
            return None

        if self._modo is None:
            if self._esperar_largar:
                if any(self._premida(vk) for vk in self.vks.values()):
                    self._guardar(quadro)
                    return None
                self._esperar_largar = False
            modo = next((m for m, vk in self.vks.items() if self._premida(vk)), None)
            if modo is None:
                self._guardar(quadro)
                return None
            if self._atalho_em_curso():
                # Já havia outra tecla em baixo (Shift+Ctrl+…): atalho.
                self._reiniciar(esperar_largar=True)
                self._guardar(quadro)
                return None
            self._modo, self._desde = modo, agora
            self._quadros = list(self._preroll)
            self._preroll.clear()
            if quadro:
                self._quadros.append(quadro)
            return None

        # --- a tecla estava premida
        modo = self._modo
        if not self._premida(self.vks[modo]):
            return self._largou(agora, quadro)
        if self._atalho_em_curso():
            self._cancelar("atalho de teclado")
            return None
        if quadro:
            self._quadros.append(quadro)
        if not self._anunciado and agora - self._desde >= self.minimo_s:
            self._comecar(modo, mudo)
        elif self._anunciado and mudo:
            self._cancelar("microfone mudo")
        elif self._anunciado and agora - self._desde >= self.max_s:
            # Tecla esquecida (ou presa): fecha o que tem e espera largar.
            self._duracao = agora - self._desde
            trecho = self._fechar()
            self._esperar_largar = True
            return trecho
        return None

    def _comecar(self, modo: str, mudo: bool) -> None:
        if self.vks[modo] in TECLAS_ALT and self._mascarar is not None:
            # Antes de qualquer recusa: largar este Alt sozinho abriria o menu
            # da janela em foco, gravando ou não.
            try:
                self._mascarar()
            except Exception:
                pass
        if mudo:
            self._emitir({"tipo": "log", "nivel": "aviso",
                          "texto": "o microfone está mudo: ligue-o para falar "
                                   "com a tecla de " + modo})
            self._reiniciar(esperar_largar=True)
            return
        try:
            bloqueado = self._bloqueado()
        except Exception:
            bloqueado = False
        if bloqueado:
            self._emitir({"tipo": "log", "nivel": "aviso",
                          "texto": "PC bloqueado: a tecla de " + modo + " foi ignorada"})
            self._reiniciar(esperar_largar=True)
            return
        if self.ao_comecar is not None:
            try:
                aceite = self.ao_comecar(modo)
            except Exception:
                aceite = False
            if aceite is False:
                self._reiniciar(esperar_largar=True)
                return
        self._anunciado = True
        if self._som is not None:
            try:
                self._som(modo)
            except Exception:
                pass
        self._emitir({"tipo": "atalho", "modo": modo, "ativo": True})

    def _largou(self, agora: float, quadro: Optional[bytes]) -> Optional[Trecho]:
        if not self._anunciado:
            self._reiniciar()                 # toque curto: nada aconteceu
            self._guardar(quadro)
            return None
        if quadro:
            self._quadros.append(quadro)
        self._duracao = agora - self._desde
        if self.cauda_s <= 0:
            return self._fechar()
        self._cauda_ate = agora + self.cauda_s
        return None

    def _fechar(self) -> Trecho:
        trecho = Trecho(self._modo or COMANDO, b"".join(self._quadros), round(self._duracao, 3))
        self._emitir({"tipo": "atalho", "modo": trecho.modo, "ativo": False,
                      "duracao_s": trecho.duracao_s})
        self._reiniciar()
        return trecho

    def _cancelar(self, motivo: str) -> None:
        if self._anunciado:
            self._emitir({"tipo": "atalho", "modo": self._modo, "ativo": False,
                          "cancelado": motivo})
        self._reiniciar(esperar_largar=True)


# ------------------------------------------------------------- Windows real
def _estado_real(vk: int) -> bool:
    if _user32 is None:
        # Linux/X11 (25/11): XQueryKeymap, o mesmo "está premida AGORA?".
        from adapters import x11

        return x11.tecla_em_baixo(vk)
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


def _mascarar_menu_real() -> None:
    """vk 0xE8 premida e largada: o Alt deixa de ser "Alt sozinho"."""
    import ctypes

    if _user32 is None:
        return         # no X11 o Alt sozinho não abre menus no Xfce

    from adapters.teclado import _INPUT, _tecla

    eventos = (_INPUT * 2)(_tecla(VK_MASCARA, False), _tecla(VK_MASCARA, True))
    _user32.SendInput(2, eventos, ctypes.sizeof(_INPUT))


def _bipe(modo: str) -> None:
    """Bipe curto numa thread: o Beep do Windows bloqueia, e o laço do
    microfone não pode parar 60 ms por causa dele."""
    frequencia = 880 if modo == COMANDO else 660

    def tocar():
        try:
            import winsound

            winsound.Beep(frequencia, 60)
        except Exception:
            pass

    threading.Thread(target=tocar, name="bipe-atalho", daemon=True).start()


if sys.platform == "win32":
    import ctypes as _ctypes

    _user32 = _ctypes.WinDLL("user32", use_last_error=True)
    _user32.GetAsyncKeyState.argtypes = (_ctypes.c_int,)
    _user32.GetAsyncKeyState.restype = _ctypes.c_short
else:  # pragma: no cover - fora do Windows não há teclas para sondar
    _user32 = None


def janela_em_foco() -> tuple:
    """(título, processo) da janela que vai receber o ditado — para o estilo."""
    if _user32 is None:
        try:
            from adapters import x11

            titulo, classe, pid = x11.janela_ativa()
            return titulo, (x11.nome_do_processo(pid) or classe)
        except Exception:
            return "", ""
    try:
        from adapters import janelas

        hwnd = _user32.GetForegroundWindow()
        n = _user32.GetWindowTextLengthW(hwnd)
        buf = _ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value.strip(), janelas._nome_processo(hwnd)
    except Exception:
        return "", ""


def criar_atalhos(cfg, emitir=None, ao_comecar=None) -> Optional[Atalhos]:
    """As teclas de verdade, conforme `cfg.atalhos`. None se desligado ou
    fora do Windows."""
    a = getattr(cfg, "atalhos", None)
    if a is None or not a.habilitados:
        return None
    if _user32 is None:
        from adapters import x11

        if not x11.disponivel():
            return None
    vk_c, vk_d = vk_da_tecla(a.comando), vk_da_tecla(a.ditado)
    if vk_c is None and vk_d is None:
        return None
    from adapters import teclado

    return Atalhos(
        vk_c, vk_d, estado=lambda vk: _estado_real(vk),
        minimo_s=max(0.05, a.minimo_ms / 1000.0), max_s=a.max_s,
        preroll_quadros=cfg.audio.ms_to_frames(200), cauda_s=0.2,
        mascarar=lambda: _mascarar_menu_real(),
        # Lido a cada uso (e não copiado agora): os testes trocam-no.
        bloqueado=lambda: teclado.pc_bloqueado(),
        emitir=emitir, ao_comecar=ao_comecar,
        som=(lambda modo: _bipe(modo)) if a.som else None)


# ------------------------------------------------------------ ditar o trecho
@dataclass
class ResultadoDitado:
    texto: str = ""          # o que foi colado
    bruto: str = ""          # o que o Whisper ouviu
    chars: int = 0
    janela: str = ""
    erro: str = ""
    stt_ms: float = 0.0


def ditar(stt, audio: bytes, teclado, cfg_atalhos=None, gerar=None,
          pasta_dados=None, foco: Optional[Callable[[], tuple]] = None) -> ResultadoDitado:
    """Transcreve o trecho, pole-o para a janela em foco e cola-o lá.

    Nunca levanta: o erro volta no resultado (janela de terminal, PC
    bloqueado, sem teclado), para o laço avisar sem perder a escuta.
    """
    from core.ditado_polido import escrever, polir_conforme

    r = ResultadoDitado()
    if stt is None:
        r.erro = "reconhecimento de fala indisponível"
        return r
    t0 = time.perf_counter()
    try:
        r.bruto = (stt.transcribe(audio or b"") or "").strip()
    except Exception as exc:
        r.erro = f"{type(exc).__name__}: {exc}"
        return r
    r.stt_ms = round((time.perf_counter() - t0) * 1000, 1)
    if not r.bruto:
        return r
    if teclado is None:
        r.erro = "não consigo escrever nesta máquina; o ditado só funciona no Windows"
        return r
    titulo, processo = (foco or janela_em_foco)()
    r.janela = titulo
    r.texto = polir_conforme(r.bruto, cfg_atalhos, gerar, titulo=titulo,
                             processo=processo, pasta_dados=pasta_dados)
    if not r.texto:
        return r                  # só muletas, ou "apaga isso" sozinho
    try:
        r.chars = escrever(teclado, r.texto)
    except Exception as exc:
        r.erro = str(exc)
    return r
