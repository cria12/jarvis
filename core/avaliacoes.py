# -*- coding: utf-8 -*-
"""Testes e trabalhos: "tenho teste de Matemática na sexta", "que testes
tenho?", "já fiz o teste de Matemática", e o "📝 Testes e trabalhos" do bom dia.

O PEDIDO (11/11): o Tiago diz ao JARVIS os testes, exames, trabalhos e
apresentações que vai tendo; o JARVIS guarda, responde "quando é o teste de
Física?", lembra-o de estudar (3 dias antes, na véspera e na manhã do teste)
e põe a contagem no bom dia do WhatsApp.

SEM LLM, como o horário: é uma tabela com datas. Um modelo a "perceber" a
data podia trocar a sexta pela outra sexta; a regex erra menos e, quando
erra, a confirmação diz a data por extenso ("na sexta, dia 13") e o Tiago
corrige com "o teste de Matemática passou para…".

AS DATAS, na hora de Lisboa (info_agora.agora_local):
  - "sexta" é a PRÓXIMA sexta, sempre depois de hoje: dito numa sexta, é a
    da semana que vem (se fosse hoje, dizia-se "hoje"). "esta sexta", dito
    numa sexta, é hoje;
  - "na próxima sexta" e "sexta que vem" = a próxima sexta, como "sexta"
    (é o que se ouve em Portugal); "sexta da próxima semana" é a sexta da
    semana de calendário seguinte;
  - "dia 20" é o próximo dia 20 (este mês, ou o seguinte se já passou);
    "20 de novembro" / "20/11" sem ano é o próximo 20 de novembro;
  - "amanhã", "depois de amanhã", "daqui a uma semana", "daqui a 3 dias".
  "na próxima semana", sem o dia, não é data: o JARVIS pergunta qual.

SEM DATA ("tenho teste de Matemática"), o JARVIS NÃO guarda nada e diz como
pedir de novo, numa frase. Uma pergunta de seguimento com estado ("para
quando?" e o turno seguinte é a resposta) roubava a fala seguinte a todos os
outros detetores, no PC e na VPS — e uma frase a mais custa menos que isso.

OS LEMBRETES DE ESTUDO são tarefas "lembrete: …" do agendador (o mesmo dos
"me lembra às 15"), e só no PC: é lá que se falam na sala e de onde seguem
para o WhatsApp pela ponte. A VPS não os marca — senão chegavam dois. Cada
item guarda os ids das tarefas que marcou: riscá-lo, cancelá-lo ou mudar-lhe
a data cancela-as (e a mudança marca as novas).

A SINCRONIZAÇÃO (ver interfaces/ponte.py, TIPO_AVALIACOES): cada lado manda
a lista INTEIRA ao ligar e a cada mudança sua; quem recebe funde item a item
pelo id, ganha a alteração mais recente ("em") e não reenvia. Os apagados
ficam como lápide até a data passar, para um "cancela" não ressuscitar do
outro lado. Passado um dia da data, o item desaparece dos dois lados sozinho.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import unicodedata
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

ARQUIVO = "avaliacoes.json"
TIPOS = ("teste", "exame", "trabalho", "apresentacao")
ESTADOS = ("ativo", "feito", "removido")
NOME = {"teste": "teste", "exame": "exame", "trabalho": "trabalho",
        "apresentacao": "apresentação"}
PLURAL = {"teste": "testes", "exame": "exames", "trabalho": "trabalhos",
          "apresentacao": "apresentações"}
DE_ESTUDAR = ("teste", "exame")              # os que pedem estudo espaçado
DE_ENTREGAR = ("trabalho", "apresentacao")
DIAS_CURTOS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]
TITULO = "📝 Testes e trabalhos"
DIAS_BOM_DIA = 14      # o bom dia escrito mostra as duas semanas seguintes
DIAS_FALADO = 3        # o falado só o que está mesmo à porta
MAX_SYNC = 500         # itens por mensagem da ponte (sobra: são dezenas)
MAX_DISCIPLINA = 60

# As horas dos lembretes (11/11): ao fim da tarde nos dias antes (depois das
# aulas, que acabam às 18h no pior dia) e antes de sair de casa no dia.
HORA_TARDE = (18, 0)
HORA_MANHA = (7, 45)


def agora() -> datetime:
    """A hora de Lisboa, sem fuso (o agendador fala a hora local da
    máquina). Função à parte para os testes."""
    from core import info_agora

    return info_agora.agora_local().replace(tzinfo=None)


# =================================================================== texto
def _sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t or "")
                   if unicodedata.category(c) != "Mn").lower()


def _norm(t: str) -> str:
    """Para comparar disciplinas: sem acento, sem hífen, espaços simples."""
    return re.sub(r"\s+", " ", _sem_acento(t).replace("-", " ")).strip()


def _com_artigo(d: date) -> str:
    return ("no " if d.weekday() >= 5 else "na ") + DIAS_CURTOS[d.weekday()]


def quando(d: date, hoje: date) -> str:
    """"hoje", "amanhã, dia 12", "na sexta, dia 13", "na quarta, dia 2 de dezembro"."""
    n = (d - hoje).days
    if n == 0:
        return "hoje"
    if n == 1:
        return f"amanhã, dia {d.day}"
    if n == -1:
        return "ontem"
    mes = "" if (d.month == hoje.month and n > 0) else f" de {MESES[d.month - 1]}"
    return f"{_com_artigo(d)}, dia {d.day}{mes}"


def _dia_curto(d: date, hoje: date) -> str:
    """Para listar dias de lembrete: "hoje", "amanhã", "quinta"."""
    n = (d - hoje).days
    return "hoje" if n == 0 else "amanhã" if n == 1 else DIAS_CURTOS[d.weekday()]


def _juntar(partes: List[str]) -> str:
    partes = [p for p in partes if p]
    if len(partes) <= 1:
        return "".join(partes)
    return ", ".join(partes[:-1]) + " e " + partes[-1]


def descrever(item: dict) -> str:
    """"teste de Matemática", "apresentação de Inglês"."""
    tipo = NOME.get(item.get("tipo"), "teste")
    disc = item.get("disciplina") or ""
    return f"{tipo} de {disc}" if disc else tipo


def _o(item: dict) -> str:
    return "a" if item.get("tipo") == "apresentacao" else "o"


# ============================================================= disciplinas
# O que se diz e o horário escreve de outra maneira. Só vale se o nome de
# destino existir mesmo no horário: sem horário, "Física" fica "Física".
_ALIASES = {
    "mat": "matematica", "matematica a": "matematica",
    "port": "portugues", "pt": "portugues",
    "fisica": "fisico quimica", "quimica": "fisico quimica", "fq": "fisico quimica",
    "fisico quimica": "fisico quimica", "fisica e quimica": "fisico quimica",
    "ciencias fisico quimicas": "fisico quimica",
    "ciencias": "ciencias naturais", "naturais": "ciencias naturais",
    "cn": "ciencias naturais", "ef": "educacao fisica", "ginastica": "educacao fisica",
    "geo": "geografia", "hist": "historia", "cidadania": "cidadania e desenvolvimento",
    "ev": "educacao visual", "visual": "educacao visual",
    "informatica": "tic", "arte": "artes",
}


def _disciplinas_do_horario() -> Dict[str, str]:
    """{forma normalizada: nome do horário}, com as siglas também."""
    try:
        from core import horario

        h = horario.carregar()
    except Exception:
        h = None
    if h is None:
        return {}
    mapa: Dict[str, str] = {}
    for sigla, nome in h.disciplinas.items():
        mapa.setdefault(_norm(nome), nome)
        mapa.setdefault(_norm(sigla), nome)
    return mapa


def normalizar_disciplina(falado: str) -> str:
    """O nome do horário, se o que se disse for uma disciplina dele; senão o
    que se disse, com maiúscula ("condução" -> "Condução")."""
    bruto = re.sub(r"\s+", " ", (falado or "").strip(" ,.;:!?"))
    if not bruto:
        return ""
    s = _norm(bruto)
    s = re.sub(r"^(?:a|o|as|os)\s+", "", s)
    mapa = _disciplinas_do_horario()
    if s in mapa:
        return mapa[s]
    alvo = _ALIASES.get(s)
    if alvo and alvo in mapa:
        return mapa[alvo]
    # "mat", "port", "cidadania": cada palavra dita é o começo de uma
    # palavra do nome, pela ordem. Só se der UM nome.
    palavras = s.split()
    achados = []
    for chave, nome in mapa.items():
        alvo_p = chave.split()
        if len(palavras) <= len(alvo_p) and all(
                (len(p) >= 3 and a.startswith(p)) or a == p
                for p, a in zip(palavras, alvo_p)):
            if nome not in achados:
                achados.append(nome)
    if len(achados) == 1:
        return achados[0]
    return " ".join(w[:1].upper() + w[1:] if w not in ("e", "de", "da", "do") else w
                    for w in bruto.split())


# =================================================================== datas
_NUMEROS = {"um": 1, "uma": 1, "primeiro": 1, "dois": 2, "duas": 2, "tres": 3,
            "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9,
            "dez": 10, "onze": 11, "doze": 12, "treze": 13, "catorze": 14,
            "quatorze": 14, "quinze": 15, "dezasseis": 16, "dezesseis": 16,
            "dezassete": 17, "dezessete": 17, "dezoito": 18, "dezanove": 19,
            "dezenove": 19, "vinte": 20, "trinta": 30}
_NUM = (r"(?:\d{1,2}|(?:vinte|trinta)(?:\s+e\s+(?:um|uma|dois|duas|tres|quatro|cinco|seis"
        r"|sete|oito|nove))?|" + "|".join(sorted(_NUMEROS, key=len, reverse=True)) + r")")
_MESES_SA = ["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho",
             "agosto", "setembro", "outubro", "novembro", "dezembro"]
_DIAS_SA = ["segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo"]

_DEPOIS_DE_AMANHA = re.compile(r"\bdepois\s+de\s+amanha\b")
_AMANHA = re.compile(r"\bamanha\b")
_HOJE = re.compile(r"\bhoje\b")
_DAQUI = re.compile(rf"\b(?:daqui\s+a|dentro\s+de|daqui\s+por|em)\s+(?P<n>{_NUM})\s+"
                    r"(?P<u>dias?|semanas?|mes|meses)\b")
_DIA_MES = re.compile(rf"\b(?P<d>{_NUM})\s+de\s+(?P<m>{'|'.join(_MESES_SA)})"
                      r"(?:\s+(?:de\s+)?(?P<a>\d{4}))?\b")
_BARRA = re.compile(r"(?<![\d/])(?P<d>\d{1,2})\s*[/.-]\s*(?P<m>\d{1,2})"
                    r"(?:\s*[/.-]\s*(?P<a>\d{2,4}))?(?![\d/])")
_DIA_N = re.compile(rf"\bdia\s+(?P<d>{_NUM})\b")
_SEMANA = re.compile(
    r"\b(?P<pre>(?:n?esta|n?este|n?essa|desta|dessa)\s+)?(?P<prox>(?:proxim[oa]|outra)\s+)?"
    rf"(?P<dia>{'|'.join(_DIAS_SA)})(?:[\s-]+feira)?"
    r"(?P<suf>\s+(?:que\s+vem|da\s+(?:proxima\s+semana|semana\s+que\s+vem)"
    r"|desta\s+semana|dessa\s+semana))?\b")
_SO_SEMANA = re.compile(r"\b(?:proxima\s+semana|semana\s+que\s+vem|fim\s+do\s+mes"
                        r"|proximo\s+mes|mes\s+que\s+vem|fim\s+de\s+semana)\b")


def _numero(txt: str) -> int:
    txt = txt.strip()
    if txt.isdigit():
        return int(txt)
    total = 0
    for parte in re.split(r"\s+e\s+", txt):
        total += _NUMEROS.get(parte.strip(), 0)
    return total


def _somar_meses(d: date, n: int) -> date:
    m = d.month - 1 + n
    ano, mes = d.year + m // 12, m % 12 + 1
    for dia in (d.day, 30, 29, 28):
        try:
            return date(ano, mes, dia)
        except ValueError:
            continue
    return date(ano, mes, 28)


def _proximo_dia_n(dia: int, hoje: date) -> Optional[date]:
    """O próximo dia `dia` do mês: este mês (se ainda não passou), ou o
    seguinte que o tenha (dia 31 dito a 5 de novembro é 31 de dezembro)."""
    if not 1 <= dia <= 31:
        return None
    ano, mes = hoje.year, hoje.month
    for _ in range(13):
        try:
            d = date(ano, mes, dia)
            if d >= hoje:
                return d
        except ValueError:
            pass
        mes += 1
        if mes > 12:
            ano, mes = ano + 1, 1
    return None


def resolver_data(s: str, hoje: date) -> Tuple[Optional[date], bool]:
    """(data, vaga) a partir do texto SEM ACENTO e em minúsculas.

    `vaga`: falou de um tempo que não é um dia ("na próxima semana")."""
    if _DEPOIS_DE_AMANHA.search(s):
        return hoje + timedelta(days=2), False
    m = _DAQUI.search(s)
    if m:
        n = _numero(m.group("n"))
        u = m.group("u")
        if n > 0:
            if u.startswith("dia"):
                return hoje + timedelta(days=n), False
            if u.startswith("semana"):
                return hoje + timedelta(weeks=n), False
            return _somar_meses(hoje, n), False
    m = _DIA_MES.search(s)
    if m:
        dia, mes = _numero(m.group("d")), _MESES_SA.index(m.group("m")) + 1
        return _data_dia_mes(dia, mes, m.group("a"), hoje), False
    m = _BARRA.search(s)
    if m:
        dia, mes = int(m.group("d")), int(m.group("m"))
        if 1 <= mes <= 12:
            return _data_dia_mes(dia, mes, m.group("a"), hoje), False
    m = _DIA_N.search(s)
    if m:
        return _proximo_dia_n(_numero(m.group("d")), hoje), False
    m = _SEMANA.search(s)
    if m:
        i = _DIAS_SA.index(m.group("dia"))
        suf = (m.group("suf") or "").strip()
        if "proxima semana" in suf or "semana que vem" in suf:
            segunda = hoje + timedelta(days=7 - hoje.weekday())
            return segunda + timedelta(days=i), False
        delta = (i - hoje.weekday()) % 7
        esta = bool(m.group("pre")) or "desta" in suf or "dessa" in suf
        if delta == 0 and not esta:
            delta = 7            # "sexta", dito numa sexta: a da semana que vem
        return hoje + timedelta(days=delta), False
    if _AMANHA.search(s):
        return hoje + timedelta(days=1), False
    if _HOJE.search(s):
        return hoje, False
    if _SO_SEMANA.search(s):
        return None, True
    return None, False


def _data_dia_mes(dia: int, mes: int, ano_txt: Optional[str], hoje: date) -> Optional[date]:
    if ano_txt:
        ano = int(ano_txt)
        ano = ano + 2000 if ano < 100 else ano
        try:
            return date(ano, mes, dia)
        except ValueError:
            return None
    for ano in (hoje.year, hoje.year + 1):
        try:
            d = date(ano, mes, dia)
        except ValueError:
            continue
        if d >= hoje:
            return d
    return None


# ================================================================ detecção
_TIPO_PAL = (r"mini[\s-]?testes?|testes?|provas?|exames?|fichas?\s+de\s+avaliacao"
             r"|trabalhos?|apresentacao|apresentacoes|avaliacao|avaliacoes")
_TIPO = re.compile(rf"\b(?P<tipo>{_TIPO_PAL})\b")
_QUALIFICADOR = re.compile(
    r"^(?:\s+(?:nacional|nacionais|final|finais|global|intermedio|oral|orais|escrito|pratico"
    r"|individual|de\s+grupo|em\s+grupo|de\s+casa|para\s+casa))*")
_PREPOSICAO = re.compile(r"^\s+(?:de|da|do|das|dos|a)\s+")
_PARAGEM = set((
    "na no nas nos num numa dia dias para pra pro ate amanha hoje depois daqui dentro em "
    "esta este nesta neste essa esse nessa nesse desta deste dessa proxima proximo que "
    "ja foi foram passou passa mudou muda mudar agora ficou fica adiado adiada adiaram "
    "cancelado cancelada a as o os entregar apresentar fazer tenho tens tem temos "
    "semana mes jarvis por favor quando como sera vai vou outra outro e de da do "
    "esta e ja ha sobre com sem tambem amanha ontem").split()) | set(_DIAS_SA) | set(_MESES_SA)

_VERBO_TER = (r"(?:(?:eu\s+)?(?:tenho|vou\s+ter|temos|vamos\s+ter|ha|havera|vai\s+haver"
              r"|tenho\s+(?:de|que)\s+(?:entregar|apresentar|fazer)"
              r"|preciso\s+de\s+(?:entregar|apresentar)|vou\s+(?:entregar|apresentar))\s+)")
_ADICIONAR = re.compile(
    r"^\s*(?:(?:olha|ei|entao|sabes\s+que|sabe\s+que|so\s+para\s+saberes)[\s,]+)?"
    r"(?P<pedido>(?:lembra|lembre|lembrar)(?:-me|\s+me)?\s+(?:que|de\s+que)\s+"
    r"|(?:anota|anote|regista|registe|registra|aponta|aponte|marca|marque|adiciona"
    r"|acrescenta|guarda|poe)(?:\s+ai)?(?:\s+(?:ai\s+)?que)?\s+)?"
    rf"(?P<verbo>{_VERBO_TER})?"
    r"(?:(?:um|uma|uns|umas|o|a|os|as)\s+)?"
    rf"(?P<tipo>{_TIPO_PAL})\b")
_REMOVER = re.compile(
    r"^\s*(?:(?:por\s+favor|pode|podes|consegues)\s+)?(?:cancela|cancelar|cancele|apaga|apagar"
    r"|apague|remove|remover|tira|tirar|esquece|esquecer|elimina|eliminar|desmarca|desmarcar"
    r"|risca|riscar|retira|retirar)\b"
    r"|\bfo(?:i|ram)\s+cancelad[oa]s?\b|\bcancelaram\b|\bja\s+nao\s+(?:ha|tenho|vai\s+haver)\b"
    r"|\bnao\s+vai\s+haver\b|\bnao\s+ha\s+mais\b")
_MUDAR = re.compile(
    r"\b(?:passou|passa|passaram|mudou|muda|mudar|mudaram|adiaram|adiou|adia|adiar|adiad[oa]"
    r"|remarcad[oa]|remarcaram|remarca|remarcar|transferid[oa]|ficou|fica|antecipad[oa]"
    r"|anteciparam|troca|trocaram)\b[^.?!]*?\b(?:para|pra)\b(?P<resto>.+)$"
    r"|\bagora\s+(?:e|vai\s+ser|sera|fica)\b(?P<resto2>.+)$")
_FEITO = re.compile(
    r"\bja\s+(?:fiz|tive|entreguei|apresentei|acabei|terminei|despachei|realizei)\b"
    r"|^\s*(?:eu\s+)?(?:fiz|entreguei|apresentei|terminei)\s+(?:o|a|os|as)\b"
    r"|\bcomo\s+(?:feit[oa]s?|entregue|conclu[ií]d[oa])\b"
    r"|\bja\s+(?:foi|passou|esta\s+feit[oa]|esta\s+entregue|foi\s+entregue|acabou)\s*[?!.]*$")
_QUANDO = re.compile(
    r"\b(?:quando|que\s+dia|em\s+que\s+dia|para\s+quando|pra\s+quando|qual\s+(?:e\s+)?"
    r"(?:o\s+)?dia|que\s+data|qual\s+(?:e\s+)?a\s+data|quantos\s+dias\s+faltam"
    r"|quanto\s+(?:tempo\s+)?falta|faltam\s+quantos\s+dias|falta\s+muito)\b")
_LISTAR = re.compile(
    r"\b(?:que|quais|quantos|quantas)\s+(?:sao\s+)?(?:os\s+|as\s+)?(?:meus\s+|minhas\s+"
    r"|proximos\s+|proximas\s+)?(?:" + _TIPO_PAL + r")\b"
    r"|\b(?:tenho|tens|temos|ha)\s+(?:algum|alguma|alguns|algumas)\s+(?:" + _TIPO_PAL + r")\b"
    r"|\b(?:tenho|temos|ha)\s+(?:testes|exames|trabalhos|apresentacoes|provas|avaliacoes)\b"
    r"|\bo\s+que\s+(?:e\s+que\s+)?(?:eu\s+)?(?:tenho|ha)\s+(?:para|pra|de|que)\s+"
    r"(?:entregar|apresentar|estudar)\b"
    r"|\b(?:lista|listar|diz|diz-me|mostra|mostra-me|le|le-me)\s+(?:me\s+)?(?:os|as)\s+"
    r"(?:meus\s+|minhas\s+|proximos\s+|proximas\s+)?(?:testes|exames|trabalhos|apresentacoes"
    r"|provas|avaliacoes)\b"
    r"|^\s*(?:e\s+)?(?:os\s+|as\s+)?(?:meus\s+|minhas\s+)?(?:testes|trabalhos|avaliacoes)"
    r"\s*[?!.]*$")
_LEMBRETE = re.compile(r"\blembretes?\b")
_ENTREGAR = re.compile(r"\b(?:entregar|entrega|apresentar)\b")


def _tipo_de(palavra: str) -> str:
    p = palavra or ""
    if p.startswith("exame"):
        return "exame"
    if p.startswith("trabalho"):
        return "trabalho"
    if p.startswith("apresenta"):
        return "apresentacao"
    return "teste"


def _tipos_pedidos(s: str) -> Tuple[str, ...]:
    """Que tipos a pergunta quer: "testes" (e exames), "para entregar"
    (trabalhos e apresentações), ou tudo."""
    quer_estudo = bool(re.search(r"\b(?:mini[\s-]?)?(?:testes?|provas?|exames?|fichas?\s+de"
                                 r"\s+avaliacao)\b|\bestudar\b", s))
    quer_entrega = bool(re.search(r"\b(?:trabalhos?|apresentac(?:ao|oes))\b", s)
                        or _ENTREGAR.search(s))
    if re.search(r"\bavaliac(?:ao|oes)\b", s) or quer_estudo == quer_entrega:
        return TIPOS
    return DE_ESTUDAR if quer_estudo else DE_ENTREGAR


def _disciplinas_depois(s: str, o: str, pos: int) -> List[str]:
    """As disciplinas ditas a seguir ao tipo: "de Matemática", "de
    Matemática e de Português". `o` é o original (mesmo comprimento que `s`)."""
    q = _QUALIFICADOR.match(s[pos:])
    pos += q.end() if q else 0
    m = _PREPOSICAO.match(s[pos:])
    if not m:
        return []
    i = pos + m.end()
    grupos: List[List[Tuple[int, int]]] = []
    atual: List[Tuple[int, int]] = []
    while True:
        mp = _PALAVRA.match(s, i)
        if mp is None:
            break
        palavra, a, b = mp.group(1), mp.start(1), mp.end(1)
        if palavra == "e" and atual:
            # "Matemática e Português" / "e de Português": um grupo novo.
            # "Cidadania e Desenvolvimento" junta-se outra vez em `_resolver`.
            mo = _OUTRA_DISCIPLINA.match(s, b)
            if mo is None or mo.group(1) in _PARAGEM:
                break
            grupos.append(atual)
            atual = [(mo.start(1), mo.end(1))]
            i = mo.end(1)
            continue
        # "sexta-feira" é a data, não o fim do nome da disciplina
        if palavra in _PARAGEM or palavra.split("-")[0] in _PARAGEM or len(atual) >= 4:
            break
        atual.append((a, b))
        i = b
    if atual:
        grupos.append(atual)
    return [o[g[0][0]:g[-1][1]] for g in grupos]


