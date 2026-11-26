# -*- coding: utf-8 -*-
"""Adapter do Voicebox: contrato da API, reamostragem e queda para o Piper.

O servidor de mentira fala EXATAMENTE o contrato lido do código-fonte do
Voicebox (backend/routes/generations.py, backend/models.py): GET /profiles
devolve a lista de perfis, POST /generate/stream devolve um WAV PCM16.
"""
from __future__ import annotations

import io
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest

from adapters.tts_voicebox import MAX_FALHAS_SEGUIDAS, VoiceboxTTS
from core.config import AudioCfg


def _wav(taxa: int, segundos: float = 0.05, canais: int = 1) -> bytes:
    n = int(taxa * segundos)
    tom = (np.sin(np.linspace(0, 2 * np.pi * 440 * segundos, n)) * 8000).astype(np.int16)
    if canais == 2:
        tom = np.repeat(tom, 2)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(canais)
        w.setsampwidth(2)
        w.setframerate(taxa)
        w.writeframes(tom.tobytes())
    return buf.getvalue()


class VoiceboxFalso:
    """Sobe um HTTP local com o contrato do Voicebox."""

    def __init__(self, perfis, taxa=24000, canais=1, falhar=False):
        self.perfis, self.taxa, self.canais, self.falhar = perfis, taxa, canais, falhar
        self.pedidos = []
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/profiles":
                    corpo = json.dumps(srv.perfis).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(corpo)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                srv.pedidos.append(json.loads(self.rfile.read(n)))
                if self.path != "/generate/stream" or srv.falhar:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"boom")
                    return
                corpo = _wav(srv.taxa, canais=srv.canais)
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.end_headers()
                self.wfile.write(corpo)

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def parar(self):
        self.httpd.shutdown()


class PiperFalso:
    sample_rate = 22050

    def __init__(self):
        self.chamadas = 0

    def synthesize(self, texto):
        self.chamadas += 1
        return (np.ones(2205, dtype=np.int16) * 100).tobytes()

    def warmup(self):
        pass


PERFIS = [{"id": "abc123", "name": "Morgan", "language": "en"},
          {"id": "def456", "name": "Jarvis PT", "language": "pt"}]


@pytest.fixture
def servidor():
    s = VoiceboxFalso(PERFIS)
    yield s
    s.parar()


def _cfg(url, perfil="", **kw):
    return AudioCfg(tts_engine="voicebox", voicebox_url=url,
                    voicebox_profile=perfil, voicebox_timeout_s=5, **kw)


# ------------------------------------------------------------ perfil
def test_resolve_o_perfil_pelo_nome_sem_diferenciar_caixa(servidor):
    t = VoiceboxTTS(_cfg(servidor.url, "jarvis pt"))
    assert t.profile_id == "def456" and t.profile_nome == "Jarvis PT"
    assert t.aviso == ""


def test_resolve_o_perfil_pelo_id(servidor):
    assert VoiceboxTTS(_cfg(servidor.url, "abc123")).profile_nome == "Morgan"


def test_perfil_inexistente_usa_o_primeiro_e_avisa(servidor):
    """Ficar mudo por causa de um nome errado seria a pior saída."""
    t = VoiceboxTTS(_cfg(servidor.url, "Voz Que Nao Existe"))
    assert t.profile_id == "abc123"
    assert "não existe" in t.aviso and "Morgan" in t.aviso


def test_sem_perfil_configurado_pega_o_primeiro_sem_avisar(servidor):
    t = VoiceboxTTS(_cfg(servidor.url, ""))
    assert t.profile_id == "abc123" and t.aviso == ""


