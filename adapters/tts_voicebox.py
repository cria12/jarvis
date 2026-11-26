# -*- coding: utf-8 -*-
"""TTS pelo Voicebox (voicebox.sh): a voz que você escolher, gerada localmente.

O Voicebox é um estúdio de voz local — clonagem por amostra, vozes prontas,
sete motores — com uma API REST em http://127.0.0.1:17493. Este adapter troca o
Piper por ele SEM tocar no resto do loop de voz: o fatiamento em frases, o
barge-in e o player continuam iguais, porque a interface é a mesma
(`synthesize(texto) -> PCM int16`, `sample_rate`, `warmup()`).

ONDE MORA A VOZ
No Voicebox, não aqui. Você cria o perfil lá — uma voz predefinida do Kokoro
ou um clone de amostra que tenha direito de usar — e o JARVIS só o referencia
pelo NOME no config.yaml. Este arquivo não sabe clonar e não deve saber.

LATÊNCIA, DITO SEM RODEIO
O endpoint /generate/stream só chama "stream" o transporte: o áudio é gerado
INTEIRO antes de o primeiro byte sair. Cada frase paga a geração completa.
Com o Piper isso custa ~100 ms; com o Kokoro na CPU, algumas centenas; com o
Qwen3-TTS, segundos — e ele ainda disputa a VRAM com o Ollama. O motor é
escolha sua; a medição está no painel para você ver o que a escolha custou.

QUANDO O VOICEBOX NÃO ESTÁ LÁ
Ele é um aplicativo que pode não estar aberto. Cada falha cai para a reserva
(o Piper) e conta; depois de `MAX_FALHAS_SEGUIDAS` o adapter para de tentar
por `PAUSA_APOS_FALHAS_S` — senão cada frase pagaria o timeout inteiro antes
de falar, e um assistente que demora dez segundos para dizer "oi" é pior que
um que fala com a voz reserva.
"""
from __future__ import annotations

import io
import json
import time
import urllib.error
import urllib.request
import wave
from typing import List, Optional

import numpy as np

from core.config import AudioCfg

MAX_FALHAS_SEGUIDAS = 3
PAUSA_APOS_FALHAS_S = 60.0


class VoiceboxIndisponivel(RuntimeError):
    pass


