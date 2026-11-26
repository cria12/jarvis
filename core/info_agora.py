# -*- coding: utf-8 -*-
"""Informação de AGORA, com dados reais: tempo, câmbio, bitcoin, notícias.

O CASO QUE MOTIVOU (18/10): com o PC desligado, "como está o tempo?" pelo
WhatsApp recebia "para pesquisar na internet preciso do PC". Era honesto —
o modelo da VPS inventava previsões de cabeça antes da recusa (01/10) —, mas
a VPS está ligada à internet o dia todo e estas perguntas não precisam de
pesquisa nenhuma: há APIs públicas, sem conta nem chave, que respondem em
milissegundos. Pior: com o PC ligado, a pergunta ia pela ponte até casa para
voltar com o mesmo número que a VPS podia ter pedido sozinha.

    tempo      Open-Meteo        (o mesmo do resumo do dia)
    câmbio     api.frankfurter.app  (taxas do Banco Central Europeu)
    bitcoin    CoinGecko simple/price
    notícias   os RSS do config (core/resumo_dia.secao_noticias)

Como no resumo do dia: SEM LLM (são dados, não opinião — e o modelo é quem
inventava), timeout curto, e cada fonte falha sozinha com uma frase honesta.

A DETEÇÃO é a parte delicada. "Não tenho tempo", "quanto tempo falta?", "a
temperatura do forno", "o que é o bitcoin?", "notícias do Benfica" NÃO são
pedidos daqui — e cada falso positivo trocaria uma resposta boa do modelo
(ou uma recusa honesta) por um boletim meteorológico que ninguém pediu. Por
isso: só frases com contexto inequívoco, e o específico antes do genérico
("cotação do bitcoin" é bitcoin, não câmbio).
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

TIMEOUT_S = 6.0
FUSO_PADRAO = "Europe/Lisbon"

Pedido = Tuple[str, dict]


# ------------------------------------------------------------------ rede
def _obter_json(url: str, timeout: float = TIMEOUT_S) -> dict:
    """O ÚNICO ponto de rede deste módulo — os testes trocam-no por um dublê.

    User-Agent explícito: o CoinGecko recusa (403) o "Python-urllib" de
    origem em parte dos pedidos."""
    pedido = urllib.request.Request(url, headers={"User-Agent": "JARVIS/1.0",
                                                  "Accept": "application/json"})
    with urllib.request.urlopen(pedido, timeout=timeout) as r:
        return json.load(r)


def agora_local() -> datetime:
    """A hora de Portugal, com fuso. O contentor da VPS pode estar em UTC
    (visto a 30/09: uma hora a menos); sem tzdata (o Windows não o traz),
    cai na hora local da máquina, que no PC já é a de casa."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(os.environ.get("JARVIS_FUSO") or FUSO_PADRAO))
    except Exception:
        return datetime.now().astimezone()


# ------------------------------------------------------------- números
def _num(valor: float, casas: int = 2) -> str:
    """1234.5 -> "1.234,50": como se lê em Portugal e no Brasil."""
    texto = f"{valor:,.{casas}f}"
    return texto.replace(",", "§").replace(".", ",").replace("§", ".")


def _casas(valor: float) -> int:
    return 4 if abs(valor) < 0.1 else 2


# --------------------------------------------------------------- moedas
_MOEDA = (r"(?:euros?|d[óo]lar(?:es)?|usd|reais|real|brl"
          r"|libras?(?:\s+esterlinas?)?|gbp)")
NOMES = {"EUR": ("euro", "euros"), "USD": ("dólar", "dólares"),
         "BRL": ("real", "reais"), "GBP": ("libra", "libras")}


def _codigo(palavra: str) -> str:
    p = palavra.lower().strip()
    if p.startswith("eur"):
        return "EUR"
    if p.startswith(("d", "usd")):
        return "USD"
    if p.startswith(("rea", "brl")):
        return "BRL"
    return "GBP"


# "100 euros em dólares", "50 reais para euros"
_CONVERTER = re.compile(
    rf"(?P<valor>\d+(?:[.,]\d+)?)\s*(?P<de>{_MOEDA})\s+(?:em|para|pra|a)\s+"
    rf"(?P<para>{_MOEDA})\b", re.IGNORECASE)
