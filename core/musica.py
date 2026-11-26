# -*- coding: utf-8 -*-
"""Pôr a tocar uma música PELO NOME no Spotify do PC.

O PEDIDO (23/10): "ele não consegue pesquisar a música pedida no Spotify".
O JARVIS só controlava o que já tocava (pausa, próxima — core/controlo_pc.py);
"põe lo-fi" não tinha a quem ir.

COMO, sem a API do Spotify (que pede conta de programador e login):
  1. `spotify:search:<pedido>` abre a app do PC já na página de resultados;
  2. a UI Automation (adapters/uia.py) encontra o botão "Play" do MELHOR
     RESULTADO — não o da barra de baixo (que só retoma o que estava), nem
     os "Tocar <artista>" da biblioteca à esquerda — e carrega nele.
  Visto ao vivo nesta máquina: o Spotify (Chromium) só expõe os controlos
  depois do primeiro pedido de acessibilidade, por isso a procura repete-se
  durante uns segundos.

Sem a app (ou se o botão não aparecer), abre-se a pesquisa e diz-se a
verdade: "abri a pesquisa, mas não consegui carregar no play".
"""
from __future__ import annotations

import re
import time
from typing import Callable, List, Optional, Tuple
from urllib.parse import quote

_NOME_MUSICAL = r"(?:m[úu]sica|can[çc][ãa]o|playlist|[áa]lbum|r[áa]dio|podcast)"
# "põe/coloca/mete/bota X" só é música com sinal claro: o Spotify, um nome
# musical ou "a tocar" — "põe isto em tópicos" é do reescrever, "põe o
# volume a 30" do controlo do PC.
_POE = re.compile(
    r"^\s*(?:p[õo]e|ponha|coloca|coloque|mete|bota|reproduz|reproduza)\s+"
    r"(?:(?:a|o|um|uma)\s+)?(?P<q>.+?)\s*[.!?]*\s*$", re.IGNORECASE)
_TOCA = re.compile(
    r"^\s*(?:toca|toque|tocar)\s+(?!(?:no|na|nos|nas|em)\b)"
    r"(?:(?:a|o|um|uma)\s+)?(?P<q>.+?)\s*[.!?]*\s*$", re.IGNORECASE)
_OUVIR = re.compile(
    r"^\s*(?:eu\s+)?(?:quero|queria|gostava\s+de|apetece-me)\s+(?:de\s+)?ouvir\s+"
    r"(?:(?:a|o|um|uma)\s+)?(?P<q>.+?)\s*[.!?]*\s*$", re.IGNORECASE)
_PROCURA = re.compile(
    r"^\s*(?:procura|pesquisa|busca)\s+(?P<q>.+?)\s+no\s+spotify\s*[.!?]*\s*$", re.IGNORECASE)
_NO_SPOTIFY = re.compile(r"\s*(?:no|pelo|do)\s+spotify\b", re.IGNORECASE)
_A_TOCAR = re.compile(r"\s+a\s+tocar\b", re.IGNORECASE)
_PREFIXO = re.compile(r"^(?:a\s+|o\s+)?" + _NOME_MUSICAL + r"\s+(?:d[aeo]s?\s+)?", re.IGNORECASE)
# "toca a próxima", "toca outra vez": é o controlo do leitor, não uma busca.
_DO_LEITOR = re.compile(
    r"^(?:a\s+)?(?:pr[óo]xima|anterior|seguinte|outra(?:\s+vez)?|de\s+novo|m[úu]sica)\s*$",
    re.IGNORECASE)


# "Pode colocar…", "Consegues pôr…", "Quero que toques…" (23/10, ao vivo:
# "Pode colocar a música mais ouvida atual no meu Spotify" não era ouvido).
_EDUCADO = re.compile(
    r"^\s*(?:por\s+favor[,\s]+)?(?:(?:voc[êe]\s+|tu\s+)?(?:pode|podes|consegue|consegues|"
    r"poderia|podia|podias)\s+(?:me\s+)?|(?:eu\s+)?(?:quero|queria)\s+que\s+(?:voc[êe]\s+|tu\s+)?)",
    re.IGNORECASE)
_VERBO_CONJUGADO = [(re.compile(r"^(?:coloque|coloques|colocar)\b", re.I), "coloca"),
                    (re.compile(r"^(?:ponha|ponhas|p[ôo]r)\b", re.I), "põe"),
                    (re.compile(r"^(?:toque|toques)\b", re.I), "toca"),
                    (re.compile(r"^(?:meta|metas|meter)\b", re.I), "mete")]
# "a música mais ouvida (atual|do momento)": o primeiro lugar do Top 50.
_MAIS_OUVIDA = re.compile(
    r"^(?:as?\s+)?(?:m[úu]sicas?\s+)?mais\s+(?:ouvidas?|tocadas?|escutadas?|famosas?|populares?)"
    r"(?:\s+(?:atual|atualmente|agora|do\s+momento|de\s+hoje|hoje|em\s+portugal|no\s+brasil))*$",
    re.IGNORECASE)


