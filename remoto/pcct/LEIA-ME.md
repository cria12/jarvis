# pcct.example.com — controlo remoto do PC pelo telemóvel

```
telemóvel ──https/wss──► Cloudflare ──túnel──► cloudflared (no PC) ──► 127.0.0.1:8766 server.py
                                                                          ├─ GET /     index.html
                                                                          └─ WS  /ws   imagem (JPEG) ⇄ rato/teclado (JSON)
```

| Ficheiro | O que é |
|---|---|
| `index.html` | A página (um só ficheiro). O `server.py` serve-a em `/`; também pode ser alojada à parte. |
| `server.py` | Captura (mss), JPEG (Pillow), rato e teclado por XTest (`adapters/x11.py`). |
| `requirements.txt` | `websockets`, `mss`, `pillow` (já estão no `.venv` do JARVIS). |
| `iniciar-pcct.sh` | Arranque com reinício automático, para o autostart do XFCE. |

## 1. Correr no PC

```bash
cd ~/Downloads/JARVIS
.venv/bin/pip install -r remoto/pcct/requirements.txt
.venv/bin/python remoto/pcct/server.py
```

No primeiro arranque é criado `data/pcct_token.txt` (permissões 600). Esse é o
token que se escreve no telemóvel. Para outro token: `PCCT_TOKEN=... python server.py`.

Teste na rede de casa: `PCCT_HOST=0.0.0.0` e abrir `http://IP-DO-PC:8766` no
telemóvel. Só faça isto numa rede de confiança: sem o túnel, o tráfego não é cifrado.

Variáveis: `PCCT_HOST` (127.0.0.1), `PCCT_PORT` (8766), `PCCT_TOKEN`,
`PCCT_ORIGINS` (origens que podem abrir o WebSocket, separadas por vírgulas;
a página servida pelo próprio servidor passa sempre).

### Arrancar com a sessão (sem systemd: esta máquina é LFS)

```bash
cat > ~/.config/autostart/pcct.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=pcct (controlo remoto)
Exec=/home/utilizador/Downloads/JARVIS/remoto/pcct/iniciar-pcct.sh
X-GNOME-Autostart-enabled=true
EOF
```
O registo fica em `~/.local/state/jarvis/pcct.log`.

## 2. Expor por Cloudflare Tunnel (`cloudflared`)

O túnel é uma ligação de SAÍDA do PC: não se abre nenhuma porta no router.

```bash
# 1) instalar (binário único; o LFS não tem pacotes)
curl -L -o ~/.local/bin/cloudflared \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x ~/.local/bin/cloudflared

# 2) entrar na conta Cloudflare onde está o domínio example.com (abre o navegador)
cloudflared tunnel login

# 3) criar o túnel e o DNS
cloudflared tunnel create pcct
cloudflared tunnel route dns pcct pcct.example.com
```

`~/.cloudflared/config.yml`:
```yaml
tunnel: pcct
credentials-file: /home/utilizador/.cloudflared/<ID-DO-TUNEL>.json
ingress:
  - hostname: pcct.example.com
    service: http://127.0.0.1:8766
  - service: http_status:404
```

```bash
cloudflared tunnel run pcct
```
Para arrancar com a sessão: outro `.desktop` em `~/.config/autostart/` com
`Exec=/home/utilizador/.local/bin/cloudflared tunnel run pcct`.

O WebSocket passa pelo túnel sem configuração extra. No telemóvel:
`https://pcct.example.com` → o endereço já vem preenchido
(`wss://pcct.example.com/ws`) → token → **Ligar**.

Atalho sem escrever o token: `https://pcct.example.com/#t=TOKEN`. O `#…`
nunca sai do telemóvel (não vai ao servidor nem aos registos) e a página
apaga-o do endereço logo a seguir.

### Recomendado: Cloudflare Access à frente

Quem tiver o token controla o PC inteiro. Para uma segunda barreira:
Cloudflare Zero Trust → Access → Applications → Self-hosted →
`pcct.example.com` → política "Emails: o seu email" (código por email).
A página e o WebSocket passam a exigir esse login antes de chegar ao PC.

### Alojar o `index.html` noutro sítio

Também funciona estático (outro servidor, CDN). Nesse caso o túnel aponta
para outro nome (ex.: `pcct-ws.example.com`). Escreva esse endereço
`wss://…/ws` na página e junte a origem da página a `PCCT_ORIGINS`.

## 3. Gestos

| Gesto | Ação |
|---|---|
| 1 dedo a arrastar | move o cursor (trackpad: relativo, com aceleração; direto: o cursor vai ao dedo) |
| toque | clique esquerdo |
| segurar ~0,5 s | clique direito (vibra) |
| toque duplo | duplo clique |
| toque duplo e arrastar | segura o botão esquerdo (mover janelas, selecionar texto) |
| 2 dedos a deslizar | scroll vertical e horizontal |
| toque com 2 dedos | clique direito |
| 🔍 | lupa 2× / 3× centrada no cursor (precisão para ✕ ▢ – das janelas) |
| ✋ | segura o botão esquerdo até ao próximo toque |
| ⌨ | teclado do telemóvel: letra a letra, acentos, ⌫, Enter, ditado |

