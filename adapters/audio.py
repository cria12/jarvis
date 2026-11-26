"""Camada de áudio: microfone, VAD, STT, TTS e alto-falante.

DECISÃO ARQUITETURAL: o áudio é capturado e reproduzido no PRÓPRIO COMPUTADOR
(sounddevice), não no navegador. A interface web é só um painel de controle e
visualização. Isso elimina a latência de trafegar áudio por WebSocket, remove
a necessidade de WebRTC e mantém tudo funcionando mesmo com o navegador
fechado — que é o comportamento certo para um assistente de mesa.

Toda classe aqui é bloqueante por dentro, mas segura para chamar de outra
thread. O loop de voz é quem coordena.
"""
from __future__ import annotations

# OpenMP SEM espera ativa (27/10). O Silero VAD (pysilero-vad 3.x, ggml)
# corre ~31 vezes por segundo, e as threads do OpenMP ficavam a girar entre
# quadros: 298% de CPU com o JARVIS parado, o que deixava a busca nos
# documentos 2x mais lenta. Com PASSIVE: 3%, e 0,9 ms por quadro. Tem de
# estar no ambiente ANTES de qualquer biblioteca carregar o OpenMP.
import os as _os

_os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

import queue
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional

import numpy as np

from core.config import AudioCfg

INT16_MAX = 32768.0

# Tempo total para achar um dispositivo que abra, varrendo os candidatos.
BUSCA_MIC_MAX_S = 25.0

# Ordem de preferência entre as APIs de áudio do Windows. Não é gosto: foi
# medido. Um endpoint WDM-KS morto leva ~40 s para o PortAudio desistir,
# enquanto MME e WASAPI falham em milissegundos. Tentar WDM-KS por último
# derrubou a busca por uma saída de 139 s para menos de 2 s.
PRIORIDADE_HOSTAPI = ["Windows WASAPI", "MME", "Windows DirectSound", "Windows WDM-KS"]

# Quanto esperar UM dispositivo abrir antes de passar ao próximo.
#
# MEDIDO NESTA MÁQUINA: com um fone Bluetooth (HyperX Cloud Jet) definido como
# saída padrão do Windows e desligado, `sd.OutputStream(...)` não falha nem
# demora — ele NÃO VOLTA. O assistente ficou preso no arranque por mais de
# cinco minutos, sem log, sem erro, sem microfone.
#
# O orçamento de tempo que já existia neste arquivo não pegava esse caso,
# porque ele é verificado ENTRE tentativas: dentro de uma chamada que nunca
# retorna, nenhum relógio é consultado. Daí a thread — a única forma de
# desistir de uma chamada bloqueante em C é não esperar por ela.
ABRIR_DISPOSITIVO_MAX_S = 4.0


def _com_limite(fn, limite_s: float, rotulo: str):
    """Roda `fn` numa thread e desiste se ela não voltar a tempo.

    A thread abandonada continua viva (é daemon, morre com o processo). Isso é
    deliberado: um dispositivo que trava a abertura vai travar o cancelamento
    também, e ficar esperando por educação é exatamente o defeito que esta
    função existe para evitar.
    """
    caixa: dict = {}

    def alvo():
        try:
            caixa["valor"] = fn()
        except BaseException as exc:          # noqa: BLE001 — repassada abaixo
            caixa["erro"] = exc

    t = threading.Thread(target=alvo, daemon=True, name=f"abrir-{rotulo}")
    t.start()
    t.join(limite_s)
    if t.is_alive():
        raise TimeoutError(f"não respondeu em {limite_s:.0f}s")
    if "erro" in caixa:
        raise caixa["erro"]
    return caixa.get("valor")


