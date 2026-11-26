# Especificação para criar Atalhos (Apple Shortcuts) — assistente JARVIS

Este documento descreve uma API HTTP local para um assistente de voz chamado
JARVIS, que corre num PC na mesma rede Wi-Fi do iPhone. O objetivo é criar
atalhos no app **Atalhos** da Apple que falem com essa API.

---

## 1. Servidor

| Item | Valor |
|---|---|
| Endereço base (casa e fora, com Tailscale) | `http://desktop-1pn9j3j.tailf6a9aa.ts.net:8765` |
| Endereço só em casa | `http://jarvis.local:8765` |
| Endereço alternativo (se o nome falhar) | `http://192.168.1.189:8765` |
| Protocolo | **HTTP simples, não HTTPS** |
| Alcance | em casa e fora, com a app Tailscale ligada no iPhone; nada fica exposto à internet |

**Importante:** o endereço tem de ser escrito com `http://` explícito. Sem o
prefixo, o Safari e o Atalhos tentam HTTPS, o servidor não fala HTTPS, e o
pedido falha sem mensagem útil.

## 2. Autenticação

Todos os pedidos exigem um cabeçalho HTTP:

```
x-jarvis-token: SEU_TOKEN_AQUI
```

O token tem 43 caracteres. Substitua `SEU_TOKEN_AQUI` pelo valor real ao
montar o atalho — ele não consta deste documento de propósito, porque é um
segredo que dá acesso ao computador.

Respostas de erro possíveis em qualquer endpoint:

| Código | Significado |
|---|---|
| 401 | token ausente ou errado |
| 400 | corpo do pedido inválido |
| 403 | ação bloqueada pela política de segurança do assistente |
| 404 | nenhum aparelho registado |
| 503 | o servidor está no ar, mas o assistente ainda não subiu |

---

## 3. Endpoint A — falar com o assistente

Manda uma frase em linguagem natural e devolve a resposta em texto.

```
POST http://desktop-1pn9j3j.tailf6a9aa.ts.net:8765/api/falar
Content-Type: application/json
x-jarvis-token: SEU_TOKEN_AQUI
```

**Corpo (JSON):**

| Campo | Tipo | Obrigatório | Padrão | Descrição |
|---|---|---|---|---|
| `texto` | texto | sim | — | a pergunta ou ordem, em português |
| `falar` | booleano | não | `true` | `true` = o PC responde em voz alta na sala; `false` = devolve só texto, para o iPhone ler |
| `limite_s` | número | não | `45` | segundos a esperar; esgotado o prazo, devolve as frases já escritas (ou um aviso), nunca vazio |
| `rapido` | booleano | não | `false` | resposta curta (até duas frases) e sem pesquisa na web — **use sempre com a Siri** |
| `esperar` | booleano | não | `true` | `false` = devolve imediatamente, sem a resposta |

**Resposta (JSON):**

```json
{ "ok": true, "texto": "São 18 horas e 24 minutos.", "erro": "" }
```

O texto da resposta está no campo `texto`.

**Tempo de resposta, medido com `rapido: true`:** 1 a 1,5 s numa pergunta
comum, cerca de 5 s numa de cultura geral, milissegundos para hora e data.
Sem `rapido`, uma pergunta de cultura geral pode ir à internet e passar de
15 s — tempo demais para a Siri.

**Exemplo de corpo:**

```json
{ "texto": "quem foi Einstein?", "falar": false, "rapido": true, "limite_s": 8 }
```

---

## 4. Endpoint B — comandar a TV diretamente

Executa uma ação na TV sem passar por linguagem natural. Responde em menos de
um segundo, porque não envolve o modelo de linguagem.

```
POST http://desktop-1pn9j3j.tailf6a9aa.ts.net:8765/api/casa
Content-Type: application/json
x-jarvis-token: SEU_TOKEN_AQUI
```

**Corpo (JSON):**

| Campo | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `verbo` | texto | sim | a ação a executar (tabela abaixo) |
| `valor` | texto | depende | argumento da ação, quando ela precisa |
| `aparelho` | texto | não | nome do aparelho; se omitido, usa o único registado ("TV da sala") |

**Verbos aceites:**

| Verbo | Precisa de `valor`? | O que faz |
|---|---|---|
| `ligar` | não | liga a TV |
| `desligar` | não | desliga a TV |
| `estado` | não | diz se está ligada ou desligada |
| `mudo` | não | corta o som |
| `tirar_mudo` | não | devolve o som |
| `volume_mais` | não | sobe o volume |
| `volume_menos` | não | baixa o volume |
| `volume_definir` | sim, `0` a `60` | define o volume exato |
| `canal_mais` | não | canal seguinte |
| `canal_menos` | não | canal anterior |
| `canal_definir` | sim, número | vai para o canal indicado |
| `ambilight_ligar` | não | liga a luz de fundo Ambilight |
| `ambilight_desligar` | não | desliga o Ambilight |
| `abrir_app` | sim, nome | abre uma aplicação na TV |

**Resposta (JSON):**

```json
{ "ok": true, "texto": "volume da TV da sala em 20" }
```

**Exemplos de corpo:**

```json
{ "verbo": "ligar" }
{ "verbo": "volume_definir", "valor": "20" }
{ "verbo": "canal_definir", "valor": "7" }
```

**Consultar os aparelhos registados:**

```
GET http://desktop-1pn9j3j.tailf6a9aa.ts.net:8765/api/casa
x-jarvis-token: SEU_TOKEN_AQUI
```

---

## 5. Atalhos a criar

### Atalho 1 — "Jarvis" (conversa por voz, chamado pela Siri)

Deve ser invocável pela Siri dizendo apenas "Jarvis".

