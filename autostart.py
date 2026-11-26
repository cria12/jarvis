"""Lançador do JARVIS para a inicialização do Windows.

Não é só "rodar o servidor". No boot, três coisas dão errado se você
simplesmente executar `jarvis.py voz`:

1. O OLLAMA AINDA NÃO SUBIU. O app de bandeja dele demora, e o JARVIS marcaria
   o LLM como OFFLINE logo na largada. Aqui esperamos ele responder.

2. DUAS INSTÂNCIAS DISPUTANDO O MICROFONE. Se você já tinha aberto o JARVIS na
   mão, a tarefa agendada abriria uma segunda — e as duas brigariam pelo mesmo
   dispositivo de áudio, com resultado imprevisível. Checamos a porta antes.

3. SEM CONSOLE, SEM ERRO VISÍVEL. Rodando por `pythonw.exe` não há janela; se
   algo falhar, falha em silêncio. Por isso tudo aqui vai para um arquivo de
   log com data.

Uso normal: chamado pela tarefa agendada criada por instalar_inicializacao.ps1.
Para testar na mão:  .venv\\Scripts\\python.exe autostart.py --diagnostico
"""
from __future__ import annotations

# OpenMP SEM espera ativa (27/10). O Silero VAD (pysilero-vad 3.x, ggml)
# corre ~31 vezes por segundo, e as threads do OpenMP ficavam a girar entre
# quadros: 298% de CPU com o JARVIS parado, o que deixava a busca nos
# documentos 2x mais lenta. Com PASSIVE: 3%, e 0,9 ms por quadro. Tem de
# estar no ambiente ANTES de qualquer biblioteca carregar o OpenMP.
import os as _os

_os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

import argparse
import socket
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

RAIZ = Path(__file__).resolve().parent
LOG = RAIZ / "data" / "autostart.log"

# Marca se stdout foi apontado para o próprio arquivo de log. Quando isso
# acontece, `registrar` não pode imprimir além de escrever — o print cairia no
# mesmo arquivo e cada linha apareceria duplicada.
_SAIDA_NO_LOG = False

PORTA_PADRAO = 8765
ESPERA_OLLAMA_S = 120       # boot frio com disco ocupado pode passar de 1 min
INTERVALO_S = 3


