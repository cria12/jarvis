# Computer Use calibrado (`core/computer_use.py`)

O JARVIS mexe no rato e no teclado deste PC (X11) a partir de comandos JSON:
do telemóvel (pcct), da API web, ou da linha de comandos.

## Comandos

```json
{"action": "click_element", "target_description": "Botão Enviar",
 "coordinates": {"x": 0.45, "y": 0.82}, "verify_success": true}
```

| `action` | Campos | O que faz |
|---|---|---|
| `click_element` | `target_description` e/ou `coordinates` | Encontra o elemento, clica e confirma (`verify_success`, ligado por omissão) |
| `click` / `double_click` / `right_click` | `coordinates` (+ `target_description`, `verify_success` opcionais) | Clique nas coordenadas. Com descrição ou `verify_success`, passa pelo ciclo completo |
| `drag_and_drop` | `coordinates`, `to` | Arrasta com o botão esquerdo |
| `type_text` | `text` (+ `coordinates` para clicar antes) | Escreve, com acentos e qualquer Unicode |
| `hotkey` | `keys`: `["ctrl", "c"]` ou `"ctrl+shift+t"` | Combinação de teclas |
| `move` | `coordinates` | Só move o rato (suave) |
| `locate` | `target_description` (+ `coordinates` como dica) | Diz onde está, sem clicar |
| `screen` | — | Resolução, DPI e calibração em uso |
| `wait_for` | `target_description` (+ `timeout_s`) | Espera até o texto aparecer no ecrã |
| `run_command` | `command` (+ `cwd`, `timeout_s`) | Corre um comando (bash) e devolve a saída |
| `write_file` | `path`, `content`, `mode` (`create`/`overwrite`/`append`) | Escreve um ficheiro |
| `edit_file` | `path`, `find`, `replace` (+ `all`) | Troca um trecho exato |
| `create_project` | `description` (+ `name`, `location`, `wait`) | O Claude Code cria o projeto completo |
| `create_file` | `path` + `description` (ou `content`) | O Claude Code cria o ficheiro (ou escreve o `content`) |
| `job_status` | `job` | Estado de um `create_project` em segundo plano |

Qualquer ação aceita `"wait_for": "texto"`: depois de agir, espera que esse
texto apareça e falha se não aparecer. `hotkey` com `"verify_success": true`
confirma que a janela mudou e repete o atalho, no máximo 2 vezes, se a app o
engoliu.

- As coordenadas são frações (0.0 a 1.0) do ecrã principal:
  `alvo_x = int(x * largura) + dx`. Com `"pixels": true` são px absolutos.
- A resposta traz sempre `ok`, `ms` e, conforme a ação, `px`, `encontrado`
  (texto, fonte `acessibilidade`/`ocr`/`coordenadas`, caixa), `tentativas`,
  `verificado` e `erro`.

## Onde se usa

- **Telemóvel (pcct):** ⚡ Ações → "Clicar num elemento" → escreva o texto
  do botão. Por WebSocket: `{"type": "computer_use", "id": 1, "cmd": {…}}`,
  com resposta `{"type": "computer_use", "id": 1, "resultado": {…}}`.
- **API web do JARVIS:** `POST /api/computer_use`, com o corpo igual ao
  comando e o cabeçalho `x-jarvis-token`. Responde 200 quando `ok` e 422
  quando falhou. Fica ativa quando o JARVIS reiniciar.
- **Linha de comandos:**
  `python -m core.computer_use --json '{"action": "locate", "target_description": "Enviar"}'`

## O ciclo

1. **Captura** com mss (o ecrã inteiro em ~2 ms).
2. **Localizar**, por esta ordem: a árvore de acessibilidade (AT-SPI, a
   posição exata do controlo); depois OCR (Tesseract, a caixa de cada
   palavra) à volta da dica, na janela ativa e por fim no ecrã todo. Uma
   etiqueta sozinha (um botão) ganha à mesma palavra no meio de uma frase.
