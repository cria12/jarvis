"""Rotinas com nome: uma sequência de comandos falados que corre com uma frase.

    "cria uma rotina chamada começar o dia: abre o Spotify e abre o Gmail"
    "começar o dia"                -> abre o Spotify, abre o Gmail, e resume
    "quais são as minhas rotinas?" / "o que faz a rotina começar o dia?"
    "apaga a rotina começar o dia"

UMA ROTINA É TEXTO, NÃO CÓDIGO
Cada passo é a frase que se diria ao JARVIS e corre pelo caminho da voz
(core/plano.py): mesmos detetores, mesmo portão de segurança. Uma rotina não
ganha poderes que a voz não tem — "liberar edição" continua a pedir o "sim".

GUARDADA COMO FATO DA MEMÓRIA, PARA EXISTIR NO PC E NA VPS
Categoria "rotina-<nome>" (privada: ver memoria_permanente.CATEGORIAS_PRIVADAS),
texto "Rotina começar o dia: abre o Spotify | abre o Gmail". A ponte já
sincroniza fatos; criada no PC, a rotina existe na VPS sem nada novo. Mudar
uma rotina é apagar a antiga (fica a lápide, que também viaja) e gravar a nova.

AÇÕES DESTRUTIVAS PEDEM O "SIM" NA HORA
Gravar "apaga as minhas notas" numa rotina e esquecer-se disso é o acidente
clássico das automações. Um passo que apaga, envia, compra, paga ou desliga o
PC (ver DESTRUTIVO) para a rotina e pergunta, NA HORA, se pode seguir —
autorizar uma vez, ao criar, não autoriza para sempre.
"""
from __future__ import annotations

import re
import time
from typing import Dict, List, Optional, Tuple

from core.plano import (Execucao, correr_passo, dividir_em_passos, evento,
                        resposta_final)
from core.produtividade import sem_acento, slug

PREFIXO = "rotina-"
MAX_PASSOS = 10
MAX_TEXTO = 480                     # cabe no limite da sincronização (500)
JANELA_CONFIRMACAO_S = 60.0
SEPARADOR = " | "

_FIM = r"\s*[.!?]*\s*$"

# Apagar, enviar, comprar, pagar, desligar o PC. "pag" sozinho apanhava
# "página"; "compr" apanhava "comprimento" — por isso as formas fechadas.
DESTRUTIVO = re.compile(
    r"\b(?:apag\w*|delet\w*|exclu[ií]\w*|elimin\w*|remov\w*|esvazi\w*|format\w*"
    r"|esque[çc]\w*|limp[ae]\w*\s+(?:o|a|os|as)\s+(?:hist|mem|lixo|pasta|cache)\w*"
    r"|(?:deslig|reinici|encerr)\w*\s+(?:o\s+)?(?:pc|computador|windows|sistema)"
    # Sem "compras": "a lista de compras" é a frase mais comum das listas.
    r"|envi[ae]\w*|mand[ae]\w*|compr(?:a|ar|e|o|ei)|pag(?:a|ar|ue|amento|amentos|o)"
    r"|transfer\w*|encomend\w*|fecha\s+tudo)\b",
    re.IGNORECASE,
)


def e_destrutivo(frase: str) -> bool:
    return DESTRUTIVO.search(frase or "") is not None


