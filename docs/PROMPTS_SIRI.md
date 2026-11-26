# Atalhos da Siri para o JARVIS

**Um atalho chega para tudo.** O iPhone fala com a VPS
(`https://jarvis.example.com`). Com o PC ligado, a VPS passa o pedido ao PC
pela ponte: arquivos, ditado, TV, programas, WhatsApp, internet e a GPU. Com o
PC desligado, a VPS responde sozinha (conversa, contas, hora) e diz com
franqueza o que precisa do PC. Não é preciso Tailscale no iPhone.

**O modelo da VPS é o Ollama Cloud** (`OLLAMA_BASE_URL=https://ollama.com`,
`OLLAMA_MODEL=gemma4:31b`, chave em `OLLAMA_API_KEY`), que responde em menos de
1 s. No plano gratuito só entram alguns modelos: medido a 09/10, `gemma4:31b`,
`nemotron-3-super` e `nemotron-3-nano:30b` respondem; `glm-*`, `kimi-*`,
`deepseek-*`, `minimax-*` e `mistral-*` pedem créditos ("not included in your
free usage"), e `gpt-oss` devolve resposta vazia.

**Se recriar o serviço na VPS**, o token muda: o atalho e o PC deixam de entrar.
Gere um código (abaixo), copie o token novo para o atalho e volte a parear o PC
com `python jarvis.py ponte parear CODIGO` (cada código serve uma vez só).

## O token (uma vez)

1. Na consola da VPS (Easypanel → jarvis → Console → Bash):
   `python -m interfaces.cli celular | grep -o 'c=[0-9]*'`
2. No Safari do iPhone, abre `https://jarvis.example.com/c/` seguido do código.
   O código vale 15 minutos e só abre uma vez.
3. Toca no botão de copiar e cola o token no lugar de `COLAR_TOKEN`, na ação
   **Obter conteúdo do URL** (cabeçalho `x-jarvis-token`).

O token não vai no prompt de propósito: tem 43 caracteres, e a geração
automática de atalhos corta-os ou muda-os.

---

## Atalho 1: "Jarvis" (um pedido, uma resposta)

Cola este prompt na criação de atalhos com Apple Intelligence (app Atalhos ou
"E aí Siri, cria um atalho"):

```
Cria um atalho chamado "Jarvis" para usar com a Siri.

1. Ação "Pedir entrada": tipo Texto, pergunta "Diga".
2. Ação "Obter conteúdo do URL":
   - URL: https://jarvis.example.com/api/falar
   - Método: POST
   - Cabeçalho: x-jarvis-token com o valor COLAR_TOKEN
   - Corpo do pedido: JSON, com quatro campos:
     texto (Texto) = Entrada fornecida
     falar (Booleano) = falso
     rapido (Booleano) = verdadeiro
     limite_s (Número) = 8
3. Ação "Obter valor do dicionário": chave "abrir", do Conteúdo do URL.
   Ação "Se" esse Valor do dicionário "tem qualquer valor": ação "Abrir URLs"
   com esse valor. Fim do Se.
4. Ação "Obter valor do dicionário": chave "texto", do Conteúdo do URL.
5. Ação "Mostrar resultado" com esse último Valor do dicionário.

Não uses "Ditar texto". O endereço começa por https://. Ativa "Mostrar na Siri".
```

Usa-se assim: **"E aí Siri, Jarvis"**. Ela diz "Diga", tu falas e ela lê a resposta.

## Atalho 2: "Conversa com Jarvis" (vários pedidos seguidos)

Este é para o que tem vários passos: mensagens, ditado e perguntas encadeadas.
A resposta do JARVIS passa a ser a pergunta seguinte: a Siri lê-a e fica logo
à escuta. Para acabar, diz "tchau".

```
Cria um atalho chamado "Conversa com Jarvis" para usar com a Siri.

1. Ação "Texto" com o conteúdo: Diga. Define a variável "Fala do Jarvis" com esse texto.
2. Ação "Repetir" 30 vezes. Dentro do Repetir:
   a. Ação "Pedir entrada": tipo Texto, pergunta = variável "Fala do Jarvis".
   b. Ação "Se": se a Entrada fornecida contém "tchau", ação "Parar este atalho". Fim do Se.
   c. Ação "Obter conteúdo do URL":
      - URL: https://jarvis.example.com/api/falar
      - Método: POST
      - Cabeçalho: x-jarvis-token com o valor COLAR_TOKEN
      - Corpo do pedido: JSON com quatro campos:
        texto (Texto) = Entrada fornecida
        falar (Booleano) = falso
        rapido (Booleano) = verdadeiro
        limite_s (Número) = 8
   d. Ação "Obter valor do dicionário": chave "abrir". Ação "Se" tem qualquer
      valor: ação "Abrir URLs" com ele. Fim do Se.
   e. Ação "Obter valor do dicionário": chave "texto", do Conteúdo do URL.
   f. Ação "Definir variável": "Fala do Jarvis" = esse Valor do dicionário.
3. Fim do Repetir.

O endereço começa por https://. Ativa "Mostrar na Siri".
```

---

## O que se pode dizer

| Para… | Diz, por exemplo | Precisa do PC? |
|---|---|---|
| Hora e data | "que horas são?", "que dia é amanhã?" | não |
| Contas | "quanto é 37 vezes 12?", "15% de 240" | não |
| Conversa e cultura geral | "quem pintou a Mona Lisa?", "e a de Portugal?" | não (com o PC a resposta é melhor) |
| Resposta comprida | "me explica em detalhe…" e depois **"e então?"** | não |
| O que sabe de ti | "o que você sabe sobre mim?" | não |
| Procurar arquivos | "procura o PDF desta semana", "procura o contrato" | **sim** |
| Abrir programas | "abre a calculadora", "abre o bloco de notas" | **sim** |
| TV | "a TV está ligada?", "põe a TV no mudo", "aumenta o volume da TV" | **sim** |
| Internet | "pesquisa a previsão do tempo em Lisboa", "vai chover amanhã?" | **sim** |
| WhatsApp | "mensagem para o Tiago" → a mensagem → "sim" para enviar | **sim**, com o ecrã desbloqueado |
| Ditado | "modo ditado" → o que quiseres escrever → "parar ditado" | **sim**, com o ecrã desbloqueado |
| Lembretes | "me lembra daqui a 10 minutos de…", "amanhã às 9 de…" | não (o aviso chega ao WhatsApp; com o PC ligado também é falado na sala) |
| Ligar do iPhone | "liga para a Mãe", "liga para o Tiago 715", "liga para 914…" | só para os contactos (com o PC desligado, diz o número) |
| Abrir apps no iPhone | "abre o Spotify no iPhone", "abre o WhatsApp no celular" | não |
| Música no iPhone | "toca Coldplay no iPhone" (abre a pesquisa no Spotify) | não |
| Mapas | "leva-me até à Torre de Belém", "como chego ao Porto?" | não |
| Debug de código | com o ficheiro aberto no VS Code/Cursor: "debuga este código", "onde está o bug?" | **sim** (relatório em data/debug) |
| Agente de código: projeto novo | "preciso de uma landing page para um café chamado Ember, quente e clara", "cria um site para a padaria Sol", "faz-me um script que…" → **"sim"** | **sim** (Claude Code no PC; pasta em data/projetos/<nome>; o aviso "✅ … está pronta" chega ao WhatsApp) |
| Agente de código: estado | "como está o projeto Ember?", "o site já está pronto?", "cancela o projeto" | **sim** |
| Auto-debug (corrigir) | depois de "liberar edição", com o ficheiro aberto e gravado: "corrige o bug", "corrige este ficheiro", "aplica a correção sugerida", "modo auto debug" → **"sim"**; depois **"desfaz"** repõe a cópia | **sim** (cópia em data/debug/copias, diff em data/debug) |

**O agente de código** é o Claude Code do PC a trabalhar sozinho, com
ferramentas só de ficheiros (sem terminal nem internet) e um prazo de 20
minutos. Um trabalho de cada vez. Pedido pela Siri ou WhatsApp, o aviso do fim
chega só ao WhatsApp; pedido no PC, é também falado e o site abre no navegador.
Se o Claude Code não estiver instalado ou sem sessão, o JARVIS diz isso (no PC:
`claude auth login`).

**O ditado pela Siri** abre um Bloco de notas novo no PC e escreve só lá; cada
frase volta com "Escrevi: …". Ditado pelo microfone do PC escreve na janela
que estiver à frente, como antes.

## Se der erro

| O que aparece | Causa provável |
|---|---|
| "O atalho ainda tem COLAR_TOKEN…" | falta trocar o marcador pelo token (ver acima) |
| "Token errado no atalho…" | token cortado ao colar, ou o token do PC no lugar do da VPS |
| A Siri lê "Texto… erro, ok, True" | o "Mostrar resultado" está a mostrar o Conteúdo do URL; escolhe o **Valor do dicionário** |
| "Para … preciso do PC, e ele está desligado" | o PC está desligado, a dormir ou sem sessão iniciada no Windows |
| "o PC está bloqueado; desbloqueie o ecrã…" | ditado e WhatsApp precisam do ecrã desbloqueado |
| "Diga 'e então' para o resto" | a resposta não coube em 8 s: chama o atalho e diz "e então" |
| "Ocorreu um erro" logo no início | ficou "Ditar texto" em vez de "Pedir entrada" |

## Atalhos antigos pelo Tailscale

"Procurar arquivo" e "Jarvis TV" falavam direto com o PC
(`http://desktop-1pn9j3j.tailf6a9aa.ts.net:8765`) e precisavam do token **do
PC**, que é outro. Com a ponte deixaram de ser precisos: o atalho "Jarvis"
faz o mesmo e funciona sem Tailscale.

---

## WhatsApp: falar com o JARVIS pelo número da Exemplo

Mandas um **áudio ou uma mensagem** e ele responde: áudio com áudio (na voz
dele), texto com texto. Funciona com o PC desligado; com o PC ligado responde
o PC, como na Siri. Só o número do dono (351912345678) é atendido; os outros
são ignorados. Se ligares, a chamada é rejeitada e ele pede um áudio — o
WhatsApp Web (Evolution) não consegue atender chamadas de voz.

**Ligar (uma vez):**
1. Na consola da VPS: `python jarvis.py whatsapp` — mostra o endereço do webhook
   (com um segredo: não o partilhes).
2. Se o número **só** serve o JARVIS: no gestor da Evolution, instância →
   Webhook: esse endereço, eventos `MESSAGES_UPSERT` e `CALL`, "Webhook Base64"
   ligado. Em Definições: "Rejeitar chamadas" ligado, mensagem vazia.
3. Se o número já tem o agente do n8n: no fluxo do n8n, logo a seguir ao
   gatilho da Evolution, um "If" — remetente contém `351912345678` → nó "HTTP
   Request" (POST, JSON, corpo = o corpo recebido) para o endereço do passo 1, e
   esse ramo termina ali (o agente dos clientes não responde ao dono).