3. **Agir** com movimento suave (easing cúbico, 50–250 ms).
4. **Confirmar**: a zona à volta do alvo mudou, ou a janela ativa mudou. Se
   nada reagiu, volta a localizar o elemento (pode ter mudado de sítio) ou
   faz um pequeno re-offset, e repete no máximo 2 vezes.

## Travas

- **Fail-safe:** o rato no canto superior esquerdo (0, 0) pára tudo na hora,
  mesmo a meio de um movimento. Se o botão estava em baixo (num arrastar),
  é largado. Alvos no próprio canto são recusados.
- **Cooldown:** 0,1 s entre ações e no máximo 120 por minuto
  (`ComputerUse(intervalo_min_s=…, max_por_minuto=…)`).
- **Nunca clica** no que gasta dinheiro ou não tem volta: comprar, pagar,
  checkout, encomendar, doar, subscrever, formatar, desinstalar, "finalizar
  compra", "esvaziar lixo"… Confere tanto a descrição pedida como o texto do
  elemento encontrado. Enviar, publicar e apagar passam, porque o comando é
  explícito e autenticado; **por voz** (`adapters/uia.py`) continuam proibidos.

## Comandos, ficheiros e projetos (`core/acoes_pc.py`)

- **Criar com o Claude:** o pedido vai para o Claude Code (`claude -p`), que
  cria a pasta com a estrutura completa (src/, tests/, docs/, config/,
  README, dependências, .gitignore…). A resposta traz **só onde ficou e uma
  checklist do que foi feito, nunca o conteúdo**. O agente só tem
  Read/Write/Edit/Glob/Grep, fica confinado à pasta nova e não tem terminal,
  web nem MCP. Os projetos vão para `~/Projetos/<nome>`.
- **Depois de criar, o JARVIS verifica:** torna os `.sh` executáveis e corre
  os testes Python do projeto. Se falharem, manda a saída do pytest de volta
  ao Claude para corrigir, no máximo 2 rondas. Se faltar uma biblioteca, diz
  qual instalar em vez de "corrigir".
- **Ficheiros:** só dentro da pasta pessoal, nunca em `~/.ssh`, `~/.gnupg`,
  `~/.aws`, `~/.claude`, `~/.cloudflared` nem em `data/` do JARVIS. Antes de
  mudar um ficheiro, faz uma cópia em `data/backups_cu/`.
- **Comandos:** sem sudo/su, sem `rm -rf` da raiz ou da pasta pessoal, sem
  formatar discos, desligar o PC, `curl … | sh`, nem ler chaves e tokens.
  Prazo de 60 s (máx. 10 min); a saída é cortada a 8000 caracteres.
- **Registo:** tudo fica em `~/.local/state/jarvis/computer_use.log`, só o
  comando e o caminho, nunca o conteúdo.
- **No telemóvel:** ⚡ Ações → "Comando no PC" e "Criar com o Claude".

Medido a 26/11/2026: "Calculadora de IMC em Python (módulo, CLI, pytest,
README)" deu 19 ficheiros em 6 pastas em 2,4 min. Os 55 testes que o Claude
escreveu passaram quando o JARVIS os correu.

## Pelo WhatsApp (`core/ordens_pc.py`)

Escreve-se ao JARVIS como a qualquer pergunta:

| Mensagem | O que acontece |
|---|---|
| `corre: git status` · `executa o comando ls ~/Projetos` · `$ df -h` · `terminal: …` | Corre e responde com a saída (código, pasta e até 3000 caracteres) |
| `corre: rm notas.txt` (e outros que mexem: mv, chmod, kill, git push/reset, pip install, `>`…) | Pergunta "Confirma? (sim / não)"; o "sim" vale 3 minutos |
| `corre: sudo …`, `rm -rf ~`, desligar o PC… | Recusado logo |
| `cria um projeto: API em Flask para uma loja, com testes` · `faz um projeto chamado loja de …` · `cria um site para um café` | Responde logo "a criar em ~/Projetos/<nome>". Quando acaba, chega outra mensagem só com o local e a checklist |
| `cria o ficheiro ~/scripts/backup.sh que faz backup dos Documentos` | O mesmo, para um ficheiro |
| `como está o projeto?` | Há quantos minutos o Claude está a trabalhar |