# "quantos reais vale um euro?"
_QUANTOS = re.compile(
    rf"\bquant[oa]s\s+(?P<para>{_MOEDA})\s+(?:[ée]|s[ãa]o|vale|valem|d[áa]|custa)\s+"
    rf"(?:um|uma|1)\s+(?P<de>{_MOEDA})\b", re.IGNORECASE)
# "cotação do dólar", "câmbio do euro", "quanto está o dólar?", "dólar hoje".
# "cotação" SÓ com moeda ou sozinha: "cotação das ações da Apple" é pesquisa.
_CAMBIO = re.compile(
    rf"\bcota[çc][ãa]o\s+(?:d[oa]s?\s+|de\s+)?(?:{_MOEDA}|hoje\b|agora\b)"
    rf"|\bcota[çc][ãa]o\s*[?.!]*$"
    rf"|\bc[âa]mbio\s+(?:d[oa]s?\s+|de\s+)?(?:{_MOEDA}|hoje\b|agora\b)"
    rf"|\bc[âa]mbio\s*[?.!]*$"
    rf"|\b(?:quanto|como)\s+(?:est[áa]|t[áa]|vale|custa|anda|[ée])\s+"
    rf"(?:o\s+|a\s+|um\s+|uma\s+)?{_MOEDA}\b"
    rf"|\b(?:pre[çc]o|valor)\s+d[oa]\s+{_MOEDA}\b"
    rf"|\b{_MOEDA}\s+(?:hoje|agora|a\s+quanto|vale\s+quanto"
    rf"|(?:est[áa]|t[áa])\s+(?:a\s+quanto|em\s+quanto|cotad\w*|hoje|agora|alto|baixo"
    rf"|caro|barato)\b)",
    re.IGNORECASE)
_MOEDAS_NO_TEXTO = re.compile(rf"\b{_MOEDA}\b", re.IGNORECASE)

# --------------------------------------------------------------- bitcoin
_BITCOIN = re.compile(r"\b(?:bitcoins?|btc)\b", re.IGNORECASE)
_BITCOIN_PRECO = re.compile(
    r"\b(?:pre[çc]o|cota[çc][ãa]o|valor|quanto|hoje|agora|est[áa]|t[áa]|vale|custa"
    r"|subiu|desceu|caiu)\b", re.IGNORECASE)
# "o que é o bitcoin?" é explicação, e o modelo responde-a bem.
_EXPLICAR = re.compile(
    r"\bo\s+que\s+(?:[ée]|s[ãa]o)\b|\bcomo\s+funciona|\bexplic|\bminer|\bhist[óo]ria"
    r"|\bquem\s+(?:criou|inventou)", re.IGNORECASE)

# ----------------------------------------------------------------- tempo
# "não tenho tempo", "quanto tempo falta", "tempo de cozedura": a palavra
# "tempo" sozinha não diz nada. Só com o contexto do céu.
_CHUVA = re.compile(
    r"\bvai\s+chover\b|\b(?:est[áa]|t[áa])\s+(?:a\s+)?chov(?:er|endo)\b"
    r"|\bchove\s+(?:hoje|amanh[ãa])\b|\b(?:chance|probabilidade|risco)\s+de\s+chuva\b"
    r"|\bguarda[\s-]?chuva\b", re.IGNORECASE)
_TEMPO_DO_RELOGIO = re.compile(
    r"\b(?:tenho|tens|tem|temos|t[êe]m|ter|terei|teria|tive|sem|falta\s+de|a)\s+"
    r"(?:\w+\s+)?tempo\b", re.IGNORECASE)
_CLIMA_CLARO = re.compile(
    r"\bprevis[ãa]o\b|\bclima\b|\bgraus\b|\btemperatura\b|\bcomo\s+(?:est[áa]|t[áa]|vai)\b",
    re.IGNORECASE)
