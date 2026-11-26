# -*- coding: utf-8 -*-
"""Ditado polido: o que o Whisper ouviu, pronto para colar numa caixa de texto.

O Whisper transcreve a FALA, e a fala não é texto escrito. Quem dita hesita
("hum", "é…"), corrige-se a meio ("às 5, na verdade, às 6"), dita a própria
pontuação ("vírgula", "nova linha") e esquece-se de começar com maiúscula.
Colar isso tal e qual obriga a editar tudo à mão depois — e então ditar não
poupou nada.

Este módulo é PURO (só texto, sem modelo, sem teclado): tudo o que faz pode
ser provado num teste, frase a frase. As passagens, nesta ordem:

    0. dicionário   — o que o Whisper ouve mal e a pessoa sabe escrever
                      ("jarvis" -> "JARVIS", nomes próprios)
       snippets     — "insere o meu email" -> o texto guardado, tal e qual
       endereços    — "tiago arroba gmail ponto com" -> "tiago@gmail.com",
                      "www ponto jarvis ponto pt barra ajuda"
    1. muletas      — "hum", "éé", "tipo assim," no início, "né" no fim
    2. comandos     — "vírgula", "ponto final", "nova linha", "tópico",
                      "lista numerada", "abre aspas", "apaga isso"…
       listas       — "número um … número dois …", "primeiro, … segundo, …"
                      e "lista numerada" -> "1. … 2. …"
    3. correções    — "X, na verdade, Y" / "X, não, quero dizer, Y": o Y
                      substitui o X
    4. acabamento   — espaços, maiúscula no início das frases, ponto final,
                      e o ESTILO da janela que recebe o texto (casual no
                      WhatsApp, formal no Outlook, código no VS Code)

TRÊS NÍVEIS (`atalhos.nivel`): "exato" cola o que o Whisper ouviu; "limpo"
aplica as passagens acima; "polido" junta-lhes uma passagem do modelo local
que recua para o "limpo" se o modelo falhar, demorar ou mexer num URL, email,
número ou caminho — e, quando o ditado é claramente uma receita, checklist
ou procedimento, pede-lhe que o arrume em linhas, com a mesma vigia.

Tudo vale SÓ dentro da mesma fala: "apaga isso" apaga o que se disse antes
dele nesta fala, nunca o que já foi colado — apagar texto já colado exigiria
teclar Backspace às cegas na janela em foco, e o teclado deste projeto nunca
tecla teclas de controlo.

A REGRA QUE MANDA EM TODAS: NA DÚVIDA, NÃO MEXE. Um "hum" que fica é feio; um
"é" verbo que some estraga a frase ("isso é… complicado" não pode virar "isso
complicado"). Por isso cada regra tem a sua guarda — "dois pontos" depois de
"ganhou" é placar, não pontuação; "na verdade" no início da frase é jeito de
falar, não correção — e os testes guardam sobretudo os casos que NÃO mudam.

A passagem opcional pelo modelo (`polir(..., gerar=...)`) só acerta pontuação
e acentos, e é vigiada por `correcao_aceitavel` (core/mensagens.py): se o
modelo trocar uma palavra que seja, fica a versão determinística.
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

# ------------------------------------------------------------------ tokens
# Uma PALAVRA pode ter pontuação por dentro ("6:00", "3,5", "e-mail",
# "site.pt", "R$", "50%"): o que separa tokens é a pontuação colada a um
# espaço ou ao fim. Sem isto, "às 6:00" virava "às 6: 00" no acabamento.
_SEP = r"\s,.;:!?…()\"“”«»"
_TOKEN = re.compile(rf"[^{_SEP}]+(?:[.,:][^{_SEP}]+)*|\.{{2,}}|…|[,.;:!?()\"“”«»]")

FIM_DE_FRASE = {".", "!", "?"}
# Pontuação que cola na palavra de trás.
FECHA = {",", ".", ";", ":", "!", "?", "...", ")", "”", "»"}
ABRE = {"(", "“", "«"}
RETICENCIAS = {"...", "…"}


@dataclass
class _T:
    """Um pedaço do texto. `k`: "w" palavra, "p" pontuação, e as marcas
    estruturais que os comandos criam: "nl" nova linha, "par" parágrafo,
    "bul" tópico, "aq"/"fq" abre e fecha aspas; e "lit", texto de um snippet
    que sai TAL E QUAL (sem maiúscula, sem ponto, sem regra nenhuma)."""
    t: str
    k: str

    @property
    def n(self) -> str:
        """Forma de comparar: minúsculas e sem acento."""
        return _sem_acento(self.t) if self.k == "w" else self.t


def _sem_acento(t: str) -> str:
    sem = unicodedata.normalize("NFKD", t or "")
    return "".join(c for c in sem if not unicodedata.combining(c)).lower()


def _tokens(texto: str) -> List[_T]:
    saida = []
    for m in _TOKEN.finditer(texto):
        t = m.group(0)
        if t == "…" or t.startswith(".."):
            saida.append(_T("...", "p"))
        elif re.fullmatch(r"[,.;:!?()\"“”«»]", t):
            saida.append(_T(t, "p"))
        else:
            saida.append(_T(t, "w"))
    return saida


def _e_fronteira(tk: _T) -> bool:
    """Fecha uma frase: o que vem depois começa outra. "num" é o item de
    uma lista numerada e "lnum" a ordem "lista numerada" (ver `_numerar`)."""
    return (tk.k in ("nl", "par", "bul", "num", "lnum")
            or (tk.k == "p" and tk.t in FIM_DE_FRASE))


def _inicio_de_frase(saida: Sequence[_T]) -> bool:
    """Nada dito ainda nesta frase (aspas e parênteses abertos não contam)."""
    for tk in reversed(saida):
        if tk.k == "aq" or (tk.k == "p" and tk.t in ABRE | {'"'}):
            continue
        return _e_fronteira(tk)
    return True


def _proxima_palavra(toks: Sequence[_T], i: int) -> Optional[_T]:
    while i < len(toks):
        if toks[i].k == "w":
            return toks[i]
        if _e_fronteira(toks[i]):
            return None
        i += 1
    return None


# ===================================================== 0. dicionário e snippets
ARTIGOS = {"o", "a", "os", "as"}
# "insere o meu email", "escreve a minha morada". Sem um destes verbos, o
# snippet só vale quando é a fala INTEIRA: "o meu email mudou" é uma frase.
GATILHOS_SNIPPET = {"insere", "insira", "inserir", "escreve", "escreva", "escrever"}


def _chave(texto: str) -> Tuple[str, ...]:
    """"O meu Email" -> ("meu", "email"): sem acento, sem artigo à frente."""
    palavras = [t.n for t in _tokens(texto) if t.k == "w"]
    if len(palavras) > 1 and palavras[0] in ARTIGOS:
        palavras = palavras[1:]
    return tuple(palavras)


def _aplicar_dicionario(toks: List[_T], dicionario: Mapping[str, str]) -> List[_T]:
    """Troca o que o Whisper ouve mal pela grafia da pessoa ("jarvis" ->
    "JARVIS", "da vi" -> "Tiago"). Sem modelo: uma tabela, palavra a palavra."""
    entradas = sorted(((_chave_exata(k), v) for k, v in dicionario.items() if k and v),
                      key=lambda e: -len(e[0]))
    entradas = [(k, v) for k, v in entradas if k]
    if not entradas:
        return toks
    saida: List[_T] = []
    i = 0
    while i < len(toks):
        for chave, valor in entradas:
            n = len(chave)
            pedaco = toks[i:i + n]
            if len(pedaco) == n and all(t.k == "w" and t.n == p for t, p in zip(pedaco, chave)):
                saida.append(_T(valor, "w"))
                i += n
                break
        else:
            saida.append(toks[i])
            i += 1
    return saida


def _chave_exata(texto: str) -> Tuple[str, ...]:
    """Como `_chave`, mas sem tirar o artigo: no dicionário, "a" é palavra."""
    return tuple(t.n for t in _tokens(texto) if t.k == "w")


def _aplicar_snippets(toks: List[_T], snippets: Mapping[str, str]) -> List[_T]:
    """"insere o meu email" -> o texto guardado, intocável pelas outras regras."""
    entradas = sorted(((_chave(k), v) for k, v in snippets.items() if k and v),
                      key=lambda e: -len(e[0]))
    entradas = [(k, v) for k, v in entradas if k]
    if not entradas:
        return toks
    # Dito SOZINHO: a fala inteira é o nome do snippet.
    palavras = tuple(t.n for t in toks if t.k == "w")
    if palavras and palavras[0] in ARTIGOS and len(palavras) > 1:
        sem_artigo = palavras[1:]
    else:
        sem_artigo = palavras
    for chave, texto in entradas:
        if sem_artigo == chave or palavras == chave:
            return [_T(texto, "lit")]
    # Depois de "insere/escreve", em qualquer ponto da fala.
    saida: List[_T] = []
    i = 0
    while i < len(toks):
        tk = toks[i]
        if tk.k == "w" and tk.n in GATILHOS_SNIPPET:
            achou = None
            for j in (i + 1, i + 2):
                if j == i + 2 and not (i + 1 < len(toks) and toks[i + 1].k == "w"
                                       and toks[i + 1].n in ARTIGOS):
                    continue
                for chave, texto in entradas:
                    n = len(chave)
                    pedaco = toks[j:j + n]
                    if len(pedaco) == n and all(t.k == "w" and t.n == p
                                                for t, p in zip(pedaco, chave)):
                        achou = (j + n, texto)
                        break
                if achou:
                    break
            if achou:
                saida.append(_T(achou[1], "lit"))
                i = achou[0]
                if all(t.k == "p" and t.t in _ECO for t in toks[i:]):
                    # O ponto que o Whisper pôs depois do email não é da
                    # pessoa: "tiago@exemplo.pt." colava um ponto a mais.
                    i = len(toks)
                continue
        saida.append(tk)
        i += 1
    return saida


# ====================================================== 0b. emails e endereços
# "tiago arroba gmail ponto com" -> "tiago@gmail.com". O Whisper escreve o que
# OUVE, e ninguém dita um email letra a letra: dita "arroba" e "ponto". Sem
# esta passagem o "ponto" do fim virava ponto final ("tiago arroba gmail.") e
# o email colado não servia para nada.
#
# A palavra "ponto" está em todo o lado ("o ponto é que…", "ponto de vista",
# "às 5 em ponto"), e "barra" também ("uma barra de chocolate"). Por isso a
# regra é ESTRUTURAL: só se juntam pedaços ligados por estes conectores, e só
# se o conjunto tiver cara de endereço — um "@" com domínio, um "www", um
# "https", ou um domínio que acabe numa terminação conhecida. O resto fica.
_CONECTORES = {"ponto": ".", "arroba": "@", "barra": "/", "traco": "-",
               "hifen": "-", "underline": "_", "underscore": "_"}
# Terminações aceites num domínio dito SEM "www" nem "@" ("jarvis ponto pt").
# De fora as que são palavras do português: "eu", "de", "es", "ai" (aí).
_TLDS = {"com", "pt", "br", "org", "net", "io", "dev", "gov", "edu", "app",
         "info", "uk", "fr", "us", "tv", "me"}
# "com" é preposição: "isso ponto com certeza" não é um site. Depois de um
# ".com" dito sem "www", só se aceita o fim da fala, pontuação ou uma destas.
_DEPOIS_DE_COM = {"e", "ou", "que", "para", "pra", "mas", "porque", "barra"}
# Antes de um domínio sem "www": "o ponto com…", "um ponto com…", "isso
# ponto com…" são frases.
_ANTES_DE_DOMINIO = {
    "o", "a", "os", "as", "um", "uma", "uns", "umas", "de", "do", "da", "dos",
    "das", "no", "na", "nos", "nas", "em", "ao", "aos", "e", "ou", "que", "isso",
    "isto", "aquilo", "esse", "essa", "este", "esta", "num", "numa", "pelo",
    "pela", "com", "sem", "por", "para", "pra", "mais", "menos", "so", "ja"}
# "ponto final", "ponto e vírgula", "ponto de interrogação", "ponto
# parágrafo": o "ponto" é o comando, e o endereço acabou antes dele.
_FIM_DE_ENDERECO = {"final", "e", "de", "paragrafo", "do", "da", "dos", "das"}


def _segmento(tk: Optional[_T]) -> bool:
    """Um pedaço de endereço: uma palavra (ou já "gmail.com") sem acentos
    nem letras de fora — "é" ou "não" nunca fazem parte de um email."""
    if tk is None or tk.k != "w" or tk.n in _CONECTORES:
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._%+-]*", tk.t))


def _ler_cadeia(toks: List[_T], i: int) -> Tuple[List[str], List[int]]:
    """A partir de `i`: [pedaço, conector, pedaço, …] e, para cada pedaço,
    o índice do token a seguir a ele (onde a cadeia acaba se parar ali).

    "https dois pontos barra barra" é o esquema; as vírgulas que o Whisper
    põe entre os pedaços ("tiago, arroba, gmail") são saltadas."""
    partes = [toks[i].t]
    fins = [i + 1]
    j = i + 1
    if toks[i].n in ("http", "https"):
        k = j
        while k < len(toks) and toks[k].k == "p" and toks[k].t == ",":
            k += 1
        if [t.n for t in toks[k:k + 4]] == ["dois", "pontos", "barra", "barra"] \
                and _segmento(toks[k + 4] if k + 4 < len(toks) else None):
            partes += ["://", toks[k + 4].t]
            j = k + 5
            fins = [i + 1, j]
    while j < len(toks):
        k = j
        while k < len(toks) and toks[k].k == "p" and toks[k].t == ",":
            k += 1
        if k >= len(toks) or toks[k].k != "w" or toks[k].n not in _CONECTORES:
            break
        conector = _CONECTORES[toks[k].n]
        s = k + 1
        while s < len(toks) and toks[s].k == "p" and toks[s].t == ",":
            s += 1
        if conector == "." and s < len(toks) and toks[s].k == "w" \
                and toks[s].n in _FIM_DE_ENDERECO:
            break                      # "… ponto com ponto final"
        if not _segmento(toks[s] if s < len(toks) else None):
            break
        partes += [conector, toks[s].t]
        j = s + 1
        fins.append(j)
    return partes, fins


def _endereco_valido(partes: List[str], depois: Optional[_T]) -> bool:
    texto = "".join(partes).lower()
    if "://" in texto:
        return "." in texto.split("://", 1)[1]
    dominio = texto.split("/", 1)[0]
    if "@" in texto:
        local, _, resto = texto.partition("@")
        if not local or "@" in resto or "/" in resto:
            return False
        rotulos = resto.split(".")
        return len(rotulos) >= 2 and all(rotulos) and bool(
            re.fullmatch(r"[a-z]{2,6}", rotulos[-1]))
    rotulos = dominio.split(".")
    if len(rotulos) < 2 or not all(rotulos):
        return False
    if rotulos[0] == "www":
        return len(rotulos) >= 3 and bool(re.fullmatch(r"[a-z]{2,6}", rotulos[-1]))
    # Domínio sem "www": só com uma terminação conhecida, e nada de frase
    # em volta ("isso ponto com certeza", "o ponto com o João"). A palavra
    # de ANTES não conta: "entra no google ponto com" tem artigo e é site.
    if rotulos[-1] not in _TLDS or partes[0].lower() in _ANTES_DE_DOMINIO:
        return False
    if rotulos[-1] == "com" and "/" not in texto and depois is not None \
            and depois.k == "w" and depois.n not in _DEPOIS_DE_COM:
        return False
    return True


def _juntar_enderecos(toks: List[_T]) -> List[_T]:
    """Junta os emails e endereços ditos num pedaço só, em minúsculas."""
    saida: List[_T] = []
    i = 0
    while i < len(toks):
        tk = toks[i]
        if _segmento(tk):
            partes, fins = _ler_cadeia(toks, i)
            # A cadeia mais comprida que for endereço: "jarvis ponto pt ponto
            # é isso" junta só "jarvis.pt" (o resto é a frase a continuar).
            while len(partes) >= 3:
                fim = fins[-1]
                if _endereco_valido(partes, toks[fim] if fim < len(toks) else None):
                    break
                partes, fins = partes[:-2], fins[:-1]
            if len(partes) >= 3:
                saida.append(_T("".join(partes).lower(), "w"))
                i = fins[-1]
                if "@" in partes and all(t.k == "p" and t.t in {".", ",", ";"}
                                         for t in toks[i:]):
                    # Como nos snippets: o ponto que o Whisper pôs no fim
                    # não é do email, e "tiago@gmail.com." colado num campo
                    # de email falha.
                    i = len(toks)
                continue
        saida.append(tk)
        i += 1
    return saida


# ================================================================ 1. muletas
# Só formas que NÃO são palavras do português. "um" nunca (artigo), "é" só
# com reticências e em posição de hesitação (ver abaixo), "ah" nunca ("Ah,
# entendi" é real), "eh" nunca ("eh pá" é português de Portugal).
_MULETA = re.compile(r"^(?:hu+m+|u+h+m+|h+m+|hã+|ãh+|ã{2,}|ahn+|é{2,}h*|éh+|e{3,})$")

# "é…" é muleta quando a frase recomeça a seguir: "é… eu queria saber". O
# mesmo "é…" antes de um adjetivo é o VERBO com uma pausa ("é… complicado",
# sujeito oculto) — e esse fica. Só se tira diante de quem abre uma oração.
_SUJEITOS = {"eu", "tu", "voce", "voces", "ele", "ela", "eles", "elas", "nos",
             "a gente"}
_RECOMECO = {"eu", "tu", "voce", "voces", "ele", "ela", "eles", "elas", "nos",
             "a gente", "nao", "entao", "bom", "olha", "olhe", "vamos", "acho",
             "queria", "quero", "preciso", "pode", "podes", "posso", "tipo",
             "sim", "deixa", "deixe", "agora", "se", "quando", "como", "onde",
             "porque", "mas", "o", "os", "me", "te", "lhe", "vou", "vai", "ja"}


def _tirar_muletas(toks: List[_T]) -> List[_T]:
    saida: List[_T] = []
    i = 0
    while i < len(toks):
        tk = toks[i]
        n = _tamanho_da_muleta(toks, i, saida) if tk.k == "w" else 0
        if not n:
            saida.append(tk)
            i += 1
            continue
        j = i + n
        depois = None                       # a pontuação que a muleta trazia
        if j < len(toks) and toks[j].k == "p" and toks[j].t in {","} | RETICENCIAS:
            depois = toks[j].t
            j += 1
        seguinte = toks[j] if j < len(toks) else None
        if depois in RETICENCIAS and saida and saida[-1].k == "p" \
                and saida[-1].t in RETICENCIAS:
            # "que… é… nós": as duas pausas eram da hesitação; tirada ela,
            # fica "que nós", não "que… nós".
            saida.pop()
        if saida and saida[-1].k == "p" and saida[-1].t == ",":
            # ", hum, leite" fica ", leite" (uma vírgula: era uma lista);
            # ", é… falar" e ", hum." perdem a vírgula de trás.
            if depois != "," or seguinte is None or seguinte.k != "w":
                saida.pop()
        if (seguinte is not None and seguinte.k == "p" and seguinte.t in FIM_DE_FRASE
                and _inicio_de_frase(saida)):
            j += 1                          # "Hum." sozinho: some a frase inteira
        i = j
    return saida


def _tamanho_da_muleta(toks: List[_T], i: int, saida: List[_T]) -> int:
    """Quantos tokens a partir de `i` são muleta (0 = não é)."""
    baixo = toks[i].t.lower()
    if _MULETA.match(baixo):
        return 1
    seguinte = toks[i + 1] if i + 1 < len(toks) else None
    if baixo == "é" and seguinte is not None and seguinte.t in RETICENCIAS:
        # Depois de uma vírgula, "é…" não tem sujeito de quem ser verbo:
        # "eu queria, é… falar". No início da frase pode ser o verbo com
        # sujeito oculto ("É… complicado"), e só sai diante de um recomeço.
        if saida and saida[-1].k == "p" and saida[-1].t == ",":
            return 1
        # Entre duas pausas e antes de um SUJEITO: "acho que… é… nós
        # deveríamos" (suite de QA, 25/11). Antes de um adjetivo fica: "disse
        # que… é… complicado" é o verbo com uma pausa.
        prox = _proxima_palavra(toks, i + 2)
        if saida and saida[-1].k == "p" and saida[-1].t in RETICENCIAS \
                and prox is not None and prox.n in _SUJEITOS:
            return 1
        prox = _proxima_palavra(toks, i + 2)
        if _inicio_de_frase(saida) and (prox is None or prox.n in _RECOMECO):
            return 1
        return 0
    if baixo == "tipo" and _inicio_de_frase(saida) and seguinte is not None:
        # "Tipo assim, eu fui" / "Tipo, eu fui". "Tipo de dados" fica.
        if seguinte.k == "w" and seguinte.n == "assim":
            return 2
        if seguinte.k == "p" and seguinte.t == ",":
            return 1
        return 0
    if baixo == "né" and not _inicio_de_frase(saida):
        # "né" no fim, ou entre vírgulas, é bordão. "né?" é PERGUNTA de
        # verdade ("ele vem, né?") e fica.
        if seguinte is None or (seguinte.k == "p" and seguinte.t in {",", ".", "!"} | RETICENCIAS):
            return 1
        if seguinte.k in ("nl", "par", "bul"):
            return 1
    return 0


# =============================================================== 2. comandos
# Palavras que, logo ANTES de um comando, dizem que ele é palavra e não
# ordem: "a vírgula", "um tópico", "esse ponto final", "na nova linha".
DETERMINANTES = {
    "o", "a", "os", "as", "um", "uma", "uns", "umas", "esse", "essa", "este",
    "esta", "esses", "essas", "estes", "estas", "aquele", "aquela", "seu", "sua",
    "seus", "suas", "meu", "minha", "teu", "tua", "nosso", "nossa", "de", "do",
    "da", "dos", "das", "no", "na", "nos", "nas", "em", "num", "numa", "ao",
    "aos", "pelo", "pela", "com", "sem", "por", "para", "pra", "outro", "outra",
    "cada", "qualquer", "mesmo", "mesma", "ultimo", "ultima", "proximo",
    "proxima", "primeiro", "primeira", "segundo", "segunda", "nenhum", "nenhuma",
    "algum", "alguma", "tal", "sobre", "entre", "cujo", "cuja", "novo", "nova",
}
# "pôs um ponto final na conversa", "e ponto final!" (acabou a discussão).
_ANTES_PONTO_FINAL = DETERMINANTES | {
    "e", "pos", "poe", "por", "colocar", "coloca", "coloquei", "colocou", "dar",
    "deu", "da", "botar", "bota", "botou", "boto", "meter", "mete", "meteu"}
# "ganhou dois pontos", "faltam dois pontos", "a dois pontos do líder".
_ANTES_DOIS_PONTOS = DETERMINANTES | {
    "mais", "menos", "so", "apenas", "ganhei", "ganhou", "ganhamos", "ganharam",
    "perdi", "perdeu", "perdemos", "perderam", "fez", "fiz", "fizemos", "marcou",
    "marcamos", "tem", "tenho", "temos", "tinha", "faltam", "falta", "sao", "ha",
    "valem", "vale", "venceu", "venceram", "estamos", "esta", "ficou", "ficamos",
    "subiu", "desceu", "caiu", "somou", "somamos", "fizeram", "tirou", "tirei"}
_DEPOIS_DOIS_PONTOS = {"de", "do", "da", "dos", "das", "no", "na", "nos", "nas",
                       "a", "acima", "abaixo", "atras", "em", "para", "pra",
                       "que", "percentuais", "porcentuais", "e", "ou"}
# "uma nova linha de produtos", "nova linha que lançaram".
_DEPOIS_NOME = {"de", "do", "da", "dos", "das", "que", "sobre", "com", "em",
                "no", "na", "e"}
# "tópico é importante", "tópico de hoje", "tópico principal".
_DEPOIS_TOPICO = _DEPOIS_NOME | {"foi", "esta", "era", "sera", "importante",
                                 "principal", "seguinte", "mais", "anterior",
                                 "interessante", "dificil", "facil"}


def _g_padrao(antes: Optional[str], depois: Optional[str]) -> bool:
    return antes not in DETERMINANTES


def _g_ponto_final(antes, depois) -> bool:
    return antes not in _ANTES_PONTO_FINAL


def _g_dois_pontos(antes, depois) -> bool:
    return antes not in _ANTES_DOIS_PONTOS and depois not in _DEPOIS_DOIS_PONTOS


def _g_linha(antes, depois) -> bool:
    return antes not in DETERMINANTES and depois not in _DEPOIS_NOME


def _g_topico(antes, depois) -> bool:
    return antes not in DETERMINANTES and depois not in _DEPOIS_TOPICO


def _g_ponto_sozinho(antes, depois) -> bool:
    # "ponto" sozinho só no FIM de uma fala ("chego amanhã ponto"): no meio,
    # é quase sempre a palavra ("ponto de vista", "às 5 em ponto").
    return antes is not None and antes not in DETERMINANTES | {"em"} and depois is None


def _g_no_fim(antes, depois) -> bool:
    # "apaga isso" no fim de um pedaço; "apaga isso do grupo" é texto.
    return depois is None


def _g_sempre(antes, depois) -> bool:
    return True


# (palavras sem acento, ação, guarda). A MAIS LONGA primeiro: "ponto de
# interrogação" tem de casar antes de "ponto".
COMANDOS: List[Tuple[Tuple[str, ...], str, Callable]] = sorted([
    (("ponto", "de", "interrogacao"), "?", _g_padrao),
    (("ponto", "de", "exclamacao"), "!", _g_padrao),
    (("ponto", "e", "virgula"), ";", _g_padrao),
    (("ponto", "final"), ".", _g_ponto_final),
    (("ponto", "paragrafo"), "par", _g_padrao),
    (("ponto",), ".", _g_ponto_sozinho),
    (("dois", "pontos"), ":", _g_dois_pontos),
    (("virgula",), ",", _g_padrao),
    (("reticencias",), "...", _g_padrao),
    (("nova", "linha"), "nl", _g_linha),
    (("proxima", "linha"), "nl", _g_linha),
    (("quebra", "de", "linha"), "nl", _g_padrao),
    (("novo", "paragrafo"), "par", _g_linha),
    (("proximo", "paragrafo"), "par", _g_linha),
    (("ponto", "de", "lista"), "bul", _g_sempre),
    (("lista", "numerada"), "lnum", _g_padrao),
    (("novo", "topico"), "bul", _g_topico),
    (("topico",), "bul", _g_topico),
    (("abre", "aspas"), "aq", _g_sempre),
    (("abrir", "aspas"), "aq", _g_sempre),
    (("abre", "as", "aspas"), "aq", _g_sempre),
    (("fecha", "aspas"), "fq", _g_sempre),
    (("fechar", "aspas"), "fq", _g_sempre),
    (("fecha", "as", "aspas"), "fq", _g_sempre),
    (("abre", "parenteses"), "(", _g_sempre),
    (("abrir", "parenteses"), "(", _g_sempre),
    (("abre", "parentese"), "(", _g_sempre),
    (("fecha", "parenteses"), ")", _g_sempre),
    (("fechar", "parenteses"), ")", _g_sempre),
    (("fecha", "parentese"), ")", _g_sempre),
    (("apaga", "isso"), "apaga", _g_no_fim),
    (("apague", "isso"), "apaga", _g_no_fim),
    (("apagar", "isso"), "apaga", _g_no_fim),
    (("apaga", "a", "ultima", "frase"), "apaga", _g_no_fim),
    (("apague", "a", "ultima", "frase"), "apaga", _g_no_fim),
    (("apagar", "a", "ultima", "frase"), "apaga", _g_no_fim),
    (("risca", "isso"), "apaga", _g_no_fim),
    (("risque", "isso"), "apaga", _g_no_fim),
    (("riscar", "isso"), "apaga", _g_no_fim),
], key=lambda c: -len(c[0]))

PONTUACAO_DITA = {",", ".", "?", "!", ";", ":", "..."}
# O que o Whisper costuma pôr à volta de um comando dito ("Nova linha.",
# "vírgula,"): o comando já diz a pontuação, o eco dele sai.
_ECO = {",", ".", ";", ":", "...", "?", "!"}


def _casar_comando(toks: List[_T], i: int, saida: List[_T]):
    antes = saida[-1].n if saida and saida[-1].k == "w" else None
    for frase, acao, guarda in COMANDOS:
        n = len(frase)
        pedaco = toks[i:i + n]
        if len(pedaco) < n or any(t.k != "w" or t.n != p for t, p in zip(pedaco, frase)):
            continue
        prox = toks[i + n] if i + n < len(toks) else None
        depois = prox.n if prox is not None and prox.k == "w" else None
        if guarda(antes, depois):
            return acao, n
    return None


def _pular_eco(toks: List[_T], i: int) -> int:
    while i < len(toks) and toks[i].k == "p" and toks[i].t in _ECO:
        i += 1
    return i


def _no_meio_de_lista(saida: List[_T]) -> bool:
    for tk in reversed(saida):
        if tk.k in ("bul", "lnum"):
            return True
        if tk.k in ("nl", "par"):
            return False
    return False


def _apagar_ultima_frase(saida: List[_T]) -> None:
    """"apaga isso": some o que se disse desde o fim da frase anterior. Dito
    logo depois de um ponto, some a frase que esse ponto fechou."""
    while saida and saida[-1].k == "p" and saida[-1].t not in FIM_DE_FRASE | ABRE:
        saida.pop()
    if saida and saida[-1].k in ("nl", "par"):
        saida.pop()
    if saida and saida[-1].k == "p" and saida[-1].t in FIM_DE_FRASE:
        saida.pop()
    while saida and not _e_fronteira(saida[-1]):
        saida.pop()
    if saida and saida[-1].k in ("bul", "lnum"):
        saida.pop()                     # o tópico ficou vazio: sai com o texto


def _aplicar_comandos(toks: List[_T], pontuar: bool) -> List[_T]:
    saida: List[_T] = []
    i = 0
    while i < len(toks):
        casou = _casar_comando(toks, i, saida) if toks[i].k == "w" else None
        if casou is None:
            saida.append(toks[i])
            i += 1
            continue
        acao, n = casou
        i += n
        if acao == "," and saida and saida[-1].t.isdigit() and i < len(toks) \
                and toks[i].t.isdigit():
            # "5 vírgula 5" é um número decimal, não uma pausa.
            saida[-1] = _T(f"{saida[-1].t},{toks[i].t}", "w")
            i += 1
            continue
        if acao in PONTUACAO_DITA:
            while saida and saida[-1].k == "p" and saida[-1].t in _ECO:
                saida.pop()
            if saida and saida[-1].k in ("w", "p", "fq"):
                saida.append(_T(acao, "p"))
        elif acao in ("nl", "par"):
            while saida and saida[-1].k == "p" and saida[-1].t in {",", ";"}:
                saida.pop()
            if acao == "par" and pontuar and saida and saida[-1].k == "w":
                saida.append(_T(".", "p"))
            saida.append(_T("", acao))
        elif acao == "bul":
            while saida and saida[-1].k == "p" and saida[-1].t in {",", ";"}:
                saida.pop()
            if _no_meio_de_lista(saida):
                if saida and saida[-1].k == "p" and saida[-1].t == ".":
                    saida.pop()
            elif pontuar and saida and saida[-1].k == "w":
                saida.append(_T(":", "p"))        # "Lista de compras:" e os tópicos
            saida.append(_T("", "bul"))
        elif acao == "lnum":
            # "Compras, lista numerada, leite, pão": a marca fica, e
            # `_numerar` faz dos itens seguintes 1., 2., 3.
            while saida and saida[-1].k == "p" and saida[-1].t in {",", ";"}:
                saida.pop()
            if pontuar and saida and saida[-1].k == "w":
                saida.append(_T(":", "p"))
            saida.append(_T("", "lnum"))
        elif acao == "aq":
            saida.append(_T('"', "aq"))
        elif acao == "fq":
            while saida and saida[-1].k == "p" and saida[-1].t == ",":
                saida.pop()
            saida.append(_T('"', "fq"))
            continue                              # ", disse ele" fica
        elif acao == "(":
            saida.append(_T("(", "p"))
        elif acao == ")":
            while saida and saida[-1].k == "p" and saida[-1].t == ",":
                saida.pop()
            saida.append(_T(")", "p"))
            continue
        elif acao == "apaga":
            _apagar_ultima_frase(saida)
        i = _pular_eco(toks, i)
    return saida


# ======================================================== 2b. listas numeradas
# Quem dita uma lista não diz "tópico": diz "número um, … número dois, …" ou
# "primeiro, … segundo, …". Colado tal e qual, sai um parágrafo corrido; a
# pessoa queria 1., 2., 3.
#
# "segundo o João" (de acordo com), "o número um do ranking", "primeiro
# lugar", "na segunda" (o dia), "Primeiro assunto. Segundo assunto." são as
# frases que NÃO podem virar lista. Por isso: só há lista com DOIS ou mais
# itens seguidos e por ordem (1, 2, 3…); "número" não pode vir depois de um
# artigo; e o ordinal tem de abrir a frase (ou vir depois de uma vírgula) e
# trazer a PAUSA a seguir — "Primeiro, …" é como o Whisper escreve quem
# enumera; "primeiro lugar" e "segundo ele" não têm vírgula no meio.
ORDINAIS = {"primeiro": (1, "m"), "primeira": (1, "f"), "segundo": (2, "m"),
            "segunda": (2, "f"), "terceiro": (3, "m"), "terceira": (3, "f"),
            "quarto": (4, "m"), "quarta": (4, "f"), "quinto": (5, "m"),
            "quinta": (5, "f"), "sexto": (6, "m"), "sexta": (6, "f"),
            "setimo": (7, "m"), "setima": (7, "f"), "oitavo": (8, "m"),
            "oitava": (8, "f"), "nono": (9, "m"), "nona": (9, "f"),
            "decimo": (10, "m"), "decima": (10, "f")}
NUMERAIS = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4,
            "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10,
            **{str(n): n for n in range(1, 11)}}
_ITEM = re.compile(r"^(?:• |\d+\. )")


def _marca_de_item(toks: List[_T], i: int):
    """(valor, família, tokens da marca) se em `i` começa um item dito."""
    tk = toks[i]
    if tk.k != "w":
        return None
    anterior = toks[i - 1] if i > 0 else None
    seguinte = toks[i + 1] if i + 1 < len(toks) else None
    # "número um", e também "item um" / "ponto um" (suite de QA, 25/11:
    # "lista de compras item um leite item dois ovos" não virava lista). Cada
    # palavra é a sua família: "item um … ponto dois" não se emendam.
    if tk.n in ("numero", "item", "ponto") and seguinte is not None and seguinte.k == "w" \
            and seguinte.n in NUMERAIS:
        if anterior is not None and anterior.k == "w" and anterior.n in DETERMINANTES:
            return None                 # "o número um do ranking", "o item dois"
        return NUMERAIS[seguinte.n], tk.n, 2
    if tk.n not in ORDINAIS:
        return None
    valor, genero = ORDINAIS[tk.n]
    abre = (anterior is None or _e_fronteira(anterior)
            or (anterior.k == "p" and anterior.t in {",", ";", ":"})
            or (anterior.k == "w" and anterior.n == "e"))
    if not abre or seguinte is None or seguinte.k != "p" or seguinte.t not in {",", ":"}:
        return None
    return valor, "ordinal-" + genero, 1


def _sequencia_dita(toks: List[_T], desde: int = 0) -> List[Tuple[int, int]]:
    """[(posição, tokens da marca)] da primeira lista 1, 2, 3… dita, ou []."""
    marcas = []
    for i in range(desde, len(toks)):
        m = _marca_de_item(toks, i)
        if m is not None:
            marcas.append((i, m))
    for a, (i, (valor, familia, n)) in enumerate(marcas):
        if valor != 1:
            continue
        anterior = toks[i - 1] if i > 0 else None
        if familia.startswith("ordinal") and anterior is not None \
                and anterior.k == "w":
            continue                    # o 1.º item abre a frase ("e primeiro" não)
        seq, esperado = [(i, n)], 2
        for j, (valor2, familia2, n2) in marcas[a + 1:]:
            if familia2 != familia or j < seq[-1][0] + seq[-1][1]:
                continue
            if valor2 == esperado:
                seq.append((j, n2))
                esperado += 1
            elif valor2 == 1:
                break
        if len(seq) >= 2:
            return seq
    return []


def _abrir_item(saida: List[_T], n: int, pontuar: bool) -> None:
    """Fecha o que vinha antes ("…, e" sai) e abre o item `n`."""
    while saida and saida[-1].k == "p" and saida[-1].t in {",", ";"}:
        saida.pop()
    if saida and saida[-1].k == "w" and saida[-1].n == "e":
        saida.pop()
        while saida and saida[-1].k == "p" and saida[-1].t in {",", ";"}:
            saida.pop()
    if n == 1 and pontuar and saida and saida[-1].k == "w":
        saida.append(_T(":", "p"))      # "Para hoje:" e os itens
    saida.append(_T(str(n), "num"))


def _itens_por_separador(pedaco: List[_T]) -> List[List[_T]]:
    """"lista numerada" sem marcas: os itens são as frases ditas, ou então
    as vírgulas (e o último "e": "leite, pão e ovos" são três)."""
    def partir(sep) -> List[List[_T]]:
        itens, atual = [], []
        for tk in pedaco:
            if sep(tk):
                if any(t.k == "w" for t in atual):
                    itens.append(atual)
                atual = []
            else:
                atual.append(tk)
        if any(t.k == "w" for t in atual):
            itens.append(atual)
        return itens

    frases = partir(lambda t: t.k == "nl" or (t.k == "p" and t.t == "."))
    if len(frases) >= 2:
        return frases
    itens = partir(lambda t: t.k == "p" and t.t in {",", ";", "."})
    if len(itens) >= 2:
        ultimo = itens[-1]
        es = [k for k, t in enumerate(ultimo) if t.k == "w" and t.n == "e"]
        if es and 0 < es[-1] < len(ultimo) - 1:
            itens[-1:] = [ultimo[:es[-1]], ultimo[es[-1] + 1:]]
    return itens or [pedaco]


def _numerar(toks: List[_T], pontuar: bool) -> List[_T]:
    """As listas numeradas: "lista numerada" (com tópicos ou não) e os
    itens ditos por número ou ordinal. Ver o comentário de ORDINAIS."""
    if any(t.k == "lnum" for t in toks):
        L = next(k for k, t in enumerate(toks) if t.k == "lnum")
        antes, resto = toks[:L], toks[L + 1:]
        fim = next((k for k, t in enumerate(resto) if t.k == "par"), len(resto))
        lista, depois = resto[:fim], resto[fim:]
        if any(t.k == "bul" for t in lista):
            saida, n = list(antes), 0
            for tk in lista:
                if tk.k == "bul":
                    n += 1
                    saida.append(_T(str(n), "num"))
                elif n or tk.k != "p":
                    saida.append(tk)
            return saida + depois
        if _sequencia_dita(lista):
            return antes + _numerar(lista, False) + depois
        saida = list(antes)
        for n, item in enumerate(_itens_por_separador(lista), 1):
            saida.append(_T(str(n), "num"))
            saida.extend(item)
        return saida + depois
    seq = _sequencia_dita(toks)
    if not seq:
        return toks
    marcas = dict(seq)
    saida: List[_T] = []
    i, n = 0, 0
    while i < len(toks):
        if i in marcas:
            n += 1
            _abrir_item(saida, n, pontuar)
            i += marcas[i]
            while i < len(toks) and toks[i].k == "p" and toks[i].t in {",", ":", "."}:
                i += 1
            continue
        saida.append(toks[i])
        i += 1
    return saida


# ============================================================== 3. correções
# Três forças. FORTE: a expressão só existe para se corrigir ("ou melhor").
# MÉDIA: costuma ser correção, mas também é jeito de falar ("na verdade").
# FRACA: na maioria das vezes é "a propósito" ("aliás").
FORTE, MEDIA, FRACA = 3, 2, 1
MARCADORES: List[Tuple[Tuple[str, ...], int]] = [
    (("melhor", "dizendo"), FORTE),
    (("ou", "melhor"), FORTE),
    (("nao", "quero", "dizer"), FORTE),
    (("nao", "espera"), FORTE),
    (("na", "verdade"), MEDIA),
    (("quer", "dizer"), MEDIA),
    (("quero", "dizer"), MEDIA),
    (("alias",), FRACA),
]
# Os que começam por "não" exigem a pausa: "não, espera," é emenda; "ele não
# espera ninguém" e "eu não quero dizer nada" são frases.
_COM_NAO = {("nao", "espera"), ("nao", "quero", "dizer")}
# "quer dizer" / "quero dizer" também são verbo ("isso quer dizer que…"):
# só valem como emenda depois de uma pausa e sem "que" a seguir.
_DIZER = {("quer", "dizer"), ("quero", "dizer")}
# Palavras de ligação: "às", "na", "com"… A correção costuma repeti-las ("às 5,
# na verdade, às 6"), e é a palavra a seguir que diz o que mudou.
FUNCIONAIS = {"a", "o", "as", "os", "de", "da", "do", "das", "dos", "em", "na",
              "no", "nas", "nos", "num", "numa", "ao", "aos", "para", "pra",
              "pro", "com", "por", "pelo", "pela", "pelos", "pelas", "e", "ou",
              "que"}
# Logo antes do marcador, estas dizem que é discurso e não emenda: "mas na
# verdade não veio", "isso quer dizer", "e aliás".
_ANTES_DISCURSO = {"mas", "e", "porem", "que", "porque", "pois", "isso", "isto",
                   "so", "entao", "ate", "mesmo", "aquilo", "nao"}
# Até onde, para trás, a correção pode ir buscar o que substitui.
JANELA_CORRECAO = 8

_NUMEROS = {"zero", "dois", "duas", "tres", "quatro", "cinco", "seis", "sete",
            "oito", "nove", "dez", "onze", "doze", "treze", "catorze", "quatorze",
            "quinze", "dezesseis", "dezasseis", "dezessete", "dezassete",
            "dezoito", "dezenove", "dezanove", "vinte", "trinta", "quarenta",
            "cinquenta", "sessenta", "setenta", "oitenta", "noventa", "cem",
            "cento", "mil", "meia"}
_DIAS = {"segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo"}
_MESES = {"janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho",
          "agosto", "setembro", "outubro", "novembro", "dezembro"}
_RELATIVOS = {"hoje", "amanha", "ontem", "anteontem"}


# A mesma preposição com outro artigo: "na sexta, aliás, no sábado" emenda
# "na sexta" inteiro (QA, 25/11: saía "Vou na no sábado").
_LIGACAO_BASE = {}
for _base, _formas in (("em", "em na no nas nos num numa nuns numas"),
                       ("de", "de da do das dos dum duma"),
                       ("a", "a o as os ao aos"),
                       ("por", "por pela pelo pelas pelos"),
                       ("para", "para pra pro pras pros")):
    for _f in _formas.split():
        _LIGACAO_BASE[_f] = _base


def _mesma_ligacao(a: str, b: str) -> bool:
    return a == b or (a in _LIGACAO_BASE and _LIGACAO_BASE.get(a) == _LIGACAO_BASE.get(b))


def _categoria(p: str) -> Optional[str]:
    """Palavras que se trocam umas pelas outras numa correção: 5 por 6, terça
    por quarta. "um/uma" ficam de fora — são quase sempre artigo."""
    if re.fullmatch(r"\d+(?:[h:.,]\d*)?(?:h|min)?", p) or p in _NUMEROS:
        return "numero"
    p = p.removesuffix("-feira")
    if p in _DIAS:
        return "dia"
    if p in _MESES:
        return "mes"
    if p in _RELATIVOS:
        return "relativo"
    return None


def _casar_marcador(toks: List[_T], i: int):
    """(fim do marcador, força, frase) se um marcador começa em `i`."""
    for frase, forca in MARCADORES:
        if frase in _COM_NAO:
            if toks[i].n != "nao":
                continue
            j = i + 1
            pausa = False
            while j < len(toks) and toks[j].k == "p" and toks[j].t in {","} | RETICENCIAS | FIM_DE_FRASE:
                pausa, j = True, j + 1
            resto = frase[1:]
            pedaco = toks[j:j + len(resto)]
            if len(pedaco) == len(resto) and all(t.k == "w" and t.n == p
                                                 for t, p in zip(pedaco, resto)):
                fim = j + len(resto)
                if pausa or (fim < len(toks) and toks[fim].k == "p"):
                    return fim, forca, frase
            continue
        n = len(frase)
        pedaco = toks[i:i + n]
        if len(pedaco) == n and all(t.k == "w" and t.n == p for t, p in zip(pedaco, frase)):
            return i + n, forca, frase
    return None


def _uma_correcao(toks: List[_T], m: int, fim_marcador: int, forca: int,
                  e_quer_dizer: bool) -> Optional[List[_T]]:
    """Aplica a correção cujo marcador está em toks[m:fim_marcador], ou None."""
    # A frase em curso, antes do marcador (sem a vírgula da pausa).
    inicio = m
    while inicio > 0 and not _e_fronteira(toks[inicio - 1]):
        inicio -= 1
    fim_antes = m
    while fim_antes > inicio and toks[fim_antes - 1].k == "p" and toks[fim_antes - 1].t in {","} | RETICENCIAS:
        fim_antes -= 1
    palavras = [(idx, toks[idx].n) for idx in range(inicio, fim_antes) if toks[idx].k == "w"]
    if not palavras:
        return None                  # "Na verdade, eu não sei." é jeito de falar
    if palavras[-1][1] in _ANTES_DISCURSO:
        return None
    if e_quer_dizer and fim_antes == m:
        return None                  # "isso quer dizer" sem pausa é o verbo
    # A emenda: as palavras depois do marcador, até ao fim da frase.
    a = fim_marcador
    while a < len(toks) and toks[a].k == "p" and toks[a].t in {",", ":"} | RETICENCIAS:
        a += 1
    emenda = []
    for tk in toks[a:]:
        if _e_fronteira(tk):
            break
        if tk.k == "w":
            emenda.append(tk.n)
    if not emenda or (e_quer_dizer and emenda[0] == "que"):
        return None
    if forca == FRACA and {"tambem", "ainda", "inclusive", "alem"} & set(emenda):
        return None                  # "de café, aliás, de chá também": acrescento
    janela = palavras[-JANELA_CORRECAO:]

    comeco = None
    # 1. A primeira palavra "de conteúdo" da emenda, ou uma da mesma família
    #    (número por número, dia por dia), alinhando as palavras de ligação
    #    que vêm antes dela: "às 5" -> "às 6".
    k = next((x for x, p in enumerate(emenda[:3]) if p not in FUNCIONAIS), None)
    if k is not None:
        alvo, cat = emenda[k], _categoria(emenda[k])
        for pos in range(len(janela) - 1, -1, -1):
            p = janela[pos][1]
            if p == alvo or (cat is not None and _categoria(p) == cat):
                comeco = pos
                for t in range(1, k + 1):
                    if pos - t >= 0 and _mesma_ligacao(janela[pos - t][1], emenda[k - t]):
                        comeco = pos - t
                    else:
                        break
                break
    # 2. Só a palavra de ligação ("com o Pedro, ou melhor, com o João").
    #    O "aliás" (fraco) só quando a ligação é uma PREPOSIÇÃO perto do fim:
    #    "pelo parque, aliás, pela praia"; "o João, aliás, o João…" não.
    if comeco is None and (forca >= MEDIA or (
            emenda[0] in _LIGACAO_BASE and emenda[0] not in {"a", "o", "as", "os"})):
        limite = 0 if forca >= MEDIA else max(0, len(janela) - 3)
        for pos in range(len(janela) - 1, limite - 1, -1):
            if _mesma_ligacao(janela[pos][1], emenda[0]):
                comeco = pos
                break
    # 3. Marcador forte sem âncora: troca a última palavra ("maçãs, ou
    #    melhor, peras").
    if comeco is None and forca == FORTE:
        comeco = len(janela) - 1
    if comeco is None:
        return None
    trocadas = [p for _, p in janela[comeco:]]
    if forca < FORTE and emenda[:len(trocadas)] == trocadas:
        # "vi o João, aliás, o João mandou beijos": não é emenda, é a frase
        # a continuar.
        return None
    return toks[:janela[comeco][0]] + toks[a:]


_VERBOS_TROCA = {"muda", "mude", "mudar", "troca", "troque", "trocar", "substitui",
                 "substitua", "substituir"}
_ANTES_TROCA = {"na", "verdade", "alias", "ou", "melhor", "quer", "dizer", "entao"}


def _aplicar_trocas(toks: List[_T]) -> List[_T]:
    """"…amanhã. Na verdade, mude amanhã para sexta." -> "…sexta."

    O comando só vale no INÍCIO de uma oração (depois de pontuação ou de
    "na verdade"/"aliás") e só se o X já tiver sido dito antes: "troca o pneu
    por um novo" sem pneu nenhum antes é uma frase, e fica.
    """
    for i in range(len(toks)):
        tk = toks[i]
        if tk.k != "w" or tk.n not in _VERBOS_TROCA:
            continue
        # início da oração: recua por marcadores e pontuação
        c = i
        while c > 0 and ((toks[c - 1].k == "w" and toks[c - 1].n in _ANTES_TROCA)
                         or (toks[c - 1].k == "p" and toks[c - 1].t in {","} | RETICENCIAS)):
            c -= 1
        if c > 0 and not _e_fronteira(toks[c - 1]) and not (
                toks[c].k == "p" or toks[c].n in _ANTES_TROCA):
            continue
        # X … (para|por) Y até ao fim da frase
        fim = i + 1
        while fim < len(toks) and not _e_fronteira(toks[fim]):
            fim += 1
        miolo = [t for t in toks[i + 1:fim] if t.k == "w"]
        sep = next((k for k, t in enumerate(miolo) if t.n in ("para", "por", "pra")), None)
        if sep is None or sep == 0 or sep > 4 or sep == len(miolo) - 1:
            continue
        x = [t.n for t in miolo[:sep]]
        y = miolo[sep + 1:]
        if len(y) > 6:
            continue
        # a última ocorrência de X antes do comando
        antes = toks[:c]
        idx = [k for k, t in enumerate(antes) if t.k == "w"]
        for a in range(len(idx) - len(x), -1, -1):
            if [antes[idx[a + j]].n for j in range(len(x))] == x and \
                    idx[a + len(x) - 1] - idx[a] == len(x) - 1:
                ini, fim_x = idx[a], idx[a + len(x) - 1] + 1
                novo = antes[:ini] + list(y) + antes[fim_x:]
                # o comando sai, e com ele a pontuação que o abria
                while novo and novo[-1].k == "p" and novo[-1].t in {","} | RETICENCIAS:
                    novo.pop()
                resto = toks[fim:]
                if novo and novo[-1].k == "p" and novo[-1].t in FIM_DE_FRASE \
                        and resto and resto[0].k == "p" and resto[0].t in FIM_DE_FRASE:
                    resto = resto[1:]       # "às 5. [comando]." -> "às 5."
                return _aplicar_trocas(novo + resto)
    return toks


def _aplicar_correcoes(toks: List[_T]) -> List[_T]:
    toks = _aplicar_trocas(toks)
    i = 0
    voltas = 0
    while i < len(toks) and voltas < 20:
        casou = _casar_marcador(toks, i) if toks[i].k == "w" else None
        if casou is None:
            i += 1
            continue
        fim, forca, frase = casou
        novo = _uma_correcao(toks, i, fim, forca, frase in _DIZER)
        voltas += 1
        if novo is None:
            i = fim
            continue
        toks = novo
        i = 0
    return toks


# ============================================================= 4. acabamento
def _maiuscula(p: str) -> str:
    if not p or not p[0].islower():
        return p
    # "iPhone", "eBay", e-mails e endereços ficam como foram ditos.
    if (any(c.isupper() for c in p[1:]) or "@" in p or re.match(r"(?:https?:|www\.)", p)
            or re.search(r"\w\.[a-z]{2,6}(?:/|$)", p)):      # "jarvis.pt" fica assim
        return p
    return p[0].upper() + p[1:]


def _montar(toks: List[_T], pontuar: bool, capitalizar: bool = True) -> str:
    s = ""
    inicio = True       # a próxima palavra começa frase
    colado = True       # a próxima peça não leva espaço antes
    aspas_abertas = False
    for tk in toks:
        k, t = tk.k, tk.t
        if k == "p" and t == '"':
            k = "fq" if aspas_abertas else "aq"
        if k == "nl":
            s = s.rstrip(" ") + "\n"
            inicio = colado = True
        elif k == "par":
            s = s.rstrip(" \n") + "\n\n" if s.strip() else s
            inicio = colado = True
        elif k == "bul":
            s = s.rstrip(" ")
            if s and not s.endswith("\n"):
                s += "\n"
            s += "• "
            inicio = colado = True
        elif k == "num":
            s = s.rstrip(" ")
            if s and not s.endswith("\n"):
                s += "\n"
            s += f"{t}. "
            inicio = colado = True
        elif k == "lnum":
            continue
        elif k == "aq":
            s += ("" if colado else " ") + '"'
            colado, aspas_abertas = True, True
        elif k == "fq":
            s = s.rstrip(" ") + '"'
            colado, aspas_abertas = False, False
        elif k == "p" and t in ABRE:
            s += ("" if colado else " ") + t
            colado = True
        elif k == "p":
            if not s.strip() or s.endswith("\n") or _ITEM.fullmatch(s.rsplit("\n", 1)[-1]):
                continue                   # pontuação solta no início de linha
            s = s.rstrip(" ") + t
            colado = False
            if t in FIM_DE_FRASE:
                inicio = True
        elif k == "lit":
            s += ("" if colado else " ") + t
            inicio = colado = False
        else:
            s += ("" if colado else " ") + (_maiuscula(t) if inicio and capitalizar else t)
            inicio = colado = False
    linhas = [linha.rstrip() for linha in s.split("\n")]
    for n, linha in enumerate(linhas):
        # Itens de lista não levam ponto final (o Whisper põe-no à mesma).
        if _ITEM.match(linha) and linha.endswith(".") and not linha.endswith("..."):
            linhas[n] = linha[:-1]
    s = re.sub(r"\n{3,}", "\n\n", "\n".join(linhas)).strip(" ")
    # Um email no fim também fica sem ponto: "tiago@gmail.com." colado num
    # campo de email falha. Um site no fim de frase leva-o, como sempre.
    termina_em_snippet = bool(toks) and (toks[-1].k == "lit" or (
        toks[-1].k == "w" and "@" in toks[-1].t))
    if pontuar and s and s[-1].isalnum() and not termina_em_snippet:
        ultima = s.rsplit("\n", 1)[-1]
        if not _ITEM.match(ultima):
            s += "."
    return s


# ================================================================== estilos
# O mesmo ditado lê-se diferente conforme o sítio. Determinístico de
# propósito: decidir o estilo pelo modelo seria um palpite a cada frase.
PADRAO, CASUAL, FORMAL, CODIGO = "padrao", "casual", "formal", "codigo"
# Até aqui uma mensagem é "curta": numa conversa de WhatsApp ninguém fecha
# "chego às 6" com ponto final — fica com cara de zangado.
MAX_PALAVRAS_CASUAL = 30
# Por omissão. A chave é o estilo; cada nome casa com o PROCESSO da janela
# (sem .exe) ou, se tiver 5 letras ou mais, com uma palavra do título.
# Nomes curtos só pelo processo: "code" e "word" aparecem em títulos de
# páginas quaisquer ("QR code", "Word count").
ESTILOS_PADRAO: Dict[str, List[str]] = {
    CASUAL: ["whatsapp", "whatsapp.root", "discord", "telegram", "signal"],
    FORMAL: ["outlook", "olk", "winword", "word", "gmail", "thunderbird"],
    CODIGO: ["code", "visual studio code", "cursor", "devenv", "pycharm64",
             "idea64", "notepad++", "sublime_text"],
}


def estilo_da_janela(titulo: str = "", processo: str = "",
                     estilos: Optional[Mapping[str, Sequence[str]]] = None) -> str:
    """O estilo do texto para a janela em foco ("padrao" se nenhuma casar)."""
    mapa = ESTILOS_PADRAO if estilos is None else estilos
    proc = (processo or "").lower()
    proc = proc[:-4] if proc.endswith(".exe") else proc
    tit = (titulo or "").lower()
    for estilo, nomes in mapa.items():
        for nome in nomes or ():
            nome = (nome or "").strip().lower()
            if not nome:
                continue
            if proc and proc == nome:
                return estilo
            if len(nome) >= 5 and re.search(rf"(?<!\w){re.escape(nome)}(?!\w)", tit):
                return estilo
    return PADRAO


def _aplicar_estilo(texto: str, estilo: str) -> str:
    if estilo == CASUAL and "\n" not in texto and len(texto.split()) <= MAX_PALAVRAS_CASUAL:
        if texto.endswith(".") and not texto.endswith("..."):
            return texto[:-1]
    return texto


# ================================================================ a entrada
EXATO, LIMPO, POLIDO = "exato", "limpo", "polido"
NIVEIS = (EXATO, LIMPO, POLIDO)


def limpar(texto: str, *, pontuar: bool = True, estilo: str = PADRAO,
           dicionario: Optional[Mapping[str, str]] = None,
           snippets: Optional[Mapping[str, str]] = None) -> str:
    """O nível "limpo": todas as regras, nenhum modelo. "" se não sobrar
    nada (só muletas, ou "apaga isso" sozinho)."""
    if not texto or not texto.strip():
        return ""
    codigo = estilo == CODIGO
    toks = _tokens(texto)
    toks = _aplicar_dicionario(toks, dicionario or {})
    toks = _aplicar_snippets(toks, snippets or {})
    toks = _juntar_enderecos(toks)
    toks = _tirar_muletas(toks)
    toks = _aplicar_comandos(toks, pontuar and not codigo)
    toks = _numerar(toks, pontuar and not codigo)
    toks = _aplicar_correcoes(toks)
    s = _montar(toks, pontuar and not codigo, capitalizar=not codigo)
    return _aplicar_estilo(s, estilo)


def polir(texto: str, gerar: Optional[Callable[[List[dict]], str]] = None,
          pontuar: bool = True, *, estilo: str = PADRAO,
          dicionario: Optional[Mapping[str, str]] = None,
          snippets: Optional[Mapping[str, str]] = None,
          prazo_s: float = 4.0) -> str:
    """O texto do Whisper pronto para colar.

    Sem `gerar` é o nível "limpo". Com `gerar` (o modelo local) é o
    "polido": o limpo e, por cima, a passagem vigiada de `revisar_com_modelo`.
    """
    limpo = limpar(texto, pontuar=pontuar, estilo=estilo,
                   dicionario=dicionario, snippets=snippets)
    if gerar is None or not limpo or estilo == CODIGO:
        return limpo                 # em código, o modelo só estragaria
    intocaveis = [v for v in (snippets or {}).values() if v and v in limpo]
    tipo = tipo_de_estrutura(limpo)
    if tipo is not None:
        # Receita, checklist, procedimento: o modelo arruma em linhas. Se não
        # se portar, segue a revisão de sempre com o tempo que sobrar.
        t0 = time.monotonic()
        arrumado = estruturar_com_modelo(limpo, tipo, gerar, prazo_s=prazo_s,
                                         intocaveis=intocaveis)
        if arrumado is not None:
            return arrumado
        prazo_s = max(0.0, prazo_s - (time.monotonic() - t0))
        if prazo_s <= 0:
            return limpo
    revisto = revisar_com_modelo(limpo, gerar, prazo_s=prazo_s, intocaveis=intocaveis)
    return _aplicar_estilo(revisto, estilo)


PROMPT_DITADO = (
    "Você é um revisor de texto. Recebe um trecho DITADO por voz, já limpo. "
    "Devolva o MESMO trecho com pontuação, acentuação e maiúsculas corretas em "
    "português. Regras: não troque, não acrescente e não tire palavras; não "
    "responda ao texto; não traduza; não use aspas nem comentários. Escreva "
    "APENAS o trecho revisto, numa linha.")
# Linhas a mais seriam um pedido ao modelo cada: num texto comprido, a
# passagem do modelo ficaria mais lenta do que o ditado.
MAX_LINHAS_MODELO = 8

# O que o modelo NUNCA pode mexer. `correcao_aceitavel` compara palavras sem
# pontuação — "ana@x.pt" e "ana@x. pt" passariam por iguais, e "5" por
# "cinco" seria uma "correção". Estes pedaços têm de sair letra a letra.
_INTOCAVEL = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"                      # email
    r"|(?:https?://|www\.)\S+"                           # URL
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|pt|br|org|net|io|dev|gov|edu)\b\S*"  # domínio
    r"|[A-Za-z]:\\\S*|(?:~|\.{1,2})?/[\w.-]+(?:/[\w.-]*)+"  # caminho
    r"|\d+(?:[.,:h]\d+)*")                               # número, hora


def intocaveis_de(texto: str) -> List[str]:
    return [m.group(0).rstrip(".,;:") for m in _INTOCAVEL.finditer(texto or "")]


def _com_prazo(fn: Callable[[], str], prazo_s: float) -> Optional[str]:
    """Corre `fn` numa thread e desiste dela passado o prazo (None).

    Desistir não a mata — o Ollama acaba a resposta sozinho —, mas o ditado
    não fica à espera: quem dita quer o texto colado agora."""
    caixa: Dict[str, str] = {}

    def alvo():
        try:
            caixa["saida"] = fn()
        except Exception:
            pass

    t = threading.Thread(target=alvo, name="ditado-modelo", daemon=True)
    t.start()
    t.join(max(0.0, prazo_s))
    return None if t.is_alive() else caixa.get("saida")


def revisar_com_modelo(texto: str, gerar: Callable[[List[dict]], str],
                       prazo_s: float = 4.0,
                       intocaveis: Sequence[str] = ()) -> str:
    """Linha a linha, o modelo acerta pontuação e acentos. Só fica a versão
    dele se as palavras forem as MESMAS (`correcao_aceitavel`, a vigia das
    mensagens do WhatsApp) e se nenhum URL, email, número, caminho ou snippet
    tiver mudado. Falhou, demorou ou mexeu no que não devia: a linha fica
    como no nível "limpo". A passagem do modelo é um extra, nunca um risco.
    """
    from core.mensagens import correcao_aceitavel, limpar_saida_do_modelo

    linhas = texto.split("\n")
    pedidos = 0
    fim = time.monotonic() + prazo_s
    for n, linha in enumerate(linhas):
        marca = _ITEM.match(linha)
        prefixo = marca.group(0) if marca else ""
        corpo = linha[len(prefixo):].strip()
        if len(corpo.split()) < 3 or pedidos >= MAX_LINHAS_MODELO:
            continue
        resta = fim - time.monotonic()
        if resta <= 0:
            break
        pedidos += 1
        msgs = [{"role": "system", "content": PROMPT_DITADO},
                {"role": "user", "content": corpo}]
        bruto = _com_prazo(lambda: gerar(msgs), resta)
        if bruto is None:
            continue
        saida = limpar_saida_do_modelo(bruto)
        if not saida or "\n" in saida or not correcao_aceitavel(corpo, saida):
            continue
        guardar = intocaveis_de(corpo) + [i for i in intocaveis if i in corpo]
        if any(pedaco not in saida for pedaco in guardar):
            continue
        if prefixo and saida.endswith(".") and not saida.endswith("..."):
            saida = saida[:-1]
        linhas[n] = prefixo + saida
    return "\n".join(linhas)


# ============================================== estrutura (só no "polido")
# Uma receita ditada de seguida ("ingredientes: 2 ovos, 200 g de farinha…
# modo de preparo: bata os ovos, junte a farinha…") cola como um parágrafo
# que ninguém consegue seguir ao fogão. Arrumar em linhas é trabalho para o
# modelo — saber onde acaba um ingrediente e começa um passo não é regra que
# se escreva —, mas o modelo é VIGIADO como na pontuação: só pode partir em
# linhas e pôr marcadores. Se mudar, tirar ou trocar uma palavra, mexer num
# número, email ou URL, falhar ou passar do prazo, fica o texto de antes.
#
# QUANDO: só com sinais claros no próprio texto. "Ingredientes" e o preparo
# (ou verbos de cozinha) para a receita; "checklist"/"lista de tarefas"; "passo
# a passo" ou três ou mais "primeiro… depois… por fim". Um email que fala de
# uma receita não tem "ingredientes" seguido de passos.
RECEITA, CHECKLIST, PROCEDIMENTO = "receita", "checklist", "procedimento"
MIN_PALAVRAS_ESTRUTURA = 15
MAX_PALAVRAS_ESTRUTURA = 300      # mais do que isto, o modelo passa do prazo
_INGREDIENTES = re.compile(r"\bingredientes?\b")
_PREPARO = re.compile(r"\bmodo\s+de\s+(?:preparo|preparar|fazer)\b|\bpreparo\b|\bprepara[cç][aã]o\b")
_COZINHA = re.compile(
    r"\b(?:misture|misturar|mexa|junte|juntar|adicione|acrescente|bata|bater|asse"
    r"|assar|leve\s+ao\s+forno|forno|coloque|cozinhe|cozer|frite|fritar|sirva"
    r"|corte|pique|aque[cç]a|despeje|tempere|refogue|ferva)\b")
_CHECKLIST = re.compile(
    r"\bcheck\s?-?list\b|\blista\s+de\s+(?:verifica[cç][aã]o|tarefas|afazeres"
    r"|coisas\s+(?:a|para|pra)\s+fazer)\b|\bpara\s+n[aã]o\s+esquecer\b")
_PROCEDIMENTO = re.compile(r"\bpasso\s+a\s+passo\b|\bprocedimento\b|\binstru[cç][oõ]es\b")
_SEQUENCIA = re.compile(
    r"\b(?:primeiro|depois|em\s+seguida|a\s+seguir|por\s+fim|finalmente"
    r"|por\s+[uú]ltimo|no\s+fim|ent[aã]o)\b")


def tipo_de_estrutura(texto: str) -> Optional[str]:
    """"receita", "checklist", "procedimento" ou None (fica como está)."""
    if not texto or "\n" in texto:
        return None                    # já tem linhas: alguém as pôs
    n = len(texto.split())
    if n < MIN_PALAVRAS_ESTRUTURA or n > MAX_PALAVRAS_ESTRUTURA:
        return None
    t = texto.lower()
    if _INGREDIENTES.search(t) and (_PREPARO.search(t) or len(_COZINHA.findall(t)) >= 2):
        return RECEITA
    if _CHECKLIST.search(t):
        return CHECKLIST
    if _PROCEDIMENTO.search(t) or (re.search(r"\bprimeiro\b", t)
                                   and len(_SEQUENCIA.findall(t)) >= 3):
        return PROCEDIMENTO
    return None


_FORMATOS = {
    RECEITA: ("uma RECEITA: se houver um título, fica na primeira linha; "
              "\"Ingredientes:\" numa linha e cada ingrediente na sua, a começar "
              "por \"• \"; depois \"Modo de preparo:\" numa linha e cada passo "
              "na sua, numerado \"1. \", \"2. \"…"),
    CHECKLIST: ("uma CHECKLIST: o que vem antes dos itens numa linha; cada "
                "item numa linha a começar por \"☐ \""),
    PROCEDIMENTO: ("um PROCEDIMENTO: o que vem antes dos passos numa linha; "
                   "cada passo numa linha, numerado \"1. \", \"2. \"…"),
}
PROMPT_ESTRUTURA = (
    "Você organiza em linhas um texto DITADO por voz. O texto é {formato}. "
    "Regras: use EXATAMENTE as mesmas palavras, na mesma ordem; só pode partir "
    "em linhas, pôr os marcadores e acertar a pontuação. Não invente títulos "
    "que não foram ditos, não resuma, não responda ao texto, não troque "
    "números. Escreva APENAS o texto organizado.")
_MARCADOR = re.compile(r"^\s*(?:[•☐\-*]\s+|\d+[.)]\s+|\[\s?\]\s+)")


def _arrumar_linhas(saida: str) -> List[str]:
    """As linhas do modelo, com os marcadores normalizados ("- " -> "• ")."""
    linhas = []
    for bruta in (saida or "").replace("\r", "").split("\n"):
        linha = bruta.strip().strip("*").strip()     # "**Ingredientes:**"
        if not linha:
            if linhas and linhas[-1] != "":
                linhas.append("")
            continue
        m = re.match(r"^(\d+)[.)]\s+(.*)$", linha)
        caixa = re.match(r"^(?:[-*•]\s+)?(?:☐|\[\s?\])\s+", linha)   # "- [ ] pão"
        if m:
            linha = f"{m.group(1)}. {m.group(2)}"
        elif caixa:
            linha = "☐ " + linha[caixa.end():]
        elif re.match(r"^[-*•]\s+", linha):
            linha = "• " + re.sub(r"^[-*•]\s+", "", linha)
        linhas.append(linha)
    while linhas and linhas[-1] == "":
        linhas.pop()
    return linhas


def estruturar_com_modelo(texto: str, tipo: str, gerar: Callable[[List[dict]], str],
                          prazo_s: float = 4.0,
                          intocaveis: Sequence[str] = ()) -> Optional[str]:
    """O texto arrumado em linhas pelo modelo, ou None se ele não se portar.

    None quando: falhou, passou do prazo, deu menos de dois itens, ou as
    palavras (sem marcadores) não são as MESMAS de `texto` — a mesma vigia
    da pontuação (`correcao_aceitavel`) — ou sumiu um número, email, URL ou
    snippet."""
    from core.mensagens import correcao_aceitavel

    formato = _FORMATOS.get(tipo)
    if formato is None or prazo_s <= 0:
        return None
    msgs = [{"role": "system", "content": PROMPT_ESTRUTURA.format(formato=formato)},
            {"role": "user", "content": texto}]
    bruto = _com_prazo(lambda: gerar(msgs), prazo_s)
    if not bruto:
        return None
    bruto = re.sub(r"<think>.*?</think>", "", bruto, flags=re.S).strip().strip("\"'“”«»")
    linhas = _arrumar_linhas(bruto)
    itens = [linha for linha in linhas if _ITEM.match(linha) or linha.startswith("☐ ")]
    if len(itens) < 2:
        return None
    achatado = " ".join(_MARCADOR.sub("", linha) for linha in linhas if linha)
    if not correcao_aceitavel(texto, achatado):
        return None
    guardar = intocaveis_de(texto) + [i for i in intocaveis if i in texto]
    if any(pedaco not in achatado for pedaco in guardar):
        return None
    # Os itens não levam ponto final (como os tópicos ditos).
    final = [linha[:-1] if (_ITEM.match(linha) or linha.startswith("☐ "))
             and linha.endswith(".") and not linha.endswith("...") else linha
             for linha in linhas]
    return "\n".join(final)


# ===================================================== configuração e dados
# Dicionário e snippets também podem morar em data/ditado.yaml: o email, a
# morada e os nomes da família não têm de ir para o config.yaml do git.
ARQUIVO_VOCABULARIO = "ditado.yaml"
_cache_vocabulario: Dict[str, Tuple[float, dict]] = {}


def carregar_vocabulario(pasta_dados: Optional[Path]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """(dicionário, snippets) de data/ditado.yaml; vazios se não houver.

    Relido só quando o ficheiro muda: editar e ditar a seguir funciona sem
    reiniciar o JARVIS, e ditar não lê o disco a cada frase."""
    if pasta_dados is None:
        return {}, {}
    caminho = Path(pasta_dados) / ARQUIVO_VOCABULARIO
    try:
        marca = caminho.stat().st_mtime
    except OSError:
        return {}, {}
    guardado = _cache_vocabulario.get(str(caminho))
    if guardado is None or guardado[0] != marca:
        try:
            import yaml

            dados = yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}
        except Exception:
            dados = {}
        guardado = (marca, dados if isinstance(dados, dict) else {})
        _cache_vocabulario[str(caminho)] = guardado
    dados = guardado[1]

    def mapa(chave: str) -> Dict[str, str]:
        bruto = dados.get(chave) or {}
        if not isinstance(bruto, dict):
            return {}
        return {str(k): str(v) for k, v in bruto.items() if k is not None and v is not None}

    return mapa("dicionario"), mapa("snippets")


def polir_conforme(texto: str, cfg_atalhos=None,
                   gerar: Optional[Callable[[List[dict]], str]] = None,
                   titulo: str = "", processo: str = "",
                   pasta_dados: Optional[Path] = None) -> str:
    """O ditado conforme a configuração (`atalhos.nivel`, dicionário,
    snippets, estilos) e a janela que vai receber o texto.

    "exato" devolve a fala como o Whisper a deu (só sem espaços nas pontas).
    "polido" sem modelo à mão é o "limpo": nunca se perde o ditado por
    falta de modelo.
    """
    nivel = str(getattr(cfg_atalhos, "nivel", LIMPO) or LIMPO).strip().lower()
    if nivel == EXATO:
        return (texto or "").strip()
    dicionario = dict(getattr(cfg_atalhos, "dicionario", None) or {})
    snippets = dict(getattr(cfg_atalhos, "snippets", None) or {})
    extra_dic, extra_snip = carregar_vocabulario(pasta_dados)
    dicionario.update(extra_dic)
    snippets.update(extra_snip)
    estilos = getattr(cfg_atalhos, "estilos", None)
    estilo = estilo_da_janela(titulo, processo, estilos)
    return polir(texto, gerar=gerar if nivel == POLIDO else None,
                 estilo=estilo, dicionario=dicionario, snippets=snippets,
                 prazo_s=float(getattr(cfg_atalhos, "prazo_modelo_s", 4.0) or 4.0))


def escrever(teclado, texto: str) -> int:
    """Cola o texto polido na janela em foco, com o separador do próximo trecho.

    Um espaço no fim junta este trecho ao seguinte ("…amanhã. Depois…"); se
    o texto acaba numa linha nova, o próximo começa nela, sem espaço solto.
    As quebras só são pedidas ao teclado quando existem (ver
    `Teclado.digitar(quebras=...)`): colar uma quebra é texto, teclá-la seria
    Enter.
    """
    if not texto:
        return 0
    final = texto if texto.endswith("\n") else texto + " "
    if "\n" in final:
        return teclado.digitar(final, quebras=True)
    return teclado.digitar(final)
