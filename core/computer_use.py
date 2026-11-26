# -*- coding: utf-8 -*-
"""Computer Use calibrado: o JARVIS mexe no rato e no teclado deste PC (X11)
a partir de ordens estruturadas: do telemóvel (pcct), da API web, ou de voz.

    {"action": "click_element", "target_description": "Botão Enviar",
     "coordinates": {"x": 0.45, "y": 0.82}, "verify_success": true}

O CICLO VER -> AGIR -> CONFIRMAR
  1. Captura (mss, ~2 ms o ecrã inteiro; uma região ainda menos).
  2. Encontrar o alvo: primeiro a árvore de acessibilidade (AT-SPI, posição
     exata do controlo), depois OCR (Tesseract, caixa de cada palavra): na
     região à volta da dica de coordenadas, depois na janela ativa, por fim
     no ecrã todo. Uma etiqueta sozinha (um botão) ganha à mesma palavra no
     meio de uma frase.
  3. Agir com movimento suave (easing) até ao alvo; um salto instantâneo do
     ponteiro é ignorado por algumas apps (hover, menus que abrem ao passar).
  4. Confirmar: nova captura da zona do alvo. Se nada mudou (nem a zona nem
     a janela ativa), volta a localizar o elemento e repete, no máximo 2 vezes.

COORDENADAS
  O telemóvel e a API falam em frações (0.0 a 1.0) do ecrã principal; aqui
  viram px: alvo_x = mon_x + int(x * largura) + dx, idem para y. dx/dy (e
  uma escala, para servidores X com desvio proporcional) saem da calibração
  (`python jarvis.py --calibrate`), guardada em data/computer_use_calibracao.json.
  No X11 as coordenadas do XTest e as do mss são os mesmos px físicos; o
  "DPI scaling" (Xft.dpi) só muda o tamanho do texto das apps, não o mapa.
  Por isso a calibração quase sempre dá 0, e serve para o provar.

TRAVAS
  - Fail-safe: o ponteiro no canto superior esquerdo (0, 0) pára tudo na
    hora, mesmo a meio de um movimento ou de um arrastar.
  - Intervalo mínimo entre ações (0,1 s) e no máximo 120 ações por minuto.
  - Nunca clica no que gasta dinheiro ou não tem volta ("comprar", "pagar
    agora", "finalizar compra", "esvaziar lixo", "formatar"…), confirme-o o
    texto do elemento ou a descrição pedida. Enviar/publicar/apagar passam,
    porque o comando é explícito e autenticado (por voz continuam proibidos).

PORQUÊ XTEST E NÃO PyAutoGUI/xdotool: o adapters/x11.py já fala com o X por
ctypes (o mesmo do pcct e do ditado), escreve acentos e qualquer Unicode, e
esta máquina (LFS) não tem o PyAutoGUI nem o xdotool.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

RAIZ = Path(__file__).resolve().parents[1]
CALIBRACAO = RAIZ / "data" / "computer_use_calibracao.json"

CANTO_PX = 3                 # fail-safe: x <= 3 e y <= 3
INTERVALO_MIN_S = 0.1
MAX_POR_MINUTO = 120
TENTATIVAS_EXTRA = 2         # re-ajustes depois da primeira ação
REOFFSETS = ((0, 3), (3, -3))   # px, quando o elemento não mudou de sítio
ESPERA_VERIFICAR_S = 0.9     # quanto tempo se espera que o ecrã reaja
MUDANCA_MIN = 0.004          # fração de px da zona que tem de mudar
OCR_REGIAO = (760, 420)      # região (px) à volta da dica onde se faz o OCR
OCR_CONF_MIN = 35
NOTA_MIN = 0.72              # semelhança mínima texto pedido / texto achado

# Palavras que descrevem o TIPO do elemento e não o texto que ele mostra.
GENERICAS = {
    "o", "a", "os", "as", "um", "uma", "no", "na", "em", "de", "do", "da", "the",
    "botao", "botoes", "button", "btn", "campo", "field", "caixa", "box", "icone",
    "icon", "link", "ligacao", "separador", "tab", "menu", "item", "opcao",
    "option", "texto", "text", "elemento", "clica", "clicar", "carrega", "carregar",
    "escrito", "que", "diz", "chamado",
}

TECLAS = {
    "ctrl": "Control_L", "control": "Control_L", "controlo": "Control_L",
    "alt": "Alt_L", "altgr": "ISO_Level3_Shift", "shift": "Shift_L",
    "super": "Super_L", "win": "Super_L", "meta": "Super_L", "cmd": "Super_L",
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape",
    "tab": "Tab", "backspace": "BackSpace", "apagar": "BackSpace",
    "delete": "Delete", "del": "Delete", "space": "space", "espaco": "space",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "cima": "Up", "baixo": "Down", "esquerda": "Left", "direita": "Right",
    "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "insert": "Insert", "print": "Print", "printscreen": "Print",
    "menu": "Menu", "capslock": "Caps_Lock",
}


class FailSafe(RuntimeError):
    """O ponteiro foi para o canto (0, 0): parar já."""


class Recusado(RuntimeError):
    """Pedido que não se executa (proibido, limite, alvo inválido)."""


# O que o Computer Use nunca clica, nem com ordem explícita: gastar dinheiro
# e o que não tem volta no sistema. É mais curta que a lista da voz
# (adapters/uia.PALAVRAS_PROIBIDAS): aqui o pedido é um comando autenticado
# pelo token, com o alvo escrito por extenso ("Botão Enviar"), por isso
# enviar/publicar/apagar passam; por voz continuam proibidos.
PALAVRAS_DINHEIRO = {
    "comprar", "compre", "compra", "buy", "purchase", "pagar", "pague", "pay",
    "checkout", "encomendar", "encomende", "doar", "donate", "subscrever",
    "subscribe", "formatar", "desinstalar", "uninstall",
}


def proibido(texto: str) -> Optional[str]:
    """A palavra/frase que torna o alvo intocável, ou None."""
    from adapters.uia import FRASES_PROIBIDAS

    n = normalizar(texto)
    if not n:
        return None
    for frase in FRASES_PROIBIDAS:
        if re.search(rf"\b{re.escape(frase)}\b", n):
            return frase
    return next((p for p in n.split() if p in PALAVRAS_DINHEIRO), None)


# ================================================================= ecrã e mapa
@dataclass
class Ecra:
    x: int = 0
    y: int = 0
    largura: int = 1920
    altura: int = 1080
    dpi: float = 96.0
    nome: str = ""


def _xrandr_principal() -> Optional[Ecra]:
    exe = shutil.which("xrandr")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query"], capture_output=True, text=True,
                             timeout=3).stdout
    except Exception:
        return None
    ligados = []
    for linha in out.splitlines():
        m = re.match(r"^(\S+) connected (primary )?(\d+)x(\d+)\+(\d+)\+(\d+)", linha)
        if m:
            ligados.append((bool(m.group(2)), Ecra(int(m.group(5)), int(m.group(6)),
                                                   int(m.group(3)), int(m.group(4)),
                                                   nome=m.group(1))))
    if not ligados:
        return None
    return next((e for prim, e in ligados if prim), ligados[0][1])


def _dpi() -> float:
    exe = shutil.which("xrdb")
    if exe:
        try:
            out = subprocess.run([exe, "-query"], capture_output=True, text=True,
                                 timeout=3).stdout
            m = re.search(r"Xft\.dpi:\s*([\d.]+)", out)
            if m:
                return float(m.group(1))
        except Exception:
            pass
    return 96.0


def detetar_ecra() -> Ecra:
    """O ecrã principal (xrandr) ou, sem xrandr, o 1.º monitor do mss."""
    e = _xrandr_principal()
    if e is None:
        import mss

        with (getattr(mss, "MSS", None) or mss.mss)() as m:
            mon = m.monitors[1] if len(m.monitors) > 1 else m.monitors[0]
            e = Ecra(mon["left"], mon["top"], mon["width"], mon["height"])
    e.dpi = _dpi()
    return e


@dataclass
class Calibracao:
    dx: float = 0.0
    dy: float = 0.0
    escala_x: float = 1.0
    escala_y: float = 1.0
    erro_medio_px: Optional[float] = None
    modo: str = ""
    medido_em: str = ""
    ecra: str = ""

    @classmethod
    def carregar(cls, caminho: Path = CALIBRACAO) -> "Calibracao":
        try:
            d = json.loads(Path(caminho).read_text(encoding="utf-8"))
            return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})
        except Exception:
            return cls()

    def guardar(self, caminho: Path = CALIBRACAO) -> None:
        caminho = Path(caminho)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False),
                           encoding="utf-8")


class Mapa:
    """Frações do ecrã principal <-> px absolutos do X (com a calibração)."""

    def __init__(self, ecra: Ecra, calib: Optional[Calibracao] = None) -> None:
        self.ecra = ecra
        self.calib = calib or Calibracao()

    def px(self, x_pct: float, y_pct: float) -> Tuple[int, int]:
        x_pct, y_pct = float(x_pct), float(y_pct)
        if not (0.0 <= x_pct <= 1.0 and 0.0 <= y_pct <= 1.0):
            raise Recusado(f"coordenadas fora de 0..1: ({x_pct}, {y_pct})")
        e, c = self.ecra, self.calib
        x = e.x + int(x_pct * e.largura * c.escala_x + c.dx)
        y = e.y + int(y_pct * e.altura * c.escala_y + c.dy)
        return self.limitar(x, y)

    def limitar(self, x: int, y: int) -> Tuple[int, int]:
        e = self.ecra
        return (min(max(int(x), e.x), e.x + e.largura - 1),
                min(max(int(y), e.y), e.y + e.altura - 1))

    def fracao(self, x: int, y: int) -> Tuple[float, float]:
        e, c = self.ecra, self.calib
        return (((x - e.x) - c.dx) / (e.largura * c.escala_x),
                ((y - e.y) - c.dy) / (e.altura * c.escala_y))


# ===================================================================== backend
class BackendX11:
    """Os efeitos reais: XTest (adapters/x11.py) e capturas mss."""

    def __init__(self) -> None:
        self._mss = threading.local()

    def posicao(self) -> Tuple[int, int]:
        from adapters import x11
        return x11.posicao_do_rato()

    def mover(self, x: int, y: int) -> None:
        from adapters import x11
        x11.mover(x, y)

    def botao(self, numero: int, baixo: bool) -> None:
        from adapters import x11
        x11.botao(numero, baixo)

    def teclar(self, nomes: Sequence[str]) -> None:
        from adapters import x11
        x11.teclar_keysyms(list(nomes))

    def digitar(self, texto: str) -> None:
        from adapters import x11
        x11.digitar(texto)

    def capturar(self, regiao: Tuple[int, int, int, int]) -> np.ndarray:
        """BGRX (h, w, 4) da região (x, y, w, h)."""
        m = getattr(self._mss, "m", None)
        if m is None:
            import mss
            m = self._mss.m = (getattr(mss, "MSS", None) or mss.mss)()
        # Recortar ao ecrã virtual: uma janela meio fora do ecrã dava BadMatch
        # no XGetImage, e o Xlib mata o processo inteiro (bateria de 26/11).
        tudo = m.monitors[0]
        x0 = max(int(regiao[0]), tudo["left"]); y0 = max(int(regiao[1]), tudo["top"])
        x1 = min(int(regiao[0] + regiao[2]), tudo["left"] + tudo["width"])
        y1 = min(int(regiao[1] + regiao[3]), tudo["top"] + tudo["height"])
        if x1 - x0 < 1 or y1 - y0 < 1:
            return np.zeros((max(1, int(regiao[3])), max(1, int(regiao[2])), 4), np.uint8)
        g = m.grab({"left": x0, "top": y0, "width": x1 - x0, "height": y1 - y0})
        return np.frombuffer(g.raw, np.uint8).reshape(g.size[1], g.size[0], 4)

    def geometria_ativa(self) -> Optional[Tuple[int, int, int, int]]:
        """(x, y, w, h) absolutos da janela ativa (xprop + xwininfo)."""
        try:
            r = subprocess.run(["xprop", "-root", "_NET_ACTIVE_WINDOW"], capture_output=True,
                               text=True, timeout=2).stdout
            m = re.search(r"#\s*(0x[0-9a-f]+)", r)
            if not m or int(m.group(1), 16) == 0:
                return None
            info = subprocess.run(["xwininfo", "-id", m.group(1)], capture_output=True,
                                  text=True, timeout=2).stdout
            v = {k: int(n) for k, n in re.findall(
                r"(Absolute upper-left X|Absolute upper-left Y|Width|Height):\s*(-?\d+)", info)}
            g = (v["Absolute upper-left X"], v["Absolute upper-left Y"], v["Width"], v["Height"])
            return g if g[2] > 20 and g[3] > 20 else None
        except Exception:
            return None

    def janela_ativa(self) -> str:
        try:
            from adapters import x11
            titulo, classe, _pid = x11.janela_ativa()
            return f"{classe}|{titulo}"
        except Exception:
            return ""


# ================================================================ localizador
@dataclass
class Alvo:
    x: int                     # centro, px absolutos
    y: int
    caixa: Tuple[int, int, int, int]   # x, y, w, h absolutos
    texto: str
    nota: float
    fonte: str                 # "acessibilidade" | "ocr" | "coordenadas"


def normalizar(texto: str) -> str:
    from adapters.uia import normalizar as _n
    return _n(texto)


def palavras_do_alvo(descricao: str) -> List[str]:
    """ "o Botão 'Enviar'" -> ["enviar"]. Sem nada de específico, fica tudo."""
    todas = normalizar(descricao).split()
    uteis = [p for p in todas if p not in GENERICAS]
    return uteis or todas


def palavras_ocr_tsv(tsv: str, x0: int = 0, y0: int = 0, escala: float = 1.0
                     ) -> List[dict]:
    """Saída TSV do Tesseract -> palavras com caixa em px absolutos."""
    out = []
    for linha in tsv.splitlines()[1:]:
        c = linha.split("\t")
        if len(c) < 12 or not c[11].strip():
            continue
        try:
            conf = float(c[10])
        except ValueError:
            continue
        if conf < OCR_CONF_MIN:
            continue
        l, t, w, h = (int(int(v) / escala) for v in c[6:10])
        out.append({"texto": c[11].strip(), "x": x0 + l, "y": y0 + t, "w": w, "h": h,
                    "linha": (c[2], c[3], c[4]), "conf": conf})
    return out


def cobertura(texto: str, alvo: List[str]) -> float:
    """Fração das palavras pedidas que aparecem (aproximadamente) no texto.
    "A WIKIPEDIA" cobre só metade de "pesquisar wikipedia": não serve."""
    achadas = normalizar(texto).split()
    if not alvo:
        return 0.0
    bate = sum(1 for a in alvo
               if any(difflib.SequenceMatcher(None, a, w).ratio() >= 0.75 for w in achadas))
    return bate / len(alvo)


def melhor_correspondencia(palavras: List[dict], descricao: str,
                           dica: Optional[Tuple[int, int]] = None,
                           raio: float = 400.0,
                           janela: Optional[Tuple[int, int, int, int]] = None) -> Optional[Alvo]:
    """Janelas de 1..n palavras seguidas da mesma linha vs o texto pedido.
    Desempate pela proximidade à dica (as coordenadas que vieram no pedido)."""
    # Duas leituras do pedido: sem as palavras de tipo ("botão Enviar" ->
    # "enviar") e por inteiro (em "New Untitled Text File" o "text" faz parte
    # da etiqueta). Conta a que bater melhor.
    leituras = []
    for a in (palavras_do_alvo(descricao), normalizar(descricao).split()):
        if a and a not in leituras:
            leituras.append(a)
    if not leituras:
        return None
    por_linha: Dict[tuple, int] = {}
    for p in palavras:
        por_linha[p["linha"]] = por_linha.get(p["linha"], 0) + 1
    melhor: Optional[Alvo] = None
    melhor_total = -1.0
    tamanhos = sorted({k for a in leituras for k in range(max(1, len(a) - 1), len(a) + 2)})
    for i in range(len(palavras)):
        for k in tamanhos:
            grupo = palavras[i:i + k]
            if len(grupo) < k or any(g["linha"] != grupo[0]["linha"] for g in grupo):
                continue
            texto = " ".join(g["texto"] for g in grupo)
            nota = -1.0
            for alvo in leituras:
                if abs(len(alvo) - k) > 1:
                    continue
                n_ = difflib.SequenceMatcher(None, normalizar(texto), " ".join(alvo)).ratio()
                if n_ >= NOTA_MIN and (n_ >= 0.9 or cobertura(texto, alvo) >= 0.99):
                    nota = max(nota, n_)
            if nota < 0:
                continue
            x0 = min(g["x"] for g in grupo); y0 = min(g["y"] for g in grupo)
            x1 = max(g["x"] + g["w"] for g in grupo); y1 = max(g["y"] + g["h"] for g in grupo)
            cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
            total = nota
            # Um botão é uma etiqueta sozinha na linha e sem pontuação à volta;
            # a mesma palavra no meio de uma frase ("o botão “Enviar”.") vale menos.
            if por_linha.get(grupo[0]["linha"], 0) == len(grupo):
                total += 0.08
            if re.search(r"[\"'“”«»().,:;!?]", texto):
                total -= 0.06
            if janela is not None and dica is None and not (
                    janela[0] <= cx < janela[0] + janela[2] and janela[1] <= cy < janela[1] + janela[3]):
                # Fora da janela ativa: só quase exato, e mesmo assim perde.
                # (O "New Untitled Text File" do texto do chat ganhava à paleta
                # do VS Code ainda a abrir — bateria de 26/11.)
                if nota < 0.95:
                    continue
                total -= 0.15
            if dica is not None:
                d = ((cx - dica[0]) ** 2 + (cy - dica[1]) ** 2) ** 0.5
                total = nota - 0.25 * min(1.0, d / raio)
            if total > melhor_total:
                melhor_total = total
                melhor = Alvo(cx, cy, (x0, y0, x1 - x0, y1 - y0), texto, round(nota, 3), "ocr")
    return melhor


def _ocr_tsv(img_bgrx: np.ndarray, escala: float) -> str:
    from PIL import Image

    from adapters.ocr import _args_tessdata, IDIOMAS

    exe = shutil.which("tesseract")
    if not exe:
        raise RuntimeError("o Tesseract não está instalado")
    im = Image.frombuffer("RGBX", (img_bgrx.shape[1], img_bgrx.shape[0]),
                          np.ascontiguousarray(img_bgrx).tobytes(), "raw", "BGRX", 0, 1
                          ).convert("L")
    # Tons de cinzento: texto branco em botões coloridos ("Get Started" num
    # botão azul do VS Code) só se lê assim; a cores o Tesseract perdia-o.
    if escala != 1.0:
        im = im.resize((int(im.width * escala), int(im.height * escala)), Image.LANCZOS)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        caminho = f.name
    try:
        im.save(caminho)
        r = subprocess.run([exe, *_args_tessdata(), caminho, "stdout", "-l", IDIOMAS,
                            "--psm", "11", "tsv"], capture_output=True, text=True, timeout=30)
    finally:
        try:
            os.unlink(caminho)
        except OSError:
            pass
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "tesseract falhou").strip()[:200])
    return r.stdout


class Localizador:
    """Onde está "o botão Enviar"? Acessibilidade primeiro, OCR depois."""

    def __init__(self, backend, ecra: Ecra, usar_acessibilidade: bool = True,
                 ocr: Optional[Callable[[np.ndarray, float], str]] = None) -> None:
        self.backend = backend
        self.ecra = ecra
        self.usar_acessibilidade = usar_acessibilidade
        self.ocr = ocr or _ocr_tsv

    def por_acessibilidade(self, descricao: str) -> Optional[Alvo]:
        if not self.usar_acessibilidade:
            return None
        try:
            from adapters.atspi import leitor_padrao
            from adapters.uia import normalizar as nz

            c, _motivo = leitor_padrao().encontrar_elemento(descricao)
        except Exception:
            return None
        if c is None or not c.retangulo or c.retangulo[2] <= 0 or c.retangulo[3] <= 0:
            return None
        pedido = " ".join(palavras_do_alvo(descricao))
        nota = difflib.SequenceMatcher(None, nz(c.nome), pedido).ratio()
        if nota < NOTA_MIN and pedido not in nz(c.nome):
            return None
        x, y, w, h = (int(v) for v in c.retangulo)
        return Alvo(x + w // 2, y + h // 2, (x, y, w, h), c.nome, round(nota, 3),
                    "acessibilidade")

    def por_ocr(self, descricao: str, dica: Optional[Tuple[int, int]] = None) -> Optional[Alvo]:
        e = self.ecra
        regioes = []
        if dica is not None:
            w, h = OCR_REGIAO
            x0 = min(max(e.x, dica[0] - w // 2), e.x + e.largura - w)
            y0 = min(max(e.y, dica[1] - h // 2), e.y + e.altura - h)
            regioes.append(((max(e.x, x0), max(e.y, y0), min(w, e.largura), min(h, e.altura)), 2.0))
        geo = getattr(self.backend, "geometria_ativa", lambda: None)()
        if geo is not None:
            gx0, gy0 = max(e.x, geo[0]), max(e.y, geo[1])
            gx1 = min(e.x + e.largura, geo[0] + geo[2]); gy1 = min(e.y + e.altura, geo[1] + geo[3])
            if gx1 - gx0 > 20 and gy1 - gy0 > 20 and (gx1 - gx0) * (gy1 - gy0) < e.largura * e.altura * 0.9:
                area = (gx1 - gx0) * (gy1 - gy0)
                regioes.append(((gx0, gy0, gx1 - gx0, gy1 - gy0),
                                2.0 if area < 1200 * 800 else 1.0))
        regioes.append(((e.x, e.y, e.largura, e.altura), 1.0))
        for regiao, escala in regioes:
            img = self.backend.capturar(regiao)
            palavras = palavras_ocr_tsv(self.ocr(img, escala), regiao[0], regiao[1], escala)
            a = melhor_correspondencia(palavras, descricao, dica, janela=geo)
            # Texto pequeno ou cinzento (placeholders) lê-se mal a 1×: sem
            # resposta clara, segunda leitura ampliada da mesma captura.
            if (a is None or a.nota < 0.9) and escala < 2.0 and regiao[2] * regiao[3] <= 2_400_000:
                palavras = palavras_ocr_tsv(self.ocr(img, 2.0), regiao[0], regiao[1], 2.0)
                b = melhor_correspondencia(palavras, descricao, dica, janela=geo)
                if b is not None and (a is None or b.nota > a.nota):
                    a = b
            if a is not None:
                return a
        return None

    def localizar(self, descricao: str, dica: Optional[Tuple[int, int]] = None) -> Optional[Alvo]:
        a = self.por_acessibilidade(descricao)
        if a is not None:
            return a
        return self.por_ocr(descricao, dica)


# ======================================================================= ações
def mudanca(antes: np.ndarray, depois: np.ndarray) -> float:
    """Fração de px diferentes entre duas capturas do mesmo tamanho."""
    if antes.shape != depois.shape:
        return 1.0
    a = antes.view(np.uint32).reshape(antes.shape[:2])
    b = depois.view(np.uint32).reshape(depois.shape[:2])
    return float(np.count_nonzero(a != b)) / max(1, a.size)


def suavizar(t: float) -> float:
    """Easing cúbico in-out: arranca e trava devagar."""
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def nomes_x11(teclas: Sequence[str]) -> List[str]:
    out = []
    for t in teclas:
        k = str(t).strip()
        if not k:
            continue
        n = normalizar(k).replace(" ", "")
        if n in TECLAS:
            out.append(TECLAS[n])
        elif re.fullmatch(r"f([1-9]|1[0-2])", n):
            out.append(n.upper())
        elif len(k) == 1:
            out.append(k.lower() if k.isalpha() else k)
        else:
            out.append(k)          # já é um nome do X ("Return", "Super_L")
    if not out:
        raise Recusado("hotkey sem teclas")
    return out


class ComputerUse:
    def __init__(self, backend=None, ecra: Optional[Ecra] = None,
                 calib: Optional[Calibracao] = None, localizador: Optional[Localizador] = None,
                 intervalo_min_s: float = INTERVALO_MIN_S, max_por_minuto: int = MAX_POR_MINUTO,
                 dormir: Callable[[float], None] = time.sleep,
                 relogio: Callable[[], float] = time.monotonic,
                 espera_verificar_s: float = ESPERA_VERIFICAR_S) -> None:
        self.backend = backend or BackendX11()
        self.ecra = ecra or detetar_ecra()
        self.mapa = Mapa(self.ecra, calib if calib is not None else Calibracao.carregar())
        self.loc = localizador or Localizador(self.backend, self.ecra)
        self.intervalo_min_s = float(intervalo_min_s)
        self.max_por_minuto = int(max_por_minuto)
        self.dormir = dormir
        self.relogio = relogio
        self.espera_verificar_s = espera_verificar_s
        self._ultima = -1e9
        self._feitas: deque = deque()
        self._trava = threading.RLock()

    # ------------------------------------------------------------ travas
    def no_canto(self, x: int, y: int) -> bool:
        return x <= CANTO_PX and y <= CANTO_PX

    def verificar_failsafe(self) -> None:
        x, y = self.backend.posicao()
        if self.no_canto(x, y):
            raise FailSafe("ponteiro no canto superior esquerdo: Computer Use parado")

    def _antes_de_agir(self) -> None:
        self.verificar_failsafe()
        agora = self.relogio()
        while self._feitas and agora - self._feitas[0] > 60.0:
            self._feitas.popleft()
        if len(self._feitas) >= self.max_por_minuto:
            raise Recusado(f"limite de {self.max_por_minuto} ações por minuto")
        falta = self.intervalo_min_s - (agora - self._ultima)
        if falta > 0:
            self.dormir(falta)
        self._ultima = self.relogio()
        self._feitas.append(self._ultima)

    def _alvo_valido(self, x: int, y: int) -> Tuple[int, int]:
        x, y = self.mapa.limitar(x, y)
        if self.no_canto(x, y):
            raise Recusado("o alvo está no canto do fail-safe (0, 0)")
        return x, y

    # ------------------------------------------------------------ primitivas
    def mover(self, x: int, y: int, duracao: Optional[float] = None) -> Tuple[int, int]:
        """Movimento suave até (x, y) px. Confere o fail-safe a cada passo."""
        x, y = self._alvo_valido(x, y)
        x0, y0 = self.backend.posicao()
        dist = ((x - x0) ** 2 + (y - y0) ** 2) ** 0.5
        if duracao is None:
            duracao = min(0.25, 0.05 + dist / 5000.0)
        passos = max(2, int(duracao * 120))
        for i in range(1, passos + 1):
            if i > 1:
                px, py = self.backend.posicao()
                if self.no_canto(px, py):
                    raise FailSafe("ponteiro no canto superior esquerdo: Computer Use parado")
            f = suavizar(i / passos)
            self.backend.mover(int(round(x0 + (x - x0) * f)), int(round(y0 + (y - y0) * f)))
            self.dormir(duracao / passos)
        # Chegou mesmo? (um ponteiro "agarrado" por outra app pode ficar a meio)
        if self.backend.posicao() != (x, y):
            self.backend.mover(x, y)
        return x, y

    def click(self, x: int, y: int, botao: int = 1, vezes: int = 1) -> Tuple[int, int]:
        with self._trava:
            self._antes_de_agir()
            x, y = self.mover(x, y)
            for i in range(vezes):
                self.verificar_failsafe()
                self.backend.botao(botao, True)
                self.dormir(0.02)
                self.backend.botao(botao, False)
                if i + 1 < vezes:
                    self.dormir(0.06)
            return x, y

    def double_click(self, x: int, y: int) -> Tuple[int, int]:
        return self.click(x, y, 1, 2)

    def right_click(self, x: int, y: int) -> Tuple[int, int]:
        return self.click(x, y, 3, 1)

    def drag_and_drop(self, x1: int, y1: int, x2: int, y2: int) -> None:
        with self._trava:
            self._antes_de_agir()
            self.mover(x1, y1)
            self.backend.botao(1, True)
            try:
                self.dormir(0.08)
                # Um primeiro passo curto: muitas apps só começam a arrastar
                # depois de alguns px com o botão em baixo.
                self.mover(x1 + (6 if x2 >= x1 else -6), y1, duracao=0.05)
                self.mover(x2, y2, duracao=0.35)
                self.dormir(0.08)
            finally:
                self.backend.botao(1, False)

    def type_text(self, texto: str) -> None:
        if not isinstance(texto, str) or not texto:
            raise Recusado("type_text sem texto")
        if len(texto) > 5000:
            raise Recusado("texto demasiado longo (máx. 5000 caracteres)")
        with self._trava:
            self._antes_de_agir()
            self.backend.digitar(texto)

    def hotkey(self, teclas: Sequence[str]) -> None:
        nomes = nomes_x11(teclas)
        with self._trava:
            self._antes_de_agir()
            self.backend.teclar(nomes)

    # ------------------------------------------------------------ verificação
    def _zona(self, x: int, y: int, w: int = 360, h: int = 240) -> Tuple[int, int, int, int]:
        e = self.ecra
        x0 = min(max(e.x, x - w // 2), e.x + e.largura - w)
        y0 = min(max(e.y, y - h // 2), e.y + e.altura - h)
        return (x0, y0, min(w, e.largura), min(h, e.altura))

    def _reagiu(self, zona, antes: np.ndarray, janela_antes: str) -> bool:
        fim = self.relogio() + self.espera_verificar_s
        while True:
            self.dormir(0.12)
            if mudanca(antes, self.backend.capturar(zona)) >= MUDANCA_MIN:
                return True
            if self.backend.janela_ativa() != janela_antes:
                return True
            if self.relogio() >= fim:
                return False

    def _recusar_proibido(self, *textos: str) -> None:
        for t in textos:
            p = proibido(t or "")
            if p:
                raise Recusado(f"o JARVIS não carrega em \"{t}\" ({p}): faça-o você")

    def click_element(self, descricao: str = "", dica: Optional[Tuple[int, int]] = None,
                      verificar: bool = True, botao: int = 1, vezes: int = 1) -> dict:
        """Localiza, clica, confirma; até 2 re-ajustes se nada reagiu."""
        if descricao:
            self._recusar_proibido(descricao)
        alvo = self.loc.localizar(descricao, dica) if descricao else None
        if alvo is None:
            if dica is None:
                raise Recusado(f"não encontrei \"{descricao}\" no ecrã")
            alvo = Alvo(dica[0], dica[1], (dica[0], dica[1], 1, 1), "", 0.0, "coordenadas")
        self._recusar_proibido(alvo.texto)
        tentativas, verificado = 0, None
        while True:
            tentativas += 1
            zona = self._zona(alvo.x, alvo.y)
            antes = self.backend.capturar(zona) if verificar else None
            janela = self.backend.janela_ativa() if verificar else ""
            self.click(alvo.x, alvo.y, botao, vezes)
            if not verificar:
                break
            verificado = self._reagiu(zona, antes, janela)
            if verificado or tentativas > TENTATIVAS_EXTRA:
                break
            novo = self.loc.localizar(descricao, (alvo.x, alvo.y)) if descricao else None
            if novo is not None and (abs(novo.x - alvo.x) > 2 or abs(novo.y - alvo.y) > 2):
                alvo = novo                         # o elemento mudou de sítio
            else:                                   # mesmo sítio: pequeno re-offset
                ox, oy = REOFFSETS[min(tentativas - 1, len(REOFFSETS) - 1)]
                alvo = Alvo(*self._alvo_valido(alvo.x + ox, alvo.y + oy),
                            alvo.caixa, alvo.texto, alvo.nota, alvo.fonte)
        return {"px": {"x": alvo.x, "y": alvo.y}, "tentativas": tentativas,
                "verificado": verificado,
                "encontrado": {"texto": alvo.texto, "fonte": alvo.fonte, "nota": alvo.nota,
                               "caixa": list(alvo.caixa)}}

    # ------------------------------------------------------------ esperar
    def esperar_por(self, descricao: str, timeout_s=6, dica=None) -> Optional[Alvo]:
        """Procura o texto até ele aparecer (ou acabar o prazo)."""
        try:
            prazo = max(0.5, min(float(timeout_s), 60.0))
        except (TypeError, ValueError):
            prazo = 6.0
        fim = self.relogio() + prazo
        while True:
            self.verificar_failsafe()
            a = self.loc.localizar(descricao, dica)
            if a is not None or self.relogio() >= fim:
                return a
            self.dormir(0.3)

    def _resultado_espera(self, r: dict, a: Optional[Alvo], alvo: str) -> None:
        r["esperou_por"] = alvo
        r["esperado"] = a is not None
        if a is not None:
            r["apareceu"] = {"texto": a.texto, "fonte": a.fonte, "px": {"x": a.x, "y": a.y}}

    # ------------------------------------------------------------ comandos JSON
    def _ponto(self, cmd: dict, chave: str = "coordinates") -> Optional[Tuple[int, int]]:
        c = cmd.get(chave)
        if c is None:
            return None
        if not isinstance(c, dict) or "x" not in c or "y" not in c:
            raise Recusado(f"\"{chave}\" tem de ser {{\"x\": 0..1, \"y\": 0..1}}")
        if cmd.get("pixels") or c.get("pixels"):
            return self.mapa.limitar(int(c["x"]), int(c["y"]))
        return self.mapa.px(c["x"], c["y"])

    def executar(self, cmd: dict) -> dict:
        """Um comando estruturado -> resultado. Nunca levanta: erros vêm no dict."""
        t0 = time.perf_counter()
        acao = str((cmd or {}).get("action", "")).strip()
        r: Dict = {"ok": False, "action": acao}
        try:
            if not isinstance(cmd, dict):
                raise Recusado("o comando tem de ser um objeto JSON")
            from core import acoes_pc

            if acao in acoes_pc.ACOES:
                # Comandos e ficheiros (core/acoes_pc.py): o "ok" é o deles.
                try:
                    r.update(acoes_pc.executar(cmd))
                except acoes_pc.Recusado as exc:
                    raise Recusado(str(exc)) from None
                r["ms"] = round((time.perf_counter() - t0) * 1000)
                return r
            ponto = self._ponto(cmd)
            desc = str(cmd.get("target_description") or "").strip()
            verificar = cmd.get("verify_success")
            if acao in ("click", "double_click", "right_click", "click_element"):
                vezes = 2 if acao == "double_click" else 1
                botao = 3 if acao == "right_click" else 1
                if acao == "click_element" or desc or verificar:
                    if ponto is None and not desc:
                        raise Recusado("falta target_description ou coordinates")
                    r.update(self.click_element(
                        desc, ponto, verificar=True if verificar is None and acao == "click_element"
                        else bool(verificar), botao=botao, vezes=vezes))
                else:
                    if ponto is None:
                        raise Recusado("falta coordinates")
                    x, y = self.click(*ponto, botao=botao, vezes=vezes)
                    r["px"] = {"x": x, "y": y}
            elif acao in ("move", "mover"):
                if ponto is None:
                    raise Recusado("falta coordinates")
                with self._trava:
                    self._antes_de_agir()
                    x, y = self.mover(*ponto)
                r["px"] = {"x": x, "y": y}
            elif acao in ("drag_and_drop", "drag"):
                fim = self._ponto(cmd, "to")
                if ponto is None or fim is None:
                    raise Recusado("drag_and_drop precisa de coordinates e to")
                self.drag_and_drop(*ponto, *fim)
                r["px"] = {"x": ponto[0], "y": ponto[1], "x2": fim[0], "y2": fim[1]}
            elif acao in ("type_text", "type"):
                if ponto is not None:
                    self.click(*ponto)
                self.type_text(str(cmd.get("text", "")))
            elif acao == "hotkey":
                teclas = cmd.get("keys")
                if isinstance(teclas, str):
                    teclas = re.split(r"\s*\+\s*", teclas)
                if not isinstance(teclas, list):
                    raise Recusado("hotkey precisa de keys: [\"ctrl\", \"c\"]")
                if cmd.get("verify_success"):
                    # A janela ativa tem de mudar; se não mudou (a app ainda não
                    # estava pronta e engoliu o atalho), repete até 2 vezes.
                    geo = getattr(self.backend, "geometria_ativa", lambda: None)()
                    e = self.ecra
                    zona = (e.x, e.y, e.largura, e.altura)
                    if geo:
                        gx0, gy0 = max(e.x, geo[0]), max(e.y, geo[1])
                        gx1 = min(e.x + e.largura, geo[0] + geo[2])
                        gy1 = min(e.y + e.altura, geo[1] + geo[3])
                        if gx1 - gx0 > 20 and gy1 - gy0 > 20:
                            zona = (gx0, gy0, gx1 - gx0, gy1 - gy0)
                    for tent in range(1, TENTATIVAS_EXTRA + 2):
                        antes = self.backend.capturar(zona)
                        janela = self.backend.janela_ativa()
                        self.hotkey(teclas)
                        r["verificado"] = self._reagiu(zona, antes, janela)
                        r["tentativas"] = tent
                        if r["verificado"]:
                            break
                else:
                    self.hotkey(teclas)
                if cmd.get("wait_for"):
                    # Um atalho que a app ainda não estava pronta a receber
                    # perde-se calado: se o texto esperado não aparece, repete.
                    for extra in range(TENTATIVAS_EXTRA + 1):
                        a = self.esperar_por(str(cmd["wait_for"]), cmd.get("timeout_s", 4))
                        if a is not None or extra == TENTATIVAS_EXTRA:
                            break
                        self.hotkey(teclas)
                    r["tentativas"] = extra + 1
                    self._resultado_espera(r, a, str(cmd["wait_for"]))
            elif acao in ("wait_for", "esperar"):
                if not desc and not cmd.get("wait_for"):
                    raise Recusado("wait_for precisa de target_description")
                alvo = desc or str(cmd["wait_for"])
                self._resultado_espera(r, self.esperar_por(alvo, cmd.get("timeout_s", 10), ponto), alvo)
            elif acao in ("locate", "localizar"):
                if not desc:
                    raise Recusado("locate precisa de target_description")
                a = self.loc.localizar(desc, ponto)
                if a is None:
                    raise Recusado(f"não encontrei \"{desc}\" no ecrã")
                fx, fy = self.mapa.fracao(a.x, a.y)
                r.update({"px": {"x": a.x, "y": a.y},
                          "coordinates": {"x": round(fx, 4), "y": round(fy, 4)},
                          "encontrado": {"texto": a.texto, "fonte": a.fonte, "nota": a.nota,
                                         "caixa": list(a.caixa)}})
            elif acao in ("screen", "ecra"):
                e = self.ecra
                r.update({"ecra": asdict(e), "calibracao": asdict(self.mapa.calib)})
            else:
                raise Recusado(f"ação desconhecida: {acao!r}")
            if cmd.get("wait_for") and acao not in ("hotkey", "wait_for", "esperar"):
                alvo = str(cmd["wait_for"])
                self._resultado_espera(r, self.esperar_por(alvo, cmd.get("timeout_s", 6)), alvo)
            if r.get("esperado") is False:
                r["ok"] = False
                r["erro"] = f"\"{r['esperou_por']}\" não apareceu no ecrã"
                r["ms"] = round((time.perf_counter() - t0) * 1000)
                return r
            r["ok"] = r.get("verificado") is not False
            if r.get("verificado") is False:
                r["erro"] = "a ação foi feita mas o ecrã não reagiu (3 tentativas)"
        except FailSafe as exc:
            r.update({"erro": str(exc), "failsafe": True})
        except Recusado as exc:
            r["erro"] = str(exc)
        except Exception as exc:              # X11 em baixo, OCR partido...
            r["erro"] = f"{type(exc).__name__}: {exc}"[:300]
        r["ms"] = round((time.perf_counter() - t0) * 1000)
        return r


_PADRAO: Optional[ComputerUse] = None
_PADRAO_TRAVA = threading.Lock()


def padrao() -> ComputerUse:
    """Uma instância por processo (o cooldown e o limite são partilhados)."""
    global _PADRAO
    with _PADRAO_TRAVA:
        if _PADRAO is None:
            _PADRAO = ComputerUse()
        return _PADRAO


def executar(cmd: dict) -> dict:
    return padrao().executar(cmd)


# ================================================================= calibração
ALVOS_CALIBRACAO = ((0.1, 0.1), (0.9, 0.1), (0.5, 0.5), (0.1, 0.9), (0.9, 0.9))


def _ajustar(pares: List[Tuple[Tuple[float, float], Tuple[float, float]]],
             ecra: Ecra) -> Calibracao:
    """Mínimos quadrados por eixo: medido = esperado * escala + d (px relativos)."""
    def eixo(es, ms):
        es, ms = np.asarray(es, float), np.asarray(ms, float)
        if len(es) >= 2 and np.ptp(es) > 0:
            a, b = np.polyfit(es, ms, 1)
        else:
            a, b = 1.0, float(np.mean(ms - es))
        return float(a), float(b)
    ex = [p[0][0] for p in pares]; mx = [p[1][0] for p in pares]
    ey = [p[0][1] for p in pares]; my = [p[1][1] for p in pares]
    sx, dx = eixo(ex, mx)
    sy, dy = eixo(ey, my)
    # Desvios pequenos são ruído (meio px de arredondamento): ficam 0 / 1.
    if abs(sx - 1) < 0.002:
        sx = 1.0
        dx = float(np.mean(np.asarray(mx) - np.asarray(ex)))
    if abs(sy - 1) < 0.002:
        sy = 1.0
        dy = float(np.mean(np.asarray(my) - np.asarray(ey)))
    dx = 0.0 if abs(dx) < 0.5 else round(dx, 1)
    dy = 0.0 if abs(dy) < 0.5 else round(dy, 1)
    erros = [((m[0] - (e[0] * sx + dx)) ** 2 + (m[1] - (e[1] * sy + dy)) ** 2) ** 0.5
             for e, m in pares]
    return Calibracao(dx, dy, round(sx, 5), round(sy, 5),
                      round(float(np.mean(erros)), 2) if erros else None,
                      medido_em=time.strftime("%Y-%m-%d %H:%M:%S"),
                      ecra=f"{ecra.nome} {ecra.largura}x{ecra.altura}+{ecra.x}+{ecra.y}")


def centro_da_mira(img_bgrx: np.ndarray) -> Optional[Tuple[float, float]]:
    """Centro dos px magenta (a mira da calibração) numa captura."""
    b, g, r = img_bgrx[..., 0].astype(int), img_bgrx[..., 1].astype(int), img_bgrx[..., 2].astype(int)
    mask = (r > 200) & (b > 200) & (g < 60)
    ys, xs = np.nonzero(mask)
    if xs.size < 10:
        return None
    return float(xs.mean()), float(ys.mean())


def _tk():
    tk_lib = Path.home() / ".local" / "tk-8.6.16" / "lib" / "tk8.6"
    if "TK_LIBRARY" not in os.environ and tk_lib.is_dir():
        os.environ["TK_LIBRARY"] = str(tk_lib)
    import tkinter
    return tkinter


def calibrar(manual: bool = False, guardar: bool = True, saida=print) -> Calibracao:
    """Abre alvos no ecrã e mede a precisão. Automático: o JARVIS põe o rato
    em cada alvo e confirma (a) onde o X diz que o ponteiro ficou e (b) onde
    a mira aparece na captura. Manual: você clica no centro de cada alvo."""
    t = _tk()
    ecra = detetar_ecra()
    cu = ComputerUse(ecra=ecra, calib=Calibracao(), intervalo_min_s=0.0)
    raiz = t.Tk()
    raiz.overrideredirect(True)
    raiz.geometry(f"{ecra.largura}x{ecra.altura}+{ecra.x}+{ecra.y}")
    raiz.attributes("-topmost", True)
    tela = t.Canvas(raiz, width=ecra.largura, height=ecra.altura, bg="black", highlightthickness=0)
    tela.pack()
    info = tela.create_text(ecra.largura // 2, 40, fill="white", font=("Sans", 18),
                            text="Calibração do Computer Use (Esc cancela)")
    pares: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
    estado = {"i": 0, "cancelado": False}
    visuais: List[float] = []

    def mira(fx, fy):
        tela.delete("mira")
        x = int(fx * ecra.largura); y = int(fy * ecra.altura)
        for r_ in (28, 16):
            tela.create_oval(x - r_, y - r_, x + r_, y + r_, outline="#ff00ff", width=3, tags="mira")
        tela.create_line(x - 40, y, x + 41, y, fill="#ff00ff", width=1, tags="mira")
        tela.create_line(x, y - 40, x, y + 41, fill="#ff00ff", width=1, tags="mira")
        return x, y

    def cancelar(_e=None):
        estado["cancelado"] = True
        raiz.destroy()

    raiz.bind("<Escape>", cancelar)

    if manual:
        def mostrar():
            if estado["i"] >= len(ALVOS_CALIBRACAO):
                raiz.destroy()
                return
            fx, fy = ALVOS_CALIBRACAO[estado["i"]]
            mira(fx, fy)
            tela.itemconfig(info, text=f"Clique no CENTRO do alvo {estado['i'] + 1} de "
                                       f"{len(ALVOS_CALIBRACAO)} (Esc cancela)")

        def clique(ev):
            fx, fy = ALVOS_CALIBRACAO[estado["i"]]
            pares.append(((fx * ecra.largura, fy * ecra.altura),
                          (ev.x_root - ecra.x, ev.y_root - ecra.y)))
            estado["i"] += 1
            mostrar()

        tela.bind("<Button-1>", clique)
        raiz.after(200, mostrar)
        raiz.focus_force()
        raiz.mainloop()
    else:
        def passo():
            if estado["i"] >= len(ALVOS_CALIBRACAO):
                raiz.after(400, raiz.destroy)
                return
            fx, fy = ALVOS_CALIBRACAO[estado["i"]]
            mx, my = mira(fx, fy)
            tela.itemconfig(info, text=f"Alvo {estado['i'] + 1} de {len(ALVOS_CALIBRACAO)}: "
                                       f"o JARVIS põe o rato no centro…")
            raiz.update()
            raiz.after(150, lambda: medir(fx, fy, mx, my))

        def medir(fx, fy, mx, my):
            try:
                with cu._trava:
                    cu._antes_de_agir()
                    cu.mover(*cu.mapa.px(fx, fy))
            except FailSafe:
                cancelar()
                return
            px, py = cu.backend.posicao()
            pares.append(((fx * ecra.largura, fy * ecra.altura), (px - ecra.x, py - ecra.y)))
            img = cu.backend.capturar(cu._zona(ecra.x + mx, ecra.y + my, 140, 140))
            c = centro_da_mira(img)
            if c is not None:
                zx, zy, _, _ = cu._zona(ecra.x + mx, ecra.y + my, 140, 140)
                visuais.append(((zx + c[0] - ecra.x - mx) ** 2 + (zy + c[1] - ecra.y - my) ** 2) ** 0.5)
            estado["i"] += 1
            raiz.after(250, passo)

        raiz.after(300, passo)
        raiz.mainloop()
    if estado["cancelado"] or len(pares) < len(ALVOS_CALIBRACAO):
        saida("Calibração cancelada: nada mudou.")
        return Calibracao.carregar()
    cal = _ajustar(pares, ecra)
    cal.modo = "manual" if manual else "automatico"
    saida(f"Ecrã: {cal.ecra}, {ecra.dpi:g} dpi")
    for (e, m) in pares:
        saida(f"  alvo ({e[0]:.0f}, {e[1]:.0f}) -> {'clique' if manual else 'ponteiro'} "
              f"({m[0]:.0f}, {m[1]:.0f})")
    if visuais:
        saida(f"  mira na captura: desvio médio {np.mean(visuais):.1f} px "
              f"(captura e rato no mesmo referencial)")
    saida(f"Desvio: dx={cal.dx} dy={cal.dy}, escala {cal.escala_x}×{cal.escala_y}, "
          f"erro médio depois do ajuste {cal.erro_medio_px} px")
    if guardar:
        cal.guardar()
        saida(f"Guardado em {CALIBRACAO}")
        global _PADRAO
        with _PADRAO_TRAVA:
            _PADRAO = None
    return cal


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--calibrate" in argv or "calibrar" in argv:
        cal = calibrar(manual="--manual" in argv)
        return 0 if cal.erro_medio_px is not None else 1
    if argv and argv[0] == "--json":
        print(json.dumps(executar(json.loads(argv[1])), ensure_ascii=False))
        return 0
    print("uso: python -m core.computer_use --calibrate [--manual]\n"
          "     python -m core.computer_use --json '{\"action\": \"locate\", "
          "\"target_description\": \"Enviar\"}'")
    return 2


if __name__ == "__main__":
    sys.exit(main())