_TEMPO = re.compile(
    r"\bprevis[ãa]o\s+do\s+tempo\b"
    r"|\bcomo\s+(?:est[áa]|t[áa]|vai\s+estar|vai\s+ficar|fica|ficar[áa]|anda)\s+o\s+"
    r"(?:tempo|clima)\b"
    r"|\bquantos\s+graus\b"
    r"|\b(?:faz|est[áa]|t[áa]|vai\s+fazer|vai\s+estar)\s+(?:muito\s+|um\s+)?"
    r"(?:frio|calor|sol)\b"
    r"|\b(?:tempo|clima|temperatura)\s+(?:de\s+|para\s+|pra\s+)?"
    r"(?:hoje|amanh[ãa]|agora|l[áa]\s+fora)\b"
    r"|\bqual\s+(?:[ée]\s+)?a\s+temperatura\b(?!\s+(?:d[oae]s?|para|pra|ideal|certa|de))"
    r"|^\s*(?:e\s+)?(?:o\s+)?(?:tempo|clima)\s*[?!.]*$",
    re.IGNORECASE)
# "…o tempo em Lisboa", "vai chover no Porto amanhã?": a cidade é o que
# sobra DEPOIS da frase do tempo. "no fim de semana" e "em casa" não são
# cidades — sem esta lista, o geocodificador achava "Praia" (Cabo Verde)
# em "vai chover na praia?".
_CIDADE = re.compile(
    r"^\s*(?:(?:hoje|amanh[ãa]|agora)\s+)?(?:em|no|na|para|pra)\s+"
    r"(?P<cidade>[^?!.,\d]+?)\s*(?:hoje|amanh[ãa]|agora|l[áa]\s+fora)?\s*[?!.]*$",
    re.IGNORECASE)
_NAO_CIDADES = {"casa", "rua", "praia", "cidade", "semana", "fim de semana", "manhã",
                "manha", "tarde", "noite", "rua", "trabalho", "escola", "aqui", "lá fora"}

# -------------------------------------------------------------- notícias
_NOTICIAS = re.compile(r"\bnot[íi]cias\b|\bmanchetes\b|\bnot[íi]cia\s+do\s+dia\b",
                       re.IGNORECASE)
# "notícias do Benfica" pede um TEMA que os RSS do config não têm: é
# pesquisa, e continua a ser do PC. "notícias do dia/de hoje" não é tema.
_NOTICIAS_DE_ALGO = re.compile(
    r"\b(?:not[íi]cias?|manchetes)\s+(?:sobre|acerca|d[oa]s?|de|em|no|na)\s+"
    r"(?!hoje\b|agora\b|dia\b|hj\b)", re.IGNORECASE)


