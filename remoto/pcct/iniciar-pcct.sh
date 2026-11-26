#!/bin/sh
# Arranque do controlo remoto (pcct) na sessão gráfica, com reinício se cair.
# Esta máquina (LFS) não tem systemd: o arranque é pelo autostart do XFCE,
# como o do JARVIS (~/.config/autostart/pcct.desktop aponta para aqui).
cd "$(dirname "$0")/../.." || exit 1
LOG="${XDG_STATE_HOME:-$HOME/.local/state}/jarvis/pcct.log"
mkdir -p "$(dirname "$LOG")"
export DISPLAY="${DISPLAY:-:0}"
while :; do
    .venv/bin/python -W ignore remoto/pcct/server.py >>"$LOG" 2>&1
    echo "$(date '+%F %T') pcct saiu ($?); reinicio em 3 s" >>"$LOG"
    sleep 3
done
