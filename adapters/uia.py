# -*- coding: utf-8 -*-
"""Controlos da janela da frente por Windows UI Automation (UIA).

"Clica em entrar", "marca em stock", "escolhe envio expresso", "preenche o
nome com Tiago" — e "onde está o botão exportar?". Tudo pela árvore de
acessibilidade do Windows, que é a mesma que os leitores de ecrã usam.

POR QUE UIA E NÃO OCR + RATO

O OCR (adapters/tela.py) diz ONDE há texto, mas não o que aquilo é: "Entrar"
pode ser um botão, um título ou uma frase. A UIA diz que é um BOTÃO, se está
ativado, e oferece a ação certa (Invoke, Toggle, Select, SetValue) — sem mexer
no cursor, sem depender da escala do ecrã e sem roubar o foco. Um clique
sintético no sítio errado é o tipo de erro que um assistente de voz não pode
cometer; a ação da UIA ou acerta no controlo ou falha.

POR QUE comtypes E NÃO O PACOTE `uiautomation`

O `uiautomation` traz DLLs nativas não assinadas (para capturas), e o Smart
App Control desta máquina já bloqueou DLLs assim (ver o pyarrow em
requirements.txt). O `comtypes` é Python puro e fala diretamente com o
UIAutomationCore.dll do próprio Windows.

O QUE ESTE MÓDULO NUNCA FAZ — e a recusa é aqui, não no detetor de frases:

  - carregar em comprar/pagar/enviar/apagar/encomendar e afins (LISTA_NEGRA).
    Confere o nome DO CONTROLO, não só o que foi dito: "clica no botão verde"
    que por acaso é "Finalizar compra" também é recusado;
  - escrever em campos de palavra-passe, ou de cartão/CVV/IBAN;
  - agir nas janelas do próprio JARVIS (o painel no Chrome, o overlay) nem
    em pedidos de credenciais do Windows.
"""
from __future__ import annotations

import ctypes
import difflib
import os
import re
import sys
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Optional, Sequence, Tuple

EH_WINDOWS = sys.platform == "win32"

# ----------------------------------------------------------- tipos de controlo
# Os ids são os do UIAutomationClient.h. Só os que fazem sentido falar: um
# "painel" ou um "grupo" não é coisa em que se clique por nome.
BOTAO, CAIXA, COMBO, CAMPO, LIGACAO = 50000, 50002, 50003, 50004, 50005
ITEM_LISTA, ITEM_MENU, OPCAO, SEPARADOR, TEXTO = 50007, 50011, 50013, 50019, 50020
ITEM_ARVORE, BOTAO_DIVIDIDO, ITEM_DADOS = 50024, 50031, 50029

NOME_DO_TIPO = {
    BOTAO: "botão", CAIXA: "caixa de seleção", COMBO: "lista", CAMPO: "campo",
    LIGACAO: "ligação", ITEM_LISTA: "item", ITEM_MENU: "menu", OPCAO: "opção",
    SEPARADOR: "separador", TEXTO: "texto", ITEM_ARVORE: "item",
    BOTAO_DIVIDIDO: "botão", ITEM_DADOS: "item",
}

# Que tipos servem a cada ação. "escolhe" aceita caixa de seleção porque um
# filtro de loja ("escolhe em stock") é muitas vezes uma checkbox.
TIPOS_CLICAR = {BOTAO, LIGACAO, ITEM_MENU, SEPARADOR, ITEM_LISTA, BOTAO_DIVIDIDO,
                CAIXA, OPCAO, ITEM_ARVORE, ITEM_DADOS, COMBO}
TIPOS_ALTERNAR = {CAIXA, BOTAO}          # botão-interruptor também tem Toggle
TIPOS_SELECIONAR = {OPCAO, ITEM_LISTA, SEPARADOR, ITEM_MENU, ITEM_ARVORE,
                    ITEM_DADOS, CAIXA}
