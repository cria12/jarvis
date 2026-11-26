# JARVIS no iPhone

## O que dá e o que não dá

**Não existe "JARVIS escutando em segundo plano no iPhone".** O iOS não deixa
nenhum app manter o microfone aberto esperando uma palavra de ativação — só a
Siri tem esse privilégio, e ele não é emprestado. Qualquer app que prometa isso
ou está em primeiro plano com a tela acesa, ou está mentindo.

O que dá, e chega perto o suficiente:

| Quero | Como fica |
|---|---|
| Falar sem pegar no celular | "E aí Siri, **Jarvis**" — funciona de tela bloqueada, de fone, do carro |
| Botão na tela de início | Atalho com ícone próprio: um toque, TV liga |
| Botão físico | Ação do botão lateral (iPhone 15 Pro+) ou Tocar Atrás (qualquer modelo) |
| Sem tocar em nada, por horário | Automação: "às 23h, desliga a TV" |

Quem fica em segundo plano de verdade é o **PC**: o JARVIS já roda como tarefa
agendada do Windows, sem janela, desde o boot. O celular é só o gatilho.

---

## Antes de tudo: PC e iPhone na mesma rede

O iPhone alcança o JARVIS pela rede local. Os dois precisam estar no mesmo
Wi-Fi. Não funciona pela internet — e isso é de propósito: abrir a porta do
roteador exporia ao mundo um servidor que abre programas e controla a sua TV.
Para usar fora de casa, o caminho é uma VPN (Tailscale ou WireGuard), nunca
redirecionamento de porta.

## Passo 1 — Abrir o JARVIS para a rede local

```bash
python jarvis.py celular
```

Ele mostra três coisas: a **URL**, o **token** e o comando para subir o
servidor. Guarde as duas primeiras — vão para o Atalho.

Depois suba o servidor aberto para a rede:

```bash
python jarvis.py voz --host 0.0.0.0
```

Enquanto o host for `127.0.0.1` (o padrão), nada de fora do PC entra. No
momento em que você abre para a rede, **todo pedido de fora passa a exigir o
token** — não há como desligar essa exigência, e é o que impede o vizinho de
Wi-Fi de mandar o seu computador abrir coisas.

Se o Windows perguntar sobre o firewall, libere para **redes privadas**.

## Passo 2 — O Atalho "Jarvis"

No app **Atalhos** do iPhone → **+** → adicione estas ações, nesta ordem:

1. **Ditar Texto**
   - Idioma: Português (Brasil)
   - Parar de escutar: *Após uma pausa*

2. **Obter Conteúdo de URL**
   - URL: `http://SEU_IP:8765/api/falar`
   - Método: **POST**
   - Cabeçalhos: `x-jarvis-token` → *(o token do passo 1)*
   - Corpo da Solicitação: **JSON**
     - `texto` (Texto) → a variável **Texto Ditado**
     - `falar` (Booleano) → `false`

3. **Obter Valor do Dicionário**
   - Chave: `texto`
   - Em: *Conteúdo da URL*

4. **Falar Texto** → o valor obtido acima

Renomeie o atalho para **Jarvis**. Esse nome vira o comando de voz.

Pronto: **"E aí Siri, Jarvis"** → ele escuta → o PC pensa → o iPhone responde
com a voz dele.

### As duas variações que valem a pena

- `falar: false` faz o **iPhone** responder — melhor de fone ou fora da sala.
- `falar: true` faz o **PC** responder em voz alta, com a voz do JARVIS, e o
  celular fica calado. Melhor quando você está na mesma sala.

## Passo 3 — Botões diretos (opcional, mas é o que você mais vai usar)

Para "ligar a TV" não é preciso acordar modelo nenhum. Um atalho separado,
só com **Obter Conteúdo de URL**:

- URL: `http://SEU_IP:8765/api/casa`
- Método: **POST**
- Cabeçalho: `x-jarvis-token` → *(token)*
- Corpo JSON: `verbo` (Texto) → `ligar`

Responde em milésimos de segundo, funciona com o Ollama descarregado, e pode
ir para a tela de início com ícone próprio. Verbos aceitos:

```
ligar        desligar        estado
mudo         tirar_mudo
volume_mais  volume_menos    volume_definir  (valor: 0-60)
canal_mais   canal_menos     canal_definir   (valor: número do canal)
ambilight_ligar             ambilight_desligar
abrir_app    (valor: "netflix", "youtube", ...)
```

Exemplo de corpo para o volume: `verbo` → `volume_definir`, `valor` → `20`.

## Passo 4 — Automações (sem tocar em nada)

No Atalhos → aba **Automação**:

- *Às 23:00* → executar atalho "Desligar TV"
- *Ao chegar em casa* → executar "Ligar TV"
- *Ao conectar ao CarPlay* → executar "Jarvis"

Desmarque "Perguntar Antes de Executar" para rodar em silêncio.

---

## Quando não funcionar

| Sintoma | Causa quase certa |
|---|---|
| "Não foi possível conectar" | iPhone em outro Wi-Fi, ou servidor em `127.0.0.1` |
| Erro 401 | token errado ou cabeçalho com nome trocado |
| Erro 503 | o servidor subiu, mas o assistente não |
| Responde vazio | o turno passou de 45 s — aumente `limite_s` no corpo JSON |
| Some depois de um tempo | o IP do PC mudou; fixe o IP no roteador |
