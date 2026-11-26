"""Notas rápidas e hábitos com sequência de dias — por voz, sem LLM.

ONDE MORAM: NA MEMÓRIA PERMANENTE, COMO FATOS
Uma nota é um fato de categoria "nota"; cada dia cumprido de um hábito é um
fato de categoria "habito-<nome>" ("Hábito ler: feito em 2026-10-22"). Não é
preguiça de criar tabelas: a memória permanente já sincroniza PC <-> VPS pela
ponte, com lápides e "o mais recente ganha". Guardado assim, o "nota: …" dito
à Siri aparece no PC e o hábito marcado no PC conta na VPS — sem uma linha de
sincronização nova. As categorias são privadas (ver
memoria_permanente.CATEGORIAS_PRIVADAS): não entram no prompt nem no "o que
sabes sobre mim?".

UM DIA DE HÁBITO É UM FATO IMUTÁVEL
Contar a sequência a partir de marcas por dia (e não de um contador) é o que
torna isto seguro de sincronizar: dois lados que marcam o mesmo dia geram o
MESMO texto, logo a mesma chave, e fundem-se num fato só. Um contador somado
dos dois lados contaria o dia em dobro.

Os detetores aqui são específicos e ancorados no início da frase, porque são
consultados ANTES da memória (core/organizador.py): "anota que…" era, até
aqui, "guarda este fato"; agora é uma nota, que é o que se quer dizer.
"""
from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

CATEGORIA_NOTA = "nota"
PREFIXO_HABITO = "habito-"
# Uma categoria tem no máximo 40 caracteres (memoria_permanente._ROTULO_OK).
_MAX_SLUG = 40 - len(PREFIXO_HABITO)


def sem_acento(texto: str) -> str:
    """"Exercício" -> "exercicio": o Whisper ora põe o acento, ora não."""
    t = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in t if not unicodedata.combining(c)).casefold()


def slug(nome: str, maximo: int = _MAX_SLUG) -> str:
    """Nome falado -> pedaço de categoria: "Beber água" -> "beber-agua"."""
    base = re.sub(r"[^\w]+", "-", sem_acento(nome)).strip("-")
    return base[:maximo].strip("-")


def _palavras(texto: str) -> List[str]:
    return [p for p in re.split(r"[^\w]+", sem_acento(texto)) if len(p) > 2]


_FIM = r"\s*[.!?]*\s*$"


# ================================================================== NOTAS
# "nota: comprar pilhas", "anota que o Rui faz anos a 3", "toma nota: …",
# "cria uma nota a dizer …". "anota" sem "que"/":" também, mas só com algo
# depois — "anota" sozinho não é nota de nada.
PADRAO_NOTA = re.compile(
    r"^\s*(?:(?:nova\s+)?nota\s*:\s*"
    r"|anot[ae](?:\s+a[íi])?(?:\s+(?:que|isto|isso|o\s+seguinte))?\s*:?\s+"
    r"|toma\s+nota(?:\s+(?:de\s+que|que|disto|disso))?\s*:?\s+"
    # Sem "escreve uma nota…": isso é o modo escrever (core/escrever.py), que
    # redige e cola um rascunho — não guardar uma linha.
    r"|(?:cria|faz)\s+uma\s+nota(?:\s+(?:a\s+dizer|dizendo|que\s+diz|com))?\s*:?\s+)"
    r"(?P<texto>.+?)" + _FIM,
    re.IGNORECASE,
)
PADRAO_PROCURAR_NOTAS = re.compile(
    r"^\s*(?:o\s+que\s+(?:(?:[ée]\s+)?que\s+)?(?:eu\s+)?anotei"
    r"|(?:tenho|h[áa])\s+(?:alguma\s+)?notas?"
    r"|procur[ae]\s+nas\s+(?:minhas\s+)?notas"
    r"|que\s+notas\s+(?:tenho|h[áa]))"
    r"\s+(?:sobre|acerca\s+de|de|do|da|com)\s+(?P<termo>.+?)" + _FIM,
    re.IGNORECASE,
)
PADRAO_LER_NOTAS = re.compile(
    r"^\s*(?:l[êe]|ler|leia|mostr[ae]|diz(?:-me)?|quais\s+s[ãa]o)\s+(?:as\s+)?"
    r"(?:minhas\s+)?(?:[úu]ltimas\s+)?notas" + _FIM
    + r"|^\s*o\s+que\s+(?:(?:[ée]\s+)?que\s+)?(?:eu\s+)?anotei" + _FIM,
    re.IGNORECASE,
)
PADRAO_APAGAR_NOTA = re.compile(
    r"^\s*(?:apag[ae]|remov[ae]|delet[ae]|tir[ae])\s+(?:a\s+)?nota\s+"
    r"(?:sobre\s+|de\s+|do\s+|da\s+|que\s+diz\s+)?(?P<termo>.+?)" + _FIM,
    re.IGNORECASE,
)