_PALAVRA = re.compile(r"\s*([a-z][a-z'-]*)")
_OUTRA_DISCIPLINA = re.compile(r"\s+(?:(?:de|da|do|das|dos)\s+)?([a-z][a-z'-]*)")


def _resolver(falados: List[str]) -> List[str]:
    """Os nomes das disciplinas. Junta primeiro ("Cidadania e
    Desenvolvimento", "Física e Química" são UMA); separa se não for."""
    if not falados:
        return []
    if len(falados) > 1:
        junto = " e ".join(falados)
        mapa = _disciplinas_do_horario()
        alvo = _ALIASES.get(_norm(junto), _norm(junto))
        if alvo in mapa:
            return [mapa[alvo]]
    nomes = []
    for f in falados:
        n = normalizar_disciplina(f)
        if n and n not in nomes:
            nomes.append(n)
    return nomes


def _periodo(s: str, hoje: date) -> Optional[Tuple[date, date]]:
    """O intervalo de uma pergunta ("esta semana", "amanhã"), ou None (tudo)."""
    domingo = hoje + timedelta(days=6 - hoje.weekday())
    if re.search(r"\b(?:proxima\s+semana|semana\s+que\s+vem)\b", s):
        return domingo + timedelta(days=1), domingo + timedelta(days=7)
    if re.search(r"\b(?:n?esta|n?essa)\s+semana\b", s):
        return hoje, domingo
    if re.search(r"\b(?:este|neste|esse|nesse)\s+mes\b", s):
        fim = _somar_meses(hoje.replace(day=1), 1) - timedelta(days=1)
        return hoje, fim
    m = re.search(rf"\bpr[oó]xim[oa]s\s+(?P<n>{_NUM})\s+(?P<u>dias|semanas)\b", s)
    if m:
        n = _numero(m.group("n")) * (7 if m.group("u") == "semanas" else 1)
        return hoje, hoje + timedelta(days=max(0, n))
    d, _vaga = resolver_data(s, hoje)
    if d is not None:
        return d, d
    return None