# UMA TRAVA PARA TODO O PORTAUDIO DO PROCESSO.
#
# O servidor morria com 0xc0000005 (acesso inválido à memória) num módulo que
# o Windows não sabia nomear — 07/09, 09/09, 15/09 e duas vezes a 25/09. A
# causa: o PortAudio NÃO é thread-safe para abrir e fechar streams, e aqui
# três threads faziam isso sem coordenação:
#
#   - o vigia de ociosidade fechava o altifalante, e SOLTAVA a trava antes de
#     fechar, deixando uma janela em que o turno seguinte abria outro stream
#     no mesmo aparelho enquanto o antigo ainda fechava;
#   - o painel (mutar) e o laço de voz (voltar a ouvir) abriam e fechavam o
#     microfone em paralelo, sem trava nenhuma.
#
# A primeira data fora do padrão (15/09) é a semana em que o altifalante
# passou a ser devolvido ao sistema quando parado — exatamente o que criou a
# corrida.
#
# Reproduzido num processo à parte, abrindo e fechando entrada e saída em 6
# threads: "Windows fatal exception: access violation" e segmentation fault,
# de forma intermitente (2 em 22 rodadas sem trava). É raro — por isso o
# crash em produção aparecia uma ou duas vezes por dia, e não a toda hora. O
# faulthandler do autostart fica ligado justamente para CONFIRMAR: se voltar
# a crashar com esta trava, o próximo traceback diz onde.
#
# O prazo existe por causa de _com_limite: uma abertura que nunca volta fica
# com a trava para sempre. Sem prazo, isso congelaria o turno inteiro; com
# ele, a operação seguinte desiste em 5 s com um erro — o áudio fica
# indisponível, mas o servidor, o celular e a TV continuam de pé.
TRAVA_PORTAUDIO = threading.RLock()
PRAZO_TRAVA_S = 5.0


@contextmanager
def _portaudio(prazo_s: float = PRAZO_TRAVA_S):
    if not TRAVA_PORTAUDIO.acquire(timeout=prazo_s):
        raise TimeoutError("o dispositivo de áudio está ocupado por outra operação")
    try:
        yield
    finally:
        TRAVA_PORTAUDIO.release()


def _peso_hostapi(indice_dispositivo) -> int:
    import sounddevice as sd

    try:
        nome = sd.query_hostapis(sd.query_devices(indice_dispositivo)["hostapi"])["name"]
        return PRIORIDADE_HOSTAPI.index(nome)
    except Exception:
        return len(PRIORIDADE_HOSTAPI)


def _ordenar_por_api(pares):
    """Ordena (indice, motivo) pela prioridade de host API, mantendo o resto."""
    return sorted(pares, key=lambda par: _peso_hostapi(par[0]))

# Frases que o Whisper inventa quando recebe ruído em vez de fala. São resíduos
# do treino com legendas do YouTube. A comparação é feita em minúsculas, sem
# pontuação e só quando a frase inteira bate — para não descartar uma pergunta
# legítima que por acaso contenha as palavras.
FRASES_FANTASMA = {
    "não se preocupe", "obrigado por assistir", "obrigado", "tchau",
    "inscreva-se no canal", "legendas pela comunidade amara.org",
    "transcrição e legendas pela comunidade amara.org",
    "legendas pela comunidade", "até a próxima", "muito obrigado",
    "e aí", "olá", "continua", "fim", "vamos lá",
}


def _eh_fantasma(texto: str) -> bool:
    limpo = texto.lower().strip().strip(".!?,;:… ")
    return limpo in FRASES_FANTASMA or len(limpo) < 2


