# -*- coding: utf-8 -*-
"""Página de configuração do celular, servida pelo próprio JARVIS.

POR QUE UMA PÁGINA E NÃO UM PARÁGRAFO NO README
    O que o Atalho do iPhone precisa é de dois valores compridos e sem sentido
    — um endereço e um token de 43 caracteres — digitados sem um erro. Ler do
    monitor e teclar no celular é a receita para o erro 401 que ninguém
    consegue diagnosticar. Aqui o celular abre a página e COPIA.

POR QUE ELA EXIGE O TOKEN NA URL
    A página mostra o token; logo, ela própria é segredo. Quem já tem o token
    não perde nada ao vê-lo de novo, e quem não tem não entra. O usuário pega
    o endereço completo uma vez, com `python jarvis.py celular`.
"""
from __future__ import annotations

from typing import Optional

ESTILO = """
:root { color-scheme: dark; }
* { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
body { margin: 0; padding: 20px 16px 48px; background: #0b0f14; color: #d7e3ee;
       font: 16px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
h1 { font-size: 22px; margin: 0 0 4px; color: #6fd3ff; letter-spacing: .5px; }
.sub { color: #7c8fa0; font-size: 14px; margin-bottom: 24px; }
.campo { background: #121a23; border: 1px solid #1e2b38; border-radius: 12px;
         padding: 12px 14px; margin: 10px 0 18px; }
.rotulo { font-size: 12px; text-transform: uppercase; letter-spacing: 1px;
          color: #7c8fa0; margin-bottom: 6px; }
.valor { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
         font-size: 14px; word-break: break-all; color: #e8f2fb; }
button { width: 100%; margin-top: 10px; padding: 11px; border-radius: 9px;
         border: 1px solid #2a6f8f; background: #143243; color: #9fe0ff;
         font-size: 15px; font-weight: 600; }
button:active { background: #1d4a5c; }
ol { padding-left: 20px; } li { margin-bottom: 14px; }
code { background: #121a23; border: 1px solid #1e2b38; border-radius: 5px;
       padding: 1px 6px; font-size: 13px; color: #b9e6ff; }
h2 { font-size: 16px; color: #6fd3ff; margin: 32px 0 10px;
     border-top: 1px solid #1e2b38; padding-top: 22px; }
.nota { background: #1a1410; border: 1px solid #3d2c18; border-radius: 10px;
        padding: 12px 14px; font-size: 14px; color: #e0c9a8; margin: 18px 0; }
"""

SCRIPT = """
// COPIAR NO IPHONE É MAIS CHATO DO QUE PARECE.
//
// 1. navigator.clipboard só existe em contexto seguro. Esta página é http
//    puro na rede local, então ele NUNCA está disponível aqui.
// 2. O truque clássico (textarea escondida + execCommand) falha no Safari do
//    iOS: com opacity:0 ou readOnly, o iOS se recusa a copiar, e o
//    `t.select()` sozinho não seleciona — lá é preciso setSelectionRange.
//
// Por isso há três camadas, da melhor para a que sempre funciona. A última é
// selecionar o texto na própria página: se nada mais der certo, o usuário faz
// "Copiar" no menu do iOS com o texto já selecionado, que é um toque a mais e
// nenhuma chance de erro.
function marcar(botao, texto) {
  const antes = botao.dataset.rotulo || botao.textContent;
  botao.dataset.rotulo = antes;
  botao.textContent = texto;
  setTimeout(() => botao.textContent = botao.dataset.rotulo, 1600);
}

function selecionar(el) {
  const faixa = document.createRange();
  faixa.selectNodeContents(el);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(faixa);
}

function copiar(id, botao) {
  const el = document.getElementById(id);
  const texto = el.textContent.trim();

  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(texto)
      .then(() => marcar(botao, 'copiado'))
      .catch(() => selecionar(el) || marcar(botao, 'toque e segure > Copiar'));
    return;
  }

  const t = document.createElement('textarea');
  t.value = texto;
  t.contentEditable = true;
  t.readOnly = false;
  // Fora da tela, mas NÃO invisível: o iOS ignora a cópia de elemento com
  // opacity 0. E font-size 16px evita o zoom automático do Safari.
  t.style.cssText = 'position:fixed;top:-1000px;left:0;font-size:16px;';
  document.body.appendChild(t);
  t.focus();
  t.setSelectionRange(0, 999999);
  let copiou = false;
  try { copiou = document.execCommand('copy'); } catch (e) { copiou = false; }
  document.body.removeChild(t);

  if (copiou) { marcar(botao, 'copiado'); }
  else { selecionar(el); marcar(botao, 'toque e segure > Copiar'); }
}

// Tocar no próprio valor seleciona tudo. Salva quem prefere o menu do iOS e
// quem caiu na camada em que a cópia automática não funciona.
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.valor').forEach(el => {
    el.addEventListener('click', () => selecionar(el));
  });
});
"""