def redirecionar_saida_para_log() -> None:
    """Dá um stdout/stderr reais ao processo quando ele roda sem console.

    ESTE É O BUG QUE DERRUBAVA A INICIALIZAÇÃO AUTOMÁTICA.

    Sob `pythonw.exe` não existe console, e o Python define `sys.stdout` e
    `sys.stderr` como None. O uvicorn, ao ser configurado, monta seu logger
    padrão com um handler que aponta para `ext://sys.stdout` — e o
    logging.config estoura com "Unable to configure formatter 'default'".
    Resultado observado no log do usuário: três tentativas seguidas de abrir o
    JARVIS, todas mortas antes de o servidor subir, sem nada aparecer na tela
    porque não havia tela.

    Apontar os dois para o arquivo de log resolve na raiz: vale para o uvicorn
    e para qualquer biblioteca que resolva imprimir algo.
    """
    global _SAIDA_NO_LOG
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        saida = open(LOG, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = saida
            _SAIDA_NO_LOG = True
        if sys.stderr is None:
            sys.stderr = saida
    except Exception:
        # Sem console E sem arquivo: silencia em vez de derrubar o assistente.
        import io

        if sys.stdout is None:
            sys.stdout = io.StringIO()
        if sys.stderr is None:
            sys.stderr = io.StringIO()


def registrar(msg: str) -> None:
    linha = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        # Trunca o log quando passa de ~1 MB: um assistente que liga todo dia
        # geraria um arquivo infinito.
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            recentes = LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
            LOG.write_text("\n".join(recentes) + "\n", encoding="utf-8")
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(linha + "\n")
    except Exception:
        pass
    if not _SAIDA_NO_LOG:
        print(linha, flush=True)


def porta_ocupada(porta: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex((host, porta)) == 0


def esperar_ollama(host: str, limite_s: int = ESPERA_OLLAMA_S) -> bool:
    """Aguarda o Ollama responder. Devolve False se estourar o tempo.

    Não abortamos quando falha: sem LLM o JARVIS ainda sobe com o painel
    mostrando o subsistema em vermelho, o que é muito melhor que não subir e
    não explicar nada.
    """
    alvo = host.rstrip("/") + "/api/tags"
    limite = time.time() + limite_s
    tentativa = 0
    while time.time() < limite:
        tentativa += 1
        try:
            with urlopen(alvo, timeout=3) as r:
                if r.status == 200:
                    registrar(f"Ollama respondeu na tentativa {tentativa}")
                    return True
        except (URLError, OSError, ValueError):
            pass
        time.sleep(INTERVALO_S)
    registrar(f"AVISO: Ollama não respondeu em {limite_s}s — subindo mesmo assim")
    return False


def diagnostico(porta: int, host_ollama: str) -> int:
    registrar("--- diagnóstico ---")
    registrar(f"raiz do projeto : {RAIZ}")
    registrar(f"python          : {sys.executable}")
    venv = RAIZ / ".venv" / "Scripts" / "python.exe"
    registrar(f"venv existe     : {venv.exists()}  ({venv})")
    registrar(f"config.yaml     : {(RAIZ / 'config.yaml').exists()}")
    registrar(f"porta {porta} ocupada: {porta_ocupada(porta)}")
    try:
        with urlopen(host_ollama.rstrip('/') + "/api/tags", timeout=3) as r:
            registrar(f"Ollama          : HTTP {r.status}")
    except Exception as exc:
        registrar(f"Ollama          : indisponível ({type(exc).__name__})")
    registrar(f"log             : {LOG}")
    return 0


# ---------------------------------------------------------------- vigilante
# POR QUE UM VIGILANTE
#     O processo do servidor morre de vez em quando com 0xc0000005 (acesso
#     inválido à memória) num módulo nativo sem nome — visto a 07/09, 09/09,
#     15/09 e duas vezes a 25/09. Não é exceção Python: é uma biblioteca em C
#     (CUDA, ONNX, PortAudio) a cair, e nada no código Python o pode apanhar.
#
#     Antes, quando isso acontecia, o JARVIS ficava em baixo até alguém
#     reiniciar o PC. Com o celular a depender dele pela Siri, isso deixou de
#     ser aceitável: o sintoma era "Ocorreu um erro" no iPhone, sem pista.
#
#     O vigilante é um processo leve que só arranca o servidor e espera. Se o
#     servidor sair com código 0, foi desligamento pedido — o vigilante sai
#     também. Qualquer outro código é queda, e ele volta a arrancar.
#
#     O que ele NÃO faz: esconder o problema. Cada queda fica no log com o
#     código de saída, para que a causa continue visível e investigável.
PAUSA_REINICIO_S = (5, 15, 60)       # quedas seguidas esperam mais
JANELA_QUEDAS_S = 600                # quedas mais velhas que isto não contam

# TRAVADO TAMBÉM É CAÍDO. Um processo vivo que não responde é pior que um
# morto: o código de saída nunca chega, e o vigilante esperava para sempre
# ao lado de um servidor que já não servia ninguém. Por isso ele também
# pergunta, de tempos a tempos, se o servidor está bem:
#   - o painel não responde (event loop bloqueado)        -> travado
#   - um turno está vivo há mais de LIMITE_TURNO_S         -> travado
# Só depois de o servidor ter respondido UMA vez: o arranque leva quase um
# minuto a carregar modelos, e isso não é travamento.
INTERVALO_SONDA_S = 30
FALHAS_ATE_REINICIAR = 4             # ~2 minutos seguidos sem saúde
LIMITE_TURNO_S = 600                 # pesquisa longa cabe; 10 min não é turno
LIMITE_ARRANQUE_S = 600              # nunca respondeu em 10 min: preso no arranque


def _saude(porta: int) -> tuple:
    """(bom, motivo) consultando o próprio servidor pelo localhost."""
    import json

    try:
        with urlopen(f"http://127.0.0.1:{porta}/api/saude", timeout=10) as r:
            dados = json.loads(r.read().decode("utf-8", "ignore") or "{}")
    except Exception as exc:
        return False, f"painel não responde ({type(exc).__name__})"
    turno = float(dados.get("turno_s") or 0)
    if turno > LIMITE_TURNO_S:
        return False, f"turno preso há {turno:.0f}s"
    return True, ""


def _matar_arvore(processo) -> None:
    """O Popen é o LANÇADOR do venv; o servidor é filho dele. Matar só o
    lançador deixava o servidor órfão, a segurar a porta."""
    try:
        import psutil

        pai = psutil.Process(processo.pid)
        for p in pai.children(recursive=True):
            try:
                p.kill()
            except Exception:
                pass
        pai.kill()
    except Exception:
        try:
            processo.kill()
        except Exception:
            pass


def _esperar_ou_travar(filho, porta: int) -> tuple:
    """Espera o filho sair; devolve (codigo, motivo_do_travamento)."""
    import subprocess

    inicio = time.time()
    respondeu = False
    falhas = 0
    while True:
        try:
            return filho.wait(timeout=INTERVALO_SONDA_S), ""
        except subprocess.TimeoutExpired:
            pass
        bom, motivo = _saude(porta)
        if bom:
            respondeu, falhas = True, 0
            continue
        if not respondeu:
            if time.time() - inicio > LIMITE_ARRANQUE_S:
                _matar_arvore(filho)
                filho.wait(timeout=30)
                return -1, f"não respondeu em {LIMITE_ARRANQUE_S}s de arranque"
            continue
        falhas += 1
        if falhas >= FALHAS_ATE_REINICIAR:
            _matar_arvore(filho)
            try:
                filho.wait(timeout=30)
            except Exception:
                pass
            return -1, motivo


def vigiar(args) -> int:
    import os
    import subprocess

    comando = [sys.executable, str(Path(__file__).resolve()), "--filho",
               "--pai", str(os.getpid()),
               "--host", args.host, "--porta", str(args.porta),
               "--espera-ollama", str(args.espera_ollama)]
    quedas: list = []
    primeira = True
    while True:
        cmd = comando + (["--abrir-painel"] if (args.abrir_painel and primeira) else [])
        primeira = False
        inicio = time.time()
        registrar("vigilante: a arrancar o servidor")
        filho = subprocess.Popen(cmd, cwd=str(RAIZ), creationflags=0x08000000)
        codigo, travado = _esperar_ou_travar(filho, args.porta)
        if travado:
            registrar(f"vigilante: servidor TRAVADO ({travado}); processo "
                      f"encerrado à força")
        if codigo == 0:
            registrar("vigilante: servidor saiu normalmente; vigilante encerrado")
            return 0
        agora = time.time()
        quedas = [t for t in quedas if agora - t < JANELA_QUEDAS_S] + [agora]
        pausa = PAUSA_REINICIO_S[min(len(quedas), len(PAUSA_REINICIO_S)) - 1]
        registrar(f"vigilante: servidor CAIU com código {codigo & 0xFFFFFFFF:#x} após "
                  f"{agora - inicio:.0f}s ({len(quedas)} queda(s) em 10 min); "
                  f"a reiniciar em {pausa}s")
        time.sleep(pausa)


LOG_CRASH = RAIZ / "data" / "crash_python.log"


def _registar_crashes_nativos() -> None:
    """Escreve a pilha Python de TODAS as threads quando o processo crasha.

    O Visualizador de Eventos só diz "0xc0000005, módulo desconhecido" — não
    diz que biblioteca nem que linha. O faulthandler instala um tratador de
    sinal em C que, no momento da violação de acesso, despeja onde cada
    thread Python estava. É a diferença entre suspeitar de CUDA, ONNX ou
    PortAudio e SABER qual foi.

    O ficheiro fica aberto durante toda a vida do processo, de propósito: no
    instante do crash já não se pode abrir nada.
    """
    import faulthandler

    try:
        LOG_CRASH.parent.mkdir(parents=True, exist_ok=True)
        fh = open(LOG_CRASH, "a", encoding="utf-8")
        fh.write(f"\n=== processo {__import__('os').getpid()} iniciado "
                 f"{datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
        fh.flush()
        faulthandler.enable(file=fh, all_threads=True)
        globals()["_fh_crash"] = fh          # mantém vivo
    except Exception as exc:
        registrar(f"faulthandler indisponível: {exc}")


def _morrer_com_o_pai(pai: int) -> None:
    """O filho sai se o vigilante morrer.

    Sem isto, parar a tarefa agendada matava o vigilante e deixava o servidor
    órfão, a segurar a porta — e o próximo arranque encontrava a porta ocupada
    e desistia, achando que já havia um JARVIS a correr.
    """
    import os
    import threading

    # O pid vem por argumento, e não de os.getppid(): com o ambiente virtual,
    # o pythonw passa por um LANÇADOR intermédio que vive tanto quanto o
    # filho. O getppid() apontaria para ele, e a morte do vigilante nunca
    # seria notada.
    if not pai:
        return

    def vigia():
        import psutil

        while True:
            time.sleep(5)
            if not psutil.pid_exists(pai):
                os._exit(0)

    threading.Thread(target=vigia, daemon=True, name="morrer-com-o-pai").start()


def main() -> int:
    redirecionar_saida_para_log()   # PRIMEIRA COISA: antes de qualquer import pesado

    p = argparse.ArgumentParser(description="Inicia o JARVIS no boot do Windows.")
    p.add_argument("--porta", type=int, default=PORTA_PADRAO)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--espera-ollama", type=int, default=ESPERA_OLLAMA_S)
    p.add_argument("--abrir-painel", action="store_true",
                   help="Abre o painel no navegador após subir.")
    p.add_argument("--diagnostico", action="store_true",
                   help="Só verifica o ambiente e sai, sem iniciar nada.")
    p.add_argument("--filho", action="store_true",
                   help="(interno) roda o servidor; quem o chama é o vigilante.")
    p.add_argument("--pai", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument("--sem-vigilante", action="store_true",
                   help="Roda o servidor direto, sem reinício automático.")
    args = p.parse_args()

    if not args.filho and not args.diagnostico and not args.sem_vigilante:
        return vigiar(args)
    if args.filho:
        _morrer_com_o_pai(args.pai)
        _registar_crashes_nativos()

    sys.path.insert(0, str(RAIZ))
    from core.config import load_config

    cfg = load_config()

    if args.diagnostico:
        return diagnostico(args.porta, cfg.llm.host)

    registrar("=" * 62)
    registrar("iniciando JARVIS pela inicialização do Windows")

    if porta_ocupada(args.porta):
        registrar(f"porta {args.porta} já está em uso — provavelmente o JARVIS já "
                  f"está rodando. Nada a fazer (duas instâncias brigariam pelo "
                  f"microfone).")
        return 0

    esperar_ollama(cfg.llm.host, args.espera_ollama)

    if args.abrir_painel:
        import threading
        import webbrowser

        def abrir_depois():
            # Espera o servidor aceitar conexões antes de abrir o navegador,
            # senão o usuário vê uma página de erro.
            for _ in range(40):
                if porta_ocupada(args.porta):
                    webbrowser.open(f"http://{args.host}:{args.porta}", new=2)
                    return
                time.sleep(0.5)

        threading.Thread(target=abrir_depois, daemon=True).start()

    try:
        import uvicorn

        from interfaces.app import construir, definir_servidor

        aplicacao = construir(cfg)
        # log_config=None desliga a configuração de logging do uvicorn. Já
        # temos o nosso arquivo de log, e é justamente essa configuração que
        # quebra quando não há console (ver redirecionar_saida_para_log).
        servidor = uvicorn.Server(
            uvicorn.Config(aplicacao, host=args.host, port=args.porta,
                           log_level="warning", log_config=None)
        )
        definir_servidor(servidor)
        registrar(f"servidor subindo em http://{args.host}:{args.porta}")
        servidor.run()
        registrar("servidor encerrado normalmente")
        return 0
    except Exception as exc:
        import traceback

        registrar(f"ERRO FATAL: {type(exc).__name__}: {exc}")
        registrar(traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
