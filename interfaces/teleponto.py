"""Página /teleponto: o guião em letras grandes, a seguir a voz.

Autocontida (HTML+CSS+JS numa string, como o painel em interfaces/app.py):
nada vem da internet, e o guião só existe no localStorage deste navegador.

A VOZ É DO NAVEGADOR (Web Speech API, Chrome/Edge): dá resultados parciais
várias vezes por segundo, por isso aqui o realce anda palavra a palavra. O
preço vai escrito no ecrã: no Chrome e no Edge o áudio é reconhecido na nuvem
do fornecedor do navegador. Quem não quiser, usa a velocidade fixa.

O alinhamento (JS_ALINHAMENTO) é a MESMA função de core/teleponto.py::alinhar,
traduzida linha a linha; tests/test_teleponto.py corre as duas (a de JS pelo
Node) com os mesmos casos, para não divergirem em silêncio.
"""
from __future__ import annotations

from core import teleponto as _tp

# Tudo o que o alinhamento usa, com os mesmos números do Python.
JS_ALINHAMENTO = r"""
const TP = {LIMIAR: %(LIMIAR)s, CAUDA: %(CAUDA)s, ADIANTE: %(ADIANTE)s, PERTO: %(PERTO)s,
  MINIMO_PERTO: %(MINIMO_PERTO)s, MINIMO_LONGE: %(MINIMO_LONGE)s,
  CUSTO_FALADA_EXTRA: %(CUSTO_FALADA_EXTRA)s, CUSTO_SALTADA: %(CUSTO_SALTADA)s,
  CUSTO_DISTANCIA: %(CUSTO_DISTANCIA)s};

function tpNormalizar(p) {
  return (p || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "")
    .replace(/[^a-z0-9]/g, "");
}
function tpPalavras(texto) {
  return (texto || "").split(/\s+/).filter(p => p.length).map(tpNormalizar);
}
function tpLevenshtein(a, b) {
  let ant = Array.from({length: b.length + 1}, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const at = [i];
    for (let j = 1; j <= b.length; j++)
      at.push(Math.min(ant[j] + 1, at[j - 1] + 1, ant[j - 1] + (a[i - 1] !== b[j - 1] ? 1 : 0)));
    ant = at;
  }
  return ant[b.length];
}
function tpSemelhanca(a, b) {
  if (!a || !b) return 0;
  if (a === b) return 1;
  if (Math.min(a.length, b.length) >= 4 && (a.startsWith(b) || b.startsWith(a))) return 0.85;
  return 1 - tpLevenshtein(a, b) / Math.max(a.length, b.length);
}
function tpPeso(p) { return p.length >= 4 ? 1 : 0.5; }

// A nova posição (índice da PRÓXIMA palavra a dizer). Nunca recua.
function tpAlinhar(roteiro, falado, pos, adiante, cauda) {
  adiante = adiante === undefined ? TP.ADIANTE : adiante;
  cauda = cauda === undefined ? TP.CAUDA : cauda;
  const t = falado.filter(p => p).slice(-cauda);
  const m = t.length, total = roteiro.length;
  if (!m || !total || pos >= total) return pos;
  const ini = Math.max(0, pos - 2 * cauda), fim = Math.min(total - 1, pos + adiante);
  const w = roteiro.slice(ini, fim + 1), n = w.length;
  const NADA = -Infinity;
  const dp = Array.from({length: m}, () => new Array(n).fill(NADA));
  for (let i = 0; i < m; i++) {
    for (let j = 0; j < n; j++) {
      const s = tpSemelhanca(t[i], w[j]);
      if (s < TP.LIMIAR) continue;
      let antes = 0;
      for (let i2 = 0; i2 < i; i2++) {
        const linha = dp[i2];
        for (let j2 = 0; j2 < j; j2++) {
          if (linha[j2] === NADA) continue;
          const v = linha[j2] - TP.CUSTO_FALADA_EXTRA * (i - i2 - 1) - TP.CUSTO_SALTADA * (j - j2 - 1);
          if (v > antes) antes = v;
        }
      }
      dp[i][j] = s * tpPeso(w[j]) + antes;
    }
  }
  let melhor = null, melhorV = NADA;
  for (let e = pos; e <= fim; e++) {
    const j = e - ini;
    let v = dp[m - 1][j];
    if (m >= 2 && dp[m - 2][j] - TP.CUSTO_FALADA_EXTRA > v) v = dp[m - 2][j] - TP.CUSTO_FALADA_EXTRA;
    if (v < (e - pos <= TP.PERTO ? TP.MINIMO_PERTO : TP.MINIMO_LONGE)) continue;
    v -= TP.CUSTO_DISTANCIA * (e - pos);
    if (v > melhorV) { melhor = e; melhorV = v; }
  }
  return melhor === null ? pos : melhor + 1;
}
""" % {nome: repr(getattr(_tp, nome)) for nome in (
    "LIMIAR", "CAUDA", "ADIANTE", "PERTO", "MINIMO_PERTO", "MINIMO_LONGE",
    "CUSTO_FALADA_EXTRA", "CUSTO_SALTADA", "CUSTO_DISTANCIA")}


