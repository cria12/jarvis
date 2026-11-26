# =============================================================================
#  JARVIS - libera a porta do painel para o celular
#
#  Cria DUAS regras de firewall de ENTRADA na porta 8765, que e por onde o
#  Atalho do iPhone fala com o assistente:
#    - "JARVIS painel (Tailscale)": so aparelhos da SUA rede Tailscale
#      (100.64.0.0/10), em qualquer rede onde o PC esteja. E a que os Atalhos
#      usam, em casa e fora.
#    - "JARVIS painel (casa)": aparelhos da mesma sub-rede, SO quando o Wi-Fi
#      esta marcado como rede PRIVADA no Windows. Num Wi-Fi publico (cafe,
#      aeroporto) esta regra nao se aplica e a porta fica fechada.
#
#  Rode UMA VEZ: clique direito neste arquivo > "Executar com o PowerShell".
#  Ele pede elevacao sozinho - regra de firewall exige administrador.
#
#  O QUE PROTEGE, ALEM DO FIREWALL
#    Todo pedido que nao venha do proprio PC exige o token de 43 caracteres
#    (data\token.txt), em TODAS as rotas e no WebSocket. Sem ele a resposta
#    e 401, sempre.
#
#  Isto NAO expoe nada para a internet. O roteador nao encaminha nada de fora
#  sem voce mandar - e nunca mande: fora de casa, o caminho e o Tailscale.
#
#  Para desfazer:
#    Remove-NetFirewallRule -DisplayName 'JARVIS painel*'   (como admin)
# =============================================================================

param([switch]$Elevado)

$ErrorActionPreference = 'Stop'
$Nome     = 'JARVIS painel'
$NomeTS   = 'JARVIS painel (Tailscale)'
$NomeCasa = 'JARVIS painel (casa)'
$Porta    = 8765

# --- Autoelevacao -----------------------------------------------------------
# Sem isto o script falha no meio, depois de ja ter impresso meia tela, com um
# "Acesso negado" que nao explica nada. Melhor pedir a permissao na hora certa.
$identidade = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal  = New-Object Security.Principal.WindowsPrincipal($identidade)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host ''
    Write-Host '  Regra de firewall exige administrador - pedindo elevacao...' -ForegroundColor Yellow
    $caminho = $MyInvocation.MyCommand.Path
    Start-Process powershell -Verb RunAs -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$caminho`"", '-Elevado'
    )
    exit 0
}

Write-Host ''
Write-Host '  J.A.R.V.I.S - liberando a porta para o celular' -ForegroundColor Cyan
Write-Host '  ----------------------------------------------' -ForegroundColor DarkCyan
Write-Host ''

# --- 1. Remove as regras antigas ---------------------------------------------
# Inclui a regra 'JARVIS painel' da versao anterior, que abria a porta em
# QUALQUER rede, Wi-Fi publico incluido.
foreach ($n in @($Nome, $NomeTS, $NomeCasa)) {
    if (Get-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue) {
        Write-Host "  Removendo a regra antiga '$n'..." -ForegroundColor DarkGray
        Remove-NetFirewallRule -DisplayName $n
    }
}

# --- 2. Cria ----------------------------------------------------------------
# A versao anterior usava UMA regra com -Profile Any, porque o Wi-Fi desta
# maquina aparece como rede PUBLICA e uma regra "so privada" nao se aplicava.
# O preco era a porta aberta em qualquer Wi-Fi publico. Agora:
#   Tailscale: qualquer perfil, mas so enderecos 100.64.0.0/10 - so passam
#              aparelhos autenticados na SUA conta Tailscale.
#   Casa:      so perfil Privado, so a sub-rede local.
New-NetFirewallRule -DisplayName $NomeTS `
    -Direction Inbound -Action Allow `
    -Protocol TCP -LocalPort $Porta `
    -Profile Any -RemoteAddress '100.64.0.0/10' `
    -Description 'Painel do JARVIS - so aparelhos da rede Tailscale' | Out-Null
New-NetFirewallRule -DisplayName $NomeCasa `
    -Direction Inbound -Action Allow `
    -Protocol TCP -LocalPort $Porta `
    -Profile Private -RemoteAddress LocalSubnet `
    -Description 'Painel do JARVIS - rede de casa marcada como Privada' | Out-Null

Write-Host "  [OK] Porta $Porta liberada para o Tailscale (casa e fora)." -ForegroundColor Green

$publicas = Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -eq 'Public' }
if ($publicas) {
    Write-Host ''
    Write-Host '  Estas redes estao como PUBLICAS; nelas so o Tailscale entra:' -ForegroundColor Yellow
    foreach ($p in $publicas) { Write-Host "    - $($p.InterfaceAlias): $($p.Name)" }
    Write-Host '  Se uma delas e o Wi-Fi de CASA e quer usar jarvis.local, marque-a' -ForegroundColor Yellow
    Write-Host '  como Privada em Definicoes > Rede e Internet > Wi-Fi > (a rede).' -ForegroundColor Yellow
}
Write-Host ''

# --- 3. Como configurar o celular -------------------------------------------
# O token NAO e impresso numa URL: ?token= ficava no historico do Safari, e o
# servidor ja nem o aceita assim. O codigo de 6 digitos e de uso unico.
Write-Host '  Para configurar o iPhone, rode "python jarvis.py celular":' -ForegroundColor Cyan
Write-Host '  ele mostra um codigo de 6 digitos, de uso unico.' -ForegroundColor Cyan

Write-Host ''
Write-Host '  Para desfazer:  Remove-NetFirewallRule -DisplayName ''JARVIS painel*''' -ForegroundColor DarkGray
Write-Host ''
Read-Host '  Enter para fechar'
