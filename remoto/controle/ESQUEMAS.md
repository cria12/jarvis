# Payloads JSON: VPS ⇄ PC (`wss://controle.example.com/ws/agent`)

Todas as mensagens são JSON em texto, com `"type"`. Campos desconhecidos são
ignorados dos dois lados (versões diferentes convivem). `v` = versão do esquema (1).
Tempos (`ts`, `timestamp`) em segundos Unix (float).

## Autenticação

O PC abre o WebSocket com o cabeçalho `Authorization: Bearer <ROUTER_AGENT_TOKEN>`.
Token errado: a VPS fecha com o código **4401**. Uma segunda ligação do PC
substitui a primeira (a antiga é fechada com **4000**).

## PC → VPS

### PC_ONLINE (primeira mensagem de cada ligação)
```json
{"type": "PC_ONLINE", "v": 1, "agent": "pc_sync_agent", "version": "1.0",
 "host": "exemplopelagestao", "gpu": "RTX 5060", "ts": 1764108000.0}
```
A VPS responde com o lote da fila (`SYNC_CACHE_BATCH`) ou, se estiver vazia, logo com `SYNC_DONE`.

### HEARTBEAT (a cada 2 s)
```json
{"type": "HEARTBEAT", "ts": 1764108002.0}
```
O PC conta como **ligado** se a última mensagem dele (qualquer uma) tem menos de
`ROUTER_HEARTBEAT_S` (5 s). Resposta: `{"type": "HEARTBEAT_ACK", "ts": 1764108002.0, "server_ts": 1764108002.04}`.

### REPLY (resposta a um AUDIO_EVENT / TEXT_EVENT)
```json
{"type": "REPLY", "v": 1, "id": "3EB0A1B2C3D4", "ok": true,
 "transcript": "Jarvis, que horas são?", "reply": "São 22:01.",
 "stt_ms": 60, "total_ms": 410}
```
Falha (a VPS assume, como se o PC estivesse desligado):
```json
{"type": "REPLY", "v": 1, "id": "3EB0A1B2C3D4", "ok": false, "error": "URLError: o JARVIS não responde"}
```
Sem REPLY em `ROUTER_PC_TIMEOUT_S` (45 s): a VPS assume também.

### SYNC_ACK (depois de gravar um lote)
```json
{"type": "SYNC_ACK", "v": 1, "batch_id": "9f1c…", "ids": ["3EB0A1B2C3D4", "3EB0FFEE0011"]}
```
Só os `ids` listados saem da fila. Os que já estavam gravados também vão na
lista: confirmam que a VPS os pode apagar.

### PC_OFFLINE (opcional, despedida)
```json
{"type": "PC_OFFLINE", "reason": "desligar"}
```

## VPS → PC

### AUDIO_EVENT
```json
{"type": "AUDIO_EVENT", "v": 1, "id": "3EB0A1B2C3D4", "chat_id": "351912345678",
 "timestamp": 1764108010.5, "mime": "audio/ogg; codecs=opus",
 "audio_b64": "T2dnUwACAAAAAAAAAAB…", "text": null}
```
`id` = id da mensagem no WhatsApp (key.id): é também a chave de deduplicação.

### TEXT_EVENT (mensagem escrita, mesmo caminho)
```json
{"type": "TEXT_EVENT", "v": 1, "id": "3EB0…", "chat_id": "351912345678",
 "timestamp": 1764108010.5, "mime": null, "audio_b64": null, "text": "liga a luz da sala"}
```

### SYNC_CACHE_BATCH (até `ROUTER_SYNC_LOTE` = 20 registos por lote)
```json
{"type": "SYNC_CACHE_BATCH", "v": 1, "batch_id": "9f1c…", "remaining": 3,
 "items": [
   {"id": "3EB0A1B2C3D4", "chat_id": "351912345678", "kind": "audio",
    "audio_payload": "T2dnUwACAAAA…", "mime": "audio/ogg; codecs=opus",
    "transcript": "Jarvis, que horas são?", "ai_response": "São 03:12.",
    "timestamp": 1764126720.0, "answered_by": "vps", "delivered": true, "synced": false}
 ]}
```
`audio_payload` é `null` com `ROUTER_SYNC_AUDIO=0` ou numa mensagem de texto.
`delivered: false` = a VPS gerou a resposta mas a Evolution não a aceitou.
A VPS espera pelo `SYNC_ACK` (60 s) antes do lote seguinte.

### SYNC_DONE
```json
{"type": "SYNC_DONE", "v": 1, "synced": 4, "remaining": 0}
```

## Redis (VPS)

| Chave | Tipo | Conteúdo | TTL |
|---|---|---|---|
| `jarvis:pending_sync` | ZSET | id → timestamp (a fila, por ordem) | — (os mortos limpam-se na leitura) |
| `jarvis:sync:rec:<id>` | STRING | o registo JSON do lote acima | `ROUTER_CACHE_TTL_S` (30 dias) |
| `jarvis:ctx:<chat_id>` | LIST | últimos 12 turnos `{"papel", "texto"}` (contexto do fallback) | 30 dias |
| `jarvis:visto:<msg_id>` | STRING | deduplicação dos reenvios da Evolution | 1 h |

O prefixo `jarvis:` muda com `REDIS_PREFIX`.

## SQLite (PC, `data/jarvis.db`)

- `turns`: duas linhas por registo, na sessão `voz` (a do assistente de voz),
  com a hora original. `user`: `"[WhatsApp 25/11 03:12, PC desligado] <transcrição>"`,
  `assistant`: a resposta. É daqui que o JARVIS tira o contexto da conversa,
  e a pesquisa no histórico (`turnos_idx`) indexa-as sozinha.
- `whatsapp_sync`: `id` (PK), `chat_id`, `kind`, `transcript`, `ai_response`,
  `answered_by`, `timestamp`, `audio_path`, `synced_at`. Impede gravar duas vezes.
- Os áudios ficam em `data/whatsapp_audio/AAAAMMDD-HHMMSS-<id>.ogg`.
