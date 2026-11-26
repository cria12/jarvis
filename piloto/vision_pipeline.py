# -*- coding: utf-8 -*-
"""Visão: captura da janela do jogo e deteção da estrada à frente do carro.

Como encontra a estrada (tudo em numpy, numa imagem de ~192 px de largura):
  1. máscara HSV: asfalto (azul-escuro saturado) + linhas brancas;
  2. o retângulo do carro conta como estrada (ele está SEMPRE em cima dela);
  3. de baixo do carro para cima, linha a linha, segue o troço de estrada
     que contém o centro da linha anterior — é o "seguidor de faixa";
  4. pára quando o troço some (barreira, árvore, relva = obstáculo) ou
     alarga ao subir (é o céu, da mesma cor que o asfalto).
Do caminho seguido saem: para onde a estrada vai (desvio), quanto curva
(curva), quanto dela se vê (alcance) e quanta frente livre há no corredor
do carro (livre_frente) — o vetor de colisão.
"""
from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np

from piloto.config import ConfigPiloto


@dataclass
class Visao:
    linhas: List[Tuple[int, float, float]] = field(default_factory=list)  # (y, centro, largura) em px
    alcance: float = 0.0        # 0-1: fração das linhas até ao horizonte que são estrada seguida
    livre_frente: float = 0.0   # 0-1: corredor do carro livre, a contar do tejadilho
    desvio: float = 0.0         # -1..1: para onde a estrada vai, relativo ao carro (+ = direita)
    posicao: float = 0.0        # -1..1: centro da estrada junto ao carro (+ = estrada à direita)
    # 0-1: fração das linhas do carro em que se acharam AS DUAS bermas. Um
    # menu aberto ou um jogo sem estrada dá perto de 0 (28/10: o piloto
    # conduzia a loja do "Drive A Kukirin" como se fosse uma estrada).
    confianca: float = 0.0
    curva: float = 0.0          # -1..1: o longe menos o meio (+ = curva à direita)
    movimento: float = 0.0      # diferença média para o quadro anterior (0-255)
    largura: int = 0
    altura: int = 0
    bermas: List[Tuple[int, float]] = field(default_factory=list)   # (y, x) das duas bermas
    mascara: Optional[np.ndarray] = field(default=None, repr=False)  # o que se viu como estrada
    referencia: Optional[Tuple[int, int, int]] = None               # cor da estrada usada
    fuga_x: Optional[float] = None                                  # onde elas se encontram

    @property
    def estrada_vista(self) -> bool:
        return bool(self.linhas)