# -------------------------------------------------------------- detetar
def detectar(texto: str) -> Optional[Pedido]:
    """(tipo, dados) se o pedido é informação de agora que sabemos dar, ou None.

    tipo: "resumo" | "bitcoin" | "cambio" | "tempo" | "noticias" | "aulas" |
    "look" | "bom_dia" | "avaliacoes".
    """
    from core.generator import remover_vocativo
    from core import mensagens
    from core.tools import detectar_agendamento, detectar_modo_na_fala

    t = remover_vocativo(texto or "").strip()
    if not t:
        return None
    # "todo dia às 8 diz como está o tempo" é AGENDAR, e "manda ao Papai que
    # vai chover" é um recado: os donos dessas ordens vêm antes.
    if detectar_agendamento(t) is not None or mensagens.detectar(t) is not None:
        return None
    # Testes e trabalhos (core/avaliacoes.py, 11/11) antes da roupa, das aulas
    # e do tempo: "tenho teste de Matemática amanhã" tem "amanhã", como "vai
    # chover amanhã?". As mudanças, com a ponte de pé, vão ao PC (ver
    # interfaces/app.py, _info_na_vps): o PC é a fonte da lista.
    from core import avaliacoes

    aval = avaliacoes.detectar(t, agora_local().date())
    if aval is not None:
        return ("avaliacoes", aval)
    # A roupa (core/look_do_dia.py, 07/11) antes das aulas e do tempo: "que
    # roupa visto com esta chuva?" e "o que visto para as aulas?" são o look.
    from core import look_do_dia

    look = look_do_dia.detectar(t)
    if look is not None:
        return ("look", look)
    # O horário escolar (core/horario.py) antes do tempo e do resto: "que
    # aulas tenho amanhã?" tem "amanhã", como "vai chover amanhã?".
    from core import horario

    aulas = horario.detectar(t, agora_local().date())
    if aulas is not None:
        return ("aulas", aulas)
    if detectar_modo_na_fala(t) == ("resumo_dia", None):
        return ("resumo", {})
    # "Bom dia, Jarvis" de manhã (core/bom_dia.py): o resumo, uma vez por
    # dia; o `responder` é que sabe se hoje já foi dado. À tarde não é
    # daqui: o modelo responde ao cumprimento como sempre.
    from core import bom_dia

    if bom_dia.e_bom_dia(texto) and bom_dia.de_manha(agora_local()):
        return ("bom_dia", {})

    if _BITCOIN.search(t) and not _EXPLICAR.search(t) and (
            _BITCOIN_PRECO.search(t) or re.fullmatch(r"\s*(?:e\s+)?(?:o\s+)?(?:bitcoins?|btc)\s*[?!.]*", t, re.IGNORECASE)):
        moedas = [_codigo(m) for m in _MOEDAS_NO_TEXTO.findall(t)]
        return ("bitcoin", {"moedas": moedas})

    m = _CONVERTER.search(t)
    if m:
        return ("cambio", {"de": _codigo(m.group("de")), "para": [_codigo(m.group("para"))],
                           "valor": float(m.group("valor").replace(",", "."))})
    m = _QUANTOS.search(t)
    if m:
        return ("cambio", {"de": _codigo(m.group("de")), "para": [_codigo(m.group("para"))],
                           "valor": 1.0})
    if _CAMBIO.search(t) and not _EXPLICAR.search(t):
        return ("cambio", _par_de_moedas(t))

    chuva = _CHUVA.search(t)
    tempo = chuva or _TEMPO.search(t)
    # "não tenho tempo hoje", "sem tempo agora": o tempo do relógio, não o do
    # céu (18/10, apanhado na revisão do merge). Só o ramo genérico
    # "tempo + hoje/agora" cai nisto; "como está o tempo", "graus" e a chuva
    # continuam a ser clima.
    if tempo and not chuva and _TEMPO_DO_RELOGIO.search(t) and not _CLIMA_CLARO.search(t):
        tempo = None
    if tempo:
        quando = "amanha" if re.search(r"\bamanh[ãa]\b", t, re.IGNORECASE) else "hoje"
        return ("tempo", {"quando": quando, "chuva": bool(chuva),
                          "cidade": _cidade_depois(t[tempo.end():])})

    if _NOTICIAS.search(t) and not _NOTICIAS_DE_ALGO.search(t):
        return ("noticias", {})
    return None


def _par_de_moedas(t: str) -> dict:
    """De que moeda para quais. Sem moeda nenhuma ("cotação?"), o euro — é a
    do dono, em Portugal; o real entra sempre porque é a de casa, no Brasil."""
    moedas = list(dict.fromkeys(_codigo(m) for m in _MOEDAS_NO_TEXTO.findall(t)))
    if len(moedas) >= 2:
        return {"de": moedas[0], "para": moedas[1:2], "valor": 1.0}
    if not moedas or moedas[0] == "EUR":
        return {"de": "EUR", "para": ["USD", "BRL"], "valor": 1.0}
    de = moedas[0]
    return {"de": de, "para": ["EUR", "BRL"] if de == "USD" else ["EUR"], "valor": 1.0}


def _cidade_depois(resto: str) -> str:
    m = _CIDADE.match(resto or "")
    if not m:
        return ""
    cidade = m.group("cidade").strip()
    baixo = cidade.lower()
    if (baixo in _NAO_CIDADES or len(cidade.split()) > 4
            or re.search(r"\b(?:em|de\s+manh|dia|semana|m[êe]s|hoje|amanh[ãa]|agora|logo"
                         r"|noite|tarde)\b", baixo)):
        return ""
    return cidade


