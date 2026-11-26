"""Listas por voz: "adiciona leite e ovos à lista de compras".

ONDE OS ITENS MORAM
Na memória permanente (core/memoria_permanente.py), como fatos de categoria
"lista-<nome>" e texto "Lista de <nome>: <item>". Não há tabela nova nem
sincronização nova: a memória já viaja PC↔VPS pela ponte (fatos e lápides),
e por isso "põe leite na lista" dito à Siri com o PC desligado aparece na
lista do PC quando ele volta, e "tira o leite" dito ao microfone chega à VPS.

O NOME DA LISTA VAI NO TEXTO, não só na categoria, porque a memória
identifica um fato pelo TEXTO normalizado (`chave_do_texto`): "leite" na
lista de compras e "leite" na lista da festa seriam o mesmo fato, e tirar um
tiraria o outro.

QUEM TRATA O PEDIDO
Quem o recebe. A VPS, com a ponte ligada, passa a fala ao PC (que trata e
sincroniza); sem a ponte, trata ela mesma. Nunca os dois: o pedido só segue
um caminho em interfaces/app.py::_atender, e `tools.pedido_do_pc` não recusa
listas na VPS.

ORDEM NÃO É PERGUNTA: tudo isto corre antes do RAG e do LLM, e antes da
memória — "anota leite na lista" casaria o "anota" do PADRAO_LEMBRAR.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from core.memoria_permanente import PREFIXO_LISTA

LISTA_PADRAO = "compras"
MAX_ITENS_FALADOS = 15        # mais do que isto a Siri lê um minuto inteiro
MAX_NOME = 30

# "lista do supermercado" é a lista de compras, com outras palavras.
_SINONIMOS = {"supermercado": "compras", "mercado": "compras", "compra": "compras",
              "feira": "compras", "coisas para comprar": "compras",
              "coisas pra comprar": "compras", "afazeres": "tarefas",
              "tarefa": "tarefas", "coisas para fazer": "tarefas",
              "coisas pra fazer": "tarefas", "filme": "filmes", "serie": "séries",
              "series": "séries", "livro": "livros"}
# Listas que não são nossas: "põe a música na lista de reprodução" é do
# Spotify, e "lista de contactos" é dos contactos.
_NAO_SAO_NOSSAS = re.compile(r"^(?:reprodu|contact|contat|espera|favorit|e-?mails?\b)",
                             re.IGNORECASE)
# Nomes de lista que se reconhecem logo a seguir a "lista de", quando o item
# vem depois sem pontuação: "adiciona na lista de compras leite".
_NOMES_CONHECIDOS = ("compras", "supermercado", "mercado", "tarefas", "afazeres",
                     "filmes", "séries", "series", "livros", "músicas", "musicas",
                     "presentes", "ideias", "viagem", "leituras", "desejos",
                     "receitas", "jogos", "vídeos", "videos", "projetos")

# ----------------------------------------------------------- expressões
_CORTESIA = (r"^\s*(?:por\s+favor[,\s]+)?"
             r"(?:(?:voc[êe]\s+|tu\s+)?(?:pode|podes|consegue|consegues|poderia|"
             r"podias)\s+(?:me\s+)?)?")
_LISTA = r"(?:(?:minha|nossa|a\s+minha)\s+)?lista"
# O nome não leva vírgula, dois-pontos nem pontuação final: é aí que acaba.
_NOME = r"(?:\s+(?:de|do|da|dos|das|para\s+o|para\s+a|pra|para)\s+(?P<nome>[^,.!?:;]+?))?"
_FIM = r"\s*(?:,?\s*(?:por\s+favor|tamb[ée]m))?\s*[.!?…]*\s*$"

_ADICIONAR_VERBO = (r"(?:adicion[ae]r?|acrescent[ae]r?|p[õo]e|p[õo]r|ponha|coloc[ae]r?|"
                    r"bot[ae]r?|met[ae]r?|inclu[ia]r?|inclui|anot[ae]r?|"
                    r"junt[ae]r?|inser[ei]r?|insira)")
_PARA_A_LISTA = r"(?:[àa]|na|no|para\s+a|pra(?:\s+a)?|em|dentro\s+da)\s+"

# "adiciona leite e ovos à lista de compras"
_ADICIONAR = re.compile(
    _CORTESIA + _ADICIONAR_VERBO + r"(?:-me|\s+me)?\s+(?:tamb[ée]m\s+)?"
    r"(?P<itens>.+?)\s+" + _PARA_A_LISTA + _LISTA + _NOME + _FIM, re.IGNORECASE)
# "adiciona à lista de compras: leite e ovos" / "põe na lista leite"
_ADICIONAR_LISTA_ANTES = re.compile(
    _CORTESIA + _ADICIONAR_VERBO + r"(?:-me|\s+me)?\s+" + _PARA_A_LISTA + _LISTA
    + r"(?P<cauda>(?:\s*[:,]\s*|\s+).+?)" + _FIM, re.IGNORECASE)

_TIRAR_FORMAS = (r"tir[ae]r?|retir[ae]r?|remov[ae]r?|remova|apag[ae]r?|apague|"
                 r"risc[ae]r?|risque|elimin[ae]r?|exclu[ia]r?|exclui|delet[ae]r?|"
                 r"cort[ae]r?")
_TIRAR_VERBO = r"(?:" + _TIRAR_FORMAS + r")"
_DA_LISTA = r"(?:d[aoe]|fora\s+da)\s+"
# "tira o leite da lista de compras"
_TIRAR = re.compile(
    _CORTESIA + _TIRAR_VERBO + r"(?:-me|\s+me)?\s+(?P<itens>.+?)\s+" + _DA_LISTA
    + _LISTA + _NOME + _FIM, re.IGNORECASE)
# "limpa a lista de compras", "apaga a lista de tarefas inteira"
_LIMPAR = re.compile(
    _CORTESIA + r"(?:limp[ae]r?|esvazi[ae]r?|zer[ae]r?|reinici[ae]r?|"
    + _TIRAR_FORMAS + r")\s+(?:toda\s+)?(?:a\s+)?" + _LISTA
    + r"(?:\s+(?:de|do|da|dos|das|para|pra)\s+(?P<nome>[^,.!?:;]+?))?"
    r"(?:\s+(?:inteira|toda|toda\s+ela))?" + _FIM, re.IGNORECASE)

# "o que está na lista de compras?", "lê a minha lista", "qual é a lista?"
_MOSTRAR = re.compile(
    r"^\s*(?:"
    r"(?:o\s+)?que\s+(?:[ée]\s+que\s+)?(?:eu\s+)?(?:tenho|est[áa]|h[áa]|tem|falta|"
    r"consta|ficou|t[áa])\s+(?:na|em|dentro\s+da)\s+" + _LISTA +
    r"|(?:l[êe]|ler|leia|mostr[ae]r?|diz(?:er)?|diga|fal[ae]r?|recit[ae]|repet[ei]r?)"
    r"(?:-me|\s+me)?\s+(?:a\s+|toda\s+a\s+)?" + _LISTA +
    r"|(?:qual|como)\s+(?:[ée]|est[áa])\s+a\s+" + _LISTA +
    r"|(?:a\s+)?minha\s+lista|lista)"
    r"(?:\s+(?:de|do|da|dos|das|para|pra)\s+(?P<nome>[^,.!?:;]+?))?"
    r"\s*[.!?…]*\s*$", re.IGNORECASE)
# "o que preciso comprar?" — é a lista de compras, sem a nomear.
_PRECISO_COMPRAR = re.compile(
    r"^\s*(?:o\s+)?que\s+(?:[ée]\s+que\s+)?(?:eu\s+)?(?:tenho|preciso|falta)\s+"
    r"(?:de\s+|que\s+)?comprar\b[^.!?]{0,20}[.!?…]*\s*$", re.IGNORECASE)
# "que listas tenho?", "quais são as minhas listas?"
_LISTAS = re.compile(
    r"^\s*(?:(?:que|quais)\s+(?:s[ãa]o\s+)?(?:as\s+)?(?:minhas\s+)?listas"
    r"(?:\s+(?:que\s+)?(?:eu\s+)?(?:tenho|h[áa]|existem|tens|temos|guardaste|guardou))?"
    r"|(?:mostr[ae]r?|diz(?:-me)?|diga(?:-me)?|l[êe])\s+(?:as\s+)?(?:minhas\s+)?listas"
    r"|(?:as\s+)?minhas\s+listas)\s*[.!?…]*\s*$", re.IGNORECASE)

# ------------------------------------------------------------- tarefas
# A lista de tarefas é uma lista como as outras ("tarefas"), com três frases
# a mais: criar sem dizer "lista", dar por feita e perguntar o que falta.
LISTA_TAREFAS = "tarefas"
_FEITA = (r"(?:feit[oa]s?|conclu[íi]d[oa]s?|terminad[oa]s?|pront[oa]s?|"
          r"resolvid[oa]s?|cumprid[oa]s?|comprad[oa]s?)")
_NOME_LISTA_OPCIONAL = (r"(?:\s+(?:n[ao]|d[ao])\s+(?:minha\s+)?lista(?:\s+(?:de|do|da|dos|das)\s+"
                        r"(?P<nome>[^,.!?:;]+?))?)?")
# "marca ligar ao João como feito", "põe a reunião como concluída"
_MARCAR_FEITA = re.compile(
    _CORTESIA + r"(?:marc[ae]r?|p[õo]e|p[õo]r|coloc[ae]r?|d[áa]|dar)\s+(?:a\s+tarefa\s+)?"
    r"(?P<itens>.+?)\s+(?:como|por)\s+" + _FEITA + _NOME_LISTA_OPCIONAL + _FIM,
    re.IGNORECASE)
# "a tarefa ligar ao João está feita", "terminei a tarefa X", "conclui a tarefa X"
# — só com a palavra "tarefa": "já fiz o jantar" é conversa, não ordem.
_TAREFA_FEITA = re.compile(
    r"^\s*(?:"
    r"(?:j[áa]\s+)?(?:fiz|conclu[íi]|terminei|acabei|cumpri|despachei)\s+a\s+tarefa\s+"
    r"(?P<itens1>.+?)"
    r"|a\s+tarefa\s+(?P<itens2>.+?)\s+(?:est[áa]|j[áa]\s+est[áa]|foi|ficou)\s+" + _FEITA +
    r")" + _NOME_LISTA_OPCIONAL + _FIM, re.IGNORECASE)
# "nova tarefa: ligar ao contabilista", "adiciona uma tarefa: X", "cria a tarefa X"
_NOVA_TAREFA = re.compile(
    _CORTESIA + r"(?:(?:adicion[ae]r?|acrescent[ae]r?|cri[ae]r?|anot[ae]r?|p[õo]e|"
    r"coloc[ae]r?|junt[ae]r?)(?:-me|\s+me)?\s+(?:uma\s+|a\s+)?(?:nova\s+)?tarefa"
    r"|nova\s+tarefa)\s*[:,]?\s+(?P<itens>.+?)" + _FIM, re.IGNORECASE)
# Com hora marcada não é uma tarefa da lista: é do agendador ("cria uma
# tarefa às 8 para…" tem de tocar às 8).
_COM_HORA = re.compile(r"\b(?:[àa]s?\s+\d{1,2}\b|\d{1,2}\s*h\b|todos?\s+os\s+dias|"
                       r"todo\s+dia|daqui\s+a)\b", re.IGNORECASE)
# "quais são as minhas tarefas?", "o que tenho para fazer?"
_MOSTRAR_TAREFAS = re.compile(
    r"^\s*(?:(?:quais\s+s[ãa]o\s+|l[êe]|mostr[ae]r?|diz(?:-me)?|diga(?:-me)?)\s*"
    r"(?:-me\s+)?(?:as\s+)?(?:minhas\s+)?tarefas(?:\s+pendentes)?"
    r"|(?:as\s+)?minhas\s+tarefas"
    r"|(?:o\s+)?que\s+(?:[ée]\s+que\s+)?(?:eu\s+)?(?:tenho|falta|me\s+falta)\s+"
    r"(?:para|pra)\s+fazer)\s*[.!?…]*\s*$", re.IGNORECASE)

_TUDO = re.compile(r"^(?:tudo|todos(?:\s+os\s+itens)?|todas(?:\s+as\s+coisas)?|"
                   r"tudo\s+o\s+que\s+(?:tem|h[áa]))$", re.IGNORECASE)
_SEPARADOR = re.compile(r"\s*,\s*(?:e\s+)?|\s*;\s*|\s+e\s+|\s+mais\s+", re.IGNORECASE)
# Numa tarefa o "e" é quase sempre parte dela ("comprar pão e leite",
# "ligar ao João e marcar a reunião" dita como uma coisa): só a vírgula separa.
_SEPARADOR_TAREFAS = re.compile(r"\s*,\s*(?:e\s+)?|\s*;\s*", re.IGNORECASE)
_ARTIGO = re.compile(r"^(?:o|a|os|as)\s+", re.IGNORECASE)


@dataclass
class PedidoLista:
    acao: str                    # adicionar | tirar | feito | mostrar | limpar | listas
    lista: str = LISTA_PADRAO    # o nome como se fala: "compras", "filmes"
    itens: List[str] = field(default_factory=list)
    # "feito" sem nomear a lista procura primeiro nas tarefas e depois nas
    # outras ("marca o leite como comprado" é da lista de compras).
    explicita: bool = True


# ----------------------------------------------------------- normalizar
def _sem_acento(t: str) -> str:
    sem = unicodedata.normalize("NFKD", t or "")
    return "".join(c for c in sem if not unicodedata.combining(c))


def _comparavel(item: str) -> str:
    """"O Leite." e "leite" são o mesmo item; "ovos" e "ovo" também."""
    t = _sem_acento(item).casefold()
    t = re.sub(r"[^\w\s]", " ", t)
    palavras = [p for p in t.split() if p not in ("o", "a", "os", "as", "um", "uma",
                                                  "uns", "umas")]
    return " ".join(p[:-1] if len(p) > 3 and p.endswith("s") else p for p in palavras)


def nome_da_lista(bruto: Optional[str]) -> str:
    """"compras do supermercado" -> "compras"; vazio -> a lista por omissão."""
    t = " ".join((bruto or "").strip().split()).strip(" .,!?:;").lower()
    t = re.sub(r"^(?:o|a|os|as|minha|meu)\s+", "", t)
    if not t:
        return LISTA_PADRAO
    if _sem_acento(t) in _SINONIMOS:
        return _SINONIMOS[_sem_acento(t)]
    primeira = t.split()[0]
    if _sem_acento(primeira) in ("compras", "supermercado", "mercado"):
        return "compras"      # "compras do supermercado", "compras da semana"
    return t[:MAX_NOME].strip()


def categoria_da_lista(nome: str) -> str:
    """A categoria na memória: "lista-" + só [a-z0-9_], até 40 caracteres
    (o limite que `validar_item` aceita do outro lado)."""
    s = re.sub(r"[^a-z0-9]+", "_", _sem_acento(nome).lower()).strip("_")
    return PREFIXO_LISTA + (s or LISTA_PADRAO)[:40 - len(PREFIXO_LISTA)]


def _texto_do_fato(nome: str, item: str) -> str:
    return f"Lista de {nome}: {item}"


def _item_do_fato(texto: str) -> Tuple[str, str]:
    """"Lista de compras: leite" -> ("compras", "leite")."""
    cabeca, _, item = (texto or "").partition(": ")
    nome = re.sub(r"^lista\s+de\s+", "", cabeca, flags=re.IGNORECASE)
    return nome.strip(), item.strip()


def separar_itens(texto: str, lista: str = LISTA_PADRAO) -> List[str]:
    """"leite, ovos e pão" -> ["leite", "ovos", "pão"], sem artigos nem
    repetidos ("leite e o leite" é um item só)."""
    itens, vistos = [], set()
    separador = _SEPARADOR_TAREFAS if lista == LISTA_TAREFAS else _SEPARADOR
    for parte in separador.split(texto or ""):
        p = _ARTIGO.sub("", parte.strip(" .,!?:;\"'“”")).strip()
        if not p or len(p) > 120:
            continue
        if _comparavel(p) in vistos:
            continue
        vistos.add(_comparavel(p))
        itens.append(p)
    return itens


# --------------------------------------------------------------- deteção
def _lista_valida(nome: Optional[str]) -> bool:
    return not (nome and _NAO_SAO_NOSSAS.match(nome.strip()))


def detectar(texto: str) -> Optional[PedidoLista]:
    """A fala é uma ordem de lista? Devolve o pedido ou None.

    ESPECÍFICO ANTES DE GENÉRICO: "apaga a lista de compras" (limpar) é
    testado antes de "apaga o leite da lista" (tirar), e "que listas tenho"
    antes de "o que tem na lista".
    """
    t = (texto or "").strip()
    if not t or not re.search(r"\blistas?\b|\bcomprar\b|\btarefas?\b|\bfazer\b|" + _FEITA,
                              t, re.IGNORECASE):
        return None
    if _LISTAS.match(t):
        return PedidoLista("listas")
    # Tarefas: "marca X como feito" antes de tudo — "põe X como feito" casaria
    # o "põe X" de adicionar se a frase dissesse "na lista".
    m = _MARCAR_FEITA.match(t) or _TAREFA_FEITA.match(t)
    if m and _lista_valida(m.group("nome")):
        bruto = next(g for g in (m.groupdict().get("itens"), m.groupdict().get("itens1"),
                                 m.groupdict().get("itens2")) if g)
        explicita = m.group("nome") is not None
        lista = nome_da_lista(m.group("nome")) if explicita else LISTA_TAREFAS
        itens = separar_itens(bruto, lista)
        if itens:
            return PedidoLista("feito", lista, itens, explicita=explicita)
    m = _NOVA_TAREFA.match(t)
    if m and not _COM_HORA.search(m.group("itens")):
        itens = separar_itens(m.group("itens"), LISTA_TAREFAS)
        if itens:
            return PedidoLista("adicionar", LISTA_TAREFAS, itens)
    if _MOSTRAR_TAREFAS.match(t):
        return PedidoLista("mostrar", LISTA_TAREFAS)
    m = _LIMPAR.match(t)
    if m and _lista_valida(m.group("nome")):
        return PedidoLista("limpar", nome_da_lista(m.group("nome")))
    m = _TIRAR.match(t)
    if m and _lista_valida(m.group("nome")):
        lista = nome_da_lista(m.group("nome"))
        if _TUDO.match(m.group("itens").strip()):
            return PedidoLista("limpar", lista)
        itens = separar_itens(m.group("itens"), lista)
        if itens:
            return PedidoLista("tirar", lista, itens)
    m = _ADICIONAR.match(t)
    if m and _lista_valida(m.group("nome")):
        lista = nome_da_lista(m.group("nome"))
        itens = separar_itens(m.group("itens"), lista)
        if itens:
            return PedidoLista("adicionar", lista, itens)
    m = _ADICIONAR_LISTA_ANTES.match(t)
    if m:
        pedido = _lista_antes(m.group("cauda"))
        if pedido is not None:
            return pedido
    m = _MOSTRAR.match(t)
    if m and _lista_valida(m.group("nome")):
        return PedidoLista("mostrar", nome_da_lista(m.group("nome")))
    if _PRECISO_COMPRAR.match(t):
        return PedidoLista("mostrar", "compras")
    return None


def _lista_antes(cauda: str) -> Optional[PedidoLista]:
    """O que vem depois de "adiciona à lista": "de compras: leite",
    ": leite", " leite" ou "de compras leite" (nome conhecido + itens)."""
    cauda = cauda or ""
    m = re.match(r"^\s*(?:de|do|da|dos|das|para|pra)\s+(?P<nome>[^,:;]+?)\s*[:,;]\s*"
                 r"(?P<itens>.+)$", cauda, re.IGNORECASE)
    if m:
        nome, itens = m.group("nome"), m.group("itens")
    else:
        m = re.match(r"^\s*(?:de|do|da|dos|das)\s+(?P<resto>.+)$", cauda, re.IGNORECASE)
        if m:
            # Sem pontuação, o nome é a primeira palavra ("lista de compras
            # leite e ovos"): um nome de várias palavras pede os dois-pontos.
            primeira, _, itens = m.group("resto").strip().partition(" ")
            if _sem_acento(primeira.lower()) not in {_sem_acento(n) for n in _NOMES_CONHECIDOS}:
                return None
            nome = primeira
        else:
            nome, itens = None, cauda.lstrip(" :,;")
    if not _lista_valida(nome):
        return None
    lista = nome_da_lista(nome)
    separados = separar_itens(itens, lista)
    return PedidoLista("adicionar", lista, separados) if separados else None


# ------------------------------------------------------------- execução
def _juntar(itens: List[str]) -> str:
    if not itens:
        return ""
    if len(itens) == 1:
        return itens[0]
    return ", ".join(itens[:-1]) + " e " + itens[-1]


def itens_da_lista(memoria, nome: str) -> List[Tuple[int, str]]:
    """[(id do fato, item)] pela ordem em que entraram."""
    fatos = memoria.listar(categoria=categoria_da_lista(nome), limite=1000)
    return [(f.id, _item_do_fato(f.texto)[1] or f.texto) for f in reversed(fatos)]


def todas_as_listas(memoria) -> List[Tuple[str, int]]:
    """[(nome, nº de itens)] de todas as listas com alguma coisa."""
    contagem: dict = {}
    nomes: dict = {}
    for f in reversed(memoria.listar(limite=5000, incluir_listas=True)):
        if not (f.categoria or "").startswith(PREFIXO_LISTA):
            continue
        contagem[f.categoria] = contagem.get(f.categoria, 0) + 1
        nomes.setdefault(f.categoria, _item_do_fato(f.texto)[0] or f.categoria[len(PREFIXO_LISTA):])
    return [(nomes[c], n) for c, n in contagem.items()]


def _achar(existentes: List[Tuple[int, str]], item: str) -> Optional[int]:
    """O id do item na lista: igual, ou contido sem ambiguidade ("leite"
    tira "leite magro" se for o único leite da lista)."""
    alvo = _comparavel(item)
    if not alvo:
        return None
    for id_, texto in existentes:
        if _comparavel(texto) == alvo:
            return id_
    contem = [id_ for id_, texto in existentes
              if re.search(r"\b" + re.escape(alvo) + r"\b", _comparavel(texto))]
    return contem[0] if len(contem) == 1 else None


def executar(pedido: PedidoLista, memoria) -> str:
    """Faz o pedido e devolve a frase curta para dizer."""
    if memoria is None:
        return "Não consigo guardar listas agora: a memória não está disponível."
    nome = pedido.lista
    rotulo = f"lista de {nome}"

    if pedido.acao == "listas":
        listas = todas_as_listas(memoria)
        if not listas:
            return ("Você ainda não tem listas. Diga, por exemplo: adiciona leite à "
                    "lista de compras.")
        partes = [f"{n}, com {q} {'item' if q == 1 else 'itens'}" for n, q in listas]
        if len(listas) == 1:
            return f"Você tem uma lista: {partes[0]}."
        return f"Você tem {len(listas)} listas: {_juntar(partes)}."

    existentes = itens_da_lista(memoria, nome)

    if pedido.acao == "mostrar":
        if not existentes:
            return f"A {rotulo} está vazia."
        itens = [t for _, t in existentes]
        if len(itens) > MAX_ITENS_FALADOS:
            resto = len(itens) - MAX_ITENS_FALADOS
            return (f"Na {rotulo} há {len(itens)} itens: "
                    f"{', '.join(itens[:MAX_ITENS_FALADOS])} e mais {resto}.")
        return f"Na {rotulo}: {_juntar(itens)}."

    if pedido.acao == "limpar":
        if not existentes:
            return f"A {rotulo} já estava vazia."
        for id_, _ in existentes:
            memoria.esquecer(id_)
        n = len(existentes)
        return f"Limpei a {rotulo}: tirei {n} {'item' if n == 1 else 'itens'}."

    if pedido.acao == "feito":
        return _dar_por_feito(pedido, memoria, existentes)

    if pedido.acao == "tirar":
        tirados, faltam = [], []
        for item in pedido.itens:
            id_ = _achar(existentes, item)
            if id_ is None:
                faltam.append(item)
                continue
            memoria.esquecer(id_)
            tirados.append(next(t for i, t in existentes if i == id_))
            existentes = [(i, t) for i, t in existentes if i != id_]
        if not tirados:
            return f"Não encontrei {_juntar(faltam)} na {rotulo}."
        frase = f"Tirei {_juntar(tirados)} da {rotulo}"
        if faltam:
            frase += f"; {_juntar(faltam)} não {'estava' if len(faltam) == 1 else 'estavam'} lá"
        return frase + "."

    # adicionar
    novos, ja = [], []
    categoria = categoria_da_lista(nome)
    for item in pedido.itens:
        if _achar_igual(existentes, item):
            ja.append(item)
            continue
        fato = memoria.lembrar(_texto_do_fato(nome, item), categoria=categoria,
                               origem="lista")
        if fato is None:
            continue
        novos.append(item)
        existentes.append((fato.id, item))
    if not novos and ja:
        return (f"{_maiuscula(_juntar(ja))} já {'estava' if len(ja) == 1 else 'estavam'} "
                f"na {rotulo}.")
    if not novos:
        return "Não entendi o que pôr na lista."
    frase = f"Coloquei {_juntar(novos)} na {rotulo}"
    if ja:
        frase += f"; {_juntar(ja)} já {'estava' if len(ja) == 1 else 'estavam'} lá"
    return frase + "."


def _achar_igual(existentes: List[Tuple[int, str]], item: str) -> bool:
    """Para não duplicar só conta o IGUAL: "leite" não impede "leite de
    coco", ao contrário de tirar, que aceita o contido."""
    alvo = _comparavel(item)
    return any(_comparavel(t) == alvo for _, t in existentes)


