"""Teleponto que segue a voz: o guião acompanha o que se diz.

DUAS FORMAS, O MESMO ALINHAMENTO
  PÁGINA  /teleponto, no navegador do PC (interfaces/teleponto.py): ecrã
          inteiro, letras grandes. Segue a voz pela Web Speech API do
          navegador, que dá resultados PARCIAIS várias vezes por segundo —
          o realce anda palavra a palavra.
  FAIXA   uma janela fina no topo do ecrã, junto à câmara
          (interfaces/faixa_teleponto.py), com o texto COPIADO. Escondida da
          captura de ecrã: não aparece na gravação nem na partilha.

POR QUE A FAIXA USA O MICROFONE DO JARVIS E NÃO UM SEU
Dois leitores do mesmo microfone já deram o crash 0xc0000005 (PortAudio a
abrir e fechar de várias threads), e o loop de voz já transcreve tudo o que
se diz. Enquanto a faixa está aberta, a fala vai para ela — como no ditado,
em que a fala vira teclado — e só "para o teleponto" é obedecido. O preço:
o Whisper entrega a FRASE inteira quando se faz pausa, não palavra a palavra.
Por isso a faixa anda sozinha ao ritmo medido entre frases e cada frase
transcrita corrige a posição. Sem microfone (ou mudo), fica a velocidade
fixa e as teclas.

ALINHAMENTO DIFUSO (`alinhar`)
Quem lê salta palavras, troca uma por outra e o reconhecimento erra. Não se
procura a última palavra dita no guião (um "de" casaria em todo o lado):
alinham-se as últimas palavras ditas com um troço do guião à frente da
posição, tolerando saltos dos dois lados. Andar um pouco exige pouca
certeza; saltar longe exige pelo menos duas palavras a bater. A MESMA função
existe em JavaScript na página (JS_ALINHAMENTO); os testes correm as duas
com os mesmos casos.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path
from typing import Callable, List, Optional

# ------------------------------------------------------------ alinhamento
LIMIAR = 0.75         # semelhança mínima para duas palavras "baterem"
CAUDA = 8             # quantas das últimas palavras ditas entram no alinhamento
ADIANTE = 25          # até onde à frente da posição se procura
PERTO = 2             # andar até aqui basta uma palavra a bater
MINIMO_PERTO = 0.5
MINIMO_LONGE = 1.8    # saltar mais longe: ~duas palavras compridas a bater
CUSTO_FALADA_EXTRA = 0.25    # palavra dita que não está no guião
CUSTO_SALTADA = 0.15         # palavra do guião que não foi dita
CUSTO_DISTANCIA = 0.03       # em empate, a posição mais perto ganha


def normalizar(palavra: str) -> str:
    """"Olá," -> "ola". Só letras e algarismos, sem acentos nem caixa."""
    sem = unicodedata.normalize("NFD", (palavra or "").lower())
    sem = "".join(c for c in sem if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", sem)


def palavras(texto: str) -> List[str]:
    """As palavras do guião como aparecem no ecrã, normalizadas.

    Uma por cada pedaço separado por espaço, MESMO as que ficam vazias ("—"):
    o índice tem de ser o mesmo da palavra mostrada.
    """
    return [normalizar(p) for p in (texto or "").split()]


def _levenshtein(a: str, b: str) -> int:
    anterior = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        atual = [i]
        for j, cb in enumerate(b, 1):
            atual.append(min(anterior[j] + 1, atual[j - 1] + 1,
                             anterior[j - 1] + (ca != cb)))
        anterior = atual
    return anterior[-1]


def semelhanca(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)):
        return 0.85                      # "vídeo"/"vídeos", "falar"/"falarmos"
    return 1.0 - _levenshtein(a, b) / max(len(a), len(b))


def _peso(p: str) -> float:
    # Palavras curtas ("de", "o", "que") repetem-se em todo o guião: valem menos.
    return 1.0 if len(p) >= 4 else 0.5


def alinhar(roteiro: List[str], falado: List[str], pos: int,
            adiante: int = ADIANTE, cauda: int = CAUDA) -> int:
    """A nova posição (índice da PRÓXIMA palavra a dizer). Nunca recua.

    `roteiro` e `falado` já normalizados (ver `palavras`). Programação
    dinâmica sobre a cauda do que foi dito e uma janela do guião: dp[i][j] é
    o melhor alinhamento que termina com a palavra dita i sobre a palavra j.
    """
    t = [p for p in falado if p][-cauda:]
    m, total = len(t), len(roteiro)
    if not m or not total or pos >= total:
        return pos
    ini = max(0, pos - 2 * cauda)
    fim = min(total - 1, pos + adiante)
    w = roteiro[ini:fim + 1]
    n = len(w)
    nada = float("-inf")
    dp = [[nada] * n for _ in range(m)]
    for i in range(m):
        for j in range(n):
            s = semelhanca(t[i], w[j])
            if s < LIMIAR:
                continue
            antes = 0.0
            for i2 in range(i):
                linha = dp[i2]
                for j2 in range(j):
                    if linha[j2] == nada:
                        continue
                    v = (linha[j2] - CUSTO_FALADA_EXTRA * (i - i2 - 1)
                         - CUSTO_SALTADA * (j - j2 - 1))
                    if v > antes:
                        antes = v
            dp[i][j] = s * _peso(w[j]) + antes
    melhor, melhor_v = None, nada
    for e in range(pos, fim + 1):
        j = e - ini
        v = dp[m - 1][j]
        if m >= 2 and dp[m - 2][j] - CUSTO_FALADA_EXTRA > v:
            v = dp[m - 2][j] - CUSTO_FALADA_EXTRA    # a última palavra saiu errada
        if v < (MINIMO_PERTO if e - pos <= PERTO else MINIMO_LONGE):
            continue
        v -= CUSTO_DISTANCIA * (e - pos)
        if v > melhor_v:
            melhor, melhor_v = e, v
    return pos if melhor is None else melhor + 1


# ------------------------------------------------------------------ faixa
VELOCIDADE_PADRAO = 2.3      # palavras por segundo (~140 por minuto)
VEL_MIN, VEL_MAX = 0.8, 5.0
FOLGA_SEM_VOZ_S = 4.0        # quanto a faixa anda sozinha depois da última frase
ADIANTE_FAIXA = 60           # uma frase inteira cabe entre duas transcrições


class EstadoFaixa:
    """A posição da faixa, sem Tk: o que a janela desenha e o que se testa.

    `pos` é FRACIONÁRIA (a faixa desliza entre palavras); `confirmada` é a
    última posição que a voz confirmou.
    """

    def __init__(self, texto: str, modo: str = "voz",
                 velocidade: float = VELOCIDADE_PADRAO):
        self.exibidas = (texto or "").split()
        self.palavras = [normalizar(p) for p in self.exibidas]
        self.modo = modo if modo in ("voz", "fixa") else "voz"
        self.velocidade = velocidade
        self.pos = 0.0
        self.confirmada = 0
        self.t_confirmada: Optional[float] = None
        self.pausada = False

    @property
    def terminou(self) -> bool:
        return self.pos >= len(self.palavras)

    @property
    def atual(self) -> int:
        return min(int(self.pos), max(0, len(self.palavras) - 1))

    def ouvir(self, falado: str, agora: float) -> int:
        """Uma frase transcrita: corrige a posição e mede o ritmo."""
        novo = alinhar(self.palavras, palavras(falado), self.confirmada,
                       adiante=ADIANTE_FAIXA)
        if novo > self.confirmada:
            if self.t_confirmada is not None and agora - self.t_confirmada > 0.5:
                taxa = (novo - self.confirmada) / (agora - self.t_confirmada)
                if VEL_MIN <= taxa <= VEL_MAX:
                    self.velocidade = 0.7 * self.velocidade + 0.3 * taxa
            self.confirmada = novo
            self.t_confirmada = agora
            # Pode recuar um pouco: o que a faixa andou sozinha era palpite.
            self.pos = float(novo)
        return novo

    def avancar(self, dt: float) -> None:
        if self.pausada or self.terminou or dt <= 0:
            return
        if self.modo == "fixa":
            self.pos += self.velocidade * dt
        else:
            if self.t_confirmada is None:
                return                  # à espera da primeira frase
            limite = self.confirmada + self.velocidade * FOLGA_SEM_VOZ_S
            self.pos = min(self.pos + self.velocidade * dt, max(self.pos, limite))
        self.pos = min(self.pos, float(len(self.palavras)))

    def mover(self, n: int) -> None:
        """Setas: uma palavra para trás ou para a frente, à mão."""
        self.pos = max(0.0, min(float(len(self.palavras)), float(int(self.pos) + n)))
        self.confirmada = int(self.pos)

    def acelerar(self, fator: float) -> None:
        self.velocidade = max(VEL_MIN, min(VEL_MAX, self.velocidade * fator))


class Faixa:
    """A faixa vista do JARVIS: um processo à parte, falado por linhas JSON.

    PROCESSO À PARTE porque o Tk tem de ser dono da sua thread e do seu laço
    de mensagens, e um erro na janela não pode derrubar o assistente (o
    microfone e a ponte vivem neste processo). O filho morre sozinho quando a
    entrada fecha — se o JARVIS cair, a faixa não fica órfã no ecrã.
    """

    def __init__(self, lancar: Optional[Callable[..., object]] = None):
        self._lancar = lancar or subprocess.Popen
        self._proc = None
        self._trava = threading.Lock()

    @property
    def ativa(self) -> bool:
        p = self._proc
        return p is not None and p.poll() is None

    def abrir(self, texto: str, modo: str = "voz") -> bool:
        self.fechar()
        raiz = Path(__file__).resolve().parent.parent
        exe = _python_com_consola_escondida()
        bandeiras = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = self._lancar(
                [exe, "-m", "interfaces.faixa_teleponto"], cwd=str(raiz),
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=bandeiras)
        except Exception:
            self._proc = None
            return False
        return self._mandar({"roteiro": texto, "modo": modo})

    def ouvir(self, falado: str) -> bool:
        return self._mandar({"falado": falado})

    def fechar(self) -> bool:
        p = self._proc
        if p is None:
            return False
        self._mandar({"fechar": True})
        try:
            p.stdin.close()
        except Exception:
            pass
        self._proc = None
        return True

    def _mandar(self, msg: dict) -> bool:
        p = self._proc
        if p is None or p.poll() is not None:
            return False
        linha = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with self._trava:
            try:
                p.stdin.write(linha)
                p.stdin.flush()
                return True
            except Exception:
                return False


def _python_com_consola_escondida() -> str:
    """python.exe ao lado do pythonw.exe: com CREATE_NO_WINDOW não pisca
    consola, e a entrada por pipe funciona sempre (no pythonw, sys.stdin
    pode nascer None)."""
    exe = sys.executable or "python"
    if exe.lower().endswith("pythonw.exe"):
        irmao = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(irmao):
            return irmao
    return exe


# --------------------------------------------------------------- deteção
_TELEPONTO = r"(?:o\s+|a\s+|meu\s+)?(?:tele\s*-?\s*ponto|tele\s*-?\s*prompter|teleprompt)"
_ABRIR = re.compile(
    # "Ativar teleprompter" (23/10, ao vivo: não abria) e o pedido educado.
    r"^\s*(?:por\s+favor[,\s]+)?(?:(?:voc[êe]\s+|tu\s+)?(?:pode|podes|consegue|consegues|"
    r"poderia|podia)\s+)?(?:(?:abr[ae]|abrir|inici[ae]r?|lig[ae]r?|mostr[ae]r?|ativ[ae]r?|"
    r"p[õo]e|liga-me|abre-me|come[çc][ae]r?|arranc[ae]r?|quero|vamos\s+usar|usa|"
    r"usar)\s+)?(?:o\s+)?(?:modo\s+)?" + _TELEPONTO +
    r"(?P<onde>\s+(?:no|em|na|pelo|pela)\s+(?:o\s+)?(?:navegador|browser|chrome|edge|"
    r"p[áa]gina|ecr[ãa]\s+inteiro|tela\s+cheia|faixa)|\s+(?:em\s+)?faixa)?\s*[.!?…]*\s*$",
    re.IGNORECASE)
_FAIXA = re.compile(
    r"^\s*(?:abr[ae]|abrir|inici[ae]r?|lig[ae]r?|mostr[ae]r?|p[õo]e)\s+a\s+faixa\s+"
    r"(?:d[oa]\s+)?" + _TELEPONTO + r"\s*[.!?…]*\s*$", re.IGNORECASE)
_PARAR = re.compile(
    r"^\s*(?:par[ae]r?|pausa|fech[ae]r?|desliga|deslig[ae]r?|termin[ae]r?|sai|sair|"
    r"acaba|acabar|encerr[ae]r?|esconde)\s+(?:d[oa]\s+|com\s+o\s+)?(?:o\s+|a\s+)?"
    r"(?:faixa\s+(?:d[oa]\s+)?)?" + _TELEPONTO + r"\s*[.!?…]*\s*$", re.IGNORECASE)


def detectar(texto: str) -> Optional[str]:
    """"abrir" (texto copiado -> faixa; senão a página), "web", "faixa",
    "parar" — ou None."""
    t = (texto or "").strip()
    if not t or not re.search(r"tele\s*-?\s*(?:ponto|prompt)", t, re.IGNORECASE):
        return None
    if _PARAR.match(t):
        return "parar"
    if _FAIXA.match(t):
        return "faixa"
    m = _ABRIR.match(t)
    if m:
        onde = (m.group("onde") or "").lower()
        if "faixa" in onde:
            return "faixa"
        if onde:
            return "web"
        return "abrir"
    return None


# ------------------------------------------------------------ as ordens
PORTA_PADRAO = 8765
MIN_PALAVRAS_COPIADAS = 8     # menos do que isto na área não é um guião
MAX_GUIAO = 20000


def url_da_pagina() -> str:
    """O painel corre em 127.0.0.1:8765 (interfaces/cli.py); JARVIS_PORTA
    muda-o para quem arranca noutra porta. localhost é "contexto seguro":
    o navegador deixa a página pedir o microfone sem HTTPS."""
    try:
        porta = int(os.environ.get("JARVIS_PORTA") or PORTA_PADRAO)
    except ValueError:
        porta = PORTA_PADRAO
    return f"http://127.0.0.1:{porta}/teleponto"


def _abrir_no_navegador(url: str) -> bool:
    import webbrowser

    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def _ler_area() -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        from adapters.teclado import _ler_texto_da_area

        return _ler_texto_da_area()
    except Exception:
        return None


def guiao_copiado(ler_area: Callable[[], Optional[str]] = _ler_area) -> str:
    """O texto copiado, se parecer um guião (várias palavras)."""
    try:
        texto = ler_area() or ""
    except Exception:
        texto = ""
    texto = texto.strip()[:MAX_GUIAO]
    return texto if len(texto.split()) >= MIN_PALAVRAS_COPIADAS else ""


def executar(ordem: str, faixa: Faixa, *,
             abrir_url: Callable[[str], bool] = _abrir_no_navegador,
             ler_area: Callable[[], Optional[str]] = _ler_area,
             microfone: bool = True) -> str:
    """Faz a ordem e devolve a frase para dizer."""
    if ordem == "parar":
        if faixa.fechar():
            return "Teleponto fechado."
        return "O teleponto não estava aberto. A página fecha-se no navegador."
    if ordem in ("abrir", "faixa"):
        guiao = guiao_copiado(ler_area)
        if guiao:
            modo = "voz" if microfone else "fixa"
            if not faixa.abrir(guiao, modo=modo):
                return "Não consegui abrir a faixa do teleponto."
            if modo == "voz":
                return ("Teleponto aberto no topo do ecrã com o texto copiado. Ele "
                        "segue a sua voz; clique na faixa para pausar e diga "
                        "parar teleponto para fechar.")
            return ("Teleponto aberto no topo do ecrã com o texto copiado, a "
                    "velocidade fixa. Clique na faixa para pausar.")
        if ordem == "faixa":
            return ("Copie primeiro o roteiro, com Control C, e peça de novo: a "
                    "faixa usa o texto copiado.")
    if not abrir_url(url_da_pagina()):
        return "Não consegui abrir o teleponto no navegador."
    return "Abri o teleponto no navegador. Cole o roteiro e clique em Iniciar."
