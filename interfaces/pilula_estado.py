# -*- coding: utf-8 -*-
"""O cérebro da pílula: eventos do servidor → o que se desenha no ecrã.

DUAS PEÇAS, SEPARADAS DE PROPÓSITO

  MaquinaPilula   pura: recebe os eventos que o servidor já difunde pelo
                  WebSocket do painel (/ws) e responde, para um instante
                  qualquer, "que cara faço e que texto mostro". Não abre
                  janelas, não abre rede, não lê o relógio por conta própria
                  (o relógio é injetado). É por isso que se testa sem Tk.
  interfaces/pilula.py   a janela tkinter e o cliente WebSocket. Só desenha o
                  `Quadro` que esta máquina devolve.

PORQUE "OUVINDO" DO SERVIDOR NÃO É "A OUVIR" DA PÍLULA
  O loop de voz está em OUVINDO quase o dia todo: é o VAD à espera de fala.
  Se a pílula mostrasse ondas sempre que o servidor diz "ouvindo", nunca
  estaria em repouso. Ela só mostra as barras quando chega `voz_detectada`
  (emitido enquanto há fala de verdade) — o resto do tempo, olhos a piscar.

O HISTÓRICO QUE O SERVIDOR REENVIA
  Ao ligar, o /ws manda as últimas transcrições e respostas para o painel se
  repor. Para a pílula isso seria mostrar de novo "Que horas são?" de há uma
  hora, a cada reconexão. Por isso, logo a seguir a ligar, os textos são
  ignorados durante JANELA_HISTORICO_S; o estado (ouvindo/falando) vale já.
"""
from __future__ import annotations

import math
import random
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
from enum import Enum
from typing import Callable, Iterable, Optional


class Visual(str, Enum):
    DORMINDO = "dormindo"     # servidor fora do ar: olhos fechados, "z"
    REPOUSO = "repouso"       # olhos a piscar
    MUDO = "mudo"             # microfone desligado: olhos semicerrados
    OUVINDO = "ouvindo"       # há fala: olhos atentos + barras
    PENSANDO = "pensando"     # turno em curso: olhos a olhar para os lados
    FALANDO = "falando"       # expande e mostra a frase a ser dita
    ERRO = "erro"             # olhos em X, breve
    FELIZ = "feliz"           # olhos ^^ (ou de coração, quando é um obrigado)
    LEMBRETE = "lembrete"     # cartão que pulsa com o lembrete
    MUSICA = "musica"         # espreitar: "♪ Música — Artista" quando muda; ⏮⏯⏭
    CARTAO = "cartao"         # cartão breve: foco a começar, tarefa/nota acrescentada


# Visuais em que a pílula está "parada" e pode deixar os cliques passarem.
VISUAIS_QUIETOS = (Visual.REPOUSO, Visual.MUDO, Visual.DORMINDO)
ACESSORIOS = ("", "oculos", "oculos_sol", "auscultadores", "laco")
EPOCAS = ("", "gorro", "abobora", "confettis")

JANELA_HISTORICO_S = 1.5      # textos reenviados ao ligar caem nesta janela
VOZ_RECENTE_S = 0.45          # sem voz_detectada há mais que isto, acabou a fala
TEXTO_OUVIDO_S = 3.5          # quanto tempo "Que horas são?" fica à vista
TEXTO_RESPOSTA_MIN_S = 3.5
TEXTO_RESPOSTA_MAX_S = 9.0
ERRO_S = 1.6
FELIZ_S = 2.6                 # obrigado
CELEBRA_S = 1.2               # ação concluída: um sorriso rápido, sem coração
LEMBRETE_S = 6.0
MUSICA_ESPREITAR_S = 4.0      # a música nova aparece e volta a esconder-se
PAUSA_PARA_ATRAVESSAR_S = 0.5  # rato pousado este tempo "acorda" a pílula
LIMITE_TEXTO = 140
LIMITE_CARTAO = 90             # duas linhas no cartão do lembrete
CARTAO_S = 4.5                 # foco a começar, tarefa ou nota acrescentada
CARTAO_PENDENTE_S = 20.0       # "acao" de lista à espera da resposta que a diz
CONTROLOS_GRACA_S = 0.6        # o rato saiu: os ⏮⏯⏭ ficam mais um instante
CONFETTIS_S = 8.0              # uma chuvada de confettis...
CONFETTIS_CADA_S = 1800.0      # ...a cada meia hora, no dia da festa

