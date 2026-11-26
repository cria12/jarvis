# controle.example.com: áudios do WhatsApp entre a VPS e o PC

```
WhatsApp ─► Evolution ──webhook──► vps_router.py (VPS, 127.0.0.1:8780)
                                     │  PC online (heartbeat < 5 s)?
                         sim ◄───────┴───────► não
     AUDIO_EVENT ──wss──► pc_sync_agent (PC)      Whisper CPU/API + JARVIS da VPS/Ollama
     Whisper GPU + JARVIS local ── REPLY ─►       resposta ─► WhatsApp
     a VPS entrega no WhatsApp                    Redis: pending_sync (synced:false)
                                     PC arranca ─► PC_ONLINE ─► SYNC_CACHE_BATCH ─► SYNC_ACK ─► apaga
```

Ficheiros: `vps_router.py`, `pc_sync_agent.py`, `ESQUEMAS.md` (payloads),
`deploy/` (systemd e variáveis), `requirements-vps.txt`, `requirements-pc.txt`.

## O que já existe e como convive

O JARVIS da VPS (Easypanel, projeto `jarvis`) já recebe o webhook da Evolution
em `/api/whatsapp/<segredo>` e, com a ponte do PC ligada, passa o TEXTO ao PC.
A transcrição, porém, é sempre no CPU da VPS. Este roteador passa a ser a porta
de entrada dos áudios: o PC transcreve na GPU, e o que a VPS responde sozinha
fica guardado para o PC.

**Só um dos dois pode receber o webhook do mesmo número**: senão o dono recebe
duas respostas. Ao ativar o roteador, troque o webhook da instância na Evolution
para o endereço dele (passo 4). Para voltar atrás, reponha o antigo.

## 1. VPS: código e dependências

```bash
sudo useradd -r -m -d /opt/jarvis-controle jarvis
sudo -u jarvis -H bash -c '
  cd /opt/jarvis-controle
  python3 -m venv .venv
  # do repositório: o roteador, a lógica do canal e as dependências
  cp /caminho/do/repo/remoto/controle/vps_router.py .
  cp /caminho/do/repo/core/canal_whatsapp.py .
  cp /caminho/do/repo/remoto/controle/requirements-vps.txt .
  .venv/bin/pip install -r requirements-vps.txt
  mkdir -p modelos'
```

## 2. VPS: variáveis

```bash
sudo cp deploy/jarvis-controle.env.exemplo /etc/jarvis-controle.env
sudo chmod 600 /etc/jarvis-controle.env
openssl rand -hex 24     # ROUTER_WEBHOOK_SECRET
openssl rand -hex 24     # ROUTER_AGENT_TOKEN (vai também para o PC)
sudo nano /etc/jarvis-controle.env
```

| Variável | Para quê | Padrão |
|---|---|---|
| `ROUTER_WEBHOOK_SECRET` | parte secreta do URL do webhook | obrigatória |
| `ROUTER_AGENT_TOKEN` | token do PC (Bearer) e do `/estado` | obrigatória |
| `REDIS_URL` | Redis; `memory://` só para testes | `redis://127.0.0.1:6379/0` |
| `ROUTER_CACHE_TTL_S` | quanto tempo um registo espera pelo PC | 30 dias |
| `ROUTER_HEARTBEAT_S` | PC conta como ligado se falou há menos de | 5 s |
| `ROUTER_PC_TIMEOUT_S` | espera pela resposta do PC antes de a VPS assumir | 45 s |
| `ROUTER_SYNC_LOTE` / `ROUTER_SYNC_AUDIO` | registos por lote / mandar o áudio ao PC | 20 / 1 |
| `WHATSAPP_DONO` (+ `WHATSAPP_DONO_LID`) | só este número é atendido | o do JARVIS |
| `EVOLUTION_URL` | Evolution (rede interna do Easypanel) | `http://exemplo_evolution:8080` |
| `JARVIS_VPS_URL` + `JARVIS_VPS_TOKEN` | cérebro de recurso: o JARVIS da VPS | — |
| `OLLAMA_URL` + `OLLAMA_MODEL` | se o JARVIS da VPS faltar | `qwen3:1.7b` |
| `STT_API_URL` + `STT_API_KEY` (+ `STT_API_MODELO`) | transcrição por API (OpenAI ou compatível) | Whisper `small` no CPU |
| `ROUTER_TZ` | hora dada ao modelo de recurso | `Europe/Lisbon` |

