# =============================================================================
#  JARVIS - desativa o inicio automatico
#
#  Remove a tarefa agendada criada por instalar_inicializacao.ps1.
#  Nao apaga nada do projeto: o assistente continua funcionando quando aberto
#  na mao pelo iniciar_jarvis.bat.
#
#  Rode: clique direito > "Executar com o PowerShell".
# =============================================================================

$ErrorActionPreference = 'Stop'
$NomeTarefa = 'JARVIS - Assistente Local'

Write-Host ''
Write-Host '  J.A.R.V.I.S - remocao do inicio automatico' -ForegroundColor Cyan
Write-Host '  -----------------------------------------' -ForegroundColor DarkCyan
Write-Host ''

$tarefa = Get-ScheduledTask -TaskName $NomeTarefa -ErrorAction SilentlyContinue
if (-not $tarefa) {
    Write-Host '  O inicio automatico ja nao estava ativo. Nada a fazer.' -ForegroundColor Yellow
    Write-Host ''
    Read-Host '  Enter para fechar'
    exit 0
}

try {
    Unregister-ScheduledTask -TaskName $NomeTarefa -Confirm:$false
    Write-Host '  [OK] Inicio automatico desativado.' -ForegroundColor Green
} catch {
    Write-Host "  [ERRO] Nao consegui remover a tarefa: $_" -ForegroundColor Red
    Read-Host '  Enter para sair'
    exit 1
}

# O processo que ja estiver rodando NAO e derrubado junto: encerrar o
# assistente no meio de uma resposta seria pior que deixar rodando ate o
# proximo reinicio. Quem quiser parar agora usa o botao SHUTDOWN do painel.
$rodando = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like '*autostart.py*' }

Write-Host ''
if ($rodando) {
    Write-Host '  O JARVIS continua rodando nesta sessao.' -ForegroundColor Yellow
    Write-Host '  Para parar agora: botao SHUTDOWN no painel (http://127.0.0.1:8765)'
} else {
    Write-Host '  Para abrir o assistente quando quiser: iniciar_jarvis.bat'
}
Write-Host ''
Read-Host '  Enter para fechar'
