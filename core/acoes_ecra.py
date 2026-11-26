# -*- coding: utf-8 -*-
"""Ações na janela da frente por voz: clicar, marcar, escolher, preencher —
e "onde está o botão X?", que só aponta.

    "clica em entrar"                     -> invoca o botão Entrar
    "carrega no botão exportar"           -> idem, preferindo botões
    "marca o filtro em stock" / "desmarca a newsletter"
    "escolhe envio expresso"              -> seleciona a opção (rádio, item, separador)
    "preenche o meu nome como Tiago"       -> escreve no campo Nome
    "escreve Tiago no campo nome"          -> idem
    "onde está o botão exportar?"         -> anel à volta dele (adapters/realce.py)
    "mostra-me onde clicar para exportar" -> idem

A DECISÃO É DETERMINÍSTICA, COMO O RESTO DO JARVIS

Nem o detetor nem a escolha do controlo passam pelo LLM: a frase é casada por
regex, o controlo pela correspondência difusa de adapters/uia.py. Um modelo a
"interpretar" que botão carregar é o caminho mais curto para carregar no
errado.

AS SALVAGUARDAS, POR ORDEM

  1. Pela Siri, longe do PC, não: quem age no ecrã tem de o estar a ver.
  2. Alvo dito na lista negra ("clica em comprar") -> recusa sem olhar o ecrã.
  3. Portão de segurança: agir exige o modo EDIÇÃO (`agir_no_ecra`); apontar
     é só leitura (`apontar_no_ecra`).
  4. Janela do próprio JARVIS ou pedido de credenciais -> recusa.
  5. O controlo ENCONTRADO na lista negra (o nome real, não o dito) -> recusa.
  6. Campo de palavra-passe/cartão -> não escreve.
  7. Vários parecidos -> PERGUNTA qual, nunca adivinha.
  8. A janela da frente mudou entre listar e agir -> não age.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

from adapters import uia as U

PRAZO_PERGUNTA_S = 60           # "qual deles?" sem resposta é esquecido

# --------------------------------------------------------------- detetores
_CORTESIA = r"(?:(?:por\s+favor|podes|pode|consegues|consegue)[,\s]+)?"
_FIM = r"\s*(?:,?\s*por\s+favor)?\s*[.!?]*\s*$"
# "o botão", "a opção", "a caixa"... — dito antes do nome do controlo.
_PALAVRA_TIPO = (r"(?:bot[ãa]o|link|liga[çc][ãa]o|separador|aba|guia|menu|[íi]cone"
                 r"|op[çc][ãa]o|item|caixa(?:\s+de\s+sele[çc][ãa]o)?|checkbox|filtro"
                 r"|campo|caixa\s+de\s+texto)")
_TIPO_DITO = {
    "bot": {U.BOTAO, U.BOTAO_DIVIDIDO}, "link": {U.LIGACAO}, "liga": {U.LIGACAO},
    "separ": {U.SEPARADOR}, "aba": {U.SEPARADOR}, "guia": {U.SEPARADOR},
    "menu": {U.ITEM_MENU}, "op": {U.OPCAO}, "caixa": {U.CAIXA}, "checkbox": {U.CAIXA},
    "filtro": {U.CAIXA}, "campo": {U.CAMPO}, "item": {U.ITEM_LISTA},
}

PADRAO_CLICAR = re.compile(
    r"^\s*" + _CORTESIA +
    r"(?:(?:cli(?:c|qu)\w*|carreg[ae]r?|pression[ae]r?|prim[ae]|apert[ae]r?)"
    r"\s+(?:em|no|na|nos|nas|sobre\s+(?:o|a))\s+"
    # "toca no Spotify" é música; só "toca no BOTÃO X" é clique.
    r"|toc[ae]r?\s+(?:em|no|na)\s+(?=(?:o\s+|a\s+)?" + _PALAVRA_TIPO + r")"
    r"|(?:clic[ae]r?|clique)\s+(?=\S)"
    r"|(?:apert[ae]r?|pression[ae]r?|carreg[ae]r?)\s+(?:o|a)\s+(?=" + _PALAVRA_TIPO + r"))"
    r"(?:(?:o|a)\s+)?(?P<tipo>" + _PALAVRA_TIPO + r")?\s*(?:d[eoa]\s+)?"
    r"(?P<alvo>.+?)" + _FIM, re.IGNORECASE)

PADRAO_MARCAR = re.compile(
    r"^\s*" + _CORTESIA +
    r"(?P<verbo>desmarc\w*|desassinal\w*|desativ[ae]r?\s+(?:a\s+)?(?:caixa|op[çc][ãa]o|checkbox)"
    r"|tir[ae]r?\s+o\s+visto\s+(?:de|d[oa]|em)|marc[ae]r?|assinal[ae]r?|tic[ae]r?)"
    r"\s+(?:(?:o|a)\s+)?(?:(?P<tipo>caixa(?:\s+de\s+sele[çc][ãa]o)?|checkbox|op[çc][ãa]o|filtro)\s+)?"
    r"(?:d[eoa]\s+|em\s+)?(?P<alvo>.+?)" + _FIM, re.IGNORECASE)
# "marca uma reunião para amanhã às 15" é agenda, não um visto numa caixa.
_AGENDA = re.compile(
    r"\b(?:reuni[ãa]o|consulta|encontro|hora|hor[áa]rio|dia|amanh[ãa]|hoje|"
    r"semana|[àa]s\s+\d|\d+\s*h\b|jantar|almo[çc]o|mesa|corte|exame)\b"
    # "marca o leite como comprado" é das listas (core/listas.py), não um visto.
    r"|\bcomo\s+(?:feit[oa]s?|comprad[oa]s?|conclu[íi]d[oa]s?|tratad[oa]s?|pag[oa]s?)\b",
    re.IGNORECASE)

PADRAO_ESCOLHER = re.compile(
    r"^\s*" + _CORTESIA +
    r"(?:escolh\w*|selecion\w*|opt[ae]r?\s+por|opto\s+por)\s+"
    r"(?:(?:o|a)\s+)?(?:(?P<tipo>op[çc][ãa]o|item|separador|aba|guia)\s+)?"
    r"(?:d[eoa]\s+)?(?P<alvo>.+?)" + _FIM, re.IGNORECASE)
# "escolhe um filme para eu ver" é conversa; "seleciona tudo" é Ctrl+A.
_NAO_E_CONTROLO = re.compile(
    r"^(?:um|uma|uns|umas|algo|alguma|algum|qualquer|tudo|todo|toda|por\s+mim|tu|voc[êe]"
    r"|isto|isso|o\s+texto|a\s+frase|o\s+melhor|a\s+melhor)\b", re.IGNORECASE)

_CAMPO = r"(?:campo|caixa(?:\s+de\s+texto)?)"
# "preenche o campo nome com Tiago", "preenche o meu nome como Tiago"
PADRAO_PREENCHER = re.compile(
    r"^\s*" + _CORTESIA + r"(?:preench\w*)\s+(?:(?:o|a)\s+)?(?:" + _CAMPO + r"\s+)?"
    r"(?:d[eoa]\s+)?(?:(?:o\s+)?meu\s+|(?:a\s+)?minha\s+)?(?P<campo>.+?)\s+"
    r"(?:com|como|:)\s+(?:o\s+valor\s+)?(?P<valor>.+?)" + _FIM, re.IGNORECASE)
# "escreve Tiago no campo nome", "põe 4000 no campo código postal"
PADRAO_ESCREVER = re.compile(
    r"^\s*" + _CORTESIA +
    r"(?:escrev\w*|digit\w*|p[õo]e|p[ôo]r|coloc[ae]r?|met[ae]r?|insir[ae]|inserir)\s+"
    r"(?P<valor>.+?)\s+(?:no|na|em)\s+(?:o\s+|a\s+)?" + _CAMPO + r"\s+"
    r"(?:d[eoa]\s+)?(?P<campo>.+?)" + _FIM, re.IGNORECASE)

PADRAO_MOSTRAR = re.compile(
    r"^\s*" + _CORTESIA + r"(?:"
    # "onde está o botão exportar?", "onde fica a opção de imprimir?"
    r"onde\s+(?:[ée]\s+que\s+)?(?:est[áa]|t[áa]|fica)\s+(?:o|a)\s+(?P<tipo>" + _PALAVRA_TIPO + r")\s+"
    r"(?:d[eoa]\s+|para\s+|pra\s+)?(?P<alvo>.+?)"
    # "onde é que eu clico para exportar?", "onde carrego para entrar?"
    r"|onde\s+(?:[ée]\s+que\s+)?(?:eu\s+)?(?:clico|carrego|toco|aperto)\s+(?:para|pra)\s+(?P<alvo2>.+?)"
    # "mostra-me onde clicar para exportar", "mostra onde está o botão X"
    r"|mostr\w*(?:-me)?\s+(?:me\s+)?onde\s+(?:(?:[ée]\s+que\s+)?(?:clicar|carregar|clico|carrego)"
    r"\s+(?:para|pra|em|no|na)\s+|(?:est[áa]|fica)\s+(?:o|a)\s+(?:" + _PALAVRA_TIPO + r"\s+)?"
    r"(?:d[eoa]\s+)?)(?P<alvo3>.+?)"
    # "aponta para o botão exportar"
    r"|apont\w*(?:-me)?\s+(?:para\s+)?(?:o|a)\s+(?:" + _PALAVRA_TIPO + r"\s+)(?:d[eoa]\s+)?(?P<alvo4>.+?)"
    r")" + _FIM, re.IGNORECASE)
# "para fazer login" -> "login": o verbo genérico não é nome de controlo.
_VERBO_GENERICO = re.compile(r"^(?:fazer|ir\s+(?:para|a|ao)|abrir\s+o|abrir\s+a)\s+", re.IGNORECASE)


@dataclass
class Pedido:
    acao: str                    # clicar | marcar | desmarcar | escolher | escrever | mostrar
    alvo: str
    valor: str = ""
    tipos_ditos: frozenset = frozenset()


def _tipos_ditos(palavra: Optional[str]) -> frozenset:
    p = (palavra or "").lower()
    for chave, tipos in _TIPO_DITO.items():
        if p.startswith(chave):
            return frozenset(tipos)
    return frozenset()


def _limpo(alvo: str) -> str:
    return re.sub(r"^[\s\"'“«]+|[\s\"'”».,!?]+$", "", alvo or "").strip()


def detectar(texto: str) -> Optional[Pedido]:
    """O pedido de ação no ecrã, ou None. Mais específico primeiro."""
    t = (texto or "").strip()
    if not t:
        return None
    m = PADRAO_MOSTRAR.match(t)
    if m:
        alvo = next(g for g in (m.group("alvo"), m.group("alvo2"), m.group("alvo3"),
                                m.group("alvo4")) if g)
        alvo = _VERBO_GENERICO.sub("", _limpo(alvo))
        return Pedido("mostrar", alvo, tipos_ditos=_tipos_ditos(m.group("tipo"))) if alvo else None
    m = PADRAO_ESCREVER.match(t)
    if m:
        return Pedido("escrever", _limpo(m.group("campo")), _limpo(m.group("valor")),
                      frozenset({U.CAMPO}))
    m = PADRAO_PREENCHER.match(t)
    if m:
        return Pedido("escrever", _limpo(m.group("campo")), _limpo(m.group("valor")),
                      frozenset({U.CAMPO}))
    m = PADRAO_MARCAR.match(t)
    if m and not _AGENDA.search(m.group("alvo")):
        verbo = m.group("verbo").lower()
        acao = "desmarcar" if verbo.startswith(("desm", "desa", "desat", "tir")) else "marcar"
        alvo = _limpo(m.group("alvo"))
        return Pedido(acao, alvo, tipos_ditos=frozenset({U.CAIXA})) if alvo else None
    m = PADRAO_ESCOLHER.match(t)
    if m and not _NAO_E_CONTROLO.match(m.group("alvo").strip()):
        alvo = _limpo(m.group("alvo"))
        return Pedido("escolher", alvo, tipos_ditos=_tipos_ditos(m.group("tipo"))) if alvo else None
    m = PADRAO_CLICAR.match(t)
    if m:
        alvo = _limpo(m.group("alvo"))
        return Pedido("clicar", alvo, tipos_ditos=_tipos_ditos(m.group("tipo"))) if alvo else None
    return None


# ------------------------------------------------------------- execução
TIPOS_DA_ACAO = {
    "clicar": U.TIPOS_CLICAR, "marcar": U.TIPOS_ALTERNAR, "desmarcar": U.TIPOS_ALTERNAR,
    "escolher": U.TIPOS_SELECIONAR, "escrever": U.TIPOS_ESCREVER, "mostrar": U.TIPOS_MOSTRAR,
}
_ORDINAIS = {"primeiro": 0, "primeira": 0, "1": 0, "um": 0, "segundo": 1, "segunda": 1,
             "2": 1, "dois": 1, "terceiro": 2, "terceira": 2, "3": 2, "tres": 2,
             "quarto": 3, "quarta": 3, "4": 3, "quinto": 4, "quinta": 4, "5": 4,
             "ultimo": -1, "ultima": -1}
_CANCELAR = re.compile(r"^\s*(?:n[ãa]o|nenhum\w*|cancel\w*|esquece|deixa)\b", re.IGNORECASE)


@dataclass
class _Pergunta:
    pedido: Pedido
    hwnd: int
    candidatos: List[Tuple[str, int, Tuple[int, int, int, int]]]
    em: float = field(default_factory=time.time)


class AcoesEcra:
    """Liga detetor, segurança, UIA e realce. Uma instância por assistente."""

    def __init__(self, seguranca=None, leitor=None,
                 realcar: Optional[Callable[[Tuple[int, int, int, int]], bool]] = None):
        self.seguranca = seguranca
        if leitor is None:
            # Windows: UI Automation; Linux: AT-SPI (adapters/atspi.py, 25/11).
            from adapters.atspi import leitor_padrao

            leitor = leitor_padrao()
        self.leitor = leitor
        if realcar is None:
            from adapters import realce

            realcar = realce.mostrar
        self.realcar = realcar
        self.pergunta: Optional[_Pergunta] = None

    # ------------------------------------------------------------ estado
    @property
    def aguardando(self) -> bool:
        if self.pergunta is None:
            return False
        if time.time() - self.pergunta.em > PRAZO_PERGUNTA_S:
            self.pergunta = None
            return False
        return True

    # ------------------------------------------------------------ entrada
    def tratar(self, ordem: str, pelo_pc: bool = True) -> Optional[str]:
        """Resposta falada se a fala é uma ação no ecrã; None se não é."""
        if self.aguardando:
            resposta = self.responder(ordem)
            if resposta is not None:
                return resposta
        pedido = detectar(ordem)
        if pedido is None:
            return None
        return self.executar(pedido, pelo_pc=pelo_pc)

    def responder(self, ordem: str) -> Optional[str]:
        """A resposta a "qual deles?". None = não era resposta; a pergunta cai."""
        p = self.pergunta
        if p is None:
            return None
        if _CANCELAR.match(ordem or ""):
            self.pergunta = None
            return "Está bem, não fiz nada."
        escolhido = self._escolha_da_resposta(ordem, p)
        if escolhido is None:
            # Mudou de assunto: esquece-se a pergunta e a fala segue o caminho
            # normal — prender a conversa à espera seria pior que perguntar de novo.
            self.pergunta = None
            return None
        self.pergunta = None
        janela = self.leitor.janela_da_frente()
        if janela is None or janela.hwnd != p.hwnd:
            return "A janela da frente mudou; não fiz nada. Peça outra vez."
        try:
            controlos = self.leitor.listar(janela.hwnd)
        except Exception as exc:
            return f"Não consegui ler a janela: {exc}."
        alvo = _reencontrar(controlos, escolhido)
        if alvo is None:
            return "Esse controlo já não está na janela; não fiz nada."
        return self._agir(p.pedido, alvo)

    @staticmethod
    def _escolha_da_resposta(ordem: str, p: _Pergunta):
        n = U.normalizar(ordem)
        n = re.sub(r"^(?:o|a|e|no|na|em|clica\s+(?:no|na|em))\s+", "", n)
        for palavra in n.split()[:2]:
            if palavra in _ORDINAIS:
                i = _ORDINAIS[palavra]
                if -len(p.candidatos) <= i < len(p.candidatos):
                    return p.candidatos[i]
        notas = [(U.pontuar(n, nome), (nome, tipo, ret)) for nome, tipo, ret in p.candidatos]
        notas.sort(key=lambda x: -x[0])
        if notas and notas[0][0] >= U.LIMIAR and (
                len(notas) == 1 or notas[0][0] - notas[1][0] >= 0.02):
            return notas[0][1]
        return None

    # ------------------------------------------------------------ execução
    def executar(self, pedido: Pedido, pelo_pc: bool = True) -> str:
        mostrar = pedido.acao == "mostrar"
        if not pelo_pc:
            return ("Isso é para fazer ao pé do PC: para agir no ecrã preciso que "
                    "esteja a ver o que eu faço.")
        palavra = U.proibido(pedido.alvo)
        if palavra and not mostrar:
            return _recusa_proibida(pedido.alvo)
        if self.seguranca is not None:
            pode, motivo = self.seguranca.permite("apontar_no_ecra" if mostrar else "agir_no_ecra")
            if not pode:
                return motivo[:1].upper() + motivo[1:] + ("" if motivo.endswith(".") else ".")
        ok, motivo = self.leitor.disponivel()
        if not ok:
            return f"Não consigo ver os controlos das janelas: {motivo}."
        janela = self.leitor.janela_da_frente()
        recusa = U.janela_proibida(janela)
        if recusa:
            return f"Não faço isso: {recusa}."
        try:
            controlos = self.leitor.listar(janela.hwnd)
        except Exception as exc:
            return f"Não consegui ler a janela: {exc}."
        candidatos = U.procurar(controlos, pedido.alvo, TIPOS_DA_ACAO[pedido.acao],
                                pedido.tipos_ditos)
        if not candidatos and pedido.acao in ("marcar", "desmarcar"):
            # Um "filtro" pode ser um item de lista selecionável, não uma caixa.
            candidatos = U.procurar(controlos, pedido.alvo, U.TIPOS_SELECIONAR)
        escolhido, empatados = U.escolher(candidatos)
        if escolhido is None and not empatados:
            return f"Não encontrei {pedido.alvo} nesta janela."
        if escolhido is None:
            if mostrar:
                # Apontar não tem risco: realçam-se todos os parecidos.
                for c in empatados:
                    self.realcar(c.retangulo)
                return f"Há {len(empatados)} parecidos: {_lista(empatados)}. Marquei todos."
            self.pergunta = _Pergunta(pedido, janela.hwnd, [c.chave for c in empatados])
            return f"Há {len(empatados)} parecidos: {_lista(empatados)}. Qual deles?"
        if mostrar:
            if not self.realcar(escolhido.retangulo):
                return f"Encontrei {escolhido.nome}, mas não consegui desenhar o realce."
            return f"Está aqui: {escolhido.tipo_falado} {escolhido.nome}."
        # A janela pode ter mudado enquanto se listava (um popup, um alt-tab).
        agora = self.leitor.janela_da_frente()
        if agora is None or agora.hwnd != janela.hwnd:
            return "A janela da frente mudou enquanto eu procurava; não fiz nada."
        return self._agir(pedido, escolhido)

    def _agir(self, pedido: Pedido, c: U.Controlo) -> str:
        palavra = U.proibido(c.nome)
        if palavra:
            return _recusa_proibida(c.nome)
        if not c.ativado:
            return f"O {c.tipo_falado} {c.nome} está desativado."
        try:
            if pedido.acao == "clicar":
                self.leitor.invocar(c)
                return f"Cliquei em {c.nome}."
            if pedido.acao in ("marcar", "desmarcar"):
                quer = pedido.acao == "marcar"
                if "alternar" not in c.padroes:
                    if not quer:
                        return f"Não consigo desmarcar {c.nome}: não é uma caixa de seleção."
                    self.leitor.selecionar(c)
                    return f"Escolhi {c.nome}."
                if c.marcado is quer:
                    return f"{c.nome} já estava {'marcado' if quer else 'desmarcado'}."
                self.leitor.alternar(c)
                return f"{'Marquei' if quer else 'Desmarquei'} {c.nome}."
            if pedido.acao == "escolher":
                if "selecionar" in c.padroes:
                    self.leitor.selecionar(c)
                elif "alternar" in c.padroes:
                    if c.marcado:
                        return f"{c.nome} já estava escolhido."
                    self.leitor.alternar(c)
                else:
                    self.leitor.invocar(c)
                return f"Escolhi {c.nome}."
            if pedido.acao == "escrever":
                if U.campo_sensivel(c):
                    return ("Não escrevo em campos de palavra-passe nem de pagamento; "
                            "esse escreva-o você.")
                if "valor" not in c.padroes or c.so_leitura:
                    return f"O campo {c.nome} não aceita texto."
                self.leitor.escrever(c, pedido.valor)
                return f"Escrevi {pedido.valor} no campo {c.nome}."
        except PermissionError:
            if U.campo_sensivel(c):
                return "Não escrevo em campos de palavra-passe nem de pagamento."
            return _recusa_proibida(c.nome)
        except Exception as exc:
            return f"Não consegui: {exc}."
        return "Não sei fazer isso nesse controlo."


def _recusa_proibida(nome: str) -> str:
    return (f"Não carrego em {nome}: comprar, pagar, enviar e apagar são "
            f"ações que faz você, nunca eu.")


def _lista(controlos: Sequence[U.Controlo]) -> str:
    nomes = [f"{i + 1}, {c.nome}" for i, c in enumerate(controlos)]
    return "; ".join(nomes)


def _reencontrar(controlos: Sequence[U.Controlo], chave) -> Optional[U.Controlo]:
    """O mesmo controlo numa listagem nova: nome e tipo iguais, o mais perto."""
    nome, tipo, (x, y, _w, _h) = chave
    iguais = [c for c in controlos if c.nome == nome and c.tipo == tipo]
    if not iguais:
        return None
    return min(iguais, key=lambda c: abs(c.retangulo[0] - x) + abs(c.retangulo[1] - y))


def pedido_do_pc(texto: str) -> Optional[str]:
    """Para a VPS (tools.pedido_do_pc): é ação no ecrã do PC?"""
    return "mexer nas janelas do PC" if detectar(texto) is not None else None
