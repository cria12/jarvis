# -*- coding: utf-8 -*-
"""Palmas = chegada: duas palmas rápidas e o JARVIS recebe você.

DUAS PEÇAS, SEPARADAS DE PROPÓSITO

  DetectorPalmas   puro: recebe blocos de áudio e diz "agora" quando ouve uma
                   dupla palma. Não abre microfone, não fala, não sabe de
                   apps. É por isso que dá para testá-lo com sinais sintéticos
                   em numpy — e é nos testes que se decide se ele presta.
  RotinaChegada    o que acontece depois: saudação, resumo curto e o perfil de
                   trabalho com as suas apps. Produz os mesmos eventos que o
                   assistente produz, e o loop de voz fala-os como um turno.

O DETECTOR NÃO ABRE UM SEGUNDO MICROFONE. Analisa os mesmos blocos que o loop
de voz já lê. Abrir e fechar áudio a partir de várias threads crashava o
processo inteiro (0xc0000005 no PortAudio) — ver a trava global em
adapters/audio.py. Um detector de palmas não vale esse risco.

O QUE É UMA PALMA, PARA ESTE MÓDULO
  1. Sobe DE REPENTE: o nível salta muito acima do ruído de fundo (adaptativo)
     e muito acima do que se ouvia nos ~64 ms anteriores.
  2. Morre DEPRESSA e FICA morta: cai 12 dB abaixo do próprio pico em menos
     de ~120 ms e não volta a subir nos 100 ms seguintes. Fala não faz isto —
     a vogal segura a energia por centenas de ms, e quando a sílaba começa
     com um "p" ou um "t" que soa como estalo, a vogal volta a subir logo a
     seguir.
  3. É AGUDA: palma tem energia espalhada até aos kHz. Porta a bater, murro
     na mesa e vogais vivem nos graves.

O QUE É UMA DUPLA PALMA
  Exatamente duas palmas, de força parecida, com 150-700 ms entre elas,
  SOZINHAS: nenhum outro estalo no segundo anterior, nenhum entre elas e
  nenhum na janela a seguir. Três palmas, aplauso, teclado a bater, a TV com
  palmas da plateia — tudo isso tem um terceiro estalo por perto e NÃO dispara.

Disparar sem querer é muito pior do que falhar uma vez: falhar custa bater
palmas de novo; disparar abre três programas e fala no meio de uma chamada.
Por isso os limiares são conservadores e há um bloqueio de 30 s após disparar.
"""
from __future__ import annotations

import math
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Deque, Iterator, List, Optional

import numpy as np

# Análise em sub-blocos de 8 ms. O loop entrega quadros de 32 ms (o tamanho
# que o Silero exige), grossos demais para medir uma palma — que dura 5-20 ms
# e cuja cauda de reverberação é o que separa "palma" de "porta".
SUB_MS = 8.0
# Quanto tempo antes de uma palma tem de estar calmo (subida repentina).
PRE_MS = 64.0
# Duração máxima de uma palma: do início até cair QUEDA_DB abaixo do pico.
DURACAO_MAX_MS = 120.0
QUEDA_DB = 12.0
# Depois de cair, a palma tem de FICAR em baixo este tempo. Uma sílaba que
# começa com estalo ("tá") cai entre o "t" e a vogal, mas volta a subir.
CAUDA_MS = 100.0
# Intervalo aceite entre as duas palmas. Abaixo de 150 ms é rajada (aplauso,
# eco de uma batida); acima de 700 ms já não soa como "duas palmas rápidas".
INTERVALO_MIN_S = 0.15
INTERVALO_MAX_S = 0.70
# Silêncio exigido ANTES da primeira palma e DEPOIS da segunda. É o que
# separa uma dupla palma de um aplauso, de alguém a escrever ao teclado ou de
# três palmas.
SOSSEGO_ANTES_S = 0.8
ESPERA_DEPOIS_S = 0.70
# As duas palmas da mesma pessoa têm força parecida. Uma batida forte
# seguida de um estalo fraco (porta e depois a fechadura) não é dupla palma.
DIFERENCA_MAX_DB = 10.0
# Um estalo mais de 18 dB abaixo das palmas em curso é eco delas, não outro.
ECO_DB = 18.0
# Tempo de aquecimento do ruído de fundo antes de aceitar qualquer palma.
AQUECIMENTO_S = 0.25