# ---------------------------------------------------------------- reprodução
class AudioPlayer:
    """Reprodução com interrupção imediata — a peça central do barge-in.

    A fila é consumida por um callback do PortAudio. O metodo stop() esvazia a
    fila e zera o buffer corrente, então o som morre em menos de um bloco
    (~23 ms) em vez de esperar a frase inteira terminar. Sem isso, "barge-in"
    viraria "espere o assistente terminar de falar e depois fale".

    O ALTO-FALANTE É DEVOLVIDO QUANDO ELE CALA.

    A primeira versão abria a saída na construção e a segurava para sempre —
    inclusive nas horas (a maioria) em que o assistente está calado. Um
    processo de fundo ocupando o endpoint de áudio o tempo todo atrapalha o
    resto do sistema, e é a mesma falha que o microfone já teve: ele ficava
    preso mesmo mutado, até `pause()` passar a fechar o stream.

    Agora a busca pelo dispositivo (cara, e cheia de armadilhas de host API)
    continua acontecendo UMA vez, na construção; o stream em si abre sob
    demanda e um vigia o fecha depois de `OCIOSO_S` sem áudio. `preparar()`
    permite abrir com antecedência, durante o STT, para o custo não aparecer
    na latência da primeira palavra.
    """

    OCIOSO_S = 5.0        # silêncio contínuo antes de devolver o dispositivo

    def __init__(self, sample_rate: int, blocksize: int = 512, device=None):
        import sounddevice as sd

        self.sample_rate = sample_rate     # taxa que o Piper entrega
        self.taxa_saida = sample_rate      # taxa que o dispositivo aceitou
        self.device = device
        self.blocksize = blocksize
        self._fila: deque = deque()
        self._atual: Optional[np.ndarray] = None
        self._pos = 0
        self._lock = threading.Lock()
        self._lock_dispositivo = threading.RLock()
        self._stream = None
        self._ocioso_desde = time.time()
        self._encerrado = threading.Event()

        def callback(outdata, frames, time_info, status):  # noqa: ARG001
            preenchido = 0
            with self._lock:  # noqa: PLR1702
                while preenchido < frames:
                    if self._atual is None or self._pos >= len(self._atual):
                        if not self._fila:
                            break
                        self._atual = self._fila.popleft()
                        self._pos = 0
                    disponivel = len(self._atual) - self._pos
                    n = min(frames - preenchido, disponivel)
                    outdata[preenchido:preenchido + n, 0] = self._atual[self._pos:self._pos + n]
                    self._pos += n
                    preenchido += n
            if preenchido < frames:
                outdata[preenchido:, 0] = 0

        # Varre DISPOSITIVO x TAXA. A taxa importa tanto quanto o dispositivo:
        # o Piper gera 22.050 Hz, e foi medido nesta máquina que nenhuma saída
        # WDM-KS aceita essa taxa — só 44.100 e 48.000. Abrir a 22.050 falhava
        # em TODOS os dispositivos e o assistente ficava mudo, parecendo
        # problema de driver quando era só taxa incompatível.
        #
        # Quando a taxa aberta difere da do Piper, `play` reamostra.
        # As tentativas ficam guardadas: cair no fallback sem dizer por quê
        # faz o assistente falar num alto-falante que ninguém está ouvindo,
        # e do lado de fora isso é idêntico a ele não falar nada.
        self.tentativas: List[str] = []
        erros = self.tentativas
        limite = time.time() + BUSCA_MIC_MAX_S
        for candidato, origem in candidatos_de_saida(device):
            if time.time() > limite and erros:
                break
            for taxa in (sample_rate, 48000, 44100):
                if time.time() > limite and erros:
                    break   # o orçamento vale por TENTATIVA, não por dispositivo
                try:
                    def abrir(c=candidato, t=taxa):
                        with _portaudio():
                            s = sd.OutputStream(
                                samplerate=t, channels=1, dtype="int16",
                                blocksize=blocksize, callback=callback, device=c)
                            s.start()
                            return s

                    stream = _com_limite(abrir, ABRIR_DISPOSITIVO_MAX_S,
                                         f"saida-{candidato}")
                    # A busca era a parte cara e já acabou: guardamos o par
                    # (dispositivo, taxa) que funciona e DEVOLVEMOS o aparelho.
                    # `play` reabre por este caminho curto quando precisar.
                    with _portaudio():
                        stream.stop()
                        stream.close()
                    self._callback = callback
                    self.device = candidato
                    self.device_nome = nome_do_dispositivo(candidato, "output")
                    self.device_origem = origem
                    self.taxa_saida = taxa
                    self._vigia = threading.Thread(
                        target=self._vigiar_ocioso, name="audio-ocioso",
                        daemon=True)
                    self._vigia.start()
                    return
                except Exception as exc:
                    erros.append(f"{origem}@{taxa}: {type(exc).__name__}")
        raise RuntimeError(
            "nenhuma saída de áudio pôde ser aberta. Tentativas — "
            + "; ".join(erros[:6]))

    def preparar(self) -> None:
        """Abre a saída com antecedência, sem tocar nada.

        Chamado quando o turno começa: o dispositivo abre durante o STT e a
        geração, então o custo não entra na latência da primeira palavra.
        """
        try:
            self._garantir_stream()
        except Exception:
            pass   # `play` tenta de novo; ficar mudo por isso seria pior

    def _garantir_stream(self) -> None:
        """Abre o stream se estiver fechado. Barato: o dispositivo já é conhecido."""
        import sounddevice as sd

        with self._lock_dispositivo:
            self._ocioso_desde = time.time()
            if self._stream is not None or self._encerrado.is_set():
                return
            with _portaudio():
                stream = sd.OutputStream(
                    samplerate=self.taxa_saida, channels=1, dtype="int16",
                    blocksize=self.blocksize, callback=self._callback,
                    device=self.device,
                )
                stream.start()
            self._stream = stream

    def _fechar_stream(self) -> None:
        with self._lock_dispositivo:
            stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            with _portaudio():
                stream.stop()
                stream.close()
        except Exception:
            pass

    def _vigiar_ocioso(self) -> None:
        """Devolve o alto-falante ao sistema depois de OCIOSO_S em silêncio."""
        while not self._encerrado.wait(0.5):
            if self._stream is None:
                continue
            if self.tocando:
                self._ocioso_desde = time.time()
                continue
            if time.time() - self._ocioso_desde >= self.OCIOSO_S:
                self._fechar_stream()

    def play(self, pcm_int16: bytes) -> None:
        if not pcm_int16:
            return
        self._garantir_stream()
        amostras = np.frombuffer(pcm_int16, dtype=np.int16)
        if self.taxa_saida != self.sample_rate:
            # Reamostragem linear. Para VOZ é suficiente: o conteúdo útil vai
            # até ~8 kHz e estamos subindo a taxa (22k -> 48k), onde a
            # interpolação não introduz aliasing audível. Um resampler
            # polifásico seria melhor em música, e custaria uma dependência.
            n = int(len(amostras) * self.taxa_saida / self.sample_rate)
            if n > 0:
                destino = np.linspace(0, len(amostras) - 1, n)
                amostras = np.interp(
                    destino, np.arange(len(amostras)), amostras.astype(np.float32)
                ).astype(np.int16)
        with self._lock:
            self._fila.append(amostras)

    def stop(self) -> None:
        """Corta o áudio agora. Idempotente.

        NÃO fecha o dispositivo: fechar leva tempo e barge-in tem de ser
        instantâneo. O vigia devolve o aparelho alguns segundos depois.
        """
        with self._lock:
            self._fila.clear()
            self._atual = None
            self._pos = 0
        self._ocioso_desde = time.time()

    @property
    def tocando(self) -> bool:
        with self._lock:
            return bool(self._fila) or (
                self._atual is not None and self._pos < len(self._atual)
            )

    def aguardar_fim(self, timeout: float = 60.0, cancelar=None) -> bool:
        """Espera o áudio acabar. Devolve False se foi cancelado no meio."""
        limite = time.time() + timeout
        while self.tocando and time.time() < limite:
            if cancelar is not None and cancelar():
                return False
            time.sleep(0.01)
        return True

    def close(self) -> None:
        self._encerrado.set()
        self.stop()
        self._fechar_stream()