def detectar(texto: str, hoje: Optional[date] = None) -> Optional[dict]:
    """O pedido sobre testes e trabalhos, ou None.

    {"acao": "adicionar"|"listar"|"quando"|"feito"|"remover"|"mudar",
     "tipo", "tipos", "disciplinas", "data", "data_vaga", "periodo",
     "data_antiga"}
    """
    from core.generator import remover_vocativo

    o = unicodedata.normalize("NFC", remover_vocativo(texto or "").strip())
    s = _sem_acento(o)
    if len(s) != len(o):              # um carácter que se desfez em dois
        o = s
    if not s or len(s) > 300:
        return None
    m_tipo = _TIPO.search(s)
    entregar = re.search(r"\bo\s+que\s+(?:e\s+que\s+)?(?:eu\s+)?(?:tenho|ha)\s+(?:para|pra|de|que)"
                         r"\s+(?:entregar|apresentar|estudar)\b", s)
    if m_tipo is None and not entregar:
        return None
    # Os donos de outras ordens vêm antes: "me lembra às 18 de estudar para o
    # teste" é um lembrete com hora; "manda ao pai que tenho teste" é um
    # recado; "cancela o lembrete do teste" é do agendador.
    if _LEMBRETE.search(s):
        return None
    try:
        from core import mensagens
        from core.tools import detectar_agendamento

        if detectar_agendamento(o) is not None or mensagens.detectar(o) is not None:
            return None
    except Exception:
        pass
    hoje = hoje or agora().date()
    tipo = _tipo_de(m_tipo.group("tipo")) if m_tipo else "trabalho"
    disciplinas = _resolver(_disciplinas_depois(s, o, m_tipo.end())) if m_tipo else []
    base = {"tipo": tipo, "tipos": _tipos_pedidos(s), "disciplinas": disciplinas,
            "data": None, "data_vaga": False, "periodo": None, "data_antiga": None}

    if m_tipo is not None and _REMOVER.search(s):
        d, _v = resolver_data(s, hoje)
        return {**base, "acao": "remover", "data_antiga": d}
    mm = _MUDAR.search(s)
    if m_tipo is not None and mm and not re.search(r"\bja\s+passou\s*[?!.]*$", s):
        resto = mm.group("resto") or mm.group("resto2") or ""
        nova, vaga = resolver_data(resto, hoje)
        if nova is not None or vaga or re.search(r"\b(?:para|pra)\b", s):
            antiga, _v = resolver_data(s[:mm.start()], hoje)
            return {**base, "acao": "mudar", "data": nova, "data_vaga": vaga,
                    "data_antiga": antiga}
    if m_tipo is not None and _FEITO.search(s):
        d, _v = resolver_data(s, hoje)
        return {**base, "acao": "feito", "data_antiga": d}
    if m_tipo is not None and _QUANDO.search(s):
        d, _v = resolver_data(s, hoje)
        return {**base, "acao": "quando", "data": d}
    if entregar or _LISTAR.search(s):
        return {**base, "acao": "listar", "periodo": _periodo(s, hoje)}

    m = _ADICIONAR.match(s)
    if m is None:
        return None
    data, vaga = resolver_data(s, hoje)
    pergunta = s.rstrip().endswith("?")
    tem_verbo = bool(m.group("verbo") or m.group("pedido"))
    if not tem_verbo and data is None:
        return None                 # "teste de som": sem verbo nem data, não é isto
    if tipo in DE_ENTREGAR and not disciplinas and not _ENTREGAR.search(s):
        return None                 # "tenho trabalho amanhã" é o emprego
    if not disciplinas and data is None and not vaga:
        return None                 # "tenho um teste para ti"
    if pergunta:
        # "Tenho teste de Matemática na sexta?" é uma pergunta.
        return {**base, "acao": "quando", "data": data}
    return {**base, "acao": "adicionar", "data": data, "data_vaga": vaga}


