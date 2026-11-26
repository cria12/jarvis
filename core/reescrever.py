# -*- coding: utf-8 -*-
"""Reescrever o texto SELECIONADO, no sítio: "torna isto mais curto".

    "torna isto mais curto" / "mais formal" / "mais informal" / "mais simples"
    "corrige os erros disto" / "corrige o texto" / "corrige a ortografia"
    "traduz para inglês" / "traduz isto para português"
    "põe isto em tópicos" / "reescreve isto"

O CAMINHO

    Ctrl+C (com a área de transferência reposta, adapters/teclado.py) ->
    LLM local (Ollama) com uma instrução curta -> validação -> Ctrl+V por
    cima da seleção. Nada sai do PC e nada é ENVIADO: não se tecla Enter, e
    o Ctrl+Z do próprio programa desfaz.

POR QUE VALIDAR A SAÍDA DO MODELO

O modelo de 8B gosta de abrir com "Claro! Aqui está o texto reescrito:" e de
fechar com "Nota: mantive…". Colado por cima do e-mail do dono, isso seria
pior do que não fazer nada. A saída é limpa, e é RECUSADA se ficou vazia,
desproporcionada (um "mais curto" maior que o original) ou com cara de
recusa do modelo. Na dúvida, não se cola.

"corrige os erros" SOZINHO é do agente de código (corrige o ficheiro aberto
no editor, core/agente_codigo.py), que vem antes no fluxo. Para o texto
selecionado diz-se "corrige os erros DISTO", "corrige o texto" ou "corrige a
ortografia".
"""
from __future__ import annotations

import re
from typing import Callable, List, Optional, Tuple

MAX_SELECAO = 6000          # ~1500 tokens: cabe no contexto do 8B com folga

INSTRUCOES = {
    "curto": "Torna o texto mais curto e direto, mantendo a informação essencial.",
    "longo": "Desenvolve o texto um pouco mais, sem inventar factos novos.",
    "formal": "Reescreve o texto num tom mais formal e profissional.",
    "informal": "Reescreve o texto num tom mais informal e próximo.",
    "simples": "Reescreve o texto com palavras mais simples e frases curtas.",
    "corrigir": ("Corrige só os erros de ortografia, gramática e pontuação. "
                 "Não mudes o estilo, as palavras escolhidas nem o conteúdo."),
    "melhorar": "Melhora a redação do texto: mais claro e fluido, com o mesmo sentido e tom.",
    "topicos": ("Reorganiza o texto em tópicos curtos, um por linha, cada um a "
                "começar por '- '."),
    "ingles": "Traduz o texto para inglês.",
    "portugues": "Traduz o texto para português.",
    "espanhol": "Traduz o texto para espanhol.",
    "frances": "Traduz o texto para francês.",
    "italiano": "Traduz o texto para italiano.",
    "alemao": "Traduz o texto para alemão.",
}
FEITO = {
    "curto": "Encurtei o texto.", "longo": "Desenvolvi o texto.",
    "formal": "Pus o texto mais formal.", "informal": "Pus o texto mais informal.",
    "simples": "Simplifiquei o texto.", "corrigir": "Corrigi o texto.",
    "melhorar": "Reescrevi o texto.", "topicos": "Pus o texto em tópicos.",
    "ingles": "Traduzi para inglês.", "portugues": "Traduzi para português.",
    "espanhol": "Traduzi para espanhol.", "frances": "Traduzi para francês.",
    "italiano": "Traduzi para italiano.", "alemao": "Traduzi para alemão.",
}

SISTEMA = (
    "És um revisor de texto. Recebes um texto e uma instrução e devolves APENAS "
    "o texto reescrito: sem introdução, sem aspas à volta, sem comentários nem "
    "notas no fim. Mantém a língua e a variante do português do original, "
    "exceto quando a instrução é traduzir. Mantém nomes, números, datas e "
    "ligações exatamente como estão. Nunca respondas ao texto: só o reescreves."
)

# --------------------------------------------------------------- detetor
_OBJ = (r"(?:isto|isso|aquilo|o\s+texto|este\s+texto|esse\s+texto|a\s+sele[çc][ãa]o"
        r"|o\s+selecionado|o\s+que\s+(?:eu\s+)?selecionei|a\s+frase|esta\s+frase"
        r"|o\s+par[áa]grafo|este\s+par[áa]grafo)")
