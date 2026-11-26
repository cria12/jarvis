"""pcct — controlo remoto do PC Linux (X11) a partir do telemóvel.

    python remoto/pcct/server.py            # ouve em 127.0.0.1:8766

O telemóvel abre a página (index.html, servida também por este processo em
"/") e liga-se a "/ws". Pela mesma ligação WebSocket:

  PC -> telemóvel   imagens JPEG (mensagens binárias) e JSON (texto)
  telemóvel -> PC   eventos JSON: rato, teclado, definições, "ack"

PORQUÊ JPEG POR WEBSOCKET E NÃO WEBRTC: o WebRTC precisava do aiortc + libvpx/
x264 compilados (esta máquina é LFS, sem apt) e de um servidor TURN para
atravessar o Cloudflare Tunnel, que só passa HTTP/WebSocket. JPEG por
WebSocket atravessa o túnel tal como está. A latência fica baixa pelo
controlo de fluxo: cada imagem tem "ack" do telemóvel quando está desenhada,
e só vão a caminho as que a rede aguenta (Janela, até EM_VOO_MAX). Uma rede
lenta baixa os fps em vez de acumular atraso. Só seguem os pedaços do ecrã
que mudaram (ver "captura"), e o limite de fps é o do próprio monitor.

SEGURANÇA: isto dá o teclado e o rato do PC a quem tiver o token. Ouve só
em 127.0.0.1 (o cloudflared liga-se por aí); o token vem de PCCT_TOKEN ou de
data/pcct_token.txt (criado no primeiro arranque, só legível pelo dono).
Ver remoto/pcct/LEIA-ME.md para pôr o Cloudflare Access à frente.
"""
from __future__ import annotations

import asyncio
import hmac
import io
import json
import logging
import os
import secrets
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from pathlib import Path
from typing import Dict, List, Optional, Set

import numpy as np

try:                        # libjpeg-turbo direto do BGRX, sem conversões
    import simplejpeg
except ImportError:         # pragma: no cover
    simplejpeg = None

RAIZ = Path(__file__).resolve().parents[2]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from adapters import x11  # noqa: E402

AQUI = Path(__file__).resolve().parent
PAGINA = AQUI / "index.html"
TOKEN_FICHEIRO = RAIZ / "data" / "pcct_token.txt"
# Ficheiros que a página pede além dela própria (instalar como app).
ESTATICOS = {"/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
             "/icon.svg": ("icon.svg", "image/svg+xml"),
             "/icon-192.png": ("icon-192.png", "image/png"),
             "/icon-512.png": ("icon-512.png", "image/png")}

HOST = os.environ.get("PCCT_HOST", "127.0.0.1")
PORTA = int(os.environ.get("PCCT_PORT", "8766"))
# Origens que podem abrir o WebSocket (o navegador manda sempre "Origin").
ORIGENS = [o.strip() for o in os.environ.get(
    "PCCT_ORIGINS", "https://pcct.example.com,http://127.0.0.1:8766,http://localhost:8766"
).split(",") if o.strip()]

EM_VOO_MAX = 16            # imagens enviadas e ainda sem "ack" (a Janela decide quantas)
FPS_MAX = 120
REFINAR_S = 0.35           # ecrã parado há isto: manda a zona mexida com mais qualidade
SCROLL_PASSO = 40.0        # deltaY (px do telemóvel) por "clique" da roda
TENTATIVAS_MAX = 5         # tokens errados por IP em 10 min

log = logging.getLogger("pcct")

TECLAS = {
    "Backspace": "BackSpace", "Enter": "Return", "Tab": "Tab", "Escape": "Escape",
    "Esc": "Escape", "Delete": "Delete", "Insert": "Insert", "Home": "Home",
    "End": "End", "PageUp": "Prior", "PageDown": "Next", " ": "space",
    "Space": "space", "ArrowLeft": "Left", "ArrowRight": "Right", "ArrowUp": "Up",
    "ArrowDown": "Down", "Super": "Super_L", "Meta": "Super_L", "OS": "Super_L",
    "ContextMenu": "Menu", "PrintScreen": "Print", "CapsLock": "Caps_Lock",
    **{f"F{n}": f"F{n}" for n in range(1, 13)},
}
MODIFICADORES = {"ctrl": "Control_L", "control": "Control_L", "alt": "Alt_L",
                 "shift": "Shift_L", "super": "Super_L", "meta": "Super_L",
                 "win": "Super_L", "altgr": "ISO_Level3_Shift"}
BOTOES = {"left": 1, "middle": 2, "right": 3}
JARVIS_URL = os.environ.get("PCCT_JARVIS_URL", "http://127.0.0.1:8765").rstrip("/")