def e_mudanca(pedido: Optional[dict]) -> bool:
    """O pedido mexe na lista? (Na VPS com a ponte de pé, estes vão ao PC.)"""
    return bool(pedido) and pedido.get("acao") in ("adicionar", "remover", "feito", "mudar")


# ================================================================ lembretes
def _em(d: date, hm: Tuple[int, int]) -> datetime:
    return datetime(d.year, d.month, d.day, hm[0], hm[1])


def horarios_de_lembrete(tipo: str, data: date, agora_: datetime) -> List[datetime]:
    """Quando lembrar, só no futuro.

    Teste e exame: o primeiro aviso 3 dias antes, às 18h (ou 2 dias antes,
    se os 3 já passaram: quem anota na quarta o teste de sexta ainda estuda
    na quarta), a véspera às 18h e a manhã do dia às 7h45.
    Trabalho e apresentação: um só, 2 dias antes às 18h (ou na véspera)."""
    margem = agora_ + timedelta(minutes=1)
    if tipo in DE_ESTUDAR:
        cedo = next((t for t in (_em(data - timedelta(days=3), HORA_TARDE),
                                 _em(data - timedelta(days=2), HORA_TARDE)) if t > margem), None)
        lista = [cedo, _em(data - timedelta(days=1), HORA_TARDE), _em(data, HORA_MANHA)]
    else:
        lista = [next((t for t in (_em(data - timedelta(days=2), HORA_TARDE),
                                   _em(data - timedelta(days=1), HORA_TARDE)) if t > margem),
                      None)]
    return sorted({t for t in lista if t is not None and t > margem})