# ------------------------------------------------------------------ captura
def nome_do_dispositivo(indice, tipo: str = "input") -> str:
    import sounddevice as sd

    try:
        if indice is None:
            return str(sd.query_devices(kind=tipo)["name"])
        return str(sd.query_devices(indice)["name"])
    except Exception:
        return "?"


def candidatos_de_saida(preferido=None):
    """Mesma lógica da entrada, para o alto-falante."""
    import sounddevice as sd

    candidatos = []
    if isinstance(preferido, int):
        candidatos.append((preferido, f"índice {preferido} do config"))
    elif isinstance(preferido, str) and preferido.strip():
        alvo = preferido.strip().lower()
        for i, d in enumerate(sd.query_devices()):
            if d["max_output_channels"] > 0 and alvo in str(d["name"]).lower():
                candidatos.append((i, f"nome '{preferido}' do config"))
                break
    candidatos.append((None, "padrão do sistema"))
    try:
        vistos = {c for c, _ in candidatos}
        candidatos += _ordenar_por_api([
            (i, f"fallback: {d['name'][:34]}")
            for i, d in enumerate(sd.query_devices())
            if d["max_output_channels"] > 0 and i not in vistos
        ])
    except Exception:
        pass
    return candidatos


def candidatos_de_entrada(preferido=None):
    """Ordem de tentativa para abrir o microfone: (dispositivo, motivo).

    POR QUE ISTO EXISTE — falha observada em produção.
    O Windows trocou sozinho o microfone padrão do sistema, de um HyperX
    SoloCast para a "Entrada de linha" da placa-mãe, que não tem nada plugado.
    Abrir essa entrada não dá erro rápido: o PortAudio fica ~40 s tentando e só
    então falha com "Device unavailable". O assistente inteiro parava nisso.

    Confiar no "padrão do sistema" é frágil justamente por isso. Aqui aceitamos
    um NOME (que sobrevive à renumeração dos dispositivos entre boots), depois
    o padrão, e por fim qualquer entrada que abra — nessa ordem.
    """
    import sounddevice as sd

    candidatos = []

    if isinstance(preferido, int):
        candidatos.append((preferido, f"índice {preferido} do config"))
    elif isinstance(preferido, str) and preferido.strip():
        alvo = preferido.strip().lower()
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and alvo in str(d["name"]).lower():
                candidatos.append((i, f"nome '{preferido}' do config"))
                break

    candidatos.append((None, "padrão do sistema"))

    # Ordena o resto por número de canais: dispositivos reais costumam ter
    # mais que entradas virtuais mortas.
    try:
        restantes = [
            (i, f"fallback: {d['name'][:34]}")
            for i, d in enumerate(sd.query_devices())
            if d["max_input_channels"] > 0
        ]
        vistos = {c for c, _ in candidatos}
        candidatos += _ordenar_por_api([c for c in restantes if c[0] not in vistos])
    except Exception:
        pass
    return candidatos


