# Configurar o JARVIS com o Claude — passo a passo

Este guia é para qualquer pessoa instalar o JARVIS no computador dela com a
ajuda do **Claude Code**: o Claude lê o projeto, corre o instalador, ajusta a
configuração e testa, e vai-lhe perguntando o que precisa.

## Antes de começar (5 minutos)

1. **Instale o Claude Code** (precisa de uma conta Claude):
   - macOS / Linux: `curl -fsSL https://claude.ai/install.sh | bash`
   - Windows (PowerShell): `irm https://claude.ai/install.ps1 | iex`
   - mais informação: https://docs.claude.com (secção Claude Code)
2. **Descarregue o JARVIS** (uma das duas):
   - com git: `git clone https://github.com/cria12/jarvis.git`
   - sem git: a página do projeto → **Code → Download ZIP**, e descompacte.
3. **Abra um terminal na pasta do JARVIS** e escreva `claude`.

## Cole isto no Claude

Copie o bloco inteiro e cole-o no Claude Code (dentro da pasta do JARVIS):

```text
Quero instalar e configurar o JARVIS neste computador. Lê primeiro o CLAUDE.md
e segue as regras dele, sobretudo a dos segredos: nunca me peças chaves no chat
nem as mostres; diz-me em que ficheiro as escrevo e eu escrevo-as.

Faz por esta ordem, um passo de cada vez, e diz-me no fim de cada passo o que
ficou feito:

1. Descobre o sistema (Windows, macOS ou Linux), o processador, a memória e se
   há placa NVIDIA. Diz-me o que encontraste.
2. Corre o instalador: ./instalar.sh no macOS/Linux, ou
   powershell -ExecutionPolicy Bypass -File .\instalar.ps1 no Windows.
   Antes de qualquer sudo/brew/winget, diz-me o que vai ser instalado.
3. Escolhe o modelo do Ollama pela memória que tenho (config.yaml → llm.model):
   - 8 GB ou menos: qwen3:1.7b   - 16 GB: qwen3:4b   - 32 GB ou GPU ≥ 8 GB: qwen3:8b
   Atualiza também llm.modelo_reserva e descarrega-o com "ollama pull".
4. Pergunta-me o meu nome, a minha cidade e o idioma da voz, e põe-nos no
   config.yaml (o tempo usa a cidade; a latitude/longitude podes procurar).
5. Pergunta-me se quero ligar alguma destas extras e, só para as que eu disser,
   segue o guia respetivo em docs/ (sem me pedir chaves no chat):
   - responder no WhatsApp (Evolution API)       -> docs/VPS.md
   - usar pelo iPhone / Siri                      -> docs/IPHONE.md
   - controlar o PC pelo telemóvel                -> remoto/pcct/LEIA-ME.md
   - Computer Use (clicar/escrever por comando)   -> docs/COMPUTER_USE.md
6. Corre o diagnóstico (python jarvis.py doutor) e resolve o que estiver mal.
7. Arranca o JARVIS (./iniciar.sh, ou iniciar_jarvis.bat no Windows), abre
   http://127.0.0.1:8765 e faz um teste: escreve "que horas são?" no painel.
8. Mostra-me como pôr os meus documentos em data/documents e indexá-los, e
   explica-me as 5 coisas mais úteis que posso pedir ao JARVIS.

No fim, faz-me um resumo curto: o que ficou instalado, onde está a
configuração, e o que não ficou a funcionar (se houver), com o porquê.
```

## O que esperar

| Sistema | O que funciona |
|---|---|
| **Windows 10/11** | Tudo: voz, documentos, painel, WhatsApp, ações no ecrã (UI Automation), ditado, controlo multimédia |
| **Linux (X11)** | Tudo: voz, documentos, painel, WhatsApp, Computer Use, controlo pelo telemóvel, ditado |
| **macOS** | Voz, documentos, painel, WhatsApp, iPhone. Sem as ações no ecrã (usam UI Automation do Windows ou o X11 do Linux) |

- O primeiro arranque descarrega os modelos de voz e de pesquisa (~1–2 GB).
- Tudo corre no seu computador. A pesquisa na web (DuckDuckGo) é a única
  coisa que sai, e pode desligar-se em `config.yaml → ferramentas.web`.

## Se algo correr mal

- `python jarvis.py doutor` diz o que falta (Ollama, modelo, microfone…).
- Sem som do microfone: o sistema tem de dar permissão ao terminal (no macOS:
  Definições → Privacidade → Microfone).
- Peça ao Claude: *"o JARVIS não está a ouvir-me: vê o doutor e os logs e corrige"*.
