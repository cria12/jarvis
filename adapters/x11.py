"""Teclado, atalhos e janela em foco no Linux/X11, por ctypes (libX11 + libXtst).

POR QUE ISTO EXISTE (25/11/2026)
Na migração para Linux, tudo o que o JARVIS fazia "com as mãos" era Win32:
GetAsyncKeyState (os atalhos de carregar-para-falar), SendInput (ditado,
"digite…", teclas multimédia, Ctrl+T) e GetForegroundWindow (o estilo do
ditado, a recusa em terminais). Esta máquina é LFS, sem xdotool nem
python-xlib, mas tem a libX11 e a libXtst — e é tudo o que é preciso.

O resto do código continua a falar em códigos VK do Windows: este módulo
traduz VK -> keysym do X, para o core não ter duas tabelas.

DIGITAÇÃO UNICODE
O XTest só sabe premir teclas físicas (keycodes). Um caractere que está no
mapa do teclado (letras, dígitos, "ç" no layout pt) é premido como está, com
Shift ou AltGr se o mapa o pedir. Um que não está ("á" é tecla morta no pt,
"€", emoji) é posto temporariamente num keycode LIVRE e premido aí — é o
mesmo truque do xdotool. Vários livres, usados à vez: remapear sempre o
mesmo keycode para a letra seguinte antes de a janela processar a anterior
trocava letras (o bug "abc eeeee" que o Windows também teve).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import subprocess
import threading
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

_trava = threading.RLock()
_x = None          # libX11
_xt = None         # libXtst
_dpy = None        # Display*
_falhou = False

# VK do Windows -> nomes de keysym do X (o primeiro que existir no mapa).
_VK_KEYSYM: Dict[int, Tuple[str, ...]] = {
    0x08: ("BackSpace",), 0x09: ("Tab",), 0x0D: ("Return",), 0x1B: ("Escape",),
    0x20: ("space",), 0x21: ("Prior",), 0x22: ("Next",), 0x23: ("End",),
    0x24: ("Home",), 0x25: ("Left",), 0x26: ("Up",), 0x27: ("Right",),
    0x28: ("Down",), 0x2D: ("Insert",), 0x2E: ("Delete",),
    0x10: ("Shift_L",), 0x11: ("Control_L",), 0x12: ("Alt_L",),
    0xA0: ("Shift_L",), 0xA1: ("Shift_R",), 0xA2: ("Control_L",),
    0xA3: ("Control_R",), 0xA4: ("Alt_L",),
    # Alt Direito: no layout português é AltGr (ISO_Level3_Shift).
    0xA5: ("ISO_Level3_Shift", "Alt_R"),
    0x5B: ("Super_L",), 0x5C: ("Super_R",), 0x5D: ("Menu",),
    0x13: ("Pause",), 0x14: ("Caps_Lock",), 0x90: ("Num_Lock",),
    0x91: ("Scroll_Lock",),
    0x6B: ("KP_Add",), 0x6D: ("KP_Subtract",),
    0xAD: ("XF86AudioMute",), 0xAE: ("XF86AudioLowerVolume",),
    0xAF: ("XF86AudioRaiseVolume",), 0xB0: ("XF86AudioNext",),
    0xB1: ("XF86AudioPrev",), 0xB2: ("XF86AudioStop",),
    0xB3: ("XF86AudioPlay",),
    **{0x6F + n: (f"F{n}",) for n in range(1, 25)},
    **{0x30 + n: (str(n),) for n in range(10)},
    **{0x41 + i: (chr(0x61 + i),) for i in range(26)},
}
_MODIFICADORES_VK = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C}

# Classes WM_CLASS de terminal: colar/teclar uma linha lá EXECUTA-A.
CLASSES_TERMINAL = ("xfce4-terminal", "gnome-terminal", "konsole", "xterm",
                    "uxterm", "alacritty", "kitty", "terminator", "tilix",
                    "urxvt", "st-256color", "wezterm", "foot", "lxterminal",
                    "mate-terminal", "qterminal", "terminology")
# A área de trabalho e o painel: não há caixa de texto para escrever.
CLASSES_SEM_TEXTO = ("xfdesktop", "xfce4-panel", "desktop_window", "nautilus-desktop",
                     "plank", "tint2", "polybar")


def _carregar() -> bool:
    """Abre a ligação ao X uma vez por processo. False sem X (VPS, testes)."""
    global _x, _xt, _dpy, _falhou
    with _trava:
        if _dpy is not None:
            return True
        if _falhou or not os.environ.get("DISPLAY"):
            return False
        try:
            x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
            xt = ctypes.CDLL(ctypes.util.find_library("Xtst") or "libXtst.so.6")
            vp, ul, ui, i = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_int
            x.XInitThreads.restype = i
            x.XOpenDisplay.argtypes = (ctypes.c_char_p,)
            x.XOpenDisplay.restype = vp
            x.XQueryKeymap.argtypes = (vp, ctypes.c_char * 32)
            x.XStringToKeysym.argtypes = (ctypes.c_char_p,)
            x.XStringToKeysym.restype = ul
            x.XKeysymToKeycode.argtypes = (vp, ul)
            x.XKeysymToKeycode.restype = ctypes.c_ubyte
            x.XDisplayKeycodes.argtypes = (vp, ctypes.POINTER(i), ctypes.POINTER(i))
            x.XGetKeyboardMapping.argtypes = (vp, ctypes.c_ubyte, i, ctypes.POINTER(i))
            x.XGetKeyboardMapping.restype = ctypes.POINTER(ul)
            x.XChangeKeyboardMapping.argtypes = (vp, i, i, ctypes.POINTER(ul), i)
            x.XFree.argtypes = (vp,)
            x.XFlush.argtypes = (vp,)
            x.XSync.argtypes = (vp, i)
            xt.XTestFakeKeyEvent.argtypes = (vp, ui, i, ul)
            xt.XTestFakeMotionEvent.argtypes = (vp, i, i, i, ul)
            xt.XTestFakeButtonEvent.argtypes = (vp, ui, i, ul)
            x.XInitThreads()
            dpy = x.XOpenDisplay(None)
            if not dpy:
                raise OSError("XOpenDisplay devolveu NULL")
            _x, _xt, _dpy = x, xt, dpy
            return True
        except Exception:
            _falhou = True
            return False


def disponivel() -> bool:
    return _carregar()


# ------------------------------------------------------------- mapa do teclado
def _mapa() -> Tuple[int, int, List[List[int]]]:
    """(primeiro keycode, keysyms por keycode, [[keysyms] por keycode])."""
    mn, mx = ctypes.c_int(), ctypes.c_int()
    _x.XDisplayKeycodes(_dpy, ctypes.byref(mn), ctypes.byref(mx))
    por = ctypes.c_int()
    n = mx.value - mn.value + 1
    ptr = _x.XGetKeyboardMapping(_dpy, mn.value, n, ctypes.byref(por))
    try:
        linhas = [[ptr[k * por.value + j] for j in range(por.value)] for k in range(n)]
    finally:
        _x.XFree(ptr)
    return mn.value, por.value, linhas


def keysym_do_caractere(c: str) -> int:
    """Latin-1 tem keysym igual ao código; o resto é 0x01000000 + código."""
    cp = ord(c)
    if c == "\n":
        return 0xFF0D            # Return
    if c == "\t":
        return 0xFF09
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    return 0x01000000 | cp


def keycodes_de(vk: int) -> List[int]:
    """Todos os keycodes que dão este VK (Alt Direito pode ser 2 keysyms)."""
    if not _carregar():
        return []
    saida = []
    with _trava:
        mn, _por, linhas = _mapa()
    for nome in _VK_KEYSYM.get(vk, ()):
        ks = _x.XStringToKeysym(nome.encode())
        if not ks:
            continue
        # O primeiro é o que XKeysymToKeycode daria (o preferido para premir);
        # os outros contam para "está premida?" — o AltGr do pt é o 108, mas
        # o ISO_Level3_Shift também mora num keycode virtual (92).
        kc = _x.XKeysymToKeycode(_dpy, ks)
        if kc and kc not in saida:
            saida.append(kc)
        for k, syms in enumerate(linhas):
            if ks in syms[:2] and (mn + k) not in saida:
                saida.append(mn + k)
    return saida


_kc_cache: Dict[int, List[int]] = {}


def tecla_em_baixo(vk: int) -> bool:
    """O equivalente a GetAsyncKeyState(vk) & 0x8000, por XQueryKeymap."""
    if not _carregar():
        return False
    kcs = _kc_cache.get(vk)
    if kcs is None:
        kcs = _kc_cache[vk] = keycodes_de(vk)
    if not kcs:
        return False
    buf = (ctypes.c_char * 32)()
    with _trava:
        _x.XQueryKeymap(_dpy, buf)
    bits = bytes(buf)
    return any(bits[kc // 8] & (1 << (kc % 8)) for kc in kcs)


def _premir(kc: int, baixo: bool) -> None:
    _xt.XTestFakeKeyEvent(_dpy, kc, 1 if baixo else 0, 0)


def teclar_vks(vks: Sequence[int]) -> None:
    """Uma combinação de VKs (Ctrl+T): modificadores descem primeiro e sobem
    por último, como um dedo faria."""
    if not _carregar():
        raise RuntimeError("sem ligação ao ecrã (X11)")
    mods = [v for v in vks if v in _MODIFICADORES_VK]
    resto = [v for v in vks if v not in _MODIFICADORES_VK]
    codigos = {}
    for v in list(mods) + list(resto):
        kcs = keycodes_de(v)
        if not kcs:
            raise RuntimeError(f"a tecla 0x{v:02X} não existe neste teclado")
        codigos[v] = kcs[0]
    with _trava:
        for v in mods:
            _premir(codigos[v], True)
        for v in resto:
            _premir(codigos[v], True)
            _premir(codigos[v], False)
        for v in reversed(mods):
            _premir(codigos[v], False)
        _x.XSync(_dpy, 0)


# ------------------------------------------------------------- digitar texto
_SHIFT_VK, _ALTGR_VK = 0xA0, 0xA5
PAUSA_TECLA_S = 0.004
PAUSA_REMAPA_S = 0.03


# Só estes saem pelo keycode "de fábrica". MEDIDO a 25/11: o teclado virtual
# do XTest tem o SEU mapa (US), não o pt da sessão — "ç" saía ";", ":" saía
# ">" e o AltGr não fazia nada. Letras, dígitos e espaço estão na mesma tecla
# nos dois; todo o resto vai por keycode livre remapeado, que sai certo.
_DIRETOS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ")


def _plano(texto: str, mn: int, por: int, linhas: List[List[int]]):
    """Para cada caractere: (keycode, nível) a premir, ou None (remapear).
    Nível 0 = sem nada, 1 = Shift."""
    onde: Dict[int, Tuple[int, int]] = {}
    for k, syms in enumerate(linhas):
        for nivel, idx in ((0, 0), (1, 1)):
            if idx < len(syms) and syms[idx] and syms[idx] not in onde:
                onde[syms[idx]] = (mn + k, nivel)
    return [onde.get(keysym_do_caractere(c)) if c in _DIRETOS else None
            for c in texto]


def _livres(mn: int, linhas: List[List[int]], quantos: int = 24) -> List[int]:
    return [mn + k for k, syms in enumerate(linhas) if not any(syms)][-quantos:]


def digitar(texto: str, quebra_com_shift: bool = True) -> int:
    """Escreve o texto na janela em foco. Devolve quantos caracteres saíram.

    Quebras de linha saem como Shift+Enter: num editor é uma linha nova, e no
    WhatsApp/Discord/Slack é linha nova SEM enviar (Enter sozinho enviaria).
    """
    if not texto:
        return 0
    if not _carregar():
        raise RuntimeError("sem ligação ao ecrã (X11)")
    shift = keycodes_de(_SHIFT_VK)
    altgr = keycodes_de(_ALTGR_VK)
    with _trava:
        mn, por, linhas = _mapa()
        plano = _plano(texto, mn, por, linhas)
        livres = _livres(mn, linhas)
        usados: List[int] = []
        try:
            i = 0
            while i < len(texto):
                c = texto[i]
                if c == "\n":
                    kc_ret = _x.XKeysymToKeycode(_dpy, 0xFF0D)
                    if quebra_com_shift and shift:
                        _premir(shift[0], True)
                    _premir(kc_ret, True)
                    _premir(kc_ret, False)
                    if quebra_com_shift and shift:
                        _premir(shift[0], False)
                    i += 1
                    continue
                p = plano[i]
                if p is not None:
                    kc, nivel = p
                    m = []
                    if nivel in (1, 3) and shift:
                        m.append(shift[0])
                    if nivel in (2, 3) and altgr:
                        m.append(altgr[0])
                    for k in m:
                        _premir(k, True)
                    _premir(kc, True)
                    _premir(kc, False)
                    for k in reversed(m):
                        _premir(k, False)
                    _x.XFlush(_dpy)
                    time.sleep(PAUSA_TECLA_S)
                    i += 1
                    continue
                # Fora do mapa: um lote de até len(livres) caracteres seguidos,
                # cada um no SEU keycode livre.
                if not livres:
                    raise RuntimeError("o teclado não tem keycodes livres para "
                                       f"escrever {c!r}")
                lote = []
                while i < len(texto) and plano[i] is None and texto[i] != "\n" \
                        and len(lote) < len(livres):
                    lote.append(texto[i])
                    i += 1
                for kc, ch in zip(livres, lote):
                    ks = keysym_do_caractere(ch)
                    arr = (ctypes.c_ulong * por)(*([ks] * por))
                    _x.XChangeKeyboardMapping(_dpy, kc, por, arr, 1)
                    usados.append(kc)
                _x.XSync(_dpy, 0)
                time.sleep(PAUSA_REMAPA_S)       # as apps relêem o mapa
                for kc, _ch in zip(livres, lote):
                    _premir(kc, True)
                    _premir(kc, False)
                    _x.XFlush(_dpy)
                    time.sleep(PAUSA_TECLA_S)
                _x.XSync(_dpy, 0)
                time.sleep(PAUSA_REMAPA_S)       # antes de remapear de novo
        finally:
            if usados:
                vazio = (ctypes.c_ulong * por)(*([0] * por))
                for kc in set(usados):
                    _x.XChangeKeyboardMapping(_dpy, kc, por, vazio, 1)
            _x.XSync(_dpy, 0)
    return len(texto)


# ------------------------------------------------------------- janela em foco
_PROP = re.compile(r'^(\S+?)(?:\(\w+\))?\s*[=:]\s*(.*)$')


def _xprop(*args: str) -> Dict[str, str]:
    try:
        r = subprocess.run(["xprop", *args], capture_output=True, text=True, timeout=2)
    except Exception:
        return {}
    saida = {}
    for linha in r.stdout.splitlines():
        m = _PROP.match(linha.strip())
        if m:
            saida[m.group(1)] = m.group(2).strip()
    return saida


def janela_ativa() -> Tuple[str, str, int]:
    """(título, classe WM_CLASS, pid) da janela ativa; ("", "", 0) se nada."""
    raiz = _xprop("-root", "_NET_ACTIVE_WINDOW")
    m = re.search(r"0x[0-9a-f]+", raiz.get("_NET_ACTIVE_WINDOW", ""))
    if not m or int(m.group(0), 16) == 0:
        return "", "", 0
    props = _xprop("-id", m.group(0), "_NET_WM_NAME", "WM_NAME", "WM_CLASS", "_NET_WM_PID")
    titulo = props.get("_NET_WM_NAME") or props.get("WM_NAME") or ""
    titulo = titulo.strip('"') if titulo.startswith('"') else ""
    classes = re.findall(r'"([^"]*)"', props.get("WM_CLASS", ""))
    classe = classes[-1] if classes else ""
    try:
        pid = int(props.get("_NET_WM_PID", "0").split()[0])
    except ValueError:
        pid = 0
    return titulo, classe, pid


def classe_e_terminal(classe: str) -> bool:
    c = (classe or "").lower()
    return any(t in c for t in CLASSES_TERMINAL)


def classe_sem_texto(classe: str) -> bool:
    c = (classe or "").lower()
    return not c or any(t in c for t in CLASSES_SEM_TEXTO)


def nome_do_processo(pid: int) -> str:
    if not pid:
        return ""
    try:
        import psutil

        return psutil.Process(pid).name()
    except Exception:
        return ""


# ------------------------------------------------------------- rato
def clicar(x: int, y: int, botao: int = 1) -> None:
    """Move o rato para (x, y) do ecrã e clica. Recurso para um elemento do
    AT-SPI sem ação própria (o "clica na caixa de busca" do Chrome)."""
    if not _carregar():
        raise RuntimeError("sem ligação ao ecrã (X11)")
    with _trava:
        _xt.XTestFakeMotionEvent(_dpy, -1, int(x), int(y), 0)
        _x.XFlush(_dpy)
        time.sleep(0.03)
        _xt.XTestFakeButtonEvent(_dpy, int(botao), 1, 0)
        _xt.XTestFakeButtonEvent(_dpy, int(botao), 0, 0)
        _x.XSync(_dpy, 0)


# ------------------------------------------------------------- rato e keysyms
# Para o controlo remoto do telemóvel (remoto/pcct/server.py): mexer o rato
# sem clicar, segurar um botão (arrastar janelas) e premir teclas pelo nome
# do X ("Return", "Super_L") em vez de VKs do Windows.
def _ponteiro_tipos() -> None:
    if getattr(_x.XQueryPointer, "_jarvis", False):
        return
    vp, ul, i, ui = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint
    _x.XDefaultRootWindow.argtypes = (vp,)
    _x.XDefaultRootWindow.restype = ul
    _x.XQueryPointer.argtypes = (vp, ul, ctypes.POINTER(ul), ctypes.POINTER(ul),
                                 ctypes.POINTER(i), ctypes.POINTER(i),
                                 ctypes.POINTER(i), ctypes.POINTER(i), ctypes.POINTER(ui))
    _x.XQueryPointer._jarvis = True


def mover(x: int, y: int) -> None:
    """Põe o ponteiro em (x, y) do ecrã inteiro (todos os monitores)."""
    if not _carregar():
        raise RuntimeError("sem ligação ao ecrã (X11)")
    with _trava:
        _xt.XTestFakeMotionEvent(_dpy, -1, int(x), int(y), 0)
        _x.XFlush(_dpy)


def botao(numero: int, baixo: bool) -> None:
    """1 esquerdo, 2 meio, 3 direito, 4/5 roda, 6/7 roda lateral."""
    if not _carregar():
        raise RuntimeError("sem ligação ao ecrã (X11)")
    with _trava:
        _xt.XTestFakeButtonEvent(_dpy, int(numero), 1 if baixo else 0, 0)
        _x.XFlush(_dpy)


def posicao_do_rato() -> Tuple[int, int]:
    if not _carregar():
        return 0, 0
    with _trava:
        _ponteiro_tipos()
        raiz = _x.XDefaultRootWindow(_dpy)
        r, f = ctypes.c_ulong(), ctypes.c_ulong()
        rx, ry, wx, wy = (ctypes.c_int() for _ in range(4))
        m = ctypes.c_uint()
        _x.XQueryPointer(_dpy, raiz, ctypes.byref(r), ctypes.byref(f), ctypes.byref(rx),
                         ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy), ctypes.byref(m))
        return rx.value, ry.value


def teclar_keysyms(nomes: Sequence[str]) -> None:
    """Uma combinação pelos nomes do X: ["Control_L", "c"], ["Super_L"].
    Os modificadores (os primeiros da lista) descem primeiro e sobem no fim."""
    if not _carregar():
        raise RuntimeError("sem ligação ao ecrã (X11)")
    codigos = []
    for nome in nomes:
        ks = _x.XStringToKeysym(nome.encode())
        kc = _x.XKeysymToKeycode(_dpy, ks) if ks else 0
        if not kc:
            raise RuntimeError(f"a tecla {nome!r} não existe neste teclado")
        codigos.append(kc)
    with _trava:
        for kc in codigos:
            _premir(kc, True)
        for kc in reversed(codigos):
            _premir(kc, False)
        _x.XSync(_dpy, 0)
