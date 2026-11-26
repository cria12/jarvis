# =============================================================================
#  JARVIS - ativa o inicio automatico no Windows
#
#  Cria uma tarefa agendada que sobe o assistente sempre que voce faz login.
#  Rode UMA VEZ: clique direito neste arquivo > "Executar com o PowerShell".
#
#  POR QUE TAREFA AGENDADA E NAO A PASTA "INICIALIZAR":
#    - permite ATRASAR o inicio (o Ollama e a rede precisam subir antes)
#    - reinicia sozinha se o processo morrer
#    - nao pisca janela de console na sua cara toda vez que voce liga o PC
#    - da para desativar num clique pelo Agendador de Tarefas
#
#  NAO precisa de administrador: a tarefa roda no seu proprio usuario.
#  Para desfazer, rode desinstalar_inicializacao.ps1
# =============================================================================

$ErrorActionPreference = 'Stop'

$NomeTarefa   = 'JARVIS - Assistente Local'
$Raiz         = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonW      = Join-Path $Raiz '.venv\Scripts\pythonw.exe'
$Script       = Join-Path $Raiz 'autostart.py'
$AtrasoLogin  = 'PT45S'   # 45s depois do login: deixa a area de trabalho assentar

Write-Host ''
Write-Host '  J.A.R.V.I.S - instalacao do inicio automatico' -ForegroundColor Cyan
Write-Host '  ---------------------------------------------' -ForegroundColor DarkCyan
Write-Host ''

# --- 1. Conferencias antes de mexer em qualquer coisa -----------------------
if (-not (Test-Path $PythonW)) {
    Write-Host "  [ERRO] Nao encontrei $PythonW" -ForegroundColor Red
    Write-Host '         Crie o ambiente virtual antes de instalar o inicio automatico.'
    Read-Host '  Enter para sair'
    exit 1
}
if (-not (Test-Path $Script)) {
    Write-Host "  [ERRO] Nao encontrei $Script" -ForegroundColor Red
    Read-Host '  Enter para sair'
    exit 1
}

Write-Host "  Projeto : $Raiz"
Write-Host "  Executa : pythonw.exe autostart.py  (sem janela)"
Write-Host "  Quando  : ao fazer login, com 45s de atraso"
Write-Host ''

# --- 2. Remove instalacao anterior, se houver -------------------------------
$existente = Get-ScheduledTask -TaskName $NomeTarefa -ErrorAction SilentlyContinue
if ($existente) {
    Write-Host '  Ja existia uma tarefa; substituindo pela versao nova.' -ForegroundColor Yellow
    Unregister-ScheduledTask -TaskName $NomeTarefa -Confirm:$false
}

# --- 3. Monta e registra a tarefa -------------------------------------------
# -WorkingDirectory e obrigatorio: o autostart.py resolve config.yaml, data/ e
# os modelos por caminho relativo a raiz do projeto.
$acao = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$Script`"" -WorkingDirectory $Raiz

$gatilho = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$gatilho.Delay = $AtrasoLogin

# ExecutionTimeLimit 0 = sem limite. O padrao do Windows mata a tarefa depois
# de 3 dias, o que derrubaria o assistente sozinho num PC que fica ligado.
$config = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -DontStopOnIdleEnd `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0)

$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

try {
    Register-ScheduledTask -TaskName $NomeTarefa -Action $acao -Trigger $gatilho `
        -Settings $config -Principal $principal `
        -Description 'Inicia o assistente local JARVIS (voz + RAG) ao fazer login.' | Out-Null
} catch {
    Write-Host "  [ERRO] Nao consegui registrar a tarefa: $_" -ForegroundColor Red
    Read-Host '  Enter para sair'
    exit 1
}

Write-Host '  [OK] Inicio automatico ativado.' -ForegroundColor Green
Write-Host ''
Write-Host '  A partir do proximo login o JARVIS sobe sozinho, sem janela.'
Write-Host '  Painel: http://127.0.0.1:8765'
Write-Host ''
Write-Host '  Verificar se funcionou    : data\autostart.log'
Write-Host '  Testar agora sem reiniciar: Start-ScheduledTask -TaskName "' -NoNewline
Write-Host $NomeTarefa -NoNewline; Write-Host '"'
Write-Host '  Desativar                 : desinstalar_inicializacao.ps1'
Write-Host ''

# --- 4. Aviso honesto sobre memoria -----------------------------------------
$ram = Get-CimInstance Win32_OperatingSystem
$totalGB = [math]::Round($ram.TotalVisibleMemorySize / 1MB, 1)
if ($totalGB -lt 24) {
    Write-Host "  ATENCAO: esta maquina tem $totalGB GB de RAM." -ForegroundColor Yellow
    Write-Host '  O JARVIS ocupa cerca de 5,5 GB (embeddings + reranker + Whisper) e o'
    Write-Host '  Ollama mais 1,2 GB. Subindo no login, essa memoria fica reservada o'
    Write-Host '  tempo todo, mesmo quando voce nao esta usando o assistente.'
    Write-Host '  Se o PC ficar lento, desative com desinstalar_inicializacao.ps1 e'
    Write-Host '  passe a abrir na mao pelo iniciar_jarvis.bat.'
    Write-Host ''
}

Read-Host '  Enter para fechar'