- **Por voz**, os comandos de terminal são recusados ("só por escrito"),
  porque o Whisper pode ouvir mal. Projetos por voz pedem "sim".
- Só existe no PC (Linux, com as ferramentas ligadas), nunca na VPS. A VPS
  reconhece estas ordens como coisas que só o PC faz.
- As respostas formatadas (✔ ✘ ⚠ • e os blocos de código) não passam pelo
  limpador de texto da Siri, para as linhas chegarem separadas ao WhatsApp.
- O aviso de "projeto pronto" vai pela ponte do PC para a VPS e daí para o
  WhatsApp, como os avisos do agente de código.

## Bateria ao vivo (`scripts/bateria_computer_use.py`)

11 missões em apps reais, cada uma conferida por fora (o ficheiro existe, o
título da janela mudou):

- terminal: escreve um ficheiro com acentos;
- Thunar: abre uma pasta com duplo clique e abre o menu;
- Chrome: preenche um formulário, arrasta para uma zona, segue um link do
  example.com e pesquisa na Wikipédia;
- Definições do Xfce → Aparência;
- VS Code: fecha as boas-vindas, abre a paleta e cria um ficheiro;
- comandos e ficheiros;
- fail-safe.

O Chrome corre num perfil à parte. Com as correções abaixo deu 10/10 em duas
rondas seguidas, mais a missão de comandos e ficheiros.

Erros que a bateria apanhou e que ficaram corrigidos:

1. O pedido "Pesquisar na Wikipédia" casava com o logótipo "A WIKIPEDIA" (só
   metade das palavras). Agora todas as palavras do pedido têm de aparecer.
2. Texto pequeno ou cinzento escapava ao OCR a 1×. Agora há uma segunda
   leitura a 2× quando a primeira não acha nada claro.
3. Texto branco em botões coloridos ("Get Started") só se lê em tons de
   cinzento, por isso o OCR passou a usá-los.
4. O mesmo texto noutra janela (no chat) ganhava à janela ativa. Agora, fora
   da janela ativa, só vale uma correspondência quase exata, e com penalização.
5. "Text", "menu" ou "item" eram tirados do pedido mesmo quando faziam parte
   da etiqueta. Agora conta a leitura com e sem essas palavras.
6. Capturar uma janela meio fora do ecrã dava BadMatch no X e matava o
   processo. Agora a zona é recortada ao ecrã.
7. Um atalho que a app engolia passava como feito. Agora `hotkey` com
   `verify_success` confirma e repete.

## Calibração

```bash
python jarvis.py --calibrate            # automática: o JARVIS mede sozinho
python jarvis.py --calibrate --manual   # você clica no centro de 5 alvos
```

Mostra 5 alvos em ecrã inteiro (Esc cancela). A automática põe o rato em cada
um e confere onde o X diz que o ponteiro ficou e onde a mira aparece na
captura. Ajusta desvio e escala por mínimos quadrados e guarda o resultado em
`data/computer_use_calibracao.json`.

No X11 o XTest e o mss usam os mesmos px físicos, e o `Xft.dpi` só muda o
tamanho do texto das apps, por isso o normal é dar 0. Medido a 26/11/2026:
dx=0, dy=0, escala 1,0 e erro médio de 0,0 px no HDMI-0 1920×1080.

## Medido ao vivo (26/11/2026)

| Ação | Resultado |
|---|---|
| `click_element "Botão Enviar"` numa janela Tk (OCR da janela ativa) | encontrado, clicado e confirmado em 0,54 s, à primeira |
| `type_text "Olá, ação ✓ 123"` | o texto chegou igual |
| `drag_and_drop` de um quadrado | largado no sítio pedido |
| `double_click` e `right_click` | registados pela app |
| Calibração automática | 0,0 px de erro |

**Porquê XTest e não PyAutoGUI/xdotool:** `adapters/x11.py` já fala com o X
por ctypes (o mesmo do pcct e do ditado) e escreve qualquer Unicode, e esta
máquina (LFS) não tem o PyAutoGUI nem o xdotool.