TIPOS_ESCREVER = {CAMPO, COMBO}
TIPOS_MOSTRAR = set(NOME_DO_TIPO)

# Propriedades lidas de uma vez (cache): pedir uma a uma, numa página do
# Chrome com milhares de elementos, são milhares de chamadas entre processos.
P_RETANGULO, P_TIPO, P_NOME, P_ATIVADO = 30001, 30003, 30005, 30010
P_PID, P_CLASSE, P_AJUDA, P_FORA, P_SENHA = 30002, 30012, 30013, 30022, 30019
P_TEM_INVOKE, P_TEM_SELECAO, P_TEM_TOGGLE = 30031, 30036, 30041
P_TEM_VALOR, P_TEM_EXPANDIR = 30043, 30028
P_ESTADO_TOGGLE, P_SO_LEITURA, P_SELECIONADO = 30086, 30046, 30079

PADRAO_INVOKE, PADRAO_SELECAO, PADRAO_VALOR = 10000, 10010, 10002
PADRAO_TOGGLE, PADRAO_EXPANDIR, PADRAO_LEGADO = 10015, 10005, 10018

TREE_SCOPE_DESCENDENTES = 4
MAX_ELEMENTOS = 4000          # uma página enorme não pode prender o turno
MAX_NOME = 120                # nomes de ligação podem ser parágrafos inteiros


@dataclass
class Controlo:
    """Um controlo da janela, já traduzido para o que se fala."""
    nome: str
    tipo: int
    retangulo: Tuple[int, int, int, int]       # x, y, largura, altura
    ativado: bool = True
    senha: bool = False
    padroes: frozenset = frozenset()           # invocar, alternar, selecionar, valor, expandir
    marcado: Optional[bool] = None             # estado da caixa de seleção
    so_leitura: bool = False
    _elemento: Any = field(default=None, repr=False, compare=False)

    @property
    def tipo_falado(self) -> str:
        return NOME_DO_TIPO.get(self.tipo, "controlo")

    @property
    def chave(self) -> Tuple[str, int, Tuple[int, int, int, int]]:
        """Identidade estável entre duas listagens (o ponteiro COM não é)."""
        return (self.nome, self.tipo, self.retangulo)


@dataclass
class JanelaFrente:
    hwnd: int
    titulo: str
    classe: str = ""
    pid: int = 0


# ------------------------------------------------------------- normalização
_ARTIGOS = {"o", "a", "os", "as", "um", "uma", "de", "do", "da", "dos", "das",
            "the", "of", "to", "em", "no", "na", "nos", "nas", "para", "pra", "e"}


