# -*- coding: utf-8 -*-
"""Horário escolar: "quais são as aulas de hoje?", "que aula tenho agora?",
"a que horas saio amanhã?" — e as aulas do dia no bom dia do WhatsApp.

O PEDIDO (22/10): uma foto do horário do Tiago e "implanta para ele falar
quais são as aulas do dia". Os dados estão em horario.yaml, na raiz do
projeto: vai para a VPS com o código, e é lá que o bom dia e o WhatsApp
respondem, também com o PC desligado.

SEM LLM, como o relógio: é uma tabela. Um modelo a "resumir" o horário podia
trocar uma sala ou inventar uma aula; ler a tabela não erra.

AS HORAS saem como "8 e 30" / "16 horas": a mesma frase serve para ler no
WhatsApp e para o Piper falar — "8h30" ele lia "oito agá trinta".
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ARQUIVO_PADRAO = Path(__file__).resolve().parent.parent / "horario.yaml"
DIAS_CHAVE = ["segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo"]
DIAS_NOME = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
             "sexta-feira", "sábado", "domingo"]


@dataclass
class Aula:
    inicio: time
    fim: time
    nomes: List[str]          # mais de um = aula por turnos ("CN/FQ")
    salas: List[str]

    def descricao(self) -> str:
        if len(self.nomes) == 1:
            return f"{self.nomes[0]}{_onde(self.salas[0] if self.salas else '')}"
        partes = [f"{nome}{_onde(self.salas[i] if i < len(self.salas) else '')}"
                  for i, nome in enumerate(self.nomes)]
        return " ou ".join(partes) + " (conforme o turno)"


def _onde(sala: str) -> str:
    """" na C8", " na sala 2", " no ginásio" — a preposição certa para cada sala."""
    sala = (sala or "").strip()
    if not sala:
        return ""
    if sala.isdigit():
        return f" na sala {sala}"
    if sala[0].islower():                     # um nome: "ginásio", "biblioteca", "sala INT"
        feminino = sala.split()[0].endswith("a")   # 23/10: "no sala INT" saía errado
        return f" na {sala}" if feminino else f" no {sala}"
    return f" na {sala}"


def _sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t or "")
                   if unicodedata.category(c) != "Mn").lower()


def hora_falada(h: time) -> str:
    if h.minute == 0:
        return f"{h.hour} horas"
    return f"{h.hour} e {h.minute}"           # "17 e 5", não "17 e 05" (o Piper lia "zero cinco")


def _hora(texto: str) -> time:
    hh, mm = str(texto).strip().split(":")
    return time(int(hh), int(mm))


class Horario:
    def __init__(self, dados: dict) -> None:
        self.tempos: Dict[int, Tuple[time, time]] = {
            int(k): (_hora(v[0]), _hora(v[1])) for k, v in (dados.get("tempos") or {}).items()}
        self.disciplinas: Dict[str, str] = {str(k): str(v) for k, v in
                                            (dados.get("disciplinas") or {}).items()}
        self.salas: Dict[str, str] = {str(k): str(v) for k, v in (dados.get("salas") or {}).items()}
        turno = str(dados.get("turno") or "").strip()
        self.turno = int(turno) if turno.isdigit() else 0
        self.semana: Dict[str, List[Aula]] = {}
        for dia, linhas in (dados.get("semana") or {}).items():
            aulas = []
            for t_ini, t_fim, sigla, sala in linhas or []:
                nomes = [self.disciplinas.get(s.strip(), s.strip())
                         for s in str(sigla).split("/")]
                salas = [self.salas.get(s.strip(), s.strip()) for s in str(sala).split("/")]
                if self.turno and len(nomes) > 1:
                    i = min(self.turno, len(nomes)) - 1
                    nomes, salas = [nomes[i]], [salas[i] if i < len(salas) else ""]
                aulas.append(Aula(self.tempos[int(t_ini)][0], self.tempos[int(t_fim)][1],
                                  nomes, salas))
            self.semana[_sem_acento(str(dia))] = sorted(aulas, key=lambda a: a.inicio)

    def aulas(self, dia: date) -> List[Aula]:
        return self.semana.get(DIAS_CHAVE[dia.weekday()], [])


_cache: Dict[str, Tuple[float, Horario]] = {}


def carregar(caminho: Optional[Path] = None) -> Optional[Horario]:
    """O horário (relido quando o ficheiro muda), ou None se não houver."""
    import yaml

    p = Path(caminho or os.environ.get("JARVIS_HORARIO") or ARQUIVO_PADRAO)
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return None
    guardado = _cache.get(str(p))
    if guardado and guardado[0] == mtime:
        return guardado[1]
    try:
        h = Horario(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
    except Exception:
        return None
    _cache[str(p)] = (mtime, h)
    return h


# --------------------------------------------------------------- detecção
_ASSUNTO = re.compile(
    r"\baulas?\b|\bhorario\s+(?:escolar|da\s+escola|das\s+aulas|de\s+aulas)\b"
    r"|\bmeu\s+horario\b|\bescola\b", re.IGNORECASE)
# O "modo aula" do JARVIS (core/aula.py) não é o horário: "entra em modo
# aula", "sai da aula", "estou em aula".
_MODO_AULA = re.compile(r"\bmodo\s+aula\b|\b(?:sai[r]?|saia|sair)\s+d[ao]\s+(?:modo\s+)?aula\b"
                        r"|\bem\s+aula\b|\baula\s+(?:de\s+)?(?:hoje\s+)?acabou\b", re.IGNORECASE)
_PERGUNTA = re.compile(
    r"\b(?:quais?|que|qual|tenho|temos|tem|ha|horas?|proxima|agora|seguir|hoje|amanha"
    r"|segunda|terca|quarta|quinta|sexta|sabado|domingo|entro|saio|comeca|acaba"
    r"|termina|primeira|ultima|horario)\b", re.IGNORECASE)
_AGORA = re.compile(r"\b(?:agora|neste\s+momento|nesse\s+momento)\b")
_PROXIMA = re.compile(r"\bproxima\b|\ba\s+seguir\b|\bdepois\s+dess?a\b")
_ENTRADA = re.compile(r"\ba\s+que\s+horas?\s+(?:eu\s+)?(?:entro|comec\w+|tenho\s+de\s+estar"
                      r"|tenho\s+que\s+estar)|\bprimeira\s+aula\b|\bentro\s+a\s+que\s+horas\b")
_SAIDA = re.compile(r"\ba\s+que\s+horas?\s+(?:eu\s+)?(?:saio|acab\w+|termin\w+)"
                    r"|\bultima\s+aula\b|\bsaio\s+a\s+que\s+horas\b")


def _dia_pedido(t: str, hoje: date) -> date:
    if re.search(r"\bdepois\s+de\s+amanha\b", t):
        return hoje + timedelta(days=2)
    if re.search(r"\bamanha\b", t):
        return hoje + timedelta(days=1)
    for i, chave in enumerate(DIAS_CHAVE):
        if re.search(rf"\b{chave}(?:-feira)?\b", t):
            return hoje + timedelta(days=(i - hoje.weekday()) % 7)
    return hoje


def detectar(texto: str, hoje: Optional[date] = None) -> Optional[dict]:
    """{"dia": date, "modo": "lista"|"agora"|"proxima"|"entrada"|"saida"} ou None."""
    from core.generator import remover_vocativo

    t = _sem_acento(remover_vocativo(texto or ""))
    # "a que horas entro/saio amanhã?" sem dizer "aula": para quem tem este
    # horário, é a escola. ("a que horas acaba o jogo" não casa: só entro/saio.)
    entro_saio = re.search(r"\ba\s+que\s+horas?\s+(?:eu\s+)?(?:entro|saio)\b"
                           r"|\b(?:entro|saio)\s+a\s+que\s+horas\b", t)
    if _MODO_AULA.search(t) or not (entro_saio or (_ASSUNTO.search(t) and _PERGUNTA.search(t))):
        return None
    # "escola" sozinha é assunto largo ("a escola do meu irmão fica onde?"):
    # só conta com entrar/sair/ter escola.
    if not re.search(r"\baulas?\b|\bhorario\b", t) and not re.search(
            r"\b(?:entro|saio|tenho|ha|comeca|acaba|termina)\b", t):
        return None
    hoje = hoje or date.today()
    if _AGORA.search(t) and not re.search(r"\b(?:amanha|hoje)\b", t):
        modo = "agora"
    elif _PROXIMA.search(t):
        modo = "proxima"
    elif _ENTRADA.search(t):
        modo = "entrada"
    elif _SAIDA.search(t):
        modo = "saida"
    else:
        modo = "lista"
    return {"dia": _dia_pedido(t, hoje), "modo": modo}


# --------------------------------------------------------------- respostas
def _quando(dia: date, hoje: date) -> str:
    if dia == hoje:
        return f"Hoje, {DIAS_NOME[dia.weekday()]},"
    if dia == hoje + timedelta(days=1):
        return f"Amanhã, {DIAS_NOME[dia.weekday()]},"
    return f"Na {DIAS_NOME[dia.weekday()]}" if dia.weekday() < 5 else f"No {DIAS_NOME[dia.weekday()]}"


def lista_do_dia(h: Horario, dia: date, hoje: Optional[date] = None) -> str:
    hoje = hoje or date.today()
    aulas = h.aulas(dia)
    quando = _quando(dia, hoje)
    if not aulas:
        return f"{quando} não há aulas."
    itens = "; ".join(f"às {hora_falada(a.inicio)}, {a.descricao()}" for a in aulas)
    n = len(aulas)
    return (f"{quando} há {n} aula{'s' if n != 1 else ''}: {itens}. "
            f"Acaba às {hora_falada(aulas[-1].fim)}.")


def responder(pedido: dict, agora: Optional[datetime] = None,
              horario: Optional[Horario] = None) -> str:
    h = horario or carregar()
    if h is None:
        return "Não tenho o horário das aulas guardado."
    agora = agora or datetime.now()
    hoje = agora.date()
    dia, modo = pedido["dia"], pedido["modo"]
    aulas = h.aulas(dia)
    if modo in ("agora", "proxima") and dia == hoje:
        hora = agora.time()
        atual = next((a for a in aulas if a.inicio <= hora < a.fim), None)
        seguinte = next((a for a in aulas if a.inicio > hora), None)
        if modo == "agora" and atual:
            return (f"Agora é {atual.descricao()}, até às {hora_falada(atual.fim)}."
                    + (f" A seguir, às {hora_falada(seguinte.inicio)}, {seguinte.descricao()}."
                       if seguinte else " É a última de hoje."))
        if seguinte:
            pre = "Agora não há aula. " if modo == "agora" else ""
            return f"{pre}A próxima é às {hora_falada(seguinte.inicio)}: {seguinte.descricao()}."
        return ("Hoje não há aulas." if not aulas
                else "Por hoje as aulas já acabaram.")
    if not aulas:
        return f"{_quando(dia, hoje)} não há aulas."
    if modo == "entrada":
        a = aulas[0]
        return f"{_quando(dia, hoje)} a primeira aula é às {hora_falada(a.inicio)}: {a.descricao()}."
    if modo == "saida":
        a = aulas[-1]
        return (f"{_quando(dia, hoje)} a última aula é {a.descricao()}, e acaba às "
                f"{hora_falada(a.fim)}.")
    return lista_do_dia(h, dia, hoje)


def para_o_bom_dia(agora: Optional[datetime] = None) -> str:
    """As aulas de hoje para o bom dia (uma por linha), ou "" sem aulas."""
    h = carregar()
    agora = agora or datetime.now()
    if h is None:
        return ""
    aulas = h.aulas(agora.date())
    if not aulas:
        return ""
    linhas = [f"• {a.inicio:%H:%M} {a.descricao()}" for a in aulas]
    return "📚 Aulas de hoje:\n" + "\n".join(linhas) + f"\nAcaba às {aulas[-1].fim:%H:%M}."
