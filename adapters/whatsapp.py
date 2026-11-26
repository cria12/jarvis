# -*- coding: utf-8 -*-
"""Envio pelo WhatsApp Desktop, sem API paga nem conta de empresa.

O CAMINHO
    1. `whatsapp://send?phone=...&text=...` abre a conversa com a mensagem já
       escrita na caixa de texto (protocolo registado pelo WhatsApp da Loja).
    2. A janela do WhatsApp tem de vir para a frente.
    3. Um Enter manda a mensagem.

A TRAVA DO PASSO 3
    Enter na janela errada é exatamente o que adapters/teclado.py se recusa a
    fazer. Aqui ele é necessário, então é cercado: só sai se a janela em foco
    PERTENCER ao processo do WhatsApp, verificado no instante de carregar.
    Se o Windows não deixar o WhatsApp vir para a frente (ele protege o foco
    de programas em segundo plano), nada é teclado: a mensagem fica escrita
    na conversa e o JARVIS diz que falta carregar em Enviar.

O QUE ISTO NÃO CONSEGUE
    Com o PC bloqueado não há janela nenhuma para receber o Enter. O envio
    falha com essa explicação em vez de fingir que foi.
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
from typing import Tuple

try:
    from ctypes import wintypes
except (ImportError, ValueError):     # Linux (VPS): o módulo importa, e
    wintypes = None                   # enviar() explica que ali não há WhatsApp
from urllib.parse import quote

ESPERA_JANELA_S = 8.0       # até o WhatsApp abrir e vir para a frente
ESPERA_CONVERSA_S = 1.8     # a conversa carregar e o texto aparecer na caixa
VK_RETURN = 0x0D
VK_MENU = 0x12


def _processo_da_janela(hwnd) -> str:
    try:
        import psutil

        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return psutil.Process(pid.value).name().lower()
    except Exception:
        return ""


def foco_no_whatsapp() -> bool:
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    return _processo_da_janela(hwnd).startswith("whatsapp")


def _janelas_do_whatsapp():
    user32 = ctypes.windll.user32
    achadas = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cada(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            if _processo_da_janela(hwnd).startswith("whatsapp"):
                achadas.append(hwnd)
        return True

    user32.EnumWindows(cada, 0)
    return achadas


def _trazer_para_frente() -> None:
    """O truque do Alt: o Windows só deixa mudar o foco a quem recebeu input
    há pouco. Um Alt sintético conta como input e destrava o SetForeground."""
    user32 = ctypes.windll.user32
    for hwnd in _janelas_do_whatsapp():
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)                 # SW_RESTORE
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.keybd_event(VK_MENU, 0, 2, 0)           # KEYEVENTF_KEYUP
        user32.SetForegroundWindow(hwnd)
        return


def _enter() -> None:
    from adapters.teclado import _INPUT, _INPUTUNION, _KEYBDINPUT, INPUT_KEYBOARD

    eventos = (_INPUT * 2)(
        _INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=_KEYBDINPUT(wVk=VK_RETURN))),
        _INPUT(type=INPUT_KEYBOARD,
               u=_INPUTUNION(ki=_KEYBDINPUT(wVk=VK_RETURN, dwFlags=0x0002))),
    )
    ctypes.windll.user32.SendInput(2, eventos, ctypes.sizeof(_INPUT))


def pc_bloqueado() -> bool:
    try:
        import psutil

        return any(p.info["name"] and p.info["name"].lower() == "logonui.exe"
                   for p in psutil.process_iter(["name"]))
    except Exception:
        return False


def link(numero: str, texto: str) -> str:
    return f"whatsapp://send?phone={numero}&text={quote(texto)}"


def enviar(numero: str, texto: str) -> Tuple[bool, str]:
    """(enviada?, explicação para falar se não foi)."""
    if sys.platform != "win32":
        return False, "o envio pelo WhatsApp só funciona no Windows"
    if pc_bloqueado():
        return False, ("o PC está bloqueado, e o WhatsApp do PC precisa do ecrã "
                       "desbloqueado para enviar")
    try:
        os.startfile(link(numero, texto))
    except OSError as exc:
        return False, f"o WhatsApp do PC não abriu ({exc})"

    fim = time.time() + ESPERA_JANELA_S
    while time.time() < fim and not foco_no_whatsapp():
        _trazer_para_frente()
        time.sleep(0.4)
    if not foco_no_whatsapp():
        return False, ("a mensagem ficou escrita no WhatsApp, mas ele não veio "
                       "para a frente; falta carregar em Enviar")
    time.sleep(ESPERA_CONVERSA_S)
    # Segunda conferência, no instante do Enter: nos 1,8 s de espera o foco
    # pode ter mudado para outra janela — e o Enter iria parar lá.
    if not foco_no_whatsapp():
        return False, ("a mensagem ficou escrita no WhatsApp, mas outra janela "
                       "passou à frente; falta carregar em Enviar")
    _enter()
    return True, ""