A barra de cima tem Ctrl, Alt e ⇧ fixos (valem para a tecla seguinte),
Ctrl+C/V/Z/A/S, Super, Alt+Tab, Esc, Tab, setas, Enter, ⌫, Del e Alt+F4.

## 4. Latência (medida a 25/11/2026 neste PC, 1920×1080)

- Captura + JPEG: 8 ms a 1920 px q60 (188 KB), 17 ms a 1280 px q60 (86 KB).
- Localhost: 29 fps, ida e volta de 1 ms.
- Pelo túnel: some a ida e volta à Cloudflare (tipicamente 20–60 ms em PT/BR).
  O controlo de fluxo (no máximo 2 imagens sem "ack") impede que o atraso se
  acumule numa rede lenta: em vez disso, os fps baixam.
- Dados móveis: 1280 px q60 com o ecrã a mudar sempre (vídeo) gasta ~20 Mbps.
  Com o ecrã parado não sai nenhuma imagem (frames iguais não são enviados).
  Em 4G, ⚙ → 1024 px, qualidade 45, 15 fps.

## 5. Limites conhecidos

- Só X11 (o XTest não existe em Wayland).
- O cursor é desenhado pela página (o mss não captura o cursor do X).
- iPhone: o Safari não deixa pôr uma página em ecrã inteiro. Use
  Partilhar → "Adicionar ao ecrã principal", que abre sem barras.
- WebRTC ficou de fora: precisaria do aiortc + codecs compilados (sem apt no LFS)
  e de um servidor TURN para passar o túnel. O JPEG por WebSocket chega abaixo
  dos 100 ms na rede de casa e pelo túnel com boa rede.

## Instalado neste PC (26/11/2026)

- `cloudflared` 2026.11.2 em `~/.local/bin`; túnel `pcct`
  (id `<id-do-tunel>`), CNAME `pcct.example.com`.
- Arranque: `~/.config/autostart/pcct.desktop` (servidor) e
  `pcct-tunel.desktop` → `remoto/pcct/iniciar-tunel.sh` (registo em
  `~/.local/state/jarvis/pcct-tunel.log`).
- Medido pelo link público: página 0,1 s, ~16 fps a 1280 px (≈87 KB/quadro).

## Ações e app (26/11/2026)

- Botão ⚡ **Ações**: música e volume, copiar a área de transferência do PC,
  escrever no PC um texto colado no telemóvel, perguntar ao JARVIS do PC
  (`/api/falar` com `falar:false`), Print e bloquear o ecrã (`xflock4`).
- **Qualidade automática** (Definições): mede o tempo até ao `ack` de cada
  imagem; acima de 280 ms desce a qualidade (até 30) e depois a largura; abaixo
  de 110 ms volta ao que foi escolhido. O telemóvel recebe `{"type":"auto"}`.
- **Instalar como app**: `manifest.webmanifest` + ícones (`icon.svg`,
  `icon-192.png`, `icon-512.png`), servidos pelo próprio `server.py`.
- Mensagens novas (telemóvel → PC): `clip_get`, `media` (`action`: `vol_up`,
  `vol_down`, `mute`, `alternar`, `seguinte`, `anterior`), `jarvis` (`text`),
  `lock`; respostas `clip`, `media`, `jarvis`, `lock` ou `erro` com `para`.

## Mais fps (26/11/2026)

- **Só segue o que mudou.** Cada mensagem binária leva remendos JPEG das zonas
  do ecrã que mudaram (formato no topo da secção "captura" de `server.py`); a
  página pinta-os por cima da imagem anterior. Escrever ou mexer numa janela
  manda 1–5 KB por imagem em vez de 80–200 KB.
- **Compressão rápida.** `simplejpeg` (libjpeg-turbo) lê o BGRX do X11 sem
  conversões, e os remendos grandes partem-se em faixas comprimidas em
  paralelo. Ecrã inteiro a 1920: 2,9 ms (antes ~28 ms); a 1280: ~10 ms.
- **Janela de envio adaptativa.** Até 16 imagens a caminho enquanto a latência
  fica perto da mínima; encolhe quando começam a fazer fila.
- **Nitidez ao parar.** 0,35 s depois de o ecrã parar, a zona que mexeu volta
  a ir com qualidade alta (o texto fica legível mesmo com a qualidade baixa).
- **Padrões novos:** 1920 px, até 120 fps (Definições → FPS máx.).
- **O teto é o monitor.** O ecrã só produz tantas imagens novas por segundo
  quantos Hz o monitor tem (agora 60 Hz; o compositor do Xfce sincroniza com
  ele). Medido com uma animação: 60 fps no PC e 57 fps pelo túnel (antes 16).
  Com o monitor a 100 Hz (o máximo dele, em 1920×1080) o pcct manda até 100.
- **Monitor a 100 Hz (26/11/2026):** `~/.config/autostart/monitor-100hz.desktop`
  põe o HDMI-0 a 100 Hz em cada sessão (apagá-lo volta aos 60 Hz). Medido:
  100 fps no PC e 88–97 fps pelo túnel, com até 16 imagens a caminho.
