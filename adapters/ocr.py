"""Ler o texto da janela da frente no Linux: "resume esta página", "explica
o erro no terminal".

DUAS VIAS, pela ordem
  1. A árvore de acessibilidade (adapters/atspi.py): o texto EXATO que a app
     mostra — terminais (VTE), apps GTK, o Chrome com a acessibilidade
     ligada. Sem captura, sem erros de leitura, ~10 ms.
  2. OCR da captura da janela (mss + Tesseract `por+eng`), para o que não
     publica a árvore (o Chrome aberto antes de ligar a acessibilidade,
     imagens, PDFs digitalizados).

O Tesseract é um programa do sistema; esta máquina (LFS, sem apt) não o
tinha a 25/11. Sem ele, a via 2 diz isso mesmo em vez de falhar calada.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import List, Optional, Tuple

MIN_CHARS_ARVORE = 40          # menos que isto da árvore: tenta o OCR
IDIOMAS = "por+eng"
# O Tesseract compilado em ~/.local (25/11) procura os idiomas em "./" se
# ninguém lhe disser onde estão.
TESSDATA = Path.home() / ".local" / "share" / "tessdata"


def _args_tessdata() -> List[str]:
    if os.environ.get("TESSDATA_PREFIX") or not TESSDATA.is_dir():
        return []
    return ["--tessdata-dir", str(TESSDATA)]


def tesseract_disponivel() -> Tuple[bool, str]:
    exe = shutil.which("tesseract")
    if not exe:
        return False, ("o OCR precisa do Tesseract, que não está instalado neste PC")
    try:
        r = subprocess.run([exe, *_args_tessdata(), "--list-langs"], capture_output=True, text=True, timeout=5)
        langs = set(r.stdout.split()) | set(r.stderr.split())
    except Exception as exc:
        return False, f"o Tesseract não respondeu ({exc})"
    falta = [l for l in IDIOMAS.split("+") if l not in langs]
    if falta:
        return False, f"faltam os idiomas {', '.join(falta)} do Tesseract"
    return True, ""


def capturar(regiao: Optional[Tuple[int, int, int, int]] = None, destino: Optional[str] = None
             ) -> Tuple[str, int, int]:
    """PNG da região (x, y, w, h) ou do ecrã principal. (caminho, largura, altura)."""
    import mss
    import mss.tools

    destino = destino or os.path.join(tempfile.gettempdir(), "jarvis_janela.png")
    with mss.mss() as m:
        mon = m.monitors[1]
        if regiao and regiao[2] > 0 and regiao[3] > 0:
            x, y, w, h = regiao
            area = {"left": max(0, x), "top": max(0, y), "width": int(w), "height": int(h)}
        else:
            area = mon
        img = m.grab(area)
        mss.tools.to_png(img.rgb, img.size, output=destino)
        return destino, img.size[0], img.size[1]


def ocr_tesseract(png: str, timeout: float = 30.0) -> List[str]:
    r = subprocess.run(["tesseract", *_args_tessdata(), png, "stdout", "-l", IDIOMAS,
                        "--psm", "3"],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "tesseract falhou").strip()[:200])
    return [l.rstrip() for l in r.stdout.splitlines() if l.strip()]


def _linhas_da_arvore(linhas) -> List[str]:
    """[(x, y, w, h, texto)] -> linhas de cima para baixo, sem repetidos."""
    ordenadas = sorted(linhas, key=lambda l: (int(l[1]), int(l[0])))
    saida, vistos = [], set()
    for l in ordenadas:
        for parte in str(l[4]).splitlines():
            parte = parte.rstrip()
            if parte.strip() and parte not in vistos:
                vistos.add(parte)
                saida.append(parte)
    return saida


def ler_texto_da_janela_ativa(leitor=None, ocr=None, capturar_fn=None):
    """A LeituraTela (adapters/tela.py) da janela da frente."""
    from adapters.tela import LeituraTela

    t0 = time.perf_counter()
    regiao = None
    titulo = ""
    try:
        if leitor is None:
            from adapters.atspi import leitor_padrao

            leitor = leitor_padrao()
        jan = leitor.janela_da_frente()
        if jan is not None:
            titulo = jan.titulo
            linhas, regiao = leitor.textos(jan.hwnd)
            texto = _linhas_da_arvore(linhas)
            if sum(len(l) for l in texto) >= MIN_CHARS_ARVORE:
                return LeituraTela(largura=int(regiao[2]), altura=int(regiao[3]),
                                   idioma="arvore", linhas=texto,
                                   elapsed_ms=(time.perf_counter() - t0) * 1000)
    except Exception:
        pass
    # Via 2: OCR.
    if ocr is None:
        ok, motivo = tesseract_disponivel()
        if not ok:
            nome = f" ({titulo})" if titulo else ""
            return LeituraTela(erro=f"esta janela{nome} não publica o texto e {motivo}",
                               elapsed_ms=(time.perf_counter() - t0) * 1000)
        ocr = ocr_tesseract
    try:
        png, w, h = (capturar_fn or capturar)(regiao)
        linhas = ocr(png)
    except Exception as exc:
        return LeituraTela(erro=f"OCR falhou: {exc}",
                           elapsed_ms=(time.perf_counter() - t0) * 1000)
    return LeituraTela(largura=w, altura=h, arquivo=png, idioma=IDIOMAS, linhas=linhas,
                       elapsed_ms=(time.perf_counter() - t0) * 1000)
