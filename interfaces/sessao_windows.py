# -*- coding: utf-8 -*-
"""O PC a desligar (ou a adormecer) e há quanto tempo ninguém lhe mexe.

PARA QUÊ (11/11): a vigia da VPS (core/vigia.py) avisa no WhatsApp quando a
ponte com o PC cai e não volta. Mas o Tiago desliga o PC todas as noites, e
o Windows, ao encerrar, mata o JARVIS sem passar pelo `shutdown` do uvicorn
— o JARVIS corre com pythonw, sem consola, por isso nem o Ctrl+fecho chega.
Para a VPS, um PC desligado a bem e um PC com a ponte avariada eram iguais.

O Windows avisa as JANELAS antes de encerrar a sessão (WM_QUERYENDSESSION /
WM_ENDSESSION) e antes de suspender (WM_POWERBROADCAST, PBT_APMSUSPEND).
Daí uma janela invisível, só para ouvir isso e dizer "vou desligar" à VPS.
Tem de ser uma janela de topo (escondida), não "message-only": essas não
recebem as mensagens difundidas a todas as janelas.

E `segundos_ocioso`: o "PC estava ativo" da vigia — um PC esquecido ligado
que adormece sozinho não é avaria.

Fora do Windows (VPS, testes noutro sistema) tudo isto é nada: None/False.
"""
from __future__ import annotations

import sys
import threading
from typing import Callable, Optional

WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
# O Windows espera ~5 s pela resposta antes de mostrar "uma app está a
# impedir o encerramento". Mandar uma mensagem pela ponte leva milissegundos;
# se a rede encravar, desiste-se bem antes disso.
PRAZO_AVISO_S = 2.0
CLASSE = "JarvisFimDeSessao"


def segundos_ocioso() -> Optional[float]:
    """Há quantos segundos ninguém mexe no rato nem no teclado; None se não
    se sabe (fora do Windows, ou a API falhou)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        tick = ctypes.windll.kernel32.GetTickCount
        tick.restype = wintypes.DWORD
        return ((tick() - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception:
        return None


def _avisar(funcao: Callable[[str], object], motivo: str) -> None:
    """Chama `funcao` sem prender o Windows mais do que PRAZO_AVISO_S."""
    t = threading.Thread(target=lambda: _engolir(funcao, motivo), daemon=True)
    t.start()
    t.join(PRAZO_AVISO_S)


def _engolir(funcao, motivo) -> None:
    try:
        funcao(motivo)
    except Exception:
        pass


def vigiar(ao_desligar: Callable[[str], object],
           ao_voltar: Optional[Callable[[], object]] = None) -> bool:
    """Abre a janela invisível numa thread. False fora do Windows.

    ao_desligar("windows" | "suspender"): a sessão vai acabar / o PC vai dormir.
    ao_voltar(): o encerramento foi cancelado, ou o PC acordou."""
    if sys.platform != "win32":
        return False
    threading.Thread(target=_janela, args=(ao_desligar, ao_voltar),
                     name="fim-de-sessao", daemon=True).start()
    return True


def _janela(ao_desligar, ao_voltar) -> None:
    # Nunca rebenta: no pior caso, a vigia da VPS fica sem saber do
    # encerramento — e cai na regra da noite (ver core/vigia.py).
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                                     wintypes.WPARAM, wintypes.LPARAM)
        # Sem tipos, o ctypes corta o LPARAM a 32 bits num Python de 64.
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                          wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                       wintypes.UINT, wintypes.UINT]

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR),
                        ("lpszClassName", wintypes.LPCWSTR)]

        def proc(hwnd, msg, wparam, lparam):
            try:
                if msg == WM_QUERYENDSESSION:
                    _avisar(ao_desligar, "windows")
                    return 1                       # pode encerrar
                if msg == WM_ENDSESSION:
                    if not wparam and ao_voltar is not None:
                        _avisar(lambda _m: ao_voltar(), "")     # cancelado
                    return 0
                if msg == WM_POWERBROADCAST:
                    if wparam == PBT_APMSUSPEND:
                        _avisar(ao_desligar, "suspender")
                    elif wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC) \
                            and ao_voltar is not None:
                        _avisar(lambda _m: ao_voltar(), "")
                    return 1
            except Exception:
                pass
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        chamada = WNDPROC(proc)          # viva enquanto a janela viver
        instancia = kernel32.GetModuleHandleW(None)
        classe = WNDCLASSW()
        classe.lpfnWndProc = chamada
        classe.hInstance = instancia
        classe.lpszClassName = CLASSE
        if not user32.RegisterClassW(ctypes.byref(classe)):
            return
        # Estilo 0 sem WS_VISIBLE: janela de topo que nunca aparece.
        janela = user32.CreateWindowExW(0, CLASSE, "JARVIS", 0, 0, 0, 0, 0,
                                        None, None, instancia, None)
        if not janela:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    except Exception:
        return
