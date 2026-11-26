# -*- coding: utf-8 -*-
"""Resumo do dia: um briefing falado, montado de fontes que não pedem conta.

Portado do `morning_digest` do OpenJarvis — com uma diferença que é o pilar
deste projeto. O deles junta Gmail, Google Calendar, Oura e fala por TTS na
nuvem (Cartesia/OpenAI). Aqui NENHUMA fonte exige conta ou chave:

    data e hora         relógio da máquina
    tempo               Open-Meteo (API pública, sem chave; só a cidade sai daqui)
    notícias            RSS que VOCÊ listar no config (internet, sem conta)
    agenda              um arquivo .ics ou .txt local, se você apontar um
    o próprio JARVIS    fatos guardados, tarefas agendadas para hoje,
                        sugestões de aula pendentes, tamanho do índice

Cada seção é coletada de forma INDEPENDENTE e com timeout curto. Uma fonte
fora do ar vira uma frase ("não consegui ver o tempo") e as outras seguem —
um resumo que trava por causa de um feed RSS morto não é resumo.

O texto final é montado SEM LLM: são dados, não opinião. Passar por um modelo
custaria segundos e daria a ele a chance de inventar um compromisso que não
existe. O LLM entra só se você pedir ("comenta o resumo").
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, List, Optional
from xml.etree import ElementTree

TIMEOUT_S = 6.0
LEMBRETE = re.compile(r"^lembrete:\s*", re.IGNORECASE)
DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
        "sexta-feira", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]

# Códigos WMO que o Open-Meteo devolve, em português falado.
TEMPO_WMO = {
    0: "céu limpo", 1: "quase limpo", 2: "parcialmente nublado", 3: "nublado",
    45: "névoa", 48: "névoa com geada", 51: "garoa fraca", 53: "garoa",
    55: "garoa forte", 61: "chuva fraca", 63: "chuva", 65: "chuva forte",
    71: "neve fraca", 73: "neve", 75: "neve forte", 80: "pancadas de chuva",
    81: "pancadas fortes", 82: "pancadas violentas", 95: "trovoadas",
    96: "trovoadas com granizo", 99: "trovoadas fortes com granizo",
}


@dataclass
class Secao:
    nome: str
    texto: str          # o que será FALADO
    ok: bool = True
    ms: float = 0.0
    itens: List[dict] = field(default_factory=list)   # para o painel

    def para_json(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Resumo:
    secoes: List[Secao] = field(default_factory=list)
    gerado_em: float = 0.0

    def texto(self) -> str:
        return " ".join(s.texto for s in self.secoes if s.texto.strip())

    def para_json(self) -> dict:
        return {"gerado_em": self.gerado_em,
                "secoes": [s.para_json() for s in self.secoes],
                "texto": self.texto()}


def _medir(nome: str, fn: Callable[[], Secao]) -> Secao:
    t0 = time.perf_counter()
    try:
        sec = fn()
    except Exception as exc:
        sec = Secao(nome, "", ok=False)
        sec.itens = [{"erro": f"{type(exc).__name__}: {exc}"}]
    sec.nome = nome
    sec.ms = (time.perf_counter() - t0) * 1000
    return sec


# ---------------------------------------------------------------- seções
def secao_data(agora: Optional[datetime] = None) -> Secao:
    a = agora or datetime.now()
    saud = "Bom dia" if a.hour < 12 else ("Boa tarde" if a.hour < 18 else "Boa noite")
    return Secao("data", f"{saud}. Hoje é {DIAS[a.weekday()]}, {a.day} de "
                         f"{MESES[a.month - 1]}, e são {a.hour} horas e {a.minute:02d}.")


def secao_tempo(cidade: str, lat: float = 0.0, lon: float = 0.0) -> Secao:
    """Open-Meteo: sem chave, sem conta. Se faltar lat/lon, geocodifica a cidade."""
    if not cidade and not (lat and lon):
        return Secao("tempo", "", ok=False, itens=[{"erro": "sem cidade no config"}])
    if not (lat and lon):
        q = urllib.parse.urlencode({"name": cidade, "count": 1, "language": "pt"})
        with urllib.request.urlopen(
                f"https://geocoding-api.open-meteo.com/v1/search?{q}", timeout=TIMEOUT_S) as r:
            achados = json.load(r).get("results") or []
        if not achados:
            return Secao("tempo", f"Não achei a cidade {cidade} para ver o tempo.", ok=False)
        lat, lon = achados[0]["latitude"], achados[0]["longitude"]
        cidade = achados[0].get("name", cidade)
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "timezone": "auto",
        "current": "temperature_2m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "forecast_days": 1,
    })
    with urllib.request.urlopen(f"https://api.open-meteo.com/v1/forecast?{q}",
                                timeout=TIMEOUT_S) as r:
        d = json.load(r)
    atual = d.get("current", {})
    diario = d.get("daily", {})
    temp = round(atual.get("temperature_2m", 0))
    ceu = TEMPO_WMO.get(int(atual.get("weather_code", -1)), "tempo indefinido")
    mx = round((diario.get("temperature_2m_max") or [temp])[0])
    mn = round((diario.get("temperature_2m_min") or [temp])[0])
    chuva = int((diario.get("precipitation_probability_max") or [0])[0])
    texto = (f"Em {cidade} faz {temp} graus, {ceu}. Hoje vai de {mn} a {mx} graus")
    texto += f", com {chuva} por cento de chance de chuva." if chuva >= 30 else "."
    return Secao("tempo", texto, itens=[{"cidade": cidade, "temp": temp, "ceu": ceu,
                                         "min": mn, "max": mx, "chuva_pct": chuva}])


def secao_noticias(feeds: List[dict], por_feed: int = 2) -> Secao:
    """RSS/Atom. Só manchetes: ler descrição inteira em voz alta é insuportável."""
    if not feeds:
        return Secao("noticias", "", ok=False, itens=[{"erro": "nenhum feed no config"}])
    manchetes: List[dict] = []
    falhas = 0
    for f in feeds[:6]:
        nome, url = str(f.get("nome", "")), str(f.get("url", ""))
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers={"User-Agent": "JARVIS/1.0"}),
                    timeout=TIMEOUT_S) as r:
                raiz = ElementTree.fromstring(r.read())
        except Exception:
            falhas += 1
            continue
        # Só o <title> FILHO de cada <item> (RSS) ou <entry> (Atom). Varrer
        # todos os <title> do documento pegava o do canal ("g1"), o da
        # imagem e o <media:title> — verificado ao vivo: saiu "G1: g1".
        vistos: set = set()
        titulos: List[str] = []
        for no in raiz.iter():
            if not (no.tag.endswith("item") or no.tag.endswith("entry")):
                continue
            for filho in no:
                if filho.tag.endswith("title") and "media" not in filho.tag:
                    t = _limpar(filho.text or "")
                    if t and t.lower() not in vistos:
                        vistos.add(t.lower())
                        titulos.append(t)
                    break
            if len(titulos) >= por_feed:
                break
        manchetes += [{"fonte": nome, "titulo": t} for t in titulos]
    if not manchetes:
        return Secao("noticias", "Não consegui ler as notícias agora.", ok=False)
    partes = []
    for fonte in dict.fromkeys(m["fonte"] for m in manchetes):
        ts = [m["titulo"] for m in manchetes if m["fonte"] == fonte]
        partes.append(f"{fonte}: " + "; ".join(ts))
    texto = "Nas notícias. " + ". ".join(partes) + "."
    return Secao("noticias", texto, ok=falhas < len(feeds), itens=manchetes)


def secao_agenda(caminho: str, hoje: Optional[date] = None) -> Secao:
    """Um .ics (exportado do seu calendário) ou um .txt com uma linha por
    compromisso ("14:00 dentista"). Só o que é de HOJE."""
    if not caminho:
        return Secao("agenda", "", ok=False, itens=[{"erro": "sem arquivo de agenda"}])
    p = Path(caminho).expanduser()
    if not p.is_file():
        return Secao("agenda", "", ok=False, itens=[{"erro": f"não achei {p}"}])
    hoje = hoje or date.today()
    eventos = _ler_ics(p, hoje) if p.suffix.lower() == ".ics" else _ler_txt(p)
    if not eventos:
        return Secao("agenda", "Sua agenda de hoje está livre.", itens=[])
    partes = [f"às {e['hora']}, {e['titulo']}" if e.get("hora") else e["titulo"]
              for e in eventos[:6]]
    plural = "compromissos" if len(eventos) != 1 else "compromisso"
    return Secao("agenda", f"Você tem {len(eventos)} {plural} hoje: " + "; ".join(partes) + ".",
                 itens=eventos)


def _ler_txt(p: Path) -> List[dict]:
    eventos = []
    for linha in p.read_text(encoding="utf-8", errors="replace").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#"):
            continue
        m = re.match(r"^(\d{1,2}[:h]\d{2})\s*[-–]?\s*(.+)$", linha)
        if m:
            eventos.append({"hora": m.group(1).replace("h", ":"), "titulo": m.group(2)})
        else:
            eventos.append({"hora": "", "titulo": linha})
    return sorted(eventos, key=lambda e: e["hora"] or "99")


def _ler_ics(p: Path, hoje: date) -> List[dict]:
    """Parser mínimo de VEVENT: DTSTART e SUMMARY. Ignora recorrência —
    um RRULE mal interpretado colocaria reunião onde não há."""
    eventos, atual = [], {}
    alvo = hoje.strftime("%Y%m%d")
    for linha in p.read_text(encoding="utf-8", errors="replace").splitlines():
        linha = linha.strip()
        if linha == "BEGIN:VEVENT":
            atual = {}
        elif linha == "END:VEVENT":
            ini = atual.get("DTSTART", "")
            if ini.startswith(alvo):
                hora = f"{ini[9:11]}:{ini[11:13]}" if len(ini) >= 13 and "T" in ini else ""
                eventos.append({"hora": hora, "titulo": atual.get("SUMMARY", "(sem título)")})
            atual = {}
        elif ":" in linha:
            chave, _, valor = linha.partition(":")
            chave = chave.split(";", 1)[0]
            if chave in ("DTSTART", "SUMMARY"):
                atual[chave] = valor
    return sorted(eventos, key=lambda e: e["hora"] or "99")


def secao_jarvis(assistente) -> Secao:
    """O que o próprio JARVIS sabe do seu dia."""
    partes, itens = [], []
    ag = getattr(assistente, "agendador", None)
    if ag is not None:
        fim_do_dia = datetime.now().replace(hour=23, minute=59, second=59).timestamp()
        hoje = [t for t in ag.listar("ativa") if t.proxima and t.proxima <= fim_do_dia]
        if hoje:
            def _sem_prefixo(p: str) -> str:
                return LEMBRETE.sub("", p)

            desc = "; ".join(
                f"às {time.strftime('%H:%M', time.localtime(t.proxima))} "
                f"{_sem_prefixo(t.pergunta)}" for t in hoje[:4])
            partes.append(f"Tenho {len(hoje)} lembrete{'s' if len(hoje) != 1 else ''} "
                          f"para hoje: {desc}.")
            itens += [t.para_json() for t in hoje]
    aula = getattr(assistente, "aula", None)
    if aula is not None and aula.ativa:
        pend = len(aula.pendentes())
        if pend:
            partes.append(f"O modo aula está ligado com {pend} sugestões esperando.")
    mem = getattr(assistente, "memoria", None)
    if mem is not None:
        try:
            n = mem.estatisticas().get("fatos", 0)
            if n:
                partes.append(f"Guardo {n} fato{'s' if n != 1 else ''} sobre você.")
        except Exception:
            pass
    return Secao("jarvis", " ".join(partes), itens=itens)


def _limpar(t: str) -> str:
    import html

    t = html.unescape(re.sub(r"<[^>]+>", "", t or ""))
    # "Título • Tecnoblog": o nome do site no fim é ruído para ouvir.
    t = re.sub(r"\s*[•|\-–—]\s*[A-Za-zÀ-ú0-9 ]{2,24}$", "", t)
    return re.sub(r"\s+", " ", t).strip()[:140]


# ---------------------------------------------------------------- montagem
def montar(cfg, assistente=None, agora: Optional[datetime] = None) -> Resumo:
    r = cfg.resumo
    res = Resumo(gerado_em=time.time())
    secoes = {
        "data": lambda: secao_data(agora),
        "tempo": lambda: secao_tempo(r.cidade, r.latitude, r.longitude),
        "agenda": lambda: secao_agenda(r.agenda),
        "jarvis": lambda: secao_jarvis(assistente) if assistente else Secao("jarvis", ""),
        "noticias": lambda: secao_noticias([f.model_dump() for f in r.feeds], r.manchetes_por_feed),
    }
    for nome in r.secoes:
        fn = secoes.get(nome)
        if fn is None:
            continue
        res.secoes.append(_medir(nome, fn))
    return res
