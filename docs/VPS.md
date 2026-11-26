# JARVIS na VPS (Hostinger + Easypanel)

Objetivo: o JARVIS **nunca desliga**, responde à **Siri** e **controla a TV**,
mesmo com o PC desligado.

## 1. Como fica

```
iPhone (Siri) ──Tailscale──► VPS Hostinger (sempre ligada)
                               ├─ JARVIS (modo servidor, sem áudio)
                               └─ Ollama (modelo no CPU)
                                     │
                              Tailscale (rota para casa)
                                     ▼
                         aparelho de casa sempre ligado ──► TV Philips (192.168.1.228)

PC (quando ligado): voz no microfone, ditado, abrir programas, procurar
arquivos, ler o ecrã, WhatsApp — continua tudo como hoje.
```

Nada fica aberto à internet: a VPS só é alcançável pela sua rede Tailscale,
como o PC hoje. O token continua obrigatório.

## 2. O que funciona onde

| Função | PC ligado | Só a VPS (PC desligado) |
|---|---|---|
| Siri: conversa, hora, perguntas | sim | sim, com modelo mais lento (ver 3) |
| Siri: controlar a TV | sim | **só se houver um aparelho de casa sempre ligado** (ver 4) |
| Ligar a TV desligada | não (Wi-Fi da TV não acorda) | não |
| Voz pelo microfone, ditado | sim | não — a VPS não tem microfone |
| Abrir programas, janelas, ler ecrã | sim | não — são do PC |
| Procurar arquivos do PC | sim | não — os arquivos estão no PC |
| Mensagens pelo WhatsApp | sim | não — usa o WhatsApp do PC |
| Lembretes / agenda | sim | sim, mas só pela Siri (a VPS não fala) |

## 3. O modelo de linguagem na VPS

A VPS da Hostinger não tem placa gráfica, e o modelo corre no processador.
O JARVIS em modo servidor gasta **~4 GB de RAM** sozinho (pesquisa nos
documentos e o reordenador de resultados), e o modelo gasta o resto.

| Plano Hostinger (confirme no painel) | RAM | Modelo recomendado | Velocidade esperada* |
|---|---|---|---|
| KVM 1 — 1 vCPU | 4 GB | nenhum: não cabe; usar o do PC | — |
| KVM 2 — 2 vCPU | 8 GB | `qwen3:1.7b` | respostas curtas, ~3–6 s |
| KVM 4 — 4 vCPU | 16 GB | `qwen3:4b` | ~4–8 s |
| KVM 8 — 8 vCPU | 32 GB | `qwen3:8b` (o do PC) | ~6–12 s |

\* Estimativas, não medições: medir na VPS no passo 8. A Siri desiste por volta dos 8–10 s;
o JARVIS já corta a resposta a tempo (`limite_s: 8`), mas uma resposta cortada
é pior do que uma curta.

**Recomendação — o melhor dos dois:** o JARVIS da VPS usa o modelo do PC
(placa gráfica, rápido) sempre que o PC estiver ligado, e o modelo da VPS
quando não estiver. É uma alteração pequena no código (troca automática de
servidor de modelo) que posso fazer a seguir. Para isso o Ollama do PC tem de
aceitar ligações vindas **só** da rede Tailscale (passo 2b).

## 4. A TV com o PC desligado

