@echo off
REM ============================================================================
REM  JARVIS - inicializacao manual, com janela visivel.
REM
REM  Use este arquivo para abrir o assistente na mao (clique duplo) ou para ver
REM  as mensagens de erro. A inicializacao automatica do Windows usa o
REM  pythonw.exe, que roda sem janela nenhuma - por isso ali os erros vao para
REM  data\autostart.log em vez da tela.
REM
REM  Para ativar o inicio automatico, execute uma unica vez:
REM      instalar_inicializacao.ps1  (clique direito > Executar com PowerShell)
REM ============================================================================

REM Vai para a pasta deste arquivo, seja qual for o diretorio de onde foi chamado.
cd /d "%~dp0"

title JARVIS

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo  [ERRO] Ambiente virtual nao encontrado em .venv\Scripts\python.exe
    echo         Rode primeiro:  python -m venv .venv
    echo                         .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

echo.
echo   J.A.R.V.I.S
echo   iniciando... o painel abre em http://127.0.0.1:8765
echo   (feche esta janela para desligar o assistente)
echo.

set PYTHONUTF8=1
".venv\Scripts\python.exe" autostart.py --abrir-painel %*

REM Se cair aqui com erro, mantem a janela aberta para dar tempo de ler.
if errorlevel 1 (
    echo.
    echo  [ERRO] O JARVIS terminou com falha. Detalhes em data\autostart.log
    echo.
    pause
)