class MicrophoneStream:
    """Microfone em 16 kHz mono, entregando quadros de 512 amostras (32 ms).

    512 amostras não é escolha estética: é o tamanho de quadro que o Silero VAD
    exige a 16 kHz. Qualquer outro valor levanta InvalidChunkSizeError.
    """

    def __init__(self, cfg: AudioCfg, device=None):
        import sounddevice as sd

        self.cfg = cfg
        self._fila: queue.Queue = queue.Queue()
        self._ativo = threading.Event()
        self._stream = None      # None = microfone LIBERADO para outros apps

        def callback(indata, frames, time_info, status):  # noqa: ARG001
            if self._ativo.is_set():
                self._fila.put(bytes(indata))

        self._callback = callback

        escolhido = device if device is not None else cfg.input_device
        # POR QUE o dispositivo do config não foi usado.
        #
        # A queda para o padrão do sistema era silenciosa: quem escrevia
        # `input_device: "HyperX SoloCast"` no config e acabava ouvido por
        # outro microfone não tinha como saber que o preferido falhou, nem
        # com qual erro. Mesma armadilha do índice de texto: um fallback que
        # engole o motivo faz o ajuste parecer ignorado.
        self.tentativas: List[str] = []
        erros = self.tentativas
        # ORÇAMENTO DE TEMPO em vez de teto de tentativas. Falha de dispositivo
        # tem dois perfis muito diferentes, medidos nesta máquina:
        #   "Invalid device"     -> 0,0 s  (host API sem aquele endpoint)
        #   "Device unavailable" -> 40 s   (endpoint existe mas não abre)
        # Um teto fixo de N tentativas parava antes do único microfone que
        # funcionava, porque as falhas baratas vinham primeiro. O orçamento
        # deixa varrer a lista inteira quando é rápido, e corta quando trava.
        limite = time.time() + BUSCA_MIC_MAX_S
        for candidato, origem in candidatos_de_entrada(escolhido):
            if time.time() > limite and erros:
                erros.append("tempo esgotado")
                break
            try:
                # Abre só para VALIDAR o dispositivo e fecha em seguida. O
                # stream de verdade só nasce quando o usuário tira do mudo.
                #
                # Com limite por tentativa: o "Device unavailable" de 40 s
                # citado acima é o caso BOM — ele ao menos volta. Um endpoint
                # sem fio desligado pode não voltar nunca.
                def validar(c=candidato):
                    with _portaudio():
                        s = sd.InputStream(
                            samplerate=cfg.sample_rate, channels=1, dtype="int16",
                            blocksize=cfg.frame_samples, callback=callback, device=c)
                        s.start()
                        s.stop()
                        s.close()

                _com_limite(validar, ABRIR_DISPOSITIVO_MAX_S,
                            f"entrada-{candidato}")
                self.device = candidato
                self.device_nome = nome_do_dispositivo(candidato)
                self.device_origem = origem
                return
            except Exception as exc:
                erros.append(f"{origem}: {type(exc).__name__}")

        raise RuntimeError(
            "nenhum microfone pôde ser aberto. Tentativas — " + "; ".join(erros)
        )

    def _abrir(self) -> None:
        import sounddevice as sd

        with _portaudio():
            # Verificação DENTRO da trava: duas chamadas a resume() ao mesmo
            # tempo (painel e laço de voz) abriam dois streams no mesmo
            # microfone quando a verificação ficava do lado de fora.
            if self._stream is not None:
                return
            stream = sd.InputStream(
                samplerate=self.cfg.sample_rate, channels=1, dtype="int16",
                blocksize=self.cfg.frame_samples, callback=self._callback,
                device=self.device,
            )
            stream.start()
            self._stream = stream

    def resume(self) -> None:
        """Assume o microfone e começa a captar."""
        with self._fila.mutex:
            self._fila.queue.clear()
        try:
            self._abrir()
        except Exception:
            # Dispositivo sumiu (desconectado, tomado por outro app). Fica
            # inativo em vez de derrubar o loop de voz.
            self._ativo.clear()
            raise
        self._ativo.set()

    def pause(self) -> None:
        """LIBERA o microfone de verdade, fechando o stream.

        Não basta parar de ler os quadros: enquanto o stream existe, o Windows
        mostra o microfone como "em uso" e, dependendo do host API, nenhum
        outro programa consegue capturar — o usuário relatou exatamente isso,
        que o assistente "desativou o microfone dele". Um assistente mudo não
        tem motivo nenhum para continuar segurando o dispositivo.
        """
        self._ativo.clear()
        try:
            with _portaudio():
                stream, self._stream = self._stream, None
                if stream is not None:
                    stream.stop()
                    stream.close()
        except Exception:
            pass

    @property
    def ativo(self) -> bool:
        return self._ativo.is_set()

    @property
    def aberto(self) -> bool:
        return self._stream is not None

    def read(self, timeout: float = 0.5) -> Optional[bytes]:
        try:
            return self._fila.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        self.pause()


