# -*- coding: utf-8 -*-
"""Controlo do PC por voz: volume, música, tema, separadores, zoom, scroll.

São "as pequenas coisas" — "um pouco mais alto", "próxima", "modo escuro",
"fecha este separador" — que não precisam de modelo nenhum. Tal como as
ordens à TV (core/dispositivos.py), são reconhecidas por regex ANTES do RAG e
do LLM: uma ordem é uma ordem, não uma pergunta, e procurar "próxima música"
nos documentos do Tiago só atrasaria (ou estragaria) a resposta.

DUAS METADES
- `detectar(texto)` é PURA: frase -> PedidoPC ou None. Sem I/O, testável
  com centenas de frases. Cada padrão casa a frase INTEIRA (fullmatch): "qual
  é o volume do livro?" e "quem é mais alto, o Tiago ou o pai?" não são
  ordens, e um `search` solto acharia "volume" e "mais alto" nelas.
- `ControloPC` executa, passando pelo portão de segurança e pelas guardas da
  janela em foco. Os efeitos reais moram em adapters/sistema.py, que chega
  aqui como dependência — nos testes, um dublê.

A TV NÃO É NOSSA. "Aumenta o volume da TV" e "muta a televisão" são de
core/dispositivos.py, que corre antes no orquestrador; e, mesmo que não
corresse, qualquer frase que nomeie a TV (ou o iPhone) é recusada aqui.

A ORDEM DA LISTA É O CONTRATO (memória do projeto: "desliga" contém "liga").
O mais específico vem primeiro: "tira o mudo" antes de "mudo", "desativa o
modo escuro" antes de "modo escuro", "tira o zoom" (= zoom normal) antes de
"zoom".
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple


import sys as _sys

# Como o sistema se chama nas respostas ("O Windows já está no modo escuro").
_NOME_SO = "Windows" if _sys.platform == "win32" else "sistema"

# ============================================================== deteção pura
@dataclass(frozen=True)
class PedidoPC:
    """Uma ordem já entendida. `valor`: pontos de volume (delta ou alvo)."""
    tipo: str
    valor: Optional[int] = None


def _normalizar(texto: str) -> str:
    """Minúsculas, sem acento, sem vocativo nem cortesia, sem pontuação final.

    Sem acento porque o Whisper ora escreve "próxima", ora "proxima" — e um
    padrão por grafia dobraria cada regex.
    """
    sem = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in sem if not unicodedata.combining(c)).lower().strip()
    t = re.sub(r"^\s*(?:(?:ei|hey|ok|o)\s+)?jarvis\b[\s,;:!.-]*", "", t)
    t = re.sub(r"[\s,]*\bjarvis\s*[.!?]*\s*$", "", t)
    t = re.sub(r"^\s*(?:por\s+favor|se\s+faz\s+favor)[\s,]+", "", t)
    t = re.sub(r"[\s,]*(?:por\s+favor|se\s+faz\s+favor|pra\s+mim|para\s+mim|ai)\s*[.!?]*\s*$", "", t)
    t = re.sub(r"[\s.!?…]+$", "", t)
    return re.sub(r"\s+", " ", t).strip()


# Aparelhos que não são o PC: a frase que os nomeia é de outro detector.
_OUTRO_APARELHO = re.compile(
    r"\b(?:tv|tevê|teve|televisao|televisor|iphone|celular|telemovel|telefone|coluna|alexa)\b")

_POUCO = r"(?:um\s+)?(?:pouco|pouquinho|poucochinho|bocado|bocadinho|tiquinho|nadinha)"
_MUITO = r"(?:bem|muito|bastante)"
_DO_PC = r"(?:\s+(?:do|no|ao)\s+(?:pc|computador|windows|portatil|notebook))?"
_OBJ_VOL = r"(?:o\s+)?(?:volume|som|audio)" + _DO_PC
# Imperativo E infinitivo: "ajusta o volume" e "ajustar o volume para 30"
# (a forma de quem lê uma lista de comandos, como na suite de QA a 25/11).
_POR = (r"(?:poe|ponha|por|coloca|coloque|colocar|mete|meta|meter|bota|botar|deixa|deixe"
        r"|deixar|ajusta|ajuste|ajustar|muda|mude|mudar|define|defina|definir)")

_NUMEROS = {"zero": 0, "cinco": 5, "dez": 10, "quinze": 15, "vinte": 20,
            "vinte e cinco": 25, "trinta": 30, "quarenta": 40, "cinquenta": 50,
            "sessenta": 60, "setenta": 70, "oitenta": 80, "noventa": 90, "cem": 100}
_NUM = r"(?P<n>\d{1,3}|" + "|".join(sorted(_NUMEROS, key=len, reverse=True)) + r")"
_ONDE = {"maximo": 100, "talo": 100, "tudo": 100, "minimo": 0, "meio": 50, "metade": 50}

_MUS = r"(?:musica|cancao|faixa|som|video)"
_SEP = r"(?:separador|aba|guia|tab)"
_ESTE = r"(?:est[ea]|ess[ea]|[oa])"
_TELA = r"(?:(?:a\s+|minha\s+)?tela|(?:o\s+|meu\s+)?ecra)"

# (tipo, padrão). Lida de cima para baixo; o primeiro que casa ganha.
PADROES: Tuple[Tuple[str, "re.Pattern"], ...] = tuple((tipo, re.compile(p)) for tipo, p in (
    # ------------------------------------------------------------ volume
    # Mudo: o DESFAZER vem antes, porque "tira o mudo" contém "mudo".
    ("tirar_mudo", r"(?:tira|tire|tirar|desativa|desliga|sai|sair)\s+(?:o\s+|do\s+|de\s+)?(?:mudo|silencio)" + _DO_PC
                   + r"|(?:volta|liga|ativa|reativa|poe|repoe)\s+o\s+(?:som|audio)" + _DO_PC
                   + r"|desmuta\w*(?:\s+o\s+(?:pc|computador|som))?|com\s+som"),
    ("mudo", r"(?:(?:" + _POR + r"|fica)\s+(?:o\s+(?:pc|computador|som|audio)\s+)?(?:em|no|a)\s+)?mudo" + _DO_PC
             + r"|(?:muta|mute|mutar|silencia|silenciar)(?:\s+o\s+(?:pc|computador|som|audio|volume))?" + _DO_PC
             + r"|(?:desliga|corta|tira|tirar)\s+o\s+(?:som|audio)" + _DO_PC + r"|sem\s+som"),
    ("volume_definir", r"(?:" + _POR + r"\s+)?(?:o\s+)?volume" + _DO_PC
                       + r"\s+(?:(?:a|em|para|pra|no|nos|ao|aos)\s+)?" + _NUM + r"\s*(?:%|por\s*cento)?"),
    ("volume_onde", r"(?:(?:" + _POR + r"|aumenta|sobe|baixa|abaixa)\s+)?(?:o\s+)?volume" + _DO_PC
                    + r"\s+(?:no|ao|para\s+o|pro|pra\s+o|a|em)\s+(?P<onde>maximo|talo|tudo|minimo|meio|metade)"
                    + r"|volume\s+(?P<onde2>maximo|minimo)"),
    ("volume_mais", r"(?:aumenta|aumente|aumentar|sobe|suba|subir|levanta|levante|eleva)\s+(?:(?P<p1>" + _POUCO
                    + r")\s+|(?P<m1>" + _MUITO + r")\s+)?" + _OBJ_VOL
                    + r"(?:\s+(?:(?P<p2>" + _POUCO + r")|(?P<m2>" + _MUITO + r")))?"
                    + r"|(?:" + _POR + r"\s+)?(?:o\s+(?:volume|som)\s+)?(?:(?P<p3>" + _POUCO + r")\s+|(?P<m3>"
                    + _MUITO + r")\s+)?mais\s+alto"
                    + r"|(?:o\s+)?(?:volume|som)\s+(?:mais\s+alto|para\s+cima|pra\s+cima)|mais\s+volume"),
    ("volume_menos", r"(?:baixa|baixe|baixar|abaixa|abaixe|abaixar|diminui|diminua|diminuir|reduz|reduza|reduzir"
                     r"|desce|desca|descer)\s+(?:(?P<p1>" + _POUCO + r")\s+|(?P<m1>" + _MUITO + r")\s+)?"
                     + _OBJ_VOL + r"(?:\s+(?:(?P<p2>" + _POUCO + r")|(?P<m2>" + _MUITO + r")))?"
                     + r"|(?:" + _POR + r"\s+)?(?:o\s+(?:volume|som)\s+)?(?:(?P<p3>" + _POUCO + r")\s+|(?P<m3>"
                     + _MUITO + r")\s+)?mais\s+baixo"
                     + r"|(?:o\s+)?(?:volume|som)\s+(?:mais\s+baixo|para\s+baixo|pra\s+baixo)|menos\s+volume"),

    # ------------------------------------------------------------ música
    ("o_que_toca", r"que\s+(?:musica|cancao|som)\s+(?:e\s+(?:est[ae]|ess[ae]|isto|isso)|e\s+que\s+(?:esta|ta)\s+"
                   r"(?:a\s+tocar|tocando)|(?:esta|ta)\s+(?:a\s+tocar|tocando))(?:\s+agora)?"
                   r"|o\s+que\s+(?:e\s+que\s+)?(?:esta|ta)\s+(?:a\s+tocar|tocando)(?:\s+agora)?(?:\s+no\s+(?:pc|spotify))?"
                   r"|qual\s+(?:e\s+)?(?:a\s+)?(?:musica|cancao)(?:\s+que\s+(?:esta|ta)\s+(?:a\s+tocar|tocando))?"
                   r"(?:\s+agora)?"
                   r"|(?:como\s+se\s+chama|qual\s+(?:e\s+)?o\s+nome\s+d)\w*\s+(?:est[ae]|ess[ae])\s+(?:musica|cancao)"
                   r"|quem\s+(?:e\s+que\s+)?canta\s+(?:isto|isso|esta\s+musica|essa\s+musica)"),
    ("musica_anterior", r"(?:a\s+)?(?:musica|cancao|faixa)\s+anterior"
                        r"|(?:volta|voltar|volte|retrocede|recua)\s+(?:a\s+|uma\s+|para\s+a\s+|pra\s+a\s+)?"
                        r"(?:musica|cancao|faixa)(?:\s+anterior)?"
                        r"|(?:poe|toca|coloca|mete)\s+a\s+(?:musica\s+)?anterior|a\s+anterior"),
    ("musica_proxima", r"(?:a\s+)?(?:proxima|seguinte)(?:\s+(?:musica|cancao|faixa))?"
                       r"|(?:musica|cancao|faixa)\s+seguinte"
                       r"|(?:passa|pula|salta|avanca|muda|troca)\s+(?:a\s+|de\s+|essa\s+|esta\s+)?(?:musica|cancao|faixa)"
                       r"|(?:poe|toca|coloca|mete)\s+a\s+(?:proxima|seguinte)(?:\s+(?:musica|cancao|faixa))?"
                       r"|next|skip"),
    ("musica_continuar", r"(?:continua|continuar|retoma|retomar|despausa|despausar)\s+(?:a\s+|o\s+)?"
                         r"(?:" + _MUS + r"|spotify|reproducao)"
                         r"|(?:volta|continua)\s+a\s+tocar|continua\s+tocando|despausa\w*|tira\s+(?:da|a)\s+pausa"
                         r"|(?:da|de|carrega\s+no|aperta\s+o)\s+play|play|retoma"
                         r"|(?:reproduz|reproduzir|reproduza|retomar)(?:\s+(?:a\s+|o\s+)?" + _MUS + r")?"),
    ("musica_pausar", r"(?:pausa|pausar|pause|pausa\s+ai|para|pare|parar|interrompe)\s+(?:a\s+|o\s+|essa\s+|esta\s+"
                      r"|este\s+|esse\s+)?(?:" + _MUS + r"|spotify|reproducao)"
                      r"|(?:" + _POR + r")\s+(?:a\s+(?:musica|cancao)\s+|o\s+(?:video|spotify)\s+)?em\s+pausa"
                      r"|pausa|pause|pausar"),

    # ------------------------------------------------------------ tema
    # Desligar o escuro É ligar o claro (e vice-versa): os "des-" primeiro.
    ("tema_claro", r"(?:desativa|desliga|tira|sai\s+do|sair\s+do)\s+(?:o\s+)?(?:modo|tema)\s+(?:escuro|noturno|dark)"
                   + _DO_PC +
                   r"|(?:(?:ativa|ativar|liga|ligar|" + _POR + r"|muda\s+(?:para|pro|pra)|volta\s+(?:para|pro|pra|ao)"
                   r"|passa\s+(?:para|pro|pra|ao))\s+)?(?:o\s+)?(?:modo|tema)\s+claro" + _DO_PC + r"|light\s+mode"),
    ("tema_escuro", r"(?:desativa|desliga|tira|sai\s+do|sair\s+do)\s+(?:o\s+)?(?:modo|tema)\s+claro" + _DO_PC +
                    r"|(?:(?:ativa|ativar|liga|ligar|" + _POR + r"|muda\s+(?:para|pro|pra)|volta\s+(?:para|pro|pra|ao)"
                    r"|passa\s+(?:para|pro|pra|ao))\s+)?(?:o\s+)?(?:modo|tema)\s+(?:escuro|dark)" + _DO_PC
                    + r"|dark\s+mode"),

    # ------------------------------------------------------------ navegador
    ("separador_fechar", r"(?:fecha|feche|fechar)\s+(?:" + _ESTE + r"\s+)?" + _SEP
                         + r"(?:\s+(?:atual|aberta|aberto|do\s+navegador))?"),
    ("separador_novo", r"(?:abre|abra|abrir|cria|crie|criar)(?:-me|\s+me)?\s+(?:(?:um|uma|outro|outra|o|a)\s+)?"
                       r"(?:(?:novo|nova)\s+)?" + _SEP + r"(?:\s+(?:novo|nova))?(?:\s+no\s+navegador)?"
                       r"|(?:um\s+|uma\s+)?(?:novo|nova)\s+" + _SEP),
    ("recarregar", r"(?:atualiza|atualizar|atualize|recarrega|recarregar|recarregue|refresca)\s+"
                   r"(?:a\s+|esta\s+|essa\s+)?(?:pagina|aba|separador|site)"),
    ("zoom_normal", r"(?:(?:poe|repoe|volta|voltar|reseta|restaura|deixa|tira|tirar)\s+(?:o\s+)?)?zoom\s+(?:normal|"
                    r"(?:a|em|para|no)\s+100\s*(?:%|por\s*cento)?|ao\s+normal|padrao|original)"
                    r"|(?:tira|tirar|tire)\s+o\s+zoom|(?:volta|voltar|poe|repoe)\s+(?:a\s+pagina\s+)?ao\s+tamanho\s+normal"
                    r"|tamanho\s+normal"),
    ("zoom_mais", r"(?:aumenta|aumente|aumentar|mais|da|de|faz|faca|poe)\s+(?:o\s+|um\s+|mais\s+)?zoom"
                  r"(?:\s+na\s+(?:pagina|tela|ecra))?"
                  r"|(?:amplia|amplie|ampliar)(?:\s+(?:a\s+)?(?:pagina|tela|ecra|letra|texto))?"
                  r"|(?:aumenta|aumente)\s+(?:a\s+letra|o\s+texto|as\s+letras)|zoom\s+in|aproxima"),
    ("zoom_menos", r"(?:diminui|diminua|diminuir|reduz|reduza|reduzir|menos|tira\s+um\s+pouco\s+(?:de|do))\s+"
                   r"(?:o\s+)?zoom(?:\s+na\s+(?:pagina|tela|ecra))?"
                   r"|(?:diminui|diminua|reduz)\s+(?:a\s+letra|o\s+texto|as\s+letras)|zoom\s+out|afasta"),
    ("pagina_topo", r"(?:vai|volta|sobe|ir)\s+(?:para|pro|pra|ao|ate\s+ao?)\s+(?:o\s+)?(?:topo|inicio)\s+da\s+pagina"
                    r"|(?:vai|sobe)\s+(?:para|pro|pra|ao)\s+(?:o\s+)?topo|topo\s+da\s+pagina"),
    ("pagina_fim", r"(?:vai|desce|ir)\s+(?:para|pro|pra|ao|ate\s+ao?)\s+(?:o\s+)?(?:fim|final|fundo)\s+da\s+pagina"
                   r"|fim\s+da\s+pagina|final\s+da\s+pagina"),
    ("pagina_baixo", r"(?:desce|desca|descer)(?:\s+(?:a|na)\s+(?:pagina|tela|ecra))?(?:\s+(?:um\s+)?"
                     r"(?:pouco|bocado|bocadinho|mais))?"
                     r"|(?:rola|rolar|role|scroll|anda|vai|passa)\s+(?:a\s+pagina\s+)?(?:para|pra)\s+baixo"
                     r"|pagina\s+(?:para|pra)\s+baixo|scroll\s+down"),
    ("pagina_cima", r"(?:sobe|suba|subir)(?:\s+(?:a|na)\s+(?:pagina|tela|ecra))?(?:\s+(?:um\s+)?"
                    r"(?:pouco|bocado|bocadinho|mais))?"
                    r"|(?:rola|rolar|role|scroll|anda|vai|passa)\s+(?:a\s+pagina\s+)?(?:para|pra)\s+cima"
                    r"|pagina\s+(?:para|pra)\s+cima|scroll\s+up"),
    ("voltar_atras", r"(?:volta|voltar|volte|vai|anda)\s+(?:para\s+tras|pra\s+tras|atras|a\s+pagina\s+anterior"
                     r"|(?:para|pra)\s+a\s+pagina\s+anterior|uma\s+pagina(?:\s+atras)?)"
                     r"|pagina\s+anterior|retrocede|recua"),

    # ------------------------------------------------------------ sistema
    ("estado", r"como\s+(?:e\s+que\s+)?(?:esta|ta|vai|anda)\s+o\s+(?:(?:meu|nosso)\s+)?"
               r"(?:pc|computador|sistema|portatil|notebook)(?:\s+agora)?"
               r"|(?:(?:qual\s+(?:e\s+)?o|me\s+da\s+o|da-me\s+o|diz(?:-me|\s+me)?\s+o)\s+)?"
               r"(?:estado|status|saude|desempenho)\s+do\s+(?:pc|computador|sistema)(?:\s+agora)?"
               r"|(?:qual\s+(?:e\s+)?o\s+)?uso\s+d[ae]\s+(?:cpu|processador|memoria|ram)"
               r"|como\s+(?:esta|ta|estao|tao)\s+(?:a\s+|o\s+)?(?:cpu|processador|memoria|ram)"
               r"(?:\s+e\s+a\s+(?:memoria|ram|cpu|gpu))?"),
    ("camera", r"(?:abre|abra|abrir|liga|ligue|ativa|inicia)\s+a\s+(?:app\s+(?:da\s+)?)?(?:camara|camera|webcam)"
               + _DO_PC),

    # ------------------------------------------------------------ sessão
    ("bloquear", r"(?:bloqueia|bloquear|bloqueie|tranca|trancar|tranque|trava|travar|trave)\s+(?:o\s+|a\s+)?"
                 r"(?:pc|computador|ecra|tela|sessao|windows|portatil|notebook)"),

    # ------------------------------------------------------------ ficheiros
    ("mostrar_na_pasta", r"(?:mostra|mostre|mostrar|abre|abra|abrir)(?:-me|\s+me|\s+lo|\s+la)?\s+"
                         r"(?:na\s+pasta|no\s+explorador|a\s+pasta|a\s+localizacao|onde\s+(?:ele\s+|ela\s+)?(?:esta|fica))"
                         r"(?:\s+(?:dele|dela|desse|deste|disso|disto|do\s+(?:arquivo|ficheiro|primeiro)"
                         r"|desse\s+(?:arquivo|ficheiro)|onde\s+(?:esta|fica)))?"
                         r"|onde\s+(?:e\s+que\s+)?(?:ele|ela|isso)\s+(?:esta|fica)"),
))


def _passos(m: "re.Match") -> int:
    """Quanto mexer: "um pouco" = 5 pontos, "muito" = 20, o resto 10."""
    grupos = m.groupdict()
    if any(grupos.get(k) for k in ("p1", "p2", "p3")):
        return 5
    if any(grupos.get(k) for k in ("m1", "m2", "m3")):
        return 20
    return 10


def detectar(texto: str) -> Optional[PedidoPC]:
    """A ordem ao PC, ou None (e o resto do JARVIS segue)."""
    t = _normalizar(texto)
    if not t or _OUTRO_APARELHO.search(t):
        return None
    for tipo, padrao in PADROES:
        m = padrao.fullmatch(t)
        if not m:
            continue
        if tipo == "volume_definir":
            bruto = m.group("n")
            n = int(bruto) if bruto.isdigit() else _NUMEROS[bruto]
            if n > 100:
                return None          # "volume a 300" é erro de transcrição, não ordem
            return PedidoPC("volume_definir", n)
        if tipo == "volume_onde":
            onde = m.group("onde") or m.group("onde2")
            return PedidoPC("volume_definir", _ONDE[onde])
        if tipo in ("volume_mais", "volume_menos"):
            return PedidoPC(tipo, _passos(m))
        return PedidoPC(tipo)
    return None


# Para a VPS (tools.pedido_do_pc): o que nomear na recusa "para X preciso do PC".
ROTULOS = {
    "volume": "mexer no volume do PC", "musica": "controlar a música do PC",
    "o_que_toca": "saber o que está a tocar no PC", "tema": "mudar o tema do Windows",
    "navegador": "controlar o navegador do PC", "bloquear": "bloquear o PC",
    "mostrar_na_pasta": "abrir pastas no PC", "estado": "ver o estado do PC",
    "camera": "abrir a câmara do PC", "cadeia": "controlar o PC",
}


def _grupo(tipo: str) -> str:
    if tipo in ("tirar_mudo", "mudo") or tipo.startswith("volume"):
        return "volume"
    if tipo.startswith("musica"):
        return "musica"
    if tipo.startswith("tema"):
        return "tema"
    if tipo in ("o_que_toca", "bloquear", "mostrar_na_pasta", "estado", "camera"):
        return tipo
    return "navegador"


def rotulo(texto: str) -> Optional[str]:
    """O rótulo da recusa da VPS, ou None se não é ordem ao PC.

    Sem `ferramentas` (na VPS estão desligadas): numa cadeia, "abre X" conta
    como passo pela forma, sem saber se X existe — para recusar basta saber
    que o pedido é do PC.
    """
    p = detectar(texto)
    if p is not None:
        return ROTULOS[_grupo(p.tipo)]
    passos = dividir_cadeia(texto, lambda seg: _ABRIR_SIMPLES.match(_normalizar(seg)) is not None)
    return ROTULOS["cadeia"] if passos else None


# ------------------------------------------------- cadeias de comandos
# "abre o Spotify e baixa o volume", "abre o Chrome, abre um separador novo e
# aumenta o zoom". Partir em "e"/vírgulas estragaria nomes com "e" ("abre o
# Tom e Jerry"), por isso a divisão só vale se TODOS os pedaços forem ordens
# reconhecidas — e, havendo várias divisões possíveis, a de menos pedaços.
# Uma frase que não se parte toda em ordens não é cadeia: segue o fluxo
# normal, inteira.
_SEPARADORES = re.compile(
    r"\s*[,;]\s*(?:e\s+)?(?:depois\s+)?|\s+e\s+(?:depois\s+)?|\s+(?:depois|a\s+seguir)\s+", re.I)
_ABRIR_SIMPLES = re.compile(r"(?:abre|abra|abrir|inicia|inicie|liga|ligue|executa|lanca)\s+\S.*")
MAX_PASSOS = 5


def dividir_cadeia(texto: str, e_abrir: Callable[[str], bool]) -> Optional[List[str]]:
    """Os pedaços da cadeia (2 ou mais), ou None se não é uma cadeia.

    `e_abrir(segmento)` diz se o pedaço é um "abre X" que se sabe executar —
    vem de fora porque depende do catálogo de apps do PC.
    """
    t = re.sub(r"^\s*(?:(?:ei|hey|ok|o)\s+)?jarvis\b[\s,;:!.-]*", "", texto or "", flags=re.I)
    t = re.sub(r"[\s.!?…]+$", "", t).strip()
    # "liga a TV e baixa o volume" é da TV (core/dispositivos.py), inteira.
    if _OUTRO_APARELHO.search(_normalizar(t)):
        return None
    cortes = [(m.start(), m.end()) for m in _SEPARADORES.finditer(t)]
    if not cortes or len(cortes) > 8:
        return None

    def valido(seg: str) -> bool:
        seg = seg.strip()
        if not seg:
            return False
        if detectar(seg) is not None:
            return True
        # Um "abre X" não engole a ordem seguinte: com um catálogo tolerante,
        # "Chrome, abre um separador novo" podia passar por nome de programa.
        # Vírgula nunca é parte de um nome falado, e o que vem depois de um
        # "e" interno, se for ordem ao PC, é outro passo.
        if re.search(r"[,;]", seg):
            return False
        for m in _SEPARADORES.finditer(seg):
            if detectar(seg[m.end():]) is not None:
                return False
        return e_abrir(seg)

    memo = {}

    def melhor(inicio: int, i_corte: int):
        """Menor divisão de t[inicio:] usando os cortes a partir de i_corte."""
        chave = (inicio, i_corte)
        if chave in memo:
            return memo[chave]
        resultado = [t[inicio:]] if valido(t[inicio:]) else None
        for j in range(i_corte, len(cortes)):
            a, b = cortes[j]
            if a <= inicio or not valido(t[inicio:a]):
                continue
            resto = melhor(b, j + 1)
            if resto is not None and (resultado is None or 1 + len(resto) < len(resultado)):
                resultado = [t[inicio:a]] + resto
        memo[chave] = resultado
        return resultado

    # A frase inteira não pode valer como UM pedaço: aí não é cadeia.
    melhor_divisao = None
    for j, (a, b) in enumerate(cortes):
        if not valido(t[:a]):
            continue
        resto = melhor(b, j + 1)
        if resto is not None and (melhor_divisao is None or 1 + len(resto) < len(melhor_divisao)):
            melhor_divisao = [t[:a]] + resto
    if melhor_divisao is None or len(melhor_divisao) > MAX_PASSOS:
        return None
    return [s.strip() for s in melhor_divisao]


# ------------------------------------------------- estado do PC
def _num(x: float, casas: int = 0) -> str:
    """Número falado à portuguesa: vírgula decimal, sem ".0"."""
    texto = f"{x:.{casas}f}".replace(".", ",")
    return texto[:-2] if texto.endswith(",0") else texto


def frase_estado(e: dict) -> str:
    """Uma frase curta: o que pesa primeiro (CPU, memória, GPU), depois o
    disco e a bateria. Um aviso só quando algo está mesmo no limite."""
    partes = [f"CPU a {_num(e['cpu'])}%",
              f"memória a {_num(e['ram'])}% de {_num(e['ram_total_gb'])} GB"]
    gpu = e.get("gpu")
    if gpu:
        partes.append(f"GPU a {_num(gpu['uso'])}%, com {_num(gpu['mem_usada_mb'] / 1024, 1)} de "
                      f"{_num(gpu['mem_total_mb'] / 1024)} GB de vídeo e {_num(gpu['temperatura'])} graus")
    partes.append(f"disco {e.get('disco_unidade', 'C:').rstrip(':')} com "
                  f"{_num(e['disco_livre_gb'])} GB livres")
    bat = e.get("bateria")
    if bat:
        partes.append(f"bateria a {_num(bat['pct'])}%" + (", na tomada" if bat["na_tomada"] else ""))
    texto = ", ".join(partes[:-1]) + " e " + partes[-1] + "."
    avisos = []
    if e["ram"] >= 90:
        avisos.append("a memória está quase cheia")
    if e["cpu"] >= 90:
        avisos.append("o processador está no limite")
    if e.get("disco_pct", 0) >= 95:
        avisos.append("o disco está quase cheio")
    if avisos:
        texto += " Atenção: " + " e ".join(avisos) + "."
    return texto[0].upper() + texto[1:]


# ------------------------------------------------- leitura do ecrã ("tela")
# "Resume esta página", "o que diz este erro?" e "explica o que está no ecrã"
# caem no caminho "ver a tela" que já existe (OCR + modelo). Ficam aqui, e não
# em tools.PADRAO_TELA, porque cada um leva uma INSTRUÇÃO diferente ao modelo:
# um resumo não é uma explicação de erro.
#
# FRONTEIRA COM O MODO DEBUG: "explica este erro" e "analisa o erro" já são
# do debug (tools.PADRAO_DEBUG, que lê o ficheiro aberto no editor) e corre
# antes. Aqui ficam as formas que falam do que está NO ECRÃ ("o que diz este
# erro?", "o que significa esta mensagem?"), que o debug não reconhece.
_RESUMIR = (r"(?:resume|resuma|resumir|resumes|sumariza|sumarize"
            r"|(?:me\s+)?(?:faz|faca|fazes|da|de)(?:-me|\s+me)?\s+um\s+resumo)")
_ALVO_RESUMO = (r"(?:d?(?:est|ess)[ae]|d?a)\s+(?:pagina|janela|site|artigo|texto|noticia|email|e-mail)"
                r"(?:\s+(?:aberta|aberto))?(?:\s+(?:na|da)\s+" + _TELA + r")?")
PADROES_TELA = tuple((tipo, re.compile(p)) for tipo, p in (
    ("resumo", _RESUMIR + r"\s+" + _ALVO_RESUMO
               + r"|" + _RESUMIR + r"\s+(?:d?o\s+)?que\s+(?:esta|tem|ha|aparece)\s+n[ao]\s+" + _TELA
               + r"|" + _RESUMIR + r"\s+(?:d[ao]\s+)?" + _TELA
               + r"|o\s+que\s+(?:e\s+que\s+)?diz\s+(?:est[ae]|ess[ae]|a)\s+(?:pagina|artigo|noticia|texto|email)"
               + r"|(?:le|leia|ler|lê)(?:-me|\s+me)?\s+(?:est[ae]|ess[ae]|a)\s+(?:pagina|artigo|noticia)"),
    ("erro", r"o\s+que\s+(?:e\s+que\s+)?(?:diz|quer\s+dizer|significa|e)\s+(?:d?(?:est|ess)[ea]|o|a)\s+"
             r"(?:erro|mensagem(?:\s+de\s+erro)?|aviso|alerta|popup|pop-up|janela\s+de\s+erro)"
             r"(?:\s+(?:na|da|no|do)\s+" + _TELA + r")?(?:\s+aqui)?"
             r"|que\s+erro\s+e\s+(?:este|esse)(?:\s+(?:na|no)\s+" + _TELA + r")?"
             r"|(?:explica|explique|explicar|traduz|traduza|le|leia)(?:-me|\s+me)?\s+(?:est|ess)[ea]\s+"
             r"(?:mensagem(?:\s+de\s+erro)?|aviso|alerta|popup|pop-up)"
             r"|(?:explica|explique)(?:-me|\s+me)?\s+o\s+erro\s+(?:que\s+(?:esta|aparece|apareceu)\s+)?"
             r"(?:n[ao]|d[ao])\s+" + _TELA
             # "explica o erro neste terminal" (QA Linux, 25/11): o erro numa
             # janela que não é "a tela" — terminal, consola, editor, página.
             + r"|(?:explica|explique|explicar)(?:-me|\s+me)?\s+(?:o|este|esse|aquele)\s+erro"
               r"(?:\s+que\s+(?:esta|aparece|apareceu))?\s+(?:n[ao]|d[ao]|nest[ea]|ness[ea]|dest[ea]|dess[ea])\s+"
               r"(?:terminal|consola|console|janela|pagina|editor|navegador|" + _TELA + r")"
             + r"|como\s+(?:e\s+que\s+)?(?:resolvo|corrijo|arrumo|conserto|resolve)\s+(?:est|ess)[ea]\s+"
               r"(?:erro|aviso|problema)(?:\s+(?:na|no)\s+" + _TELA + r")?"),
    ("explicar", r"(?:me\s+)?(?:explica|explique|explicar)(?:-me|\s+me)?\s+(?:o\s+)?que\s+(?:esta|ta|tem|ha|aparece)\s+n[ao]\s+"
                 + _TELA
                 + r"|(?:me\s+)?(?:explica|explique)(?:-me|\s+me)?\s+(?:est[ae]|ess[ae])\s+(?:pagina|janela|tela|ecra)"
                 + r"|o\s+que\s+e\s+(?:isto|isso)\s+n[ao]\s+" + _TELA),
    # PT-PT: tools.PADRAO_TELA só conhece "tela".
    ("ver", r"o\s+que\s+(?:tem|ha|esta|aparece)\s+n[oa]\s+(?:meu\s+|minha\s+)?(?:ecra|tela)"
            r"|(?:le|ler|leia|analisa|descreve)\s+(?:o\s+)?(?:meu\s+)?ecra"),
))


def pedido_de_tela(texto: str) -> Optional[str]:
    """"resumo" | "erro" | "explicar" | "ver", ou None."""
    t = _normalizar(texto)
    if not t:
        return None
    for tipo, padrao in PADROES_TELA:
        if padrao.fullmatch(t):
            return tipo
    return None


_INSTRUCOES_TELA = {
    "resumo": ("Faça um RESUMO curto do conteúdo principal da página ou janela: "
               "do que trata e os pontos que importam. Ignore menus, anúncios, "
               "separadores e barras do navegador."),
    "erro": ("Procure na tela a mensagem de erro ou aviso. Diga em palavras "
             "simples o que ela significa e o que fazer a seguir para resolver. "
             "Se não houver erro visível, diga isso — não invente."),
    "explicar": ("Explique em palavras simples o que está na tela: que programa "
                 "ou página é, e o que mostra de importante."),
}


def pergunta_para_tela(pergunta: str) -> str:
    """A pergunta que vai ao modelo, com a instrução do tipo de pedido.

    Só o que vai AO MODELO muda; a memória da conversa guarda a pergunta como
    foi dita.
    """
    instrucao = _INSTRUCOES_TELA.get(pedido_de_tela(pergunta) or "")
    return f"{pergunta}\n(INSTRUÇÃO: {instrucao})" if instrucao else pergunta


# ------------------------------------------------- o que está a tocar
@dataclass
class Tocando:
    app: str
    titulo: str = ""
    artista: str = ""
    pausado: bool = False
    # Da sessão multimédia: "a tocar" é certo. Pelo título de um separador,
    # o YouTube só se sabe ABERTO.
    da_sessao: bool = False

    def frase(self) -> str:
        if self.pausado and self.titulo:
            # Vindo da sessão multimédia, a pausa sabe O QUE está parado.
            de = f", de {self.artista}" if self.artista else ""
            return f"Em pausa no {self.app}: {self.titulo}{de}."
        if self.pausado:
            return f"O {self.app} está em pausa."
        if self.app == "YouTube" and not self.da_sessao:
            return f"No YouTube está aberto: {self.titulo}."
        if self.artista:
            return f"Está a tocar {self.titulo}, de {self.artista}."
        return f"Está a tocar {self.titulo}, no {self.app}."


# Janelas auxiliares que qualquer programa tem e não dizem nada.
_TITULOS_AUXILIARES = re.compile(r"^(?:default ime|msctfime ui|gdi\+ window.*|.*\.exe\)?)$", re.I)
_SPOTIFY_PARADO = re.compile(r"^spotify(?:\s+(?:premium|free))?$", re.I)
_NAVEGADORES = ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
                "vivaldi.exe", "arc.exe", "opera_gx.exe")
_SUFIXO_NAVEGADOR = re.compile(
    # O pedaço do meio é o perfil do Edge ("Pessoal"), nunca o "YouTube".
    r"\s+(?:-|—)\s+(?:(?!youtube)[^-—]+\s+(?:-|—)\s+)?(?:google chrome|microsoft​?\s*edge|mozilla firefox|brave|opera|"
    r"vivaldi|arc)\s*$", re.I)


def interpretar_tocando(janelas: Sequence[Tuple[str, str]]) -> Optional[Tocando]:
    """Lê "o que está a tocar" dos títulos das janelas (processo, título).

    Spotify: o título da janela É a música, "Artista - Música"; parado, é só
    "Spotify Premium" (ou "Spotify Free"). YouTube no navegador: só o
    separador ATIVO aparece no título — e aberto não quer dizer a tocar, por
    isso a frase diz "aberto". A tocar ganha de pausado, Spotify de YouTube.
    """
    spotify_pausado = None
    youtube = vlc = None
    for processo, titulo in janelas:
        proc = (processo or "").lower()
        titulo = (titulo or "").strip()
        if not titulo or _TITULOS_AUXILIARES.match(titulo):
            continue
        if proc == "spotify.exe":
            if _SPOTIFY_PARADO.match(titulo):
                spotify_pausado = Tocando(app="Spotify", pausado=True)
                continue
            if " - " in titulo:
                artista, musica = titulo.split(" - ", 1)
                return Tocando(app="Spotify", titulo=musica.strip(), artista=artista.strip())
            # Podcast ou anúncio: título sem "artista - ".
            return Tocando(app="Spotify", titulo=titulo)
        if proc in _NAVEGADORES and youtube is None:
            sem_nav = _SUFIXO_NAVEGADOR.sub("", titulo)
            m = re.match(r"^(?:\(\d+\)\s*)?(?P<t>.+?)\s+-\s+YouTube(?:\s+Music)?$", sem_nav)
            if m:
                youtube = Tocando(app="YouTube", titulo=m.group("t").strip())
        if proc == "vlc.exe" and vlc is None and titulo.lower().endswith("- vlc media player"):
            nome = titulo[: -len("- vlc media player")].strip(" -")
            if nome:
                vlc = Tocando(app="VLC", titulo=Path(nome).stem)
    return youtube or vlc or spotify_pausado


# ============================================================== execução
# Painel do próprio JARVIS: é um separador "J.A.R.V.I.S" num navegador. Com
# ele em foco, "fecha este separador" fecharia o painel, e "desce a página"
# rolaria a conversa — nunca é isso que se quer pedir em voz alta.
_PAINEL = re.compile(r"j\.?a\.?r\.?v\.?i\.?s", re.I)
_TERMINAIS = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS",
              "PseudoConsoleWindow", "mintty", "VirtualConsoleClass")

# Que teclas cada ordem de janela usa (adapters/sistema.py tem os códigos).
def _teclas(tipo: str):
    from adapters import sistema as s

    return {
        "separador_novo": (s.VK_CONTROL, s.VK_T),
        "separador_fechar": (s.VK_CONTROL, s.VK_W),
        "recarregar": (s.VK_F5,),
        "zoom_mais": (s.VK_CONTROL, s.VK_ADD),
        "zoom_menos": (s.VK_CONTROL, s.VK_SUBTRACT),
        "zoom_normal": (s.VK_CONTROL, s.VK_0),
        "pagina_baixo": (s.VK_NEXT,),
        "pagina_cima": (s.VK_PRIOR,),
        "pagina_topo": (s.VK_CONTROL, s.VK_HOME),
        "pagina_fim": (s.VK_CONTROL, s.VK_END),
        "voltar_atras": (s.VK_MENU, s.VK_LEFT),
    }[tipo]


_FRASES_JANELA = {
    "separador_novo": "Abri um separador novo.",
    "separador_fechar": "Fechei o separador.",
    "recarregar": "Recarreguei a página.",
    "zoom_mais": "Aumentei o zoom.",
    "zoom_menos": "Diminuí o zoom.",
    "zoom_normal": "Zoom de volta ao normal.",
    "pagina_baixo": "Pronto.",
    "pagina_cima": "Pronto.",
    "pagina_topo": "Voltei ao topo da página.",
    "pagina_fim": "Fui ao fim da página.",
    "voltar_atras": "Voltei à página anterior.",
}
# Só num navegador: Ctrl+W noutro programa fecha o documento (o Word, o
# VS Code), e Ctrl+T no Word é "recuo deslocado". Alt+Esquerda também vale
# no Explorador.
_SO_NAVEGADOR = {"separador_novo", "separador_fechar"}
_NAVEGADOR_OU_EXPLORADOR = {"voltar_atras"}

_FRASES_MUSICA = {"musica_pausar": "Pausei.", "musica_continuar": "A continuar.",
                  "musica_proxima": "Próxima.", "musica_anterior": "Música anterior."}

URI_CAMERA = "microsoft.windows.camera:"

# Passos que não entram numa cadeia sem um "sim": fechar um separador perde o
# que lá estava, e bloquear o PC corta o resto da sessão. Pedidos SOZINHOS
# não pedem confirmação (a ordem é explícita e curta); numa cadeia, a ordem
# destrutiva vem colada a outras e pode ter sido mal transcrita.
DESTRUTIVOS = {"separador_fechar": "fechar o separador", "bloquear": "bloquear o PC"}
SIM = {"sim", "confirmo", "confirmado", "pode", "pode sim", "isso", "isso mesmo",
       "ok", "claro", "faz", "pode fazer", "sim pode"}
NAO = {"nao", "cancela", "cancelar", "deixa", "esquece", "nao faz", "deixa estar"}
JANELA_CONFIRMACAO_S = 60.0


class Recusa(Exception):
    """Um passo que não aconteceu, com a frase que diz porquê."""


@dataclass
class Passo:
    """Um pedaço de cadeia: uma ordem ao PC ou um "abre X" do catálogo."""
    texto: str
    pedido: Optional[PedidoPC] = None
    abrir: str = ""                # alvo, quando é para abrir um programa


class ControloPC:
    """Executa as ordens ao PC. Nunca levanta: devolve sempre a frase a falar."""

    def __init__(self, seguranca=None, sistema=None, ferramentas=None,
                 dormir: Optional[Callable[[float], None]] = None,
                 relogio: Optional[Callable[[], float]] = None, media=None):
        import time

        self.seguranca = seguranca
        self.ferramentas = ferramentas       # core.tools.Ferramentas (raízes, abrir, último achado)
        if sistema is None:
            from adapters.sistema import Sistema

            sistema = Sistema()
        self.sistema = sistema
        # A sessão multimédia do Windows (adapters/media.py): qualquer leitor,
        # com pausa e botões a sério. O título das janelas fica de recuo.
        if media is None:
            from adapters.media import leitor_padrao

            media = leitor_padrao()
        self.media = media
        self._dormir = dormir or time.sleep
        self._relogio = relogio or time.monotonic
        self._pendente: Optional[Tuple[List[Passo], float]] = None

    # --------------------------------------------------------- entrada
    def tratar(self, texto: str) -> Optional[str]:
        """A resposta a falar, ou None se a frase não é ordem ao PC."""
        if self._pendente is not None:
            resposta = self._responder_confirmacao(texto)
            if resposta is not None:
                return resposta
        pedido = detectar(texto)
        if pedido is not None:
            return self.executar(pedido)
        passos = self.cadeia(texto)
        if passos is None:
            return None
        destrutivos = [DESTRUTIVOS[p.pedido.tipo] for p in passos
                       if p.pedido is not None and p.pedido.tipo in DESTRUTIVOS]
        if destrutivos:
            self._pendente = (passos, self._relogio())
            return (f"Isso inclui {' e '.join(destrutivos)}. Confirma? "
                    f"Diga sim para eu fazer tudo, ou não para cancelar.")
        return self._executar_cadeia(passos)

    def executar(self, pedido: PedidoPC) -> str:
        return self.executar_passo(pedido)[1]

    def executar_passo(self, pedido: PedidoPC) -> Tuple[bool, str]:
        """(fez?, frase). "Já está em mudo" conta como feito: o estado pedido
        é o estado em que o PC ficou."""
        capacidade = ("mudar_tema" if pedido.tipo.startswith("tema")
                      else "abrir_app" if pedido.tipo in ("mostrar_na_pasta", "camera")
                      else "controlar_pc")
        if self.seguranca is not None:
            pode, motivo = self.seguranca.permite(capacidade)
            if not pode:
                return False, motivo
        try:
            return True, self._executar(pedido)
        except Recusa as exc:
            return False, str(exc)
        except Exception as exc:
            return False, f"Não consegui: {exc}."

    def _executar(self, p: PedidoPC) -> str:
        t = p.tipo
        if t in ("volume_mais", "volume_menos", "volume_definir", "mudo", "tirar_mudo"):
            return self._volume(p)
        if t == "o_que_toca":
            return self._o_que_toca()
        if t.startswith("musica"):
            return self._musica(t)
        if t in ("tema_escuro", "tema_claro"):
            return self._tema(claro=(t == "tema_claro"))
        if t == "bloquear":
            if not self.sistema.bloquear():
                raise Recusa("Não consegui bloquear o PC.")
            return "A bloquear o PC."
        if t == "estado":
            return frase_estado(self.sistema.estado())
        if t == "camera":
            self.sistema.abrir_uri(URI_CAMERA)
            return "Abri a câmara."
        if t == "mostrar_na_pasta":
            return self._mostrar_ultimo()
        return self._janela(t)

    # --------------------------------------------------------- cadeias
    def _alvo_abrir(self, segmento: str) -> str:
        """O alvo de um "abre X" que o PC sabe abrir, ou ""."""
        f = self.ferramentas
        if f is None or not getattr(getattr(f, "cfg", None), "apps", None):
            return ""
        if not f.cfg.apps.habilitada:
            return ""
        from core.tools import PADRAO_ABRIR

        m = PADRAO_ABRIR.match(segmento or "")
        if not m:
            return ""
        alvo = m.group(1).strip()
        catalogo = getattr(f, "catalogo", None)
        if catalogo is not None and catalogo.resolver(alvo) is not None:
            return alvo
        from adapters.tools import resolver_alvo

        tipo, _ = resolver_alvo(alvo, f.cfg.apps.permitidos, f.cfg.sites)
        return alvo if tipo is not None else ""

    def cadeia(self, texto: str) -> Optional[List[Passo]]:
        """Os passos da cadeia, ou None se a frase não é uma cadeia."""
        pedacos = dividir_cadeia(texto, lambda seg: bool(self._alvo_abrir(seg)))
        if not pedacos:
            return None
        passos = []
        for seg in pedacos:
            pedido = detectar(seg)
            passos.append(Passo(seg, pedido=pedido) if pedido is not None
                          else Passo(seg, abrir=self._alvo_abrir(seg)))
        return passos

    def _responder_confirmacao(self, texto: str) -> Optional[str]:
        passos, quando = self._pendente
        self._pendente = None
        if self._relogio() - quando > JANELA_CONFIRMACAO_S:
            return None                      # esquecida: a frase segue como nova
        t = _normalizar(texto)
        if t in SIM:
            return self._executar_cadeia(passos)
        if t in NAO or t.startswith("nao "):
            return "Está bem, não fiz nada."
        return None      # outra conversa: a cadeia cai, sem executar às cegas

    def _executar_cadeia(self, passos: List[Passo]) -> str:
        """Um a um, PARANDO no primeiro que falhar — continuar depois de "não
        consegui abrir o Chrome" mandaria o Ctrl+T para outra janela."""
        feitos: List[str] = []
        for i, passo in enumerate(passos):
            if passo.pedido is not None:
                ok, frase = self.executar_passo(passo.pedido)
            else:
                ok, frase = self._abrir_passo(passo, seguinte=passos[i + 1] if i + 1 < len(passos) else None)
            if not ok:
                motivo = frase.rstrip(".")
                if not feitos:
                    return f"Não fiz nada: em '{passo.texto}', {_minuscula(motivo)}."
                return (" ".join(feitos) + f" Mas parei em '{passo.texto}': "
                        f"{_minuscula(motivo)}.")
            feitos.append(frase if frase.endswith((".", "!", "?")) else frase + ".")
        return " ".join(feitos)

    def _abrir_passo(self, passo: Passo, seguinte: Optional[Passo]) -> Tuple[bool, str]:
        from core.tools import NOME_ABRIR

        antes = self.sistema.janela_em_foco() if seguinte is not None else None
        r = self.ferramentas.executar(NOME_ABRIR, {"alvo": passo.abrir})
        if not r.get("ok"):
            return False, r.get("texto") or "não abriu"
        if seguinte is not None and seguinte.pedido is not None and seguinte.pedido.tipo in _FRASES_JANELA:
            self._esperar_janela_nova(antes)
        return True, r.get("texto") or f"Abri o {passo.abrir}."

    def _esperar_janela_nova(self, antes, prazo_s: float = 6.0) -> None:
        """O passo seguinte tecla na janela EM FOCO: tem de ser a que acabou
        de abrir, não a de antes. Espera o foco mudar (abrir_app já põe a
        janela nova à frente) e dá-lhe meio segundo para aceitar teclas."""
        fim = self._relogio() + prazo_s
        while self._relogio() < fim:
            agora = self.sistema.janela_em_foco()
            if antes is None or (agora.titulo, agora.processo) != (antes.titulo, antes.processo):
                break
            self._dormir(0.2)
        self._dormir(0.5)

    # --------------------------------------------------------- volume
    def _volume(self, p: PedidoPC) -> str:
        atual = self.sistema.volume()
        if atual is None:
            return self._volume_por_teclas(p)
        nivel, mudo = atual
        if p.tipo == "mudo":
            if mudo:
                return "O PC já está em mudo."
            if not self.sistema.definir_mudo(True):
                raise Recusa("Não consegui pôr em mudo.")
            return "Pus o PC em mudo."
        if p.tipo == "tirar_mudo":
            if not mudo:
                return f"O som já está ligado, no {nivel}."
            if not self.sistema.definir_mudo(False):
                raise Recusa("Não consegui tirar o mudo.")
            return f"Tirei o mudo. O volume está no {nivel}."
        if p.tipo == "volume_definir":
            alvo = int(p.valor or 0)
        else:
            delta = int(p.valor or 10)
            alvo = nivel + delta if p.tipo == "volume_mais" else nivel - delta
        alvo = max(0, min(100, alvo))
        if alvo == nivel and p.tipo != "volume_definir":
            limite = "máximo" if p.tipo == "volume_mais" else "mínimo"
            return f"O volume já está no {limite}."
        if not self.sistema.definir_volume(alvo):
            return self._volume_por_teclas(p)
        # Subir o volume de um PC em mudo não se ouviria: tira-se o mudo junto,
        # como as teclas de volume do teclado fazem.
        if mudo and alvo > 0 and p.tipo != "volume_menos":
            self.sistema.definir_mudo(False)
        return f"Volume no {alvo}." if alvo < 100 else "Volume no máximo."

    def _volume_por_teclas(self, p: PedidoPC) -> str:
        """Plano B sem a API de áudio: VK_VOLUME_UP/DOWN, 2 pontos cada.

        Para um nível exato, desce-se tudo até 0 (50 teclas) e sobe-se até o
        alvo — é a única referência conhecida sem ler o volume. O mudo é um
        interruptor às cegas; "tira o mudo" usa sobe+desce, que tira o mudo
        sem mudar o nível (as teclas de volume desmutam no Windows).
        """
        from adapters import sistema as s

        if p.tipo == "mudo":
            self.sistema.teclar(s.VK_VOLUME_MUTE)
            return "Carreguei no mudo."
        if p.tipo == "tirar_mudo":
            self.sistema.teclar(s.VK_VOLUME_UP)
            self.sistema.teclar(s.VK_VOLUME_DOWN)
            return "Tirei o mudo."
        if p.tipo == "volume_definir":
            alvo = max(0, min(100, int(p.valor or 0)))
            self.sistema.repetir(s.VK_VOLUME_DOWN, 100 // s.PONTOS_POR_TECLA)
            self.sistema.repetir(s.VK_VOLUME_UP, alvo // s.PONTOS_POR_TECLA)
            return f"Volume no {alvo}."
        vezes = max(1, int(p.valor or 10) // s.PONTOS_POR_TECLA)
        vk = s.VK_VOLUME_UP if p.tipo == "volume_mais" else s.VK_VOLUME_DOWN
        self.sistema.repetir(vk, vezes)
        return "Aumentei o volume." if p.tipo == "volume_mais" else "Baixei o volume."

    # --------------------------------------------------------- música
    def _sessao(self):
        """O estado da sessão multimédia, ou None (sem sessão, ou o leitor
        falhou — e aí vale o recuo pelos títulos)."""
        try:
            return self.media.ler()
        except Exception:
            return None

    def _o_que_toca(self) -> str:
        estado = self._sessao()
        if estado is not None and estado.titulo:
            tocando = Tocando(app=estado.app or "leitor", titulo=estado.titulo,
                              artista=estado.artista, pausado=not estado.a_tocar,
                              da_sessao=True)
        else:
            tocando = interpretar_tocando(self.sistema.titulos_de_janelas())
        if tocando is None:
            return "Não vejo nada a tocar no PC."
        return tocando.frase()

    def _musica_pela_sessao(self, tipo: str) -> Optional[str]:
        """A sessão sabe o estado de verdade: "pausa" é PAUSAR e "continua" é
        TOCAR, nunca o interruptor às cegas. None = sem sessão, ou a app
        recusou o comando — segue-se para as teclas multimédia."""
        estado = self._sessao()
        if estado is None:
            return None
        if tipo == "musica_pausar":
            if not estado.a_tocar:
                return "A música já está em pausa."
            acao = "pausar"
        elif tipo == "musica_continuar":
            if estado.a_tocar:
                return f"Já está a tocar {estado.titulo}."
            acao = "tocar"
        else:
            acao = "seguinte" if tipo == "musica_proxima" else "anterior"
        try:
            feito = self.media.controlar(acao)
        except Exception:
            feito = False
        return _FRASES_MUSICA[tipo] if feito else None

    def _musica(self, tipo: str) -> str:
        from adapters import sistema as s

        pela_sessao = self._musica_pela_sessao(tipo)
        if pela_sessao is not None:
            return pela_sessao
        # Sem sessão multimédia: teclas. O play/pausa é um INTERRUPTOR:
        # carregar nele com a música já parada pô-la-ia a tocar. Quando o
        # único leitor conhecido é o Spotify e o título diz o estado,
        # respeita-se o pedido em vez de alternar.
        if tipo in ("musica_pausar", "musica_continuar"):
            tocando = interpretar_tocando(self.sistema.titulos_de_janelas())
            if tocando is not None and tocando.app == "Spotify":
                if tipo == "musica_pausar" and tocando.pausado:
                    return "A música já está em pausa."
                if tipo == "musica_continuar" and not tocando.pausado:
                    return f"Já está a tocar {tocando.titulo}."
        vk = {"musica_pausar": s.VK_MEDIA_PLAY_PAUSE, "musica_continuar": s.VK_MEDIA_PLAY_PAUSE,
              "musica_proxima": s.VK_MEDIA_NEXT, "musica_anterior": s.VK_MEDIA_PREV}[tipo]
        self.sistema.teclar(vk)
        return _FRASES_MUSICA[tipo]

    # --------------------------------------------------------- tema
    def _tema(self, claro: bool) -> str:
        nome = "claro" if claro else "escuro"
        if self.sistema.tema_claro() is claro:
            return f"O {_NOME_SO} já está no modo {nome}."
        self.sistema.definir_tema(claro)
        return f"Pronto, modo {nome}."

    # --------------------------------------------------------- janela em foco
    def _janela(self, tipo: str) -> str:
        foco = self.sistema.janela_em_foco()
        if not foco.titulo and not foco.processo:
            raise Recusa("Não há nenhuma janela em foco para eu controlar.")
        if _PAINEL.search(foco.titulo or ""):
            raise Recusa("O painel do JARVIS é que está em foco. Clique na janela "
                         "que quer controlar e peça de novo.")
        if foco.classe in _TERMINAIS:
            raise Recusa("Num terminal não carrego atalhos: ponha o foco noutra janela.")
        proc = (foco.processo or "").lower()
        if tipo in _SO_NAVEGADOR and proc not in _NAVEGADORES:
            raise Recusa("A janela em foco não é um navegador, por isso não mexo nos separadores.")
        if tipo in _NAVEGADOR_OU_EXPLORADOR and proc not in _NAVEGADORES + ("explorer.exe",):
            raise Recusa("A janela em foco não é um navegador.")
        self.sistema.teclar(*_teclas(tipo))
        return _FRASES_JANELA[tipo]

    # --------------------------------------------------------- ficheiros
    def _raizes(self) -> List[str]:
        if self.ferramentas is not None and hasattr(self.ferramentas, "_raizes"):
            return list(self.ferramentas._raizes())
        from adapters.arquivos import raizes_padrao

        return raizes_padrao()

    def mostrar_na_pasta(self, caminho: str) -> Tuple[bool, str]:
        """Abre o Explorador com `caminho` selecionado — só dentro das raízes
        permitidas da busca, pela mesma fronteira de privacidade dela."""
        from adapters.arquivos import _dentro_das_raizes

        if not caminho:
            return False, "não sei de que arquivo"
        if not _dentro_das_raizes(caminho, self._raizes()):
            return False, "esse arquivo está fora das pastas permitidas"
        if not Path(caminho).exists():
            return False, "o arquivo já não existe"
        self.sistema.mostrar_no_explorador(str(Path(caminho)))
        return True, Path(caminho).name

    def selecionar_achado(self, caminho: str) -> str:
        """Depois de "encontra o meu currículo": a frase a acrescentar ("" se
        não deu). Passa pelo portão como abrir um programa."""
        if self.seguranca is not None and not self.seguranca.permite("abrir_app")[0]:
            return ""
        try:
            ok, _ = self.mostrar_na_pasta(caminho)
        except Exception:
            return ""
        return " Abri a pasta com o primeiro selecionado." if ok else ""

    def _mostrar_ultimo(self) -> str:
        ultimos = list(getattr(self.ferramentas, "ultimos_arquivos", None) or [])
        if not ultimos:
            raise Recusa("Ainda não procurei nenhum arquivo. Diga, por exemplo: "
                         "encontra o meu currículo.")
        ok, msg = self.mostrar_na_pasta(ultimos[0])
        if not ok:
            raise Recusa(f"Não consegui: {msg}.")
        return f"Abri a pasta com o {msg.replace('_', ' ')} selecionado."


def _minuscula(texto: str) -> str:
    return texto[:1].lower() + texto[1:] if texto else texto