# O Spotify põe "Artista - Música" no título da janela enquanto toca; parado,
# o título é só o nome da app. É a única pista que não exige conta nem API.
TITULOS_SPOTIFY_PARADO = ("spotify", "spotify premium", "spotify free")

# "obrigado", "obrigada", "muito obrigado", "valeu", "brigadão", "obg"...
# Com fronteira de palavra: "obrigatório" não é um agradecimento.
_AGRADECIMENTO = re.compile(
    r"\b(obrigad[oa]s?|brigad[oa]o?|brigadao|valeu|vlw|obg|thanks?|thank you)\b")
_LEMBRETE = re.compile(r"^\s*lembrete\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)


def _sem_acentos(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto)
                   if unicodedata.category(c) != "Mn")


def e_agradecimento(texto: str) -> bool:
    """O utilizador agradeceu? Sem acentos e em minúsculas, para "brigadão"
    e "Valeu!" casarem com a mesma regra."""
    return bool(_AGRADECIMENTO.search(_sem_acentos(texto or "").lower()))


def texto_do_lembrete(texto: str) -> Optional[str]:
    """O agendador entrega um lembrete como "lembrete: <ordem>" (ver
    Assistant: `pergunta = f"lembrete: {ordem}"`). Devolve a ordem, ou None."""
    m = _LEMBRETE.match(texto or "")
    if not m:
        return None
    return m.group(1).strip() or "lembrete"


