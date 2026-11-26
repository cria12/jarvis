"""Ponto de entrada do JARVIS.

Uso: .venv/Scripts/python.exe jarvis.py indexar
"""
import sys

# OpenMP SEM espera ativa (27/10). O Silero VAD (pysilero-vad 3.x, ggml)
# corre ~31 vezes por segundo, e as threads do OpenMP ficavam a girar entre
# quadros: 298% de CPU com o JARVIS parado, o que deixava a busca nos
# documentos 2x mais lenta. Com PASSIVE: 3%, e 0,9 ms por quadro. Tem de
# estar no ambiente ANTES de qualquer biblioteca carregar o OpenMP.
import os as _os

_os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

# NO_AT_BRIDGE=1 (herdado de quem nos lançou, p. ex. uma app Electron) passa
# para as apps que o JARVIS abre e esconde-as do AT-SPI: "clica em…" e "onde
# está…" deixavam de ver a janela (25/11). O JARVIS nunca o quer.
_os.environ.pop("NO_AT_BRIDGE", None)

# Linux: a libasound escreve "ALSA lib pcm_dmix.c ... unable to open slave"
# no stderr sempre que o PortAudio sonda as saídas virtuais (surround51,
# dmix, ...) que esta placa não tem. Não são erros do JARVIS e enterravam o
# voz.log. Um handler vazio cala só a libasound; as falhas reais de abertura
# continuam a chegar ao Python como exceção do sounddevice. Para as ver:
# JARVIS_ALSA_VERBOSE=1.
_alsa_silencio = None
if sys.platform.startswith("linux") and not _os.environ.get("JARVIS_ALSA_VERBOSE"):
    try:
        import ctypes as _ct
        import ctypes.util as _ctu

        _lib = _ctu.find_library("asound")
        if _lib:
            _TIPO = _ct.CFUNCTYPE(None, _ct.c_char_p, _ct.c_int, _ct.c_char_p,
                                  _ct.c_int, _ct.c_char_p)
            _alsa_silencio = _TIPO(lambda *_a: None)  # referência viva: global
            _ct.CDLL(_lib).snd_lib_error_set_handler(_alsa_silencio)
    except Exception:
        pass

# Windows: o encoding padrão de saída é cp1252 e corrompe acentos quando a
# saída é redirecionada (pipe, arquivo, terminal embutido). Forçamos UTF-8
# antes de qualquer import que escreva no console.
if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

# Política de event loop no Windows. O ProactorEventLoop (padrão) despeja
# tracebacks de ConnectionResetError [WinError 10054] quando o navegador fecha
# um socket abruptamente — um simples F5 no painel basta. É ruído cosmético,
# mas esconde erros reais no log. O SelectorEventLoop não tem esse problema.
# Precisa ser definido antes de qualquer event loop existir.
if sys.platform == "win32":
    import asyncio

    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

if __name__ == "__main__" and "--calibrate" in sys.argv:
    # Calibração do Computer Use (alvos no ecrã): python jarvis.py --calibrate [--manual]
    from core.computer_use import main as _calibrar

    sys.exit(_calibrar(sys.argv[1:]))

from interfaces.cli import app  # noqa: E402

if __name__ == "__main__":
    app()