# ------------------------------------------------------------- responder
def responder(pedido: Pedido, cfg=None, assistente=None) -> str:
    """A frase para o pedido. Nunca levanta: uma fonte fora do ar vira frase."""
    tipo, dados = pedido
    try:
        if tipo == "tempo":
            return tempo(cfg, **dados)
        if tipo == "cambio":
            return cambio(dados["de"], dados["para"], dados.get("valor", 1.0))
        if tipo == "bitcoin":
            return bitcoin(dados.get("moedas") or [])
        if tipo == "noticias":
            return noticias(cfg)
        if tipo == "resumo":
            return resumo_sem_pc(cfg, assistente)
        if tipo == "bom_dia":
            return bom_dia_falado(cfg, assistente)
        if tipo == "aulas":
            from core import horario

            return horario.responder(dados, agora_local().replace(tzinfo=None))
        if tipo == "look":
            from core import look_do_dia

            return look_do_dia.responder(dados, assistente)
        if tipo == "avaliacoes":
            from core import avaliacoes

            return avaliacoes.responder(dados, cfg=cfg, assistente=assistente)
    except Exception:
        pass
    return "Não consegui ver isso agora. Tente daqui a pouco."


def _local(cfg) -> Tuple[str, float, float]:
    r = getattr(cfg, "resumo", None)
    if r is None:
        return "", 0.0, 0.0
    return (str(getattr(r, "cidade", "") or ""), float(getattr(r, "latitude", 0) or 0),
            float(getattr(r, "longitude", 0) or 0))


def _geocodificar(cidade: str) -> Optional[Tuple[str, float, float]]:
    q = urllib.parse.urlencode({"name": cidade, "count": 1, "language": "pt"})
    achados = _obter_json(f"https://geocoding-api.open-meteo.com/v1/search?{q}").get(
        "results") or []
    if not achados:
        return None
    a = achados[0]
    return str(a.get("name") or cidade), float(a["latitude"]), float(a["longitude"])


def previsao(cidade: str, lat: float, lon: float) -> dict:
    """Agora, hoje e amanhã numa só ida ao Open-Meteo."""
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 2,
        "current": "temperature_2m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max",
    })
    d = _obter_json(f"https://api.open-meteo.com/v1/forecast?{q}")
    atual, diario = d.get("current") or {}, d.get("daily") or {}

    def dia(i: int) -> dict:
        def v(chave, padrao=0):
            lista = diario.get(chave) or []
            return lista[i] if len(lista) > i and lista[i] is not None else padrao
        return {"ceu": _ceu(v("weather_code", -1)), "min": round(v("temperature_2m_min")),
                "max": round(v("temperature_2m_max")),
                "chuva": int(v("precipitation_probability_max"))}

    return {"cidade": cidade, "temp": round(atual.get("temperature_2m", 0)),
            "ceu": _ceu(atual.get("weather_code", -1)), "hoje": dia(0), "amanha": dia(1)}


def _ceu(codigo) -> str:
    from core.resumo_dia import TEMPO_WMO

    try:
        return TEMPO_WMO.get(int(codigo), "tempo indefinido")
    except (TypeError, ValueError):
        return "tempo indefinido"


def tempo(cfg=None, quando: str = "hoje", chuva: bool = False, cidade: str = "") -> str:
    if cidade:
        try:
            achada = _geocodificar(cidade)
        except Exception:
            return f"Não consegui ver o tempo em {cidade} agora: o serviço não respondeu."
        if achada is None:
            return f"Não achei a cidade {cidade} para ver o tempo."
        nome, lat, lon = achada
    else:
        nome, lat, lon = _local(cfg)
        if not (lat and lon):
            if not nome:
                return "Não sei de que cidade ver o tempo: falta a cidade no config."
            try:
                achada = _geocodificar(nome)
            except Exception:
                achada = None
            if achada is None:
                return f"Não consegui ver o tempo em {nome} agora."
            nome, lat, lon = achada
    try:
        p = previsao(nome, lat, lon)
    except Exception:
        return f"Não consegui ver o tempo em {nome} agora: o serviço não respondeu."
    return frase_tempo(p, quando, chuva)