def texto_do_lembrete(item: dict, quando_toca: datetime) -> str:
    """O que se diz quando o lembrete toca (depois de "Lembrete:")."""
    data = date.fromisoformat(item["data"])
    dia = quando_toca.date()
    desc = descrever(item)
    n = (data - dia).days
    if item.get("tipo") in DE_ESTUDAR:
        if n == 0:
            return f"hoje é o {desc}. Boa sorte!"
        if n == 1:
            return f"amanhã é o {desc}. Uma última revisão?"
        return f"estudar para o {desc}, que é {quando(data, dia)}."
    if item.get("tipo") == "apresentacao":
        return f"a {desc} é {quando(data, dia)}. Está tudo pronto?"
    return f"o {desc} é para entregar {quando(data, dia)}."


# =================================================================== loja
_lojas: Dict[str, "Avaliacoes"] = {}
_lojas_trava = threading.Lock()


def loja(pasta: Path) -> "Avaliacoes":
    """A lista desta pasta de dados. UMA por processo: o assistente, a ponte
    e o bom dia veem a mesma (e o mesmo cadeado)."""
    chave = str(Path(pasta).resolve())
    with _lojas_trava:
        lj = _lojas.get(chave)
        if lj is None:
            lj = _lojas[chave] = Avaliacoes(Path(pasta) / ARQUIVO)
        return lj


def _item_valido(bruto) -> Optional[dict]:
    """Um item vindo de fora (ponte, ficheiro): só os campos conhecidos."""
    if not isinstance(bruto, dict):
        return None
    try:
        id_ = str(bruto["id"])
        tipo = str(bruto["tipo"])
        estado = str(bruto.get("estado") or "ativo")
        data = date.fromisoformat(str(bruto["data"])).isoformat()
        em = float(bruto.get("em") or 0)
        criado = float(bruto.get("criado_em") or em)
    except (KeyError, TypeError, ValueError):
        return None
    if not re.fullmatch(r"[\w-]{1,40}", id_) or tipo not in TIPOS or estado not in ESTADOS:
        return None
    disc = re.sub(r"\s+", " ", str(bruto.get("disciplina") or "")).strip()[:MAX_DISCIPLINA]
    return {"id": id_, "tipo": tipo, "disciplina": disc, "data": data, "estado": estado,
            "criado_em": criado, "em": em}


def _chave_lww(item: dict) -> tuple:
    """A mais recente ganha; no empate, uma ordem fixa (os dois lados
    decidem igual, e a fusão converge sem ir e voltar)."""
    return (float(item.get("em") or 0),
            json.dumps({k: item.get(k) for k in ("estado", "data", "tipo", "disciplina")},
                       sort_keys=True, ensure_ascii=False))