A VPS está na internet, a TV está na sua casa. O Tailscale liga as duas, mas
precisa de **um aparelho em casa sempre ligado** a servir de ponte ("subnet
router"). Opções:

- **O próprio PC ligado 24 h** — sem custo, mas então a VPS serve só de reserva.
- **Um Raspberry Pi ou mini-PC** (~40–80 €, gasta ~3 W) — recomendado.
- Sem ponte: a Siri responde, mas "desliga a TV" só funciona com o PC ligado.

## 5. Passo a passo

### Passo 1 — Tailscale na VPS
No terminal da VPS (painel Hostinger > VPS > Terminal, ou SSH):
```
curl -fsSL https://tailscale.com/install.sh | sh
tailscale up --accept-routes
tailscale ip -4          # anote este IP (100.x.y.z)
```
No painel do Tailscale (login.tailscale.com): na VPS e no aparelho de casa,
**Disable key expiry** — senão a ligação cai ao fim de ~180 dias.

### Passo 2 — A rota para a TV
2a. No aparelho-ponte de casa (PC ou Raspberry), como administrador:
```
tailscale set --advertise-routes=192.168.1.0/24
```
No painel do Tailscale: a máquina > Edit route settings > aprovar
`192.168.1.0/24`. Teste na VPS:
```
curl -k -m 5 https://192.168.1.228:1926/6/system
```
(com a TV ligada deve responder; desligada, falha — é normal.)

2b. *(Só para a recomendação do passo 3)* no PC, o Ollama tem de ouvir no IP
do Tailscale. Variável de ambiente do Windows `OLLAMA_HOST=100.93.168.60`
e reiniciar o Ollama. **Nunca** `0.0.0.0` sem firewall: abriria o modelo
à rede de casa inteira.

### Passo 3 — O código no Easypanel
1. Pôr o projeto num repositório **privado** do GitHub (a pasta `data/` e os
   `.vcf` já estão fora do git — confirme com `git status` antes).
2. Easypanel > Create Project `jarvis` > **+ Service > Compose** > fonte:
   o repositório; ficheiro `docker-compose.yml`.
3. Variáveis do serviço:
   - `TAILSCALE_IP` = o IP do passo 1 (a porta 8765 só abre nessa interface)
   - `OLLAMA_MODEL` = o modelo da tabela do ponto 3
4. Deploy. O primeiro arranque demora (descarrega os modelos de pesquisa, ~2 GB).

### Passo 4 — O modelo
Easypanel > serviço `ollama` > Console:
```
ollama pull qwen3:4b      # o da tabela do ponto 3
```

### Passo 5 — Os dados do PC
Copiar para o volume `jarvis-dados` (Easypanel > serviço jarvis > Console, ou
`scp` + `docker cp`) estes ficheiros da pasta `data/` do PC:

| Ficheiro | Porquê |
|---|---|
| `token.txt` | os atalhos da Siri continuam a funcionar sem mudar o token |
| `dispositivos.json` | a TV já pareada (sem voltar a pedir o PIN) |
| `jarvis.db` | a memória: quem você é, factos, agenda |
| `perfil.json` | o perfil ativo |
| `documents/` | os seus documentos, para indexar lá (`python jarvis.py indexar`) |

`contatos.json` só serve com WhatsApp, que a VPS não tem.

### Passo 6 — A Siri
Nos três atalhos, trocar o endereço
`desktop-1pn9j3j.tailf6a9aa.ts.net` pelo nome da VPS no Tailscale
(`tailscale status` mostra). O resto — token, `rapido`, `limite_s` — fica igual.

### Passo 7 — "Nunca desligar"
Já vem na configuração:
- `restart: always` — se o processo cair, volta sozinho;
- `HEALTHCHECK` — se ficar **travado** (não responde, ou um turno preso há
  mais de 10 min), o Easypanel (Docker Swarm) troca o contentor;
- dados em volume — sobrevivem a atualizações e reinícios.

Do seu lado: ativar os **backups automáticos** da Hostinger e o alerta de
serviço em baixo no Easypanel (Settings > Notifications).

### Passo 8 — Testes de aceitação
Pela Siri, com o PC **desligado**:
1. "que horas são" — responde em < 1 s.
2. "quem sou eu" — diz o seu nome.
3. "quem foi Albert Einstein" — medir o tempo; se passar de 8 s, trocar
   para o modelo menor da tabela.
4. Atalho "Jarvis TV" > "Está ligada?" — com a ponte do ponto 4.
5. Reiniciar a VPS no painel e repetir 1: tem de voltar sozinho.

## 6. Segurança
- Porta 8765 publicada **só** no IP do Tailscale; Ollama sem porta publicada.
- Token obrigatório em todas as rotas (igual ao PC).
- Segredos (`token.txt`, memória, TV) só no volume, nunca na imagem nem no git.
- Repositório privado.

## 6b. O que está na VPS (30/09/2026)

Easypanel `painel.example.com`, projeto **`jarvis`** (separado do `exemplo`,
que tem n8n, Evolution, Postgres e Redis — a RAM de 7,8 GB é partilhada):

| Serviço | Origem | RAM (teto) | Notas |
|---|---|---|---|
| `jarvis` | upload do `.zip` + Dockerfile | ~110 MB (1000 MB) | volume `jarvis-dados` em `/app/data` |
| `ollama` | imagem `ollama/ollama` | ~1,8 GB (2500 MB) | `qwen3:1.7b`, volume `ollama-modelos` |

Variáveis do `jarvis`: `OLLAMA_BASE_URL=http://jarvis_ollama:11434`,
`OLLAMA_MODEL=qwen3:1.7b`, `JARVIS_NUM_CTX=4096`; e no Dockerfile
`JARVIS_AUDIO=0`, `JARVIS_MENSAGENS=0`, `JARVIS_DOCUMENTOS=0`, `JARVIS_FERRAMENTAS=0`.
Opcional: `JARVIS_URL_PUBLICO` (default `https://jarvis.example.com` em modo servidor) é o endereço que a página `/c/CODIGO` e `python jarvis.py celular` dão ao Atalho da Siri, no lugar de `jarvis.local`.

**Medido na VPS:** o CPU lê texto novo a **62 tokens/s** (581 tokens em 9,4 s)
e gera a ~20 tokens/s. Com a hora no fim do prompt, só a última troca de
histórico e o prompt fixo pré-lido no arranque, **6 de 6** perguntas pela
Siri couberam nos 8 s (0,0 a 5,0 s). Medir de novo: `python scripts/medir_siri.py`
na consola do serviço.

**Ainda sem acesso de fora:** a porta 8765 não está publicada. Falta o
Tailscale na VPS (passos 1 e 2) e decidir como a Siri chega lá (passo 6).

## 7. O que já está feito (no código)
- **Modo servidor** (`JARVIS_AUDIO=0`): sem microfone, voz nem Whisper; testado
  no PC — arranca, responde e sabe quem você é.
- `Dockerfile`, `docker-compose.yml`, `requirements-servidor.txt`,
  `.dockerignore`, healthcheck.
- Mensagens pelo WhatsApp desligadas no servidor (`JARVIS_MENSAGENS=0`).

## 8. Ainda não verificado
- A imagem Docker **nunca foi construída**: o PC não tem Docker. O primeiro
  build real é no Easypanel.
- O JARVIS **não foi corrido em Linux**: falta autorizar a instalação do
  Ubuntu no WSL para o ensaio local.
- As velocidades do ponto 3 são estimativas.
