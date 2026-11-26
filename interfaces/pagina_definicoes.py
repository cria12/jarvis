"""A página /definicoes do painel: definições e verificação do sistema.

Autocontida (sem CDN nem ficheiros à parte), como o teleponto: o JARVIS é
para funcionar sem internet, e o painel também. Fala só com a própria API:
GET/POST /api/definicoes e POST /api/verificacao (ver interfaces/app.py).

Manda só o que MUDOU: um "gravar" com tudo regravaria no ficheiro de
sobreposição campos que nunca se tocaram, e o config.yaml deixava de valer
para eles sem ninguém ter escolhido isso.
"""

PAGINA_DEFINICOES = r"""<!doctype html>
<html lang="pt">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>JARVIS · Definições</title>
<style>
:root{
  --bg:#050a12; --painel:#080f1c; --painel2:#0b1524; --borda:#12293f;
  --texto:#d2e6f5; --fraco:#6d8aa3; --ciano:#2ea8d5; --ciano-forte:#4fd6ff;
  --ok:#2ecc71; --alerta:#e8b53a; --erro:#e0555a;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--texto);
  font:14px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:12px;
  padding:10px 16px;background:var(--painel);border-bottom:1px solid var(--borda)}
header h1{margin:0;font-size:15px;letter-spacing:.2em;color:var(--ciano-forte);font-weight:700}
header a{color:var(--ciano);text-decoration:none;font-size:13px}
header .espaco{flex:1}
main{max-width:820px;margin:0 auto;padding:16px}
section{background:var(--painel);border:1px solid var(--borda);border-radius:6px;
  padding:14px 16px;margin:0 0 14px}
section h2{margin:0 0 4px;font-size:14px;letter-spacing:.12em;text-transform:uppercase;
  color:var(--ciano-forte)}
section p.nota{margin:0 0 10px;color:var(--fraco);font-size:12.5px}
.campo{display:grid;grid-template-columns:minmax(150px,240px) 1fr;gap:6px 14px;
  align-items:center;padding:7px 0;border-top:1px solid rgba(18,41,63,.6)}
.campo:first-of-type{border-top:0}
.campo label.rot{color:var(--texto)}
.campo .ctl{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.selo{font-size:11px;color:var(--alerta);border:1px solid #5a4716;border-radius:3px;padding:0 5px}
.selo a{color:var(--alerta);margin-left:4px}
input[type=text],input[type=number],select{background:var(--painel2);color:var(--texto);
  border:1px solid var(--borda);border-radius:4px;padding:5px 8px;font:inherit;min-width:0}
input[type=text]{width:100%}
input[type=color]{width:44px;height:30px;padding:0;border:1px solid var(--borda);
  border-radius:4px;background:none;cursor:pointer}
input[type=range]{width:200px;accent-color:var(--ciano)}
input[type=checkbox]{width:18px;height:18px;accent-color:var(--ciano)}
.mapa{width:100%}
.mapa .linha{display:grid;grid-template-columns:1fr auto 2fr auto;gap:6px;margin:0 0 6px;align-items:center}
.mapa .seta{color:var(--fraco)}
button{background:#0f2a40;color:var(--ciano-forte);border:1px solid #1d4a6b;border-radius:4px;
  padding:6px 12px;font:inherit;cursor:pointer}
button:hover{background:#163a57}
button.mini{padding:2px 8px;font-size:12px}
button.principal{background:#145a3a;border-color:#1f7a50;color:#d8ffe9;font-weight:600}
button:disabled{opacity:.5;cursor:default}
#barra{position:sticky;bottom:0;background:var(--painel);border-top:1px solid var(--borda);
  padding:10px 16px;display:flex;gap:12px;align-items:center;flex-wrap:wrap;justify-content:center}
#msg{font-size:13px;max-width:560px}
#msg.ok{color:var(--ok)} #msg.erro{color:var(--erro)} #msg.aviso{color:var(--alerta)}
.erro-campo{color:var(--erro);font-size:12px;grid-column:2}
#previa{display:flex;justify-content:center;padding:6px 0 10px}
.info{color:var(--fraco)}
.info b{color:var(--texto)}
#verif ul{list-style:none;margin:10px 0 0;padding:0}
#verif li{display:grid;grid-template-columns:28px 1fr;gap:2px 8px;padding:7px 0;
  border-top:1px solid rgba(18,41,63,.6)}
#verif li .ic{font-size:17px;line-height:1.3}
#verif li .nome{font-weight:600}
#verif li .det{color:var(--fraco);font-size:12.5px;grid-column:2}
#verif li .acao{color:var(--alerta);font-size:12.5px;grid-column:2}
#verif li .acao::before{content:"→ "}
#verif .resumo{margin-top:8px;color:var(--fraco)}
@media (max-width:560px){
  .campo{grid-template-columns:1fr}
  .erro-campo{grid-column:1}
  .mapa .linha{grid-template-columns:1fr auto}
  .mapa .linha .seta{display:none}
}
</style>
</head>
<body>
<header>
  <a href="/">← painel</a>
  <h1>DEFINIÇÕES</h1>
  <span class="espaco"></span>
  <a href="#verif">verificação do sistema ↓</a>
</header>
<main>
  <div id="aviso-vps" class="info" hidden style="margin:0 0 12px">
    Esta é a <b>VPS</b> (modo servidor): pílula, teclas, palmas e microfone são do PC —
    mudá-las aqui só vale para este servidor, que não as usa.
  </div>
  <div id="aviso-ficheiro" class="info" hidden style="margin:0 0 12px;color:var(--alerta)"></div>
  <div id="secoes"><p class="info">A carregar…</p></div>

  <section id="verif">
    <h2>Verificação do sistema</h2>
    <p class="nota">Testes rápidos ao JARVIS que está a correr: microfone, Whisper, IA, voz,
      pílula, teclas, ponte, catálogo, Claude Code, OCR e automação de interface.
      Demora até uns 15 segundos.</p>
    <button id="btn-verificar" onclick="verificar()">Verificar agora</button>
    <div id="verif-saida"></div>
  </section>
</main>
<div id="barra">
  <span id="msg"></span>
  <button id="btn-descartar" onclick="carregar()">Descartar</button>
  <button id="btn-gravar" class="principal" onclick="gravar()">Gravar</button>
</div>

<script>
"use strict";
let ESTADO = null;          // a última resposta do GET (valores em uso)
const MODIFICADO = {};      // "secao.campo" -> valor novo

const SECOES = [
  {id:"pilula", titulo:"Pílula", nota:"A pílula no topo do ecrã. Ao gravar, ela fecha e abre de novo com as cores novas.",
   campos:["habilitada","cor_pilula","cor_olhos","acessorio","acessorio_musica","posicao","opacidade","esconder_em_ecra_inteiro","musica"]},
  {id:"atalhos", titulo:"Teclas de falar", nota:"Segure a tecla e fale: comando (sem dizer \"Jarvis\") ou ditado (colado na janela em foco ao largar). \"(nenhuma)\" desliga aquele modo.",
   campos:["habilitados","comando","ditado","som"]},
  {id:"atalhos", titulo:"Ditado", nota:"Exato = como o Whisper ouviu · Limpo = sem hesitações, com pontuação ditada · Polido = o limpo + o modelo local a acertar pontuação e acentos (se falhar ou demorar, fica o limpo). Dados pessoais (email, morada) ficam melhor em data/ditado.yaml.",
   campos:["nivel","dicionario","snippets"]},
  {id:"palmas", titulo:"Palmas", nota:"Duas palmas rápidas = chegada. Dispara sem querer? Desça para 0,3. Não ouve as suas palmas? Suba para 0,7.",
   campos:["habilitado","sensibilidade"]},
  {id:"audio", titulo:"Palavra de ativação", nota:"", campos:["stt_dica"], extra:"palavra"},
  {id:"historico", titulo:"Histórico de conversa", nota:"Os fatos da memória (\"lembra-te que…\") não são apagados pela retenção — só as conversas e os resumos delas. Pergunte \"o que falámos hoje?\" ou \"resume a conversa de ontem\".",
   campos:["retencao_dias","resumos","resumo_apos_min"]},
];
const NOMES_OPCOES = {
  "":"(nenhum)", oculos:"óculos", oculos_sol:"óculos de sol", auscultadores:"auscultadores", laco:"laço",
  topo:"topo, ao centro", topo_esquerda:"topo, à esquerda", topo_direita:"topo, à direita", baixo:"em baixo",
  exato:"exato", limpo:"limpo", polido:"polido",
};

function el(tag, attrs, ...filhos){
  const e = document.createElement(tag);
  for (const [k,v] of Object.entries(attrs||{})){
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null) e.setAttribute(k, v);
  }
  for (const f of filhos){ if (f !== null && f !== undefined) e.append(f); }
  return e;
}

function atual(sec, campo){
  const k = sec + "." + campo;
  return (k in MODIFICADO) ? MODIFICADO[k] : ESTADO.valores[sec][campo];
}

function mudar(sec, campo, valor){
  const k = sec + "." + campo;
  const original = ESTADO.valores[sec][campo];
  if (JSON.stringify(valor) === JSON.stringify(original)) delete MODIFICADO[k];
  else MODIFICADO[k] = valor;
  atualizarBarra();
  if (sec === "pilula") desenharPrevia();
}

function atualizarBarra(){
  const n = Object.keys(MODIFICADO).length;
  document.getElementById("btn-gravar").disabled = n === 0;
  document.getElementById("btn-descartar").disabled = n === 0;
  if (n) mensagem(n + (n === 1 ? " mudança por gravar" : " mudanças por gravar"), "aviso");
}

function mensagem(texto, tipo){
  const m = document.getElementById("msg");
  m.textContent = texto; m.className = tipo || "";
}

function nomeTecla(t){ return t ? t.replace(/_/g, " ") : "(nenhuma)"; }

function controlo(sec, campo, meta){
  const v = atual(sec, campo);
  const tipo = meta.tipo;
  if (tipo === "bool"){
    return el("input", {type:"checkbox", id:`c-${sec}-${campo}`, ...(v ? {checked:""} : {}),
                        onchange:e => mudar(sec, campo, e.target.checked)});
  }
  if (tipo === "cor"){
    const texto = el("input", {type:"text", value:v, size:"8", style:"width:96px",
                               onchange:e => { mudar(sec, campo, e.target.value.trim()); cor.value = e.target.value.trim(); }});
    const cor = el("input", {type:"color", value:(v.length === 4 ? "#" + [...v.slice(1)].map(c => c + c).join("") : v),
                             oninput:e => { texto.value = e.target.value.toUpperCase(); mudar(sec, campo, e.target.value.toUpperCase()); }});
    return el("span", {class:"ctl"}, cor, texto);
  }
  if (tipo === "escolha"){
    const s = el("select", {onchange:e => mudar(sec, campo, e.target.value)});
    for (const o of meta.opcoes){
      const rot = sec === "atalhos" && (campo === "comando" || campo === "ditado") ? nomeTecla(o) : (NOMES_OPCOES[o] ?? o);
      s.append(el("option", {value:o, ...(o === v ? {selected:""} : {})}, rot));
    }
    return s;
  }
  if (tipo === "numero" && meta.max <= 1.0001){
    const saida = el("span", {class:"info"}, Number(v).toFixed(2).replace(".", ","));
    const r = el("input", {type:"range", min:meta.min, max:meta.max, step:meta.passo || 0.05, value:v,
                           oninput:e => { saida.textContent = Number(e.target.value).toFixed(2).replace(".", ",");
                                          mudar(sec, campo, Number(e.target.value)); }});
    return el("span", {class:"ctl"}, r, saida);
  }
  if (tipo === "numero" || tipo === "inteiro"){
    return el("input", {type:"number", min:meta.min, max:meta.max, step:meta.passo || 1, value:v, style:"width:110px",
                        onchange:e => mudar(sec, campo, tipo === "inteiro" ? parseInt(e.target.value || "0", 10)
                                                                           : Number(e.target.value))});
  }
  if (tipo === "mapa") return editorMapa(sec, campo, v || {});
  return el("input", {type:"text", value:v || "", onchange:e => mudar(sec, campo, e.target.value)});
}

function editorMapa(sec, campo, mapa){
  const caixa = el("div", {class:"mapa"});
  const linhas = Object.entries(mapa);
  const ler = () => {
    const novo = {};
    for (const l of caixa.querySelectorAll(".linha")){
      const [a, b] = l.querySelectorAll("input");
      if (a.value.trim() && b.value.trim()) novo[a.value.trim()] = b.value.trim();
    }
    mudar(sec, campo, novo);
  };
  const linha = (k, v) => {
    const l = el("div", {class:"linha"},
      el("input", {type:"text", value:k, placeholder: campo === "snippets" ? "nome (ex.: meu email)" : "ouvido",
                   oninput:ler}),
      el("span", {class:"seta"}, "→"),
      el("input", {type:"text", value:v, placeholder: campo === "snippets" ? "texto colado" : "escrito", oninput:ler}),
      el("button", {class:"mini", type:"button", title:"remover",
                    onclick:() => { l.remove(); ler(); }}, "✕"));
    return l;
  };
  for (const [k, v] of linhas) caixa.append(linha(k, v));
  caixa.append(el("button", {class:"mini", type:"button",
                             onclick:e => { e.target.before(linha("", "")); }}, "+ acrescentar"));
  return caixa;
}

function desenharSecoes(){
  const raiz = document.getElementById("secoes");
  raiz.innerHTML = "";
  for (const s of SECOES){
    const sec = el("section", {id:"s-" + s.titulo.toLowerCase().replace(/\s+/g, "-")},
                   el("h2", {}, s.titulo));
    if (s.nota) sec.append(el("p", {class:"nota"}, s.nota));
    if (s.extra === "palavra"){
      sec.append(el("p", {class:"nota"}, "A palavra de ativação é ",
        el("b", {}, "\"" + ESTADO.palavra_ativacao + "\""),
        " e está fixa no código (os comandos reconhecem-na pelo nome). O que se ajusta é a dica do " +
        "reconhecimento: as palavras que o Whisper deve esperar. Sem \"Jarvis\" nela, ele ouve \"a visita\"."));
    }
    if (s.id === "pilula") sec.append(el("div", {id:"previa"}));
    for (const c of s.campos){
      const meta = ESTADO.campos[s.id][c];
      const k = s.id + "." + c;
      const rot = el("label", {class:"rot", for:`c-${s.id}-${c}`}, meta.rotulo);
      const ctl = el("div", {class:"ctl"}, controlo(s.id, c, meta));
      if (ESTADO.sobrepostos.includes(k)){
        ctl.append(el("span", {class:"selo", title:"Gravado pelo painel, por cima do config.yaml"},
          "do painel", el("a", {href:"#", onclick:e => { e.preventDefault(); repor(k); }}, "repor")));
      }
      sec.append(el("div", {class:"campo", id:"campo-" + k.replace(".", "-")}, rot, ctl));
    }
    raiz.append(sec);
  }
  // Bom dia: só informativo (a hora é uma variável de ambiente da VPS).
  const bd = ESTADO.bom_dia;
  raiz.append(el("section", {}, el("h2", {}, "Bom dia no WhatsApp"),
    el("p", {class:"nota"}, bd.aqui
      ? (bd.hora ? `Marcado para as ${bd.hora}. ` : "Desligado. ")
      : "O bom dia corre na VPS, não neste PC. ",
      "A hora é a variável ", el("b", {}, "JARVIS_BOM_DIA"),
      " no Easypanel (ex.: 08:00; 0 desliga) — muda-se lá e vale no próximo deploy.")));
  desenharPrevia();
}

function desenharPrevia(){
  const caixa = document.getElementById("previa");
  if (!caixa) return;
  const p = k => atual("pilula", k);
  const cp = p("cor_pilula"), co = p("cor_olhos"), ac = p("acessorio");
  let enfeite = "";
  if (ac === "oculos" || ac === "oculos_sol"){
    const fill = ac === "oculos_sol" ? co : "none";
    enfeite = `<g stroke="${co}" stroke-width="2" fill="${fill}" fill-opacity=".55">
      <rect x="47" y="13" width="26" height="20" rx="7"/><rect x="87" y="13" width="26" height="20" rx="7"/>
      <line x1="73" y1="21" x2="87" y2="21"/></g>`;
  } else if (ac === "auscultadores"){
    enfeite = `<g stroke="${co}" stroke-width="3" fill="none"><path d="M40 30 Q80 -14 120 30"/></g>
      <rect x="34" y="24" width="9" height="14" rx="3" fill="${co}"/><rect x="117" y="24" width="9" height="14" rx="3" fill="${co}"/>`;
  } else if (ac === "laco"){
    enfeite = `<g fill="${co}"><path d="M106 6 l10 6 -10 6z"/><path d="M126 6 l-10 6 10 6z"/><circle cx="116" cy="12" r="3"/></g>`;
  }
  const alfa = Number(p("opacidade") || 1);
  caixa.innerHTML = `<svg width="200" height="56" viewBox="0 0 160 46" role="img" aria-label="pré-visualização da pílula">
    <rect x="20" y="4" width="120" height="38" rx="19" fill="${cp}" fill-opacity="${alfa}" stroke="#1d3a55"/>
    <rect x="56" y="14" width="10" height="18" rx="5" fill="${co}"/>
    <rect x="94" y="14" width="10" height="18" rx="5" fill="${co}"/>${enfeite}</svg>`;
}

async function carregar(){
  for (const k of Object.keys(MODIFICADO)) delete MODIFICADO[k];
  try{
    const r = await fetch("/api/definicoes", {headers:{"accept":"application/json"}});
    const d = await r.json();
    if (!d.ok) throw new Error(d.erro || r.status);
    ESTADO = d;
  }catch(e){
    document.getElementById("secoes").innerHTML = "";
    mensagem("Não consegui ler as definições: " + e.message, "erro");
    return;
  }
  document.getElementById("aviso-vps").hidden = !ESTADO.vps;
  const av = document.getElementById("aviso-ficheiro");
  const problemas = [ESTADO.erro_ficheiro, ...ESTADO.ignorados].filter(Boolean);
  av.hidden = !problemas.length;
  av.textContent = problemas.length ? "Atenção: " + problemas.join("; ") : "";
  desenharSecoes();
  atualizarBarra();
  if (!Object.keys(MODIFICADO).length) mensagem("");
}

function explicar(d){
  const partes = [];
  if (d.aplicado && d.aplicado.length) partes.push("a valer já: " + d.aplicado.join(", "));
  if (d.reiniciar && d.reiniciar.length) partes.push("pede reiniciar o JARVIS: " + d.reiniciar.join(", "));
  return partes.join(" · ");
}

async function enviar(corpo){
  document.getElementById("btn-gravar").disabled = true;
  document.querySelectorAll(".erro-campo").forEach(e => e.remove());
  let d;
  try{
    const r = await fetch("/api/definicoes", {method:"POST", headers:{"content-type":"application/json"},
                                              body:JSON.stringify(corpo)});
    d = await r.json();
  }catch(e){ mensagem("Falhou: " + e.message, "erro"); atualizarBarra(); return; }
  if (!d.ok){
    const erros = d.erros || {};
    for (const [k, m] of Object.entries(erros)){
      const c = document.getElementById("campo-" + k.replace(".", "-"));
      if (c) c.append(el("div", {class:"erro-campo"}, m));
    }
    mensagem(d.erro || ("Nada gravado: " + Object.entries(erros).map(([k, m]) => `${k}: ${m}`).join("; ")), "erro");
    atualizarBarra();
    return;
  }
  for (const k of Object.keys(MODIFICADO)) delete MODIFICADO[k];
  ESTADO = d;
  desenharSecoes();
  atualizarBarra();
  mensagem("Gravado. " + explicar(d), d.reiniciar && d.reiniciar.length ? "aviso" : "ok");
}

function gravar(){
  const mudar = {};
  for (const [k, v] of Object.entries(MODIFICADO)){
    const [s, c] = k.split(".");
    (mudar[s] = mudar[s] || {})[c] = v;
  }
  enviar({mudar});
}

function repor(chave){
  if (!confirm(`Voltar "${chave}" ao valor do config.yaml?`)) return;
  delete MODIFICADO[chave];
  enviar({repor:[chave]});
}

const ICONE = {ok:"✅", erro:"❌", aviso:"⚠️", pulado:"➖"};
async function verificar(){
  const b = document.getElementById("btn-verificar");
  const saida = document.getElementById("verif-saida");
  b.disabled = true; b.textContent = "A verificar…";
  saida.innerHTML = "";
  try{
    const r = await fetch("/api/verificacao", {method:"POST", headers:{"content-type":"application/json"}, body:"{}"});
    const d = await r.json();
    if (!d.ok) throw new Error(d.erro || r.status);
    const ul = el("ul");
    for (const i of d.itens){
      const li = el("li", {}, el("span", {class:"ic", title:i.estado}, ICONE[i.estado] || "?"),
                     el("span", {class:"nome"}, i.nome));
      if (i.detalhe) li.append(el("span", {class:"det"}, i.detalhe));
      if (i.acao && (i.estado === "erro" || i.estado === "aviso")) li.append(el("span", {class:"acao"}, i.acao));
      ul.append(li);
    }
    const rs = d.resumo;
    saida.append(ul, el("div", {class:"resumo"},
      `${rs.ok} ✅ · ${rs.aviso} ⚠️ · ${rs.erro} ❌ · ${rs.pulado} não se aplicam`));
  }catch(e){
    saida.append(el("p", {class:"info", style:"color:var(--erro)"}, "A verificação falhou: " + e.message));
  }
  b.disabled = false; b.textContent = "Verificar de novo";
}

window.addEventListener("beforeunload", e => {
  if (Object.keys(MODIFICADO).length){ e.preventDefault(); e.returnValue = ""; }
});
carregar();
</script>
</body>
</html>
"""