@dataclass
class Palma:
    t: float          # início, em segundos de áudio analisado
    pico_db: float
    duracao_ms: float
    agudos: float


def limiares(sensibilidade: float) -> dict:
    """Converte a sensibilidade (0 = surdo, 1 = ouve tudo) nos limiares.

    Uma só alavanca para o utilizador. Mais sensível quer dizer: palma mais
    fraca face ao ruído de fundo, pico absoluto mais baixo e menos exigência
    de agudos. Os limites de TEMPO (duração, intervalo, silêncio) não mudam —
    são eles que separam palma de fala, e mexer neles por "sensibilidade"
    trocaria falhas por disparos falsos.
    """
    s = min(1.0, max(0.0, float(sensibilidade)))
    return {
        # Quanto acima do ruído de fundo o pico tem de estar.
        "acima_do_piso_db": 24.0 - 16.0 * s,          # 0.5 -> 16 dB
        # Pico absoluto mínimo (dBFS): teclado e rato ficam abaixo disto.
        "pico_min_dbfs": -14.0 - 16.0 * s,            # 0.5 -> -22 dBFS
        # Subida face aos ~64 ms anteriores.
        "salto_db": 16.0 - 6.0 * s,                   # 0.5 -> 13 dB
        # Fração de energia "aguda" (diferença de amostras / sinal).
        "agudos_min": 0.20 - 0.14 * s,                # 0.5 -> 0.13
    }


def _db(x: float) -> float:
    return 20.0 * math.log10(max(float(x), 1e-9))