def frase_tempo(p: dict, quando: str = "hoje", chuva: bool = False) -> str:
    cidade = p["cidade"]
    if chuva:
        d = p["amanha"] if quando == "amanha" else p["hoje"]
        dia = "amanhã" if quando == "amanha" else "hoje"
        pct = d["chuva"]
        if pct >= 60:
            inicio = f"Sim, deve chover {dia} em {cidade}"
        elif pct >= 30:
            inicio = f"Talvez chova {dia} em {cidade}"
        else:
            inicio = f"Não deve chover {dia} em {cidade}"
        return f"{inicio}: {pct} por cento de chance, {d['ceu']}, de {d['min']} a {d['max']} graus."
    if quando == "amanha":
        d = p["amanha"]
        texto = f"Amanhã em {cidade}: {d['ceu']}, de {d['min']} a {d['max']} graus"
    else:
        d = p["hoje"]
        texto = (f"Em {cidade} estão {p['temp']} graus, {p['ceu']}. "
                 f"Hoje vai de {d['min']} a {d['max']} graus")
    texto += f", com {d['chuva']} por cento de chance de chuva." if d["chuva"] >= 30 else "."
    return texto


def cambio(de: str, para: List[str], valor: float = 1.0) -> str:
    para = [p for p in para if p != de] or (["USD"] if de == "EUR" else ["EUR"])
    q = urllib.parse.urlencode({"from": de, "to": ",".join(para)})
    try:
        d = _obter_json(f"https://api.frankfurter.app/latest?{q}")
        taxas = d.get("rates") or {}
    except Exception:
        return "Não consegui ver o câmbio agora: o serviço não respondeu."
    partes = []
    for cod in para:
        if cod not in taxas:
            continue
        total = float(taxas[cod]) * valor
        partes.append(f"{_num(total, _casas(total))} {NOMES[cod][1]}")
    if not partes:
        return "Não consegui ver o câmbio dessa moeda agora."
    data = _data_curta(str(d.get("date") or ""))
    quanto = (f"Um {NOMES[de][0]} está a" if valor == 1.0
              else f"{_num(valor, 2 if valor % 1 else 0)} {NOMES[de][1]} dão")
    juntas = partes[0] if len(partes) == 1 else ", ".join(partes[:-1]) + " e " + partes[-1]
    # A data importa: ao fim de semana o BCE não publica, e "hoje" seria mentira.
    return f"{quanto} {juntas}" + (f" (cotação de {data})." if data else ".")


def _data_curta(iso: str) -> str:
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%d/%m")
    except ValueError:
        return ""


def bitcoin(moedas: List[str]) -> str:
    q = urllib.parse.urlencode({"ids": "bitcoin", "vs_currencies": "eur,usd,brl",
                                "include_24hr_change": "true"})
    try:
        d = _obter_json(f"https://api.coingecko.com/api/v3/simple/price?{q}").get(
            "bitcoin") or {}
        eur = float(d["eur"])
    except Exception:
        return "Não consegui ver o preço do bitcoin agora: o serviço não respondeu."
    extra = [c for c in dict.fromkeys(moedas) if c in ("USD", "BRL")] or ["USD"]
    outros = [f"{_num(float(d[c.lower()]), 0)} {NOMES[c][1]}"
              for c in extra if d.get(c.lower()) is not None]
    texto = f"O bitcoin está a {_num(eur, 0)} euros"
    if outros:
        texto += " (" + " e ".join(outros) + ")"
    variacao = d.get("eur_24h_change")
    if isinstance(variacao, (int, float)):
        sentido = "subiu" if variacao >= 0 else "caiu"
        texto += f"; {sentido} {_num(abs(variacao), 1)} por cento nas últimas 24 horas"
    return texto + "."


def noticias(cfg=None, maximo: int = 0) -> str:
    sec = secao_noticias(cfg)
    if sec is None:
        return "Não tenho fontes de notícias no config."
    if maximo and sec.itens:
        return "Manchetes: " + "; ".join(i["titulo"] for i in sec.itens[:maximo]) + "."
    return sec.texto or "Não consegui ler as notícias agora."


def secao_noticias(cfg):
    """A seção do resumo do dia (RSS do config), ou None sem feeds."""
    from core.resumo_dia import secao_noticias as _ler

    r = getattr(cfg, "resumo", None)
    feeds = [f.model_dump() if hasattr(f, "model_dump") else dict(f)
             for f in (getattr(r, "feeds", None) or [])]
    if not feeds:
        return None
    return _ler(feeds, int(getattr(r, "manchetes_por_feed", 2) or 2))