def resumir_para_pilula(texto: str, limite: int = LIMITE_TEXTO) -> str:
    """Uma linha curta, só com o que o Tk desenha bem.

    - Markdown e quebras de linha saem: a pílula tem UMA linha.
    - Caracteres fora do plano básico (emoji 😊) saem: o Tcl 8.6 desenha-os
      como caixas, quando não falha a desenhá-los.
    - Corta no fim de uma frase se houver uma antes do limite; senão numa
      palavra, com reticências. Cortar a meio de uma palavra parece avaria.
    """
    t = "".join(c for c in (texto or "") if ord(c) <= 0xFFFF)
    t = re.sub(r"[*_`#>]+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) <= limite:
        return t
    corte = t[:limite]
    fim_frase = max(corte.rfind(". "), corte.rfind("! "), corte.rfind("? "))
    if fim_frase >= limite // 3:
        return corte[:fim_frase + 1]
    espaco = corte.rfind(" ")
    if espaco > limite // 2:
        corte = corte[:espaco]
    return corte.rstrip(" ,;:") + "…"


def ler_titulo_spotify(titulo: Optional[str]) -> Optional[tuple]:
    """(artista, música) a partir do título da janela do Spotify, ou None se
    está parado / fechado. Só o PRIMEIRO " - " separa: "Artista - Música -
    Remastered 2011" é a música "Música - Remastered 2011"."""
    t = (titulo or "").strip()
    if not t or t.lower() in TITULOS_SPOTIFY_PARADO or " - " not in t:
        return None
    artista, _, musica = t.partition(" - ")
    artista, musica = artista.strip(), musica.strip()
    if not artista or not musica:
        return None
    return artista, musica


def visual_da_epoca(dia: date, aniversario: str = "") -> str:
    """O enfeite do dia: "" | gorro | abobora | confettis.

    A festa pessoal ganha às do calendário (um aniversário a 31/10 é de
    confettis, não de abóbora); a passagem de ano (31/12 e 1/1) ganha ao
    gorro do resto de dezembro.
    """
    mm_dd = f"{dia.month:02d}-{dia.day:02d}"
    if aniversario and mm_dd == aniversario:
        return "confettis"
    if mm_dd in ("12-31", "01-01"):
        return "confettis"
    if mm_dd == "10-31":
        return "abobora"
    if dia.month == 12:
        return "gorro"
    return ""


def relogio_foco(segundos: float) -> str:
    """"24:13", ou "1:05:00" a partir de uma hora. Arredonda PARA CIMA: o
    foco de 25 minutos começa em 25:00 (e não 24:59), e o último segundo
    mostra 0:01, não 0:00 com o foco ainda a correr."""
    s = max(0, int(math.ceil(segundos - 1e-6)))
    h, resto = divmod(s, 3600)
    m, s = divmod(resto, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def cobre_monitor(janela: tuple, monitor: tuple, tem_moldura: bool) -> bool:
    """A janela da frente está em ecrã inteiro neste monitor?

    Retângulos (esq, topo, dir, baixo). Cobrir o monitor todo não basta:
    com a barra de tarefas escondida, uma janela maximizada também cobre.
    O que separa um jogo, um vídeo em F11 ou uma apresentação de um Word
    maximizado é não ter barra de título (moldura).
    """
    if tem_moldura:
        return False
    je, jt, jd, jb = janela
    me, mt, md, mb = monitor
    if md <= me or mb <= mt:
        return False
    return je <= me and jt <= mt and jd >= md and jb >= mb


def duracao_do_texto(texto: str) -> float:
    """Resposta curta: ~3,5 s. Longa: o tempo de a ler a rolar, com teto —
    a pílula não é o sítio para ler parágrafos (o painel é)."""
    return max(TEXTO_RESPOSTA_MIN_S,
               min(TEXTO_RESPOSTA_MAX_S, 2.0 + len(texto or "") / 18.0))


@dataclass
class Quadro:
    """Tudo o que a janela precisa para desenhar um instante."""
    visual: Visual
    texto: str = ""
    tipo_texto: str = ""          # ouvido | resposta | lembrete | musica | controlos | foco | ""
    olhos_coracao: bool = False   # obrigado: os olhos viram corações
    pulsar: bool = False
    nivel: float = 0.0            # 0..1, altura das barras de voz
    escondida: bool = False
    cartao: str = ""              # título do cartão ("Lembrete"); "" = pílula normal
    danca: bool = False           # há música a tocar: os olhos balançam
    acessorio: str = ""           # oculos | oculos_sol | auscultadores | laco
    destaque: str = ""            # cor do cartão: lembrete | foco | tarefa
    controlos: bool = False       # ⏮ ⏯ ⏭ à vista (rato pousado com música)
    a_tocar: bool = False         # o ⏯ desenha-se como pausa (a tocar) ou play
    progresso: Optional[float] = None   # 0..1 da faixa; None = não se sabe
    epoca: str = ""               # gorro | abobora | confettis
    confettis: bool = False       # a chuvada está a cair agora

    @property
    def expandida(self) -> bool:
        return bool(self.texto)


class MaquinaPilula:
    """Eventos do servidor → `Quadro`. Sem janelas, sem rede, sem relógio
    próprio (passe `relogio` para os testes)."""

    def __init__(self, relogio: Callable[[], float] = time.monotonic,
                 atravessar_cliques: bool = True, acessorio: str = "",
                 musica: bool = True, esconder_em_ecra_inteiro: bool = True,
                 acessorio_musica: str = "auscultadores", epoca: str = ""):
        self._relogio = relogio
        self.atravessar_cliques = atravessar_cliques
        self.acessorio = acessorio if acessorio in ACESSORIOS else ""
        self.musica_habilitada = musica
        # 23/10, pedido do Tiago: com música a tocar, a pílula põe os
        # auscultadores sozinha (e tira-os quando a música para).
        self.acessorio_musica = acessorio_musica if acessorio_musica in ACESSORIOS else ""
        self.esconder_em_ecra_inteiro = esconder_em_ecra_inteiro
        self.ecra_inteiro = False
        self._faixa: Optional[tuple] = None          # (artista, música) da sessão
        self._anunciada: Optional[tuple] = None      # a última que espreitou (ou já tocava)
        self._faixa_vista = False                    # já se leu a música uma vez?
        # Da sessão multimédia (adapters/media.py): posição no instante
        # `_pos_em` (relógio da máquina) e duração, para o progresso fino.
        self._pos_s: Optional[float] = None
        self._pos_em = 0.0
        self._dur_s: Optional[float] = None
        self._controlos_ate = 0.0
        # Foco (core/foco.py, evento "foco"): restante no instante "em".
        self._foco: Optional[dict] = None
        self._cartao_foco_ate = 0.0
        self._foco_fim_ate = 0.0
        # Cartão breve de lista/nota: o "acao" chega antes da resposta que o
        # diz; fica pendente até ela.
        self._cartao: tuple = ("", "", "", 0.0)       # (título, texto, destaque, até)
        self._cartao_pendente: Optional[tuple] = None  # (título, até)
        self._musica_texto = ""
        self._musica_ate = 0.0
        self._a_tocar = False
        self.conectada = False
        self.estado_servidor = ""          # ouvindo | processando | falando | mudo
        self._ignorar_textos_ate = 0.0
        self._ultima_voz = -1e9
        self._seguimento_ate = 0.0         # janela de seguimento: "a ouvir" sem voz
        self._ouvido = ""
        self._ouvido_ate = 0.0
        self._resposta = ""
        self._resposta_ate = 0.0
        self._frase = ""                   # a frase que está a ser dita agora
        self._erro_ate = 0.0
        self._feliz_ate = 0.0
        self._coracao = False
        self._lembrete = ""
        self._lembrete_ate = 0.0
        self._escondida_ate = 0.0
        self._rato_desde: Optional[float] = None
        self.epoca = ""
        self._epoca_desde = 0.0
        self.definir_epoca(epoca)

    # ------------------------------------------------------------ ligação
    def _agora(self, agora: Optional[float]) -> float:
        return self._relogio() if agora is None else agora

    def ligou(self, agora: Optional[float] = None) -> None:
        agora = self._agora(agora)
        self.conectada = True
        self._ignorar_textos_ate = agora + JANELA_HISTORICO_S

    def desligou(self) -> None:
        """Servidor caiu ou ainda não subiu: tudo o que estava à vista fica
        velho. Ao voltar, a pílula começa limpa."""
        self.conectada = False
        self.estado_servidor = ""
        self._ouvido_ate = self._resposta_ate = self._lembrete_ate = 0.0
        self._feliz_ate = self._erro_ate = 0.0
        self._frase = ""
        # O foco vive no servidor: caído ele, o relógio que se mostrava já
        # não é de ninguém (ao voltar, o /ws reenvia o foco que estiver a correr).
        self._foco = None
        self._cartao_foco_ate = self._foco_fim_ate = 0.0
        self._cartao = ("", "", "", 0.0)
        self._cartao_pendente = None

    # ------------------------------------------------------------ menu
    def esconder(self, segundos: float, agora: Optional[float] = None) -> None:
        self._escondida_ate = self._agora(agora) + max(0.0, segundos)

    def mostrar(self) -> None:
        self._escondida_ate = 0.0

    def escondida(self, agora: Optional[float] = None) -> bool:
        return self._agora(agora) < self._escondida_ate

    # ------------------------------------------------------------ mundo
    def definir_ecra_inteiro(self, ocupado: bool) -> None:
        """A janela da frente está em ecrã inteiro no monitor da pílula (ver
        `cobre_monitor`). A janela lê o Windows; a decisão é daqui."""
        self.ecra_inteiro = bool(ocupado)

    def musica(self, titulo: Optional[str], agora: Optional[float] = None) -> None:
        """RECUO: título da janela do Spotify (None = fechado), para quando
        a sessão multimédia não responde. Não sabe a posição nem a pausa —
        parado, o título é só "Spotify"."""
        agora = self._agora(agora)
        faixa = ler_titulo_spotify(titulo) if self.musica_habilitada else None
        self._pos_s = self._dur_s = None
        self._atualizar_faixa(faixa, faixa is not None, agora)

    def media(self, estado, agora: Optional[float] = None) -> None:
        """A sessão multimédia do Windows (adapters/media.EstadoMedia, ou
        qualquer objeto com titulo/artista/a_tocar/posicao_s/duracao_s) —
        de qualquer leitor. None = nenhuma sessão.

        Em pausa, a faixa continua a ser "a sessão": os ⏮⏯⏭ ficam para a
        retomar; só a dança e os auscultadores saem."""
        agora = self._agora(agora)
        titulo = str(getattr(estado, "titulo", "") or "") if estado is not None else ""
        if not self.musica_habilitada or not titulo:
            self._pos_s = self._dur_s = None
            self._atualizar_faixa(None, False, agora)
            return
        artista = str(getattr(estado, "artista", "") or "")
        pos = getattr(estado, "posicao_s", None)
        dur = getattr(estado, "duracao_s", None)
        self._pos_s = float(pos) if pos is not None else None
        self._dur_s = float(dur) if dur else None
        self._pos_em = agora
        self._atualizar_faixa((artista, titulo), bool(getattr(estado, "a_tocar", False)), agora)

    def _atualizar_faixa(self, faixa: Optional[tuple], a_tocar: bool, agora: float) -> None:
        """Faixa NOVA a tocar espreita; a mesma faixa, ou a pausa, não. A
        primeira leitura não espreita: a pílula a arrancar não deve anunciar
        a música que já tocava. Pausa e retoma da MESMA faixa não contam
        como faixa nova — compara-se com a última ANUNCIADA, não com a de há
        um segundo (que, em pausa pelo título do Spotify, é "nenhuma")."""
        a_tocar = a_tocar and faixa is not None
        if not self._faixa_vista:
            self._anunciada = faixa
        elif a_tocar and faixa != self._anunciada:
            artista, nome = faixa
            texto = f"♪ {nome} — {artista}" if artista else f"♪ {nome}"
            self._musica_texto = resumir_para_pilula(texto)
            self._musica_ate = agora + MUSICA_ESPREITAR_S
            self._anunciada = faixa
        if not a_tocar:
            self._musica_ate = 0.0
        self._faixa = faixa
        self._a_tocar = a_tocar
        self._faixa_vista = True

    @property
    def faixa(self) -> Optional[tuple]:
        """(artista, título) da sessão, a tocar ou em pausa; None = nenhuma."""
        return self._faixa

    def progresso(self, agora: Optional[float] = None) -> Optional[float]:
        """0..1 da faixa, a andar sozinho entre leituras: a sessão é lida de
        segundo a segundo, a barra desliza a cada quadro."""
        if self._faixa is None or self._pos_s is None or not self._dur_s:
            return None
        agora = self._agora(agora)
        pos = self._pos_s + (max(0.0, agora - self._pos_em) if self._a_tocar else 0.0)
        return max(0.0, min(1.0, pos / self._dur_s))

    def definir_epoca(self, epoca: str, agora: Optional[float] = None) -> None:
        """O enfeite do dia (ver `visual_da_epoca`): a janela pergunta-o ao
        calendário, a máquina só o guarda. Mudar de época recomeça a
        contagem dos confettis — a meia-noite da passagem de ano começa com
        uma chuvada."""
        epoca = epoca if epoca in EPOCAS else ""
        if epoca != self.epoca:
            self.epoca = epoca
            self._epoca_desde = self._agora(agora)

    def confettis(self, agora: Optional[float] = None) -> bool:
        """Chuvadas curtas e espaçadas, não o dia inteiro: confettis sem
        parar seriam ruído (e um tique a 30 quadros por segundo)."""
        if self.epoca != "confettis":
            return False
        decorrido = self._agora(agora) - self._epoca_desde
        return decorrido % CONFETTIS_CADA_S < CONFETTIS_S

    # ------------------------------------------------------------ foco
    def foco_restante(self, agora: Optional[float] = None) -> Optional[float]:
        if self._foco is None:
            return None
        if self._foco["pausado"]:
            return self._foco["restante"]
        return max(0.0, self._foco["restante"] - (self._agora(agora) - self._foco["em"]))

    def _texto_do_foco(self, agora: float) -> str:
        restante = self.foco_restante(agora)
        if restante is None:
            return ""
        relogio = relogio_foco(restante)
        if self._foco["pausado"]:
            return f"Foco em pausa · {relogio}"
        tema = self._foco["tema"]
        return resumir_para_pilula(f"{tema} · {relogio}" if tema else f"Foco · {relogio}", 60)

    def _receber_foco(self, evento: dict, agora: float) -> None:
        """Evento "foco" do servidor (core/foco.py: para_json + "evento").
        É ESTADO, não texto: vale mesmo na janela do histórico, porque é
        assim que uma pílula relançada a meio de um foco o volta a ver."""
        qual = str(evento.get("evento") or "")
        if evento.get("ativo"):
            try:
                restante = float(evento.get("restante_s") or 0.0)
            except (TypeError, ValueError):
                restante = 0.0
            self._foco = {"pausado": bool(evento.get("pausado")), "restante": restante,
                          "em": agora, "tema": str(evento.get("tema") or "")[:40]}
            self._foco_fim_ate = 0.0
            if qual == "iniciar":
                self._cartao_foco_ate = agora + CARTAO_S
            return
        self._foco = None
        self._cartao_foco_ate = 0.0
        if qual == "fim":
            self._foco_fim_ate = agora + LEMBRETE_S

    # ------------------------------------------------------------ cartões
    @staticmethod
    def _titulo_do_cartao(evento: dict) -> Optional[str]:
        """"acao" de lista/nota que ACRESCENTA → o título do cartão. O resto
        (mostrar, tirar, limpar) não merece cartão: a resposta já o diz."""
        ferramenta = evento.get("ferramenta")
        args = evento.get("argumentos") or {}
        if isinstance(args, dict) and isinstance(args.get("argumentos"), dict):
            args = args["argumentos"]
        if not isinstance(args, dict) or args.get("acao") != "adicionar":
            return None
        if ferramenta == "nota":
            return "Nota"
        if ferramenta == "lista":
            lista = str(args.get("lista") or "").strip()
            if lista in ("tarefas", "afazeres", "pendentes"):
                return "Tarefas"
            return f"Lista de {lista}" if lista else "Lista"
        return None

    @property
    def a_tocar(self) -> bool:
        return self._a_tocar

    @property
    def mudo(self) -> bool:
        return self.estado_servidor == "mudo"

    def comando_mudo(self) -> dict:
        """O que mandar ao /ws para alternar o microfone. "alternar" num
        turno em curso INTERROMPE a resposta em vez de mutar (ver app.py),
        por isso só se usa para sair do mudo; para entrar, "mutar"."""
        return {"cmd": "alternar"} if self.mudo else {"cmd": "mutar"}

    # ------------------------------------------------------------ eventos
    def receber(self, evento: dict, agora: Optional[float] = None) -> None:
        if not isinstance(evento, dict):
            return
        agora = self._agora(agora)
        tipo = evento.get("tipo")
        texto = str(evento.get("texto") or "")
        textos_valem = agora >= self._ignorar_textos_ate

        if tipo == "estado":
            novo = str(evento.get("estado") or "")
            if novo == "processando" and self.estado_servidor != "processando":
                self._frase = ""
            if novo in ("ouvindo", "mudo"):
                self._frase = ""
            if novo != "ouvindo":
                self._seguimento_ate = 0.0
            self.estado_servidor = novo
        elif tipo == "voz_detectada":
            self._ultima_voz = agora
        elif tipo == "seguimento":
            # Depois de responder, o JARVIS ouve a próxima fala sem o nome
            # (interfaces/voice_loop.py): a pílula fica atenta esse tempo.
            try:
                segundos = float(evento.get("segundos") or 0)
            except (TypeError, ValueError):
                segundos = 0.0
            self._seguimento_ate = agora + segundos if evento.get("ativo") else 0.0
        elif tipo == "desligando":
            self.desligou()
        elif tipo == "foco":
            self._receber_foco(evento, agora)
        elif not textos_valem:
            return
        elif tipo == "acao":
            titulo = self._titulo_do_cartao(evento)
            if titulo is not None:
                self._cartao_pendente = (titulo, agora + CARTAO_PENDENTE_S)
        elif tipo == "transcricao":
            lembrete = texto_do_lembrete(texto)
            if lembrete is not None:
                self._lembrete = resumir_para_pilula(lembrete, LIMITE_CARTAO)
                self._lembrete_ate = agora + LEMBRETE_S
                return
            self._ouvido = resumir_para_pilula(texto)
            self._ouvido_ate = agora + TEXTO_OUVIDO_S
            self._resposta_ate = 0.0       # pergunta nova apaga a resposta velha
            if e_agradecimento(texto):
                self._feliz_ate = agora + FELIZ_S
                self._coracao = True
        elif tipo == "frase":
            self._frase = resumir_para_pilula(texto)
        elif tipo == "resposta":
            pendente, self._cartao_pendente = self._cartao_pendente, None
            if pendente is not None and agora < pendente[1] and texto.strip():
                # "Coloquei leite na lista de compras." vai para o cartão, e
                # não se repete na pílula quando o cartão acaba.
                self._cartao = (pendente[0], resumir_para_pilula(texto, LIMITE_CARTAO),
                                "tarefa", agora + CARTAO_S)
                self._ouvido_ate = self._resposta_ate = 0.0
                return
            self._resposta = resumir_para_pilula(texto)
            self._resposta_ate = agora + duracao_do_texto(self._resposta)
            self._ouvido_ate = 0.0
        elif tipo == "erro":
            self._erro_ate = agora + ERRO_S
            self._feliz_ate = 0.0
        elif tipo == "interrompido":
            self._frase = ""
            self._resposta_ate = 0.0
        elif tipo == "acao_ok":
            # Pequeno momento a celebrar: abriu o programa, ligou a TV.
            if agora >= self._feliz_ate:
                self._feliz_ate = agora + CELEBRA_S
                self._coracao = False

    # ------------------------------------------------------------ quadro
    def quadro(self, agora: Optional[float] = None) -> Quadro:
        agora = self._agora(agora)
        q = self._base(agora)
        q.acessorio = (self.acessorio_musica if self._a_tocar and self.acessorio_musica
                       else self.acessorio)
        # Música a tocar: os olhos balançam, mas só quando a pílula está à
        # toa — a dançar enquanto fala pareceria que não está a ouvir.
        q.danca = self._a_tocar and q.visual in (Visual.REPOUSO, Visual.MUSICA)
        q.epoca = self.epoca
        q.confettis = (self.confettis(agora)
                       and q.visual in (Visual.REPOUSO, Visual.MUSICA, Visual.FELIZ))
        # Ecrã inteiro (jogo, vídeo, apresentação): sai do caminho. Um
        # lembrete que toca é a exceção — é para ser visto, e dura segundos.
        q.escondida = self.escondida(agora) or (
            self.esconder_em_ecra_inteiro and self.ecra_inteiro
            and q.visual != Visual.LEMBRETE)
        return q

    def _controlos_visiveis(self, agora: float) -> bool:
        """⏮⏯⏭ com o rato POUSADO na pílula — o mesmo meio segundo que a
        acorda para cliques: com os botões à vista, o clique tem de lhes
        chegar, não atravessar para a janela de baixo. Ficam um instante
        depois de o rato sair, para não piscarem na borda."""
        if not self.musica_habilitada or self._faixa is None:
            return False
        if self._rato_desde is not None and (
                not self.atravessar_cliques
                or agora - self._rato_desde >= PAUSA_PARA_ATRAVESSAR_S):
            self._controlos_ate = agora + CONTROLOS_GRACA_S
        return agora < self._controlos_ate

    def _base(self, agora: float) -> Quadro:
        if not self.conectada:
            return Quadro(Visual.DORMINDO)

        # Texto que ainda está dentro do prazo, pela ordem de interesse.
        texto, tipo_texto = "", ""
        if agora < self._resposta_ate and self._resposta:
            texto, tipo_texto = self._resposta, "resposta"
        elif agora < self._ouvido_ate and self._ouvido:
            texto, tipo_texto = self._ouvido, "ouvido"

        if agora < self._erro_ate:
            return Quadro(Visual.ERRO)
        if agora < self._lembrete_ate:
            return Quadro(Visual.LEMBRETE, self._lembrete, "lembrete",
                          pulsar=True, cartao="Lembrete", destaque="lembrete")
        if agora < self._foco_fim_ate:
            return Quadro(Visual.LEMBRETE, "Acabou o foco. Hora de uma pausa.", "lembrete",
                          pulsar=True, cartao="Foco", destaque="foco")
        if agora < self._cartao_foco_ate and self._foco is not None:
            return Quadro(Visual.CARTAO, self._texto_do_foco(agora), "foco",
                          cartao="Foco", destaque="foco")
        titulo, texto_cartao, destaque, ate = self._cartao
        if agora < ate:
            return Quadro(Visual.CARTAO, texto_cartao, "lembrete", cartao=titulo,
                          destaque=destaque)
        if agora < self._feliz_ate:
            return Quadro(Visual.FELIZ, texto, tipo_texto,
                          olhos_coracao=self._coracao)
        if self.estado_servidor == "falando":
            if self._frase:
                texto, tipo_texto = self._frase, "resposta"
            return Quadro(Visual.FALANDO, texto, tipo_texto)
        if self.estado_servidor == "processando":
            return Quadro(Visual.PENSANDO, texto, tipo_texto)
        desde_voz = agora - self._ultima_voz
        if self.estado_servidor == "ouvindo" and desde_voz < VOZ_RECENTE_S:
            nivel = max(0.0, 1.0 - desde_voz / VOZ_RECENTE_S)
            return Quadro(Visual.OUVINDO, texto, tipo_texto, nivel=nivel)
        # Foco a correr: o tempo a descer, quando não há outro texto à vista.
        if not texto and self._foco is not None:
            texto, tipo_texto = self._texto_do_foco(agora), "foco"
        if self.estado_servidor == "ouvindo" and agora < self._seguimento_ate:
            return Quadro(Visual.OUVINDO, texto, tipo_texto)    # atenta, barras quietas
        if self.mudo:
            return Quadro(Visual.MUDO, texto, tipo_texto)
        if self._controlos_visiveis(agora):
            artista, nome = self._faixa
            return Quadro(Visual.MUSICA, resumir_para_pilula(
                f"{nome} — {artista}" if artista else nome), "controlos",
                controlos=True, a_tocar=self._a_tocar, progresso=self.progresso(agora))
        # A música nova espreita por cima do relógio do foco (são 4 s), mas
        # não por cima de uma resposta que ainda se está a ler.
        if tipo_texto in ("", "foco") and agora < self._musica_ate:
            return Quadro(Visual.MUSICA, self._musica_texto, "musica",
                          a_tocar=True, progresso=self.progresso(agora))
        return Quadro(Visual.REPOUSO, texto, tipo_texto)

    # ------------------------------------------------------- cliques
    def deve_atravessar(self, rato_dentro: bool, agora: Optional[float] = None) -> bool:
        """Os cliques passam através da pílula?

        Ela fica no topo do ecrã, por cima da barra de título das janelas
        maximizadas — que é por onde se arrastam. Em repouso, um clique de
        passagem tem de chegar à janela de baixo. Mas a pílula também se
        clica (painel, menu). O meio-termo: pousar o rato nela por meio
        segundo "acorda-a"; um clique rápido de passagem atravessa.
        Ocupada (a ouvir, a falar...) é sempre clicável.
        """
        agora = self._agora(agora)
        if not rato_dentro:
            self._rato_desde = None
        elif self._rato_desde is None:
            self._rato_desde = agora
        if not self.atravessar_cliques:
            return False
        if self.quadro(agora).visual not in VISUAIS_QUIETOS:
            return False
        if self._rato_desde is None:
            return True
        return agora - self._rato_desde < PAUSA_PARA_ATRAVESSAR_S


# ---------------------------------------------------------------- animação
class Piscador:
    """Piscadelas a intervalos aleatórios — olhos que piscam a compasso fixo
    parecem um relógio, não alguém. De vez em quando, uma dupla."""

    DURACAO_S = 0.14

    def __init__(self, rng: Optional[random.Random] = None, agora: float = 0.0):
        self._rng = rng or random.Random()
        self._proxima = agora + self._intervalo()
        self._fim = -1.0
        self._dupla_pendente = False

    def _intervalo(self) -> float:
        return self._rng.uniform(2.2, 6.0)

    def fechado(self, agora: float) -> float:
        """0 = aberto, 1 = fechado (com rampa, para não ser um corte seco)."""
        if agora >= self._proxima:
            self._fim = agora + self.DURACAO_S
            if self._dupla_pendente:
                self._dupla_pendente = False
                self._proxima = agora + self._intervalo()
            elif self._rng.random() < 0.18:
                self._dupla_pendente = True
                self._proxima = agora + self.DURACAO_S + 0.12
            else:
                self._proxima = agora + self._intervalo()
        if agora >= self._fim:
            return 0.0
        fase = 1.0 - (self._fim - agora) / self.DURACAO_S      # 0 → 1
        return max(0.0, min(1.0, 1.0 - abs(2.0 * fase - 1.0)))  # 0 → 1 → 0


def olhar_para_os_lados(t: float, amplitude: float = 1.0) -> float:
    """A pensar: os olhos vão à esquerda, param, vão à direita, param.
    Devolve -amplitude..amplitude. Um seno puro parecia um pêndulo."""
    ciclo = (t % 2.4) / 2.4
    alvo = math.sin(ciclo * 2 * math.pi)
    return amplitude * max(-1.0, min(1.0, alvo * 1.6))


def deslocamento_rolar(largura_texto: float, largura_area: float, t: float,
                       velocidade: float = 55.0, pausa: float = 0.9) -> float:
    """Quanto o texto anda para a esquerda no instante `t` (desde que
    apareceu). Cabe? Não anda. Não cabe? Pausa, rola até ao fim, pausa,
    volta ao início — uma linha que se lê inteira sem crescer a pílula."""
    excesso = largura_texto - largura_area
    if excesso <= 0:
        return 0.0
    percurso = excesso / velocidade
    ciclo = pausa + percurso + pausa
    fase = t % ciclo
    if fase < pausa:
        return 0.0
    if fase < pausa + percurso:
        return (fase - pausa) * velocidade
    return excesso


# ---------------------------------------------------------------- cores
_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def cor_valida(cor: str) -> bool:
    return bool(_HEX.match(cor or ""))


def _rgb(cor: str) -> tuple:
    c = cor.lstrip("#")
    if len(c) == 3:
        c = "".join(x * 2 for x in c)
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def misturar(cor_a: str, cor_b: str, t: float) -> str:
    """Cor entre a e b (t=0 → a, t=1 → b). O Tk não tem transparência por
    item; "texto a 60%" é texto numa cor já misturada com o fundo."""
    a, b = _rgb(cor_a), _rgb(cor_b)
    t = max(0.0, min(1.0, t))
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


def cor_chave(usadas: Iterable[str]) -> str:
    """A cor que o Windows torna transparente (-transparentcolor) — tudo o
    que a tiver some, incluindo os cliques. Tem de ser uma que a pílula
    nunca pinta, senão abre buracos nos olhos de quem escolher essa cor."""
    usadas_rgb = {_rgb(c) for c in usadas if cor_valida(c)}
    for candidata in ("#010203", "#fe00fe", "#00fe01", "#123456"):
        if _rgb(candidata) not in usadas_rgb:
            return candidata
    return "#0a0b0c"