# ------------------------------------------------------------------ cor
def para_hsv(rgb: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """RGB uint8 (A, L, 3) → H em graus, S 0-1, V 0-255 (float32)."""
    x = rgb.astype(np.float32)
    r, g, b = x[..., 0], x[..., 1], x[..., 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    d = mx - mn
    s = np.where(mx > 0, d / np.maximum(mx, 1e-6), 0.0)
    dd = np.maximum(d, 1e-6)
    h = np.where(mx == r, ((g - b) / dd) % 6.0,
                 np.where(mx == g, (b - r) / dd + 2.0, (r - g) / dd + 4.0)) * 60.0
    h = np.where(d == 0, 0.0, h)
    return h.astype(np.float32), s.astype(np.float32), mx


def _mascara_noite(rgb: np.ndarray, cfg: ConfigPiloto) -> np.ndarray:
    h, s, v = para_hsv(rgb)
    asfalto = ((h >= cfg.estrada_h[0]) & (h <= cfg.estrada_h[1]) & (s >= cfg.estrada_s_min)
               & (v >= cfg.estrada_v[0]) & (v <= cfg.estrada_v[1]))
    linhas = (s <= cfg.linha_s_max) & (v >= cfg.linha_v_min)
    return asfalto | linhas


def mascara_hud(cfg: ConfigPiloto, largura: int, altura: int) -> np.ndarray:
    """True onde está o HUD do jogo (nunca é estrada)."""
    m = np.zeros((altura, largura), dtype=bool)
    for x0, y0, x1, y1 in cfg.hud:
        m[int(y0 * altura):int(np.ceil(y1 * altura)), int(x0 * largura):int(np.ceil(x1 * largura))] = True
    return m


def referencia_estrada(rgb: np.ndarray, cfg: ConfigPiloto) -> Optional[np.ndarray]:
    """A cor do asfalto: o chão dos dois lados do carro, na metade de baixo dele
    (as rodas estão em cima da estrada). Mediana, sem os 40% mais diferentes
    (o brilho do escape, o fumo, um pedaço de linha)."""
    altura, largura = rgb.shape[:2]
    cx0, cy0, cx1, cy1 = _carro_px(cfg, largura, altura)
    y0 = cy0 + int(0.55 * (cy1 - cy0))
    w, g = max(2, int(0.10 * largura)), max(1, int(0.02 * largura))
    hud = mascara_hud(cfg, largura, altura)
    pedacos = []
    for a, b in ((cx0 - g - w, cx0 - g), (cx1 + g, cx1 + g + w)):
        a, b = max(0, a), min(largura, b)
        if b > a and cy1 > y0:
            bloco = rgb[y0:cy1, a:b].reshape(-1, 3)
            livre = ~hud[y0:cy1, a:b].reshape(-1)
            pedacos.append(bloco[livre])
    px = np.concatenate(pedacos) if pedacos else np.zeros((0, 3))
    if len(px) < 10:
        return None
    px = px.astype(np.float32)
    # A cor MAIS FREQUENTE (moda, em caixas de 16 níveis por canal), e não a
    # mediana canal a canal: essa misturava asfalto, berma e linhas numa cor
    # que não existia (vídeo, quadro 15: (15,23,31) para um asfalto (0,1,20)).
    caixa = (px // 16).astype(np.int32)
    chave = caixa[:, 0] * 256 + caixa[:, 1] * 16 + caixa[:, 2]
    valores, contagens = np.unique(chave, return_counts=True)
    ref = np.median(px[chave == valores[np.argmax(contagens)]], axis=0)
    # Asfalto é cinzento (dia) ou escuro (noite). Uma cor viva e clara — a
    # relva onde o carro foi parar, o céu — não serve de referência: com ela
    # o piloto seguiria a relva como se fosse a estrada.
    v, mn = float(ref.max()), float(ref.min())
    if v > 80 and (v - mn) / max(v, 1.0) > 0.35:
        return None
    return ref


def distancia_cor(rgb: np.ndarray, ref: np.ndarray, cfg: ConfigPiloto) -> np.ndarray:
    """Quão longe da referência, em "tolerâncias" (≤1 = estrada): brilho
    relativo e cromaticidade, para a sombra de uma árvore continuar a ser
    estrada e o céu azul-claro (mesmo brilho, outra cor) não."""
    x = rgb.astype(np.float32)
    v = x.max(axis=-1)
    # À noite o asfalto anda por V≈20-50: em relativo, um degrau de 10 já era
    # "outra cor". Abaixo de 60 a tolerância passa a ser absoluta (±21).
    vref = float(ref.max())
    dv = np.abs(v - vref) / max(vref, 60.0) / cfg.tol_brilho
    cr = x / (x.sum(axis=-1, keepdims=True) + 1e-3)
    cref = ref / (float(ref.sum()) + 1e-3)
    # A cor de um píxel quase preto é ruído: pesa menos quanto mais escuro.
    dc = np.sqrt(((cr - cref) ** 2).sum(axis=-1)) / cfg.tol_cor * np.minimum(1.0, v / 60.0)
    return np.maximum(dv, dc)


def mascara_estrada(rgb: np.ndarray, cfg: ConfigPiloto,
                    referencia: Optional[np.ndarray] = None) -> np.ndarray:
    altura, largura = rgb.shape[:2]
    if cfg.cor_estrada == "auto":
        ref = referencia if referencia is not None else referencia_estrada(rgb, cfg)
        m = distancia_cor(rgb, ref, cfg) <= 1.0 if ref is not None else _mascara_noite(rgb, cfg)
    else:
        m = _mascara_noite(rgb, cfg)
    return m & ~mascara_hud(cfg, largura, altura)


def _carro_px(cfg: ConfigPiloto, largura: int, altura: int) -> Tuple[int, int, int, int]:
    x0, y0, x1, y1 = cfg.carro
    return (int(x0 * largura), int(y0 * altura),
            max(int(x0 * largura) + 1, int(x1 * largura)), max(int(y0 * altura) + 1, int(y1 * altura)))


def _corridas(linha: np.ndarray) -> List[Tuple[int, int]]:
    """Troços seguidos de True numa linha: [(início, fim_exclusivo), ...]."""
    d = np.diff(np.concatenate(([0], linha.astype(np.int8), [0])))
    inicios = np.flatnonzero(d == 1)
    fins = np.flatnonzero(d == -1)
    return list(zip(inicios.tolist(), fins.tolist()))


def _escolher(corridas: List[Tuple[int, int]], x: float, larg_ant: Optional[float]) -> Optional[Tuple[int, int]]:
    """O troço que contém x; senão o que mais se sobrepõe à faixa anterior."""
    for c in corridas:
        if c[0] <= x < c[1]:
            return c
    if not corridas or larg_ant is None:
        return None
    meio = larg_ant / 2
    melhor, sobre = None, 0.0
    for c in corridas:
        s = min(c[1], x + meio) - max(c[0], x - meio)
        if s > sobre:
            melhor, sobre = c, s
    return melhor


def _berma(linha: np.ndarray, inicio: int, passo: int, salto_max: int,
           bloqueio: Optional[np.ndarray] = None) -> Optional[float]:
    """De `inicio` para o lado `passo`: salta até `salto_max` px que não são
    estrada (o que cola ao carro), atravessa a estrada e devolve onde ela
    acaba. None se não houver estrada ali, se ela sair da imagem ou se
    acabar no HUD (`bloqueio`): aí não se sabe onde está a berma."""
    n = len(linha)
    x, saltados = inicio, 0
    while 0 <= x < n and not linha[x]:
        saltados += 1
        x += passo
        if saltados > salto_max:
            return None
    comeco = x
    while 0 <= x < n and linha[x]:
        x += passo
    if not 0 <= x < n or abs(x - comeco) < 3:
        return None                     # sai do ecrã, ou é um pontinho escuro
    if bloqueio is not None and bloqueio[max(0, min(n - 1, x))]:
        return None
    return float(x - passo)


def _reta_ate(pts: List[Tuple[int, float]], y_alvo: float, min_linhas: int) -> Optional[float]:
    if len(pts) < min_linhas:
        return None
    ys = np.array([p[0] for p in pts], dtype=float)
    xs = np.array([p[1] for p in pts], dtype=float)
    if ys.max() - ys.min() < 5:
        return None
    a, b = np.polyfit(ys, xs, 1)
    resto = np.abs(xs - (a * ys + b))
    bons = resto <= max(2.0, 2.0 * float(np.median(resto)))
    if bons.sum() >= min_linhas and bons.sum() < len(xs):
        a, b = np.polyfit(ys[bons], xs[bons], 1)
    return float(a * y_alvo + b)


def analisar(rgb: np.ndarray, cfg: ConfigPiloto, mascara: Optional[np.ndarray] = None) -> Visao:
    """Uma imagem RGB (já reduzida) → o que o piloto precisa de saber."""
    altura, largura = rgb.shape[:2]
    cru = mascara_estrada(rgb, cfg) if mascara is None else mascara
    m = cru.copy()
    cx0, cy0, cx1, cy1 = _carro_px(cfg, largura, altura)
    m[cy0:cy1, cx0:cx1] = True
    carro_x = (cx0 + cx1) / 2.0
    y_perto = min(altura - 1, cy1)
    y_longe = max(0, int(cfg.horizonte * altura))
    total = max(1, y_perto - y_longe)

    linhas: List[Tuple[int, float, float]] = []
    x, larg_ant = carro_x, None
    bordas: Optional[Tuple[float, float]] = None
    min_larg = max(2, largura // 60)
    folga = max(2, largura // 50)
    cortes = 0
    # Começa na última linha DO carro (y_perto-1): por baixo dele há fumo e
    # o brilho vermelho, que não são asfalto (27/10: 6 em 20 quadros reais
    # do vídeo não viam estrada nenhuma por começarem aí).
    for y in range(y_perto - 1, y_longe - 1, -1):
        esc = _escolher(_corridas(m[y]), x, larg_ant)
        if esc is None:
            break
        l, r = float(esc[0]), float(esc[1])
        if bordas is not None and y < cy0:
            # Ao subir, a estrada só estreita (perspetiva): as bordas da
            # linha de baixo limitam as desta. Um monte escuro colado à
            # berma (vídeo, quadro 15) deixa de puxar o caminho para o lado.
            l2, r2 = max(l, bordas[0] - folga), min(r, bordas[1] + folga)
            cortou_os_dois = l2 > l and r2 < r
            l, r = l2, r2
            # Cortado dos DOIS lados linha após linha = não há bordas: é o
            # céu (da cor do asfalto) ou um descampado. Acaba aí.
            cortes = cortes + 1 if cortou_os_dois else 0
            if cortes >= 3:
                del linhas[-2:]
                break
        larg = r - l
        if larg < min_larg:
            break
        c = (l + r) / 2.0
        linhas.append((y, c, larg))
        x, larg_ant, bordas = c, larg, (l, r)

    v = Visao(linhas=linhas, largura=largura, altura=altura, mascara=cru)
    if not linhas:
        return v
    v.alcance = len(linhas) / total
    meia = largura / 2.0
    # BERMAS. Na câmara do jogo o carro tapa quase toda a estrada à frente
    # (no vídeo sobram ~7 linhas acima dele), mas ao lado dele vêem-se as
    # duas bermas, e elas convergem no ponto de fuga. Em cada linha da faixa
    # do carro procura-se, a partir de cada lado DELE, onde a estrada acaba
    # — saltando o que cola ao carro (o brilho verde, os espelhos, o fumo:
    # 27/10, no quadro 13 do vídeo isso cortava a estrada ao meio).
    salto_max = max(3, largura // 14)
    hud = mascara_hud(cfg, largura, altura)
    esq: List[Tuple[int, float]] = []
    dir_: List[Tuple[int, float]] = []
    centros = []
    for y in range(cy0, cy1):
        bl = _berma(cru[y], cx0 - 1, -1, salto_max, hud[y])
        br = _berma(cru[y], cx1, 1, salto_max, hud[y])
        if bl is not None:
            esq.append((y, bl))
        if br is not None:
            dir_.append((y, br))
        if bl is not None and br is not None:
            centros.append((bl + br) / 2.0)
    # E as linhas seguidas acima do carro, onde as bordas são as do troço.
    for (y, c, l) in linhas:
        if y < cy0:
            if c - l / 2 >= 1:
                esq.append((y, c - l / 2))
            if c + l / 2 <= largura - 2:
                dir_.append((y, c + l / 2))
    v.confianca = len(centros) / max(1, cy1 - cy0)
    # Posição: o centro da estrada ao lado do carro.
    if centros:
        v.posicao = float(np.clip((np.median(centros) - carro_x) / meia, -1, 1))
    else:
        junto = [c for (y, c, _l) in linhas if y >= cy0] or [linhas[0][1]]
        v.posicao = float(np.clip((np.mean(junto) - carro_x) / meia, -1, 1))
    # Desvio: cada berma vira uma reta (ajuste robusto: tira os pontos que
    # fogem e reajusta), prolongada até à linha de fuga.
    y_fuga = cfg.fuga * altura
    pontos = []
    for pts in (esq, dir_):
        est = _reta_ate(pts, y_fuga, min_linhas=max(6, (cy1 - cy0) // 4))
        if est is not None:
            pontos.append(float(np.clip(est, -0.5 * largura, 1.5 * largura)))
    if len(pontos) == 2 and abs(pontos[0] - pontos[1]) > 0.6 * largura:
        pontos = [min(pontos, key=lambda p: abs(p - carro_x))]   # uma delas mente
    v.bermas = esq + dir_
    if pontos:
        v.fuga_x = float(np.mean(pontos))
        v.desvio = float(np.clip((v.fuga_x - carro_x) / meia, -1, 1))
    else:
        v.desvio = v.posicao
    # Curva: o pedaço de estrada que se vê acima do carro, longe vs. meio.
    # (Ajustar uma reta às linhas todas dava ±0,6 numa reta: ruído puro.)
    frente = [c for (y, c, _l) in linhas if y < cy0]
    if len(frente) >= 2:
        n = len(frente)
        c_meio = float(np.mean(frente[: max(1, n // 2)]))
        c_longe = float(np.mean(frente[n // 2:]))
        v.curva = float(np.clip((c_longe - c_meio) / meia * 2.0, -1, 1))
    # Corredor à frente do carro (o vetor de colisão): da capota até à linha
    # de fuga, a fração de linhas com estrada no corredor. As 2 primeiras
    # podem ser enfeites do tejadilho (as hastes do vídeo) e não contam.
    meia_l = max(1, (cx1 - cx0) // 3)
    a_, b_ = int(carro_x - meia_l), int(carro_x + meia_l)
    topo_fuga = max(0, int(y_fuga))
    faixa = range(cy0 - 3, topo_fuga - 1, -1)
    if len(faixa):
        livres = 0
        for y in faixa:
            if m[y, a_:b_].mean() < 0.5:
                break
            livres += 1
        v.livre_frente = livres / len(faixa)
    else:
        v.livre_frente = 1.0
    return v


class Visor:
    """Guarda o quadro anterior (para medir se a imagem mexe: carro preso) e
    a cor da estrada, alisada entre quadros. Uma cor muito diferente (o carro
    saiu para a relva) não a muda logo; só se durar `MUDAR_APOS` quadros —
    é outro mapa, ou mudou a hora do dia no jogo."""

    MUDAR_APOS = 120            # ~4 s a 30 quadros/s

    def __init__(self, cfg: ConfigPiloto):
        self.cfg = cfg
        self._anterior: Optional[np.ndarray] = None
        self.referencia: Optional[np.ndarray] = None
        self._diferente = 0

    def _atualizar_referencia(self, rgb: np.ndarray) -> None:
        nova = referencia_estrada(rgb, self.cfg)
        if nova is None:
            return
        if self.referencia is None:
            self.referencia = nova
            return
        longe = float(distancia_cor(nova.reshape(1, 1, 3), self.referencia, self.cfg)[0, 0])
        if longe <= 1.5:              # sombra, outro troço de asfalto: alisa
            self.referencia = 0.85 * self.referencia + 0.15 * nova
            self._diferente = 0
        else:
            self._diferente += 1
            if self._diferente >= self.MUDAR_APOS:
                self.referencia, self._diferente = nova, 0

    def ver(self, rgb: np.ndarray) -> Visao:
        m = None
        if self.cfg.cor_estrada == "auto":
            self._atualizar_referencia(rgb)
            if self.referencia is not None:
                m = mascara_estrada(rgb, self.cfg, self.referencia)
        v = analisar(rgb, self.cfg, mascara=m)
        if self.referencia is not None:
            v.referencia = tuple(int(c) for c in self.referencia)
        cinza = rgb.mean(axis=2)
        if self._anterior is not None and self._anterior.shape == cinza.shape:
            v.movimento = float(np.abs(cinza - self._anterior).mean())
        else:
            v.movimento = 255.0
        self._anterior = cinza
        return v


def reduzir(rgb: np.ndarray, largura: int) -> np.ndarray:
    """Reduz por amostragem (salto inteiro) — rápido e chega para a cor."""
    passo = max(1, rgb.shape[1] // max(1, largura))
    return np.ascontiguousarray(rgb[::passo, ::passo, :3])


# ------------------------------------------------------------------ captura
def retangulo_da_janela_da_frente() -> Optional[Tuple[int, int, int, int]]:
    """Área de cliente (sem barra de título) da janela da frente, em px do ecrã."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    u = ctypes.windll.user32
    h = u.GetForegroundWindow()
    if not h:
        return None
    r = wintypes.RECT()
    if not u.GetClientRect(h, ctypes.byref(r)):
        return None
    p = wintypes.POINT(0, 0)
    u.ClientToScreen(h, ctypes.byref(p))
    if r.right - r.left < 64 or r.bottom - r.top < 64:
        return None
    return p.x, p.y, r.right - r.left, r.bottom - r.top


class Captura:
    """Captura a área de cliente da janela da frente com o mss (~50 fps em
    1080p reduzido). O mss põe o processo "DPI aware" ao arrancar, por isso
    as coordenadas do Windows e as do ecrã batem certo."""

    def __init__(self, cfg: ConfigPiloto):
        import mss

        self.cfg = cfg
        fabrica = getattr(mss, "MSS", None) or mss.mss
        self._mss = fabrica()

    def quadro(self) -> Optional[np.ndarray]:
        rect = retangulo_da_janela_da_frente()
        if rect is None:
            return None
        x, y, w, h = rect
        img = self._mss.grab({"left": x, "top": y, "width": w, "height": h})
        bgra = np.asarray(img)
        return reduzir(bgra[..., 2::-1], self.cfg.largura_analise)

    def fechar(self) -> None:
        try:
            self._mss.close()
        except Exception:
            pass


# ------------------------------------------------------------------ depuração
def desenhar(rgb: np.ndarray, v: Visao, cfg: ConfigPiloto, texto: str = ""):
    """Imagem PIL com a máscara, o caminho seguido e o carro — para afinar."""
    from PIL import Image, ImageDraw

    m = v.mascara if v.mascara is not None else mascara_estrada(rgb, cfg)
    base = rgb.copy()
    base[m] = (base[m] * 0.4 + np.array([255, 0, 255]) * 0.6).astype(np.uint8)
    img = Image.fromarray(base).resize((rgb.shape[1] * 3, rgb.shape[0] * 3), Image.NEAREST)
    d = ImageDraw.Draw(img)
    cx0, cy0, cx1, cy1 = _carro_px(cfg, rgb.shape[1], rgb.shape[0])
    d.rectangle([cx0 * 3, cy0 * 3, cx1 * 3, cy1 * 3], outline=(255, 255, 0), width=2)
    d.line([0, int(cfg.horizonte * rgb.shape[0]) * 3, img.width, int(cfg.horizonte * rgb.shape[0]) * 3],
           fill=(255, 0, 255), width=1)
    for y, c, l in v.linhas[::2]:
        d.line([(c - l / 2) * 3, y * 3, (c + l / 2) * 3, y * 3], fill=(0, 255, 255), width=1)
        d.ellipse([c * 3 - 2, y * 3 - 2, c * 3 + 2, y * 3 + 2], fill=(255, 0, 0))
    for y, x in v.bermas:
        d.rectangle([x * 3 - 1, y * 3 - 1, x * 3 + 1, y * 3 + 1], fill=(255, 255, 255))
    meio = (cx0 + cx1) / 2 * 3
    if v.fuga_x is not None:
        yf = cfg.fuga * rgb.shape[0] * 3
        d.line([meio, cy1 * 3, v.fuga_x * 3, yf], fill=(255, 80, 0), width=3)
    else:
        d.line([meio, cy0 * 3, meio + v.desvio * img.width / 2, cy0 * 3 - 60], fill=(255, 80, 0), width=4)
    d.rectangle([0, 0, img.width, 16], fill=(0, 0, 0))
    d.text((4, 2), texto or (f"desvio {v.desvio:+.2f} curva {v.curva:+.2f} "
                             f"alcance {v.alcance:.2f} livre {v.livre_frente:.2f}"), fill=(255, 255, 255))
    return img
