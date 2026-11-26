"""Telemetria do sistema para o painel: CPU, RAM, GPU e saúde dos serviços.

A GPU é lida via `nvidia-smi` em vez de uma biblioteca Python. Motivo: pynvml
seria mais uma dependência, e o binário já está instalado com o driver. O custo
é um subprocesso a cada leitura — por isso o resultado é cacheado por 1 s, que
é a taxa de atualização do painel.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import psutil

# NO WINDOW — sem isto, um terminal PISCA na tela a cada segundo.
# O processo do assistente roda por `pythonw.exe`, que não tem console. Quando
# um processo sem console cria um filho de console (o `nvidia-smi`), o Windows
# abre uma janela nova para ele. Como a telemetria consulta a GPU uma vez por
# segundo, isso vira um pisca-pisca constante na área de trabalho.
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

_cache_gpu: Optional[dict] = None
_cache_gpu_em: float = 0.0
_TTL_GPU = 1.0

# Primeira chamada de cpu_percent devolve 0.0; disparamos uma leitura de
# referência no import para que o painel já mostre valor real no primeiro tick.
psutil.cpu_percent(interval=None)


def cpu() -> dict:
    # psutil.cpu_freq não existe (ou falha) em alguns sistemas, como os Macs
    # com Apple Silicon: sem frequência, o painel mostra 0 em vez de cair.
    try:
        freq = psutil.cpu_freq() if hasattr(psutil, "cpu_freq") else None
    except Exception:
        freq = None
    return {
        "percent": psutil.cpu_percent(interval=None),
        "nucleos": psutil.cpu_count(logical=False) or 0,
        "threads": psutil.cpu_count(logical=True) or 0,
        "freq_mhz": round(freq.current) if freq else 0,
    }


def ram() -> dict:
    m = psutil.virtual_memory()
    return {
        "percent": m.percent,
        "usado_gb": round(m.used / 1024**3, 1),
        "total_gb": round(m.total / 1024**3, 1),
    }


def gpu() -> dict:
    """Uso, VRAM, temperatura e nome da GPU. Cacheado por 1 s."""
    global _cache_gpu, _cache_gpu_em
    agora = time.time()
    if _cache_gpu is not None and agora - _cache_gpu_em < _TTL_GPU:
        return _cache_gpu

    vazio = {"disponivel": False, "percent": 0.0, "usado_mb": 0,
             "total_mb": 0, "temp": 0, "nome": "sem GPU NVIDIA"}
    exe = shutil.which("nvidia-smi")
    if not exe:
        _cache_gpu, _cache_gpu_em = vazio, agora
        return vazio
    try:
        saida = subprocess.run(
            [exe, "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,name",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2.0,
            creationflags=SEM_JANELA,
        ).stdout.strip().splitlines()[0]
        util, usado, total, temp, nome = [p.strip() for p in saida.split(",", 4)]
        dados = {
            "disponivel": True,
            "percent": float(util),
            "usado_mb": int(usado),
            "total_mb": int(total),
            # A barra do painel mostra VRAM, não utilização: num assistente
            # local o que aperta é a memória, não o tempo de núcleo.
            "vram_percent": round(int(usado) / max(1, int(total)) * 100, 1),
            # O driver Linux devolve temperaturas fracionárias (ex.: 44.73),
            # ao contrário de alguns drivers Windows que devolvem inteiro.
            "temp": round(float(temp)),
            "nome": nome,
        }
    except Exception:
        dados = vazio
    _cache_gpu, _cache_gpu_em = dados, agora
    return dados


# Limiares de aperto. Nesta máquina (16 GB de RAM, 8 GB de VRAM) a pilha
# completa — e5-large + reranker + Whisper + LLM — chega perto do teto, e o
# sintoma de estourar é feio: swap no disco ou OOM na GPU no meio de uma
# resposta. O painel avisa antes de quebrar.
RAM_LIVRE_MINIMA_GB = 1.0
VRAM_ALERTA_PERCENT = 92.0


def alertas() -> list[dict]:
    saida = []
    m = psutil.virtual_memory()
    livre_gb = m.available / 1024**3
    if livre_gb < RAM_LIVRE_MINIMA_GB:
        saida.append({
            "nivel": "erro" if livre_gb < 0.5 else "aviso",
            "texto": f"RAM crítica: {livre_gb:.1f} GB livres. "
                     f"Feche aplicativos ou troque stt_model para small.",
        })
    g = gpu()
    if g.get("disponivel") and g.get("vram_percent", 0) >= VRAM_ALERTA_PERCENT:
        saida.append({
            "nivel": "aviso",
            "texto": f"VRAM em {g['vram_percent']:.0f}% "
                     f"({g['usado_mb']}/{g['total_mb']} MB). "
                     f"Reinicie o Ollama para aplicar OLLAMA_KV_CACHE_TYPE=q8_0.",
        })
    return saida


def instantaneo() -> dict:
    return {"cpu": cpu(), "ram": ram(), "gpu": gpu(), "alertas": alertas()}


# ------------------------------------------------------------------- saúde
@dataclass
class Saude:
    """Estado de cada subsistema, para o painel nunca ficar preso em INITIALIZING.

    O defeito que isto corrige: uma UI que só conhece "carregando" e "pronto"
    congela para sempre quando algo falha no meio. Aqui cada componente tem
    estado próprio e mensagem de erro, e o painel mostra ONLINE, DEGRADADO ou
    OFFLINE com o motivo.
    """

    componentes: Dict[str, dict] = field(default_factory=dict)

    def marcar(self, nome: str, ok: bool, detalhe: str = "") -> None:
        self.componentes[nome] = {"ok": ok, "detalhe": detalhe, "em": time.time()}

    def carregando(self, nome: str, detalhe: str = "") -> None:
        self.componentes[nome] = {"ok": None, "detalhe": detalhe, "em": time.time()}

    @property
    def estado(self) -> str:
        if not self.componentes:
            return "iniciando"
        valores = [c["ok"] for c in self.componentes.values()]
        if any(v is None for v in valores):
            return "iniciando"
        if all(valores):
            return "online"
        # Sem LLM não há assistente; sem TTS ainda dá para ler na tela.
        essenciais = ("llm", "stt", "embeddings")
        if any(self.componentes.get(n, {}).get("ok") is False for n in essenciais):
            return "offline"
        return "degradado"

    @property
    def falhas(self) -> List[str]:
        return [
            f"{nome}: {c['detalhe']}"
            for nome, c in self.componentes.items()
            if c["ok"] is False
        ]

    def para_json(self) -> dict:
        return {
            "estado": self.estado,
            "componentes": self.componentes,
            "falhas": self.falhas,
        }


def checar_ollama(host: str, modelo: str, timeout: float = 3.0) -> tuple[bool, str]:
    """Verifica se o Ollama responde e se o modelo está disponível."""
    try:
        import ollama

        cliente = ollama.Client(host=host, timeout=timeout)
        modelos = [m.get("model") or m.get("name") for m in cliente.list().get("models", [])]
        if modelo not in modelos:
            base = modelo.split(":")[0]
            if not any((m or "").startswith(base) for m in modelos):
                return False, f"modelo {modelo} não está instalado (ollama pull {modelo})"
        return True, modelo
    except Exception as exc:
        return False, f"Ollama inacessível em {host} ({type(exc).__name__})"