class VoiceboxTTS:
    def __init__(self, cfg: AudioCfg, reserva=None) -> None:
        self.cfg = cfg
        self.url = (cfg.voicebox_url or "http://127.0.0.1:17493").rstrip("/")
        self.idioma = cfg.voicebox_language or "pt"
        self.motor = (cfg.voicebox_engine or "").strip() or None
        self.timeout = float(cfg.voicebox_timeout_s or 30.0)
        self.reserva = reserva            # TextToSpeech (Piper), ou None
        # Taxa FIXA declarada ao player. O Voicebox devolve a taxa do motor
        # (24 kHz no Kokoro/Qwen, 48 kHz no LuxTTS); o player foi construído
        # com UMA taxa, então reamostramos aqui para a que prometemos.
        self.sample_rate = 24000

        self.profile_id: Optional[str] = None
        self.profile_nome: str = ""
        self.aviso: str = ""
        self.ultimo_ms: float = 0.0
        self.usando_reserva: bool = False
        self._falhas = 0
        self._pausado_ate = 0.0

        self._resolver_perfil(cfg.voicebox_profile)

    # ----------------------------------------------------------- perfil
    def _get(self, caminho: str, timeout: float = 5.0):
        with urllib.request.urlopen(self.url + caminho, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def perfis(self) -> List[dict]:
        try:
            return list(self._get("/profiles"))
        except Exception:
            return []

    def _resolver_perfil(self, pedido: str) -> None:
        """Nome (sem diferenciar caixa) ou id. Falhar aqui não derruba nada."""
        pedido = (pedido or "").strip()
        try:
            lista = list(self._get("/profiles"))
        except Exception as exc:
            self.aviso = (f"Voicebox não respondeu em {self.url} "
                          f"({type(exc).__name__}); usando a voz reserva")
            return
        if not lista:
            self.aviso = "o Voicebox não tem nenhum perfil de voz; crie um lá"
            return
        alvo = pedido.lower()
        for p in lista:
            if alvo and (p.get("id") == pedido or str(p.get("name", "")).lower() == alvo):
                self.profile_id, self.profile_nome = p["id"], p.get("name", "")
                return
        # Sem perfil pedido, ou não achado: usa o primeiro e AVISA. Ficar mudo
        # porque o nome tinha um acento diferente seria a pior saída.
        p = lista[0]
        self.profile_id, self.profile_nome = p["id"], p.get("name", "")
        if pedido:
            nomes = ", ".join(str(x.get("name", "")) for x in lista[:8])
            self.aviso = (f"perfil '{pedido}' não existe no Voicebox; usando "
                          f"'{self.profile_nome}'. Existentes: {nomes}")

    # ---------------------------------------------------------- síntese
    def synthesize(self, texto: str) -> bytes:
        texto = (texto or "").strip()
        if not texto:
            return b""
        if self._em_pausa() or self.profile_id is None:
            return self._pela_reserva(texto)
        try:
            t0 = time.perf_counter()
            pcm = self._gerar(texto)
            self.ultimo_ms = (time.perf_counter() - t0) * 1000
            self._falhas = 0
            self.usando_reserva = False
            return pcm
        except Exception as exc:
            self._registrar_falha(exc)
            return self._pela_reserva(texto)

    def _gerar(self, texto: str) -> bytes:
        corpo = {
            "profile_id": self.profile_id,
            "text": texto,
            "language": self.idioma,
            "normalize": True,
        }
        if self.motor:
            corpo["engine"] = self.motor
        req = urllib.request.Request(
            self.url + "/generate/stream",
            data=json.dumps(corpo).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "X-Voicebox-Client-Id": "jarvis"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                bruto = r.read()
        except urllib.error.HTTPError as exc:
            detalhe = exc.read().decode("utf-8", "replace")[:200]
            raise VoiceboxIndisponivel(f"HTTP {exc.code}: {detalhe}") from exc
        return self._wav_para_pcm(bruto)

    def _wav_para_pcm(self, bruto: bytes) -> bytes:
        """WAV PCM16 -> int16 mono na taxa prometida ao player."""
        with wave.open(io.BytesIO(bruto), "rb") as w:
            canais, largura, taxa = w.getnchannels(), w.getsampwidth(), w.getframerate()
            quadros = w.readframes(w.getnframes())
        if largura != 2:
            raise VoiceboxIndisponivel(f"WAV com {largura * 8} bits; esperava 16")
        amostras = np.frombuffer(quadros, dtype=np.int16)
        if canais > 1:
            amostras = amostras.reshape(-1, canais).mean(axis=1).astype(np.int16)
        if taxa != self.sample_rate and len(amostras) > 1:
            # Linear basta para VOZ (o mesmo raciocínio do player): estamos
            # perto da taxa alvo e o conteúdo útil vai até ~8 kHz.
            n = int(len(amostras) * self.sample_rate / taxa)
            destino = np.linspace(0, len(amostras) - 1, n)
            amostras = np.interp(destino, np.arange(len(amostras)),
                                 amostras.astype(np.float32)).astype(np.int16)
        return amostras.tobytes()

    # --------------------------------------------------------- reserva
    def _pela_reserva(self, texto: str) -> bytes:
        self.usando_reserva = True
        if self.reserva is None:
            return b""
        pcm = self.reserva.synthesize(texto)
        # A reserva fala em OUTRA taxa (o Piper, 22.050). Como prometemos uma
        # só ao player, reamostramos aqui também.
        taxa = getattr(self.reserva, "sample_rate", self.sample_rate)
        if taxa == self.sample_rate or not pcm:
            return pcm
        amostras = np.frombuffer(pcm, dtype=np.int16)
        n = int(len(amostras) * self.sample_rate / taxa)
        destino = np.linspace(0, len(amostras) - 1, n)
        return np.interp(destino, np.arange(len(amostras)),
                         amostras.astype(np.float32)).astype(np.int16).tobytes()

    def _registrar_falha(self, exc: Exception) -> None:
        self._falhas += 1
        self.aviso = f"Voicebox falhou: {type(exc).__name__}: {str(exc)[:120]}"
        if self._falhas >= MAX_FALHAS_SEGUIDAS:
            self._pausado_ate = time.time() + PAUSA_APOS_FALHAS_S
            self.aviso += (f" — {self._falhas} falhas seguidas; voz reserva por "
                           f"{int(PAUSA_APOS_FALHAS_S)} s")

    def _em_pausa(self) -> bool:
        if self._pausado_ate and time.time() < self._pausado_ate:
            return True
        if self._pausado_ate:
            self._pausado_ate = 0.0   # a pausa venceu: tenta de novo
            self._falhas = 0
        return False

    # ---------------------------------------------------------- estado
    def warmup(self) -> None:
        """Carrega o motor no Voicebox antes do primeiro turno.

        A primeira geração de um motor carrega o modelo dele (segundos, ou
        dezenas de segundos no Qwen3-TTS). Pagar isso aqui, e não na primeira
        resposta falada, é o mesmo raciocínio do warmup do Piper.
        """
        if self.reserva is not None:
            try:
                self.reserva.warmup()
            except Exception:
                pass
        if self.profile_id is None:
            return
        try:
            t0 = time.perf_counter()
            self._gerar("Sistema pronto.")
            self.ultimo_ms = (time.perf_counter() - t0) * 1000
        except Exception as exc:
            self._registrar_falha(exc)

    def para_json(self) -> dict:
        return {
            "motor_tts": "voicebox",
            "url": self.url,
            "perfil": self.profile_nome,
            "perfil_id": self.profile_id,
            "idioma": self.idioma,
            "engine": self.motor or "(padrão do perfil)",
            "usando_reserva": self.usando_reserva,
            "reserva": type(self.reserva).__name__ if self.reserva else None,
            "ultimo_ms": round(self.ultimo_ms, 1),
            "aviso": self.aviso,
        }