PAGINA_TELEPONTO = r"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Teleponto · JARVIS</title>
<style>
:root{--bg:#000;--texto:#f2f6fa;--dito:#4a5560;--realce:#4fd6ff;--fraco:#7c8fa0;
  --painel:#0b1118;--borda:#1d2a38;--alerta:#e8b53a}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--texto);
  font:16px/1.4 "Segoe UI",system-ui,sans-serif}
#preparar{max-width:900px;margin:0 auto;padding:24px 16px}
h1{font-size:22px;margin:0 0 12px;color:var(--realce);letter-spacing:.04em}
textarea{width:100%;min-height:42vh;background:var(--painel);color:var(--texto);
  border:1px solid var(--borda);border-radius:8px;padding:14px;font:18px/1.5 inherit;resize:vertical}
.linha{display:flex;flex-wrap:wrap;gap:14px 22px;align-items:center;margin:14px 0}
label{color:var(--fraco)}
select,input[type=range]{accent-color:var(--realce)}
select{background:var(--painel);color:var(--texto);border:1px solid var(--borda);
  border-radius:6px;padding:6px}
button{background:var(--realce);color:#001018;border:0;border-radius:8px;
  padding:12px 26px;font-size:18px;font-weight:700;cursor:pointer}
button.sec{background:transparent;color:var(--texto);border:1px solid var(--borda);
  font-weight:400;padding:8px 14px;font-size:15px}
#privacidade{color:var(--fraco);font-size:13px;border-left:3px solid var(--alerta);
  padding:6px 10px;margin-top:18px}
#aviso{color:var(--alerta);min-height:1.4em}
#palco{display:none;position:fixed;inset:0;overflow:hidden;background:var(--bg)}
#rolo{position:absolute;left:0;right:0;overflow-y:auto;top:0;bottom:0;
  scrollbar-width:none;padding:38vh 6vw 70vh}
#rolo::-webkit-scrollbar{display:none}
#guiao{font-size:var(--tam,56px);line-height:1.35;font-weight:600;max-width:1400px;margin:0 auto}
#guiao span{transition:color .15s,background .15s;border-radius:6px;padding:0 .08em;cursor:pointer}
#guiao span.dito{color:var(--dito)}
#guiao span.atual{color:#001018;background:var(--realce)}
.espelho #guiao{transform:scaleX(-1)}
#marca{position:fixed;left:0;right:0;top:36vh;height:0;border-top:2px dashed rgba(79,214,255,.25);
  pointer-events:none}
#barra{position:fixed;left:0;right:0;bottom:0;display:flex;gap:10px;align-items:center;
  padding:10px 14px;background:rgba(5,8,13,.85);font-size:14px;color:var(--fraco);
  opacity:.25;transition:opacity .2s}
#barra:hover{opacity:1}
#estado{margin-right:auto}
#estado.ouvir::before{content:"● ";color:#2ecc71}
</style>
</head>
<body>
<section id="preparar">
  <h1>TELEPONTO</h1>
  <textarea id="texto" placeholder="Cole aqui o roteiro do vídeo…"></textarea>
  <div class="linha">
    <label>Modo
      <select id="modo">
        <option value="voz">Seguir a minha voz</option>
        <option value="fixa">Velocidade fixa (sem voz)</option>
      </select></label>
    <label>Idioma
      <select id="idioma">
        <option value="pt-BR">Português (Brasil)</option>
        <option value="pt-PT">Português (Portugal)</option>
      </select></label>
    <label>Letra <input id="tamanho" type="range" min="28" max="120" value="56"></label>
    <label>Velocidade <input id="velocidade" type="range" min="40" max="260" value="140">
      <span id="vel_txt">140</span> palavras/min</label>
    <label><input id="espelhar" type="checkbox"> Espelhar</label>
  </div>
  <div class="linha">
    <button id="iniciar">Iniciar</button>
    <span id="aviso"></span>
  </div>
  <p id="privacidade">Privacidade: o roteiro fica só neste computador (guardado
  neste navegador). O reconhecimento de voz é feito pelo navegador — no Chrome e no
  Edge o áudio pode ser enviado para a nuvem do fornecedor do navegador (Google ou
  Microsoft). Se não quiser, use a velocidade fixa.</p>