def normalizar(texto: str) -> str:
    """Minúsculas, sem acentos, sem pontuação. "Configurações…" == "configuracoes"."""
    t = unicodedata.normalize("NFKD", texto or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _palavras(texto: str) -> List[str]:
    return [p for p in normalizar(texto).split() if p not in _ARTIGOS]


# ------------------------------------------------------------- lista negra
# Nunca se carrega nisto, nem que o pedido seja explícito: são ações que
# gastam dinheiro, mandam algo a alguém ou destroem dados — irreversíveis.
# Palavras INTEIRAS (normalizadas): "enviar" está, "envio" não — "escolhe
# envio expresso" é escolher a entrega, não mandar nada.
PALAVRAS_PROIBIDAS = {
    # comprar e pagar
    "comprar", "compre", "compra", "buy", "purchase", "pagar", "pague", "pay",
    "checkout", "encomendar", "encomende", "doar", "donate", "subscrever",
    "subscribe",
    # enviar e publicar
    "enviar", "envia", "envie", "send", "publicar", "publique", "publish",
    "postar", "submeter", "submit",
    # apagar
    "apagar", "apague", "apaga", "eliminar", "elimine", "elimina", "excluir",
    "exclua", "exclui", "delete", "remover", "remova", "remove", "unsubscribe",
    "desinstalar", "uninstall", "formatar",
}
# Expressões de várias palavras (normalizadas, procuradas como trecho).
FRASES_PROIBIDAS = (
    "finalizar compra", "concluir compra", "confirmar compra",
    "confirmar pagamento", "efetuar pagamento", "fazer pagamento",
    "place order", "order now", "check out", "fazer pedido", "finalizar pedido",
    "confirmar pedido", "fazer encomenda", "finalizar encomenda",
    "confirmar encomenda", "transferir dinheiro", "transfer money",
    "send money", "enviar dinheiro", "cancelar subscricao", "cancelar assinatura",
    "anular subscricao", "esvaziar lixo", "esvaziar reciclagem", "empty trash",
    "empty recycle", "factory reset", "repor definicoes de fabrica",
    "pay now", "buy now", "pagar agora", "comprar agora",
)


def proibido(nome: str) -> Optional[str]:
    """A palavra que torna o controlo intocável, ou None se é seguro."""
    n = normalizar(nome)
    if not n:
        return None
    for frase in FRASES_PROIBIDAS:
        if re.search(rf"\b{re.escape(frase)}\b", n):
            return frase
    for palavra in n.split():
        if palavra in PALAVRAS_PROIBIDAS:
            return palavra
    return None


# Campos onde não se escreve por voz: o que se diz ao microfone fica na
# transcrição, no histórico e às vezes na ponte para a VPS.
_CAMPO_SENSIVEL = re.compile(
    r"\b(?:password|passwd|palavra passe|senha|passcode|pin|cvv|cvc|"
    r"codigo de seguranca|security code|numero do cartao|card number|"
    r"cartao de credito|credit card|iban|nib)\b")


def campo_sensivel(controlo: Controlo) -> bool:
    return controlo.senha or bool(_CAMPO_SENSIVEL.search(normalizar(controlo.nome)))


# A janela do próprio JARVIS: o painel (título "J.A.R.V.I.S" no Chrome) e a
# página do iPhone. "jarvis" sozinho NÃO basta: "assistant.py - jarvis -
# Visual Studio Code" é o editor do dono, não o JARVIS.
_TITULO_JARVIS = re.compile(r"J\.A\.R\.V\.I\.S|JARVIS no iPhone")
# Pedidos de credenciais do Windows: nunca se toca neles por voz.
_CLASSES_CREDENCIAIS = {"Credential Dialog Xaml Host"}
_TITULO_CREDENCIAIS = re.compile(
    r"seguran[çc]a do windows|windows security|credenciais|credentials|"
    r"palavra-passe|password|senha", re.IGNORECASE)


def janela_do_jarvis(janela) -> bool:
    """O painel, a página do iPhone ou qualquer janela deste processo."""
    pid = getattr(janela, "pid", 0)
    return bool(pid and pid == os.getpid()) or bool(
        _TITULO_JARVIS.search(getattr(janela, "titulo", "") or ""))


def janela_proibida(janela: JanelaFrente) -> Optional[str]:
    """Porque é que não se age nesta janela (frase falada), ou None."""
    if janela is None or not janela.hwnd:
        return "não há nenhuma janela à frente"
    if janela_do_jarvis(janela):
        return "essa janela é do próprio JARVIS; ponha à frente a janela onde quer que eu clique"
    if janela.classe in _CLASSES_CREDENCIAIS or _TITULO_CREDENCIAIS.search(janela.titulo or ""):
        return "é um pedido de palavra-passe, e nesses não toco"
    return None


# ------------------------------------------------- correspondência difusa
# Português e inglês: o mesmo site aparece numa ou noutra língua, e quem fala
# diz "entrar" a um botão "Sign in". Grupos de equivalentes, normalizados.
GRUPOS_SINONIMOS: Tuple[frozenset, ...] = tuple(frozenset(g) for g in (
    {"entrar", "iniciar sessao", "sign in", "log in", "login", "signin", "fazer login"},
    {"sair", "terminar sessao", "sign out", "log out", "logout"},
    {"exportar", "export"}, {"importar", "import"},
    {"guardar", "salvar", "save"}, {"cancelar", "cancel"},
    {"seguinte", "proximo", "avancar", "next"}, {"continuar", "continue"},
    {"voltar", "anterior", "back", "previous"},
    {"procurar", "pesquisar", "buscar", "search", "find"},
    {"abrir", "open"}, {"fechar", "close"},
    {"definicoes", "configuracoes", "settings", "preferencias", "preferences"},
    {"opcoes", "options"},
    {"partilhar", "compartilhar", "share"}, {"copiar", "copy"}, {"colar", "paste"},
    {"imprimir", "print"}, {"aceitar", "accept"}, {"concordo", "agree", "i agree"},
    {"ajuda", "help"}, {"filtro", "filtros", "filter", "filters"},
    {"em stock", "em estoque", "disponivel", "in stock", "available"},
    {"envio expresso", "entrega expressa", "express shipping", "express delivery"},
    {"nome", "name", "first name", "primeiro nome"},
    {"apelido", "sobrenome", "last name", "surname"},
    {"email", "e mail", "correio eletronico"},
    {"telefone", "telemovel", "celular", "phone", "mobile"},
    {"morada", "endereco", "address"}, {"cidade", "city"},
    {"codigo postal", "cep", "zip", "postal code", "zip code"},
    {"pais", "country"}, {"mensagem", "message"}, {"assunto", "subject"},
    {"sim", "yes"}, {"nao", "no"}, {"aplicar", "apply"},
    {"atualizar", "refresh", "reload", "recarregar"},
    {"inicio", "home", "pagina inicial"}, {"perfil", "profile"}, {"conta", "account"},
    {"carrinho", "cart", "cesto", "basket"}, {"adicionar", "add"},
    {"editar", "edit"}, {"novo", "nova", "new"}, {"ficheiro", "arquivo", "file"},
    {"transferir", "download", "baixar"}, {"carregar", "upload"},
    {"comentarios", "comments"}, {"seguir", "follow"}, {"gostar", "like"},
    {"menu", "mais opcoes", "more options"},
))

LIMIAR = 0.72          # abaixo disto não é o mesmo nome, é parecido por acaso
EMPATE = 0.06          # dois candidatos a menos disto: pergunta-se qual


def variantes(pedido: str) -> List[str]:
    """O pedido e as traduções dele, todas normalizadas."""
    base = normalizar(pedido)
    if not base:
        return []
    saida = [base]
    for grupo in GRUPOS_SINONIMOS:
        for termo in grupo:
            if re.search(rf"\b{re.escape(termo)}\b", base):
                for outro in grupo - {termo}:
                    nova = re.sub(rf"\b{re.escape(termo)}\b", outro, base)
                    if nova not in saida:
                        saida.append(nova)
                break
    return saida


def _semelhanca(pedido: str, nome: str) -> float:
    """0..1 entre dois textos JÁ normalizados."""
    if not pedido or not nome:
        return 0.0
    if pedido == nome:
        return 1.0
    pp = [p for p in pedido.split() if p not in _ARTIGOS] or pedido.split()
    pn = [p for p in nome.split() if p not in _ARTIGOS] or nome.split()
    if pp == pn:
        return 0.98
    # Todas as palavras ditas estão no nome: "exportar" -> "Exportar PDF".
    # Quanto mais palavras sobram no nome, menor a nota — assim "Entrar"
    # ganha a "Entrar com Google" quando se diz só "entrar".
    if set(pp) <= set(pn):
        return 0.75 + 0.2 * len(set(pp)) / max(len(set(pn)), 1)
    # Erros do Whisper ("exporta", "configuraçoes"): palavra a palavra.
    notas = []
    for p in pp:
        notas.append(max(difflib.SequenceMatcher(None, p, n).ratio() for n in pn))
    por_palavra = sum(notas) / len(notas) * min(1.0, len(pp) / max(len(pn), 1)) ** 0.25
    inteiro = difflib.SequenceMatcher(None, pedido, nome).ratio()
    return max(inteiro, 0.92 * por_palavra)


def pontuar(pedido: str, nome: str) -> float:
    n = normalizar(nome[:MAX_NOME])
    return max((_semelhanca(v, n) for v in variantes(pedido)), default=0.0)


def procurar(controlos: Iterable[Controlo], pedido: str,
             tipos: Optional[Iterable[int]] = None,
             tipo_preferido: Optional[Iterable[int]] = None
             ) -> List[Tuple[float, Controlo]]:
    """Candidatos acima do limiar, do melhor para o pior, sem repetidos.

    `tipo_preferido`: o que a pessoa disse ("o BOTÃO exportar") desempata a
    favor desse tipo sem excluir os outros.
    """
    tipos = set(tipos) if tipos is not None else None
    preferidos = set(tipo_preferido or ())
    vistos, saida = set(), []
    for c in controlos:
        if tipos is not None and c.tipo not in tipos:
            continue
        if not (c.nome or "").strip() or c.chave in vistos:
            continue
        nota = pontuar(pedido, c.nome)
        if nota < LIMIAR:
            continue
        if c.tipo in preferidos:
            nota += 0.03
        vistos.add(c.chave)
        saida.append((round(nota, 4), c))
    saida.sort(key=lambda par: (-par[0], par[1].retangulo[1], par[1].retangulo[0]))
    return saida


def escolher(candidatos: Sequence[Tuple[float, Controlo]]
             ) -> Tuple[Optional[Controlo], List[Controlo]]:
    """(o controlo, []) quando há um claro vencedor; (None, empatados) se não."""
    if not candidatos:
        return None, []
    melhor = candidatos[0][0]
    empatados = [c for nota, c in candidatos if melhor - nota < EMPATE]
    if len(empatados) == 1:
        return empatados[0], []
    return None, empatados[:5]


# ---------------------------------------------------------- leitor real (COM)
class UIAIndisponivel(RuntimeError):
    """A UIA não está disponível nesta máquina (sem comtypes, sem Windows)."""


_local = threading.local()


def _modulo_uia():
    """O wrapper gerado do UIAutomationCore, e o COM ligado nesta thread.

    Cada thread precisa do seu CoInitialize: os turnos do JARVIS correm numa
    thread de trabalho, não na principal. O objeto CUIAutomation também é
    por thread — um ponteiro COM de apartamento STA não pode mudar de thread.
    """
    if not EH_WINDOWS:
        raise UIAIndisponivel("a automação de interface só existe no Windows")
    try:
        import comtypes
        import comtypes.client
    except Exception as exc:  # pragma: no cover - depende da instalação
        raise UIAIndisponivel(
            "falta o pacote comtypes (pip install comtypes)") from exc
    if getattr(_local, "uia", None) is None:
        try:
            comtypes.CoInitialize()
        except OSError:
            pass                   # já iniciado nesta thread, noutro modo
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as U

        _local.U = U
        _local.uia = comtypes.client.CreateObject(U.CUIAutomation,
                                                  interface=U.IUIAutomation)
    return _local.U, _local.uia


def disponivel() -> Tuple[bool, str]:
    """(True, "") ou (False, motivo falado)."""
    try:
        _modulo_uia()
        return True, ""
    except UIAIndisponivel as exc:
        return False, str(exc)
    except Exception as exc:  # pragma: no cover - COM partido nesta máquina
        return False, f"a automação de interface do Windows falhou ({exc})"


def janela_da_frente() -> Optional[JanelaFrente]:
    if not EH_WINDOWS:
        return None
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    classe = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, classe, 256)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return JanelaFrente(hwnd=int(hwnd), titulo=buf.value.strip(),
                        classe=classe.value, pid=int(pid.value))