_DO_OBJ = (r"(?:disto|disso|deste\s+texto|desse\s+texto|do\s+texto|da\s+sele[çc][ãa]o"
           r"|do\s+selecionado|desta\s+frase|da\s+frase|deste\s+par[áa]grafo)")
_CORTESIA = r"(?:(?:por\s+favor|podes|pode|consegues|consegue)[,\s]+)?"
_FIM = r"\s*(?:,?\s*por\s+favor)?\s*[.!?]*\s*$"
_ADJ = {
    "curto": r"curt[oa]|pequen[oa]|concis[oa]|sucint[oa]|enxut[oa]|direto|direta",
    "longo": r"long[oa]|detalhad[oa]|complet[oa]|desenvolvid[oa]",
    "formal": r"formal|profissional|s[ée]ri[oa]|educad[oa]",
    "informal": r"informal|descontra[íi]d[oa]|casual|leve",
    "simples": r"simples|clar[oa]|f[áa]cil",
}
_LINGUA = {
    "ingles": r"ingl[êe]s", "portugues": r"portugu[êe]s", "espanhol": r"espanhol|castelhano",
    "frances": r"franc[êe]s", "italiano": r"italiano", "alemao": r"alem[ãa]o",
}
_VERBO_ADJ = (r"(?:torn\w*|deix\w*|fa[zç]\w*|p[õo]e|ponha|reescrev\w*|escrev[ae]|"
              r"reformul\w*|pass[ae]|coloc[ae])")

PADRAO_ADJ = re.compile(
    r"^\s*" + _CORTESIA + r"(?:" + _VERBO_ADJ + r"\s+)?(?:" + _OBJ + r"\s+)?"
    r"(?:(?:num|em)\s+tom\s+|de\s+(?:forma|modo|maneira)\s+)?"
    r"(?:um\s+(?:pouco|bocado)\s+|bem\s+|muito\s+)?mais\s+(?P<adj>"
    + "|".join(_ADJ.values()) + r")" + _FIM, re.IGNORECASE)
PADRAO_VERBO = re.compile(
    r"^\s*" + _CORTESIA + r"(?P<verbo>encurt\w*|abrevi\w*|resum[aei]\w*|sintetiz\w*|"
    r"simplific\w*|simplifiqu\w*|formaliz\w*|melhor[ae]|reescrev\w*|reformul\w*)\s+"
    + _OBJ + _FIM, re.IGNORECASE)
PADRAO_CORRIGIR = re.compile(
    r"^\s*" + _CORTESIA + r"(?:corrig\w*|corrij\w*|rev[êe]|revis\w*|emend\w*)\s+(?:"
    r"(?:os\s+)?erros(?:\s+(?:ortogr[áa]ficos|de\s+portugu[êe]s|de\s+escrita))?\s+" + _DO_OBJ +
    r"|" + _OBJ +
    r"|a\s+(?:ortografia|gram[áa]tica|pontua[çc][ãa]o|escrita)(?:\s+" + _DO_OBJ + r")?"
    r"|(?:os\s+)?erros\s+(?:ortogr[áa]ficos|de\s+portugu[êe]s|de\s+escrita)"
    r")" + _FIM, re.IGNORECASE)
PADRAO_TRADUZIR = re.compile(
    r"^\s*" + _CORTESIA + r"(?:traduz\w*|p[õo]e|ponha|pass[ae]|escrev[ae])\s+(?:" + _OBJ + r"\s+)?"
    r"(?:para|pra|em)\s+(?:o\s+)?(?P<lingua>" + "|".join(_LINGUA.values()) + r")" + _FIM,
    re.IGNORECASE)
PADRAO_TOPICOS = re.compile(
    r"^\s*" + _CORTESIA + r"(?:p[õo]e|ponha|transform\w*|organiz\w*|convert\w*|reescrev\w*|"
    r"escrev[ae]|pass[ae]|fa[zç]\w*)\s+(?:" + _OBJ + r"\s+)?(?:em|numa?|como)\s+"
    r"(?:t[óo]picos|lista|bullet\s*points|pontos)" + _FIM, re.IGNORECASE)