class Avaliacoes:
    """A lista guardada em data/avaliacoes.json, com os lembretes no
    agendador (quando há um: só no PC)."""

    def __init__(self, arquivo: Path, agendador=None) -> None:
        self.arquivo = Path(arquivo)
        self.agendador = agendador
        self._trava = threading.RLock()
        self._itens: List[dict] = []
        self._observadores: List[Callable[[List[dict]], None]] = []
        self._carregar()

    # ------------------------------------------------------------ disco
    def _carregar(self) -> None:
        try:
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            dados = {}
        itens = []
        for bruto in (dados.get("itens") if isinstance(dados, dict) else None) or []:
            item = _item_valido(bruto)
            if item is None:
                continue
            lem = bruto.get("lembretes")
            item["lembretes"] = ([str(x) for x in lem] if isinstance(lem, list) else None)
            itens.append(item)
        self._itens = itens

    def _gravar(self) -> None:
        """Escrita atómica: um JARVIS desligado a meio não deixa meio ficheiro."""
        self.arquivo.parent.mkdir(parents=True, exist_ok=True)
        texto = json.dumps({"v": 1, "itens": self._itens}, ensure_ascii=False, indent=1)
        fd, tmp = tempfile.mkstemp(prefix=".avaliacoes-", suffix=".json",
                                   dir=str(self.arquivo.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(texto)
            for tentativa in range(5):
                try:
                    os.replace(tmp, self.arquivo)
                    break
                except PermissionError:      # Windows: alguém a ler neste instante
                    if tentativa == 4:
                        raise
                    time.sleep(0.05)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _expirar(self, hoje: date) -> bool:
        """Um dia depois da data, o item sai (e a lápide também: o item do
        outro lado expira no mesmo dia, não há o que ressuscitar)."""
        limite = (hoje - timedelta(days=1)).isoformat()
        antes = len(self._itens)
        self._itens = [i for i in self._itens if i["data"] >= limite]
        return len(self._itens) != antes

    # ---------------------------------------------------------- leitura
    def itens(self, hoje: Optional[date] = None, tipos=TIPOS,
              ate: Optional[date] = None, desde: Optional[date] = None) -> List[dict]:
        """Os ativos de hoje em diante (por data), com filtro de tipo/período."""
        hoje = hoje or agora().date()
        with self._trava:
            if self._expirar(hoje):
                self._gravar_seguro()
            desde = max(desde or hoje, hoje)
            fora = [dict(i) for i in self._itens if i["estado"] == "ativo"
                    and i["tipo"] in tipos and i["data"] >= desde.isoformat()
                    and (ate is None or i["data"] <= ate.isoformat())]
        return sorted(fora, key=lambda i: (i["data"], i["criado_em"]))

    def procurar(self, tipos=TIPOS, disciplinas=(), data: Optional[date] = None,
                 hoje: Optional[date] = None, incluir_ontem: bool = False) -> List[dict]:
        hoje = hoje or agora().date()
        alvo = {_norm(d) for d in disciplinas if d}
        desde = hoje - timedelta(days=1) if incluir_ontem else hoje
        with self._trava:
            achados = [dict(i) for i in self._itens if i["estado"] == "ativo"
                       and i["tipo"] in tipos and i["data"] >= desde.isoformat()
                       and (not alvo or _norm(i["disciplina"]) in alvo)
                       and (data is None or i["data"] == data.isoformat())]
        return sorted(achados, key=lambda i: (i["data"], i["criado_em"]))

    # ---------------------------------------------------------- escrita
    def adicionar(self, tipo: str, disciplina: str, data: date) -> Tuple[dict, bool, List[datetime]]:
        """(item, novo, horas dos lembretes). O mesmo tipo, disciplina e dia
        já anotados não se repetem."""
        if tipo not in TIPOS:
            raise ValueError(f"tipo desconhecido: {tipo}")
        with self._trava:
            for i in self._itens:
                if (i["estado"] == "ativo" and i["tipo"] == tipo and i["data"] == data.isoformat()
                        and _norm(i["disciplina"]) == _norm(disciplina)):
                    return dict(i), False, self._horas_marcadas(i)
            agora_ts = time.time()
            item = {"id": uuid.uuid4().hex[:12], "tipo": tipo,
                    "disciplina": (disciplina or "").strip()[:MAX_DISCIPLINA],
                    "data": data.isoformat(), "estado": "ativo", "criado_em": agora_ts,
                    "em": agora_ts, "lembretes": None}
            self._itens.append(item)
            horas = self._agendar(item)
            self._gravar()
            copia = dict(item)
        self._avisar()
        return copia, True, horas

    def mudar_data(self, id_: str, data: date) -> Tuple[Optional[dict], List[datetime]]:
        with self._trava:
            item = self._por_id(id_)
            if item is None:
                return None, []
            self._cancelar(item)
            item["data"], item["em"] = data.isoformat(), max(time.time(), item["em"] + 1e-3)
            item["estado"] = "ativo"
            horas = self._agendar(item)
            self._gravar()
            copia = dict(item)
        self._avisar()
        return copia, horas

    def marcar(self, id_: str, estado: str) -> Tuple[Optional[dict], int]:
        """Riscar ("feito") ou cancelar ("removido"). (item, lembretes cancelados)."""
        if estado not in ("feito", "removido"):
            raise ValueError(estado)
        with self._trava:
            item = self._por_id(id_)
            if item is None:
                return None, 0
            n = self._cancelar(item)
            item["estado"], item["em"] = estado, max(time.time(), item["em"] + 1e-3)
            self._gravar()
            copia = dict(item)
        self._avisar()
        return copia, n

    def _por_id(self, id_: str) -> Optional[dict]:
        return next((i for i in self._itens if i["id"] == id_), None)

    def _gravar_seguro(self) -> None:
        try:
            self._gravar()
        except OSError:
            pass

    # -------------------------------------------------------- lembretes
    def ligar_agendador(self, agendador) -> None:
        """O PC liga o agendador; marca o que ficou por marcar (itens vindos
        da VPS antes de o assistente subir)."""
        self.agendador = agendador
        self.reconciliar()

    def reconciliar(self) -> int:
        """Marca os lembretes dos ativos que ainda não os têm. Sem agendador
        (a VPS), não faz nada: lá os itens ficam "por marcar" (None)."""
        if self.agendador is None:
            return 0
        n = 0
        with self._trava:
            for item in self._itens:
                if item["estado"] == "ativo" and item.get("lembretes") is None:
                    self._agendar(item)
                    n += 1
            if n:
                self._gravar_seguro()
        return n

    def _agendar(self, item: dict) -> List[datetime]:
        if self.agendador is None:
            item["lembretes"] = None           # marca quem tiver agendador (o PC)
            return []
        ids, horas = [], []
        for quando_toca in horarios_de_lembrete(item["tipo"], date.fromisoformat(item["data"]),
                                                agora()):
            try:
                t = self.agendador.criar("lembrete: " + texto_do_lembrete(item, quando_toca),
                                         "once", quando_toca.isoformat(timespec="minutes"))
            except Exception:
                continue
            ids.append(t.id)
            horas.append(quando_toca)
        item["lembretes"] = ids
        return horas

    def _cancelar(self, item: dict) -> int:
        n = 0
        if self.agendador is not None:
            for id_ in item.get("lembretes") or []:
                try:
                    n += bool(self.agendador.cancelar(id_))
                except Exception:
                    pass
            item["lembretes"] = []
        return n

    def _horas_marcadas(self, item: dict) -> List[datetime]:
        if self.agendador is None:
            return []
        horas = []
        for id_ in item.get("lembretes") or []:
            try:
                t = self.agendador.obter(id_)
            except Exception:
                t = None
            if t is not None and t.estado == "ativa" and t.proxima:
                horas.append(datetime.fromtimestamp(t.proxima))
        return sorted(horas)

    # ------------------------------------------------------------- sync
    def exportar_sync(self) -> List[dict]:
        """A lista inteira para a ponte, com as lápides e sem os ids dos
        lembretes (são do agendador DESTE lado)."""
        with self._trava:
            self._expirar(agora().date())
            return [{k: i[k] for k in ("id", "tipo", "disciplina", "data", "estado",
                                       "criado_em", "em")} for i in self._itens][:MAX_SYNC]

    def fundir(self, itens) -> int:
        """Funde a lista do outro lado; devolve quantos itens mudaram aqui.

        Não avisa os observadores: quem mandou já tem isto, e reenviar seria
        eco. Os lembretes deste lado acompanham: cancelados se o item foi
        riscado/cancelado ou mudou de dia, marcados se é novo (no PC)."""
        if not isinstance(itens, list):
            return 0
        hoje = agora().date()
        limite = (hoje - timedelta(days=1)).isoformat()
        n = 0
        with self._trava:
            for bruto in itens[:MAX_SYNC]:
                novo = _item_valido(bruto)
                if novo is None or novo["data"] < limite:
                    continue
                atual = self._por_id(novo["id"])
                if atual is not None and _chave_lww(novo) <= _chave_lww(atual):
                    continue
                if atual is None:
                    novo["lembretes"] = None
                    self._itens.append(novo)
                    if novo["estado"] == "ativo":
                        self._agendar(novo)
                else:
                    mudou_dia = atual["data"] != novo["data"]
                    if novo["estado"] != "ativo" or mudou_dia:
                        self._cancelar(atual)
                    reagendar = novo["estado"] == "ativo" and (
                        mudou_dia or atual["estado"] != "ativo" or atual.get("lembretes") is None)
                    lembretes = atual.get("lembretes")
                    atual.clear()
                    atual.update(novo)
                    atual["lembretes"] = lembretes
                    if reagendar:
                        self._agendar(atual)
                n += 1
            if n or self._expirar(hoje):
                self._gravar_seguro()
        return n

    def observar(self, fn: Callable[[List[dict]], None]) -> Callable[[], None]:
        """`fn(lista_inteira)` a cada mudança feita AQUI. Devolve o cancelar."""
        with self._trava:
            self._observadores.append(fn)

        def cancelar() -> None:
            with self._trava:
                if fn in self._observadores:
                    self._observadores.remove(fn)
        return cancelar

    def _avisar(self) -> None:
        with self._trava:
            obs = list(self._observadores)
        if not obs:
            return
        lista = self.exportar_sync()
        for fn in obs:
            try:
                fn(lista)
            except Exception:
                pass


# ================================================================ respostas
def _pasta_de(cfg=None, assistente=None) -> Path:
    for fonte in (cfg, getattr(assistente, "cfg", None)):
        paths = getattr(fonte, "paths", None)
        if paths is not None and getattr(paths, "database", None) is not None:
            return Path(paths.database).parent
    return Path("data")


def _lista_de_dias(horas: List[datetime], hoje: date) -> str:
    partes = []
    for h in horas:
        dia = _dia_curto(h.date(), hoje)
        partes.append(dia + (" de manhã" if h.hour < 12 else ""))
    return _juntar(partes)


def _frase_lembretes(itens: List[dict], horas: List[datetime], hoje: date,
                     com_agendador: bool) -> str:
    if not com_agendador:
        return " Os lembretes de estudo marca-os o PC quando se ligar."
    if not horas:
        if any(i["tipo"] in DE_ESTUDAR for i in itens):
            return " Já não vou a tempo de lembretes de estudo. Boa sorte!"
        return ""
    horas = sorted(set(horas))
    if all(i["tipo"] in DE_ESTUDAR for i in itens):
        return f" Vou lembrar-te de estudar {_lista_de_dias(horas, hoje)}."
    dias = [h.date() for h in horas]
    if len(set(dias)) == 1:
        d = dias[0]
        quando_ = _dia_curto(d, hoje)
        return f" Lembro-te {quando_ if quando_ in ('hoje', 'amanhã') else _com_artigo(d)}."
    return f" Lembro-te {_lista_de_dias(horas, hoje)}."


def _desc_varios(tipo: str, disciplinas: List[str]) -> str:
    if len(disciplinas) <= 1:
        return descrever({"tipo": tipo, "disciplina": disciplinas[0] if disciplinas else ""})
    return f"{PLURAL[tipo]} de " + _juntar(disciplinas).replace(" e ", " e de ")


def _sem_item(pedido: dict) -> str:
    tipo = pedido.get("tipo") or "teste"
    discs = pedido.get("disciplinas") or []
    alvo = _desc_varios(tipo, discs[:1]) if discs else NOME[tipo]
    art = "nenhuma" if tipo == "apresentacao" else "nenhum"
    return f"Não tenho {art} {alvo} anotad{'a' if tipo == 'apresentacao' else 'o'}."


def _escolher(lj: Avaliacoes, pedido: dict, hoje: date) -> Tuple[Optional[dict], str]:
    """O item de que se fala, ou (None, a frase a dizer)."""
    tipos = (pedido["tipo"],) if pedido["tipo"] in DE_ENTREGAR else DE_ESTUDAR
    if pedido["tipo"] == "trabalho" and not pedido.get("disciplinas"):
        tipos = DE_ENTREGAR
    achados = lj.procurar(tipos, pedido.get("disciplinas") or (), pedido.get("data_antiga"),
                          hoje, incluir_ontem=True)
    antiga = pedido.get("data_antiga")
    if not achados and antiga is not None and pedido.get("disciplinas"):
        # "o teste de Matemática de sexta" com a sexta mal percebida: a
        # disciplina chega para o achar.
        achados = lj.procurar(tipos, pedido["disciplinas"], None, hoje, incluir_ontem=True)
    if not achados:
        if antiga is not None and not pedido.get("disciplinas"):
            tipo = pedido.get("tipo") or "teste"
            art = "nenhuma" if tipo == "apresentacao" else "nenhum"
            fim = "a" if tipo == "apresentacao" else "o"
            return None, f"Não tenho {art} {NOME[tipo]} anotad{fim} {quando(antiga, hoje)}."
        return None, _sem_item(pedido)
    discs = {_norm(i["disciplina"]) for i in achados}
    if len(discs) > 1:
        nomes = _juntar([f"{descrever(i)} {quando(date.fromisoformat(i['data']), hoje)}"
                         for i in achados[:4]])
        return None, f"Tens {nomes}. Qual deles? Diz, por exemplo: já fiz o {descrever(achados[0])}."
    return achados[0], ""     # o mais próximo, se houver dois da mesma disciplina


def responder(pedido: dict, lj: Optional[Avaliacoes] = None, cfg=None, assistente=None,
              hoje: Optional[date] = None) -> str:
    """A frase para o pedido. Nunca levanta."""
    try:
        lj = lj or loja(_pasta_de(cfg, assistente))
        hoje = hoje or agora().date()
        acao = pedido.get("acao")
        if acao == "adicionar":
            return _responder_adicionar(lj, pedido, hoje)
        if acao == "listar":
            return _responder_listar(lj, pedido, hoje)
        if acao == "quando":
            return _responder_quando(lj, pedido, hoje)
        if acao in ("feito", "remover"):
            item, frase = _escolher(lj, pedido, hoje)
            if item is None:
                return frase
            item, n = lj.marcar(item["id"], "feito" if acao == "feito" else "removido")
            lembretes = ("" if not n else "os lembretes de estudo" if item["tipo"] in DE_ESTUDAR
                         else "o lembrete" if n == 1 else "os lembretes")
            if acao == "feito":
                return (f"Boa! Risquei {_o(item)} {descrever(item)}"
                        + (f" e cancelei {lembretes}." if lembretes else "."))
            return (f"Cancelei {_o(item)} {descrever(item)}"
                    + (f" e {lembretes}." if lembretes else "."))
        if acao == "mudar":
            if pedido.get("data") is None:
                item, frase = _escolher(lj, pedido, hoje)
                alvo = descrever(item) if item else _desc_varios(pedido["tipo"],
                                                                 pedido.get("disciplinas") or [])
                if pedido.get("data_vaga"):
                    return f"Para que dia passou {_o(item or pedido)} {alvo}? Diz o dia, por exemplo: passou para quinta."
                return f"Para quando passou {_o(item or pedido)} {alvo}? Diz, por exemplo: passou para quinta."
            item, frase = _escolher(lj, pedido, hoje)
            if item is None:
                return frase
            item, horas = lj.mudar_data(item["id"], pedido["data"])
            d = date.fromisoformat(item["data"])
            # "passa para sexta, dia 13" (sem o "na" de "na sexta")
            para = re.sub(r"^(?:na|no) ", "", quando(d, hoje))
            return (f"Mudei: {_o(item)} {descrever(item)} passa para {para}."
                    + _frase_lembretes([item], horas, hoje, lj.agendador is not None))
    except Exception:
        pass
    return "Não consegui mexer nos testes e trabalhos agora."


def _responder_adicionar(lj: Avaliacoes, pedido: dict, hoje: date) -> str:
    tipo, discs = pedido["tipo"], pedido.get("disciplinas") or []
    if not discs:
        return (f"De que disciplina é {'a' if tipo == 'apresentacao' else 'o'} {NOME[tipo]}? "
                f"Diz, por exemplo: tenho {NOME[tipo]} de Matemática na sexta.")
    desc = _desc_varios(tipo, discs)
    if pedido.get("data") is None:
        if pedido.get("data_vaga"):
            return f"Em que dia é {'a' if tipo == 'apresentacao' else 'o'} {desc}? Diz, por exemplo: {desc} na quinta."
        return (f"Para quando é {'a' if tipo == 'apresentacao' else 'o'} {desc}? "
                f"Diz, por exemplo: tenho {desc} na sexta.")
    data = pedido["data"]
    itens, horas, novos = [], [], 0
    for disc in discs:
        item, novo, h = lj.adicionar(tipo, disc, data)
        itens.append(item)
        horas += h
        novos += novo
    sufixo = " para entregar" if tipo == "trabalho" else ""
    if not novos:
        return f"Já tinha anotado: {desc}{sufixo} {quando(data, hoje)}."
    return (f"Anotei: {desc}{sufixo} {quando(data, hoje)}."
            + _frase_lembretes(itens, horas, hoje, lj.agendador is not None))


def _frase_item(i: dict, hoje: date) -> str:
    d = date.fromisoformat(i["data"])
    sufixo = " para entregar" if i["tipo"] == "trabalho" else ""
    return f"{descrever(i)}{sufixo} {quando(d, hoje)}"


def _responder_listar(lj: Avaliacoes, pedido: dict, hoje: date) -> str:
    periodo = pedido.get("periodo")
    desde, ate = (periodo if periodo else (None, None))
    itens = lj.itens(hoje, tipos=pedido.get("tipos") or TIPOS, ate=ate, desde=desde)
    discs = {_norm(d) for d in pedido.get("disciplinas") or []}
    if discs:
        itens = [i for i in itens if _norm(i["disciplina"]) in discs]
    tipos = pedido.get("tipos") or TIPOS
    if set(tipos) == set(TIPOS):
        nome = "testes nem trabalhos"
    elif set(tipos) == set(DE_ENTREGAR):
        nome = "nada para entregar"
    else:
        nome = "testes"
    quando_ = _nome_periodo(periodo, hoje)
    if not itens:
        if nome == "nada para entregar":
            return f"{quando_ or 'Por agora'}{',' if quando_ else ''} não tens nada para entregar."
        return (f"{quando_}, não tens {nome} anotados." if quando_
                else f"Não tens {nome} anotados.")
    frases = [_frase_item(i, hoje) for i in itens[:6]]
    resto = len(itens) - len(frases)
    lista = "; ".join(frases[:-1]) + ("; e " if len(frases) > 1 else "") + frases[-1]
    if resto:
        lista += f"; e mais {resto}"
    inicio = f"{quando_}, tens" if quando_ else "Tens"
    if len(itens) == 1:
        return f"{inicio} {lista}."
    return f"{inicio} {len(itens)}: {lista}."


def _nome_periodo(periodo, hoje: date) -> str:
    if not periodo:
        return ""
    a, b = periodo
    domingo = hoje + timedelta(days=6 - hoje.weekday())
    if a == b:
        q = quando(a, hoje)
        return q[:1].upper() + q[1:]
    if a == hoje and b == domingo:
        return "Esta semana"
    if a == domingo + timedelta(days=1) and b == domingo + timedelta(days=7):
        return "Na próxima semana"
    if a == hoje and b.day >= 28 and (b + timedelta(days=1)).day == 1:
        return "Este mês"
    return f"Até {quando(b, hoje)}"


def _responder_quando(lj: Avaliacoes, pedido: dict, hoje: date) -> str:
    tipo = pedido["tipo"]
    tipos = DE_ESTUDAR if tipo in DE_ESTUDAR else DE_ENTREGAR
    achados = lj.procurar(tipos, pedido.get("disciplinas") or (), None, hoje)
    if not achados:
        frase = _sem_item(pedido)
        if pedido.get("data") is not None and pedido.get("disciplinas"):
            desc = _desc_varios(tipo, pedido["disciplinas"])
            frase += f" Se queres que anote, diz: tenho {desc} {quando(pedido['data'], hoje)}."
        return frase
    data = pedido.get("data")
    if data is not None:
        no_dia = [i for i in achados if i["data"] == data.isoformat()]
        if no_dia:
            return f"Sim: {_frase_item(no_dia[0], hoje)}."
        return f"Não. {_frase_curta(achados, hoje)}"
    return _frase_curta(achados, hoje)


def _frase_curta(achados: List[dict], hoje: date) -> str:
    frases = []
    for i in achados[:4]:
        d = date.fromisoformat(i["data"])
        n = (d - hoje).days
        verbo = "é para entregar" if i["tipo"] == "trabalho" else "é"
        falta = "" if n <= 1 else f": faltam {n} dias"
        frases.append(f"{_o(i).upper()} {descrever(i)} {verbo} {quando(d, hoje)}{falta}.")
    return " ".join(frases)


# ============================================================== o bom dia
def secao_bom_dia(lj: Avaliacoes, hoje: date, dias: int = DIAS_BOM_DIA) -> str:
    """O bloco do WhatsApp: "📝 Testes e trabalhos" e uma linha por item,
    com a contagem. "" sem nada nos próximos `dias`."""
    itens = lj.itens(hoje, ate=hoje + timedelta(days=dias))
    if not itens:
        return ""
    linhas = []
    for i in itens:
        d = date.fromisoformat(i["data"])
        n = (d - hoje).days
        if n == 0:
            falta = "hoje!"
        elif n == 1:
            falta = "amanhã!"
        elif n <= 6:
            falta = f"{DIAS_CURTOS[d.weekday()]}, faltam {n} dias"
        else:
            falta = f"{DIAS_CURTOS[d.weekday()]}, {d:%d/%m}, faltam {n} dias"
        nome = i["disciplina"] or NOME[i["tipo"]]
        linhas.append(f"• {nome} ({NOME[i['tipo']]}) — {falta}")
    return TITULO + "\n" + "\n".join(linhas)


def falado_proximos(lj: Avaliacoes, hoje: date, dias: int = DIAS_FALADO) -> str:
    """Para o resumo/bom dia falado: só o que está a `dias` dias ou menos."""
    itens = lj.itens(hoje, ate=hoje + timedelta(days=dias))
    if not itens:
        return ""
    frases = []
    for i in itens:
        d = date.fromisoformat(i["data"])
        n = (d - hoje).days
        q = "hoje" if n == 0 else "amanhã" if n == 1 else _com_artigo(d)
        frases.append(f"{descrever(i)} {q}")
    return "Atenção: " + _juntar(frases) + "."


def para_o_bom_dia(cfg=None, assistente=None, agora_: Optional[datetime] = None) -> str:
    """O bloco do bom dia escrito, a partir do cfg (a pasta de dados). Nunca levanta."""
    try:
        paths = getattr(cfg, "paths", None) or getattr(getattr(assistente, "cfg", None),
                                                       "paths", None)
        if paths is None:
            return ""
        hoje = (agora_ or agora()).date()
        return secao_bom_dia(loja(Path(paths.database).parent), hoje)
    except Exception:
        return ""


def para_o_resumo(cfg=None, assistente=None, agora_: Optional[datetime] = None) -> str:
    """A frase do resumo falado (os próximos 3 dias), ou ""."""
    try:
        paths = getattr(cfg, "paths", None) or getattr(getattr(assistente, "cfg", None),
                                                       "paths", None)
        if paths is None:
            return ""
        hoje = (agora_ or agora()).date()
        return falado_proximos(loja(Path(paths.database).parent), hoje)
    except Exception:
        return ""