# ------------------------------------------------------------- detetores
PADRAO_CRIAR = re.compile(
    r"^\s*(?:cri[ae]r?|grav[ae]r?|defin[ae]r?|faz(?:er)?|guard[ae]r?|nova)\s+"
    r"(?:uma\s+)?(?:nova\s+)?rotina\s+"
    r"(?:chamada\s+|com\s+o\s+nome\s+(?:de\s+)?|de\s+nome\s+)?"
    r"[\"'“«]?(?P<nome>[^:,\"'”»]+?)[\"'”»]?"
    r"\s*(?::|,|\s+que\s+(?:faz\s*:?\s*)?|\s+com\s+(?:os\s+passos\s*:?\s*)?)\s*"
    r"(?P<passos>.+?)" + _FIM,
    re.IGNORECASE,
)
PADRAO_LISTAR = re.compile(
    r"^\s*(?:quais\s+s[ãa]o\s+(?:as\s+)?(?:minhas\s+)?rotinas"
    r"|(?:lista|mostra|l[êe]|diz)\s+(?:as\s+)?(?:minhas\s+)?rotinas"
    r"|que\s+rotinas\s+(?:tenho|h[áa]|existem))" + _FIM,
    re.IGNORECASE,
)
PADRAO_MOSTRAR = re.compile(
    r"^\s*(?:o\s+que\s+(?:[ée]\s+que\s+)?faz\s+a\s+rotina|como\s+[ée]\s+a\s+rotina"
    r"|quais\s+s[ãa]o\s+os\s+passos\s+da\s+rotina)\s+(?P<nome>.+?)" + _FIM,
    re.IGNORECASE,
)
PADRAO_APAGAR = re.compile(
    r"^\s*(?:apag[ae]r?|remov[ae]r?|delet[ae]r?|esque[çc][ae]r?|elimin[ae]r?)\s+"
    r"a\s+rotina\s+(?P<nome>.+?)" + _FIM,
    re.IGNORECASE,
)
PADRAO_CORRER = re.compile(
    r"^\s*(?:(?:corr[ae]r?|execut[ae]r?|faz(?:er)?|fa[çc]a|inici[ae]r?|come[çc]a|"
    r"lan[çc]a|dispara|rod[ae]r?|liga)\s+(?:a\s+)?)?rotina\s+(?:d[eo]\s+|chamada\s+)?"
    r"(?P<nome>.+?)" + _FIM,
    re.IGNORECASE,
)
SIM = re.compile(r"^\s*(?:sim|pode|podes|confirmo|confirmado|continua|segue|ok|"
                 r"claro|isso|pode\s+(?:ser|seguir|continuar))\b", re.IGNORECASE)
NAO = re.compile(r"^\s*(?:n[ãa]o|para|p[áa]ra|cancela|esquece|deixa)\b", re.IGNORECASE)


def _chave(nome: str) -> str:
    """Nome para comparar: sem acento, sem pontuação, espaços simples."""
    return " ".join(re.sub(r"[^\w\s]", " ", sem_acento(nome)).split())