**Redis:** o projeto `exemplo` do Easypanel já tem um. Use outra base para não
misturar: `REDIS_URL=redis://default:<senha>@exemplo_redis:6379/2`. Sem Easypanel:
`sudo apt install redis-server`.

## 3. VPS: serviço

```bash
sudo cp deploy/vps-router.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vps-router
journalctl -u vps-router -f
curl -s http://127.0.0.1:8780/saude                      # {"ok":true}
```

**No Easypanel** (em vez do systemd): serviço "App" no projeto `exemplo`, imagem
`python:3.12-slim`, comando
`pip install -r requirements-vps.txt && uvicorn vps_router:app --host 0.0.0.0 --port 8780 --proxy-headers`,
variáveis do passo 2 e domínio `controle.example.com` → porta 8780 com os
caminhos `/webhook/whatsapp` e `/ws/agent` (Domains → Path).

## 4. Proxy: só dois caminhos para o roteador

O painel que já responde em `controle.example.com` continua onde está; só
estes caminhos vão para o roteador.

**Caddy** (`/etc/caddy/Caddyfile`):
```caddy
controle.example.com {
    @router path /webhook/whatsapp/* /ws/agent /router/estado
    handle @router {
        uri replace /router/estado /estado
        reverse_proxy 127.0.0.1:8780        # o Caddy passa WebSocket sozinho
    }
    handle {
        reverse_proxy 127.0.0.1:3000        # o painel que já existe (ajuste a porta)
    }
}
```

**Nginx** (`/etc/nginx/sites-available/controle.example.com`, dentro do `server { listen 443 ssl; … }`):
```nginx
location /webhook/whatsapp/ {
    proxy_pass http://127.0.0.1:8780;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 20m;            # áudios em base64
}
location = /ws/agent {
    proxy_pass http://127.0.0.1:8780;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_read_timeout 3600s;            # a ligação do PC fica aberta horas
    proxy_send_timeout 3600s;
}
location = /router/estado {
    proxy_pass http://127.0.0.1:8780/estado;
}
```
`sudo nginx -t && sudo systemctl reload nginx`

**Webhook na Evolution** (Manager → instância → Webhook, ou API `POST /webhook/set/<instancia>`):
- URL: `https://controle.example.com/webhook/whatsapp/<ROUTER_WEBHOOK_SECRET>`
  (dentro do Easypanel também serve `http://<serviço>:8780/webhook/whatsapp/<segredo>`)
- Eventos: `MESSAGES_UPSERT`
- **Webhook Base64: ligado** (o áudio vem no próprio webhook; sem isso o
  roteador pede-o à Evolution com `getBase64FromMediaMessage`, um pedido a mais).

## 5. PC (este Linux)

```bash
cd ~/Downloads/JARVIS
cat > data/controle_agente.json <<'EOF'
{"url": "wss://controle.example.com/ws/agent", "token": "<ROUTER_AGENT_TOKEN>"}
EOF
chmod 600 data/controle_agente.json
.venv/bin/python remoto/controle/pc_sync_agent.py      # teste em primeiro plano
```
Deve aparecer `ligado à VPS` e, se havia fila, `sincronizados N`.