def detectar(texto: str) -> Optional[Tuple[str, bool]]:
    """(o que procurar, tocar?) ou None. tocar=False é só "procura X no Spotify"."""
    from core.generator import remover_vocativo

    t = remover_vocativo(texto or "").strip()
    t = _EDUCADO.sub("", t, count=1).strip()
    for padrao, normal in _VERBO_CONJUGADO:
        t = padrao.sub(normal, t, count=1)
    t = re.sub(r"\s*(?:no|pelo)\s+meu\s+spotify\b", " no spotify", t, flags=re.IGNORECASE)
    if not t:
        return None
    m = _PROCURA.match(t)
    if m:
        return (m.group("q").strip(), False)
    for padrao in (_TOCA, _OUVIR, _POE):
        m = padrao.match(t)
        if not m:
            continue
        q = m.group("q")
        sinal = bool(_NO_SPOTIFY.search(q) or _A_TOCAR.search(q) or
                     re.match(r"(?:a\s+|o\s+)?" + _NOME_MUSICAL + r"\b", q, re.IGNORECASE))
        if padrao is _POE and not sinal:
            return None
        q = _A_TOCAR.sub("", _NO_SPOTIFY.sub("", q)).strip(" ,")
        if _MAIS_OUVIDA.match(q):
            return ("Top 50 Global", True)
        q = _PREFIXO.sub("", q).strip()
        if not q or _DO_LEITOR.match(q):
            return None
        return (q, True)
    return None


# ------------------------------------------------------------ o Spotify
def _janela_spotify() -> Optional[int]:
    import ctypes
    from ctypes import wintypes

    import psutil

    u = ctypes.windll.user32
    achadas: List[int] = []
    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def visita(h, _):
        if not u.IsWindowVisible(h) or not u.GetWindowTextLengthW(h):
            return True
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        try:
            if "spotify" in psutil.Process(pid.value).name().lower():
                achadas.append(int(h))
        except Exception:
            pass
        return True

    u.EnumWindows(CB(visita), 0)
    return achadas[0] if achadas else None


def _retangulo_janela(hwnd: int) -> Tuple[int, int, int, int]:
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


_PLAY = re.compile(r"^(?:play|tocar|reproduzir)\b", re.IGNORECASE)


def escolher_play(controlos, janela: Tuple[int, int, int, int]):
    """O "Play" do melhor resultado: no painel central (fora da biblioteca à
    esquerda e da barra do leitor em baixo), o mais acima."""
    jx, jy, jl, ja = janela
    candidatos = []
    for c in controlos:
        if getattr(c, "tipo", 0) != 50000 or not _PLAY.match(getattr(c, "nome", "")):
            continue
        x, y, l, a = c.retangulo
        if x < jx + jl * 0.30:
            continue                      # "Tocar <artista>" da biblioteca
        if y > jy + ja - 160 or y < jy + 100:
            continue                      # barra do leitor / barra de cima
        candidatos.append((y, x, c))
    if not candidatos:
        return None
    candidatos.sort(key=lambda t: (t[0], t[1]))
    return candidatos[0][2]


def tocar(consulta: str, so_procurar: bool = False, *,
          abrir: Optional[Callable[[str], None]] = None, leitor=None,
          janela_spotify: Callable[[], Optional[int]] = _janela_spotify,
          retangulo: Callable[[int], tuple] = _retangulo_janela,
          esperar_s: float = 8.0, dormir: Callable[[float], None] = time.sleep) -> str:
    """Abre a pesquisa e (se pedido) carrega no Play do melhor resultado."""
    linux_sem_app = False
    if abrir is None:
        import shutil
        import sys

        from adapters.sistema import abrir_no_sistema

        abrir = abrir_no_sistema
        # Linux: o xdg-open de "spotify:" não falha quando não há Spotify —
        # só não acontece nada. Sem a app, vai direto ao Spotify Web.
        linux_sem_app = sys.platform.startswith("linux") and not shutil.which("spotify")
    try:
        if linux_sem_app:
            raise FileNotFoundError("spotify")
        abrir("spotify:search:" + quote(consulta))
    except Exception:
        try:
            import webbrowser

            webbrowser.open("https://open.spotify.com/search/" + quote(consulta))
            if linux_sem_app:
                return (f"O Spotify não está instalado neste PC; abri a pesquisa de "
                        f"{consulta} no Spotify do navegador.")
            return f"Abri a pesquisa de {consulta} no Spotify do navegador."
        except Exception:
            return "Não consegui abrir o Spotify."
    if so_procurar:
        return f"Procurei {consulta} no Spotify."
    if leitor is None:
        try:
            from adapters.uia import LeitorUIA

            leitor = LeitorUIA()
        except Exception:
            return f"Abri a pesquisa de {consulta} no Spotify; carrega no play."
    dormir(1.5)                                   # a página de resultados a carregar
    fim = time.monotonic() + esperar_s
    while True:
        try:
            hwnd = janela_spotify()
            if hwnd:
                botao = escolher_play(leitor.listar(hwnd), retangulo(hwnd))
                if botao is not None:
                    leitor.invocar(botao)
                    return f"A tocar {consulta} no Spotify."
        except Exception:
            pass
        if time.monotonic() >= fim:
            return (f"Abri a pesquisa de {consulta} no Spotify, mas não consegui "
                    f"carregar no play.")
        dormir(0.5)
