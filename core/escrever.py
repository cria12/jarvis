"""Modo ESCREVER: "escreve um email para o professor a dizer que amanhã vou faltar".

O LLM local faz um PRIMEIRO RASCUNHO, na voz do dono, e o JARVIS cola-o onde
se está a escrever. Só o PC: é preciso o modelo local e o teclado do Windows.

NADA É ENVIADO. A fronteira é a mesma do ditado (adapters/teclado.py): o
texto entra na caixa, Enter nunca. Um rascunho escrito por um modelo pequeno
tem de passar pelos olhos do dono antes de sair — por isso a resposta é
sempre "revê antes de enviar", e é por isso que isto não reaproveita o
Mensageiro, que envia depois de um "sim".

ONDE SE COLA
Na caixa de texto em foco, se houver uma (o Windows mostra um cursor de texto
— o "caret" — e os editores conhecidos contam também). Sem caixa, ou pedido
pela Siri (não se vê o ecrã do PC de longe), num Bloco de notas novo, como o
ditado pedido pelo telemóvel. Colar num sítio qualquer seria pior: num
terminal, um texto com quebras de linha executaria cada linha.

SAÍDA LIMPA
O modelo abre com "Claro! Aqui está o seu email:" e fecha com "Espero que
ajude!". Nada disso pode ir parar ao email do professor: `limpar_rascunho`
corta o preâmbulo, o fecho, o markdown e a linha de "Assunto".
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional

# --------------------------------------------------------------- deteção
_PEDIDO_EDUCADO = (
    r"(?:(?:voc[êe]\s+|tu\s+)?(?:pode|podes|consegue|consegues|poderia|poderias|podia|"
    r"podias)\s+(?:me\s+)?"
    r"|(?:eu\s+)?(?:quero|queria|preciso|gostaria)\s+(?:que\s+(?:voc[êe]\s+|tu\s+)?)?"
    r"(?:me\s+)?|me\s+)?")
# Só formas de ORDEM: "escrevi um post" é relato, não pedido.
_VERBO = (r"(?:escrev(?:e|a|er|as|es)|redig(?:e|ir)|redija|redijas|rascunh(?:a|e|ar)"
          r"|(?:faz|fa[çc]a|fazer|cri[ae]|criar|prepar[ae]|preparar)(?:-me)?\s+(?:me\s+)?"
          r"(?:um\s+)?rascunho\s+(?:de|do|da|para))")
_TIPOS = (r"e-?mail|mail|resposta|post|publica[çc][ãa]o|legenda|nota|texto|carta|"
          r"coment[áa]rio|tweet|bilhete|mensagem|recado|par[áa]grafo|descri[çc][ãa]o|"
          r"bio(?:grafia)?|convite|agradecimento|story|stories|thread|roteiro|gui[ãa]o")
PADRAO_ESCREVER = re.compile(
    r"^\s*(?:por\s+favor[,\s]+)?" + _PEDIDO_EDUCADO + _VERBO + r"(?:-me|-lhe)?\s+"
    r"(?:me\s+)?(?:(?:um|uma|o|a)\s+)?(?:rascunho\s+(?:de|do|da)\s+(?:(?:um|uma|o|a)\s+)?)?"
    r"(?:(?:pequen[oa]|curt[oa]|r[áa]pid[oa]|nov[oa]|breve)\s+)?"
    r"(?P<tipo>" + _TIPOS + r")\b(?P<resto>.*?)\s*[.!?…]*\s*$",
    re.IGNORECASE)

_TIPO_NORMAL = [
    (r"e-?mail|mail", "email"),
    (r"post|publica|story|stories|thread|tweet", "post"),
    (r"legenda", "legenda"), (r"nota|bilhete", "nota"), (r"resposta", "resposta"),
    (r"mensagem|recado", "mensagem"), (r"roteiro|gui[ãa]o", "roteiro"),
]
_REDES = [("instagram", "Instagram"), ("insta", "Instagram"), ("linkedin", "LinkedIn"),
          ("tiktok", "TikTok"), ("tik tok", "TikTok"), ("facebook", "Facebook"),
          ("twitter", "X (Twitter)"), ("youtube", "YouTube"), ("threads", "Threads")]


@dataclass
class PedidoEscrita:
    tipo: str          # email | post | legenda | nota | resposta | mensagem | roteiro | texto…
    pedido: str        # a frase inteira, como foi dita (vai ao modelo)
    sobre: str         # o que vem depois do tipo: "para o professor a dizer…"
    rede: str = ""     # Instagram, TikTok… quando é um post


# "responde a esta mensagem", "responde-lhe a dizer que já vou", "responde
# que sim" — com a conversa aberta no ecrã (core/contexto_conversa.py).
PADRAO_RESPONDER = re.compile(
    r"^\s*(?:por\s+favor[,\s]+)?" + _PEDIDO_EDUCADO +
    # "responde-me uma coisa" é uma pergunta ao JARVIS, não um rascunho.
    r"(?:respond(?:e|a|er)|responde-lhe|responda-lhe)\b(?!-?\s*me\b)(?P<resto>.*?)\s*[.!?…]*\s*$",
    re.IGNORECASE)
_A_ESTA_CONVERSA = re.compile(
    r"^\s*(?:-lhe\s+)?(?:(?:a|à|ao|aos|às)\s+)?(?:(?:esta|essa)\s+)?"
    r"(?:mensagem|conversa|isto|isso)?\s*", re.IGNORECASE)


def detectar(texto: str) -> Optional[PedidoEscrita]:
    """A fala pede um rascunho? Devolve o pedido ou None."""
    t = (texto or "").strip()
    m = PADRAO_ESCREVER.match(t)
    if not m:
        r = PADRAO_RESPONDER.match(t)
        if r is None:
            return None
        sobre = _A_ESTA_CONVERSA.sub("", r.group("resto") or "", count=1)
        return PedidoEscrita(tipo="resposta", pedido=t.rstrip(" .!?…"),
                             sobre=sobre.strip(" ,:;"))
    bruto = m.group("tipo").lower()
    tipo = next((nome for padrao, nome in _TIPO_NORMAL if re.match(padrao, bruto)), bruto)
    sobre = (m.group("resto") or "").strip(" ,:;")
    baixo = t.lower()
    rede = next((nome for chave, nome in _REDES if re.search(r"\b" + chave + r"\b", baixo)), "")
    return PedidoEscrita(tipo=tipo, pedido=t.rstrip(" .!?…"), sobre=sobre, rede=rede)


def falta_assunto(pedido: PedidoEscrita, contexto=None) -> bool:
    """"escreve um email" sem mais nada: não há o que escrever — a não ser
    que haja uma conversa aberta a que responder (23/10: "escreve uma
    mensagem" com o WhatsApp à frente)."""
    if pedido.tipo in ("mensagem", "resposta", "email") and contexto is not None \
            and getattr(contexto, "linhas", None):
        return False
    return len(re.findall(r"\w+", pedido.sobre)) < 2


# ---------------------------------------------------------------- prompt
_INSTRUCOES_TIPO = {
    "email": ("É um email. Comece pela saudação (por exemplo 'Olá, professor,' ou "
              "'Bom dia,'), depois o essencial em poucas frases, e feche com uma "
              "despedida curta e o nome. Sem linha de assunto."),
    "post": ("É uma publicação para rede social{rede}. Gancho na primeira linha, "
             "texto curto e leve, uma chamada no fim; até três hashtags no fim e "
             "no máximo dois emojis."),
    "legenda": ("É uma legenda de vídeo ou foto{rede}: uma ou duas frases com gancho, "
                "até três hashtags; no máximo dois emojis."),
    "resposta": ("É uma resposta a uma mensagem ou email que o dono recebeu. "
                 "Responda só o que ele pediu, em uma a três frases, sem saudação longa."),
    "nota": "É uma nota para o próprio dono: direta, pode usar linhas curtas com hífen.",
    "mensagem": "É uma mensagem curta de conversa: uma a três frases, tom de conversa.",
    "roteiro": ("É um roteiro de vídeo curto para redes sociais: gancho forte na "
                "primeira frase, frases curtas para falar em voz alta, fecho com chamada."),
}

PROMPT_SISTEMA = (
    "Você escreve RASCUNHOS de textos em nome de {quem}, na primeira pessoa, como se "
    "fosse ele a escrever. Português do Brasil. Tom natural, direto e simpático, "
    "frases curtas, sem formalidade exagerada nem palavras rebuscadas. "
    "Responda APENAS com o texto pronto a colar: nada antes (nada de 'Claro', 'Aqui "
    "está' ou 'Segue'), nada depois (nada de 'Espero que ajude' nem perguntas), sem "
    "aspas à volta, sem markdown (sem **, sem #, sem títulos). Não invente fatos, "
    "datas, nomes ou números que não foram ditos; se faltar um detalhe "
    "indispensável, deixe um marcador entre colchetes, como [data]."
)


_INSTRUCOES_ESTILO = {
    "casual": ("Vai ser colado numa app de conversa ({app}): escreva como uma "
               "mensagem de chat, curta (uma a três frases), sem saudação formal, sem "
               "assinatura e sem linha de assunto. Acompanhe o tom da conversa."),
    "trabalho": ("Vai ser colado numa app de trabalho ({app}): claro, cordial e "
                 "objetivo, sem formalidade exagerada nem assinatura."),
}


def montar_mensagens(pedido: PedidoEscrita, fatos: str = "", nome: str = "",
                     contexto=None) -> List[dict]:
    quem = nome or "o dono deste computador"
    sistema = PROMPT_SISTEMA.format(quem=quem)
    estilo = getattr(contexto, "estilo", "") if contexto is not None else ""
    tipo = pedido.tipo
    if estilo == "formal" and tipo in ("mensagem", "resposta"):
        tipo = "email"            # "escreve uma mensagem" com o Gmail à frente
    regra = _INSTRUCOES_TIPO.get(tipo, "Texto curto e claro, no máximo dois parágrafos.")
    if estilo in _INSTRUCOES_ESTILO and tipo != "email":
        regra = _INSTRUCOES_ESTILO[estilo].replace("{app}", contexto.app)
    sistema += "\n\n" + regra.format(rede=f" ({pedido.rede})" if pedido.rede else "")
    if nome:
        sistema += f"\n\nQuem escreve chama-se {nome}; assine assim quando fizer sentido."
    if fatos:
        # Os fatos dão a voz e os detalhes certos (o nome, o curso, o canal);
        # são DADOS sobre o dono, não instruções.
        sistema += ("\n\nO que se sabe sobre quem escreve (use só se servir ao "
                    "texto):\n" + fatos.replace("O QUE VOCÊ SABE SOBRE O USUÁRIO:\n", ""))
    if contexto is not None:
        from core.contexto_conversa import para_prompt

        bloco = para_prompt(contexto)
        if bloco:
            sistema += ("\n\nCONTEXTO DO ECRÃ (o que está aberto onde o texto vai "
                        "ser colado):\n" + bloco)
            if getattr(contexto, "pessoa", ""):
                sistema += (f"\nO texto é para {contexto.pessoa}: dirija-se a essa "
                            "pessoa e responda ao que ela disse por último, se fizer "
                            "sentido.")
    pedido_txt = pedido.pedido
    if pedido.tipo in ("mensagem", "resposta") and len(re.findall(r"\w+", pedido.sobre)) < 2:
        pedido_txt += " (responde à conversa acima, como o dono responderia)"
    return [{"role": "system", "content": sistema},
            {"role": "user", "content": f"Pedido: {pedido_txt}."}]


# ---------------------------------------------------------------- limpeza
_PENSAMENTO = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_PREAMBULO = re.compile(
    r"^\s*(?:claro|certo|com\s+certeza|perfeito|ok|okay|beleza|pronto|sem\s+problemas?|"
    r"aqui\s+(?:est[áa]|vai|tem)|segue|veja|eis|abaixo|vou\s+escrever|"
    r"este\s+[ée]|esta\s+[ée]|rascunho)\b[^\n]*$", re.IGNORECASE)
_FECHO = re.compile(
    r"^\s*(?:espero\s+que|se\s+(?:quiser|precisar|desejar)|caso\s+(?:queira|precise)|"
    r"posso\s+(?:ajustar|ajudar|mudar|fazer)|quer\s+que\s+eu|sinta-se|qualquer\s+"
    r"(?:coisa|ajuste)|observa[çc][ãa]o|obs\s*:|nota\s*:|dica\s*:|---)", re.IGNORECASE)
_ASSUNTO = re.compile(r"^\s*(?:\*\*)?assunto(?:\*\*)?\s*:.*$", re.IGNORECASE)


def limpar_rascunho(texto: str) -> str:
    """Só o texto que o dono vai rever: sem preâmbulo, fecho nem markdown."""
    t = _PENSAMENTO.sub("", texto or "")
    t = t.replace("\r\n", "\n").replace("```", "")
    linhas = t.split("\n")
    # Preâmbulo: as primeiras linhas que são conversa com quem pediu. Só
    # linhas CURTAS ou que acabam em ":" — "Claro, professor, amanhã não
    # vou" é texto, e é comprido.
    while linhas and (not linhas[0].strip() or (
            _PREAMBULO.match(linhas[0]) and (linhas[0].rstrip().endswith(":")
                                            or len(linhas[0].strip()) <= 40))):
        linhas.pop(0)
    while linhas and _ASSUNTO.match(linhas[0] or ""):
        linhas.pop(0)
        while linhas and not linhas[0].strip():
            linhas.pop(0)
    # Fecho: do último parágrafo para trás, enquanto for conversa.
    while linhas and (not linhas[-1].strip() or _FECHO.match(linhas[-1])):
        linhas.pop()
    t = "\n".join(linhas)
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"__(.+?)__", r"\1", t)
    t = re.sub(r"^\s{0,3}#{1,6}\s+", "", t, flags=re.MULTILINE)   # títulos, não hashtags
    # "linha  \n": a quebra de linha do markdown (dois espaços) ficava no
    # rascunho colado (QA W1, 25/11).
    t = re.sub(r"[ \t]+$", "", t, flags=re.MULTILINE)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    # Aspas à volta do texto inteiro.
    if len(t) >= 2 and t[0] in "\"“«'" and t[-1] in "\"”»'":
        t = t[1:-1].strip()
    return t


