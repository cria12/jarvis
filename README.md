# JARVIS

**Assistente de voz local, em português, para Windows, macOS e Linux.**
Responde pelos seus documentos, fala e ouve no seu computador, e pode
atender-lhe no WhatsApp e no iPhone. O modelo de linguagem corre no seu PC
(Ollama): as suas perguntas e documentos não saem dele.

*A local, private, Portuguese-speaking voice assistant (Ollama + RAG) for
Windows, macOS and Linux.*

🌐 Site: https://cria12.github.io/jarvis/

[![testes](https://github.com/cria12/jarvis/actions/workflows/testes.yml/badge.svg)](https://github.com/cria12/jarvis/actions/workflows/testes.yml)

## Instalar

O mais fácil é com o **Claude Code**: abra-o na pasta do JARVIS e cole o texto
de [CONFIGURAR_COM_CLAUDE.md](CONFIGURAR_COM_CLAUDE.md). Ele instala, configura
e testa consigo, um passo de cada vez.

À mão:

| Sistema | Instalar | Arrancar |
|---|---|---|
| **Windows 10/11** | `powershell -ExecutionPolicy Bypass -File .\instalar.ps1` | `iniciar_jarvis.bat` |
| **macOS** (Intel ou Apple Silicon) | `./instalar.sh` | `./iniciar.sh` |
| **Linux** (X11; Ubuntu, Debian, Fedora, Arch…) | `./instalar.sh` | `./iniciar.sh` |

Depois abra **http://127.0.0.1:8765**. O instalador:
- cria o `.venv` e as dependências (com CUDA se houver placa NVIDIA);
- copia `config.exemplo.yaml` → `config.yaml` (o seu, fora do git);
- instala o Ollama e o modelo, perguntando antes;
- corre `python jarvis.py doutor`, que diz o que falta.

Requisitos: Python 3.10–3.13, ~8 GB de RAM (16 GB recomendado), ~10 GB livres
para os modelos. Uma placa NVIDIA torna a voz bem mais rápida, mas não é
obrigatória.

## O que faz

- **Voz**: Whisper (ouvir) + Piper (falar) + VAD, tudo local; acorda pelo nome.
- **Os seus documentos**: PDF, Word, Excel, PowerPoint, HTML, EPUB… indexados
  (LanceDB + embeddings multilingues) e citados nas respostas.
- **Painel web** com conversa, estado e definições.
- **Dia a dia**: hora, tempo, lembretes, listas, notas, horário de aulas, bom
  dia com o resumo do dia.
- **WhatsApp** (opcional, Evolution API): pergunte por escrito ou por áudio.
- **iPhone / Siri** (opcional): atalhos para falar com o JARVIS de fora.
- **Controlar o PC**: volume, música, janelas; no Linux e Windows também
  *Computer Use* (clicar, escrever, comandos e projetos pelo Claude Code) e
  controlo remoto pelo telemóvel.

| | Windows | Linux (X11) | macOS |
|---|:-:|:-:|:-:|
| Voz, documentos, painel | ✔ | ✔ | ✔ |
| WhatsApp, iPhone/Siri | ✔ | ✔ | ✔ |
| Ações no ecrã / Computer Use | ✔ (UI Automation) | ✔ | — |
| Controlo pelo telemóvel (pcct) | — | ✔ | — |
| Testes automáticos (CI) | ✔ | ✔ | ✔ |

## Privacidade e segredos

- Tudo o que é seu fica em `config.yaml`, `.env` e `data/`, e o `.gitignore`
  exclui os três. Os modelos `config.exemplo.yaml` e `.env.exemplo` não têm dados
  de ninguém.
- As integrações pedem chaves (WhatsApp, VPS…). Ponha-as no `.env`, nunca no
  código. O [CLAUDE.md](CLAUDE.md) diz ao Claude para nunca as pedir no chat
  nem as mostrar.

## Documentação

- [CONFIGURAR_COM_CLAUDE.md](CONFIGURAR_COM_CLAUDE.md): instalação guiada
- [docs/VPS.md](docs/VPS.md): WhatsApp e servidor
- [docs/IPHONE.md](docs/IPHONE.md): Siri e atalhos
- [docs/COMPUTER_USE.md](docs/COMPUTER_USE.md): clicar, escrever, comandos e projetos
- [remoto/pcct/LEIA-ME.md](remoto/pcct/LEIA-ME.md): controlar o PC pelo telemóvel
- [docs/MCP.md](docs/MCP.md): ligar o JARVIS ao Claude como servidor MCP

## Desenvolvimento

```bash
.venv/bin/python -m pytest -q      # ~3000 testes, com dublês (sem Ollama, rede ou microfone)
```

Licença MIT.
