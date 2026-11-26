# JARVIS como servidor MCP (Claude Code / Claude Desktop)

O `interfaces/mcp_jarvis.py` deixa o Claude Code e o Claude Desktop usarem os
lembretes, notas, hábitos e o foco do JARVIS, e mostrarem mensagens no painel
(por exemplo: "Testes verdes, podes rever o PR").

Fala MCP por **stdio** (JSON-RPC 2.0, uma mensagem por linha), sem
dependências novas.

## Ferramentas

| Ferramenta | O que faz | Precisa do JARVIS a correr? |
|---|---|---|
| `adicionar_lembrete(texto, quando)` | cria um lembrete (`"daqui a 20 minutos"`, `"amanhã às 9"`, `"todo dia às 8"` ou ISO `2026-10-23T15:00`) | não — escreve em `data/agenda.db`; o JARVIS lê-a a cada minuto e avisa por voz e WhatsApp |
| `listar_lembretes()` | lembretes e tarefas ativas | não |
| `adicionar_nota(texto)`, `procurar_notas(termo)`, `listar_notas(limite?)` | notas rápidas | não — memória permanente em `data/jarvis.db` |
| `marcar_habito(nome)`, `ver_habitos(nome?)` | hábitos e sequência de dias | não |
| `iniciar_foco(minutos, tema?)`, `estado_foco()`, `cancelar_foco()` | temporizador de foco | **sim** (vai como frase por `/api/falar`) |
| `mostrar_mensagem(texto)` | mostra o texto no painel, sem o falar | **sim** (`POST /api/mostrar`) |
| `adicionar_a_lista`, `ver_lista` | listas | só aparecem quando existir `core/listas.py` |

De propósito **não** há "executar comando", "abrir programa" nem "correr
rotina": quem chama um servidor MCP é um modelo, e esta porta contornaria o
portão de segurança da voz.

## Ligar no Claude Code

Não é registado automaticamente. Na linha de comandos (PowerShell), uma vez:

```powershell
claude mcp add jarvis -- "C:\Users\User\Downloads\jarvis\.venv\Scripts\python.exe" "C:\Users\User\Downloads\jarvis\interfaces\mcp_jarvis.py"
```

O caminho do script funciona de qualquer pasta (o próprio script põe a raiz do
projeto no `sys.path`). A forma com `-m` também serve, desde que o Python
encontre o pacote:

```powershell
claude mcp add jarvis -e PYTHONPATH=C:\Users\User\Downloads\jarvis -- "C:\Users\User\Downloads\jarvis\.venv\Scripts\python.exe" -m interfaces.mcp_jarvis
```

Para ficar disponível em todos os projetos, acrescente `--scope user`.
Verificar: `claude mcp list` (deve mostrar `jarvis` ligado) e, dentro do
Claude Code, `/mcp`.

## Ligar no Claude Desktop

Em `%APPDATA%\Claude\claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "jarvis": {
      "command": "C:\\Users\\User\\Downloads\\jarvis\\.venv\\Scripts\\python.exe",
      "args": ["C:\\Users\\User\\Downloads\\jarvis\\interfaces\\mcp_jarvis.py"]
    }
  }
}
```

## Variáveis de ambiente (opcionais)

- `JARVIS_MCP_DADOS` — pasta de dados (por omissão, a de `paths.database` no
  `config.yaml`, isto é, `data/`). Os testes usam-na para nunca tocar na base real.
- `JARVIS_MCP_URL` — onde está o servidor do JARVIS (por omissão
  `http://127.0.0.1:8765`). Pedidos do próprio PC não precisam de token.

## Limitações

- Notas e hábitos criados pelo MCP vão direto à base do PC; chegam à VPS na
  próxima sincronização completa da ponte (quando ela volta a ligar), não no
  mesmo instante como os criados por voz.
- O foco vive no processo do JARVIS: com ele desligado, as ferramentas de foco
  respondem com erro legível.
- Testar à mão: `echo {"jsonrpc":"2.0","id":1,"method":"tools/list"} | python interfaces\mcp_jarvis.py`.