</section>

<section id="palco">
  <div id="rolo"><div id="guiao"></div></div>
  <div id="marca"></div>
  <div id="barra">
    <span id="estado">pronto</span>
    <span>espaço: pausa · ←/→: palavra · ↑/↓: velocidade · clique numa palavra: ir para ela · Esc: sair</span>
    <button class="sec" id="pausa">Pausa</button>
    <button class="sec" id="sair">Sair</button>
  </div>
</section>

<script>
__JS_ALINHAMENTO__

// ------------------------------------------------------------ guardar
const CHAVE = "jarvis.teleponto";
function ler() { try { return JSON.parse(localStorage.getItem(CHAVE) || "{}"); } catch (e) { return {}; } }
function gravar(dados) { try { localStorage.setItem(CHAVE, JSON.stringify(dados)); } catch (e) {} }

const $ = id => document.getElementById(id);
const campos = ["texto", "modo", "idioma", "tamanho", "velocidade"];
(function restaurar() {
  const d = ler();
  for (const c of campos) if (d[c] !== undefined) $(c).value = d[c];
  $("espelhar").checked = !!d.espelhar;
  $("vel_txt").textContent = $("velocidade").value;
})();
function guardarTudo() {
  const d = {};
  for (const c of campos) d[c] = $(c).value;
  d.espelhar = $("espelhar").checked;
  gravar(d);
}
for (const c of campos.concat(["espelhar"])) $(c).addEventListener("input", () => {
  $("vel_txt").textContent = $("velocidade").value;
  guardarTudo();
});

// ------------------------------------------------------------- estado
let spans = [], roteiro = [], pos = 0, pausado = false, modo = "voz";
let reconhecedor = null, ouvindo = false, ultimoQuadro = 0, posFixa = 0;

function montar(texto) {
  const g = $("guiao");
  g.innerHTML = "";
  spans = [];
  // Um <span> por palavra separada por espaço: o índice é o mesmo de tpPalavras.
  const partes = texto.split(/(\s+)/);
  for (const p of partes) {
    if (!p) continue;
    if (/^\s+$/.test(p)) {
      if (p.indexOf("\n") >= 0) {
        for (let k = 0; k < Math.min(2, (p.match(/\n/g) || []).length); k++)
          g.appendChild(document.createElement("br"));
      } else g.appendChild(document.createTextNode(" "));
      continue;
    }
    const s = document.createElement("span");
    s.textContent = p;
    s.dataset.i = spans.length;
    s.addEventListener("click", () => irPara(+s.dataset.i));
    spans.push(s);
    g.appendChild(s);
  }
  roteiro = spans.map(s => tpNormalizar(s.textContent));
}

function marcar() {
  const atual = Math.min(pos, spans.length - 1);
  for (let i = 0; i < spans.length; i++) {
    spans[i].classList.toggle("dito", i < atual);
    spans[i].classList.toggle("atual", i === atual);
  }
  const alvo = spans[atual];
  if (alvo && modo === "voz") {
    const rolo = $("rolo");
    const y = alvo.offsetTop - rolo.clientHeight * 0.36 + alvo.offsetHeight / 2;
    rolo.scrollTo({top: Math.max(0, y), behavior: "smooth"});
  }
}

function irPara(i) {
  pos = Math.max(0, Math.min(spans.length, i));
  if (modo === "fixa") {
    const rolo = $("rolo"), s = spans[Math.min(pos, spans.length - 1)];
    if (s) { posFixa = s.offsetTop - rolo.clientHeight * 0.36; rolo.scrollTop = posFixa; }
  }
  marcar();
}

function estado(texto, ouvir) {
  $("estado").textContent = texto;
  $("estado").classList.toggle("ouvir", !!ouvir);
}

