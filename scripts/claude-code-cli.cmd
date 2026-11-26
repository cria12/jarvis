@echo off
REM ===========================================================================
REM  Abre o Claude Code (CLI) numa janela de terminal.
REM
REM  POR QUE UM LANCADOR, e nao o .exe direto no catalogo:
REM  o JARVIS abre aplicativos soltos da arvore de processos e SEM console
REM  (CREATE_NO_WINDOW), senao uma janela preta pisca a cada acao. Isso e certo
REM  para app grafico e inutil para um CLI -- ele abriria invisivel. Este
REM  arquivo existe para dar a ele uma janela de verdade.
REM
REM  CAMINHO: .local\bin\claude.exe e atualizado no lugar pelo instalador, e
REM  por isso e estavel. A pasta versionada
REM  (%APPDATA%\Claude\claude-code\<versao>\) fica como plano B, para o caso de
REM  o shim nao existir nesta maquina -- fixar a versao ali funcionaria ate a
REM  proxima atualizacao e depois falharia sem explicacao.
REM ===========================================================================
setlocal enabledelayedexpansion

set "ALVO=%USERPROFILE%\.local\bin\claude.exe"
if exist "%ALVO%" goto :abrir

set "BASE=%APPDATA%\Claude\claude-code"
set "ALVO="
REM Mais recente por DATA, nao por nome: no dia em que existir a 2.1.9 ao lado
REM da 2.1.260, comparar texto elegeria a 2.1.9 por engano.
for /f "delims=" %%v in ('dir /b /ad /o-d "%BASE%" 2^>nul') do (
    if not defined ALVO if exist "%BASE%\%%v\claude.exe" set "ALVO=%BASE%\%%v\claude.exe"
)

if not defined ALVO (
    echo Nao encontrei o Claude Code CLI.
    echo Procurei em "%USERPROFILE%\.local\bin" e em "%BASE%".
    pause
    exit /b 1
)

:abrir
cd /d "%USERPROFILE%"
"%ALVO%" %*
REM Segura a janela depois que o claude sai, para dar tempo de ler um erro.
echo.
pause
