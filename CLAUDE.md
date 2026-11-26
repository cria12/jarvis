# JARVIS — instruções para o Claude Code

Assistente de voz local (português), com documentos próprios (RAG), Ollama,
painel web e integrações opcionais (WhatsApp, telemóvel, controlo do PC).
Corre em Windows, macOS e Linux.

## Regras que nunca se quebram

1. **Segredos nunca aparecem.** Não os mostres no chat, não os escrevas em
   ficheiros versionados, não os ponhas em comandos que fiquem no histórico
   (`echo TOKEN=…`), em logs nem em commits. Para chaves e tokens:
   - vão para o `.env` (ignorado pelo git) ou para `data/` (também ignorada);
   - é a PESSOA que os escreve: diz-lhe em que ficheiro e em que linha, e
     espera que confirme. Não lhe peças para colar a chave no chat;
   - para confirmar que uma chave está posta, verifica que a linha existe e
     não está vazia, sem imprimir o valor (`grep -c '^EVOLUTION_KEY=.\+' .env`).
2. **`config.yaml` é pessoal** (o git ignora-o). O modelo é
   `config.exemplo.yaml`: muda-se o `config.yaml` da pessoa, nunca o exemplo
   com dados dela.
3. Antes de um `git commit` ou `git push` neste repositório, confirma que
   `git status` não lista `.env`, `config.yaml`, nem nada em `data/`.
4. Nada de `sudo` sem dizer à pessoa o que vai correr e porquê.

## Mapa rápido

| Onde | O quê |
|---|---|
| `jarvis.py` | CLI: `voz` (arranca), `doutor` (diagnóstico), `indexar`, `status`, `whatsapp`, `celular`, `ponte`… |
| `config.exemplo.yaml` → `config.yaml` | toda a configuração (modelo, voz, idioma, cidade, integrações) |
| `.env.exemplo` → `.env` | variáveis que sobrepõem o config, e os segredos |
| `data/documents/` | os documentos da pessoa (depois: `jarvis.py indexar`) |
| `core/` | lógica (assistente, ferramentas, Computer Use, horário…) |
| `adapters/` | ligações ao sistema (áudio, X11, Windows UIA, Ollama, OCR…) |
| `interfaces/` | painel web, ciclo de voz, API, ponte para uma VPS |
| `remoto/pcct/` | controlo do PC pelo telemóvel (opcional) |
| `remoto/controle/` | áudios do WhatsApp entre uma VPS e o PC (opcional) |
| `docs/` | guias de cada integração |

## Testes

```
.venv/bin/python -m pytest -q          # Linux/macOS
.venv\Scripts\python.exe -m pytest -q  # Windows
```
Os testes usam dublês: não precisam do Ollama, do microfone nem de rede.

## Configurar para alguém

Segue `CONFIGURAR_COM_CLAUDE.md`, um passo de cada vez, e pergunta à pessoa só
o que não se consegue descobrir (nome, cidade, que integrações quer).
