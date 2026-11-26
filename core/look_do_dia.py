# -*- coding: utf-8 -*-
"""Look do dia: a secção "👔 Look do dia" do bom dia no WhatsApp.

O PEDIDO (07/11): o app Guarda-Roupa do Tiago escolhe a roupa do dia entre
as peças que ele cadastrou, e já sabe sozinho o tempo da Aveiro.
O JARVIS só lhe diz como é o dia (aulas, lembretes; senão "dia comum") e
copia o campo "message" TAL COMO VEM: as peças, onde está cada uma no
guarda-roupa, o clima e uma dica. O JARVIS nunca monta um look por conta
própria; se o serviço disser `ok: false`, a mensagem (ou o erro) vai numa
linha e o resto do bom dia segue.

O token fica em JARVIS_LOOK_TOKEN (o ambiente da VPS, nunca no git). Sem
ele, a secção não existe. JARVIS_LOOK_URL troca o endereço do serviço.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Iterable, Optional, Tuple

URL_PADRAO = "https://guarda-roupa-ia.vercel.app/api/look"
TIMEOUT_S = 30.0          # o serviço vai ao tempo e escolhe; não é instantâneo
MAX_AGENDA = 400          # o resumo vai no URL: curto
TITULO = "👔 Look do dia"
DIA_COMUM = "dia comum"


def token() -> str:
    return (os.environ.get("JARVIS_LOOK_TOKEN") or "").strip()


def ligado() -> bool:
    return bool(token())


def resumo_da_agenda(agora: datetime, tarefas: Iterable[Tuple[str, str]] = ()) -> str:
    """O dia em poucas palavras, para o serviço escolher a roupa: as aulas
    (das X às Y) e os lembretes de hoje. Sem nada, "dia comum"."""
    partes = []
    try:
        from core import horario

        h = horario.carregar()
        aulas = h.aulas(agora.date()) if h is not None else []
    except Exception:
        aulas = []
    if aulas:
        nomes = []
        for a in aulas:
            nome = re.sub(r"\s+", " ", str(a.descricao())).strip()
            if nome and nome not in nomes:
                nomes.append(nome)
        partes.append(f"aulas das {aulas[0].inicio:%H:%M} às {aulas[-1].fim:%H:%M}"
                      + (f" ({', '.join(nomes)})" if nomes else ""))
    for hora, oque in tarefas:
        oque = re.sub(r"\s+", " ", oque or "").strip()
        if oque:
            partes.append(f"{hora} {oque}")
    texto = "; ".join(partes) or DIA_COMUM
    return texto if len(texto) <= MAX_AGENDA else texto[:MAX_AGENDA - 1].rstrip() + "…"


def _obter_json(url: str, timeout: float = TIMEOUT_S) -> dict:
    """O único ponto de rede do módulo (os testes trocam-no)."""
    req = urllib.request.Request(url, headers={"User-Agent": "JARVIS",
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            corpo = r.read()
    except urllib.error.HTTPError as e:      # um 4xx/5xx pode trazer {"ok": false, ...}
        corpo = e.read()
    return json.loads(corpo.decode("utf-8"))


def pedir(agenda: str, lat: Optional[float] = None, lon: Optional[float] = None,
          force: bool = False) -> dict:
    """GET ao serviço. `lat`/`lon` só fora da Aveiro; `force` = outra opção."""
    q = {"token": token(), "agenda": agenda or DIA_COMUM}
    if lat is not None and lon is not None:
        q["lat"], q["lon"] = f"{lat:.4f}", f"{lon:.4f}"
    if force:
        q["force"] = "1"
    base = (os.environ.get("JARVIS_LOOK_URL") or URL_PADRAO).strip()
    return _obter_json(base + "?" + urllib.parse.urlencode(q))


# ===================================================== a PERGUNTA falada
# O PEDIDO (07/11): "sempre que eu perguntar sobre uma roupa", o JARVIS vê o
# tempo e o evento que lhe disse e traz uma roupa do Guarda-Roupa. O tempo é
# o serviço que o vê; o JARVIS manda o evento (o que vem depois de "para",
# "pro", "no"…) e, sem evento, a agenda de hoje (aulas e lembretes).
#
# CACHE do serviço: sem `force`, devolve o look já escolhido hoje, seja qual
# for a agenda. Por isso, pergunta COM evento vai sempre com force=1 (senão
# "o que visto para o casamento?" devolvia o look da manhã), e "outro look"
# também. Sem evento, o look de hoje, como veio.
_VESTIR = re.compile(
    # "qual é a melhor roupa" sim; "o que é um outfit?" (definição) não.
    r"\b(?:(?:o\s+)?que|qual(?:\s+[ée])?|quais(?:\s+s[ãa]o)?|"
    r"me\s+(?:d[áa]|sugere|sugira|indica|escolhe)|sugere|sugira)"
    r"\s+(?:(?:a|o|as|os|uma?|outr[oa])\s+)?(?:melhor\s+)?"
    r"(?:roupas?|looks?|conjuntos?|outfits?|traje)\b"
    r"|\b(?:o\s+)?que\s+(?:[ée]\s+que\s+)?(?:eu\s+)?(?:visto|vista|vestir|me\s+visto|"
    r"vou\s+vestir|devo\s+vestir|posso\s+vestir|levo\s+vestido)\b"
    r"|\bcomo\s+(?:[ée]\s+que\s+)?(?:eu\s+)?(?:me\s+visto|devo\s+(?:me\s+)?vestir|"
    r"(?:me\s+)?vou\s+vestir|me\s+vestir)\b"
    r"|\blook\s+(?:do\s+dia|de\s+hoje)\b"
    r"|\b(?:roupa|look)(?=\s+(?:para|pra|pro|pros|pras)\b)",
    re.IGNORECASE)
_OUTRA = re.compile(r"\boutr[oa]s?\s+(?:roupas?|looks?|op[çc][ãa]o|conjunto|sugest[ãa]o)\b"
                    r"|\b(?:troca|muda)\s+(?:o\s+|a\s+)?(?:look|roupa)\b", re.IGNORECASE)
# Roupa que não é para vestir: a máquina, o estendal, a loja.
_NAO_E_VESTIR = re.compile(
    r"\b(?:lav(?:a|ar|ei|o)|estend(?:e|er|i)|engom|passa(?:r)?\s+a\s+ferro|dobr(?:a|ar)|"
    r"sec(?:a|ar)\b|suja|m[áa]quina|compr(?:a|ar|ei|o)|loja|encomend|devolv|costur)",
    re.IGNORECASE)
# O evento leva a preposição ("para o jantar", "à noite"): "noite" sozinho
# diz menos ao serviço do que "à noite".
_EVENTO = re.compile(
    r"(?<![\wÀ-ÿ])(?P<ev>(?:para|pra|pro|pros|pras|ao|à|no|na|num|numa)\s+.+?)\s*[?!.]*$",
    re.IGNORECASE)
# "… em Lisboa": a cidade só com maiúscula (o Whisper escreve-as assim).
_CIDADE = re.compile(r"\b(?:em|para|pra)\s+(?P<cidade>[A-ZÀ-Ý][\wÀ-ÿ'-]+(?:\s+(?:d[aoe]s?\s+)?"
                     r"[A-ZÀ-Ý][\wÀ-ÿ'-]+){0,2})")
_NAO_CIDADES = {"casa", "hoje", "amanhã", "amanha", "jarvis"}
_SOBRAS = re.compile(r"[\s,]+jarvis\s*$", re.IGNORECASE)


def detectar(texto: str) -> Optional[dict]:
    """{"evento", "cidade", "outra"} se a fala pede roupa para vestir; None."""
    from core.generator import remover_vocativo

    t = remover_vocativo(texto or "").strip()
    if not t or _NAO_E_VESTIR.search(t):
        return None
    m = _VESTIR.search(t)
    outra = bool(_OUTRA.search(t))
    if not m and not outra:
        return None
    resto = t[m.end():] if m else t[_OUTRA.search(t).end():]
    evento = ""
    me = _EVENTO.search(resto)
    if me:
        evento = _SOBRAS.sub("", me.group("ev")).strip(" ,;")
    cidade = ""
    mc = _CIDADE.search(t)
    if mc and mc.group("cidade").lower() not in _NAO_CIDADES:
        cidade = mc.group("cidade")
    return {"evento": evento, "cidade": cidade, "outra": outra}


def _no(lugar: str) -> str:
    """'Gaveta' -> 'na gaveta'; 'Cabideiro superior' -> 'no cabideiro superior'."""
    lugar = (lugar or "").strip()
    if not lugar:
        return ""
    primeira = lugar.split()[0].lower()
    art = "na" if primeira.endswith(("a", "agem", "ção", "cão")) else "no"
    return f"{art} {lugar[0].lower()}{lugar[1:]}"


def falado(d: dict) -> str:
    """O look em frases para a voz (e a Siri): as peças com o sítio de cada
    uma, o tempo e a dica — sem o parágrafo do "porquê". Sem os campos
    estruturados, o "message" numa linha (o fatiador tira os emojis)."""
    pecas = [p for p in (d.get("pieces") or []) if isinstance(p, dict) and p.get("name")]
    if not pecas:
        return _uma_linha(str(d.get("message") or ""))
    itens = [f"{p['name'][0].lower()}{p['name'][1:]}"
             + (f", {_no(str(p.get('where')))}" if p.get("where") else "") for p in pecas]
    frases = [f"Sugiro {'; '.join(itens[:-1])} e {itens[-1]}." if len(itens) > 1
              else f"Sugiro {itens[0]}."]
    w = d.get("weather") if isinstance(d.get("weather"), dict) else {}
    if w.get("temp") is not None:
        cond = re.sub(r"\s*\(([^)]*)\)", r", \1", str(w.get("cond") or "")).strip(" ,")
        frases.append(f"Estão {w['temp']} graus" + (f", {cond}" if cond else "") + ".")
    if d.get("tip"):
        frases.append(str(d["tip"]).strip())
    if d.get("missing"):
        frases.append("Faltou no guarda-roupa: " + str(d["missing"]).strip()[0].lower()
                      + str(d["missing"]).strip()[1:])
    return " ".join(frases)


def responder(pedido: dict, assistente=None, agora: Optional[datetime] = None) -> str:
    """A resposta falada à pergunta da roupa. Nunca levanta e nunca inventa."""
    if not ligado():
        return ("Ainda não tenho acesso ao seu Guarda-Roupa: falta o token "
                "JARVIS_LOOK_TOKEN na configuração.")
    evento = pedido.get("evento") or ""
    if evento:
        agenda = evento
    else:
        try:
            from core import info_agora

            agora = agora or info_agora.agora_local()
            tarefas = info_agora.tarefas_de_hoje(assistente, agora)
        except Exception:
            agora, tarefas = agora or datetime.now(), []
        agenda = resumo_da_agenda(agora.replace(tzinfo=None), tarefas)
    lat = lon = None
    if pedido.get("cidade"):
        try:
            from core import info_agora

            achado = info_agora._geocodificar(pedido["cidade"])
            if achado:
                _nome, lat, lon = achado
        except Exception:
            pass
    try:
        d = pedir(agenda, lat, lon, force=bool(evento or pedido.get("outra")))
    except Exception:
        return "Não consegui falar com o Guarda-Roupa agora. Tente daqui a pouco."
    if not isinstance(d, dict):
        return "O Guarda-Roupa respondeu num formato que não conheço."
    if d.get("ok") is not True:
        texto = d.get("message") or d.get("error") or "o Guarda-Roupa não mandou look."
        return _uma_linha(str(texto))
    return falado(d) or "O Guarda-Roupa não mandou look agora."


def _uma_linha(texto: str) -> str:
    return re.sub(r"\s+", " ", texto or "").strip()


def secao(agenda: str, lat: Optional[float] = None, lon: Optional[float] = None,
          force: bool = False) -> str:
    """O bloco para o bom dia: "👔 Look do dia" + o "message" como veio; com
    ok=false, a mensagem/erro numa linha; sem token, "" (não há secção)."""
    if not ligado():
        return ""
    try:
        d = pedir(agenda, lat, lon, force)
    except Exception as exc:
        # Nunca o URL no texto: leva o token.
        return f"{TITULO}: não consegui falar com o Guarda-Roupa ({type(exc).__name__})."
    if not isinstance(d, dict):
        return f"{TITULO}: o Guarda-Roupa respondeu num formato que não conheço."
    msg = d.get("message")
    if d.get("ok") is True and isinstance(msg, str) and msg.strip():
        return f"{TITULO}\n{msg.strip()}"
    texto = msg if isinstance(msg, str) and msg.strip() else d.get("error")
    texto = _uma_linha(str(texto)) if texto else "o Guarda-Roupa não mandou look hoje."
    return texto if texto.startswith("👔") else f"{TITULO}: {texto}"
