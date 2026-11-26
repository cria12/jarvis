"""Atalhos da web: "pesquisar lo-fi no YouTube", "abrir um novo Google Doc".

POR QUE ISTO EXISTE (25/11/2026)
Na suite de QA, "pesquisar lo-fi no YouTube" caía no LLM, que respondia
"você pode buscar lo-fi no YouTube diretamente" — sem abrir nada. E "abrir um
novo Google Doc" abria a página inicial do Google (o site "google" do
catálogo casava primeiro). Estes pedidos não precisam de modelo nenhum: são
um URL montado e aberto no navegador.

Só abre URLs de uma lista fechada (os sites abaixo). Nada de URL livre vindo
da fala.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Callable, Optional, Tuple
from urllib.parse import quote_plus

# nome falado -> (nome para dizer, modelo do URL de pesquisa)
SITES_PESQUISA = (
    (r"youtube|you tube|yt", "YouTube", "https://www.youtube.com/results?search_query={q}"),
    (r"youtube music", "YouTube Music", "https://music.youtube.com/search?q={q}"),
    (r"google", "Google", "https://www.google.com/search?q={q}"),
    (r"google imagens|imagens do google|imagens", "Google Imagens",
     "https://www.google.com/search?tbm=isch&q={q}"),
    (r"maps|google maps|mapa|mapas", "Google Maps", "https://www.google.com/maps/search/{q}"),
    (r"wikipedia|wiki", "Wikipédia", "https://pt.wikipedia.org/w/index.php?search={q}"),
    (r"spotify", "Spotify", "https://open.spotify.com/search/{q}"),
    (r"github", "GitHub", "https://github.com/search?q={q}"),
    (r"amazon", "Amazon", "https://www.amazon.es/s?k={q}"),
    (r"netflix", "Netflix", "https://www.netflix.com/search?q={q}"),
)

# "novo Google Doc" -> os atalhos oficiais do Google (*.new)
DOCUMENTOS_NOVOS = (
    (r"(?:google\s+)?(?:doc|docs|documento(?:\s+(?:do|de)\s+google)?)", "documento", "https://docs.new"),
    (r"(?:google\s+)?(?:sheet|sheets|planilha|folha\s+de\s+calculo)(?:\s+(?:do|de)\s+google)?",
     "planilha", "https://sheets.new"),
    (r"(?:google\s+)?(?:slide|slides|apresentacao)(?:\s+(?:do|de)\s+google)?",
     "apresentação", "https://slides.new"),
    (r"(?:google\s+)?(?:form|forms|formulario)(?:\s+(?:do|de)\s+google)?", "formulário",
     "https://forms.new"),
    (r"(?:e-?mail|email|gmail)", "e-mail", "https://mail.google.com/mail/?view=cm&fs=1"),
    (r"evento(?:\s+(?:na|no)\s+(?:agenda|calendario))?|(?:google\s+)?calendar", "evento",
     "https://calendar.new"),
)


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower().strip()
    t = re.sub(r"^\s*(?:(?:ei|hey|ok|o)\s+)?jarvis\b[\s,;:!.-]*", "", t)
    return re.sub(r"[\s.!?]+$", "", t)


_VERBO_PESQUISA = (r"(?:pesquis(?:a|e|ar)|procur(?:a|e|ar)|busc(?:a|e|ar)|encontr(?:a|e|ar)"
                   r"|ach(?:a|e|ar)|abr(?:e|a|ir)|p[oõ]e|toca|tocar)")
_PESQUISA = re.compile(r"^" + _VERBO_PESQUISA + r"\s+(?:por\s+|pelo\s+|pela\s+)?(?P<q>.+?)\s+"
                       r"(?:no|na|em|pelo|pela)\s+(?P<site>[a-z][a-z ]{1,30})$")
_DOC = re.compile(r"^(?:abr(?:e|a|ir)|cri(?:a|e|ar)|come(?:c|ç)(?:a|ar)|inici(?:a|e|ar)|faz|fazer"
                  r"|quero)\s+(?:(?:um|uma|o|a)\s+)?(?:(?:novo|nova)\s+)(?P<tipo>.+)$")


def detectar(texto: str) -> Optional[Tuple[str, str]]:
    """(url, frase) para abrir, ou None."""
    t = _norm(texto)
    if not t:
        return None
    m = _DOC.match(t)
    if m:
        tipo = m.group("tipo").strip()
        for padrao, nome, url in DOCUMENTOS_NOVOS:
            if re.fullmatch(padrao + r"(?:\s+em\s+branco)?", tipo):
                artigo = "uma" if nome in ("planilha", "apresentação") else "um"
                return url, f"Abri {artigo} {nome} novo em branco." if artigo == "um" else \
                    f"Abri {artigo} {nome} nova em branco."
    m = _PESQUISA.match(t)
    if m:
        site = m.group("site").strip()
        q = m.group("q").strip().strip("'\"")
        # "toca/põe X no YouTube" e "pesquisar X no Google"; o Spotify a
        # TOCAR é de core/musica.py (que carrega no play na app).
        if re.match(r"^(?:toca|tocar|p[oõ]e)\b", t) and site == "spotify":
            return None
        for padrao, nome, modelo in sorted(SITES_PESQUISA, key=lambda s: -len(s[0])):
            if re.fullmatch(padrao, site):
                return modelo.format(q=quote_plus(q)), f"Pesquisei {q} no {nome}."
    return None


def tratar(texto: str, abrir: Optional[Callable[[str], object]] = None) -> Optional[str]:
    """A frase a dizer, ou None se não é connosco."""
    achado = detectar(texto)
    if achado is None:
        return None
    url, frase = achado
    try:
        if abrir is None:
            import webbrowser

            abrir = lambda u: webbrowser.open(u, new=2)  # noqa: E731
        abrir(url)
    except Exception as exc:
        return f"Não consegui abrir o navegador: {exc}"
    return frase