**NÃO USE a ação "Ditar Texto" neste atalho.** Quando o atalho é invocado por
voz, a Siri já detém o microfone; a ação de ditado tenta tomá-lo e o resultado
é a mensagem "Ocorreu um erro. Tente de novo." A ação correta para receber voz
num atalho chamado pela Siri é **Pedir Entrada**, que a Siri conduz sozinha:
ela pergunta em voz alta e escuta a resposta.

1. **Pedir Entrada** — tipo **Texto**, pergunta: "Diga".
2. **Obter Conteúdo de URL**
   - URL: `http://desktop-1pn9j3j.tailf6a9aa.ts.net:8765/api/falar`
   - Método: `POST`
   - Cabeçalhos: `x-jarvis-token` = o token
   - Corpo: JSON com `texto` = *Entrada Fornecida*, `falar` = `false`
     (booleano), `rapido` = `true` (booleano), `limite_s` = `8` (número)
3. **Obter Valor do Dicionário** — chave `texto`, no resultado do passo 2.
4. **Mostrar Resultado** — o valor do passo 3. Dentro da Siri, é ela
   própria que o lê em voz alta.

### Atalho 1-B — "Jarvis rápido" (sem espera nenhuma)

A Siri tem um limite curto para um atalho terminar. Uma pergunta ao assistente
demora entre 4 e 9 segundos, o que fica no limite e às vezes o ultrapassa —
daí o "Ocorreu um erro" mesmo com tudo bem configurado.

Esta variante devolve o controlo à Siri em **3 milissegundos**: o pedido é
disparado e quem responde em voz alta é o computador, pelas colunas da sala.
Não há como estourar tempo nenhum, porque não se espera por nada.

1. **Pedir Entrada** — tipo Texto, pergunta "Diga".
2. **Obter Conteúdo de URL** para `/api/falar`, com corpo JSON:
   - `texto` = *Entrada Fornecida*
   - `falar` = `true` (booleano)
   - `esperar` = `false` (booleano)
3. Fim. Sem mais passos.

Use esta quando estiver em casa, perto do computador. Use a Atalho 1 quando
estiver de auscultadores e quiser a resposta no telemóvel.

### Atalho 2 — "Ligar TV"

1. **Obter Conteúdo de URL**
   - URL: `http://desktop-1pn9j3j.tailf6a9aa.ts.net:8765/api/casa`
   - Método: `POST`
   - Cabeçalhos: `x-jarvis-token` = o token
   - Corpo: JSON com `verbo` = `ligar`
2. Sem mais passos. Opcionalmente, **Obter Valor do Dicionário** com a chave
   `texto` e **Enunciar**, para confirmação falada.

### Atalho 3 — "Desligar TV"

Idêntico ao anterior, com `verbo` = `desligar`.

### Atalho 4 — "Volume da TV" (com pergunta)

1. **Pedir Entrada** — tipo Número, pergunta "Volume?".
2. **Obter Conteúdo de URL** para `/api/casa`, corpo JSON com
   `verbo` = `volume_definir` e `valor` = a entrada do passo 1.

---

## 6. Detalhes que costumam falhar

- **O corpo tem de ser JSON**, não "Formulário". No Atalhos, em *Obter
  Conteúdo de URL*, abrir "Mostrar Mais" e escolher **JSON** no tipo de corpo.
- **O campo `falar` é booleano**, não texto. Tem de ser o tipo Booleano com
  valor falso, não a palavra "false" como texto.
- **O campo `valor` é texto**, mesmo quando contém um número.
- **O nome do atalho é o comando de voz.** Um atalho chamado "Jarvis" é
  invocado dizendo "Ei Siri, Jarvis".
- **Se o pedido demorar e falhar**, o servidor pode estar desligado. Não é
  problema do atalho.
- **"Ocorreu um erro. Tente de novo."** tem duas causas distintas, e vale
  distinguir antes de mexer:
  1. a ação **Ditar Texto** dentro de um atalho chamado pela Siri — troque por
     **Pedir Entrada**;
  2. o atalho demorou mais do que a Siri tolera — use a variante sem espera
     (`esperar: false`), que devolve em milissegundos.
- **A Siri não reconhece o nome do atalho.** Nesse caso o atalho nem chega a
  correr. Abra o atalho, toque em (i) e confirme que "Mostrar na Siri" está
  ativo. Nomes de uma palavra e sem acentos funcionam melhor; se "Jarvis"
  continuar a não pegar, experimente "Falar com Jarvis".

## 6-A. Tempos medidos no servidor real

| Caminho | Tempo |
|---|---|
| `/api/falar` esperando resposta — pergunta ao modelo | 4,5 s |
| `/api/falar` esperando resposta — ordem para a TV | 0,25 s |
| `/api/falar` com `esperar: false` | 0,003 s |
| `/api/casa` (qualquer verbo) | 0,2 a 0,7 s |

Ou seja: só as perguntas ao modelo são lentas. Ordens para a TV, mesmo em
linguagem natural, respondem em menos de um segundo, porque não passam pelo
modelo de linguagem.

---

## 7. Comandos que o Endpoint A entende sobre a TV

O endpoint `/api/falar` também aceita ordens em português sobre a TV, sem
precisar do endpoint B. Exemplos que funcionam:

```
"liga a tv"                      "desliga a televisão"
"aumenta o volume da tv"         "abaixa o volume da tv"
"põe o volume da tv em 20"       "muta a tv"
"coloca no canal 7 na tv"        "próximo canal na tv"
"liga o ambilight da tv"         "a tv está ligada?"
```

A palavra "tv" ou "televisão" tem de aparecer na frase; sem ela, a ordem é
interpretada como sendo para o computador.
