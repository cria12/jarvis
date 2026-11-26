#!/bin/sh
# pc_sync_agent com reinício automático. Esta máquina (LFS) não tem systemd:
# o arranque é pelo autostart do XFCE (~/.config/autostart/pc-sync-agent.desktop).
# O próprio agente já volta a ligar sozinho quando a VPS cai; este laço só
# cobre o processo morrer.
cd "$(dirname "$0")/../.." || exit 1
LOG="${XDG_STATE_HOME:-$HOME/.local/state}/jarvis/pc_sync_agent.log"
mkdir -p "$(dirname "$LOG")"
while :; do
    # Sem token ainda (a VPS não está montada): espera em silêncio, sem
    # reiniciar o agente a cada 5 s só para falhar.
    if [ -z "$CONTROLE_AGENT_TOKEN" ] && [ ! -s data/controle_agente.json ]; then
        sleep 60
        continue
    fi
    .venv/bin/python -W ignore remoto/controle/pc_sync_agent.py >>"$LOG" 2>&1
    echo "$(date '+%F %T') agente saiu ($?); reinicio em 5 s" >>"$LOG"
    sleep 5
done