@dataclass
class Nota:
    id: int
    texto: str
    criada_em: float

    def para_json(self) -> dict:
        return {"id": self.id, "texto": self.texto,
                "quando": time.strftime("%d/%m/%Y %H:%M", time.localtime(self.criada_em))}


class Notas:
    """Notas curtas sobre a memória permanente (ver o topo do módulo)."""

    def __init__(self, memoria):
        self.memoria = memoria

    def anotar(self, texto: str) -> Optional[Nota]:
        texto = " ".join((texto or "").split())
        # Teto da sincronização (memoria_permanente.MAX_TEXTO_SYNC): uma nota
        # mais longa ficava só deste lado, sem aviso.
        fato = self.memoria.lembrar(texto[:480], categoria=CATEGORIA_NOTA)
        return Nota(fato.id, fato.texto, fato.criado_em) if fato else None

    def listar(self, limite: int = 50) -> List[Nota]:
        return [Nota(f.id, f.texto, f.criado_em)
                for f in self.memoria.listar(categoria=CATEGORIA_NOTA, limite=limite)]

    def procurar(self, termo: str, limite: int = 5) -> List[Nota]:
        """As notas com mais palavras do termo, mais recentes primeiro no empate.

        Por palavra e sem acentos, como `MemoriaPermanente.relevantes`: são
        dezenas de notas, e "o que anotei sobre o Rui?" tem de achar "o rui
        faz anos a 3" sem precisar de um índice.
        """
        procuradas = set(_palavras(termo))
        if not procuradas:
            return []
        achadas = []
        for n in self.listar(limite=500):
            corpo = sem_acento(n.texto)
            pontos = sum(1 for p in procuradas if p in corpo)
            if pontos:
                achadas.append((pontos, n.criada_em, n))
        achadas.sort(key=lambda x: (-x[0], -x[1]))
        return [n for _, _, n in achadas[:limite]]

    def apagar(self, termo: str) -> int:
        n = 0
        for nota in self.procurar(termo, limite=50):
            # Só as que têm TODAS as palavras: "apaga a nota do Rui" não pode
            # levar junto uma nota qualquer que só diga "faz".
            corpo = sem_acento(nota.texto)
            if all(p in corpo for p in _palavras(termo)):
                n += int(self.memoria.esquecer(nota.id))
        return n


# ================================================================ HÁBITOS
PADRAO_MARCAR_HABITO = re.compile(
    r"^\s*(?:(?:marc[ae]|regist[ae]|anot[ae]|conta|cont[ae])\s+(?:o\s+)?h[áa]bito"
    r"\s+(?:de\s+|do\s+|da\s+)?(?P<nome>.+?)"
    r"(?:\s+como\s+(?:feito|conclu[íi]do|cumprido|fechado))?(?:\s+(?:de\s+)?hoje)?"
    r"|(?:o\s+)?h[áa]bito\s+(?:de\s+)?(?P<nome2>.+?)\s+(?:est[áa]\s+|j[áa]\s+)?"
    r"(?:feito|conclu[íi]do|cumprido)(?:\s+hoje)?)" + _FIM,
    re.IGNORECASE,
)
PADRAO_DESMARCAR_HABITO = re.compile(
    r"^\s*(?:desmarc[ae]|tir[ae]|anul[ae])\s+(?:o\s+)?h[áa]bito\s+(?:de\s+)?"
    r"(?P<nome>.+?)(?:\s+de\s+hoje)?" + _FIM,
    re.IGNORECASE,
)
PADRAO_SEQUENCIA = re.compile(
    r"^\s*(?:como\s+(?:vai|est[áa]|anda)|qual\s+(?:[ée]\s+)?)\s+(?:a\s+)?(?:minha\s+)?"
    r"sequ[êe]ncia\s+(?:de\s+|do\s+|da\s+|no\s+)?(?:h[áa]bito\s+(?:de\s+)?)?(?P<nome>.+?)"
    + _FIM
    + r"|^\s*h[áa]\s+quantos\s+dias\s+(?:seguidos\s+)?(?:fa[çc]o|cumpro|mantenho)\s+"
      r"(?:o\s+h[áa]bito\s+(?:de\s+)?)?(?P<nome2>.+?)" + _FIM
    + r"|^\s*quantos\s+dias\s+seguidos\s+(?:de\s+|do\s+|da\s+)?(?:h[áa]bito\s+(?:de\s+)?)?"
      r"(?P<nome3>.+?)" + _FIM,
    re.IGNORECASE,
)
PADRAO_LISTAR_HABITOS = re.compile(
    r"^\s*(?:quais\s+s[ãa]o\s+(?:os\s+)?(?:meus\s+)?h[áa]bitos"
    r"|como\s+(?:v[ãa]o|est[ãa]o|andam)\s+(?:os\s+)?(?:meus\s+)?h[áa]bitos"
    r"|(?:l[êe]|mostr[ae])\s+(?:os\s+)?(?:meus\s+)?h[áa]bitos)" + _FIM,
    re.IGNORECASE,
)
_TEXTO_MARCA = re.compile(r"^H[áa]bito (?P<nome>.+): feito em (?P<dia>\d{4}-\d{2}-\d{2})$")