def _maiuscula(t: str) -> str:
    return t[:1].upper() + t[1:] if t else t


def _dar_por_feito(pedido: PedidoLista, memoria,
                   existentes: List[Tuple[int, str]]) -> str:
    """Feito = sai da lista. Sem lista nomeada, procura nas tarefas e
    depois em todas as outras; nomeada, só nela."""
    feitos: List[Tuple[str, str]] = []       # (item, lista de onde saiu)
    faltam: List[str] = []
    outras = ([] if pedido.explicita else
              [n for n, _ in todas_as_listas(memoria) if n != pedido.lista])
    for item in pedido.itens:
        achou = False
        for nome in [pedido.lista] + outras:
            lista = existentes if nome == pedido.lista else itens_da_lista(memoria, nome)
            id_ = _achar(lista, item)
            if id_ is None:
                continue
            memoria.esquecer(id_)
            feitos.append((next(t for i, t in lista if i == id_), nome))
            if nome == pedido.lista:
                existentes = [(i, t) for i, t in existentes if i != id_]
            achou = True
            break
        if not achou:
            faltam.append(item)
    if not feitos:
        return f"Não encontrei {_juntar(faltam)} na lista de {pedido.lista}."
    nomes = {n for _, n in feitos}
    if len(nomes) == 1:
        frase = (f"Feito! Tirei {_juntar([i for i, _ in feitos])} da lista de "
                 f"{feitos[0][1]}")
    else:
        frase = "Feito! Tirei " + _juntar([f"{i} da lista de {n}" for i, n in feitos])
    if faltam:
        frase += f"; {_juntar(faltam)} não {'estava' if len(faltam) == 1 else 'estavam'} em nenhuma lista"
    return frase + "."
