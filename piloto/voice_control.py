# -*- coding: utf-8 -*-
"""Controlo por voz do piloto: o JARVIS já ouve (Whisper + VAD do loop de
voz); aqui só se decide o que as frases fazem e se gere o processo.

  "Jarvis, modo jogo" → aviso → "sim"  → piloto ATIVADO (core/jogo.py)
  "piloto automático", "conduz sozinho" → piloto ATIVADO (com o modo ligado)
  "para", "eu conduzo", "desliga o piloto" → piloto DESATIVADO, teclas soltas
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from typing import Callable, List, Optional

from piloto.config import RAIZ

LIGAR_PILOTO = re.compile(
    r"^(?:(?:liga|ligar|ativa|ativar|poe|mete|usa)\s+(?:o\s+)?)?piloto(?:\s+automatico)?$"
    r"|^(?:modo\s+)?piloto\s+automatico$"
    r"|^(?:conduz|conduza|dirige|dirija|guia|pilota|corre|joga)\s+(?:tu\s+)?sozinho$"
    r"|^(?:conduz|dirige|pilota)\s+(?:tu|voce)$")
DESLIGAR_PILOTO = re.compile(
    r"^(?:desliga|desligar|desativa|desativar|tira|para)\s+(?:o\s+)?piloto(?:\s+automatico)?$"
    r"|^(?:eu\s+conduzo|eu\s+dirijo|eu\s+assumo|assumo\s+eu|deixa\s+(?:que\s+)?eu\s+conduzo)$")


class PilotoAutomatico:
    """Lança `python -m piloto.main` e fala com ele pelo stdin/stdout.

    Processo à parte para não disputar o GIL com o Whisper; o filho solta as
    teclas quando o stdin fecha, e `parar` ainda solta tudo daqui (os
    eventos do SendInput são globais) caso ele tenha de ser morto.
    """

    def __init__(self, lancar: Optional[Callable[[List[str]], subprocess.Popen]] = None,
                 largar: Optional[Callable[[], None]] = None,
                 ao_estado: Optional[Callable[[dict], None]] = None):
        self._lancar = lancar or self._lancar_real
        self._largar = largar
        self._ao_estado = ao_estado
        self._proc: Optional[subprocess.Popen] = None
        self.ultimo_estado: dict = {}

    @property
    def ativo(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @staticmethod
    def _lancar_real(cmd: List[str]) -> subprocess.Popen:
        return subprocess.Popen(cmd, cwd=str(RAIZ), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def iniciar(self) -> bool:
        if self.ativo:
            return False
        self._proc = self._lancar([sys.executable, "-m", "piloto.main"])
        if getattr(self._proc, "stdout", None) is not None:
            threading.Thread(target=self._ler, args=(self._proc,), daemon=True,
                             name="piloto-estado").start()
        return True

    def _ler(self, proc) -> None:
        try:
            for linha in proc.stdout:
                try:
                    estado = json.loads(linha)
                except ValueError:
                    estado = {"linha": linha.strip()[:200]}
                self.ultimo_estado = estado
                if self._ao_estado:
                    try:
                        self._ao_estado(estado)
                    except Exception:
                        pass
        except Exception:
            pass

    def parar(self) -> bool:
        proc, self._proc = self._proc, None
        estava = proc is not None and proc.poll() is None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write("parar\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            if self._largar is not None:
                self._largar()
            else:
                from adapters import teclas_jogo

                teclas_jogo.largar_tudo()
        except Exception:
            pass
        return estava