# Qualidade automática: o tempo entre mandar uma imagem e o "ack" dela é o
# que o telemóvel sente. Acima de LENTO_MS desce a qualidade (e depois a
# largura); abaixo de RAPIDO_MS volta a subir até ao que o utilizador pediu.
LENTO_MS = 280.0
RAPIDO_MS = 110.0
QUALIDADE_MIN = 30
LARGURAS = (640, 854, 1024, 1280, 1600, 1920, 2560, 3840)


# ------------------------------------------------------------------ token
def carregar_token() -> str:
    t = os.environ.get("PCCT_TOKEN", "").strip()
    if t:
        return t
    if TOKEN_FICHEIRO.is_file():
        t = TOKEN_FICHEIRO.read_text(encoding="utf-8").strip()
        if t:
            return t
    TOKEN_FICHEIRO.parent.mkdir(parents=True, exist_ok=True)
    t = secrets.token_urlsafe(24)
    fd = os.open(TOKEN_FICHEIRO, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(t + "\n")
    return t


_falhas: Dict[str, List[float]] = {}


def bloqueado(ip: str) -> bool:
    agora = time.time()
    lista = [t for t in _falhas.get(ip, []) if agora - t < 600]
    _falhas[ip] = lista
    return len(lista) >= TENTATIVAS_MAX


# ------------------------------------------------------------------ teclas
def traduzir_tecla(key: str) -> Optional[str]:
    """Nome de tecla do navegador (KeyboardEvent.key) -> keysym do X.
    None = é texto (um caractere), vai por x11.digitar."""
    if key in TECLAS:
        return TECLAS[key]
    if len(key) == 1:
        return None
    return key            # já é um keysym do X ("Super_L", "XF86AudioPlay")


def combinacao(teclas: List[str]) -> List[str]:
    """["ctrl", "c"] -> ["Control_L", "c"]. Letras em minúscula: Ctrl+C e
    Ctrl+Shift+C são coisas diferentes, e o Shift tem de vir na lista."""
    saida = []
    for t in teclas:
        t = str(t)
        if t.lower() in MODIFICADORES:
            saida.append(MODIFICADORES[t.lower()])
        elif len(t) == 1:
            saida.append(t.lower() if t.isalpha() else t)
        else:
            saida.append(traduzir_tecla(t) or t)
    return saida


# ------------------------------------------------------------------ ações
def ler_clipboard(timeout: float = 3.0) -> Optional[str]:
    """A CLIPBOARD do X por um Tk de vida curta num processo à parte (esta
    máquina não tem xclip/xsel; o Tk não pode nascer numa thread)."""
    import subprocess

    amb = os.environ.copy()
    tk = os.path.expanduser("~/.local/tk-8.6.16/lib/tk8.6")
    if os.path.isdir(tk):
        amb.setdefault("TK_LIBRARY", tk)
    try:
        r = subprocess.run([sys.executable, "-c",
                            "import tkinter as t\nr=t.Tk();r.withdraw()\n"
                            "try:\n print(r.clipboard_get(),end='')\n"
                            "except Exception:\n pass"],
                           capture_output=True, text=True, timeout=timeout, env=amb)
    except Exception:
        return None
    return r.stdout if r.returncode == 0 else None


def media(acao: str) -> dict:
    """Volume pelo PipeWire (wpctl) e leitor pelo MPRIS, como a pílula."""
    from adapters.sistema import Sistema

    si = Sistema()
    if acao in ("vol_up", "vol_down", "mute"):
        atual = si.volume() or (50, False)
        if acao == "mute":
            si.definir_mudo(not atual[1])
        else:
            si.definir_volume(max(0, min(100, atual[0] + (5 if acao == "vol_up" else -5))))
    elif acao in ("alternar", "seguinte", "anterior"):
        from adapters.media import controlar_ou_teclar

        controlar_ou_teclar(acao)
    else:
        raise ValueError(f"ação de média desconhecida: {acao}")
    vol = si.volume() or (None, None)
    return {"type": "media", "volume": vol[0], "mudo": vol[1]}


def perguntar_ao_jarvis(texto: str, limite_s: float = 40.0) -> str:
    """O /api/falar do JARVIS deste PC (pelo localhost não pede token)."""
    import urllib.request

    corpo = json.dumps({"texto": texto[:500], "falar": False, "limite_s": limite_s}).encode()
    pedido = urllib.request.Request(f"{JARVIS_URL}/api/falar", data=corpo, method="POST",
                                    headers={"content-type": "application/json",
                                             "user-agent": "pcct/1"})
    with urllib.request.urlopen(pedido, timeout=limite_s + 10) as r:
        d = json.loads(r.read().decode("utf-8"))
    if not d.get("ok", True):
        raise RuntimeError(d.get("erro") or "o JARVIS não respondeu")
    return str(d.get("texto") or "").strip() or "(sem resposta)"


def bloquear_ecra() -> None:
    import shutil
    import subprocess

    for cmd in (["xflock4"], ["xdg-screensaver", "lock"], ["loginctl", "lock-session"]):
        if shutil.which(cmd[0]):
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return
    raise RuntimeError("não há comando para bloquear o ecrã")


class Adaptador:
    """Qualidade automática a partir do tempo até ao "ack" de cada imagem."""

    def __init__(self, qualidade: int, largura: int) -> None:
        self.alvo_q, self.alvo_w = qualidade, largura
        self.q, self.w = qualidade, largura
        self.media_ms: Optional[float] = None
        self.ultimo_ajuste = 0.0

    def pedir(self, qualidade: int, largura: int) -> None:
        self.alvo_q, self.alvo_w = qualidade, largura
        self.q, self.w = min(self.q, qualidade), min(self.w, largura)

    def medir(self, ms: float, agora: Optional[float] = None) -> bool:
        """Junta uma medida. True se a qualidade ou a largura mudou."""
        self.media_ms = ms if self.media_ms is None else self.media_ms * 0.8 + ms * 0.2
        agora = time.monotonic() if agora is None else agora
        if agora - self.ultimo_ajuste < 1.0:
            return False
        antes = (self.q, self.w)
        if self.media_ms > LENTO_MS:
            if self.q > QUALIDADE_MIN:
                self.q = max(QUALIDADE_MIN, self.q - 10)
            else:
                menores = [l for l in LARGURAS if l < self.w]
                if menores:
                    self.w = menores[-1]
        elif self.media_ms < RAPIDO_MS:
            if self.w < self.alvo_w:
                self.w = min(self.alvo_w, next((l for l in LARGURAS if l > self.w), self.alvo_w))
            elif self.q < self.alvo_q:
                self.q = min(self.alvo_q, self.q + 5)
        if (self.q, self.w) != antes:
            self.ultimo_ajuste = agora
            return True
        return False


# ------------------------------------------------------------------ captura
# Cada mensagem binária leva só os pedaços do ecrã que mudaram (remendos JPEG):
#   "PC" | versão u8 | flags u8 (1 = ecrã novo) | largura u16 | altura u16 | n u16
#   n × ( x u16 | y u16 | w u16 | h u16 | bytes u32 | JPEG )      (little-endian)
# A página desenha cada remendo por cima do anterior. Escrever um cursor ou
# mexer numa janela manda poucos KB em vez do ecrã inteiro, e os remendos
# grandes partem-se em faixas comprimidas em paralelo (o Pillow e o libjpeg-
# turbo largam o GIL), por isso o ecrã inteiro a 1920 sai em ~3 ms.
CABECALHO = struct.Struct("<2sBBHHH")
REMENDO = struct.Struct("<HHHHI")
ALINHAR = 16             # px de destino (blocos do JPEG 4:2:0)
FAIXA = 192              # altura máx. (px de destino) de cada pedaço comprimido
ZONAS_MAX = 6            # mais do que isto junta tudo num retângulo
JUNTAR_PX = 48           # linhas mudadas a menos disto ficam no mesmo remendo
_CODIF = ThreadPoolExecutor(max_workers=max(2, min(8, (os.cpu_count() or 4) // 2)),
                            thread_name_prefix="pcct-jpeg")


def zonas_mudadas(atual, anterior, w: int, h: int) -> List[tuple]:
    """Retângulos (x0, y0, x1, y1), em px do ecrã, onde as duas imagens BGRX diferem."""
    a = np.frombuffer(atual, np.uint32, w * h).reshape(h, w)
    b = np.frombuffer(anterior, np.uint32, w * h).reshape(h, w)
    d = a != b
    linhas = np.flatnonzero(d.any(axis=1))
    if linhas.size == 0:
        return []
    quebras = np.flatnonzero(np.diff(linhas) > JUNTAR_PX)
    inicios = np.r_[linhas[0], linhas[quebras + 1]]
    fins = np.r_[linhas[quebras], linhas[-1]]
    zonas = []
    for y0, y1 in zip(inicios.tolist(), fins.tolist()):
        cols = np.flatnonzero(d[y0:y1 + 1].any(axis=0))
        zonas.append((int(cols[0]), y0, int(cols[-1]) + 1, y1 + 1))
    if len(zonas) > ZONAS_MAX:
        zonas = [(min(z[0] for z in zonas), zonas[0][1], max(z[2] for z in zonas), zonas[-1][3])]
    return zonas


def _jpeg(arr, qualidade: int) -> bytes:
    """BGRX (numpy h×w×4) -> JPEG."""
    q = max(20, min(95, int(qualidade)))
    if simplejpeg is not None:
        return simplejpeg.encode_jpeg(arr, q, "BGRX", "420", True)
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(arr[:, :, 2::-1])).save(
        buf, "JPEG", quality=q, subsampling=2)
    return buf.getvalue()


def _pedacos(zonas, w: int, h: int, tw: int, th: int) -> List[tuple]:
    """Zonas do ecrã -> retângulos de destino alinhados, partidos em faixas."""
    s = tw / w
    out = []
    for x0, y0, x1, y1 in zonas:
        tx0 = int(x0 * s) // ALINHAR * ALINHAR
        ty0 = int(y0 * s) // ALINHAR * ALINHAR
        tx1 = min(tw, -(-int(np.ceil(x1 * s)) // ALINHAR) * ALINHAR)
        ty1 = min(th, -(-int(np.ceil(y1 * s)) // ALINHAR) * ALINHAR)
        for fy in range(ty0, ty1, FAIXA):
            out.append((tx0, fy, tx1, min(ty1, fy + FAIXA)))
    return out


def codificar(raw, w: int, h: int, zonas, largura_max: int, qualidade: int,
              novo: bool) -> bytes:
    """Monta a mensagem binária com os remendos das zonas (no tamanho de envio)."""
    from PIL import Image

    tw = w if not largura_max or w <= largura_max else int(largura_max)
    th = h if tw == w else max(1, round(h * tw / w))
    pedacos = _pedacos(zonas, w, h, tw, th)
    if tw == w:
        full = np.frombuffer(raw, np.uint8, w * h * 4).reshape(h, w, 4)

        def um(p):
            x0, y0, x1, y1 = p
            return _jpeg(full[y0:y1, x0:x1], qualidade)
    else:
        # BGRX lido como RGBX: a ordem dos canais não importa para reduzir, e
        # RGBX (não RGBA) porque o 4.º byte do X11 é 0 e o Pillow, num RGBA,
        # trataria isso como transparência e escurecia tudo.
        img = Image.frombuffer("RGBX", (w, h), raw, "raw", "RGBX", 0, 1)
        s = w / tw

        def um(p):
            x0, y0, x1, y1 = p
            box = (x0 * s, y0 * s, min(w, x1 * s), min(h, y1 * s))
            return _jpeg(np.asarray(img.resize((x1 - x0, y1 - y0), Image.BILINEAR, box=box)),
                         qualidade)
    if len(pedacos) > 1:
        dados = list(_CODIF.map(um, pedacos))
    else:
        dados = [um(p) for p in pedacos]
    partes = [CABECALHO.pack(b"PC", 1, 1 if novo else 0, tw, th, len(pedacos))]
    for (x0, y0, x1, y1), jpg in zip(pedacos, dados):
        partes.append(REMENDO.pack(x0, y0, x1 - x0, y1 - y0, len(jpg)))
        partes.append(jpg)
    return b"".join(partes)


class Janela:
    """Quantas imagens podem ir a caminho sem "ack". Cresce enquanto a
    latência fica perto da mínima (a rede aguenta mais), encolhe quando
    sobe (as imagens estão a fazer fila)."""

    def __init__(self) -> None:
        self.n = 2
        self.base: Optional[float] = None
        self.t_base = 0.0
        self.ultimo = 0.0

    def medir(self, ms: float, cheia: bool, agora: Optional[float] = None) -> None:
        agora = time.monotonic() if agora is None else agora
        if self.base is None or ms < self.base or agora - self.t_base > 10.0:
            self.base, self.t_base = ms, agora
        if agora - self.ultimo < 0.25:
            return
        if ms > self.base * 2 + 60:
            self.n = max(1, self.n - 1)
            self.ultimo = agora
        elif cheia and ms < self.base * 1.5 + 30:
            self.n = min(EM_VOO_MAX, self.n + 1)
            self.ultimo = agora


class Captura:
    """mss numa thread só desta ligação (o mss não se partilha entre
    threads); a compressão vai para as threads de _CODIF."""

    def __init__(self) -> None:
        self.exe = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcct-cap")
        self._mss = None
        self._ultimo = None          # bytes BGRX da última imagem enviada
        self._tam = (0, 0, -1, 0)    # (w, h, monitor, largura de envio) dessa imagem
        self.sujo: Optional[list] = None   # zona mandada com qualidade baixa

    def _m(self):
        if self._mss is None:
            import mss

            self._mss = (getattr(mss, "MSS", None) or mss.mss)()
        return self._mss

    def monitores(self) -> List[dict]:
        return [{"i": i, "x": m["left"], "y": m["top"], "w": m["width"], "h": m["height"]}
                for i, m in enumerate(self._m().monitors)]

    def imagem(self, monitor: int, largura_max: int, qualidade: int,
               forcar: bool) -> Optional[bytes]:
        """Mensagem com o que mudou desde a última, ou None se nada mudou."""
        m = self._m()
        mons = m.monitors
        mon = mons[monitor] if 0 <= monitor < len(mons) else mons[1 if len(mons) > 1 else 0]
        cru = m.grab(mon)
        w, h = cru.size
        raw = cru.raw
        # Largura de envio diferente (a qualidade automática mudou-a) = ecrã
        # novo: a página recomeça a imagem nesse tamanho e precisa dela toda,
        # senão ficava preta com só os remendos por cima.
        tw = w if not largura_max or w <= largura_max else int(largura_max)
        chave = (w, h, monitor, tw)
        novo = forcar or self._ultimo is None or self._tam != chave
        zonas = [(0, 0, w, h)] if novo else zonas_mudadas(raw, self._ultimo, w, h)
        if not zonas:
            return None
        self._ultimo, self._tam = raw, chave
        if novo:
            self.sujo = None
        self._sujar(zonas)
        return codificar(raw, w, h, zonas, largura_max, qualidade, novo)

    def _sujar(self, zonas) -> None:
        x0 = min(z[0] for z in zonas); y0 = min(z[1] for z in zonas)
        x1 = max(z[2] for z in zonas); y1 = max(z[3] for z in zonas)
        if self.sujo is None:
            self.sujo = [x0, y0, x1, y1]
        else:
            s = self.sujo
            self.sujo = [min(s[0], x0), min(s[1], y0), max(s[2], x1), max(s[3], y1)]

    def refinar(self, largura_max: int, qualidade: int) -> Optional[bytes]:
        """Ecrã parado: volta a mandar a zona que mudou, agora nítida."""
        if self.sujo is None or self._ultimo is None:
            return None
        w, h, _, tw = self._tam
        zona, self.sujo = tuple(self.sujo), None
        return codificar(self._ultimo, w, h, [zona], tw, qualidade, False)

    def fechar(self) -> None:
        def _f():
            if self._mss is not None:
                self._mss.close()
        try:
            self.exe.submit(_f).result(timeout=2)
        except Exception:
            pass
        self.exe.shutdown(wait=False)


# Uma só thread para TODO o input: a ordem dos eventos é a ordem das teclas.
_INPUT = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcct-input")
# O Computer Use (localizar + clicar + confirmar) numa fila só dele.
_CU = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pcct-cu")


class Sessao:
    def __init__(self, ws, cap: Captura) -> None:
        self.ws = ws
        self.cap = cap
        self.monitor = 1
        self.largura_max = 1920
        self.qualidade = 60
        self.fps = FPS_MAX
        self.em_voo = 0
        self.forcar = True
        self.acordar = asyncio.Event()
        self.botoes: Set[int] = set()
        self.scroll_y = 0.0
        self.scroll_x = 0.0
        self.mons: List[dict] = []
        self.cursor = (-1.0, -1.0)
        self.fila: "asyncio.Queue[dict]" = asyncio.Queue(maxsize=2000)
        self.auto = True
        self.adapt = Adaptador(self.qualidade, self.largura_max)
        self.enviados: List[float] = []      # quando saiu cada imagem ainda sem ack
        self.janela = Janela()
        self.mudou_em = time.monotonic()      # última vez que o ecrã mudou

    def efetivo(self):
        """(qualidade, largura) que vão mesmo para o JPEG."""
        if self.auto:
            return self.adapt.q, self.adapt.w
        return self.qualidade, self.largura_max

    # --- coordenadas
    def _mon(self) -> dict:
        if 0 <= self.monitor < len(self.mons):
            return self.mons[self.monitor]
        return self.mons[0]

    def absoluto(self, fx: float, fy: float):
        m = self._mon()
        fx = min(max(float(fx), 0.0), 1.0)
        fy = min(max(float(fy), 0.0), 1.0)
        return (m["x"] + min(int(fx * m["w"]), m["w"] - 1),
                m["y"] + min(int(fy * m["h"]), m["h"] - 1))

    def fracao(self, x: int, y: int):
        m = self._mon()
        return ((x - m["x"]) / max(1, m["w"]), (y - m["y"]) / max(1, m["h"]))

    # --- input (corre na thread _INPUT)
    def aplicar(self, ev: dict) -> None:
        tipo = ev.get("type")
        if tipo == "mousemove":
            x11.mover(*self.absoluto(ev.get("x", 0), ev.get("y", 0)))
        elif tipo in ("click", "dblclick"):
            if "x" in ev and "y" in ev:
                x11.mover(*self.absoluto(ev["x"], ev["y"]))
                time.sleep(0.01)
            b = BOTOES.get(str(ev.get("button", "left")), 1)
            for _ in range(2 if tipo == "dblclick" or ev.get("double") else 1):
                x11.botao(b, True)
                x11.botao(b, False)
                time.sleep(0.03)
        elif tipo in ("mousedown", "mouseup"):
            b = BOTOES.get(str(ev.get("button", "left")), 1)
            if "x" in ev and "y" in ev:
                x11.mover(*self.absoluto(ev["x"], ev["y"]))
            x11.botao(b, tipo == "mousedown")
            (self.botoes.add if tipo == "mousedown" else self.botoes.discard)(b)
        elif tipo == "scroll":
            self.scroll_y += float(ev.get("deltaY", 0) or 0)
            self.scroll_x += float(ev.get("deltaX", 0) or 0)
            for eixo, mais, menos in (("y", 5, 4), ("x", 7, 6)):
                acc = self.scroll_y if eixo == "y" else self.scroll_x
                n = int(acc / SCROLL_PASSO)
                if n:
                    b = mais if n > 0 else menos
                    for _ in range(min(abs(n), 30)):
                        x11.botao(b, True)
                        x11.botao(b, False)
                    acc -= n * SCROLL_PASSO
                    if eixo == "y":
                        self.scroll_y = acc
                    else:
                        self.scroll_x = acc
        elif tipo == "keydown":
            key = str(ev.get("key", ""))
            mods = [m for m in ("ctrl", "alt", "shift", "super") if ev.get(m)]
            if mods:
                x11.teclar_keysyms(combinacao(mods + [key]))
                return
            ks = traduzir_tecla(key)
            if ks is None:
                x11.digitar(key, quebra_com_shift=False)
            elif key:
                x11.teclar_keysyms([ks])
        elif tipo == "text":
            texto = str(ev.get("text", ""))[:2000]
            if texto:
                x11.digitar(texto, quebra_com_shift=False)
        elif tipo == "combo":
            teclas = [str(t) for t in (ev.get("keys") or [])][:6]
            if teclas:
                x11.teclar_keysyms(combinacao(teclas))

    def largar_tudo(self) -> None:
        for b in list(self.botoes):
            try:
                x11.botao(b, False)
            except Exception:
                pass
        self.botoes.clear()


async def _enviar_json(ws, obj: dict) -> None:
    await ws.send(json.dumps(obj, separators=(",", ":")))


async def laco_imagens(s: Sessao) -> None:
    laco = asyncio.get_running_loop()
    while True:
        t0 = time.perf_counter()
        if s.em_voo >= s.janela.n:
            s.acordar.clear()
            try:
                await asyncio.wait_for(s.acordar.wait(), 2.0)
            except asyncio.TimeoutError:
                s.em_voo = 0          # um "ack" perdido não pára o vídeo
                s.enviados.clear()
            continue
        forcar, s.forcar = s.forcar, False
        q, w = s.efetivo()
        msg = await laco.run_in_executor(s.cap.exe, s.cap.imagem, s.monitor, w, q, forcar)
        agora = time.monotonic()
        if msg is not None:
            s.mudou_em = agora
        elif agora - s.mudou_em > REFINAR_S and s.cap.sujo is not None and q < 85:
            # Parou: a zona que mexeu vai outra vez, nítida (o texto lê-se bem).
            msg = await laco.run_in_executor(s.cap.exe, s.cap.refinar, w, max(q, min(90, q + 25)))
        if msg is not None:
            s.em_voo += 1
            s.enviados.append(time.perf_counter())
            await s.ws.send(msg)
        x, y = await laco.run_in_executor(_INPUT, x11.posicao_do_rato)
        c = s.fracao(x, y)
        if abs(c[0] - s.cursor[0]) > 1e-4 or abs(c[1] - s.cursor[1]) > 1e-4:
            s.cursor = c
            await _enviar_json(s.ws, {"type": "cursor", "x": round(c[0], 5), "y": round(c[1], 5)})
        espera = 1.0 / max(1, s.fps) - (time.perf_counter() - t0)
        if msg is None:
            # Nada de novo. Se mudou há pouco, a próxima imagem do monitor vem
            # aí (a 100 Hz, de 10 em 10 ms): espreitar já. Parado há mais
            # tempo: espreitar menos vezes para não gastar CPU.
            parado = agora - s.mudou_em
            espera = 0.002 if parado < 0.3 else 0.008 if parado < 1.0 else 0.02
        if espera > 0:
            await asyncio.sleep(espera)


async def laco_input(s: Sessao) -> None:
    laco = asyncio.get_running_loop()
    while True:
        ev = await s.fila.get()
        # Rato: dos movimentos seguidos que estão na fila, só conta o último.
        while ev.get("type") == "mousemove" and not s.fila.empty():
            prox = s.fila.get_nowait()
            if prox.get("type") != "mousemove":
                await laco.run_in_executor(_INPUT, s.aplicar, ev)
                ev = prox
                break
            ev = prox
        try:
            await laco.run_in_executor(_INPUT, s.aplicar, ev)
        except Exception as exc:
            log.warning("evento %s falhou: %s", ev.get("type"), exc)
            try:
                await _enviar_json(s.ws, {"type": "erro", "erro": str(exc)[:200]})
            except Exception:
                pass


def _ip(ws) -> str:
    h = ws.request.headers if ws.request else {}
    return (h.get("CF-Connecting-IP") or h.get("X-Forwarded-For", "").split(",")[0].strip()
            or (ws.remote_address[0] if ws.remote_address else "?"))


def _hello(s: "Sessao") -> dict:
    return {"type": "hello", "monitors": s.mons, "monitor": s.monitor,
            "maxWidth": s.largura_max, "quality": s.qualidade, "fps": s.fps, "auto": s.auto}


async def _acao(ws, ev: dict) -> None:
    """Pedidos que demoram (clipboard, JARVIS): fora do laço de mensagens,
    para o rato não esperar por eles. A resposta leva o "id" do pedido."""
    tipo, rid = ev.get("type"), ev.get("id")
    laco = asyncio.get_running_loop()
    try:
        if tipo == "clip_get":
            texto = await laco.run_in_executor(None, ler_clipboard)
            r = {"type": "clip", "text": (texto or "")[:100_000], "ok": texto is not None}
        elif tipo == "media":
            # Na thread do input: dois toques seguidos no volume não se atropelam
            # (lidos ao mesmo tempo, o 2.º desfazia o 1.º).
            r = await laco.run_in_executor(_INPUT, media, str(ev.get("action", "")))
        elif tipo == "computer_use":
            # core/computer_use.py: localizar no ecrã, clicar com o rato suave,
            # confirmar. Numa thread própria (o OCR demora) e uma de cada vez.
            cmd = ev.get("cmd")
            if not isinstance(cmd, dict):
                raise ValueError("falta cmd")
            from core import computer_use

            r = {"type": "computer_use",
                 "resultado": await laco.run_in_executor(_CU, computer_use.executar, cmd)}
        elif tipo == "jarvis":
            pergunta = str(ev.get("text", "")).strip()
            if not pergunta:
                raise ValueError("sem texto")
            r = {"type": "jarvis", "text": await laco.run_in_executor(None, perguntar_ao_jarvis, pergunta)}
        else:
            await laco.run_in_executor(None, bloquear_ecra)
            r = {"type": "lock", "ok": True}
    except Exception as exc:
        log.warning("%s falhou: %s", tipo, exc)
        r = {"type": "erro", "erro": f"{tipo}: {exc}"[:200], "para": tipo}
    r["id"] = rid
    try:
        await _enviar_json(ws, r)
    except Exception:
        pass


async def atender(ws, token: str) -> None:
    ip = _ip(ws)
    if bloqueado(ip):
        await ws.close(4429, "demasiadas tentativas")
        return
    try:
        primeira = json.loads(await asyncio.wait_for(ws.recv(), 10))
    except Exception:
        await ws.close(4400, "esperava auth")
        return
    if primeira.get("type") != "auth" or not hmac.compare_digest(
            str(primeira.get("token", "")).encode(), token.encode()):
        _falhas.setdefault(ip, []).append(time.time())
        log.warning("token errado de %s", ip)
        await asyncio.sleep(1.0)
        await ws.close(4401, "token inválido")
        return
    log.info("ligado: %s", ip)
    cap = Captura()
    s = Sessao(ws, cap)
    laco = asyncio.get_running_loop()
    s.mons = await laco.run_in_executor(cap.exe, cap.monitores)
    s.monitor = 1 if len(s.mons) > 1 else 0
    for chave, attr in (("monitor", "monitor"), ("maxWidth", "largura_max"),
                        ("quality", "qualidade"), ("fps", "fps")):
        if isinstance(primeira.get(chave), (int, float)):
            setattr(s, attr, int(primeira[chave]))
    if isinstance(primeira.get("auto"), bool):
        s.auto = primeira["auto"]
    s.adapt = Adaptador(s.qualidade, s.largura_max)
    await _enviar_json(ws, _hello(s))
    tarefas = [asyncio.create_task(laco_imagens(s)), asyncio.create_task(laco_input(s))]
    try:
        async for bruto in ws:
            if isinstance(bruto, bytes):
                continue
            try:
                ev = json.loads(bruto)
            except ValueError:
                continue
            tipo = ev.get("type")
            if tipo == "ack":
                cheia = s.em_voo >= s.janela.n
                s.em_voo = max(0, s.em_voo - 1)
                s.acordar.set()
                if s.enviados:
                    ms = (time.perf_counter() - s.enviados.pop(0)) * 1000
                    s.janela.medir(ms, cheia)
                    if s.auto and s.adapt.medir(ms):
                        await _enviar_json(ws, {"type": "auto", "quality": s.adapt.q,
                                                "maxWidth": s.adapt.w,
                                                "ms": round(s.adapt.media_ms or 0)})
            elif tipo == "ping":
                await _enviar_json(ws, {"type": "pong", "t": ev.get("t")})
            elif tipo == "settings":
                if isinstance(ev.get("monitor"), int) and 0 <= ev["monitor"] < len(s.mons):
                    s.monitor = ev["monitor"]
                if isinstance(ev.get("maxWidth"), (int, float)):
                    s.largura_max = max(320, min(3840, int(ev["maxWidth"])))
                if isinstance(ev.get("quality"), (int, float)):
                    s.qualidade = int(ev["quality"])
                if isinstance(ev.get("fps"), (int, float)):
                    s.fps = max(1, min(FPS_MAX, int(ev["fps"])))
                if isinstance(ev.get("auto"), bool):
                    s.auto = ev["auto"]
                s.adapt.pedir(s.qualidade, s.largura_max)
                s.forcar = True
                s.cursor = (-1.0, -1.0)
                await _enviar_json(ws, _hello(s))
            elif tipo in ("clip_get", "media", "jarvis", "lock", "computer_use"):
                asyncio.create_task(_acao(ws, ev))
            elif tipo in ("mousemove", "click", "dblclick", "mousedown", "mouseup",
                          "scroll", "keydown", "text", "combo"):
                try:
                    s.fila.put_nowait(ev)
                except asyncio.QueueFull:
                    pass
    except Exception as exc:
        log.info("ligação caiu (%s): %s", ip, type(exc).__name__)
    finally:
        for t in tarefas:
            t.cancel()
        await laco.run_in_executor(_INPUT, s.largar_tudo)
        cap.fechar()
        log.info("desligado: %s", ip)


def criar_process_request():
    def process_request(conn, request):
        caminho = request.path.split("?")[0]
        if caminho in ("/", "/index.html"):
            r = conn.respond(HTTPStatus.OK, PAGINA.read_text(encoding="utf-8"))
            del r.headers["Content-Type"]      # Headers acumula: tirar o text/plain
            r.headers["Content-Type"] = "text/html; charset=utf-8"
            r.headers["Cache-Control"] = "no-cache"
            return r
        if caminho == "/saude":
            return conn.respond(HTTPStatus.OK, "ok\n")
        if caminho in ESTATICOS:
            nome, tipo = ESTATICOS[caminho]
            ficheiro = AQUI / nome
            if not ficheiro.is_file():
                return conn.respond(HTTPStatus.NOT_FOUND, "não existe\n")
            from websockets.datastructures import Headers
            from websockets.http11 import Response

            corpo = ficheiro.read_bytes()
            return Response(200, "OK", Headers([("Content-Type", tipo),
                                                ("Content-Length", str(len(corpo))),
                                                ("Cache-Control", "max-age=86400")]), corpo)
        if caminho != "/ws":
            return conn.respond(HTTPStatus.NOT_FOUND, "não existe\n")
        origem = request.headers.get("Origin")
        # A própria página servida por este processo (mesmo Host) passa sempre.
        mesma = origem and origem.split("://", 1)[-1] == request.headers.get("Host", "")
        if origem and not mesma and "*" not in ORIGENS and origem not in ORIGENS:
            log.warning("origem recusada: %s", origem)
            return conn.respond(HTTPStatus.FORBIDDEN, "origem não autorizada\n")
        return None
    return process_request


async def principal() -> None:
    from websockets.asyncio.server import serve

    if not x11.disponivel():
        raise SystemExit("sem X11: corre isto dentro da sessão gráfica (DISPLAY=:0)")
    token = carregar_token()
    async with serve(lambda ws: atender(ws, token), HOST, PORTA,
                     process_request=criar_process_request(), max_size=2 ** 20,
                     compression=None, ping_interval=20, ping_timeout=20) as srv:
        log.info("pcct a ouvir em http://%s:%d  (token em %s)", HOST, PORTA,
                 "PCCT_TOKEN" if os.environ.get("PCCT_TOKEN") else TOKEN_FICHEIRO)
        await srv.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(principal())
    except KeyboardInterrupt:
        pass