# ---------------------------------------------------------------------- VAD
class TurnDetector:
    """Detecta início e fim de um turno de fala com o Silero VAD.

    O preroll resolve um defeito clássico: quando o VAD confirma que há fala,
    a primeira sílaba já passou. Guardamos os últimos ~320 ms num buffer
    circular e os incluímos no áudio enviado ao Whisper — sem isso, "Qual é o
    prazo?" chega ao STT como "al é o prazo?".
    """

    def __init__(self, cfg: AudioCfg):
        from pysilero_vad import SileroVoiceActivityDetector

        self.cfg = cfg
        self._vad = SileroVoiceActivityDetector()
        self._preroll: deque = deque(maxlen=cfg.ms_to_frames(cfg.vad_preroll_ms))
        self._buffer: List[bytes] = []
        self._falando = False
        self._quadros_fala = 0
        self._quadros_silencio = 0
        self._quadros_fala_total = 0
        self._n_fala = cfg.ms_to_frames(cfg.vad_speech_ms)
        self._n_silencio = cfg.ms_to_frames(cfg.vad_silence_ms)
        self._max_quadros = cfg.ms_to_frames(cfg.max_utterance_s * 1000)
        self._min_quadros = cfg.ms_to_frames(cfg.min_utterance_ms)

    @property
    def falando(self) -> bool:
        return self._falando

    @property
    def quadros_fala_seguidos(self) -> int:
        """Quantos quadros de fala consecutivos até agora. Usado pelo barge-in."""
        return self._quadros_fala

    def reset(self) -> None:
        self._vad.reset()
        self._preroll.clear()
        self._buffer.clear()
        self._falando = False
        self._quadros_fala = 0
        self._quadros_silencio = 0
        self._quadros_fala_total = 0

    def process(self, frame: bytes) -> Optional[bytes]:
        """Consome um quadro. Devolve o áudio do turno quando ele se encerra."""
        prob = self._vad(frame)
        eh_fala = prob >= self.cfg.vad_threshold

        if not self._falando:
            self._preroll.append(frame)
            if eh_fala:
                self._quadros_fala += 1
                if self._quadros_fala >= self._n_fala:
                    self._falando = True
                    self._buffer = list(self._preroll)  # o preroll entra no turno
                    self._quadros_silencio = 0
                    self._quadros_fala_total = self._quadros_fala
            else:
                self._quadros_fala = 0
            return None

        self._buffer.append(frame)
        if eh_fala:
            self._quadros_silencio = 0
            self._quadros_fala_total += 1
        else:
            self._quadros_silencio += 1
            if self._quadros_silencio >= self._n_silencio:
                return self._encerrar()

        if len(self._buffer) >= self._max_quadros:
            return self._encerrar()
        return None

    def _encerrar(self) -> Optional[bytes]:
        """Fecha o turno, descartando o que for curto demais para ser fala.

        A medida é o total de quadros classificados como FALA, não o tamanho do
        buffer. O buffer inclui preroll (~320 ms) e o silêncio final (~500 ms):
        medi-lo faria qualquer clique de 30 ms parecer um enunciado de 850 ms,
        e o filtro anti-tosse nunca descartaria nada.
        """
        audio = b"".join(self._buffer)
        curto = self._quadros_fala_total < self._min_quadros
        self.reset()
        return None if curto else audio