def montar(ip: str, porta: int, token: str, aparelhos: list,
           nome_rede: str = "", fora_de_casa: str = "",
           servidor: Optional[bool] = None) -> str:
    """Monta a página. `nome_rede` é o nome mDNS, quando ele está no ar.

    PREFERIR O NOME AO IP não é capricho: o IP vem de DHCP e o Atalho do
    iPhone guarda a URL para sempre. No dia em que o roteador trocar o
    endereço, quem usou IP fica com um atalho morto e sem pista do motivo.
    """
    # Ordem de preferência: Tailscale (serve em casa e fora), nome local
    # (sobrevive a troca de IP, mas só em casa), IP (último recurso).
    # Num servidor (VPS) nada disto vale: jarvis.local é da rede de casa e o IP
    # visto aqui é o do proxy. O endereço é o domínio público, sem porta.
    from core.remoto import url_publica

    publica = url_publica(servidor)
    if publica:
        base = publica
        fora_de_casa = nome_rede = ""
    elif fora_de_casa:
        base = f"http://{fora_de_casa}:{porta}"
    elif nome_rede:
        base = f"http://{nome_rede}:{porta}"
    else:
        base = f"http://{ip}:{porta}"
    url_falar = f"{base}/api/falar"
    url_casa = f"{base}/api/casa"
    nome_tv = aparelhos[0]["nome"] if aparelhos else "TV da sala"
    if fora_de_casa:
        aviso_nome = (f'''<div class="nota">Estas URLs usam o <strong>Tailscale</strong>
  ({fora_de_casa}): funcionam em casa <em>e fora dela</em>, desde que a app
  Tailscale esteja ligada no iPhone. Em casa, sem Tailscale, use
  <code>{nome_rede or ip}</code>.</div>''')
    else:
        aviso_nome = ""
    aviso_nome = aviso_nome or ("" if not nome_rede else
                  f'''<div class="nota">Estas URLs usam <strong>{nome_rede}</strong>
  em vez do endereço numérico. O número pode mudar quando o roteador quiser;
  o nome não. Se algum dia falhar, troque por <code>{ip}</code>.</div>''')
    return f"""<!doctype html>
<html lang="pt"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>JARVIS no iPhone</title>
<style>{ESTILO}</style>
</head><body>

<h1>JARVIS no iPhone</h1>
<div class="sub">Toque para copiar cada valor. Não digite à mão.</div>
{aviso_nome}

<div class="campo">
  <div class="rotulo">URL — falar com o JARVIS</div>
  <div class="valor" id="u1">{url_falar}</div>
  <button onclick="copiar('u1', this)">copiar URL</button>
</div>

<div class="campo">
  <div class="rotulo">Token (cabeçalho x-jarvis-token)</div>
  <div class="valor" id="u2">{token}</div>
  <button onclick="copiar('u2', this)">copiar token</button>
</div>

<div class="campo">
  <div class="rotulo">URL — botão direto na {nome_tv}</div>
  <div class="valor" id="u3">{url_casa}</div>
  <button onclick="copiar('u3', this)">copiar URL</button>
</div>

<h2>Atalho &ldquo;Falar com Jarvis&rdquo; (pela Siri)</h2>
<ol>
  <li>Abra <strong>Atalhos</strong> &rarr; <strong>+</strong>.</li>
  <li>Adicione <strong>Pedir Entrada</strong>, tipo <em>Texto</em>, pergunta
      &ldquo;Diga&rdquo;.<br>
      <span style="color:#e0c9a8">Não use &ldquo;Ditar Texto&rdquo;: chamado
      pela Siri, ele disputa o microfone com ela e dá
      &ldquo;Ocorreu um erro&rdquo;.</span></li>
  <li>Adicione <strong>Obter Conteúdo de URL</strong>. Cole a primeira URL.</li>
  <li>Toque em <em>Mostrar Mais</em>:
      <br>Método: <code>POST</code>
      <br>Cabeçalhos: <code>x-jarvis-token</code> &rarr; cole o token
      <br>Corpo: <strong>JSON</strong>, com quatro campos:
      <br><code>texto</code> (Texto) &rarr; <em>Entrada Fornecida</em>
      <br><code>falar</code> (Booleano) &rarr; <code>false</code>
      <br><code>rapido</code> (Booleano) &rarr; <code>true</code>
      <br><code>limite_s</code> (Número) &rarr; <code>8</code>
      <br><span style="color:#e0c9a8">&ldquo;rapido&rdquo; responde curto e sem ir
      à internet; &ldquo;limite_s&rdquo; garante que a Siri recebe sempre
      alguma coisa antes de desistir.</span></li>
  <li>Adicione <strong>Obter Valor do Dicionário</strong>, chave
      <code>texto</code>.</li>
  <li>Adicione <strong>Mostrar Resultado</strong> com esse valor — a Siri
      lê-o com a voz dela.</li>
  <li>Chame o atalho <strong>Falar com Jarvis</strong>.</li>
</ol>
<div class="nota">O nome do atalho <em>é</em> o comando de voz: diga
  <strong>&ldquo;E aí Siri, falar com Jarvis&rdquo;</strong>. Nomes de uma só
  palavra tendem a ser confundidos com contactos.</div>

<h2>Atalho &ldquo;Ligar TV&rdquo; (um toque)</h2>
<ol>
  <li>Novo atalho, só com <strong>Obter Conteúdo de URL</strong>.</li>
  <li>Cole a terceira URL. Método <code>POST</code>, mesmo cabeçalho do token.</li>
  <li>Corpo <strong>JSON</strong>: <code>verbo</code> (Texto) &rarr;
      <code>ligar</code></li>
  <li>Guarde e adicione à tela de início.</li>
</ol>
<p style="font-size:14px;color:#7c8fa0">Outros verbos: <code>desligar</code>,
<code>estado</code>, <code>mudo</code>, <code>tirar_mudo</code>,
<code>volume_mais</code>, <code>volume_menos</code>,
<code>volume_definir</code> (com <code>valor</code> 0&ndash;60),
<code>canal_mais</code>, <code>canal_menos</code>,
<code>ambilight_ligar</code>, <code>ambilight_desligar</code>.</p>

<script>{SCRIPT}</script>
</body></html>"""
