# -*- coding: utf-8 -*-
"""A pílula do JARVIS: dois olhos no topo do ecrã do PC.

    python -m interfaces.pilula              (liga ao servidor em 127.0.0.1:8765)
    python -m interfaces.pilula --demo       (sem servidor: percorre os estados)

PORQUE UM PROCESSO À PARTE
  O servidor já tem threads de áudio, CUDA e o event loop do uvicorn. Uma
  janela tkinter lá dentro seria mais um laço a disputar a GIL e, pior, mais
  uma coisa nativa que pode levar o processo inteiro consigo. Aqui, se a
  pílula cair, cai só a pílula; se o servidor cair (o 0xc0000005 do
  PortAudio), a pílula fecha os olhos e espera.

O QUE ELA NÃO FAZ
  Não toca em áudio. O PortAudio a ser aberto por várias threads é o crash
  mais caro deste projeto (ver adapters/audio.py); as barras "de nível" são
  animadas a partir do evento `voz_detectada` que o loop de voz já emite,
  não de um segundo microfone.

LIGAÇÃO
  Cliente do MESMO WebSocket do painel (/ws), como um cliente local que não
  é navegador: sem Origin, Host 127.0.0.1 — o porteiro do app deixa passar
  sem token (ver `_veredito`). Reconecta sozinha; sem servidor, dorme.

CICLO DE VIDA
  O servidor lança-a no arranque (`lancar`, chamado de `definir_servidor`) e
  termina-a ao desligar (`parar`). Ela também vigia o PID do servidor
  (--pai): se ele morrer sem desligar (crash), a pílula sai sozinha em vez de
  ficar órfã — e o servidor que o vigilante reergue lança outra. Um mutex com
  nome garante uma só pílula, mesmo que alguém a abra à mão ao mesmo tempo.

MÚSICA
  A sessão multimédia do Windows (adapters/media.py) é lida AQUI, numa
  thread (SondaMedia), e não pedida ao servidor: qualquer leitor, com pausa,
  progresso e capa. O título da janela do Spotify fica de recuo. Os botões
  ⏮⏯⏭ comandam a sessão (recuo: as teclas multimédia); em --demo não há
  leitor, e um clique neles só fica no registo.

A lógica (eventos → cara e texto) está em interfaces/pilula_estado.py, pura
e testada; este ficheiro só desenha e liga fios.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from interfaces.pilula_estado import (Piscador, Quadro, Visual, cor_chave,
                                      deslocamento_rolar, misturar,
                                      olhar_para_os_lados, visual_da_epoca)

RAIZ = Path(__file__).resolve().parent.parent
LOG = RAIZ / "data" / "pilula.log"
PORTA_PADRAO = 8765
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
NOME_MUTEX = "Local\\JARVIS_Pilula"

# Medidas em pixels "lógicos" (a 100%); multiplicadas pela escala do ecrã.
LARGURA_REPOUSO = 220
ALTURA_PILULA = 44
LARGURA_MAX = 560
ALTURA_CARTAO = 82             # o cartão do lembrete: pílula + duas linhas
LARGURA_CARTAO_MIN = 280
LARGURA_CARTAO_MAX = 400
MARGEM = 10                    # entre a pílula e o bordo da janela (para o pulso)
COR_CORACAO = "#ff4d6d"
COR_ERRO = "#ff6b6b"
COR_LEMBRETE = "#ffb020"
COR_LACO = "#ff6fa8"
COR_FOCO = "#3ddc97"
COR_TAREFA = "#6ea8ff"
COR_GORRO = "#e53935"
COR_GORRO_PELO = "#f5f5f5"
COR_ABOBORA = "#ff8c1a"
COR_ABOBORA_SOMBRA = "#d96a00"
COR_CAULE = "#4caf50"
CORES_CONFETTIS = ("#ff4d6d", "#ffd23f", "#3ddc97", "#6ea8ff", "#c77dff")
CORES_DESTAQUE = {"lembrete": COR_LEMBRETE, "foco": COR_FOCO, "tarefa": COR_TAREFA}
LADO_CAPA = 28                 # a capa da música ao lado dos botões
LARGURA_BOTOES = 76            # ⏮ ⏯ ⏭, 24 cada, e folga


def registar(msg: str) -> None:
    """Sem consola (CREATE_NO_WINDOW) um print não vai a lado nenhum; o que
    importa fica num ficheiro pequeno, truncado para não crescer sem fim."""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 200_000:
            LOG.write_text("\n".join(LOG.read_text(encoding="utf-8", errors="replace")
                                     .splitlines()[-200:]) + "\n", encoding="utf-8")
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except Exception:
        pass


# ------------------------------------------------------------ lançamento
def lancar(cfg, porta: int = PORTA_PADRAO, popen=subprocess.Popen,
           plataforma: str = sys.platform):
    """Arranca a pílula como processo filho, sem consola. Devolve o processo,
    ou None quando não é para haver pílula (desligada, VPS ou sem ecrã).

    `sys.executable` e não um pythonw ao lado: é o mesmo intérprete do
    servidor (o do venv), e com CREATE_NO_WINDOW não pisca consola.
    """
    pc = getattr(cfg, "pilula", None)
    if pc is None or not getattr(pc, "habilitada", False):
        return None
    # Sem áudio = modo servidor (VPS): não há ecrã de ninguém para a mostrar.
    if not getattr(getattr(cfg, "audio", None), "habilitado", True):
        return None
    ambiente = os.environ.copy()
    if plataforma != "win32":
        # Tk instalado no prefixo do utilizador nas instalações Linux LFS.
        tk_library = Path.home() / ".local" / "tk-8.6.16" / "lib" / "tk8.6"
        if not tk_library.is_dir():
            registar("não consegui lançar a pílula: Tk/Tkinter não está instalado")
            return None
        ambiente.setdefault("TK_LIBRARY", str(tk_library))
    cmd = [sys.executable, "-m", "interfaces.pilula",
           "--porta", str(int(porta)), "--pai", str(os.getpid())]
    try:
        return popen(cmd, cwd=str(RAIZ), creationflags=SEM_JANELA,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, env=ambiente)
    except Exception as exc:
        registar(f"não consegui lançar a pílula: {type(exc).__name__}: {exc}")
        return None


def parar(processo) -> None:
    """Termina a pílula E os filhos dela. No Windows o python.exe do venv é um
    LANÇADOR, e a pílula de verdade é filha dele (o mesmo caso do
    vigilante em autostart.py): matar só o lançador deixava-a órfã."""
    if processo is None:
        return
    try:
        import psutil

        for filho in psutil.Process(processo.pid).children(recursive=True):
            try:
                filho.kill()
            except Exception:
                pass
    except Exception:
        pass
    try:
        processo.terminate()
        processo.wait(timeout=3)
    except Exception:
        try:
            processo.kill()
        except Exception:
            pass


def pai_vivo(pid: int) -> bool:
    if pid <= 0:
        return True
    try:
        import psutil

        return psutil.pid_exists(pid)
    except Exception:
        return True          # sem como saber: não se mata por suspeita


class MascaraX11:
    """Recorta a janela Tk à forma da pílula em X11.

    Tk não implementa ``-transparentcolor`` no Linux. A extensão Shape do
    X11 remove então os píxeis fora da cápsula do próprio limite da janela,
    sem deixar o retângulo preto à volta.
    """

    class Retangulo(ctypes.Structure):
        _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short),
                    ("width", ctypes.c_ushort), ("height", ctypes.c_ushort)]

    def __init__(self):
        x11_path, xext_path = ctypes.util.find_library("X11"), ctypes.util.find_library("Xext")
        if not x11_path or not xext_path:
            raise OSError("bibliotecas X11/Shape não encontradas")
        self.x11 = ctypes.CDLL(x11_path)
        self.xext = ctypes.CDLL(xext_path)
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XFlush.argtypes = [ctypes.c_void_p]
        self.x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.x11.XQueryTree.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
            ctypes.POINTER(ctypes.c_uint),
        ]
        self.x11.XQueryTree.restype = ctypes.c_int
        self.x11.XFree.argtypes = [ctypes.c_void_p]
        self.xext.XShapeCombineRectangles.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.POINTER(self.Retangulo), ctypes.c_int,
            ctypes.c_int, ctypes.c_int,
        ]
        self.display = self.x11.XOpenDisplay(None)
        if not self.display:
            raise OSError("não consegui abrir o display X11")
        self._janela_exterior = 0
        self._ultima_forma = None

    def janela_exterior(self, janela: int) -> int:
        """O XID do Tk pode ser um filho; a forma tem de recortar o toplevel."""
        atual = ctypes.c_ulong(janela)
        while True:
            raiz, pai = ctypes.c_ulong(), ctypes.c_ulong()
            filhos = ctypes.POINTER(ctypes.c_ulong)()
            quantidade = ctypes.c_uint()
            ok = self.x11.XQueryTree(self.display, atual, ctypes.byref(raiz),
                                     ctypes.byref(pai), ctypes.byref(filhos),
                                     ctypes.byref(quantidade))
            if filhos:
                self.x11.XFree(filhos)
            if not ok or not pai.value or pai.value == raiz.value:
                return atual.value
            atual = pai

    def aplicar(self, janela: int, largura_janela: int, altura_janela: int,
                x0: float, y0: float, x1: float, y1: float,
                raio: float, margem: float = 0.0) -> None:
        if not self._janela_exterior:
            self._janela_exterior = self.janela_exterior(janela)
        janela = self._janela_exterior
        chave = (janela, round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1),
                 round(raio, 1), round(margem, 1))
        if chave == self._ultima_forma:
            return
        self._ultima_forma = chave
        x0, y0, x1, y1 = x0 - margem, y0 - margem, x1 + margem, y1 + margem
        meio_y, meio_h = (y0 + y1) / 2, (y1 - y0) / 2
        raio = min(raio, meio_h, (x1 - x0) / 2)
        retangulos = []
        primeiro, ultimo = max(0, math.floor(y0)), min(altura_janela, math.ceil(y1))
        for y in range(primeiro, ultimo):
            dy = abs(y + 0.5 - meio_y)
            if dy > meio_h:
                continue
            arco = max(0.0, dy - (meio_h - raio))
            recuo = raio - math.sqrt(max(0.0, raio * raio - arco * arco))
            esquerda = max(0, math.floor(x0 + recuo))
            direita = min(largura_janela, math.ceil(x1 - recuo))
            if direita > esquerda:
                retangulos.append(self.Retangulo(esquerda, y, direita - esquerda, 1))
        if not retangulos:
            return
        dados = (self.Retangulo * len(retangulos))(*retangulos)
        # ShapeBounding=0, ShapeSet=0, YXBanded=0.
        self.xext.XShapeCombineRectangles(self.display, janela, 0, 0, 0,
                                           dados, len(retangulos), 0, 0)
        self.x11.XFlush(self.display)

    def fechar(self) -> None:
        if self.display:
            self.x11.XCloseDisplay(self.display)
            self.display = None


# ------------------------------------------------------------ cliente
class ClienteEventos:
    """Lê o /ws numa thread e entrega à janela por uma fila.

    O Tk não aceita chamadas de outra thread; a thread de rede só põe na
    fila, e a janela esvazia-a no seu próprio tique. Mensagens na fila:
    ("ligou", None), ("evento", dict), ("desligou", None).
    """

    ESPERAS_S = (1, 2, 3, 5)

    def __init__(self, porta: int, fila: "queue.Queue"):
        self.url = f"ws://127.0.0.1:{porta}/ws"
        self.fila = fila
        self._parar = threading.Event()
        self._ws = None
        self._ligada = False

    def iniciar(self) -> None:
        threading.Thread(target=self._correr, name="pilula-ws", daemon=True).start()

    def parar(self) -> None:
        self._parar.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def enviar(self, comando: dict) -> bool:
        ws = self._ws
        if ws is None:
            return False
        try:
            ws.send(json.dumps(comando))
            return True
        except Exception:
            return False

    def _correr(self) -> None:
        from websockets.sync.client import connect

        tentativa = 0
        while not self._parar.is_set():
            try:
                # proxy=None: o websockets 15+ segue o proxy do sistema por
                # omissão, e um proxy corporativo não sabe o que é 127.0.0.1.
                with connect(self.url, open_timeout=3, close_timeout=1,
                             proxy=None, max_size=4 * 1024 * 1024) as ws:
                    self._ws = ws
                    tentativa = 0
                    self._ligada = True
                    self.fila.put(("ligou", None))
                    for bruto in ws:
                        try:
                            evento = json.loads(bruto)
                        except Exception:
                            continue
                        if isinstance(evento, dict) and evento.get("tipo") != "metricas":
                            self.fila.put(("evento", evento))
            except Exception:
                pass
            self._ws = None
            if self._ligada:
                self._ligada = False
                self.fila.put(("desligou", None))
            espera = self.ESPERAS_S[min(tentativa, len(self.ESPERAS_S) - 1)]
            tentativa += 1
            self._parar.wait(espera)


class SondaMedia:
    """Lê a sessão multimédia do Windows (adapters/media.py) numa thread e
    entrega à janela pela mesma fila do WebSocket: ("media", EstadoMedia|None).

    No processo da pílula e não pedida ao servidor: o servidor não tem o que
    lhe acrescentar, e assim a pílula vê a música mesmo com ele a arrancar.
    Uma thread porque uma leitura pode demorar (a 1.ª importa o winrt; o
    recuo pelo PowerShell leva meio segundo) — no tique do Tk, isso seria a
    pílula a gaguejar.
    """

    INTERVALO_S = 1.0

    def __init__(self, fila: "queue.Queue", leitor=None):
        self.fila = fila
        self.leitor = leitor
        self._parar = threading.Event()

    def iniciar(self) -> None:
        threading.Thread(target=self._correr, name="pilula-media", daemon=True).start()

    def parar(self) -> None:
        self._parar.set()

    def _correr(self) -> None:
        leitor = self.leitor
        if not leitor.disponivel:
            registar("sem sessão multimédia: a música vem do título do Spotify")
            return
        # A prova de vida fica no registo: um recuo calado (PowerShell em vez
        # de winrt) não se notaria senão pela pílula mais preguiçosa.
        registar(f"música pela sessão multimédia do Windows ({leitor.motor})")
        erro_visto = ""
        while not self._parar.is_set():
            estado = leitor.ler(com_capa=True)
            if leitor.ultimo_erro and leitor.ultimo_erro != erro_visto:
                registar(f"sessão multimédia: {leitor.ultimo_erro}")
            erro_visto = leitor.ultimo_erro
            self.fila.put(("media", estado))
            self._parar.wait(self.INTERVALO_S)


def imagem_da_capa(tk, dados: Optional[bytes], lado: int):
    """A capa em PhotoImage quadrada, ou None. O Tk 8.6 lê PNG mas não JPEG
    (a capa do Spotify é JPEG), por isso vai pelo Pillow quando o há — e sem
    ele a pílula vive sem capa. Recorta ao centro: a miniatura do YouTube é
    16:9 e espremida num quadrado ficaria torta."""
    if not dados:
        return None
    try:
        import io

        from PIL import Image, ImageTk

        img = Image.open(io.BytesIO(dados)).convert("RGB")
        w, h = img.size
        m = min(w, h)
        img = img.crop(((w - m) // 2, (h - m) // 2, (w - m) // 2 + m, (h - m) // 2 + m))
        return ImageTk.PhotoImage(img.resize((lado, lado)))
    except Exception:
        return None


# ------------------------------------------------------------ Windows
class Win32:
    """O pouco de Win32 que o Tk não expõe, por ctypes. Tudo engole erros:
    num Windows estranho, a pílula perde um enfeite, não a vida."""

    GWL_EXSTYLE = -20
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    WS_EX_LAYERED = 0x00080000
    WS_EX_NOACTIVATE = 0x08000000
    SWP = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020   # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED
    HWND_TOPMOST = -1
    SWP_POR_CIMA = 0x0001 | 0x0002 | 0x0010 | 0x0400   # NOSIZE|NOMOVE|NOACTIVATE|NOSENDCHANGING

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.wintypes = wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._get = getattr(self.user32, "GetWindowLongPtrW", self.user32.GetWindowLongW)
        self._set = getattr(self.user32, "SetWindowLongPtrW", self.user32.SetWindowLongW)
        self._get.restype = ctypes.c_ssize_t
        self._get.argtypes = [wintypes.HWND, ctypes.c_int]
        self._set.restype = ctypes.c_ssize_t
        self._set.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        # Tipos declarados: sem eles o ctypes passa os handles como int de 32
        # bits, e um HWND/HANDLE grande dá ArgumentError numa máquina e não
        # noutra.
        u, k, H, W = self.user32, self.kernel32, wintypes.HANDLE, wintypes.HWND
        for nome, args, ret in (
                ("GetClassNameW", [W, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
                ("GetWindowTextLengthW", [W], ctypes.c_int),
                ("GetWindowTextW", [W, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
                ("IsWindowVisible", [W], wintypes.BOOL),
                ("GetWindowThreadProcessId", [W, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
                ("GetWindowRect", [W, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
                ("MonitorFromWindow", [W, wintypes.DWORD], H),
                ("GetForegroundWindow", [], W),
                ("SetWindowPos", [W, W, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, wintypes.UINT], wintypes.BOOL),
                ("GetParent", [W], W)):
            f = getattr(u, nome)
            f.argtypes, f.restype = args, ret
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = H
        k.CloseHandle.argtypes = [H]
        k.QueryFullProcessImageNameW.argtypes = [H, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD)]
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k.CreateMutexW.restype = H
        self._mutex = None

    @staticmethod
    def dpi_consciente() -> None:
        """Sem isto, a 125-150% o Windows estica a janela em bitmap e os
        olhos ficam esborratados. Tem de vir ANTES de criar o Tk."""
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                import ctypes

                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

    def uma_so(self, espera_s: float = 6.0) -> bool:
        """Mutex com nome: True se esta é a única pílula.

        Espera um pouco antes de desistir: depois de um crash do servidor, a
        pílula órfã leva até ~2 s a reparar e sair, e o servidor reerguido
        pode lançar a nova nesse intervalo.
        """
        limite = time.monotonic() + espera_s
        while True:
            h = self.kernel32.CreateMutexW(None, False, NOME_MUTEX)
            if h and self.ctypes.get_last_error() != 183:      # ERROR_ALREADY_EXISTS
                self._mutex = h
                return True
            if h:
                self.kernel32.CloseHandle(h)
            if time.monotonic() >= limite:
                return False
            time.sleep(0.5)

    def estilos(self, hwnd: int, atravessar: bool) -> None:
        """Fora da barra de tarefas e do Alt+Tab (TOOLWINDOW), nunca rouba o
        foco a quem está a escrever (NOACTIVATE) e, se pedido, deixa os
        cliques passarem (TRANSPARENT)."""
        try:
            ex = self._get(hwnd, self.GWL_EXSTYLE)
            novo = (ex | self.WS_EX_TOOLWINDOW | self.WS_EX_NOACTIVATE
                    | self.WS_EX_LAYERED) & ~self.WS_EX_APPWINDOW
            novo = (novo | self.WS_EX_TRANSPARENT) if atravessar else (novo & ~self.WS_EX_TRANSPARENT)
            if novo != ex:
                self._set(hwnd, self.GWL_EXSTYLE, novo)
                self.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, self.SWP)
        except Exception:
            pass

    def por_cima(self, hwnd: int) -> None:
        """Volta a pôr a pílula no topo da pilha das janelas "sempre por
        cima". O -topmost do Tk só se aplica uma vez: uma janela topmost que
        apareça depois (leitor de vídeo, jogo em janela sem bordas, outra
        sobreposição) fica à frente dela. Não ativa nem rouba o foco."""
        try:
            self.user32.SetWindowPos(hwnd, self.HWND_TOPMOST, 0, 0, 0, 0, self.SWP_POR_CIMA)
        except Exception:
            pass

    def cursor(self) -> tuple:
        try:
            p = self.wintypes.POINT()
            self.user32.GetCursorPos(self.ctypes.byref(p))
            return p.x, p.y
        except Exception:
            return -1, -1

    def area_de_trabalho(self) -> Optional[tuple]:
        """(esquerda, topo, direita, baixo) do ecrã principal SEM a barra de
        tarefas — para a pílula não ficar por baixo dela, esteja onde estiver."""
        try:
            r = self.wintypes.RECT()
            if self.user32.SystemParametersInfoW(0x0030, 0, self.ctypes.byref(r), 0):
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
        return None

    def _classe(self, hwnd: int) -> str:
        buf = self.ctypes.create_unicode_buffer(128)
        self.user32.GetClassNameW(hwnd, buf, 128)
        return buf.value

    def _titulo(self, hwnd: int) -> str:
        n = self.user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = self.ctypes.create_unicode_buffer(n + 1)
        self.user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    def ecra_inteiro(self, hwnd_pilula: int) -> bool:
        """Há uma app em ecrã inteiro no monitor da pílula?

        Duas pistas, qualquer uma basta: o próprio Windows (jogo D3D,
        apresentação, app "ocupada" — SHQueryUserNotificationState) e a
        janela da frente a cobrir o monitor inteiro sem barra de título (um
        vídeo em F11 no navegador nem sempre conta como "ocupado" para o
        Windows). A decisão de se esconder é da máquina; aqui só se mede.
        """
        from interfaces.pilula_estado import cobre_monitor

        try:
            estado = self.ctypes.c_int(0)
            if (self.ctypes.windll.shell32.SHQueryUserNotificationState(
                    self.ctypes.byref(estado)) == 0 and estado.value in (3, 4)):
                return True
        except Exception:
            pass
        try:
            u = self.user32
            u.GetForegroundWindow.restype = self.wintypes.HWND
            frente = u.GetForegroundWindow()
            if not frente or frente == hwnd_pilula:
                return False
            # O ambiente de trabalho e a barra de tarefas "cobrem" o ecrã.
            if self._classe(frente) in ("Progman", "WorkerW", "Shell_TrayWnd"):
                return False

            class MONITORINFO(self.ctypes.Structure):
                _fields_ = [("cbSize", self.wintypes.DWORD), ("rcMonitor", self.wintypes.RECT),
                            ("rcWork", self.wintypes.RECT), ("dwFlags", self.wintypes.DWORD)]

            u.MonitorFromWindow.restype = self.wintypes.HANDLE
            mon = u.MonitorFromWindow(hwnd_pilula, 1)          # DEFAULTTOPRIMARY
            info = MONITORINFO()
            info.cbSize = self.ctypes.sizeof(MONITORINFO)
            if not u.GetMonitorInfoW(mon, self.ctypes.byref(info)):
                return False
            r = self.wintypes.RECT()
            if not u.GetWindowRect(frente, self.ctypes.byref(r)):
                return False
            estilo = self._get(frente, -16)                     # GWL_STYLE
            moldura = (estilo & 0x00C00000) == 0x00C00000       # WS_CAPTION
            m = info.rcMonitor
            return cobre_monitor((r.left, r.top, r.right, r.bottom),
                                 (m.left, m.top, m.right, m.bottom), moldura)
        except Exception:
            return False

    def titulo_spotify(self) -> Optional[str]:
        """Título da janela principal do Spotify, ou None se não está aberto.

        Procura pela JANELA de um processo Spotify.exe, não pelo título: um
        separador do navegador chamado "Artista - Música" não é o Spotify.
        """
        ctypes, wt, u = self.ctypes, self.wintypes, self.user32
        achados: list = []
        # Por chamada, não guardado: um PID reaproveitado pelo Windows
        # passaria a "ser" o Spotify de ontem.
        nomes: dict = {}

        def nome_do_processo(pid: int) -> str:
            if pid in nomes:
                return nomes[pid]
            nome = ""
            h = self.kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
            if h:
                try:
                    buf = ctypes.create_unicode_buffer(512)
                    n = wt.DWORD(512)
                    if self.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                        nome = Path(buf.value).name.lower()
                finally:
                    self.kernel32.CloseHandle(h)
            nomes[pid] = nome
            return nome

        def visitar(hwnd, _):
            if u.IsWindowVisible(hwnd):
                titulo = self._titulo(hwnd)
                if titulo:
                    pid = wt.DWORD()
                    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if nome_do_processo(pid.value) == "spotify.exe":
                        achados.append(titulo)
                        return False
            return True

        try:
            tipo = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
            u.EnumWindows(tipo(visitar), 0)
        except Exception:
            return None
        return achados[0] if achados else None


# ------------------------------------------------------------ janela
class JanelaPilula:
    """A janela tkinter. Só desenha o `Quadro` da máquina e encaminha cliques."""

    def __init__(self, maquina, cfg_pilula, porta: int = PORTA_PADRAO,
                 cliente: Optional[ClienteEventos] = None, fila=None,
                 pai: int = 0, win: Optional[Win32] = None, sondar_mundo: bool = True,
                 leitor_media=None):
        import tkinter as tk
        import tkinter.font as tkfont

        self.tk = tk
        self.maquina = maquina
        self.cliente = cliente
        self.fila = fila or queue.Queue()
        self.porta = porta
        self.pai = pai
        self.win = win
        # Em --demo a música e o ecrã inteiro vêm do roteiro, não do Windows.
        self.sondar_mundo = sondar_mundo
        self.cor_pilula = cfg_pilula.cor_pilula
        self.cor_olhos = cfg_pilula.cor_olhos
        self.posicao = cfg_pilula.posicao
        self.chave = cor_chave([self.cor_pilula, self.cor_olhos, COR_CORACAO,
                                COR_ERRO, COR_LEMBRETE, COR_LACO, COR_FOCO, COR_TAREFA,
                                COR_GORRO, COR_GORRO_PELO, COR_ABOBORA, COR_ABOBORA_SOMBRA,
                                COR_CAULE, *CORES_CONFETTIS])
        # Visuais da época: o calendário é perguntado na sonda (a meia-noite
        # muda o dia sem a pílula reiniciar).
        self.visuais_da_epoca = bool(getattr(cfg_pilula, "visuais_da_epoca", True))
        self.aniversario = str(getattr(cfg_pilula, "aniversario", "") or "")
        self.enfeite = str(getattr(cfg_pilula, "enfeite", "") or "")
        self.sempre_na_frente = bool(getattr(cfg_pilula, "sempre_na_frente", True))
        self._ultima_frente = 0.0
        # Música: quem lê a sessão multimédia (no processo da pílula, numa
        # thread — ver SondaMedia) e a última leitura útil. None em --demo.
        self.leitor_media = leitor_media
        self._media_em = -1e9              # instante da última sessão com faixa
        self._capa_chave: Optional[tuple] = None
        self._capa_img = None              # PhotoImage da capa (ou None)
        self._botoes: list = []            # (x0, y0, x1, y1, ação) em coords do canvas

        self.root = tk.Tk()
        self.root.withdraw()
        self.esc = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=self.chave)
        try:
            self.mascara_x11 = MascaraX11() if sys.platform.startswith("linux") else None
        except Exception as exc:
            self.mascara_x11 = None
            registar(f"máscara transparente X11 indisponível: {type(exc).__name__}: {exc}")
        try:
            self.root.attributes("-transparentcolor", self.chave)
            self.root.attributes("-alpha", float(cfg_pilula.opacidade))
        except Exception:
            pass

        e = self.esc
        # A janela tem o tamanho MÁXIMO (pílula larga ou cartão alto); o que
        # sobra é da cor-chave, transparente aos olhos e aos cliques. Assim a
        # pílula cresce e encolhe só a redesenhar, sem mexer na janela.
        self.w = int((LARGURA_MAX + 2 * MARGEM) * e)
        self.h = int((ALTURA_CARTAO + 2 * MARGEM) * e)
        self.canvas = tk.Canvas(self.root, width=self.w, height=self.h, bg=self.chave,
                                highlightthickness=0, bd=0)
        self.canvas.pack()
        self.fonte = tkfont.Font(family="Segoe UI", size=10)
        self.fonte_titulo = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        # O texto vive num Canvas filho: é ele que o corta nas bordas quando
        # rola. Texto no canvas principal transbordaria para a zona
        # transparente e ficaria a flutuar fora da pílula.
        # Mais baixa que a pílula: por baixo dela corre a barra do progresso.
        self.area = tk.Canvas(self.canvas, width=10, height=int((ALTURA_PILULA - 14) * e),
                              bg=self.cor_pilula, highlightthickness=0, bd=0)
        self.area_id = self.canvas.create_window(0, 0, window=self.area, anchor="w",
                                                 state="hidden")
        self.texto_id = self.area.create_text(0, 0, anchor="w", font=self.fonte,
                                              fill=self.cor_olhos, text="")

        x, y = self._origem()
        self.x0, self.y0 = x, y
        self.root.geometry(f"{self.w}x{self.h}+{x}+{y}")

        agora = time.monotonic()
        self.piscador = Piscador(agora=agora)
        self.largura = float(LARGURA_REPOUSO)
        self.altura = float(ALTURA_PILULA)
        self.olhos_x = 0.0                 # 0 = centrados, 1 = à esquerda
        self.texto_atual = ""
        self.texto_desde = agora
        self.texto_largura = 0
        self.visual_desde = agora
        self.visual_atual: Optional[Visual] = None
        self.atravessa: Optional[bool] = None
        self.retangulo = (0, 0, 0, 0)      # pílula em coordenadas de ecrã
        self.visivel = False
        self._ultima_sonda = 0.0
        self.hwnd = 0

        for alvo in (self.canvas, self.area):
            alvo.bind("<Button-1>", self._clique)
            alvo.bind("<Button-3>", self._menu)
        self.var_mudo = tk.BooleanVar(value=False)
        self.menu = tk.Menu(self.root, tearoff=False)
        self.menu.add_command(label="Abrir o painel", command=self._abrir_painel)
        self.menu.add_command(label="Esconder 1 h", command=lambda: self.maquina.esconder(3600))
        self.menu.add_checkbutton(label="Mudo", variable=self.var_mudo, command=self._mudo)
        self.menu.add_separator()
        self.menu.add_command(label="Sair da pílula", command=self.sair)

    # -------------------------------------------------------------- posição
    def _origem(self) -> tuple:
        area = self.win.area_de_trabalho() if self.win else None
        if area is None:
            area = (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        esq, topo, dir_, baixo = area
        if self.posicao == "topo_esquerda":
            x = esq
        elif self.posicao == "topo_direita":
            x = dir_ - self.w
        else:
            x = esq + (dir_ - esq - self.w) // 2
        y = baixo - self.h if self.posicao == "baixo" else topo
        return int(x), int(y)

    def _ancora(self) -> str:
        return {"topo_esquerda": "esquerda", "topo_direita": "direita"}.get(self.posicao, "centro")

    # -------------------------------------------------------------- ações
    def _abrir_painel(self) -> None:
        webbrowser.open(f"http://127.0.0.1:{self.porta}", new=2)

    def _clique(self, evento=None) -> None:
        acao = self._botao_em(evento)
        if acao:
            self._acao_musica(acao)
            return
        self._abrir_painel()

    def _botao_em(self, evento) -> str:
        """Que botão de música está debaixo do clique ("" = nenhum)."""
        if evento is None or getattr(evento, "widget", None) is not self.canvas:
            return ""
        for x0, y0, x1, y1, acao in self._botoes:
            if x0 <= evento.x <= x1 and y0 <= evento.y <= y1:
                return acao
        return ""

    def _acao_musica(self, acao: str) -> None:
        """⏮ ⏯ ⏭ numa thread: a sessão (ou a tecla de recuo) não pode
        prender o desenho. A leitura seguinte mostra o resultado."""
        if self.leitor_media is None:
            registar(f"botão de música sem leitor (demo?): {acao}")
            return
        from adapters.media import controlar_ou_teclar

        def correr():
            como = controlar_ou_teclar(acao, self.leitor_media)
            if not como:
                registar(f"botão de música não fez nada: {acao} "
                         f"({self.leitor_media.ultimo_erro or 'sem sessão'})")

        threading.Thread(target=correr, name="pilula-botao", daemon=True).start()

    def _menu(self, evento) -> None:
        self.var_mudo.set(self.maquina.mudo)
        estado = "normal" if (self.cliente and self.maquina.conectada) else "disabled"
        self.menu.entryconfigure("Mudo", state=estado)
        try:
            self.menu.tk_popup(evento.x_root, evento.y_root)
        finally:
            self.menu.grab_release()

    def _mudo(self) -> None:
        if self.cliente is not None:
            self.cliente.enviar(self.maquina.comando_mudo())

    def sair(self) -> None:
        if self.cliente is not None:
            self.cliente.parar()
        if getattr(self, "mascara_x11", None) is not None:
            self.mascara_x11.fechar()
        try:
            self.root.destroy()
        except Exception:
            pass

    # -------------------------------------------------------------- laço
    def correr(self) -> None:
        self.root.after(50, self._tique)
        self.root.mainloop()

    def _esvaziar_fila(self) -> None:
        while True:
            try:
                tipo, dados = self.fila.get_nowait()
            except queue.Empty:
                return
            if tipo == "ligou":
                self.maquina.ligou()
            elif tipo == "desligou":
                self.maquina.desligou()
            elif tipo == "evento":
                self.maquina.receber(dados)
            elif tipo == "media":
                self._receber_media(dados)

    def _receber_media(self, estado) -> None:
        """Leitura da sessão multimédia (da SondaMedia). Sem faixa, NÃO se
        apaga já a música: a sonda de 2 s tenta o título do Spotify antes —
        uma sessão que some por um instante não pode tirar os auscultadores
        a uma música que continua a tocar."""
        if estado is None or not getattr(estado, "titulo", ""):
            return
        self._media_em = time.monotonic()
        self.maquina.media(estado)
        self._atualizar_capa(estado)

    def _atualizar_capa(self, estado) -> None:
        chave = (getattr(estado, "artista", ""), getattr(estado, "titulo", ""))
        dados = getattr(estado, "miniatura", None)
        if chave == self._capa_chave and (self._capa_img is not None or not dados):
            return
        self._capa_chave = chave
        self._capa_img = imagem_da_capa(self.tk, dados, int(LADO_CAPA * self.esc)) if dados else None

    def _sondar(self, agora: float) -> None:
        """De 2 em 2 s: o servidor ainda existe? ecrã inteiro? que música?
        Só se MEDE aqui; o que fazer com isso decide a máquina."""
        if agora - self._ultima_sonda < 2.0:
            return
        self._ultima_sonda = agora
        if not pai_vivo(self.pai):
            registar("o servidor saiu; a pílula também")
            self.sair()
            raise SystemExit(0)
        if self.enfeite:                   # fixo: ganha ao calendário
            self.maquina.definir_epoca(self.enfeite, agora)
        elif self.visuais_da_epoca:
            self.maquina.definir_epoca(visual_da_epoca(date.today(), self.aniversario), agora)
        if self.win is None or not self.sondar_mundo:
            return
        hwnd = self.hwnd or self._hwnd()
        if self.maquina.esconder_em_ecra_inteiro and hwnd:
            self.maquina.definir_ecra_inteiro(self.win.ecra_inteiro(hwnd))
        # Recuo: sem sessão multimédia com faixa há 3 s, vale o título do
        # Spotify (o comportamento de antes). Com sessão, ela manda.
        if self.maquina.musica_habilitada and agora - self._media_em > 3.0:
            self.maquina.musica(self.win.titulo_spotify(), agora)

    def _manter_na_frente(self, agora: float) -> None:
        """De 0,5 em 0,5 s, volta ao topo das janelas "sempre por cima" (ver
        Win32.por_cima): seja qual for a janela que se maximize ou ponha em
        ecrã inteiro, a pílula fica à frente."""
        if not self.sempre_na_frente or self.win is None or agora - self._ultima_frente < 0.5:
            return
        self._ultima_frente = agora
        hwnd = self.hwnd or self._hwnd()
        if hwnd:
            self.win.por_cima(hwnd)

    def _tique(self) -> None:
        agora = time.monotonic()
        try:
            self._esvaziar_fila()
            self._sondar(agora)
            q = self.maquina.quadro(agora)
            self._visibilidade(q)
            if self.visivel:
                self._desenhar(q, agora)
                self._cliques(agora)
                self._manter_na_frente(agora)
            # O relógio do foco muda uma vez por segundo e cabe sem rolar:
            # 25 minutos a 30 quadros por segundo seriam CPU gasto à toa.
            animado = (q.visual not in (Visual.REPOUSO, Visual.MUDO, Visual.DORMINDO)
                       or (q.expandida and q.tipo_texto != "foco") or q.danca or q.confettis
                       or abs(self.largura - self._largura_alvo(q)) > 0.5
                       or abs(self.altura - self._altura_alvo(q)) > 0.5)
        except SystemExit:
            return
        except Exception as exc:          # um quadro estranho não fecha a pílula
            registar(f"tique: {type(exc).__name__}: {exc}")
            animado = False
        try:
            self.root.after(33 if animado else 70, self._tique)
        except Exception:
            pass

    def _visibilidade(self, q: Quadro) -> None:
        deve = not q.escondida
        if deve and not self.visivel:
            self.root.deiconify()
            self.root.update_idletasks()
            self.hwnd = self._hwnd()
            self.atravessa = None          # deiconify pode repor estilos
            self.visivel = True
        elif not deve and self.visivel:
            self.root.withdraw()
            self.visivel = False

    def _hwnd(self) -> int:
        try:
            if self.win is not None:
                return self.win.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            return self.root.winfo_id()
        except Exception:
            return 0

    def _cliques(self, agora: float) -> None:
        if not self.win or not self.hwnd:
            return
        cx, cy = self.win.cursor()
        x0, y0, x1, y1 = self.retangulo
        dentro = x0 <= cx <= x1 and y0 <= cy <= y1
        atravessa = self.maquina.deve_atravessar(dentro, agora)
        if atravessa != self.atravessa:
            self.win.estilos(self.hwnd, atravessa)
            self.atravessa = atravessa

    # -------------------------------------------------------------- medidas
    def _tem_capa(self, q: Quadro) -> bool:
        """A capa só aparece com a música (espreitar ou botões) e só se é a
        da faixa de agora — a da anterior, por um segundo, seria mentira."""
        return (q.visual == Visual.MUSICA and self._capa_img is not None
                and self._capa_chave == self.maquina.faixa)

    def _largura_extra(self, q: Quadro) -> float:
        if q.visual == Visual.OUVINDO:
            return 40
        if q.visual == Visual.PENSANDO and not q.texto:
            return 34
        extra = (LADO_CAPA + 8) if self._tem_capa(q) else 0
        if q.controlos:
            extra += LARGURA_BOTOES
        if extra and q.epoca == "abobora":
            extra += 20                    # a abóbora come o início do texto
        return extra

    def _largura_alvo(self, q: Quadro) -> float:
        if q.cartao:
            texto = self.fonte.measure(q.texto) / self.esc
            # Duas linhas: metade do texto por linha, com folga para a quebra.
            return max(LARGURA_CARTAO_MIN, min(LARGURA_CARTAO_MAX, 84 + texto / 2 + 40))
        extra = self._largura_extra(q)
        if not q.texto and not extra:
            return LARGURA_REPOUSO
        texto = (self.fonte.measure(q.texto) / self.esc + 14) if q.texto else 0
        # Os auscultadores (que a música põe sozinha) são mais largos que os
        # olhos: sem esta folga, "Get Lucky — Daft Punk" rolava por 1 cm.
        enfeite = {"auscultadores": 14, "laco": 12, "oculos": 4, "oculos_sol": 4}.get(
            q.acessorio, 0)
        return max(LARGURA_REPOUSO, min(LARGURA_MAX, 22 + 40 + enfeite + extra + texto + 22))

    def _altura_alvo(self, q: Quadro) -> float:
        return ALTURA_CARTAO if q.cartao else ALTURA_PILULA

    # -------------------------------------------------------------- desenho
    def _desenhar(self, q: Quadro, agora: float) -> None:
        c, e = self.canvas, self.esc
        c.delete("d")
        if q.visual != self.visual_atual:
            self.visual_atual, self.visual_desde = q.visual, agora
        t = agora - self.visual_desde

        for nome, alvo in (("largura", self._largura_alvo(q)), ("altura", self._altura_alvo(q))):
            atual = getattr(self, nome)
            atual += (alvo - atual) * 0.22
            setattr(self, nome, alvo if abs(alvo - atual) < 0.5 else atual)
        tem_extra = bool(q.texto or self._largura_extra(q))
        self.olhos_x += ((1.0 if tem_extra else 0.0) - self.olhos_x) * 0.25

        largura, altura = self.largura * e, self.altura * e
        if self._ancora() == "esquerda":
            x0 = MARGEM * e
        elif self._ancora() == "direita":
            x0 = self.w - MARGEM * e - largura
        else:
            x0 = self.w / 2 - largura / 2
        y0 = self.h - MARGEM * e - altura if self.posicao == "baixo" else MARGEM * e
        x1, y1 = x0 + largura, y0 + altura
        self.retangulo = (self.x0 + int(x0), self.y0 + int(y0),
                          self.x0 + int(x1), self.y0 + int(y1))

        self._botoes = []
        destaque = CORES_DESTAQUE.get(q.destaque, COR_LEMBRETE)
        if q.pulsar:
            r = (2 + 3 * (0.5 + 0.5 * math.sin(agora * 6))) * e
            self._capsula(x0 - r, y0 - r, x1 + r, y1 + r, destaque)
        self._capsula(x0, y0, x1, y1, self.cor_pilula)
        if q.confettis:
            self._confettis(x0, y0, x1, y1, agora)
        if q.progresso is not None and not q.cartao:
            self._progresso(x0, x1, y1, q.progresso)

        # Olhos: centrados na pílula sozinha, à esquerda quando há conteúdo.
        # No cartão, ficam na faixa de cima (a altura de uma pílula normal).
        cy = y0 + ALTURA_PILULA * e / 2
        if self.posicao == "baixo":
            cy = y1 - ALTURA_PILULA * e / 2
        cx_centro = (x0 + x1) / 2
        cx_esq = x0 + (22 + 20) * e
        cx = cx_centro + (cx_esq - cx_centro) * self.olhos_x
        fim_olhos = self._olhos(q, cx, cy, agora, t)

        x_conteudo = fim_olhos + 10 * e
        if q.visual == Visual.OUVINDO:
            self._barras(x_conteudo, cy, q.nivel, agora)
            x_conteudo += 40 * e
        elif q.visual == Visual.PENSANDO and not q.texto:
            self._pontos(x_conteudo, cy, agora)
        if self._tem_capa(q):
            c.create_image(x_conteudo, cy, image=self._capa_img, anchor="w", tags="d")
            x_conteudo += (LADO_CAPA + 8) * e
        if q.controlos:
            x_conteudo = self._controlos(x_conteudo, cy, q.a_tocar)
        if q.cartao:
            self.canvas.itemconfigure(self.area_id, state="hidden")
            self.texto_atual = ""
            self._cartao(q, x_conteudo + 4 * e, x1 - 20 * e, y0, y1)
        else:
            self._texto(q, x_conteudo, x1 - 18 * e, cy, agora)
        if self.mascara_x11 is not None:
            pulsar = (2 + 3 * (0.5 + 0.5 * math.sin(agora * 6))) * e if q.pulsar else 0
            self.mascara_x11.aplicar(self.root.winfo_id(), self.w, self.h,
                                     x0, y0, x1, y1, ALTURA_PILULA * e / 2, pulsar)

    def _capsula(self, x0, y0, x1, y1, cor) -> None:
        """Pílula (ou cartão): retângulo com cantos de raio = meia pílula."""
        c = self.canvas
        r = min((y1 - y0) / 2, ALTURA_PILULA * self.esc / 2)
        if x1 - x0 < 2 * r:
            x1 = x0 + 2 * r
        for cx, cy in ((x0 + r, y0 + r), (x1 - r, y0 + r), (x0 + r, y1 - r), (x1 - r, y1 - r)):
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=cor, outline=cor, tags="d")
        c.create_rectangle(x0 + r, y0, x1 - r, y1, fill=cor, outline=cor, tags="d")
        c.create_rectangle(x0, y0 + r, x1, y1 - r, fill=cor, outline=cor, tags="d")

    def _olhos(self, q: Quadro, cx, cy, agora, t) -> float:
        """Desenha os dois olhos (e o acessório) e devolve o x onde acabam."""
        c, e, cor = self.canvas, self.esc, self.cor_olhos
        sep = 11 * e
        larg = 9 * e
        alt = 15 * e
        v = q.visual
        fecho = self.piscador.fechado(agora)
        dx = 0.0
        if v == Visual.OUVINDO:
            alt = 17 * e
        elif v == Visual.PENSANDO:
            dx = olhar_para_os_lados(t, 3.0 * e)
            alt = 13 * e
        elif v == Visual.FALANDO:
            alt = (14 + 2 * math.sin(agora * 9)) * e
        elif v == Visual.MUDO:
            alt, fecho = 5 * e, 0.0
        elif v == Visual.LEMBRETE:
            alt = 17 * e
        if q.danca:
            # Balanço a ~110 bpm: o par vai de um lado ao outro e cada olho
            # sobe na sua vez — sem saber o ritmo real, isto já lê como dança.
            fase = agora * 2 * math.pi * 0.92
            dx += math.sin(fase) * 2.5 * e
        # De óculos de sol não se vê piscar — mas um "obrigado" (olhos de
        # coração) ou um erro (X) têm de se ver: aí os olhos vão POR CIMA.
        expressivo = v in (Visual.FELIZ, Visual.ERRO)
        fim_acessorio = (self._acessorio(q.acessorio, cx + dx, cy, sep)
                         if expressivo else 0.0)
        for lado in (-1, 1):
            ox = cx + lado * sep + dx
            oy = cy
            if q.danca:
                oy += max(0.0, math.sin(agora * 2 * math.pi * 1.84 + (lado + 1) * 1.57)) * -2.5 * e
            if v == Visual.DORMINDO:
                c.create_line(ox - larg / 2 - 1, oy + 1 * e, ox + larg / 2 + 1, oy + 1 * e,
                              fill=misturar(cor, self.cor_pilula, 0.35),
                              width=max(2, 2 * e), capstyle="round", tags="d")
            elif v == Visual.FELIZ and q.olhos_coracao:
                self._coracao(ox, oy, t, 0.30)
            elif v == Visual.FELIZ:
                c.create_line(ox - larg / 2 - 1, oy + 2 * e, ox, oy - 4 * e,
                              ox + larg / 2 + 1, oy + 2 * e, fill=cor,
                              width=max(2, 2.6 * e), capstyle="round",
                              joinstyle="round", tags="d")
            elif v == Visual.ERRO:
                m = 4.5 * e
                for a in (-1, 1):
                    c.create_line(ox - m, oy + a * m, ox + m, oy - a * m,
                                  fill=COR_ERRO, width=max(2, 2.4 * e),
                                  capstyle="round", tags="d")
            else:
                a = max(2 * e, alt * (1.0 - 0.85 * fecho))
                self._olho(ox, oy, larg, a, cor)
        if v == Visual.DORMINDO:
            # "z" que sobe e se apaga: dorme, não morreu.
            f = (agora % 2.4) / 2.4
            c.create_text(cx + sep + 12 * e + f * 6 * e, cy - 4 * e - f * 8 * e, text="z",
                          fill=misturar(cor, self.cor_pilula, 0.3 + 0.6 * f),
                          font=("Segoe UI", 8), tags="d")
        if not expressivo:
            fim_acessorio = self._acessorio(q.acessorio, cx + dx, cy, sep)
        fim = max(cx + sep + larg / 2 + abs(dx), fim_acessorio)
        return max(fim, self._epoca(q.epoca, cx + dx, cy, sep, fim))

    def _epoca(self, qual: str, cx, cy, sep, fim) -> float:
        """Os enfeites da época, à mão como os acessórios. O gorro vai POR
        CIMA dos olhos (e dos auscultadores, se os houver); a abóbora fica à
        direita de tudo, onde começaria o texto. Devolve o x onde acabam."""
        c, e = self.canvas, self.esc
        if qual == "gorro":
            # Copa sobre a cabeça, a ponta a cair para a direita, pompom na
            # ponta e a faixa branca por cima dos olhos.
            esq, dir_ = cx - sep - 6 * e, cx + sep + 6 * e
            c.create_polygon(esq, cy - 10 * e, cx - sep, cy - 17 * e, cx, cy - 20.5 * e,
                             cx + sep + 6 * e, cy - 19 * e, cx + sep + 13 * e, cy - 13 * e,
                             cx + sep + 6 * e, cy - 15 * e, dir_, cy - 10 * e, smooth=True,
                             fill=COR_GORRO, outline=COR_GORRO, tags="d")
            c.create_line(esq, cy - 10 * e, dir_, cy - 10 * e, fill=COR_GORRO_PELO,
                          width=max(3, 4 * e), capstyle="round", tags="d")
            px, py, r = cx + sep + 13 * e, cy - 13 * e, 2.6 * e
            c.create_oval(px - r, py - r, px + r, py + r, fill=COR_GORRO_PELO,
                          outline=COR_GORRO_PELO, tags="d")
            return 0.0
        if qual == "abobora":
            bx, by = fim + 10 * e, cy + 1 * e
            for lado in (-1, 1):
                c.create_oval(bx + lado * 3 * e - 4 * e, by - 5 * e, bx + lado * 3 * e + 4 * e,
                              by + 5 * e, fill=COR_ABOBORA_SOMBRA, outline="", tags="d")
            c.create_oval(bx - 4 * e, by - 5.5 * e, bx + 4 * e, by + 5.5 * e,
                          fill=COR_ABOBORA, outline="", tags="d")
            c.create_line(bx, by - 5 * e, bx + 1.5 * e, by - 8.5 * e, fill=COR_CAULE,
                          width=max(2, 2 * e), capstyle="round", tags="d")
            return bx + 7 * e
        return 0.0

    def _confettis(self, x0, y0, x1, y1, agora) -> None:
        """Papelinhos a cair dentro da pílula. Posições tiradas do tempo e do
        índice (nada guardado): cada um cai à sua velocidade e volta ao topo."""
        c, e = self.canvas, self.esc
        margem = 12 * e
        for i in range(16):
            semente = (i * 0.6180339) % 1.0
            vel = 0.35 + 0.3 * ((i * 0.37) % 1.0)
            fase = (agora * vel + semente) % 1.0
            x = x0 + margem + semente * (x1 - x0 - 2 * margem) + math.sin(agora * 3 + i) * 2 * e
            y = y0 + 3 * e + fase * (y1 - y0 - 6 * e)
            lado = (1.5 + (i % 3) * 0.5) * e
            cor = CORES_CONFETTIS[i % len(CORES_CONFETTIS)]
            c.create_rectangle(x - lado, y - lado * 0.6, x + lado, y + lado * 0.6,
                               fill=cor, outline=cor, tags="d")

    def _progresso(self, x0, x1, y1, fracao: float) -> None:
        """Barra fina do progresso da faixa, no fundo da pílula, só na parte
        reta (os cantos redondos cortá-la-iam)."""
        c, e = self.canvas, self.esc
        r = ALTURA_PILULA * e / 2
        a, b, y = x0 + r * 0.9, x1 - r * 0.9, y1 - 4 * e
        if b - a < 10:
            return
        w = max(2, 2 * e)
        c.create_line(a, y, b, y, fill=misturar(self.cor_olhos, self.cor_pilula, 0.8),
                      width=w, capstyle="round", tags="d")
        fim = a + (b - a) * max(0.0, min(1.0, fracao))
        if fim > a + 1:
            c.create_line(a, y, fim, y, fill=misturar(self.cor_olhos, self.cor_pilula, 0.2),
                          width=w, capstyle="round", tags="d")

    def _controlos(self, x, cy, a_tocar: bool) -> float:
        """⏮ ⏯ ⏭ desenhados com polígonos (os glifos Unicode destes símbolos
        saem como caixas em várias fontes do Tcl). Guarda as zonas de clique
        e devolve o x onde acabam."""
        c, e = self.canvas, self.esc
        cor = self.cor_olhos
        meia = 11 * e
        for i, acao in enumerate(("anterior", "alternar", "seguinte")):
            bx = x + meia + i * 24 * e
            self._botoes.append((bx - meia, cy - 14 * e, bx + meia, cy + 14 * e, acao))
            s = 5 * e
            if acao == "anterior":
                c.create_rectangle(bx - s - 1.5 * e, cy - s, bx - s, cy + s, fill=cor,
                                   outline=cor, tags="d")
                c.create_polygon(bx + s, cy - s, bx + s, cy + s, bx - s + 0.5 * e, cy,
                                 fill=cor, outline=cor, tags="d")
            elif acao == "seguinte":
                c.create_rectangle(bx + s, cy - s, bx + s + 1.5 * e, cy + s, fill=cor,
                                   outline=cor, tags="d")
                c.create_polygon(bx - s, cy - s, bx - s, cy + s, bx + s - 0.5 * e, cy,
                                 fill=cor, outline=cor, tags="d")
            elif a_tocar:
                for dx in (-3 * e, 3 * e):
                    c.create_rectangle(bx + dx - 1.6 * e, cy - 6 * e, bx + dx + 1.6 * e,
                                       cy + 6 * e, fill=cor, outline=cor, tags="d")
            else:
                c.create_polygon(bx - 4 * e, cy - 6.5 * e, bx - 4 * e, cy + 6.5 * e,
                                 bx + 6.5 * e, cy, fill=cor, outline=cor, tags="d")
        return x + LARGURA_BOTOES * e

    def _olho(self, cx, cy, larg, alt, cor) -> None:
        if alt <= larg:
            self.canvas.create_oval(cx - larg / 2, cy - alt / 2, cx + larg / 2, cy + alt / 2,
                                    fill=cor, outline=cor, tags="d")
            return
        r = larg / 2
        topo, baixo = cy - alt / 2, cy + alt / 2
        self.canvas.create_oval(cx - r, topo, cx + r, topo + larg, fill=cor, outline=cor, tags="d")
        self.canvas.create_oval(cx - r, baixo - larg, cx + r, baixo, fill=cor, outline=cor, tags="d")
        self.canvas.create_rectangle(cx - r, topo + r, cx + r, baixo - r, fill=cor,
                                     outline=cor, tags="d")

    def _acessorio(self, qual: str, cx, cy, sep) -> float:
        """Enfeites desenhados à mão (nenhuma imagem no disco). Devolve o x
        mais à direita que ocuparam, para o texto não lhes passar por cima."""
        if not qual:
            return 0.0
        c, e = self.canvas, self.esc
        traco = misturar(self.cor_olhos, self.cor_pilula, 0.2)
        w = max(1.5, 1.6 * e)
        if qual in ("oculos", "oculos_sol"):
            r = 9.5 * e
            for lado in (-1, 1):
                ox = cx + lado * sep
                if qual == "oculos_sol":
                    # Lentes escuras POR CIMA dos olhos, com um reflexo: de
                    # óculos de sol não se vê piscar, e é essa a graça.
                    c.create_polygon(ox - r, cy - 6 * e, ox + r, cy - 6 * e, ox + r * 0.8, cy + 6 * e,
                                     ox - r * 0.8, cy + 6 * e, smooth=False,
                                     fill=misturar(self.cor_pilula, self.cor_olhos, 0.18),
                                     outline=traco, width=w, tags="d")
                    c.create_line(ox - r * 0.5, cy - 3 * e, ox - r * 0.1, cy - 3 * e,
                                  fill=self.cor_olhos, width=w, tags="d")
                else:
                    c.create_oval(ox - r, cy - r, ox + r, cy + r, outline=traco, width=w, tags="d")
            topo_ponte = cy - (6 if qual == "oculos_sol" else 2) * e
            c.create_line(cx - sep + r, topo_ponte, cx + sep - r, topo_ponte,
                          fill=traco, width=w, tags="d")
            return cx + sep + r
        if qual == "auscultadores":
            braco = sep + 14 * e
            # Arco por cima dos olhos e uma concha de cada lado.
            c.create_arc(cx - braco, cy - 17 * e, cx + braco, cy + 15 * e, start=15, extent=150,
                         style="arc", outline=traco, width=max(2, 2.2 * e), tags="d")
            for lado in (-1, 1):
                ox = cx + lado * braco
                c.create_oval(ox - 4 * e, cy - 6 * e, ox + 4 * e, cy + 7 * e,
                              fill=traco, outline=traco, tags="d")
            return cx + braco + 4 * e
        if qual == "laco":
            bx, by = cx + sep + 9 * e, cy - 12 * e
            s = 5 * e
            c.create_polygon(bx, by, bx - s * 1.3, by - s, bx - s * 1.3, by + s,
                             fill=COR_LACO, outline=COR_LACO, tags="d")
            c.create_polygon(bx, by, bx + s * 1.3, by - s, bx + s * 1.3, by + s,
                             fill=COR_LACO, outline=COR_LACO, tags="d")
            c.create_oval(bx - 2 * e, by - 2 * e, bx + 2 * e, by + 2 * e,
                          fill=misturar(COR_LACO, "#ffffff", 0.3), outline="", tags="d")
            return bx + s * 1.3
        return 0.0

    def _barras(self, x, cy, nivel, agora) -> None:
        e = self.esc
        for i in range(5):
            onda = 0.5 + 0.5 * math.sin(agora * 11 + i * 1.3)
            h = (3 + (6 + 9 * onda) * (0.25 + 0.75 * nivel)) * e
            bx = x + i * 7 * e
            self.canvas.create_line(bx, cy - h / 2, bx, cy + h / 2, fill=self.cor_olhos,
                                    width=max(2, 2.5 * e), capstyle="round", tags="d")

    def _pontos(self, x, cy, agora) -> None:
        e = self.esc
        for i in range(3):
            f = 0.5 + 0.5 * math.sin(agora * 6 - i * 0.9)
            r = (1.6 + 1.0 * f) * e
            px = x + 4 * e + i * 9 * e
            self.canvas.create_oval(px - r, cy - r, px + r, cy + r, outline="",
                                    fill=misturar(self.cor_pilula, self.cor_olhos, 0.35 + 0.65 * f),
                                    tags="d")

    def _coracao(self, cx, cy, t, tamanho: float = 0.42) -> None:
        """Coração (curva clássica em seno³) que cresce, salta um pouco e bate."""
        e = self.esc
        s = (0.6 + min(1.0, t * 4) * 0.5 + 0.08 * math.sin(t * 10)) * e
        pts = []
        for i in range(24):
            a = 2 * math.pi * i / 24
            px = 16 * math.sin(a) ** 3
            py = -(13 * math.cos(a) - 5 * math.cos(2 * a) - 2 * math.cos(3 * a) - math.cos(4 * a))
            pts += [cx + px * tamanho * s, cy + py * tamanho * s]
        self.canvas.create_polygon(pts, fill=COR_CORACAO, outline=COR_CORACAO,
                                   smooth=True, tags="d")

    def _cartao(self, q: Quadro, x_ini, x_fim, y0, y1) -> None:
        """O cartão do lembrete: título pequeno em âmbar e o texto em duas
        linhas. Sem rolar — um lembrete lê-se de uma vez."""
        e = self.esc
        if self.altura < ALTURA_CARTAO - 6:
            return                       # ainda a crescer: texto só no fim
        largura = max(20, int(x_fim - x_ini))
        self.canvas.create_text(x_ini, y0 + 12 * e, anchor="nw", text=q.cartao.upper(),
                                font=self.fonte_titulo,
                                fill=CORES_DESTAQUE.get(q.destaque, COR_LEMBRETE), tags="d")
        self.canvas.create_text(x_ini, y0 + 28 * e, anchor="nw", text=q.texto, width=largura,
                                font=self.fonte, fill=self.cor_olhos, tags="d")

    def _texto(self, q: Quadro, x_ini, x_fim, cy, agora) -> None:
        largura_area = int(x_fim - x_ini)
        if not q.texto or largura_area < 20:
            self.canvas.itemconfigure(self.area_id, state="hidden")
            self.texto_atual = ""
            return
        if q.texto != self.texto_atual:
            self.texto_atual = q.texto
            self.texto_desde = agora
            self.texto_largura = self.fonte.measure(q.texto)
        cor = {"ouvido": misturar(self.cor_olhos, self.cor_pilula, 0.38),
               "musica": misturar(self.cor_olhos, self.cor_pilula, 0.15),
               "controlos": misturar(self.cor_olhos, self.cor_pilula, 0.15),
               "foco": misturar(COR_FOCO, self.cor_olhos, 0.25),
               "lembrete": COR_LEMBRETE}.get(q.tipo_texto, self.cor_olhos)
        alt_area = int(self.area.cget("height"))
        self.canvas.coords(self.area_id, x_ini, cy)
        self.canvas.itemconfigure(self.area_id, width=largura_area, state="normal")
        desloc = deslocamento_rolar(self.texto_largura, largura_area, agora - self.texto_desde,
                                    velocidade=55 * self.esc)
        self.area.itemconfigure(self.texto_id, text=q.texto, fill=cor)
        self.area.coords(self.texto_id, -desloc, alt_area / 2)


# ------------------------------------------------------------ demo
def roteiro_demo() -> list:
    """(segundos depois do início, evento) — para ver a pílula sem servidor.
    Os "eventos" com tipo começado por "_" não vêm do servidor: simulam o
    mundo (música do Spotify, ecrã inteiro)."""
    return [
        (0.5, {"tipo": "_musica", "titulo": "Spotify Premium"}),
        (1.0, {"tipo": "estado", "estado": "ouvindo"}),
        (3.0, {"tipo": "voz_detectada"}),
        (5.0, {"tipo": "estado", "estado": "processando"}),
        (5.2, {"tipo": "transcricao", "texto": "Que horas são?"}),
        (7.5, {"tipo": "estado", "estado": "falando"}),
        (7.6, {"tipo": "frase", "texto": "São três e vinte da tarde."}),
        (9.5, {"tipo": "resposta", "texto": "São três e vinte da tarde."}),
        (9.6, {"tipo": "estado", "estado": "ouvindo"}),
        (14.0, {"tipo": "transcricao", "texto": "Obrigado, Jarvis!"}),
        (18.0, {"tipo": "estado", "estado": "falando"}),
        (18.1, {"tipo": "frase", "texto": "Amanhã em Aveiro o céu fica "
                                          "limpo de manhã, com máxima de vinte e dois "
                                          "graus e algum vento à tarde."}),
        (24.0, {"tipo": "estado", "estado": "ouvindo"}),
        (25.0, {"tipo": "transcricao", "texto": "lembrete: tirar a roupa da máquina "
                                                "e estender antes de sair"}),
        # Daqui em diante a música vem da "sessão multimédia": pousar o rato
        # na pílula mostra ⏮ ⏯ ⏭ e a barra do progresso.
        (31.5, {"tipo": "_media", "titulo": "Get Lucky (feat. Pharrell Williams)",
                "artista": "Daft Punk", "a_tocar": True, "posicao_s": 60.0, "duracao_s": 248.0}),
        (37.0, {"tipo": "erro", "texto": "demo"}),
        (39.0, {"tipo": "foco", "evento": "iniciar", "ativo": True, "pausado": False,
                "minutos": 25, "tema": "relatório", "restante_s": 1500.0}),
        (46.0, {"tipo": "acao", "ferramenta": "lista",
                "argumentos": {"argumentos": {"acao": "adicionar", "lista": "compras"}}}),
        (46.2, {"tipo": "resposta", "texto": "Coloquei leite e ovos na lista de compras."}),
        (52.0, {"tipo": "_media", "titulo": "Get Lucky (feat. Pharrell Williams)",
                "artista": "Daft Punk", "a_tocar": False, "posicao_s": 80.0, "duracao_s": 248.0}),
        (55.0, {"tipo": "foco", "evento": "fim", "ativo": False, "pausado": False,
                "minutos": 25, "tema": "relatório", "restante_s": 0.0}),
        (62.0, {"tipo": "_media", "titulo": ""}),
        (62.0, {"tipo": "estado", "estado": "mudo"}),
    ]


DEMO_FIM_S = 65.0


def _demo(janela: JanelaPilula) -> None:
    inicio = time.monotonic()
    janela.fila.put(("ligou", None))
    feitos = set()

    def alimentar():
        decorrido = time.monotonic() - inicio
        for i, (quando, evento) in enumerate(roteiro_demo()):
            if quando > decorrido or i in feitos:
                continue
            feitos.add(i)
            # A janela de histórico não se aplica a quem já está ligado.
            janela.maquina._ignorar_textos_ate = 0.0
            if evento["tipo"] == "_musica":
                janela.maquina.musica(evento["titulo"])
            elif evento["tipo"] == "_media":
                from types import SimpleNamespace

                janela.maquina.media(SimpleNamespace(**{k: v for k, v in evento.items()
                                                        if k != "tipo"}))
            elif evento["tipo"] == "voz_detectada":
                for k in range(40):
                    janela.root.after(k * 50, lambda: janela.maquina.receber(
                        {"tipo": "voz_detectada"}))
            else:
                janela.maquina.receber(evento)
        if decorrido < DEMO_FIM_S:
            janela.root.after(100, alimentar)
        else:
            janela.fila.put(("desligou", None))

    janela.root.after(100, alimentar)


# ------------------------------------------------------------ entrada
def _config_da_pilula():
    from core.config import PilulaCfg

    try:
        from core.config import load_config

        return load_config().pilula
    except Exception as exc:
        registar(f"config ilegível, uso as cores padrão: {type(exc).__name__}: {exc}")
        return PilulaCfg()


def main(argv=None) -> int:
    from interfaces.pilula_estado import ACESSORIOS, EPOCAS, MaquinaPilula

    p = argparse.ArgumentParser(description="A pílula do JARVIS no topo do ecrã.")
    p.add_argument("--porta", type=int, default=PORTA_PADRAO)
    p.add_argument("--pai", type=int, default=0, help="PID do servidor; sai quando ele sair")
    p.add_argument("--demo", action="store_true", help="sem servidor: percorre os estados")
    p.add_argument("--acessorio", choices=[a for a in ACESSORIOS if a], default=None,
                   help="experimentar um acessório sem mexer no config")
    p.add_argument("--epoca", choices=[x for x in EPOCAS if x], default=None,
                   help="experimentar um visual da época (com --demo)")
    args = p.parse_args(argv)

    win = Win32() if sys.platform == "win32" else None
    if win is not None and not args.demo and not win.uma_so():
        registar("já há uma pílula a correr; esta sai")
        return 0
    if win is not None:
        Win32.dpi_consciente()
    cfg = _config_da_pilula()
    fila: "queue.Queue" = queue.Queue()
    cliente = None if args.demo else ClienteEventos(args.porta, fila)
    maquina = MaquinaPilula(atravessar_cliques=cfg.atravessar_cliques,
                            acessorio=args.acessorio or cfg.acessorio,
                            musica=cfg.musica,
                            esconder_em_ecra_inteiro=cfg.esconder_em_ecra_inteiro,
                            acessorio_musica=getattr(cfg, "acessorio_musica", "auscultadores"),
                            epoca=args.epoca or "")
    # Em --demo os botões de música não comandam o leitor real de quem a
    # experimenta: não há leitor, e o clique só fica no registo.
    leitor = None
    if not args.demo and cfg.musica and win is not None:
        from adapters.media import leitor_padrao

        leitor = leitor_padrao()
    janela = JanelaPilula(maquina, cfg, porta=args.porta, cliente=cliente, fila=fila,
                          pai=0 if args.demo else args.pai, win=win,
                          sondar_mundo=not args.demo, leitor_media=leitor)
    if args.epoca:
        janela.visuais_da_epoca = False          # o pedido manda, não o calendário
    sonda = SondaMedia(fila, leitor) if leitor is not None else None
    if sonda is not None:
        sonda.iniciar()
    if cliente is not None:
        cliente.iniciar()
    else:
        _demo(janela)
    registar(f"pílula no ar (porta {args.porta}, pai {args.pai or '-'}"
             f"{', demo' if args.demo else ''})")
    # Erros nos callbacks do Tk iam para o stderr — que é o DEVNULL do
    # pythonw. Visto a 23/10: a pílula sumiu sem deixar rasto. Agora ficam
    # no data/pilula.log; e uma queda sai com código ≠ 0, para o servidor a
    # relançar (interfaces/app.py::_vigiar_pilula).
    import traceback

    def _erro_no_tk(tipo, valor, tb):
        registar("erro na pílula: " + "".join(traceback.format_exception(tipo, valor, tb))[-800:])

    try:
        janela.root.report_callback_exception = _erro_no_tk
    except Exception:
        pass
    try:
        janela.correr()
    except Exception:
        registar("a pílula caiu: " + traceback.format_exc()[-800:])
        return 3
    finally:
        if cliente is not None:
            cliente.parar()
        if sonda is not None:
            sonda.parar()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
