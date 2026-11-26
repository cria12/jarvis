"""Palavra de ativação "Hey JARVIS" (openWakeWord, só ONNX, na CPU).

O PIPELINE (o mesmo do openWakeWord, reimplementado sem o pacote)
O pacote `openwakeword` importa scipy e scikit-learn logo no `import` (servem
para TREINAR verificadores), e o requisito `tflite-runtime` nem existe para o
Python 3.13. A inferência é só isto, com o onnxruntime que o JARVIS já tem:

  áudio int16 16 kHz --(80 ms = 1280 amostras)--> melspectrogram.onnx
      -> 8 quadros mel novos (x/10 + 2, a mesma transformação do original)
  últimos 76 quadros mel --> embedding_model.onnx -> 1 vetor de 96
  últimos 16 vetores --> hey_jarvis_v0.1.onnx -> pontuação 0..1

Os modelos vêm dos releases do openWakeWord (v0.5.1) e moram em
data/models/openwakeword/. Os quadros do JARVIS têm 512 amostras (o que o
Silero VAD exige); o detetor junta-os até ter 1280.

CPU: ~1 ms por bloco de 80 ms (12,5 blocos/s), com uma thread do ONNX e
sem espera ativa — longe dos 5% de orçamento.
"""
from __future__ import annotations

import collections
import threading
import time
from pathlib import Path
from typing import Callable, Deque, Optional

import numpy as np

BLOCO = 1280                  # 80 ms a 16 kHz
CONTEXTO_MEL = 160 * 3        # amostras a mais para a janela do mel
JANELA_MEL = 76               # quadros mel por embedding
QUADROS_EMBED = 16            # embeddings por decisão
AQUECIMENTO = 5               # as primeiras decisões depois de arrancar são lixo
MODELOS = ("melspectrogram.onnx", "embedding_model.onnx")


class DetetorAtivacao:
    """`processar(quadro_int16_bytes) -> float|None`: a pontuação quando
    fechou um bloco de 80 ms. `disparou` diz se passou o limiar (com espera
    entre disparos)."""

    def __init__(self, pasta: Path, modelo: str = "hey_jarvis", limiar: float = 0.5,
                 espera_s: float = 2.0, relogio: Callable[[], float] = time.monotonic,
                 sessoes=None):
        self.limiar = float(limiar)
        self.espera_s = float(espera_s)
        self._relogio = relogio
        if sessoes is None:
            sessoes = _abrir_sessoes(Path(pasta), modelo)
        self._mel, self._emb, self._ww = sessoes
        self._in_mel = self._mel.get_inputs()[0].name
        self._in_emb = self._emb.get_inputs()[0].name
        self._in_ww = self._ww.get_inputs()[0].name
        self._trava = threading.Lock()
        self.reiniciar()

    def reiniciar(self) -> None:
        self._bruto: Deque[int] = collections.deque(maxlen=16000 * 4)
        self._pendente = np.empty(0, dtype=np.int16)
        self._mel_buf = np.ones((JANELA_MEL, 32), dtype=np.float32)
        self._emb_buf = np.zeros((QUADROS_EMBED, 96), dtype=np.float32)
        self._decisoes = 0
        self._ultimo_disparo = -1e9
        self.ultima_pontuacao = 0.0

    # ----------------------------------------------------------- inferência
    def _mel_de(self, amostras: np.ndarray) -> np.ndarray:
        x = amostras.astype(np.float32)[None, :]
        saida = self._mel.run(None, {self._in_mel: x})[0]
        return np.squeeze(saida).astype(np.float32) / 10.0 + 2.0

    def _bloco(self, bloco: np.ndarray) -> float:
        self._bruto.extend(bloco.tolist())
        janela = np.fromiter(self._bruto, dtype=np.int16)[-(BLOCO + CONTEXTO_MEL):]
        mel = self._mel_de(janela)
        if mel.ndim == 1:
            mel = mel[None, :]
        self._mel_buf = np.vstack((self._mel_buf, mel))[-JANELA_MEL * 4:]
        x = self._mel_buf[-JANELA_MEL:][None, :, :, None]
        emb = self._emb.run(None, {self._in_emb: x})[0].reshape(1, 96)
        self._emb_buf = np.vstack((self._emb_buf, emb))[-QUADROS_EMBED:]
        p = float(self._ww.run(None, {self._in_ww: self._emb_buf[None, :, :]})[0].reshape(-1)[0])
        self._decisoes += 1
        return p if self._decisoes > AQUECIMENTO else 0.0

    def processar(self, quadro: bytes) -> Optional[float]:
        """Junta o quadro; devolve a pontuação do último bloco fechado, ou
        None se ainda não fechou nenhum."""
        novo = np.frombuffer(quadro, dtype=np.int16)
        with self._trava:
            self._pendente = np.concatenate((self._pendente, novo))
            pontuacao = None
            while self._pendente.shape[0] >= BLOCO:
                bloco, self._pendente = self._pendente[:BLOCO], self._pendente[BLOCO:]
                pontuacao = self._bloco(bloco)
            if pontuacao is not None:
                self.ultima_pontuacao = pontuacao
            return pontuacao

    def disparou(self, pontuacao: Optional[float]) -> bool:
        """Passou o limiar e já passou a espera desde o último disparo."""
        if pontuacao is None or pontuacao < self.limiar:
            return False
        agora = self._relogio()
        if agora - self._ultimo_disparo < self.espera_s:
            return False
        self._ultimo_disparo = agora
        return True