# ----------------------------------------------------------- síntese
def test_manda_o_contrato_exato_e_devolve_pcm(servidor):
    t = VoiceboxTTS(_cfg(servidor.url, "Jarvis PT", voicebox_language="pt"))
    pcm = t.synthesize("Olá, mundo.")
    assert len(pcm) > 0 and len(pcm) % 2 == 0
    pedido = servidor.pedidos[-1]
    assert pedido["profile_id"] == "def456"
    assert pedido["text"] == "Olá, mundo."
    assert pedido["language"] == "pt"
    assert "engine" not in pedido, "sem motor no config, o perfil decide"
    assert t.usando_reserva is False


def test_motor_do_config_vai_no_pedido(servidor):
    t = VoiceboxTTS(_cfg(servidor.url, "Morgan", voicebox_engine="kokoro"))
    t.synthesize("oi")
    assert servidor.pedidos[-1]["engine"] == "kokoro"


def test_reamostra_para_a_taxa_prometida_ao_player():
    """LuxTTS entrega 48 kHz; o player foi construído com UMA taxa."""
    s = VoiceboxFalso(PERFIS, taxa=48000)
    try:
        t = VoiceboxTTS(_cfg(s.url))
        pcm = t.synthesize("teste")
        n = len(pcm) // 2
        assert abs(n - 1200) <= 2, n      # 0,05 s a 24 kHz
    finally:
        s.parar()


def test_estereo_vira_mono():
    s = VoiceboxFalso(PERFIS, taxa=24000, canais=2)
    try:
        pcm = VoiceboxTTS(_cfg(s.url)).synthesize("teste")
        assert len(pcm) // 2 == 1200
    finally:
        s.parar()


def test_texto_vazio_nao_chama_a_api(servidor):
    t = VoiceboxTTS(_cfg(servidor.url))
    assert t.synthesize("   ") == b"" and servidor.pedidos == []


# ----------------------------------------------------------- reserva
def test_voicebox_fora_do_ar_cai_para_o_piper():
    """A construção não pode falhar: o app pode simplesmente não estar aberto."""
    piper = PiperFalso()
    t = VoiceboxTTS(_cfg("http://127.0.0.1:1"), reserva=piper)
    assert t.profile_id is None and "não respondeu" in t.aviso
    pcm = t.synthesize("oi")
    assert piper.chamadas == 1 and t.usando_reserva is True
    assert len(pcm) // 2 == int(2205 * 24000 / 22050)   # na taxa prometida


def test_erro_na_geracao_cai_para_o_piper_naquela_frase():
    s = VoiceboxFalso(PERFIS, falhar=True)
    piper = PiperFalso()
    try:
        t = VoiceboxTTS(_cfg(s.url), reserva=piper)
        t.synthesize("oi")
        assert piper.chamadas == 1 and "HTTP 500" in t.aviso
    finally:
        s.parar()


def test_falhas_seguidas_param_de_tentar_por_um_tempo():
    """Sem isto cada frase pagaria o timeout inteiro antes de falar."""
    s = VoiceboxFalso(PERFIS, falhar=True)
    piper = PiperFalso()
    try:
        t = VoiceboxTTS(_cfg(s.url), reserva=piper)
        for _ in range(MAX_FALHAS_SEGUIDAS):
            t.synthesize("oi")
        antes = len(s.pedidos)
        t.synthesize("mais uma")
        assert len(s.pedidos) == antes, "em pausa ele não pode bater na API"
        assert piper.chamadas == MAX_FALHAS_SEGUIDAS + 1
        assert "falhas seguidas" in t.aviso
    finally:
        s.parar()


def test_sem_reserva_e_sem_voicebox_devolve_silencio_e_nao_estoura():
    t = VoiceboxTTS(_cfg("http://127.0.0.1:1"), reserva=None)
    assert t.synthesize("oi") == b""


def test_para_json_diz_o_que_esta_acontecendo(servidor):
    t = VoiceboxTTS(_cfg(servidor.url, "Morgan"), reserva=PiperFalso())
    t.synthesize("oi")
    d = t.para_json()
    assert d["perfil"] == "Morgan" and d["usando_reserva"] is False
    assert d["reserva"] == "PiperFalso" and d["ultimo_ms"] >= 0
