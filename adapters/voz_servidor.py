"""Ouvir e falar no SERVIDOR (VPS), para as notas de voz do WhatsApp.

Na VPS não há microfone nem alto-falante, e o modo servidor desliga a camada
de áudio inteira. Mas uma nota de voz é um FICHEIRO: ouvir é transcrever um
OGG, falar é gerar um WAV. Não precisa de placa de som — só dos modelos.

Tudo preguiçoso: os modelos só são carregados (e, na primeira vez,
descarregados para o volume /app/data) quando chega o primeiro áudio. Quem
nunca usa o WhatsApp não paga a memória.

Medidas a ter em conta (KVM 2, 2 vCPU, sem GPU): o Whisper "small" em int8
ocupa ~0,5 GB e transcreve uma nota de 10 s em poucos segundos; o Piper fala
mais depressa do que o tempo real mesmo no CPU.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import wave
from pathlib import Path
from typing import Optional

from core.config import AudioCfg


def decodificar_audio(audio: bytes):
    """OGG/Opus, MP3, WAV… -> float32 mono 16 kHz, como o Whisper quer.

    Não se usa o decode_audio do faster-whisper 1.2.1: ele chama
    av.open(…, metadata_errors=…), que o PyAV 19 já não aceita (TypeError
    visto a 25/11/2026). Ler o áudio aqui funciona com o PyAV antigo e novo.
    """
    import av
    import numpy as np

    partes = []
    with av.open(io.BytesIO(audio)) as c:
        rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for quadro in c.decode(audio=0):
            for o in rs.resample(quadro):
                partes.append(o.to_ndarray().reshape(-1))
        for o in rs.resample(None):
            partes.append(o.to_ndarray().reshape(-1))
    if not partes:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(partes).astype(np.float32) / 32768.0


class Transcritor:
    """Nota de voz (OGG/Opus, como o WhatsApp a manda) -> texto."""

    def __init__(self, cfg: AudioCfg, pasta_modelos: Path,
                 modelo: Optional[str] = None) -> None:
        self.cfg = cfg
        self.pasta = Path(pasta_modelos) / "whisper"
        self.nome = modelo or os.environ.get("JARVIS_WHATSAPP_STT", "small")
        self._modelo = None
        self._trava = threading.Lock()

    def _carregar(self):
        with self._trava:
            if self._modelo is None:
                from faster_whisper import WhisperModel

                self.pasta.mkdir(parents=True, exist_ok=True)
                self._modelo = WhisperModel(self.nome, device="cpu", compute_type="int8",
                                            download_root=str(self.pasta),
                                            cpu_threads=max(1, os.cpu_count() or 2))
        return self._modelo

    def transcrever(self, audio: bytes) -> str:
        if not audio:
            return ""
        modelo = self._carregar()
        segmentos, _ = modelo.transcribe(
            decodificar_audio(audio), language=self.cfg.stt_language, beam_size=1,
            vad_filter=True, condition_on_previous_text=False, temperature=0.0,
            # A mesma dica do PC: sem ela o nome "Jarvis" sai "A visita".
            initial_prompt=(self.cfg.stt_dica or None))
        return " ".join(s.text.strip() for s in segmentos
                        if getattr(s, "no_speech_prob", 0.0) <= 0.8).strip()


class Locutor:
    """Texto -> WAV na voz do JARVIS (Piper), para mandar como nota de voz."""

    def __init__(self, cfg: AudioCfg, pasta_modelos: Path) -> None:
        self.cfg = cfg
        self.pasta = Path(pasta_modelos)
        self._tts = None
        self._trava = threading.Lock()

    def _garantir_voz(self) -> None:
        destino = self.pasta / "piper"
        if (destino / (self.cfg.tts_voice + ".onnx")).exists():
            return
        destino.mkdir(parents=True, exist_ok=True)
        # O próprio pacote piper-tts sabe ir buscar as vozes oficiais.
        subprocess.run([sys.executable, "-m", "piper.download_voices",
                        self.cfg.tts_voice, "--download-dir", str(destino)],
                       check=True, timeout=600, capture_output=True)

    def _carregar(self):
        with self._trava:
            if self._tts is None:
                from adapters.audio import TextToSpeech

                self._garantir_voz()
                self._tts = TextToSpeech(self.cfg, self.pasta)
        return self._tts

    def falar(self, texto: str) -> bytes:
        """WAV completo (cabeçalho incluído), mono, 16 bits."""
        tts = self._carregar()
        pcm = tts.synthesize(texto)
        saida = io.BytesIO()
        with wave.open(saida, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(tts.sample_rate)
            w.writeframes(pcm)
        return saida.getvalue()