class Rotinas:
    def __init__(self, memoria, relogio=time.time):
        self.memoria = memoria
        self._relogio = relogio
        # Rotina parada à espera do "sim" para um passo destrutivo.
        self._pendente: Optional[dict] = None

    # ----------------------------------------------------------- guardar
    def listar(self) -> Dict[str, List[str]]:
        rotinas: Dict[str, List[str]] = {}
        for f in self.memoria.listar(prefixo=PREFIXO, limite=500):
            nome, passos = self._ler(f.texto)
            if nome and passos:
                rotinas.setdefault(nome, passos)
        return rotinas

    @staticmethod
    def _ler(texto: str) -> Tuple[str, List[str]]:
        m = re.match(r"^Rotina (?P<nome>.+?): (?P<passos>.+)$", texto or "")
        if not m:
            return "", []
        return m.group("nome"), [p.strip() for p in m.group("passos").split("|") if p.strip()]

    def obter(self, nome: str) -> Optional[Tuple[str, List[str]]]:
        alvo = _chave(nome)
        for nome_real, passos in self.listar().items():
            if _chave(nome_real) == alvo:
                return nome_real, passos
        return None

    def criar(self, nome: str, passos: List[str]) -> str:
        nome = " ".join((nome or "").split()).strip(" .,:")
        if len(_chave(nome)) < 3:
            return "O nome da rotina tem de ter pelo menos três letras."
        passos = [" ".join(p.replace("|", " ").split()) for p in passos if p.strip()]
        if not passos:
            return "A rotina precisa de pelo menos um passo."
        if len(passos) > MAX_PASSOS:
            return f"Uma rotina tem no máximo {MAX_PASSOS} passos."
        nomes = {_chave(n) for n in self.listar()} | {_chave(nome)}
        for p in passos:
            # Uma rotina a chamar outra (ou a si mesma) é um laço à espera de
            # acontecer, e "trata disto" dentro de uma rotina daria ao modelo
            # o poder de decidir passos sem ninguém ver o plano.
            if (_chave(p) in nomes or PADRAO_CORRER.match(p)
                    or re.match(r"^\s*(?:trata|faz\s+(?:isto|isso)\s+por\s+mim)", p, re.I)):
                return "Uma rotina não pode chamar outra rotina nem o modo agente."
        texto = f"Rotina {nome}: " + SEPARADOR.join(passos)
        if len(texto) > MAX_TEXTO:
            return "Essa rotina é longa demais; divide-a em duas."
        self._apagar_categoria(nome)
        if self.memoria.lembrar(texto, categoria=PREFIXO + slug(nome, 40 - len(PREFIXO))) is None:
            return "Não consegui guardar a rotina."
        aviso = ""
        perigosos = [i + 1 for i, p in enumerate(passos) if e_destrutivo(p)]
        if perigosos:
            n = ", ".join(map(str, perigosos))
            aviso = f" O passo {n} vai pedir confirmação de cada vez que a rotina correr."
        return (f"Rotina {nome} criada com {len(passos)} passo{'s' if len(passos) != 1 else ''}. "
                f"Para a correr, diz: {nome}.{aviso}")

    def apagar(self, nome: str) -> bool:
        achada = self.obter(nome)
        if achada is None:
            return False
        return self._apagar_categoria(achada[0]) > 0

    def _apagar_categoria(self, nome: str) -> int:
        n = 0
        alvo = _chave(nome)
        for f in self.memoria.listar(prefixo=PREFIXO, limite=500):
            if _chave(self._ler(f.texto)[0]) == alvo:
                n += int(self.memoria.esquecer(f.id))
        return n

    # ---------------------------------------------------------- detetar
    def detectar(self, texto: str):
        """(acao, argumento) ou None. O nome da rotina dito sozinho corre-a."""
        t = (texto or "").strip()
        if not t:
            return None
        m = PADRAO_CRIAR.match(t)
        if m:
            return ("criar", (m.group("nome").strip(), dividir_em_passos(m.group("passos"))))
        if PADRAO_LISTAR.match(t):
            return ("listar", None)
        m = PADRAO_MOSTRAR.match(t)
        if m:
            return ("mostrar", m.group("nome").strip())
        m = PADRAO_APAGAR.match(t)
        if m:
            return ("apagar", m.group("nome").strip())
        m = PADRAO_CORRER.match(t)
        if m:
            return ("correr", m.group("nome").strip())
        # Pelo nome, sozinho: "começar o dia". Só se a fala INTEIRA for o
        # nome — "vamos começar o dia com calma" é conversa, não a rotina.
        if len(t) <= 60 and self.memoria is not None:
            achada = self.obter(t)
            if achada is not None:
                return ("correr", achada[0])
        return None

    @property
    def aguardando(self) -> bool:
        if self._pendente and self._relogio() - self._pendente["desde"] > JANELA_CONFIRMACAO_S:
            self._pendente = None
        return self._pendente is not None

    # ------------------------------------------------------------ correr
    def responder(self, acao: str, arg) -> str:
        """As ações que são só texto (criar, listar, mostrar, apagar)."""
        if acao == "criar":
            nome, passos = arg
            return self.criar(nome, passos)
        if acao == "listar":
            rotinas = self.listar()
            if not rotinas:
                return ("Ainda não tens rotinas. Diz, por exemplo: cria uma rotina "
                        "chamada começar o dia: abre o Spotify e abre o Gmail.")
            nomes = sorted(rotinas, key=sem_acento)
            return f"Tens {len(nomes)} rotina{'s' if len(nomes) != 1 else ''}: " + "; ".join(nomes) + "."
        if acao == "mostrar":
            achada = self.obter(arg)
            if achada is None:
                return f"Não conheço a rotina {arg}."
            nome, passos = achada
            return f"A rotina {nome} faz: " + "; ".join(passos) + "."
        if acao == "apagar":
            return (f"Rotina {arg} apagada." if self.apagar(arg)
                    else f"Não conheço a rotina {arg}.")
        return "Não percebi."

    def correr(self, assistente, nome: str, stop_flag=None):
        """Gerador de eventos: corre a rotina inteira (ou até um passo perigoso)."""
        achada = self.obter(nome)
        if achada is None:
            texto = f"Não conheço a rotina {nome}."
            yield from resposta_final(texto, texto, "rotina")
            return
        nome, passos = achada
        exe = Execucao(nome=nome, passos=passos)
        yield evento("log", f"rotina {nome}: {len(passos)} passos")
        yield from self._continuar(assistente, exe, 0, stop_flag, confirmado=False)

    def continuar_pendente(self, assistente, resposta: str, stop_flag=None):
        """A resposta ao "Confirma?" de um passo perigoso. None = não era para
        nós (a fala segue o caminho normal e a rotina fica cancelada)."""
        if not self.aguardando:
            return None
        p, self._pendente = self._pendente, None
        if SIM.match(resposta or ""):
            return self._continuar(assistente, p["exe"], p["indice"], stop_flag,
                                   confirmado=True)
        texto = f"Parei a rotina {p['exe'].nome}."
        if NAO.match(resposta or ""):
            return resposta_final(texto, self._relato(p["exe"], texto), "rotina")
        return None

    def _continuar(self, assistente, exe: Execucao, inicio: int, stop_flag,
                   confirmado: bool):
        total = len(exe.passos)
        for i in range(inicio, total):
            frase = exe.passos[i]
            if stop_flag is not None and stop_flag():
                exe.parou = "interrompida"
                break
            if e_destrutivo(frase) and not (confirmado and i == inicio):
                self._pendente = {"exe": exe, "indice": i, "desde": self._relogio()}
                pergunta = (f"O passo {i + 1} da rotina {exe.nome} é: {frase}. "
                            f"Pode apagar ou enviar alguma coisa. Confirma?")
                yield evento("log", f"rotina {exe.nome}: à espera de confirmação "
                                    f"para o passo {i + 1}")
                yield from resposta_final(pergunta, pergunta, "rotina",
                                          dados=exe.para_json())
                return
            yield evento("log", f"rotina {exe.nome}: passo {i + 1}/{total} — {frase}")
            r = yield from correr_passo(assistente, frase, stop_flag)
            exe.resultados.append(r)
            if r.pendente:
                exe.parou = f"o passo {i + 1} ficou à espera: {r.motivo}"
                break
            # Um passo que falha NÃO para a rotina: o Spotify não abrir não é
            # razão para o Gmail não abrir. O resumo diz o que falhou.
        yield from self._fechar(exe)

    def _fechar(self, exe: Execucao):
        feitos, total = exe.feitos, len(exe.passos)
        falhas = [r for r in exe.resultados if not r.ok]
        if exe.parou:
            falado = (f"Rotina {exe.nome}: fiz {feitos} de {total} passos e parei, "
                      f"porque {exe.parou}.")
        elif falhas:
            falado = (f"Rotina {exe.nome}: {feitos} de {total} passos feitos. "
                      f"Falhou: " + "; ".join(r.frase for r in falhas) + ".")
        else:
            falado = f"Rotina {exe.nome} concluída: {total} de {total} passos."
        yield from resposta_final(falado, self._relato(exe, falado), "rotina",
                                  dados=exe.para_json())

    @staticmethod
    def _relato(exe: Execucao, fecho: str) -> str:
        linhas = [f"{i + 1}. {r.frase}: {r.texto or r.motivo or ('ok' if r.ok else 'falhou')}"
                  for i, r in enumerate(exe.resultados)]
        return "\n".join(linhas + [fecho]) if linhas else fecho
