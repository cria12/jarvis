"""A faixa do teleponto: janela fina no topo do ecrã, junto à câmara.

Corre num PROCESSO À PARTE (ver core/teleponto.py::Faixa) e recebe ordens
por linhas JSON na entrada padrão:
    {"roteiro": "...", "modo": "voz"|"fixa"}   o guião (a primeira linha)
    {"falado": "..."}                           uma frase que o JARVIS ouviu
    {"fechar": true}
Quando a entrada fecha (o JARVIS saiu), a faixa fecha também.

ESCONDIDA DA GRAVAÇÃO: SetWindowDisplayAffinity com WDA_EXCLUDEFROMCAPTURE
(Windows 10 2004+). A faixa está no ecrã para quem lê, mas a captura de ecrã,
o OBS e a partilha de ecrã veem através dela. Em Windows mais antigos cai
para WDA_MONITOR, que a mostra preta na captura — pior, mas não revela o
guião.

Teclas (com um clique na faixa para lhe dar o foco): espaço pausa, setas
↑/↓ mudam a velocidade, ←/→ andam uma palavra, F troca voz/fixa, Esc fecha.
Clique simples: pausa/continua.
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time

from core.teleponto import EstadoFaixa

WDA_MONITOR = 0x01
WDA_EXCLUDEFROMCAPTURE = 0x11
GA_ROOT = 2

LARGURA = 0.62          # da largura do ecrã
ALTURA = 118
FONTE = ("Segoe UI", 24)
QUADRO_MS = 40
MARGEM_TOPO = 10        # px: onde fica a linha que se está a ler


def esconder_da_captura(hwnd: int) -> str:
    """Pede ao Windows para tirar a janela das capturas. Devolve o que valeu."""
    if sys.platform != "win32":
        return "nenhum"
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    raiz = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    if user32.SetWindowDisplayAffinity(raiz, WDA_EXCLUDEFROMCAPTURE):
        return "excluida"
    if user32.SetWindowDisplayAffinity(raiz, WDA_MONITOR):
        return "preta"
    return "nenhum"


def _ler_entrada(fila: "queue.Queue") -> None:
    fluxo = sys.stdin.buffer if sys.stdin is not None else None
    if fluxo is None:
        fila.put({"fechar": True})
        return
    for linha in fluxo:
        try:
            msg = json.loads(linha.decode("utf-8"))
        except ValueError:
            continue
        if isinstance(msg, dict):
            fila.put(msg)
    fila.put({"fechar": True})              # o JARVIS fechou a entrada


class JanelaFaixa:
    def __init__(self, estado: EstadoFaixa, fila: "queue.Queue"):
        import tkinter as tk

        self.tk = tk
        self.estado = estado
        self.fila = fila
        self.raiz = tk.Tk()
        r = self.raiz
        r.title("Teleponto")
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        try:
            r.attributes("-alpha", 0.92)
        except Exception:
            pass
        largura = int(r.winfo_screenwidth() * LARGURA)
        x = (r.winfo_screenwidth() - largura) // 2
        r.geometry(f"{largura}x{ALTURA}+{x}+0")
        r.configure(bg="#05080d")

        self.texto = tk.Text(r, bg="#05080d", fg="#5d6b78", font=FONTE, wrap="word",
                             bd=0, highlightthickness=0, padx=18, pady=8, cursor="hand2")
        self.texto.pack(fill="both", expand=True)
        self.texto.tag_configure("dito", foreground="#3c4752")
        self.texto.tag_configure("atual", foreground="#05080d", background="#4fd6ff")
        self.texto.tag_configure("proximo", foreground="#e8f4ff")
        # Uma marca por palavra: o índice da palavra é o índice da marca.
        self._inicios = []
        for i, p in enumerate(estado.exibidas):
            self._inicios.append(self.texto.index("end-1c"))
            self.texto.insert("end", p + " ")
        self.texto.configure(state="disabled")

        self.aviso = tk.Label(r, text="", bg="#05080d", fg="#e8b53a",
                              font=("Segoe UI", 9), anchor="e")
        self.aviso.place(relx=1.0, rely=1.0, anchor="se", x=-8, y=-2)
        fechar = tk.Label(r, text="✕", bg="#05080d", fg="#5d6b78",
                          font=("Segoe UI", 11), cursor="hand2")
        fechar.place(relx=1.0, y=2, anchor="ne", x=-6)
        fechar.bind("<Button-1>", lambda _e: self.sair())

        self.texto.bind("<Button-1>", self._clique)
        for tecla, acao in (("<space>", self._pausar), ("<Escape>", lambda _e: self.sair()),
                            ("<Up>", lambda _e: self._vel(1.15)),
                            ("<Down>", lambda _e: self._vel(1 / 1.15)),
                            ("<Left>", lambda _e: self._mover(-1)),
                            ("<Right>", lambda _e: self._mover(1)),
                            ("<f>", self._trocar_modo), ("<F>", self._trocar_modo)):
            r.bind(tecla, acao)

        r.update_idletasks()
        captura = esconder_da_captura(r.winfo_id())
        self._nota_captura = {"excluida": "", "preta": "visível como preto na captura",
                              "nenhum": "ATENÇÃO: visível na captura"}[captura]
        self._t = time.monotonic()
        self._ultima_marcada = -1
        self._atualizar_aviso()
        r.after(QUADRO_MS, self._quadro)

    # --------------------------------------------------------- interação
    def _clique(self, _e=None):
        self.raiz.focus_force()
        self._pausar()
        return "break"

    def _pausar(self, _e=None):
        self.estado.pausada = not self.estado.pausada
        self._atualizar_aviso()

    def _vel(self, fator: float):
        self.estado.acelerar(fator)
        self._atualizar_aviso()

    def _mover(self, n: int):
        self.estado.mover(n)

    def _trocar_modo(self, _e=None):
        self.estado.modo = "fixa" if self.estado.modo == "voz" else "voz"
        self._atualizar_aviso()

    def _atualizar_aviso(self):
        partes = []
        if self.estado.pausada:
            partes.append("PAUSA")
        partes.append("voz" if self.estado.modo == "voz" else
                      f"fixa {self.estado.velocidade * 60:.0f} p/min")
        if self._nota_captura:
            partes.append(self._nota_captura)
        self.aviso.configure(text=" · ".join(partes))

    def sair(self):
        try:
            self.raiz.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------- laço
    def _quadro(self):
        agora = time.monotonic()
        try:
            while True:
                msg = self.fila.get_nowait()
                if msg.get("fechar"):
                    self.sair()
                    return
                if isinstance(msg.get("falado"), str):
                    self.estado.ouvir(msg["falado"], agora)
                if msg.get("modo") in ("voz", "fixa"):
                    self.estado.modo = msg["modo"]
                    self._atualizar_aviso()
        except queue.Empty:
            pass
        self.estado.avancar(agora - self._t)
        self._t = agora
        self._desenhar()
        self.raiz.after(QUADRO_MS, self._quadro)

    def _desenhar(self):
        if not self._inicios:
            return
        i = self.estado.atual
        if i != self._ultima_marcada:
            t = self.texto
            t.tag_remove("dito", "1.0", "end")
            t.tag_remove("atual", "1.0", "end")
            t.tag_remove("proximo", "1.0", "end")
            fim_atual = self._inicios[i + 1] if i + 1 < len(self._inicios) else "end"
            t.tag_add("dito", "1.0", self._inicios[i])
            t.tag_add("atual", self._inicios[i], fim_atual)
            t.tag_add("proximo", fim_atual, "end")
            self._ultima_marcada = i
        # A linha atual sobe até ao topo da faixa (perto da câmara: os olhos
        # não descem). Desliza um pouco a cada quadro em vez de saltar.
        info = self.texto.dlineinfo(self._inicios[i])
        if info is None:
            self.texto.see(self._inicios[i])
            return
        y = info[1]
        if y > MARGEM_TOPO:
            self.texto.yview_scroll(max(1, int((y - MARGEM_TOPO) / 5)), "pixels")
        elif y < 0:
            self.texto.see(self._inicios[i])

    def correr(self):
        self.raiz.mainloop()


def main() -> int:
    fila: "queue.Queue" = queue.Queue()
    threading.Thread(target=_ler_entrada, args=(fila,), daemon=True).start()
    # A primeira mensagem é o guião; sem ele em 10 s não há o que mostrar.
    try:
        primeira = fila.get(timeout=10)
    except queue.Empty:
        return 1
    texto = primeira.get("roteiro") if isinstance(primeira, dict) else None
    if not isinstance(texto, str) or not texto.strip():
        return 1
    estado = EstadoFaixa(texto, modo=str(primeira.get("modo") or "voz"))
    JanelaFaixa(estado, fila).correr()
    return 0


if __name__ == "__main__":
    sys.exit(main())