class Habitos:
    """Hábitos como marcas diárias (ver o topo do módulo)."""

    def __init__(self, memoria, hoje=date.today):
        self.memoria = memoria
        self._hoje = hoje            # trocável nos testes

    @staticmethod
    def _categoria(nome: str) -> str:
        return PREFIXO_HABITO + slug(nome)

    def marcar(self, nome: str, dia: Optional[date] = None) -> Tuple[bool, int]:
        """Marca o dia. Devolve (era_novo, sequência atual)."""
        nome = " ".join((nome or "").split()).strip(" .,")
        if not slug(nome):
            raise ValueError("hábito sem nome")
        dia = dia or self._hoje()
        cat = self._categoria(nome)
        ja = dia in self.dias(nome)
        if not ja:
            self.memoria.lembrar(f"Hábito {nome}: feito em {dia.isoformat()}", categoria=cat)
        return (not ja), self.sequencia(nome)[0]

    def desmarcar(self, nome: str, dia: Optional[date] = None) -> bool:
        dia = (dia or self._hoje()).isoformat()
        for f in self.memoria.listar(categoria=self._categoria(nome), limite=1000):
            m = _TEXTO_MARCA.match(f.texto)
            if m and m.group("dia") == dia:
                return self.memoria.esquecer(f.id)
        return False

    def dias(self, nome: str) -> set:
        dias = set()
        for f in self.memoria.listar(categoria=self._categoria(nome), limite=5000):
            m = _TEXTO_MARCA.match(f.texto)
            if m:
                try:
                    dias.add(date.fromisoformat(m.group("dia")))
                except ValueError:
                    pass
        return dias

    def sequencia(self, nome: str) -> Tuple[int, bool]:
        """(dias seguidos, feito hoje?).

        A sequência continua VIVA enquanto o dia não acabou: feito ontem e
        ainda não hoje são N dias, não zero — às 9 da manhã ninguém falhou
        o hábito do dia ainda.
        """
        dias = self.dias(nome)
        hoje = self._hoje()
        feito_hoje = hoje in dias
        cursor = hoje if feito_hoje else hoje - timedelta(days=1)
        n = 0
        while cursor in dias:
            n += 1
            cursor -= timedelta(days=1)
        return n, feito_hoje

    def nomes(self) -> List[str]:
        """Os hábitos que já têm alguma marca, pelo nome como foi dito."""
        vistos: Dict[str, str] = {}
        for f in self.memoria.listar(prefixo=PREFIXO_HABITO, limite=5000):
            m = _TEXTO_MARCA.match(f.texto)
            if m:
                vistos.setdefault(f.categoria, m.group("nome"))
        return sorted(vistos.values(), key=sem_acento)

    def resumo(self) -> Dict[str, dict]:
        return {nome: {"sequencia": s, "feito_hoje": h,
                       "dias": sorted(d.isoformat() for d in self.dias(nome))}
                for nome in self.nomes()
                for s, h in [self.sequencia(nome)]}