Arranque com a sessão. Esta máquina é LFS, sem systemd, por isso usa o
autostart do XFCE, como o JARVIS:
```bash
cat > ~/.config/autostart/pc-sync-agent.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=JARVIS pc_sync_agent
Exec=/home/utilizador/Downloads/JARVIS/remoto/controle/iniciar-agente.sh
X-GNOME-Autostart-enabled=true
EOF
```
Registo em `~/.local/state/jarvis/pc_sync_agent.log`. Num PC com systemd:
`deploy/pc-sync-agent.service` em `~/.config/systemd/user/` e
`systemctl --user enable --now pc-sync-agent`.

Variáveis do agente (alternativa ao JSON): `CONTROLE_WS_URL`,
`CONTROLE_AGENT_TOKEN`, `JARVIS_LOCAL_URL` (`http://127.0.0.1:8765`),
`WHISPER_MODELO` (`small`), `WHISPER_OCIOSO_S` (300), `JARVIS_DB`.

## 6. Verificar

```bash
curl -s -H "Authorization: Bearer <ROUTER_AGENT_TOKEN>" https://controle.example.com/router/estado
# {"ok":true,"pc_online":true,"heartbeat_ha_s":0.4,"pendentes":0,"ultimo":{"caminho":"pc",…}}
```
1. PC ligado: mande um áudio. Em `/router/estado`, `"caminho":"pc"`; no registo do agente, `respondido … (stt …)`.
2. Feche o agente (ou desligue o PC): mande outro. `"caminho":"vps"`, `"pendentes":1`.
3. Arranque o agente: `sincronizados 1 de 1` e `"pendentes":0`. Diga ao JARVIS
   "o que eu te perguntei no WhatsApp?": a conversa está no contexto.

## Medido a 25/11/2026 (neste PC, roteador local com `REDIS_URL=memory://`)

- Caminho PC: nota de voz OGG/Opus → Whisper `small` na RTX 5060 (float16, 60 ms
  depois de carregado; 1,6 s com a carga) → JARVIS local → REPLY. 1,8 s no total.
- Caminho VPS (simulado aqui: Whisper CPU int8 + qwen3:1.7b): 2,0 s.
- Arranque do PC: o lote pendente chega e é confirmado em < 10 ms.
- Sem Evolution: a resposta fica no cache com `delivered: false` e o erro vai ao registo.

## Segurança

- O segredo do webhook está no caminho do URL: quem não o sabe recebe 404.
- O PC só entra com o `ROUTER_AGENT_TOKEN` (comparação em tempo constante).
- Só o número do dono é atendido (`core/canal_whatsapp.e_do_dono`); grupos,
  estados e as respostas do próprio JARVIS (marca 🤖) são ignorados.
- A chave da instância Evolution nunca sai da VPS. Ao PC chega só o áudio.
- Senhas do painel não entram em nenhum ficheiro deste diretório.

## Instalado a 26/11/2026 (Easypanel)

- Serviço `exemplo/router`, fonte **Dockerfile** = `deploy/Dockerfile.easypanel`
  (gerado por `deploy/gerar_dockerfile.py`, com o código embutido; voltar a
  gerar e colar na aba Fonte sempre que `vps_router.py` mudar).
- Volume `modelos` em `/modelos` (o Whisper `small` descarrega-se no 1.º áudio).
- Domínio `controle.example.com` só nos caminhos `/webhook/whatsapp`,
  `/ws/agent` e `/router/estado` → porta 8780; `/` continua no painel `controle`.
- Variáveis sem segredo já postas: `EVOLUTION_URL`, `JARVIS_VPS_URL=http://jarvis_jarvis:8765`,
  `OLLAMA_URL=http://jarvis_ollama:11434`, `OLLAMA_MODEL`, `ROUTER_STT_MODELO`, `ROUTER_TZ`.
- Os segredos (`ROUTER_WEBHOOK_SECRET`, `ROUTER_AGENT_TOKEN`, `JARVIS_VPS_TOKEN`,
  `REDIS_URL`) ficam em `data/controle_router.env` no PC e colam-se à mão na aba
  Ambiente. O URL do webhook para a Evolution está em `data/controle_evolution_webhook.txt`.
- O webhook da Evolution é por instância (o global está desligado).