def _abrir_sessoes(pasta: Path, modelo: str):
    import onnxruntime as ort

    opcoes = ort.SessionOptions()
    opcoes.intra_op_num_threads = 1      # 1 thread chega; mais só gira à espera
    opcoes.inter_op_num_threads = 1
    caminhos = [pasta / MODELOS[0], pasta / MODELOS[1]]
    ww = sorted(pasta.glob(f"{modelo}*.onnx"))
    if not ww:
        raise FileNotFoundError(f"modelo de ativação '{modelo}' não está em {pasta}")
    caminhos.append(ww[-1])
    for c in caminhos:
        if not c.exists():
            raise FileNotFoundError(f"falta {c}")
    return tuple(ort.InferenceSession(str(c), sess_options=opcoes,
                                      providers=["CPUExecutionProvider"]) for c in caminhos)


def criar_detetor(cfg) -> Optional[DetetorAtivacao]:
    """O detetor conforme `cfg.ativacao.wake_word`; None se desligado ou sem
    modelos (o JARVIS continua com os atalhos)."""
    ww = getattr(getattr(cfg, "ativacao", None), "wake_word", None)
    if ww is None or not ww.habilitado:
        return None
    try:
        return DetetorAtivacao(Path(cfg.paths.models) / "openwakeword", modelo=ww.modelo,
                               limiar=ww.limiar, espera_s=ww.espera_s)
    except Exception:
        return None


class TurnoAtivado:
    """Depois do "Hey JARVIS": o turno fica aberto até haver fala, e fecha
    sozinho se não houver fala durante `silencio_s` (teste T5)."""

    def __init__(self, silencio_s: float = 6.0, relogio: Callable[[], float] = time.monotonic):
        self.silencio_s = float(silencio_s)
        self._relogio = relogio
        self.aberto_em: Optional[float] = None
        self.ouviu_fala = False

    @property
    def aberto(self) -> bool:
        return self.aberto_em is not None

    def abrir(self) -> None:
        self.aberto_em = self._relogio()
        self.ouviu_fala = False

    def fechar(self) -> None:
        self.aberto_em = None
        self.ouviu_fala = False

    def passo(self, falando: bool) -> bool:
        """Chamado a cada quadro. True = expirou (fechar e voltar ao repouso)."""
        if self.aberto_em is None:
            return False
        if falando:
            self.ouviu_fala = True
            self.aberto_em = self._relogio()      # fala adia o fim
            return False
        return (self._relogio() - self.aberto_em) >= self.silencio_s