class LeitorUIA:
    """A ponte para a UIA real. Os testes usam um dublê com a mesma forma."""

    def janela_da_frente(self) -> Optional[JanelaFrente]:
        return janela_da_frente()

    def disponivel(self) -> Tuple[bool, str]:
        return disponivel()

    # ------------------------------------------------------------ listar
    def listar(self, hwnd: int) -> List[Controlo]:
        U, uia = _modulo_uia()
        pedido = uia.CreateCacheRequest()
        for p in (P_RETANGULO, P_TIPO, P_NOME, P_ATIVADO, P_AJUDA, P_FORA, P_SENHA,
                  P_TEM_INVOKE, P_TEM_SELECAO, P_TEM_TOGGLE, P_TEM_VALOR,
                  P_TEM_EXPANDIR, P_ESTADO_TOGGLE, P_SO_LEITURA):
            pedido.AddProperty(p)
        raiz = uia.ElementFromHandleBuildCache(hwnd, pedido)
        elementos = raiz.FindAllBuildCache(TREE_SCOPE_DESCENDENTES,
                                           uia.ControlViewCondition, pedido)
        saida: List[Controlo] = []
        for i in range(min(elementos.Length, MAX_ELEMENTOS)):
            el = elementos.GetElement(i)
            try:
                c = self._traduzir(el)
            except Exception:
                continue           # elemento que morreu entretanto
            if c is not None:
                saida.append(c)
        return saida

    def textos(self, hwnd: int, tipos=None, maximo: int = 1500):
        """([(x, y, largura, altura, texto)], (x, y, largura, altura) da janela).

        Só LEITURA: o que a app mostra aos leitores de ecrã (mensagens,
        cabeçalhos), para o modo escrever saber com quem e sobre o quê
        (core/contexto_conversa.py). Nunca toca em nada."""
        from core.contexto_conversa import TIPOS_TEXTO

        tipos = tipos or TIPOS_TEXTO
        U, uia = _modulo_uia()
        pedido = uia.CreateCacheRequest()
        for p in (P_RETANGULO, P_TIPO, P_NOME, P_FORA):
            pedido.AddProperty(p)
        raiz = uia.ElementFromHandleBuildCache(hwnd, pedido)
        r = raiz.CachedBoundingRectangle
        janela = (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
        elementos = raiz.FindAllBuildCache(TREE_SCOPE_DESCENDENTES,
                                           uia.ControlViewCondition, pedido)
        saida = []
        for i in range(min(elementos.Length, maximo)):
            try:
                el = elementos.GetElement(i)
                if int(el.GetCachedPropertyValue(P_TIPO) or 0) not in tipos:
                    continue
                if el.GetCachedPropertyValue(P_FORA):
                    continue
                nome = (el.GetCachedPropertyValue(P_NOME) or "").strip()
                if not nome:
                    continue
                b = el.CachedBoundingRectangle
                largura, altura = b.right - b.left, b.bottom - b.top
                if largura <= 0 or altura <= 0:
                    continue
                saida.append((int(b.left), int(b.top), int(largura), int(altura), nome[:500]))
            except Exception:
                continue
        return saida, janela

    @staticmethod
    def _traduzir(el) -> Optional[Controlo]:
        tipo = int(el.GetCachedPropertyValue(P_TIPO) or 0)
        if tipo not in NOME_DO_TIPO:
            return None
        if el.GetCachedPropertyValue(P_FORA):
            return None            # fora do ecrã: nem se vê nem se aponta
        nome = (el.GetCachedPropertyValue(P_NOME) or "").strip()
        if not nome:
            # Campos de formulário costumam trazer o rótulo como ajuda/placeholder.
            nome = (el.GetCachedPropertyValue(P_AJUDA) or "").strip()
        r = el.CachedBoundingRectangle
        largura, altura = r.right - r.left, r.bottom - r.top
        if largura <= 0 or altura <= 0:
            return None
        padroes = {n for n, p in (("invocar", P_TEM_INVOKE), ("selecionar", P_TEM_SELECAO),
                                  ("alternar", P_TEM_TOGGLE), ("valor", P_TEM_VALOR),
                                  ("expandir", P_TEM_EXPANDIR))
                   if el.GetCachedPropertyValue(p)}
        marcado = None
        if "alternar" in padroes:
            estado = el.GetCachedPropertyValue(P_ESTADO_TOGGLE)
            marcado = None if estado in (None, 2) else bool(estado)
        return Controlo(nome=nome[:200], tipo=tipo,
                        retangulo=(int(r.left), int(r.top), int(largura), int(altura)),
                        ativado=bool(el.GetCachedPropertyValue(P_ATIVADO)),
                        senha=bool(el.GetCachedPropertyValue(P_SENHA)),
                        padroes=frozenset(padroes), marcado=marcado,
                        so_leitura=bool(el.GetCachedPropertyValue(P_SO_LEITURA)),
                        _elemento=el)

    # ------------------------------------------------------------- ações
    # Só estas quatro tocam na janela. A última barreira repete a lista
    # negra e a palavra-passe: quem chamar o leitor diretamente, sem passar
    # por core/acoes_ecra.py, também não carrega em "Comprar".
    def invocar(self, c: Controlo) -> None:
        _barreira(c)
        U, _ = _modulo_uia()
        el = c._elemento
        if "invocar" in c.padroes:
            _executar_padrao(el, PADRAO_INVOKE, U.IUIAutomationInvokePattern, "Invoke")
        elif "selecionar" in c.padroes:
            _executar_padrao(el, PADRAO_SELECAO, U.IUIAutomationSelectionItemPattern, "Select")
        elif "alternar" in c.padroes:
            _executar_padrao(el, PADRAO_TOGGLE, U.IUIAutomationTogglePattern, "Toggle")
        elif "expandir" in c.padroes:
            _executar_padrao(el, PADRAO_EXPANDIR, U.IUIAutomationExpandCollapsePattern, "Expand")
        else:
            # Muitos controlos web só têm a "ação por omissão" do MSAA.
            _executar_padrao(el, PADRAO_LEGADO, U.IUIAutomationLegacyIAccessiblePattern,
                             "DoDefaultAction")

    def alternar(self, c: Controlo) -> None:
        _barreira(c)
        U, _ = _modulo_uia()
        _executar_padrao(c._elemento, PADRAO_TOGGLE, U.IUIAutomationTogglePattern, "Toggle")

    def selecionar(self, c: Controlo) -> None:
        _barreira(c)
        U, _ = _modulo_uia()
        _executar_padrao(c._elemento, PADRAO_SELECAO, U.IUIAutomationSelectionItemPattern,
                         "Select")

    def escrever(self, c: Controlo, texto: str) -> None:
        _barreira(c)
        if campo_sensivel(c):
            raise PermissionError("campo de palavra-passe ou de pagamento")
        U, _ = _modulo_uia()
        _executar_padrao(c._elemento, PADRAO_VALOR, U.IUIAutomationValuePattern,
                         "SetValue", texto)


def _barreira(c: Controlo) -> None:
    palavra = proibido(c.nome)
    if palavra:
        raise PermissionError(f"controlo proibido ({palavra})")


def _executar_padrao(elemento, padrao_id: int, interface, metodo: str, *args) -> None:
    """O ÚNICO ponto que age numa janela real. Os testes trocam-no por um
    dublê que falha — nenhum teste pode clicar de verdade."""
    if elemento is None:
        raise RuntimeError("controlo sem elemento de automação")
    bruto = elemento.GetCurrentPattern(padrao_id)
    if not bruto:
        raise RuntimeError("o controlo não aceita essa ação")
    getattr(bruto.QueryInterface(interface), metodo)(*args)