# ---------------------------------------------------------------------- STT
# VRAM livre mínima (MiB) para cada degrau do Whisper na GPU, medido a 25/11
# com folga: medium float16 falhou com 1,8 GB livres; medium int8_float16 usa
# ~1,0 GB; small int8_float16 ~0,5 GB.
VRAM_WHISPER_MIB = {"float16": 2400, "int8_float16": 1500, "small": 750}


class SpeechToText:
    """Transcrição com escolha automática de dispositivo.

    A regra original do projeto era "a GPU é território exclusivo do LLM".
    A medição derrubou essa regra para o STT: o Whisper small custa ~127 ms na
    GPU contra ~1.400 ms na CPU, e 1,3 s era metade do orçamento inteiro de
    latência da conversa. O modelo ocupa apenas ~0,6 GB de VRAM.

    A regra que sobrou, e continua valendo: embeddings e reranker NUNCA vão
    para a GPU — são chamados em lote na ingestão e disputariam VRAM com o LLM
    justamente durante a geração.

    Como a folga é apertada (LLM + Whisper ≈ 7,6 GB de 8,1 GB), qualquer falha
    de CUDA cai de volta para CPU automaticamente em vez de derrubar o
    assistente.
    """

    def __init__(self, cfg: AudioCfg, model_dir: Path):
        from adapters.cuda_setup import (cuda_disponivel, preparar_cuda,
                                         vram_livre_mib)

        preparar_cuda()  # precisa vir ANTES do import do faster_whisper
        from faster_whisper import WhisperModel

        self.cfg = cfg
        raiz = str(model_dir / "whisper")

        # Cada dispositivo usa o modelo que faz sentido nele: na GPU o medium
        # custa só 56 ms a mais que o small; na CPU custaria ~4 s.
        tentativas = []
        if cfg.stt_device in ("auto", "cuda") and cuda_disponivel():
            # ESCADA PELA VRAM LIVRE (Linux, 25/11). O qwen3:8b fica residente
            # com 5,8 GB e o que sobra varia com as apps abertas (1,2-1,8 GB
            # medidos). Uma tentativa que dá "out of memory" PRENDE a VRAM
            # (ver vram_livre_mib), por isso só se tenta o que cabe. Mesmo o
            # small na GPU (~70 ms) ganha ao small na CPU (~1.000 ms).
            livre = vram_livre_mib()
            for modelo, compute, minimo in (
                    (cfg.stt_model, "float16", VRAM_WHISPER_MIB["float16"]),
                    (cfg.stt_model, "int8_float16", VRAM_WHISPER_MIB["int8_float16"]),
                    (cfg.stt_model_cpu, "int8_float16", VRAM_WHISPER_MIB["small"])):
                if livre is None or livre >= minimo:
                    tentativas.append(("cuda", compute, modelo))
                    if livre is None:
                        break      # sem medida: só a tentativa original
        tentativas.append(("cpu", cfg.stt_compute_type, cfg.stt_model_cpu))

        ultimo_erro = None
        for device, compute, modelo in tentativas:
            try:
                self._model = WhisperModel(
                    modelo, device=device, compute_type=compute,
                    cpu_threads=cfg.stt_cpu_threads, download_root=raiz,
                )
                if device == "cuda":
                    # Na GPU o "out of memory" pode vir só na 1ª inferência
                    # (o espaço de trabalho é alocado aí, não no carregamento).
                    # Uma transcrição de 1 s de silêncio AQUI faz essa falha
                    # cair na próxima tentativa, em vez de deixar o STT morto.
                    segs, _ = self._model.transcribe(
                        np.zeros(cfg.sample_rate, dtype=np.float32),
                        language=cfg.stt_language, beam_size=1)
                    list(segs)
                self.device = device
                self.compute_type = compute
                self.modelo = modelo
                break
            except Exception as exc:
                ultimo_erro = exc
                self._model = None   # solta a VRAM antes da próxima tentativa
        else:
            raise RuntimeError(f"Não foi possível carregar o Whisper: {ultimo_erro}")

    def transcribe(self, pcm_int16: bytes) -> str:
        """Transcreve o turno, descartando alucinações sobre ruído.

        O Whisper NUNCA devolve vazio: alimentado com ruído ambiente, ele
        inventa uma frase plausível. Observado nesta máquina: um ruído de fundo
        virou "Não se preocupe!", e o assistente respondeu educadamente a algo
        que ninguém disse. Como o modelo foi treinado com legendas do YouTube,
        as invenções são previsíveis — daí a lista de frases-fantasma.

        Três filtros, do mais barato ao mais específico:
          1. no_speech_prob  -> o próprio modelo estimando que ali não há fala
          2. avg_logprob     -> confiança baixa demais para ser transcrição real
          3. lista de frases -> os bordões de legenda que o treino gravou
        """
        audio = np.frombuffer(pcm_int16, dtype=np.int16).astype(np.float32) / INT16_MAX
        segmentos, _ = self._model.transcribe(
            audio,
            language=self.cfg.stt_language,
            beam_size=self.cfg.stt_beam_size,
            vad_filter=False,                  # o Silero já recortou o turno
            condition_on_previous_text=False,  # evita arrastar contexto anterior
            temperature=0.0,
            no_speech_threshold=self.cfg.stt_no_speech_threshold,
            # O nome do assistente que o Whisper não conhece (ver stt_dica).
            initial_prompt=(self.cfg.stt_dica or None),
        )

        aceitos = []
        for s in segmentos:
            if getattr(s, "no_speech_prob", 0.0) > self.cfg.stt_no_speech_threshold:
                continue
            if getattr(s, "avg_logprob", 0.0) < self.cfg.stt_min_logprob:
                continue
            texto = s.text.strip()
            if _eh_fantasma(texto):
                continue
            aceitos.append(texto)

        return " ".join(aceitos).strip()

    def warmup(self) -> None:
        self.transcribe(np.zeros(self.cfg.sample_rate // 2, dtype=np.int16).tobytes())


# ---------------------------------------------------------------------- TTS
class TextToSpeech:
    def __init__(self, cfg: AudioCfg, model_dir: Path):
        from piper import PiperVoice, SynthesisConfig

        caminho = model_dir / "piper" / (cfg.tts_voice + ".onnx")
        if not caminho.exists():
            raise FileNotFoundError(
                "Voz Piper não encontrada: " + str(caminho) + "\nBaixe com: "
                "python -m piper.download_voices " + cfg.tts_voice
                + " --download-dir " + str(model_dir / "piper")
            )
        self._voice = PiperVoice.load(str(caminho))
        self._syn = SynthesisConfig(length_scale=cfg.tts_length_scale)
        self.sample_rate = self._voice.config.sample_rate

    def synthesize(self, texto: str) -> bytes:
        partes = [
            c.audio_int16_bytes
            for c in self._voice.synthesize(texto, syn_config=self._syn)
        ]
        return b"".join(partes)

    def warmup(self) -> None:
        """A primeira inferência ONNX otimiza o grafo e leva ~1,6 s.

        Medido nesta máquina: a frio a síntese roda a 1,8x tempo real; a
        quente, a 16-24x. Sem este aquecimento a primeira resposta falada sai
        com cerca de 1,5 s de atraso extra.
        """
        self.synthesize("Sistema pronto.")


# ------------------------------------------------------------- dispositivos
def listar_dispositivos() -> dict:
    """Enumera entradas e saídas de áudio para os seletores do painel."""
    import sounddevice as sd

    padrao_in, padrao_out = sd.default.device
    entradas, saidas = [], []
    for i, d in enumerate(sd.query_devices()):
        item = {"id": i, "nome": d["name"], "taxa": int(d["default_samplerate"])}
        if d["max_input_channels"] > 0:
            entradas.append({**item, "padrao": i == padrao_in})
        if d["max_output_channels"] > 0:
            saidas.append({**item, "padrao": i == padrao_out})
    return {"entradas": entradas, "saidas": saidas}