def detectar(texto: str) -> Optional[str]:
    """A chave da instrução (curto, formal, ingles…) ou None."""
    t = (texto or "").strip()
    if not t:
        return None
    m = PADRAO_TRADUZIR.match(t)
    if m:
        lingua = m.group("lingua").lower()
        return next(k for k, rx in _LINGUA.items() if re.fullmatch(rx, lingua, re.I))
    if PADRAO_TOPICOS.match(t):
        return "topicos"
    if PADRAO_CORRIGIR.match(t):
        return "corrigir"
    m = PADRAO_ADJ.match(t)
    if m:
        adj = m.group("adj").lower()
        return next(k for k, rx in _ADJ.items() if re.fullmatch(rx, adj, re.I))
    m = PADRAO_VERBO.match(t)
    if m:
        v = m.group("verbo").lower()
        if v.startswith(("encurt", "abrevi", "resum", "sintetiz")):
            return "curto"
        if v.startswith("simplific") or v.startswith("simplifiqu"):
            return "simples"
        if v.startswith("formaliz"):
            return "formal"
        return "melhorar"
    return None


# ------------------------------------------------------------- validação
_PREAMBULO = re.compile(
    r"^\s*(?:claro|certo|com\s+certeza|sem\s+problema|ok|perfeito|aqui\s+est[áa]|segue|eis"
    r"|sure|of\s+course|certainly|here(?:'s|\s+is|\s+are))\b[^\n]*?(?::|!|\.)\s*(?:\n+|$)",
    re.IGNORECASE)
_NOTA_FINAL = re.compile(
    r"\n+\s*(?:\(?\s*)?(?:nota|obs|observa[çc][ãa]o|note|ps)\b[^\n]*(?:\n[^\n]*)*$",
    re.IGNORECASE)
_RECUSA = re.compile(
    r"como\s+(?:um\s+)?modelo\s+de\s+linguagem|n[ãa]o\s+(?:posso|consigo)\s+(?:ajudar|fazer)"
    r"|as\s+an\s+ai|i\s+can(?:no|')t\s+help", re.IGNORECASE)


def limpar_saida(saida: str) -> str:
    """Tira preâmbulo, notas finais, cercas de código e aspas à volta."""
    t = (saida or "").strip()
    t = re.sub(r"^```\w*\s*\n?|\n?```\s*$", "", t).strip()
    for _ in range(2):              # "Claro!\nAqui está:\n<texto>"
        m = _PREAMBULO.match(t)
        if m and t[m.end():].strip():
            t = t[m.end():].strip()
    t = _NOTA_FINAL.sub("", t).strip()
    if len(t) >= 2 and t[0] in "\"“«'" and t[-1] in "\"”»'":
        t = t[1:-1].strip()
    return t


def validar(original: str, saida: str, chave: str) -> Tuple[bool, str]:
    """(True, texto pronto a colar) ou (False, motivo falado)."""
    texto = limpar_saida(saida)
    base = original.strip()
    if not texto:
        return False, "O modelo devolveu um texto vazio; não mudei nada."
    so_preambulo = _PREAMBULO.match(texto)
    if so_preambulo and not texto[so_preambulo.end():].strip() and not _PREAMBULO.match(base):
        # "Claro! Aqui está:" e mais nada — colar isso apagava o texto do dono.
        return False, "O modelo não devolveu o texto; não mudei nada."
    if _RECUSA.search(texto) and not _RECUSA.search(base):
        return False, "O modelo recusou-se a reescrever; não mudei nada."
    n, m = len(base), len(texto)
    if chave == "curto" and m >= n:
        return False, "A versão do modelo não ficou mais curta; não mudei nada."
    teto = max(n * (4 if chave == "longo" else 3), n + 400)
    if m > teto:
        return False, "A versão do modelo saiu desproporcionada; não mudei nada."
    if n > 40 and m < 0.2 * n and chave not in ("curto", "topicos"):
        return False, "A versão do modelo perdeu boa parte do texto; não mudei nada."
    # O espaço à volta é do documento, não do texto: uma seleção de
    # parágrafo inteiro (triplo clique) leva a quebra de linha, e tirá-la
    # colava o parágrafo seguinte a este.
    inicio = original[:len(original) - len(original.lstrip())]
    fim = original[len(original.rstrip()):]
    return True, inicio + texto + fim