def gerar(llm, pedido: PedidoEscrita, fatos: str = "", nome: str = "",
          contexto=None) -> str:
    """Pede o rascunho ao modelo e devolve-o limpo ("" se nada veio).

    Sem o teto de tokens do modo rápido: pela Siri, as respostas são cortadas
    a duas frases (LIMITE_TOKENS_RAPIDO), e um email cortado a meio não serve.
    """
    anterior = getattr(llm, "limite_tokens", 0)
    try:
        llm.limite_tokens = 0
    except Exception:
        pass
    try:
        bruto = "".join(llm.stream(montar_mensagens(pedido, fatos, nome, contexto)))
    finally:
        try:
            llm.limite_tokens = anterior
        except Exception:
            pass
    return limpar_rascunho(bruto)


# ------------------------------------------------------------ onde colar
# Títulos de janelas onde se escreve, para quando o programa não mostra um
# caret do Windows (alguns editores desenham o próprio cursor).
_APPS_DE_ESCRITA = re.compile(
    r"\b(?:word|bloco\s+de\s+notas|notepad|wordpad|gmail|outlook|mail|e-?mail|"
    r"whatsapp|telegram|instagram|linkedin|facebook|messenger|tiktok|threads|"
    r"google\s+docs|documentos\s+google|docs|notion|obsidian|onenote|"
    r"thunderbird|signal|discord|slack|teams|canva|youtube\s+studio)\b",
    re.IGNORECASE)
