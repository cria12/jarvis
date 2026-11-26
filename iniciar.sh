#!/usr/bin/env bash
# Arranca o JARVIS (Linux e macOS): o Ollama, se não estiver no ar, e o
# assistente de voz com o painel em http://127.0.0.1:8765.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Falta instalar: corra ./instalar.sh primeiro." >&2
  exit 1
fi
if command -v ollama >/dev/null 2>&1 && ! curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  (nohup ollama serve >/dev/null 2>&1 &)
  for _ in $(seq 1 15); do
    curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
    sleep 1
  done
fi
# Linux com o Tk compilado à parte (algumas distribuições mínimas): TK_LIBRARY.
for d in "$HOME"/.local/tk-*/lib/tk8.6; do [ -d "$d" ] && export TK_LIBRARY="$d"; done
mkdir -p data
exec .venv/bin/python jarvis.py voz "$@"