def _dias_txt(n: int, seguidos: bool = False) -> str:
    """"1 dia seguido", "3 dias seguidos" — a concordância que a voz lê."""
    plural = "s" if n != 1 else ""
    return f"{n} dia{plural}" + (f" seguido{plural}" if seguidos else "")


# ============================================================= despacho
def detectar(texto: str):
    """(acao, argumento) para notas e hábitos, ou None.

    Hábitos antes das notas: "anota o hábito ler" começa como "anota…" e é
    uma marca de hábito, não uma nota que diz "o hábito ler".
    """
    t = (texto or "").strip()
    if not t:
        return None
    m = PADRAO_DESMARCAR_HABITO.match(t)
    if m:
        return ("desmarcar_habito", m.group("nome").strip())
    m = PADRAO_MARCAR_HABITO.match(t)
    if m:
        return ("marcar_habito", (m.group("nome") or m.group("nome2")).strip())
    if PADRAO_LISTAR_HABITOS.match(t):
        return ("listar_habitos", None)
    m = PADRAO_SEQUENCIA.match(t)
    if m:
        nome = m.group("nome") or m.group("nome2") or m.group("nome3")
        return ("sequencia", nome.strip())
    m = PADRAO_APAGAR_NOTA.match(t)
    if m:
        return ("apagar_nota", m.group("termo").strip())
    m = PADRAO_PROCURAR_NOTAS.match(t)
    if m:
        return ("procurar_notas", m.group("termo").strip())
    if PADRAO_LER_NOTAS.match(t):
        return ("ler_notas", None)
    m = PADRAO_NOTA.match(t)
    if m and len(m.group("texto").strip()) >= 3:
        return ("nota", m.group("texto").strip())
    return None


def responder(acao: str, arg, notas: Notas, habitos: Habitos) -> str:
    """O texto falado de cada ação. Sem LLM: são dados, não opinião."""
    if acao == "nota":
        nota = notas.anotar(arg)
        return f"Anotado: {nota.texto}." if nota else "Isso é curto demais para anotar."
    if acao == "ler_notas":
        lista = notas.listar(limite=5)
        if not lista:
            return "Ainda não tens notas. Diz, por exemplo: nota, comprar pilhas."
        total = len(notas.listar(limite=500))
        corpo = "; ".join(n.texto for n in lista)
        mais = f" E mais {total - len(lista)} no painel." if total > len(lista) else ""
        return f"As tuas últimas notas: {corpo}.{mais}"
    if acao == "procurar_notas":
        achadas = notas.procurar(arg, limite=3)
        if not achadas:
            return f"Não anotaste nada sobre {arg}."
        return (f"Sobre {arg}, anotaste: " + "; ".join(n.texto for n in achadas) + ".")
    if acao == "apagar_nota":
        n = notas.apagar(arg)
        return (f"Apaguei {n} nota{'s' if n != 1 else ''} sobre {arg}." if n
                else f"Não achei nenhuma nota sobre {arg}.")
    if acao == "marcar_habito":
        try:
            novo, seq = habitos.marcar(arg)
        except ValueError:
            return "Qual hábito?"
        if not novo:
            return f"O hábito {arg} já estava marcado hoje. Sequência: {_dias_txt(seq)}."
        return f"Hábito {arg} marcado. Sequência: {_dias_txt(seq, True)}."
    if acao == "desmarcar_habito":
        return (f"Tirei a marca de hoje do hábito {arg}." if habitos.desmarcar(arg)
                else f"O hábito {arg} não estava marcado hoje.")
    if acao == "sequencia":
        if not habitos.dias(arg):
            return f"Ainda não marcaste o hábito {arg}. Diz: marca o hábito {arg} como feito."
        seq, hoje = habitos.sequencia(arg)
        if seq == 0:
            return f"A sequência de {arg} está a zero. Hoje é um bom dia para recomeçar."
        falta = "" if hoje else " Ainda falta o de hoje."
        return f"Estás com {_dias_txt(seq, True)} de {arg}.{falta}"
    if acao == "listar_habitos":
        nomes = habitos.nomes()
        if not nomes:
            return "Ainda não tens hábitos marcados."
        partes = []
        for nome in nomes[:6]:
            seq, hoje = habitos.sequencia(nome)
            partes.append(f"{nome}, {_dias_txt(seq)}{'' if hoje else ' (falta hoje)'}")
        return "Os teus hábitos: " + "; ".join(partes) + "."
    return "Não percebi."