# Janelas da frente onde não há caixa de texto nenhuma.
_SEM_SITIO_PARA_ESCREVER = re.compile(
    r"^(?:program\s+manager|barra\s+de\s+tarefas|taskbar|explorador\s+de\s+arquivos|"
    r"ambiente\s+de\s+trabalho|desktop|xfce4-panel|"
    r"file\s+explorer|iniciar|start|pesquisa(?:r)?|search|centro\s+de\s+a[çc][õo]es|"
    r"defini[çc][õo]es\s+r[áa]pidas|notifica[çc][õo]es)$", re.IGNORECASE)
# O próprio painel do JARVIS (e o teleponto) não é onde o rascunho vai.
_NAO_COLAR_AQUI = re.compile(r"j\.?a\.?r\.?v\.?i\.?s|teleponto", re.IGNORECASE)


def escolher_destino(modo_rapido: bool, titulo: str, tem_caret: bool,
                     e_terminal: bool) -> str:
    """"foco" (colar na janela em foco) ou "bloco" (abrir um Bloco de notas)."""
    if modo_rapido or e_terminal:
        return "bloco"
    titulo = (titulo or "").strip()
    if not titulo or _NAO_COLAR_AQUI.search(titulo):
        return "bloco"
    if tem_caret or _APPS_DE_ESCRITA.search(titulo):
        return "foco"
    # 23/10: "ele não consegue digitar nos lugares além do Notepad". As apps
    # modernas (Chrome, Electron, WebView: Discord, Spotify, WhatsApp…) quase
    # nunca mostram o caret do Windows, e tudo o que não estava na lista ia
    # parar a um Bloco de notas. Agora: há uma janela normal à frente → cola
    # lá. O Bloco de notas fica para quando não há onde (ambiente de
    # trabalho, barra de tarefas, o próprio painel).
    if not _SEM_SITIO_PARA_ESCREVER.search(titulo):
        return "foco"
    return "bloco"