// ----------------------------------------------------------------- voz
function ligarVoz() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    estado("este navegador não reconhece voz — use o Chrome ou o Edge, ou a velocidade fixa");
    return false;
  }
  reconhecedor = new SR();
  reconhecedor.lang = $("idioma").value;
  reconhecedor.continuous = true;
  reconhecedor.interimResults = true;
  reconhecedor.onresult = ev => {
    if (pausado) return;
    // A cauda do que foi dito nesta sessão (finais + parciais): o alinhamento
    // só precisa das últimas palavras.
    let texto = "";
    const ini = Math.max(0, ev.results.length - 3);
    for (let i = ini; i < ev.results.length; i++) texto += " " + ev.results[i][0].transcript;
    const novo = tpAlinhar(roteiro, tpPalavras(texto), pos);
    if (novo !== pos) { pos = novo; marcar(); }
    if (pos >= spans.length) estado("fim do roteiro");
  };
  reconhecedor.onerror = ev => {
    if (ev.error === "not-allowed" || ev.error === "service-not-allowed") {
      ouvindo = false;
      estado("microfone recusado — permita o microfone ou use a velocidade fixa");
    }
  };
  // O Chrome pára a escuta sozinho depois de um silêncio: recomeça.
  reconhecedor.onend = () => { if (ouvindo) { try { reconhecedor.start(); } catch (e) {} } };
  ouvindo = true;
  try { reconhecedor.start(); } catch (e) {}
  estado("a ouvir — comece a ler", true);
  return true;
}

function desligarVoz() {
  ouvindo = false;
  if (reconhecedor) { try { reconhecedor.stop(); } catch (e) {} }
  reconhecedor = null;
}

// -------------------------------------------------------- velocidade fixa
function quadro(t) {
  if ($("palco").style.display !== "block") return;
  const dt = ultimoQuadro ? (t - ultimoQuadro) / 1000 : 0;
  ultimoQuadro = t;
  if (modo === "fixa" && !pausado) {
    const rolo = $("rolo");
    // palavras/min -> px/s, com a altura de uma linha (~5 palavras por linha)
    const tam = parseFloat(getComputedStyle($("guiao")).fontSize) * 1.35;
    posFixa += (+$("velocidade").value / 60) / 5 * tam * dt;
    rolo.scrollTop = posFixa;
    // A palavra na linha de leitura fica realçada.
    const linhaY = rolo.scrollTop + rolo.clientHeight * 0.36;
    let i = pos;
    while (i < spans.length - 1 && spans[i + 1].offsetTop <= linhaY) i++;
    if (i !== pos) { pos = i; marcar(); }
  }
  requestAnimationFrame(quadro);
}

// ------------------------------------------------------------- comandos
function iniciar() {
  const texto = $("texto").value.trim();
  if (!texto) { $("aviso").textContent = "Cole primeiro o roteiro."; return; }
  guardarTudo();
  modo = $("modo").value;
  document.body.classList.toggle("espelho", $("espelhar").checked);
  $("guiao").style.setProperty("--tam", $("tamanho").value + "px");
  $("preparar").style.display = "none";
  $("palco").style.display = "block";
  montar(texto);
  pos = 0; posFixa = 0; pausado = false; ultimoQuadro = 0;
  $("rolo").scrollTop = 0;
  marcar();
  try { document.documentElement.requestFullscreen && document.documentElement.requestFullscreen(); } catch (e) {}
  if (modo === "voz") {
    if (!ligarVoz()) modo = "fixa";
  } else estado("velocidade fixa");
  requestAnimationFrame(quadro);
}

function pausar() {
  pausado = !pausado;
  $("pausa").textContent = pausado ? "Continuar" : "Pausa";
  estado(pausado ? "em pausa" : (modo === "voz" ? "a ouvir" : "velocidade fixa"),
         !pausado && modo === "voz");
}

function sair() {
  desligarVoz();
  $("palco").style.display = "none";
  $("preparar").style.display = "block";
  try { document.fullscreenElement && document.exitFullscreen(); } catch (e) {}
}

$("iniciar").addEventListener("click", iniciar);
$("pausa").addEventListener("click", pausar);
$("sair").addEventListener("click", sair);
document.addEventListener("keydown", ev => {
  if ($("palco").style.display !== "block") return;
  if (ev.key === " ") { ev.preventDefault(); pausar(); }
  else if (ev.key === "Escape") sair();
  else if (ev.key === "ArrowRight") irPara(pos + 1);
  else if (ev.key === "ArrowLeft") irPara(pos - 1);
  else if (ev.key === "ArrowUp" || ev.key === "ArrowDown") {
    ev.preventDefault();
    const v = $("velocidade");
    v.value = +v.value + (ev.key === "ArrowUp" ? 10 : -10);
    $("vel_txt").textContent = v.value;
    guardarTudo();
  }
});
</script>
</body>
</html>
""".replace("__JS_ALINHAMENTO__", JS_ALINHAMENTO)
