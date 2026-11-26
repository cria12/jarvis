<#
  Instalador do JARVIS para Windows 10/11.

    Clique direito > "Executar com o PowerShell"
    ou:  powershell -ExecutionPolicy Bypass -File .\instalar.ps1 [-Sim] [-SemModelo]

  Verifica o Python (3.10 a 3.13), cria o .venv, instala as dependências (com
  CUDA se houver placa NVIDIA), cria o config.yaml a partir do exemplo,
  instala/arranca o Ollama, descarrega o modelo e corre o diagnóstico.
  Nunca pede nem guarda chaves (ver CONFIGURAR_COM_CLAUDE.md).
#>
param([switch]$Sim, [switch]$SemModelo, [switch]$SemOllama)
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Ok($t)    { Write-Host "  OK  $t" -ForegroundColor Green }
function Aviso($t) { Write-Host "  !   $t" -ForegroundColor Yellow }
function Passo($t) { Write-Host "`n> $t" -ForegroundColor Cyan }
function Pergunta($t) {
    if ($Sim) { return $true }
    $r = Read-Host "$t [s/N]"
    return $r -match '^[sSyY]'
}

Write-Host "JARVIS - instalação para Windows"

# ------------------------------------------------------------------ Python
Passo "Python"
$pyExe = $null; $pyArgs = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    foreach ($v in @("3.12", "3.13", "3.11", "3.10")) {
        & py "-$v" -c "import sys" 2>$null
        if ($LASTEXITCODE -eq 0) { $pyExe = "py"; $pyArgs = @("-$v"); break }
    }
}
if (-not $pyExe -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $ver = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
    if ($ver -in @("3.10", "3.11", "3.12", "3.13")) { $pyExe = "python" }
}
if (-not $pyExe) {
    Write-Host "  Precisa do Python 3.12: winget install Python.Python.3.12" -ForegroundColor Red
    Write-Host "  (ou https://www.python.org/downloads/ com 'Add python.exe to PATH')"
    exit 1
}
Ok ("Python: " + (& $pyExe @pyArgs --version))

# ------------------------------------------------------------------ .venv
Passo "Ambiente Python (.venv) e dependências"
if (-not (Test-Path ".venv\Scripts\python.exe")) { & $pyExe @pyArgs -m venv .venv }
$vpy = ".venv\Scripts\python.exe"
& $vpy -m pip install --upgrade pip wheel | Out-Null
& $vpy -m pip install -r requirements-windows.txt
if ($LASTEXITCODE -ne 0) { throw "pip falhou" }
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    Ok "Placa NVIDIA encontrada: a instalar o CUDA para o Whisper na GPU"
    & $vpy -m pip install -r requirements-gpu.txt
}
Ok "Dependências instaladas"

# ------------------------------------------------------------------ config
Passo "Configuração"
if (-not (Test-Path "config.yaml")) {
    Copy-Item "config.exemplo.yaml" "config.yaml"
    Ok "config.yaml criado a partir do exemplo (é seu: o git ignora-o)"
} else { Ok "config.yaml já existe (não mexi)" }
if (-not (Test-Path ".env")) { Copy-Item ".env.exemplo" ".env"; Ok ".env criado" }
New-Item -ItemType Directory -Force -Path "data\documents" | Out-Null

# ------------------------------------------------------------------ Ollama
Passo "Ollama (o modelo de linguagem local)"
if ($SemOllama) {
    Aviso "Ollama saltado (-SemOllama)"
} elseif (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    if ((Get-Command winget -ErrorAction SilentlyContinue) -and (Pergunta "Instalar o Ollama com o winget?")) {
        winget install --id Ollama.Ollama -e --accept-source-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                    [System.Environment]::GetEnvironmentVariable("Path", "User")
    } else {
        Aviso "Instale o Ollama de https://ollama.com/download e corra este script outra vez."
    }
}
if ((-not $SemOllama) -and (Get-Command ollama -ErrorAction SilentlyContinue)) {
    try { Invoke-RestMethod -TimeoutSec 2 http://127.0.0.1:11434/api/tags | Out-Null }
    catch { Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden; Start-Sleep 3 }
    $mod = & $vpy -c "import yaml;print(yaml.safe_load(open('config.yaml',encoding='utf-8'))['llm']['model'])"
    if (-not $SemModelo) {
        $tem = (& ollama list) -match ("^" + [regex]::Escape($mod) + "\s")
        if ($tem) { Ok "Modelo $mod já descarregado" }
        elseif (Pergunta "Descarregar o modelo $mod (alguns GB)?") { & ollama pull $mod }
    }
}

# ------------------------------------------------------------------ arranque
if (Pergunta "Arrancar o JARVIS sozinho ao entrar no Windows?") {
    & powershell -ExecutionPolicy Bypass -File ".\instalar_inicializacao.ps1"
}

# ------------------------------------------------------------------ diagnóstico
Passo "Diagnóstico"
& $vpy jarvis.py doutor
if ($LASTEXITCODE -ne 0) { Aviso "O diagnóstico encontrou algo: veja acima." }

Write-Host ""
Write-Host "Instalado." -ForegroundColor Green
Write-Host "   Arrancar:           iniciar_jarvis.bat   (painel em http://127.0.0.1:8765)"
Write-Host "   Os seus documentos: data\documents\  e depois  .venv\Scripts\python.exe jarvis.py indexar"
Write-Host "   Configurar o resto: CONFIGURAR_COM_CLAUDE.md"
# O doutor pode avisar (sem Ollama, sem voz descarregada): a instalação acabou.
exit 0