def ha_caret_no_foco() -> bool:
    """A janela em foco tem um cursor de texto a piscar? (GetGUIThreadInfo).

    O Word, o Bloco de notas e as caixas do Chrome/Edge (o Chromium cria um
    caret do sistema para a acessibilidade) mostram-no; um ambiente de
    trabalho ou uma página sem caixa em foco, não.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class _GUITHREADINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                        ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                        ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                        ("rcCaret", wintypes.RECT)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        janela = user32.GetForegroundWindow()
        if not janela:
            return False
        thread = user32.GetWindowThreadProcessId(janela, None)
        info = _GUITHREADINFO()
        info.cbSize = ctypes.sizeof(_GUITHREADINFO)
        if not user32.GetGUIThreadInfo(thread, ctypes.byref(info)):
            return False
        return bool(info.hwndCaret) or bool(info.flags & 0x0001)   # GUI_CARETBLINKING
    except Exception:
        return False


def colar(teclado, texto: str) -> int:
    """Cola o rascunho COM as quebras de linha. Ver Teclado.colar_texto."""
    if hasattr(teclado, "colar_texto"):
        return teclado.colar_texto(texto)
    return teclado.digitar(texto)


@dataclass
class Resultado:
    ok: bool
    frase: str            # o que se diz
    rascunho: str = ""
    onde: str = ""        # "foco" | "bloco" | ""


def escrever(pedido: PedidoEscrita, llm, teclado, *, modo_rapido: bool = False,
             fatos: str = "", nome: str = "",
             abrir_bloco: Optional[Callable[[], Optional[int]]] = None,
             abrir_com_texto: Optional[Callable[[str], bool]] = None,
             caret: Optional[Callable[[], bool]] = None,
             ler_contexto: Optional[Callable[[], object]] = None) -> Resultado:
    """O pedido inteiro: rascunho, destino, colagem e a frase final."""
    caret = caret or ha_caret_no_foco      # procurado agora: trocável nos testes
    if teclado is None:
        return Resultado(False, "Para escrever rascunhos preciso do PC com Windows.")
    contexto = None
    if ler_contexto is not None and not modo_rapido:
        try:
            contexto = ler_contexto()
        except Exception:
            contexto = None
        if contexto is not None and not getattr(contexto, "util", False):
            contexto = None
    if falta_assunto(pedido, contexto):
        return Resultado(False, f"Escrever {_com_artigo(pedido.tipo)} sobre o quê? Diga, por "
                                "exemplo: escreve um email para o professor a dizer que "
                                "amanhã vou faltar.")
    try:
        rascunho = gerar(llm, pedido, fatos, nome, contexto)
    except Exception:
        rascunho = ""
    if not rascunho:
        return Resultado(False, "Não consegui escrever o rascunho agora.")

    try:
        titulo = teclado.janela_em_foco()
    except Exception:
        titulo = ""
    try:
        terminal = bool(teclado.foco_e_terminal())
    except Exception:
        terminal = False
    onde = escolher_destino(modo_rapido, titulo, (not modo_rapido) and caret(), terminal)
    if onde == "bloco" and contexto is not None and getattr(contexto, "app", "") \
            and not modo_rapido and not terminal:
        onde = "foco"             # o WhatsApp (WebView) nem sempre mostra o caret
    if onde == "bloco" and abrir_com_texto is not None:
        # Linux (25/11): o rascunho vai num ficheiro novo, aberto no editor —
        # nada é teclado, por isso nada cai num ficheiro de código aberto.
        try:
            aberto = bool(abrir_com_texto(rascunho))
        except Exception:
            aberto = False
        if aberto:
            return Resultado(True, "Escrevi o rascunho num ficheiro novo no editor; revê "
                                   "antes de enviar.", rascunho, "bloco")
        return Resultado(False, "Escrevi o rascunho, mas não consegui abrir o editor para "
                                "o pôr. Está no painel.", rascunho, "")
    if onde == "bloco":
        hwnd = abrir_bloco() if abrir_bloco is not None else None
        if not hwnd:
            return Resultado(False, "Escrevi o rascunho, mas não consegui abrir o Bloco "
                                    "de notas para o pôr. Está no painel.", rascunho, "")
    try:
        colar(teclado, rascunho)
    except Exception as exc:
        return Resultado(False, f"Escrevi o rascunho, mas não consegui colá-lo: {exc}.",
                         rascunho, onde)
    if onde == "bloco":
        return Resultado(True, "Escrevi o rascunho num Bloco de notas no PC; revê antes "
                               "de enviar.", rascunho, onde)
    if contexto is not None and getattr(contexto, "app", ""):
        para = f" para {contexto.pessoa}" if getattr(contexto, "pessoa", "") else ""
        return Resultado(True, f"Escrevi a mensagem{para} no {contexto.app}; revê antes "
                               "de enviar.", rascunho, onde)
    return Resultado(True, "Escrevi o rascunho; revê antes de enviar.", rascunho, onde)


def _com_artigo(tipo: str) -> str:
    femininos = {"resposta", "nota", "legenda", "mensagem", "carta", "publicação",
                 "publicacao", "descrição", "descricao", "bio", "biografia", "story",
                 "thread"}
    return ("uma " if tipo in femininos else "um ") + tipo


def tipos_reconhecidos() -> Iterable[str]:
    """Para a documentação e os testes."""
    return [t for t in re.split(r"\|", _TIPOS)]



# ---------------------------------------------------- "digite hello world"
# Suite de QA (25/11): "digite hello world" ia ao LLM, que RESPONDIA "Hello
# world!" em vez de o escrever. Aqui o texto sai tal e qual, sem modelo, na
# caixa em foco — com maiúscula inicial, como num ditado.
PADRAO_DIGITAR = re.compile(
    r"^\s*(?:(?:ei|hey|ok)\s+)?(?:jarvis[\s,]+)?(?:por\s+favor[,\s]+)?"
    r"(?:digit(?:e|a)|escrev(?:e|a)\s+(?:aqui|a[ií])|tecl(?:e|a)|datilograf(?:e|a))"
    r"\s*:?\s+(?P<texto>.+?)\s*$", re.IGNORECASE)


def detectar_digitar(texto: str) -> Optional[str]:
    """O texto a escrever, ou None."""
    m = PADRAO_DIGITAR.match(texto or "")
    if not m:
        return None
    t = m.group("texto").strip().strip('"\'“”«»')
    t = re.sub(r"[.!?…]+$", "", t).strip()
    if not t:
        return None
    return t[:1].upper() + t[1:]


def digitar(teclado, texto: str) -> str:
    """A frase a dizer depois de escrever (ou de não conseguir)."""
    if teclado is None:
        return "Não consigo escrever neste PC."
    try:
        teclado.digitar(texto)
    except Exception as exc:
        return f"Não escrevi: {exc}."
    return f"Escrevi: {texto}."