class DetectorPalmas:
    """Deteta DUPLA palma em blocos float32 mono à taxa do loop.

    `alimentar(bloco)` devolve True no bloco em que a dupla palma se confirma
    (depois da janela de silêncio a seguir à segunda). Blocos int16 em bytes,
    como os do microfone, entram por `alimentar_pcm16`.

    Cada estalo passa por três fases: CALMO (à espera de uma subida), ESTALO
    (subiu; à espera de cair QUEDA_DB abaixo do pico) e CAUDA (caiu; tem de
    FICAR em baixo por CAUDA_MS). A cauda é o que trava a fala: o "t" de "tá"
    sobe e cai como uma palma, mas a vogal que vem a seguir volta a subir.

    O relógio do PADRÃO é o próprio áudio (amostras analisadas): os testes
    alimentam dez segundos de sinal num milissegundo e tudo continua exato.
    Só o BLOQUEIO depois de disparar usa o relógio de parede (`relogio`), porque
    "não volto a disparar nos próximos 30 s" é uma promessa em tempo real —
    o loop deixa de alimentar o detector enquanto fala.
    """

    def __init__(self, taxa: int = 16000, sensibilidade: float = 0.5,
                 bloqueio_s: float = 30.0,
                 relogio: Callable[[], float] = time.monotonic):
        self.taxa = int(taxa)
        self.lim = limiares(sensibilidade)
        self.bloqueio_s = float(bloqueio_s)
        self.relogio = relogio
        self._n_sub = max(16, int(round(self.taxa * SUB_MS / 1000.0)))
        self._n_pre = max(2, int(round(PRE_MS / SUB_MS)))
        self._dur_max = int(math.ceil(DURACAO_MAX_MS / SUB_MS))
        self._n_cauda = int(math.ceil(CAUDA_MS / SUB_MS))
        self._piso_db: Optional[float] = None
        self._bloqueado_ate = -math.inf
        self.disparos = 0
        # Diagnóstico: os últimos estalos com as medidas que os aceitaram ou
        # recusaram. É o que se olha para afinar a sensibilidade numa sala
        # real, em vez de adivinhar.
        self.estalos: Deque[dict] = deque(maxlen=20)
        self.reiniciar()

    # -------------------------------------------------------------- estado
    def reiniciar(self) -> None:
        """Esquece o padrão em curso (o loop parou de ouvir por um tempo).

        Guarda o ruído de fundo — a sala não mudou — e o bloqueio. Sem isto,
        uma palma ouvida antes de um turno e outra depois dele, a dez
        segundos de distância, contavam como dupla: o relógio do áudio não
        anda enquanto o detector não é alimentado.

        O loop chama isto a CADA quadro enquanto fala; já limpo, não refaz.
        """
        if getattr(self, "_limpo", False):
            return
        self._limpo = True
        self._resto = np.zeros(0, dtype=np.float32)
        self._t = 0.0                       # segundos de áudio analisados
        self._historico: Deque[float] = deque(maxlen=self._n_pre + 1)
        # Atividade recente FORA dos estalos (True = acima do ruído de fundo).
        # Mede "a sala estava calma?" antes da primeira palma e depois da
        # segunda; fala e TV deixam isto cheio de True.
        n_sossego = int(math.ceil(SOSSEGO_ANTES_S * 1000.0 / SUB_MS))
        self._ativos: Deque[bool] = deque(maxlen=n_sossego)
        self._fase = "calmo"                # calmo | estalo | cauda
        self._e: dict = {}                  # medidas do estalo em curso
        self._ultimo_evento = -math.inf     # início do último estalo, qualquer força
        self._pendentes: List[Palma] = []
        self._confirmar_em: Optional[float] = None
        self._ativos_depois = 0
        self._vistos_depois = 0
        # O primeiro instante de áudio tem o estalo de abrir o microfone e
        # nenhum ruído de fundo medido: nada ali conta como palma.
        self._aquecido_em = AQUECIMENTO_S

    @property
    def bloqueado(self) -> bool:
        return self.relogio() < self._bloqueado_ate

    # ------------------------------------------------------------ entrada
    def alimentar_pcm16(self, frame: bytes) -> bool:
        amostras = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
        return self.alimentar(amostras)

    def alimentar(self, bloco) -> bool:
        self._limpo = False
        x = np.asarray(bloco, dtype=np.float32).reshape(-1)
        if self._resto.size:
            x = np.concatenate([self._resto, x])
        n = self._n_sub
        inteiros = (x.size // n) * n
        self._resto = x[inteiros:].copy()
        disparou = False
        for i in range(0, inteiros, n):
            if self._sub_bloco(x[i:i + n]):
                disparou = True
        return disparou

    # ------------------------------------------------------------ análise
    def _sub_bloco(self, s: np.ndarray) -> bool:
        energia = float(np.dot(s, s))
        nivel = _db(math.sqrt(energia / s.size))
        pico = _db(float(np.max(np.abs(s))))
        d = np.diff(s)
        energia_dif = float(np.dot(d, d))

        t = self._t
        self._t += s.size / self.taxa
        if self._piso_db is None:
            self._piso_db = nivel
        piso = self._piso_db
        anteriores = list(self._historico)[:-1]   # ignora o sub-bloco colado
        antes = max(anteriores) if anteriores else nivel
        self._historico.append(nivel)
        lim = self.lim
        e = self._e

        if self._fase == "estalo":
            e["n"] += 1
            e["energia"] += energia
            e["dif"] += energia_dif
            e["pico_db"] = max(e["pico_db"], nivel)
            if nivel <= e["pico_db"] - QUEDA_DB:
                self._fase = "cauda"
                e["fim"] = t
                e["cauda"] = 0
            elif e["n"] > self._dur_max:
                # Energia SUSTENTADA: fala, música, TV. Não é palma — e
                # estraga qualquer dupla que estivesse a meio.
                self._terminar_estalo(t, "longo")
        elif self._fase == "cauda":
            e["cauda"] += 1
            if nivel > e["pico_db"] - QUEDA_DB / 2:
                # Voltou a subir: era o "t" de uma sílaba, não uma palma.
                self._terminar_estalo(e["fim"], "voltou a subir")
            elif e["cauda"] >= self._n_cauda:
                self._terminar_estalo(e["fim"], "")
        else:
            subida = nivel - antes
            acima = nivel - piso
            # Estalo de QUALQUER força, mesmo fraco demais para palma: só
            # serve para exigir sossego à volta da dupla. É o que apanha o
            # teclado, o rato e a conversa.
            if acima >= lim["acima_do_piso_db"] - 8.0 and subida >= lim["salto_db"] - 4.0:
                self._fase = "estalo"
                self._e = {
                    "ini": t, "n": 1, "energia": energia, "dif": energia_dif,
                    "pico_db": nivel, "acima_db": acima, "subida_db": subida,
                    "pico_dbfs": pico,
                    "forte": (t >= self._aquecido_em
                              and acima >= lim["acima_do_piso_db"]
                              and subida >= lim["salto_db"]
                              and pico >= lim["pico_min_dbfs"]),
                }
            else:
                self._ativos.append(acima >= lim["acima_do_piso_db"] / 2)
                if self._confirmar_em is not None:
                    self._vistos_depois += 1
                    self._ativos_depois += int(self._ativos[-1])
                # Ruído de fundo: desce depressa, sobe devagar (~1 s), e não
                # mexe durante um estalo — senão a própria palma subia o piso.
                if nivel < piso:
                    self._piso_db = piso + 0.3 * (nivel - piso)
                else:
                    self._piso_db = piso + 0.01 * (nivel - piso)

        # Janela de silêncio a seguir à segunda palma.
        if (self._confirmar_em is not None and self._t >= self._confirmar_em
                and self._fase == "calmo"):
            ruidoso = self._ativos_depois > 0.2 * max(1, self._vistos_depois)
            self._confirmar_em = None
            self._pendentes = []
            if not ruidoso and not self.bloqueado:
                self.disparos += 1
                self._bloqueado_ate = self.relogio() + self.bloqueio_s
                return True
        return False

    def _terminar_estalo(self, t_fim: float, recusa: str) -> None:
        """Um estalo terminou: decide se é palma e o que faz ao padrão."""
        e = self._e
        self._fase = "calmo"
        ini = e["ini"]
        sossego = ini - self._ultimo_evento
        self._ultimo_evento = ini
        # Proporção de energia nas altas, PESADA pela energia do estalo
        # inteiro: 1 - cos(w) para um tom puro, ~1 para ruído branco. Vogal e
        # porta ficam em 0,01-0,08; palma passa de 0,15.
        agudos = e["dif"] / (2.0 * e["energia"] + 1e-12)
        if not recusa and not e["forte"]:
            recusa = "fraco"
        # 23/10, palmas reais do Tiago (HyperX SoloCast): agudos de 0,06–0,10 —
        # abaixo do mínimo, e "recusadas como grave" com picos de −7 e −19
        # dBFS e subidas de 30–40 dB. Com o microfone a 16 kHz, uma palma
        # perde a parte aguda que a separava da porta nos sinais sintéticos.
        # Um estalo MUITO brusco e curto conta na mesma: a porta que bate
        # continua de fora pelo resto (é um só, sem par de força parecida e
        # sossego à volta).
        brusco = e["subida_db"] >= 24.0 and (t_fim - ini) * 1000.0 <= 60.0
        if not recusa and agudos < self.lim["agudos_min"] and not brusco:
            recusa = "grave"
        palma = None if recusa else Palma(t=ini, pico_db=e["pico_db"],
                                         duracao_ms=(t_fim - ini) * 1000.0,
                                         agudos=agudos)
        self.estalos.append({
            "t": round(ini, 3), "palma": palma is not None, "recusa": recusa,
            "duracao_ms": round((t_fim - ini) * 1000.0), "agudos": round(agudos, 3),
            "acima_db": round(e["acima_db"], 1), "subida_db": round(e["subida_db"], 1),
            "pico_dbfs": round(e["pico_dbfs"], 1), "sossego_s": round(min(sossego, 99.0), 2)})

        # O ECO da própria palma (23/10, sala do Tiago: um estalo a −53 dBFS
        # 0,34 s depois de palmas a −3/−7 dBFS) não é um terceiro estalo nem
        # estraga a dupla: muito mais fraco do que as palmas, ignora-se.
        if self._pendentes and e["pico_db"] < self._pendentes[0].pico_db - ECO_DB:
            return
        if self._confirmar_em is not None:
            # Terceiro estalo depois da dupla: três palmas, aplauso, conversa.
            self._confirmar_em = None
            self._pendentes = []
            return
        if palma is None:
            # Estalo que não é palma estraga a dupla em curso.
            self._pendentes = []
            return
        if self._pendentes:
            primeira = self._pendentes[0]
            intervalo = palma.t - primeira.t
            if (INTERVALO_MIN_S <= intervalo <= INTERVALO_MAX_S
                    and abs(palma.pico_db - primeira.pico_db) <= DIFERENCA_MAX_DB):
                self._pendentes.append(palma)
                self._confirmar_em = self._t + ESPERA_DEPOIS_S
                self._ativos_depois = 0
                self._vistos_depois = 0
                return
            # Rápido demais (rajada) ou de força diferente: não formam par.
            self._pendentes = []
        # Primeira palma de uma dupla: só depois de um segundo de sala calma —
        # sem estalos e sem fala. É o que exclui aplauso, teclado e TV.
        calma = sum(self._ativos) <= 0.1 * max(1, len(self._ativos))
        if sossego >= SOSSEGO_ANTES_S and calma:
            self._pendentes = [palma]


# ============================================================ rotina
_NOME_NA_MEMORIA = re.compile(
    r"(?:se\s+chama|nome\s+(?:é|e))\s+([A-ZÀ-Ý][\wÀ-ÿ-]+)", re.IGNORECASE)


def nome_do_dono(assistente=None, cfg_nome: str = "") -> str:
    """Quem recebe o "bem-vindo": a memória primeiro, depois config e ambiente.

    A memória vem primeiro porque é a fonte que o próprio dono corrige ("o meu
    nome é Tiago"); o config é a reserva para uma memória vazia.
    """
    mem = getattr(assistente, "memoria", None)
    if mem is not None:
        try:
            m = _NOME_NA_MEMORIA.search(mem.bloco_identidade() or "")
            if m:
                return m.group(1).strip(" .,")
        except Exception:
            pass
    return (cfg_nome or os.environ.get("JARVIS_NOME", "")).strip()


def saudacao(nome: str, hora: int) -> str:
    """"Bem-vindo, Tiago." de manhã; "Boa tarde/noite" quando é o caso."""
    alvo = f", {nome}" if nome else ""
    if 5 <= hora < 12:
        return f"Bem-vindo{alvo}."
    periodo = "Boa tarde" if 12 <= hora < 19 else "Boa noite"
    return f"{periodo}{alvo}. Bem-vindo."


def frase_hora(agora: datetime) -> str:
    h, m = agora.hour, agora.minute
    base = "É 1 hora" if h == 1 else f"São {h} horas"
    return f"{base}." if m == 0 else f"{base} e {m}."


def frase_tempo(dados: Optional[dict]) -> str:
    """Uma frase só: graus e céu, e a chuva só quando é provável."""
    if not dados:
        return ""
    texto = f"Lá fora estão {dados['temp']} graus, {dados['ceu']}"
    if int(dados.get("chuva_pct", 0)) >= 50:
        texto += f", e {dados['chuva_pct']} por cento de chance de chuva"
    return texto + "."


def frase_lembretes(assistente, agora: datetime) -> str:
    """Os lembretes que ainda faltam HOJE. Até dois: é uma frase, não a agenda."""
    ag = getattr(assistente, "agendador", None)
    if ag is None:
        return ""
    from core.resumo_dia import LEMBRETE

    inicio = agora.timestamp()
    fim = agora.replace(hour=23, minute=59, second=59).timestamp()
    try:
        # Só LEMBRETES: uma tarefa como "faça o resumo do dia às 8" é rotina
        # do JARVIS, não algo de que o dono precise de ser lembrado.
        hoje = sorted((t for t in ag.listar("ativa")
                       if t.proxima and inicio <= t.proxima <= fim
                       and LEMBRETE.match(t.pergunta or "")),
                      key=lambda t: t.proxima)
    except Exception:
        return ""
    if not hoje:
        return ""
    desc = "; ".join(f"às {time.strftime('%H:%M', time.localtime(t.proxima))} "
                     f"{LEMBRETE.sub('', t.pergunta)}" for t in hoje[:2])
    plural = "lembretes" if len(hoje) != 1 else "lembrete"
    return f"Hoje ainda tem {len(hoje)} {plural}: {desc}."


class RotinaChegada:
    """Saudação + resumo curto + perfil de trabalho com as suas apps.

    `eventos()` é um gerador de AssistantEvent, o mesmo contrato do
    assistente: o loop de voz fala-o como um turno qualquer, com barge-in,
    estados e painel de graça. E, como o loop só pede o evento seguinte depois
    de sintetizar o anterior, o tempo (rede) é procurado enquanto a saudação
    já está a tocar.
    """

    def __init__(self, cfg, assistente, agora: Optional[datetime] = None,
                 obter_tempo: Optional[Callable[[], Optional[dict]]] = None):
        self.cfg = cfg                 # Config completo (palmas + resumo)
        self.assistente = assistente
        self.agora = agora
        self.obter_tempo = obter_tempo or self._tempo_da_rede

    def _tempo_da_rede(self) -> Optional[dict]:
        r = getattr(self.cfg, "resumo", None)
        if r is None or not (r.cidade or (r.latitude and r.longitude)):
            return None
        from core.resumo_dia import secao_tempo

        sec = secao_tempo(r.cidade, r.latitude, r.longitude)
        return sec.itens[0] if sec.ok and sec.itens else None

    def apps_a_abrir(self) -> List[str]:
        rot = self.cfg.palmas.rotina
        if rot.apps:
            return list(rot.apps)
        perfis = getattr(self.assistente, "perfis", None)
        p = perfis.perfis.get(rot.perfil) if perfis is not None else None
        return list(getattr(p, "apps", []) or [])

    def abrir_apps(self) -> List[str]:
        """Abre pelas FERRAMENTAS, não por um atalho próprio.

        É o mesmo caminho de "abre o Spotify": catálogo, lista de permitidos e
        portão de segurança. Uma palma não pode abrir nada que a voz não
        abriria. "Cursor|Visual Studio Code" tenta o primeiro e cai para o
        seguinte se ele não estiver instalado.
        """
        ferr = getattr(self.assistente, "ferramentas", None)
        if ferr is None:
            return ["as ferramentas estão desligadas; não abri apps"]
        from core.tools import NOME_ABRIR

        registo: List[str] = []
        for item in self.apps_a_abrir():
            opcoes = [o.strip() for o in str(item).split("|") if o.strip()]
            for i, alvo in enumerate(opcoes):
                r = ferr.executar(NOME_ABRIR, {"alvo": alvo})
                if r.get("ok"):
                    registo.append(f"abri {r.get('alvo') or alvo}")
                    break
                if i == len(opcoes) - 1:
                    registo.append(f"{alvo} não abriu ({r.get('texto', '')[:60]})")
        return registo

    def eventos(self) -> Iterator:
        from core.assistant import AssistantEvent
        from core.generator import limpar_para_fala

        t0 = time.perf_counter()
        agora = self.agora or datetime.now()
        rot = self.cfg.palmas.rotina

        # O tempo vem da rede (até 6 s no pior caso): pede-se já, em paralelo
        # com as apps e a saudação, e espera-se por ele no máximo 4 s.
        caixa: dict = {}

        def buscar():
            try:
                caixa["dados"] = self.obter_tempo()
            except Exception:
                caixa["dados"] = None

        busca = None
        if rot.resumo:
            busca = threading.Thread(target=buscar, name="palmas-tempo", daemon=True)
            busca.start()

        # 1. Perfil e apps ANTES da fala: lançar programas é rápido, e assim
        # uma interrupção a meio da saudação não deixa a chegada a meias.
        perfis = getattr(self.assistente, "perfis", None)
        if perfis is not None and rot.perfil:
            # trocar() NÃO eleva o nível de segurança — ver core/perfis.py.
            if perfis.trocar(rot.perfil) is not None:
                yield AssistantEvent(kind="perfil", text=f"Perfil {perfis.ativo.rotulo} ativado.",
                                     sources=[perfis.para_json()], timings={"acao": 1.0})
        for linha in self.abrir_apps():
            yield AssistantEvent(kind="log", text=f"palmas: {linha}")

        # 2. Saudação.
        frases = [saudacao(nome_do_dono(self.assistente, rot.nome), agora.hour)]
        yield AssistantEvent(kind="token", text=frases[0])
        yield AssistantEvent(kind="sentence", text=limpar_para_fala(frases[0]))

        # 3. Resumo curto: hora, tempo e lembretes de hoje. Nada de notícias —
        # é uma chegada, não um noticiário.
        if rot.resumo:
            if busca is not None:
                busca.join(timeout=4.0)
            for frase in (frase_hora(agora), frase_tempo(caixa.get("dados")),
                          frase_lembretes(self.assistente, agora)):
                if frase:
                    frases.append(frase)
                    yield AssistantEvent(kind="token", text=" " + frase)
                    yield AssistantEvent(kind="sentence", text=limpar_para_fala(frase))

        total = round((time.perf_counter() - t0) * 1000, 1)
        yield AssistantEvent(kind="done", text=" ".join(frases),
                             timings={"ttft_ms": total, "total_ms": total,
                                      "retrieval_ms": 0.0, "modo": "palmas"})


def criar_detector(cfg) -> Optional[DetectorPalmas]:
    """O detector do config, ou None se as palmas estiverem desligadas."""
    p = getattr(cfg, "palmas", None)
    if p is None or not p.habilitado:
        return None
    return DetectorPalmas(taxa=cfg.audio.sample_rate, sensibilidade=p.sensibilidade,
                          bloqueio_s=p.bloqueio_s)
