# -*- coding: utf-8 -*-
""""Onde está o botão exportar?" -> um anel à volta dele durante ~3 s.

UM PROCESSO À PARTE, NÃO UMA THREAD

O tkinter não gosta de viver fora da thread principal, e o JARVIS já tem
áudio, servidor web e o loop de voz a correr. Um `python -m adapters.realce`
de vida curta isola tudo: se o Tk falhar, falha sozinho, e o JARVIS nem
repara. O custo é ~0,3 s a arrancar, que se perdem na fala da resposta.

TRÊS CUIDADOS DA JANELA (todos por ctypes, sem dependência nova):

  1. TRANSPARENTE: o fundo é uma cor-chave (`-transparentcolor`); só o anel
     se vê.
  2. ATRAVESSÁVEL: WS_EX_TRANSPARENT faz os cliques passarem para a janela
     de baixo. Um anel que bloqueasse o botão que aponta seria absurdo.
  3. NÃO ROUBA O FOCO: WS_EX_NOACTIVATE + WS_EX_TOOLWINDOW (sem botão na
     barra de tarefas), e, se mesmo assim o Windows lhe der o foco, devolve-o
     à janela que o tinha. O utilizador continua a escrever onde estava.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Tuple

SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
RAIZ = Path(__file__).resolve().parent.parent

DURACAO_PADRAO_S = 3.0
MARGEM = 10                   # o anel fica por fora do controlo, não por cima
ESPESSURA = 5
COR = "#FF9F1C"               # laranja: lê-se sobre fundo claro e escuro
COR_CHAVE = "#010203"         # a cor que o Windows torna transparente

GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x00080000, 0x00000020
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = 0x00000080, 0x08000000, 0x00000008


def mostrar(retangulo: Tuple[int, int, int, int],
            segundos: float = DURACAO_PADRAO_S) -> bool:
    """Desenha o anel à volta de (x, y, largura, altura). Não espera por ele."""
    x, y, w, h = (int(v) for v in retangulo)
    if w <= 0 or h <= 0:
        return False
    comando = [sys.executable, "-m", "adapters.realce",
               str(x), str(y), str(w), str(h), f"{float(segundos):.1f}"]
    return _lancar_processo(comando)


def _lancar_processo(comando) -> bool:
    """O único ponto que abre uma janela real. Os testes trocam-no."""
    try:
        subprocess.Popen(comando, cwd=str(RAIZ), creationflags=SEM_JANELA,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def geometria(retangulo: Tuple[int, int, int, int],
              ecra: Tuple[int, int, int, int],
              margem: int = MARGEM) -> Tuple[int, int, int, int]:
    """O retângulo do anel: o controlo mais a margem, recortado ao ecrã.

    Separado do Tk para se poder testar: um controlo encostado à borda do
    ecrã não pode pôr o anel fora dele.
    """
    x, y, w, h = retangulo
    ex, ey, ew, eh = ecra
    x0, y0 = max(ex, x - margem), max(ey, y - margem)
    x1, y1 = min(ex + ew, x + w + margem), min(ey + eh, y + h + margem)
    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)


def _desenhar_x11(x: int, y: int, w: int, h: int, segundos: float) -> None:  # pragma: no cover - janela real
    """Linux: o Tk do X11 não tem -transparentcolor. Em vez de uma janela
    transparente com um anel dentro, quatro barras finas sem moldura (cima,
    baixo, esquerda, direita) — o mesmo anel, sem precisar de compositor.
    `overrideredirect` faz o gestor de janelas não lhes dar foco nem borda."""
    import tkinter as tk

    raiz = tk.Tk()
    raiz.withdraw()
    ecra = (0, 0, raiz.winfo_screenwidth(), raiz.winfo_screenheight())
    gx, gy, gw, gh = geometria((x, y, w, h), ecra)
    m = ESPESSURA + 1
    barras = []
    for bx, by, bw, bh in ((gx, gy, gw, m), (gx, gy + gh - m, gw, m),
                           (gx, gy, m, gh), (gx + gw - m, gy, m, gh)):
        b = tk.Toplevel(raiz)
        b.overrideredirect(True)
        b.attributes("-topmost", True)
        b.configure(bg=COR)
        b.geometry(f"{max(1, bw)}x{max(1, bh)}+{bx}+{by}")
        barras.append(b)
    passos = {"n": 0}

    def pulsar():
        passos["n"] += 1
        cor = COR if passos["n"] % 2 else "#ffffff"
        for b in barras:
            b.configure(bg=cor)
        raiz.after(250, pulsar)

    raiz.after(250, pulsar)
    raiz.after(int(segundos * 1000), raiz.destroy)
    raiz.mainloop()


def _desenhar(x: int, y: int, w: int, h: int, segundos: float) -> None:  # pragma: no cover - janela real
    import ctypes
    import tkinter as tk

    if sys.platform != "win32":
        _desenhar_x11(x, y, w, h, segundos)
        return

    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDPIAware()   # as mesmas coordenadas que a UIA deu ao JARVIS
    except Exception:
        pass
    antes = user32.GetForegroundWindow()
    ecra = (user32.GetSystemMetrics(76), user32.GetSystemMetrics(77),
            user32.GetSystemMetrics(78), user32.GetSystemMetrics(79))
    gx, gy, gw, gh = geometria((x, y, w, h), ecra)

    raiz = tk.Tk()
    raiz.withdraw()
    raiz.overrideredirect(True)
    raiz.configure(bg=COR_CHAVE)
    raiz.attributes("-topmost", True)
    raiz.attributes("-transparentcolor", COR_CHAVE)
    raiz.geometry(f"{gw}x{gh}+{gx}+{gy}")
    tela = tk.Canvas(raiz, width=gw, height=gh, bg=COR_CHAVE, highlightthickness=0)
    tela.pack(fill="both", expand=True)
    m = ESPESSURA
    anel = tela.create_rectangle(m, m, gw - m, gh - m, outline=COR, width=ESPESSURA)

    raiz.update_idletasks()
    hwnd = int(raiz.wm_frame(), 16)
    estilo = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, estilo | WS_EX_LAYERED | WS_EX_TRANSPARENT
                          | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
    raiz.deiconify()
    raiz.update()
    if antes and user32.GetForegroundWindow() != antes:
        user32.SetForegroundWindow(antes)

    # Pulsa: o olho apanha melhor o que se mexe do que uma moldura parada.
    passos = {"n": 0}

    def pulsar():
        passos["n"] += 1
        tela.itemconfigure(anel, width=ESPESSURA + (2 if passos["n"] % 2 else 0))
        raiz.after(250, pulsar)

    raiz.after(250, pulsar)
    raiz.after(int(segundos * 1000), raiz.destroy)
    raiz.mainloop()


if __name__ == "__main__":  # pragma: no cover - corre como processo à parte
    try:
        args = [float(a) for a in sys.argv[1:6]]
        _desenhar(int(args[0]), int(args[1]), int(args[2]), int(args[3]),
                  max(0.5, min(args[4], 10.0)))
    except Exception:
        sys.exit(1)
