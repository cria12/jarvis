#!/bin/sh
# Teste unificado do JARVIS no Linux (ambiente, microfone, voz, RAG, tarefas).
#
#   ./testar_jarvis.sh              testa tudo com o JARVIS como estiver
#   ./testar_jarvis.sh --iniciar    garante Ollama + JARVIS no ar e depois testa
#   ./testar_jarvis.sh --mudo       não toca a frase de teste
#   ./testar_jarvis.sh --sem-mic    salta a gravação de 3 s
set -eu
cd "$(dirname "$0")"
PY=.venv/bin/python

INICIAR=0
ARGS=""
for a in "$@"; do
    case "$a" in
        --iniciar) INICIAR=1 ;;
        *) ARGS="$ARGS $a" ;;
    esac
done

"$HOME/.local/bin/iniciar-ollama-sessao" || true
i=0
until curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; do
    i=$((i + 1)); [ "$i" -ge 30 ] && { echo "Ollama não subiu"; exit 1; }
    sleep 1
done

# Pelo painel e não por pgrep: um `pgrep -f "jarvis.py voz"` também apanhava a
# própria linha de comando de quem escreveu "pkill ... jarvis.py voz; ./testar..."
# e o JARVIS nunca chegava a ser iniciado.
if [ "$INICIAR" = 1 ] && ! curl -fsS --max-time 2 -o /dev/null http://127.0.0.1:8765/api/saude 2>/dev/null; then
    echo "a iniciar o JARVIS em segundo plano (log: ~/.local/state/jarvis/voz.log)..."
    setsid ./iniciar-jarvis-linux.sh </dev/null >/dev/null 2>&1 &
    i=0
    # O painel responde antes de os modelos acabarem de carregar; o LLM é o
    # último componente a reportar, por isso esperamos por ele.
    until curl -fsS --max-time 2 http://127.0.0.1:8765/api/saude 2>/dev/null | grep -q '"llm":{"ok":true'; do
        i=$((i + 1)); [ "$i" -ge 120 ] && { echo "JARVIS não subiu em 120 s"; exit 1; }
        sleep 1
    done
fi

# shellcheck disable=SC2086
exec "$PY" scripts/testar_linux.py $ARGS