# --------------------------------------------------------- resumo do dia
def tarefas_de_hoje(assistente, agora: Optional[datetime] = None) -> List[Tuple[str, str]]:
    """[(hora, o que)] dos lembretes e tarefas que ainda tocam hoje.

    O resumo do dia agendado fica de fora: "às 08:00 faz o resumo do dia"
    dentro do próprio resumo é ruído."""
    from core.resumo_dia import LEMBRETE

    ag = getattr(assistente, "agendador", None)
    if ag is None:
        return []
    agora = agora or agora_local()
    fim = (agora.replace(hour=0, minute=0, second=0, microsecond=0)
           + timedelta(days=1)).timestamp()
    itens = []
    for t in ag.listar("ativa"):
        if not t.proxima or not (agora.timestamp() - 60 <= t.proxima < fim):
            continue
        if detectar_resumo(t.pergunta):
            continue
        hora = datetime.fromtimestamp(t.proxima, agora.tzinfo).strftime("%H:%M")
        itens.append((hora, LEMBRETE.sub("", t.pergunta).strip()))
    return sorted(itens)


def detectar_resumo(texto: str) -> bool:
    from core.tools import detectar_modo_na_fala

    return detectar_modo_na_fala(texto or "") == ("resumo_dia", None)


def resumo_sem_pc(cfg=None, assistente=None, agora: Optional[datetime] = None) -> str:
    """O resumo do dia que a VPS sabe montar: data, tempo, o que toca hoje e
    as manchetes. Sem a agenda (um ficheiro do PC) nem o modo aula (do PC).

    O tempo e as notícias vão em paralelo: em série, dois feeds lentos e o
    Open-Meteo somavam até 18 s — e o WhatsApp espera 40."""
    from core.resumo_dia import secao_data

    agora = agora or agora_local()
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_tempo = ex.submit(tempo, cfg, "hoje")
        f_noticias = ex.submit(secao_noticias, cfg)
        partes = [secao_data(agora).texto, _resultado(f_tempo)]
        try:
            from core import horario

            h = horario.carregar()
            dia = agora.date()
            if h is not None and h.aulas(dia):
                partes.append(horario.lista_do_dia(h, dia, dia))
        except Exception:
            pass
        # Testes e trabalhos dos próximos 3 dias (core/avaliacoes.py, 11/11).
        from core import avaliacoes

        partes.append(avaliacoes.para_o_resumo(cfg, assistente, agora.replace(tzinfo=None)))
        tarefas = []
        try:
            tarefas = tarefas_de_hoje(assistente, agora)
        except Exception:
            pass
        if tarefas:
            n = len(tarefas)
            partes.append(f"Para hoje, {n} lembrete{'s' if n != 1 else ''}: "
                          + "; ".join(f"às {h} {o}" for h, o in tarefas[:4]) + ".")
        sec = _resultado(f_noticias)
        if sec is not None and getattr(sec, "texto", ""):
            partes.append(sec.texto)
    return " ".join(p for p in partes if p)


def bom_dia_falado(cfg=None, assistente=None, agora: Optional[datetime] = None) -> str:
    """"Bom dia, Jarvis" pelo WhatsApp ou pela Siri: o resumo (que já traz
    as aulas de hoje) na primeira vez da manhã, um cumprimento depois."""
    from pathlib import Path

    from core import bom_dia

    agora = agora or agora_local()
    paths = getattr(cfg, "paths", None)
    pasta = paths.database.parent if paths is not None else Path("data")
    estado = bom_dia.BomDiaFalado(pasta)
    if not estado.pendente(agora):
        return bom_dia.cumprimento(bom_dia.nome_do_dono(getattr(assistente, "memoria", None)))
    texto = resumo_sem_pc(cfg, assistente, agora)
    estado.marcar(agora)
    return texto


def _resultado(futuro):
    try:
        return futuro.result(timeout=TIMEOUT_S * 3)
    except Exception:
        return None
