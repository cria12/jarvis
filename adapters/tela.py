"""Leitura de tela: captura + OCR nativo do Windows em português.

ZERO DEPENDÊNCIA, ZERO VRAM. O Windows já tem um motor de OCR embutido
(`Windows.Media.Ocr`) com o idioma pt-BR instalado nesta máquina. Um modelo de
visão faria o mesmo trabalho consumindo 2 GB de VRAM que este computador não
tem sobrando.

TRÊS ARMADILHAS QUE CUSTARAM TEMPO — não desfaça nenhuma delas:

1. `Add-Type -AssemblyName System.Runtime.WindowsRuntime` é OBRIGATÓRIO.
   Sem ele, `[System.WindowsRuntimeSystemExtensions]` não existe e o script
   morre com "Não é possível localizar o tipo".

2. O PowerShell precisa rodar em `-STA`. As APIs WinRT exigem esse modelo de
   threading; em MTA a operação assíncrona simplesmente NUNCA retorna, e o
   processo fica pendurado para sempre sem imprimir nada.

3. Toda chamada WinRT é assíncrona e precisa de `AsTask(...).Wait(timeout)`.
   Usar `Wait(-1)` (infinito) transforma qualquer imprevisto em travamento
   permanente — foi exatamente o que aconteceu na primeira tentativa.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

_SCRIPT = r"""
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms

$destino = '__PNG__'

# --- captura ---
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen(0, 0, 0, 0, $bmp.Size)
$bmp.Save($destino, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()

if ('__SO_CAPTURA__' -eq 'sim') {
  @{ largura = $b.Width; altura = $b.Height; arquivo = $destino; linhas = @() } |
    ConvertTo-Json -Compress
  exit 0
}

# --- OCR ---
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null

$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Esperar($op, $tipo) {
  $t = $asTask.MakeGenericMethod($tipo).Invoke($null, @($op))
  if (-not $t.Wait(20000)) { throw 'timeout na operacao WinRT' }
  $t.Result
}

$f  = Esperar ([Windows.Storage.StorageFile]::GetFileFromPathAsync($destino)) ([Windows.Storage.StorageFile])
$s  = Esperar ($f.OpenAsync(0)) ([Windows.Storage.Streams.IRandomAccessStream])
$d  = Esperar ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
$sb = Esperar ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$e  = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $e) { throw 'nenhum idioma de OCR instalado' }
$r  = Esperar ($e.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult])

$linhas = @()
foreach ($l in $r.Lines) { $linhas += $l.Text }
@{
  largura = $b.Width; altura = $b.Height; arquivo = $destino
  idioma  = $e.RecognizerLanguage.LanguageTag
  linhas  = $linhas
} | ConvertTo-Json -Compress -Depth 3
"""


@dataclass
class LeituraTela:
    largura: int = 0
    altura: int = 0
    arquivo: str = ""
    idioma: str = ""
    linhas: List[str] = field(default_factory=list)
    erro: str = ""
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.erro

    @property
    def texto(self) -> str:
        return "\n".join(self.linhas)

    def resumo_para_prompt(self, max_chars: int = 1200) -> str:
        """Texto da tela cortado no orçamento — cada token custa TTFT."""
        t = self.texto.strip()
        if len(t) <= max_chars:
            return t or "(nada legível na tela)"
        return t[:max_chars].rstrip() + "…"

    def para_json(self) -> dict:
        return {"largura": self.largura, "altura": self.altura,
                "idioma": self.idioma, "linhas": self.linhas,
                "total_linhas": len(self.linhas), "erro": self.erro,
                "elapsed_ms": round(self.elapsed_ms, 1)}


def ler_tela(so_captura: bool = False, timeout: float = 45.0,
             destino: Optional[str] = None) -> LeituraTela:
    """Captura a tela principal e devolve o texto reconhecido."""
    if sys.platform.startswith("linux") and not so_captura:
        # Linux (25/11): a árvore de acessibilidade, e o Tesseract de recurso.
        from adapters.ocr import ler_texto_da_janela_ativa

        return ler_texto_da_janela_ativa()
    if sys.platform != "win32":
        return LeituraTela(erro="leitura de tela só está disponível no Windows")

    png = destino or os.path.join(tempfile.gettempdir(), "jarvis_tela.png")
    script = (_SCRIPT
              .replace("__PNG__", png.replace("'", "''"))
              .replace("__SO_CAPTURA__", "sim" if so_captura else "nao"))

    arq = None
    t0 = time.perf_counter()
    try:
        # O script vai por ARQUIVO, não por -Command: ele tem aspas, crases e
        # acentos que o parser da linha de comando estragaria.
        with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False,
                                         encoding="utf-8-sig") as fh:
            fh.write(script)
            arq = fh.name
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
             "Bypass", "-STA", "-File", arq],
            capture_output=True, text=True, timeout=timeout,
            creationflags=SEM_JANELA, encoding="utf-8", errors="replace",
        )
        bruto = (proc.stdout or "").strip()
        if not bruto:
            return LeituraTela(erro=(proc.stderr or "sem saída do PowerShell")[:200],
                               elapsed_ms=(time.perf_counter() - t0) * 1000)
        # strict=False: o texto lido da tela traz tabs e quebras de linha
        # cruas, que o parser estrito do JSON recusa como "caractere de
        # controle inválido". Aqui eles são conteúdo legítimo, não corrupção.
        dados = json.loads(bruto[bruto.find("{"):bruto.rfind("}") + 1],
                           strict=False)
        linhas = dados.get("linhas") or []
        if isinstance(linhas, str):
            linhas = [linhas]
        return LeituraTela(
            largura=int(dados.get("largura") or 0),
            altura=int(dados.get("altura") or 0),
            arquivo=dados.get("arquivo") or png,
            idioma=dados.get("idioma") or "",
            linhas=[str(x) for x in linhas if str(x).strip()],
            elapsed_ms=(time.perf_counter() - t0) * 1000,
        )
    except subprocess.TimeoutExpired:
        return LeituraTela(erro=f"OCR passou de {timeout:.0f}s e foi cancelado",
                           elapsed_ms=(time.perf_counter() - t0) * 1000)
    except Exception as exc:
        return LeituraTela(erro=f"{type(exc).__name__}: {exc}",
                           elapsed_ms=(time.perf_counter() - t0) * 1000)
    finally:
        if arq:
            try:
                Path(arq).unlink()
            except Exception:
                pass
