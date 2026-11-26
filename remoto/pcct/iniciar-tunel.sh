#!/bin/sh
# Túnel Cloudflare do pcct (pcct.example.com -> 127.0.0.1:8766), com
# reinício se cair. Config em ~/.cloudflared/config.yml (ver LEIA-ME.md).
LOG="${XDG_STATE_HOME:-$HOME/.local/state}/jarvis/pcct-tunel.log"
mkdir -p "$(dirname "$LOG")"
CF="${CLOUDFLARED:-$HOME/.local/bin/cloudflared}"
while :; do
    "$CF" tunnel --no-autoupdate run pcct >>"$LOG" 2>&1
    echo "$(date '+%F %T') túnel saiu ($?); reinicio em 5 s" >>"$LOG"
    sleep 5
done