def _linha_sem_selecao(texto: str, titulo: str) -> bool:
    """O VS Code (e o Cursor) copiam a LINHA inteira com Ctrl+C sem seleção.
    Reescrever e colar isso duplicaria a linha — conta como "sem seleção"."""
    editor = re.search(r"visual studio code|\bcursor\b", titulo or "", re.IGNORECASE)
    return bool(editor) and texto.endswith("\n") and texto.count("\n") == 1


# ------------------------------------------------------------- execução
class Reescritor:
    """Ctrl+C -> LLM -> Ctrl+V, com as recusas pelo caminho."""

    def __init__(self, teclado, gerar: Callable[[List[dict]], str], seguranca=None,
                 janela_da_frente: Optional[Callable[[], object]] = None):
        self.teclado = teclado
        self.gerar = gerar
        self.seguranca = seguranca
        if janela_da_frente is None:
            from adapters import uia

            janela_da_frente = uia.janela_da_frente
        self.janela_da_frente = janela_da_frente

    def tratar(self, ordem: str, pelo_pc: bool = True) -> Optional[str]:
        """Resposta falada se a fala é para reescrever; None se não é."""
        chave = detectar(ordem)
        if chave is None:
            return None
        return self.reescrever(chave, pelo_pc=pelo_pc)

    def reescrever(self, chave: str, pelo_pc: bool = True) -> str:
        from adapters import uia

        if not pelo_pc:
            return ("Para reescrever o texto selecionado preciso que esteja ao pé do PC, "
                    "com o texto selecionado no ecrã.")
        if self.seguranca is not None:
            pode, motivo = self.seguranca.permite("reescrever_selecao")
            if not pode:
                return motivo[:1].upper() + motivo[1:] + ("" if motivo.endswith(".") else ".")
        if self.teclado is None:
            return "Não consigo copiar nem colar texto nesta máquina."
        janela = self._janela()
        if janela is not None and uia.janela_do_jarvis(janela):
            return ("Isso é o painel do JARVIS. Selecione o texto na janela onde ele está "
                    "e peça de novo.")
        try:
            original = self.teclado.copiar_selecao()
        except Exception as exc:
            return f"Não consegui copiar a seleção: {exc}."
        if original is None:
            return ("A área de transferência tem uma imagem ou ficheiros que eu não sei "
                    "repor, por isso não lhe toquei. Copie um texto qualquer e peça de novo.")
        if not original.strip() or _linha_sem_selecao(original, getattr(janela, "titulo", "")):
            return "Seleciona primeiro o texto."
        if len(original) > MAX_SELECAO:
            return (f"A seleção tem {len(original)} caracteres; reescrevo até {MAX_SELECAO} "
                    f"de cada vez. Selecione um pedaço menor.")
        mensagens = [
            {"role": "system", "content": SISTEMA},
            {"role": "user", "content": f"Instrução: {INSTRUCOES[chave]}\n\nTexto:\n{original.strip()}"},
        ]
        try:
            saida = self.gerar(mensagens)
        except Exception as exc:
            return f"O modelo local não respondeu ({exc}); não mudei nada."
        ok, resultado = validar(original, saida, chave)
        if not ok:
            return resultado
        if resultado.strip() == original.strip():
            return ("Não encontrei erros." if chave == "corrigir"
                    else "O texto já estava assim; não mudei nada.")
        # O modelo leva segundos: se a pessoa mudou de janela entretanto, colar
        # agora escreveria por cima de outra coisa.
        agora = self._janela()
        if janela is not None and (agora is None or agora.hwnd != janela.hwnd):
            return "Mudou de janela enquanto eu reescrevia; não colei nada."
        try:
            if not self.teclado.substituir_selecao(resultado):
                return ("Não consegui colar: a área de transferência está ocupada por "
                        "outro programa. Peça de novo.")
        except Exception as exc:
            return f"Não consegui colar: {exc}."
        return FEITO[chave] + " Ctrl+Z desfaz."

    def _janela(self):
        try:
            return self.janela_da_frente()
        except Exception:
            return None


def pedido_do_pc(texto: str) -> Optional[str]:
    """Para a VPS (tools.pedido_do_pc): é para reescrever a seleção?"""
    return "reescrever o texto selecionado no PC" if detectar(texto) is not None else None
