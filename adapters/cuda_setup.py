"""Torna as DLLs CUDA visíveis para o CTranslate2 (motor do faster-whisper).

POR QUE ISTO EXISTE
O CTranslate2 carrega cublas64_12.dll e cudnn64_9.dll em tempo de execução com
uma chamada LoadLibrary simples. Essa API procura em: diretório do executável,
diretórios do sistema, diretório atual e PATH — e ignora `os.add_dll_directory`,
que só afeta as dependências declaradas do próprio processo.

As rodas `nvidia-cublas-cu12` e `nvidia-cudnn-cu12` instalam essas DLLs dentro
do site-packages, onde o LoadLibrary nunca olharia. Por isso injetamos os
diretórios no PATH do processo. Verificado nesta máquina: sem isto, o
faster-whisper falha com "Library cublas64_12.dll is not found"; com isto, o
Whisper small roda na GPU em 127 ms contra 1.400 ms na CPU.

Precisa ser chamado ANTES de importar faster_whisper.
"""
from __future__ import annotations

import glob
import os
import sys
from pathlib import Path
from typing import List

_ja_configurado = False
_carregadas_linux: List[str] = []


def _libs_linux() -> List[str]:
    """As .so das rodas nvidia-* dentro do venv (site-packages/nvidia/*/lib)."""
    raiz = Path(sys.prefix) / "lib"
    return sorted(glob.glob(str(raiz / "python*" / "site-packages" / "nvidia"
                                / "*" / "lib" / "lib*.so*")))


def _preparar_cuda_linux() -> List[str]:
    """Pré-carrega cuBLAS e cuDNN das rodas pip com RTLD_GLOBAL.

    No Linux o equivalente ao PATH seria o LD_LIBRARY_PATH, mas esse só é
    lido no arranque do processo. Carregar as .so à mão com RTLD_GLOBAL faz
    com que o dlopen("libcublas.so.12") do CTranslate2 as encontre já em
    memória. Sem isto o "auto" caía sempre para a CPU: Whisper small em
    ~1.000 ms em vez do medium na GPU.
    """
    import ctypes

    pendentes = [p for p in _libs_linux()
                 if any(n in Path(p).name for n in ("cublas", "cudnn"))]
    carregadas: List[str] = []
    # As sub-bibliotecas do cuDNN dependem umas das outras; repete até não
    # haver progresso em vez de codificar a ordem.
    while pendentes:
        falharam = []
        for caminho in pendentes:
            try:
                ctypes.CDLL(caminho, mode=ctypes.RTLD_GLOBAL)
                carregadas.append(caminho)
            except OSError:
                falharam.append(caminho)
        if len(falharam) == len(pendentes):
            break
        pendentes = falharam
    return carregadas


def preparar_cuda() -> List[str]:
    """Injeta os diretórios de DLL da NVIDIA no PATH. Idempotente."""
    global _ja_configurado, _carregadas_linux
    if _ja_configurado:
        return []
    if sys.platform.startswith("linux"):
        _carregadas_linux = _preparar_cuda_linux()
        _ja_configurado = True
        return _carregadas_linux
    if sys.platform != "win32":
        return []

    raiz = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    if not raiz.exists():
        _ja_configurado = True
        return []

    dirs = sorted({
        os.path.abspath(p)
        for p in glob.glob(str(raiz / "**" / "bin"), recursive=True)
        if os.path.isdir(p)
    })
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs) + os.pathsep + os.environ.get("PATH", "")
        for d in dirs:
            try:
                os.add_dll_directory(d)  # cobre também dependências declaradas
            except (OSError, AttributeError):
                pass
    _ja_configurado = True
    return dirs


def cuda_disponivel() -> bool:
    """Checagem barata: as DLLs necessárias estão acessíveis?"""
    preparar_cuda()
    if sys.platform.startswith("linux"):
        nomes = " ".join(Path(p).name for p in _carregadas_linux)
        return "libcublas.so" in nomes and "libcudnn.so" in nomes
    raiz = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    return bool(glob.glob(str(raiz / "**" / "cublas64*.dll"), recursive=True))


def vram_livre_mib() -> int | None:
    """VRAM livre da GPU 0 em MiB, pelo nvidia-smi. None se não der para saber.

    Existe porque uma tentativa falhada de carregar o Whisper na GPU NÃO
    devolve a memória (o alocador do CTranslate2 fica com ela): depois de um
    "out of memory" do medium em float16, até o int8_float16 — que cabia —
    falhava. Medir antes evita a tentativa condenada.
    """
    import subprocess

    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5)
        return int(r.stdout.strip().splitlines()[0])
    except Exception:
        return None
