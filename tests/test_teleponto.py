"""Teleponto: a página /teleponto, a faixa no topo do ecrã e o alinhamento.

Nada abre janelas, navegador nem microfone: a faixa é lançada por um Popen
dublê, o navegador e a área de transferência são funções dublês. O
alinhamento em JavaScript é corrido pelo Node (quando existe) e comparado com
o de Python, caso a caso.
"""
from __future__ import annotations

import io
import json
import shutil
import subprocess

import pytest

from core import teleponto as tp
from core.teleponto import EstadoFaixa, alinhar, detectar, palavras
from core.tools import pedido_do_pc

GUIAO = ("Olá pessoal, hoje vou mostrar como montei o meu assistente de voz em casa, "
         "sem pagar nada e sem nuvem. Primeiro, o computador.")
R = palavras(GUIAO)

# (falado, posição antes, posição esperada depois)
CASOS = [
    ("olá pessoal hoje", 0, 3),
    ("hoje vou mostrar", 0, 5),                       # saltou "olá pessoal"
    ("vou mostrar como montei", 2, 7),
    ("assistente de voz em casa", 3, 14),             # saltou meia frase: 2+ palavras batem
    ("mostrar como monte o meu assistente", 3, 10),   # "monte" por "montei"
    ("de", 0, 0),                                     # uma palavra curta longe: não salta
    ("o meu", 5, 5),                                  # duas curtas a 3 de distância: não
    ("blá blá coisa", 4, 4),                          # improviso: fica onde está
    ("sem nuvem primeiro o computador", 0, 23),
]


# -------------------------------------------------------------- alinhamento
@pytest.mark.parametrize("falado,antes,depois", CASOS)
def test_alinhamento(falado, antes, depois):
    assert alinhar(R, palavras(falado), antes) == depois


def test_nunca_recua_e_para_no_fim():
    assert alinhar(R, palavras("olá pessoal"), 10) == 10
    assert alinhar(R, palavras("computador"), len(R)) == len(R)
    assert alinhar([], palavras("olá"), 0) == 0


def test_palavras_mantem_o_indice_do_ecra():
    """Um "—" no guião é uma palavra no ecrã: o índice tem de bater."""
    assert palavras("Olá — mundo!") == ["ola", "", "mundo"]


@pytest.mark.skipif(shutil.which("node") is None, reason="sem Node para correr o JS")
def test_o_javascript_alinha_igual_ao_python():
    from interfaces.teleponto import JS_ALINHAMENTO

    casos = [[f, a] for f, a, _ in CASOS] + [["vou mostrar como", 0], ["computador", 20]]
    codigo = (JS_ALINHAMENTO + "\nconst R = tpPalavras(%s);\nconst C = %s;\n"
              "console.log(JSON.stringify({r: R, p: C.map(([f, a]) => "
              "tpAlinhar(R, tpPalavras(f), a))}));" % (json.dumps(GUIAO), json.dumps(casos)))
    saida = subprocess.run(["node", "-e", codigo], capture_output=True, text=True,
                           encoding="utf-8", timeout=30)
    assert saida.returncode == 0, saida.stderr
    js = json.loads(saida.stdout)
    assert js["r"] == R
    assert js["p"] == [alinhar(R, palavras(f), a) for f, a in casos]


# ---------------------------------------------------------------- a página
def test_rota_teleponto_serve_a_pagina(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from interfaces import app as app_mod

    r = TestClient(app_mod.app, client=("127.0.0.1", 50000)).get(
        "/teleponto", headers={"host": "127.0.0.1:8765"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    html = r.text
    for pedaco in ('id="texto"', 'id="iniciar"', 'id="modo"', 'value="voz"',
                   'value="fixa"', 'id="espelhar"', 'id="idioma"', 'value="pt-BR"',
                   'value="pt-PT"', "webkitSpeechRecognition", "interimResults",
                   "localStorage", "requestFullscreen", "function tpAlinhar",
                   "nuvem do fornecedor do navegador"):
        assert pedaco in html, pedaco
    assert "__JS_ALINHAMENTO__" not in html
    # Autocontida: nada vindo da internet.
    assert "<script src" not in html and "https://" not in html


# ------------------------------------------------------------------- deteção
@pytest.mark.parametrize("fala,ordem", [
    ("abre o teleponto", "abrir"),
    ("Jarvis, inicia o teleponto", "abrir"),
    ("iniciar teleponto", "abrir"),
    ("teleprompter", "abrir"),
    ("abre o teleponto no navegador", "web"),
    ("abre a faixa do teleponto", "faixa"),
    ("abre o teleponto em faixa", "faixa"),
    ("para o teleponto", "parar"),
    ("fecha a faixa do teleponto", "parar"),
])
def test_detectar(fala, ordem):
    from core.generator import remover_vocativo

    assert detectar(remover_vocativo(fala)) == ordem


@pytest.mark.parametrize("fala", ["o que é um teleponto?", "abre o chrome", "para a música"])
def test_nao_e_teleponto(fala):
    assert detectar(fala) is None


def test_na_vps_o_teleponto_e_do_pc():
    assert pedido_do_pc("abre o teleponto") == "o teleponto"


# ------------------------------------------------------------- as ordens
class FaixaDuble:
    def __init__(self):
        self.aberta_com = None
        self.fechada = False
        self.ouvido = []

    @property
    def ativa(self):
        return self.aberta_com is not None and not self.fechada

    def abrir(self, texto, modo="voz"):
        self.aberta_com = (texto, modo)
        return True

    def ouvir(self, falado):
        self.ouvido.append(falado)
        return True

    def fechar(self):
        estava = self.ativa
        self.fechada = True
        return estava


def test_com_texto_copiado_abre_a_faixa():
    faixa, urls = FaixaDuble(), []
    frase = tp.executar("abrir", faixa, abrir_url=urls.append, ler_area=lambda: GUIAO)
    assert faixa.aberta_com == (GUIAO, "voz") and urls == []
    assert "topo do ecrã" in frase and "parar teleponto" in frase


def test_pela_siri_a_faixa_vai_a_velocidade_fixa():
    faixa = FaixaDuble()
    tp.executar("abrir", faixa, abrir_url=lambda u: True, ler_area=lambda: GUIAO,
                microfone=False)
    assert faixa.aberta_com == (GUIAO, "fixa")


def test_sem_texto_copiado_abre_a_pagina():
    faixa, urls = FaixaDuble(), []
    frase = tp.executar("abrir", faixa, abrir_url=lambda u: urls.append(u) or True,
                        ler_area=lambda: "olá")              # curto demais: não é guião
    assert urls == ["http://127.0.0.1:8765/teleponto"] and faixa.aberta_com is None
    assert frase.startswith("Abri o teleponto no navegador")


def test_pagina_mesmo_com_texto_copiado_quando_se_pede_o_navegador():
    faixa, urls = FaixaDuble(), []
    tp.executar("web", faixa, abrir_url=lambda u: urls.append(u) or True,
                ler_area=lambda: GUIAO)
    assert urls and faixa.aberta_com is None


def test_faixa_sem_texto_copiado_pede_para_copiar():
    faixa = FaixaDuble()
    frase = tp.executar("faixa", faixa, abrir_url=lambda u: pytest.fail("não"),
                        ler_area=lambda: None)
    assert "Copie" in frase and faixa.aberta_com is None


def test_porta_do_painel_por_variavel(monkeypatch):
    monkeypatch.setenv("JARVIS_PORTA", "9000")
    assert tp.url_da_pagina() == "http://127.0.0.1:9000/teleponto"


# ------------------------------------------------- a faixa (estado, sem Tk)
def test_faixa_por_voz_espera_a_primeira_frase_e_mede_o_ritmo():
    e = EstadoFaixa(GUIAO)
    e.avancar(5.0)
    assert e.pos == 0.0                                   # ninguém falou ainda
    assert e.ouvir("olá pessoal hoje vou mostrar", 1.0) == 5
    e.avancar(1.0)
    assert 7.0 <= e.pos <= 7.5                            # anda sozinha entre frases
    e.ouvir("como montei o meu assistente de voz", 4.0)  # corrige: 12 em 3 s
    assert e.pos == 12.0 and 2.2 < e.velocidade < 2.5
    e.avancar(30.0)                                       # calado há muito: tem teto
    assert e.pos <= 12 + e.velocidade * tp.FOLGA_SEM_VOZ_S + 1e-9


def test_faixa_velocidade_fixa_pausa_e_teclas():
    e = EstadoFaixa(GUIAO, modo="fixa", velocidade=2.0)
    e.avancar(1.5)
    assert e.pos == 3.0
    e.pausada = True
    e.avancar(10)
    assert e.pos == 3.0
    e.mover(-1)
    assert e.pos == 2.0
    e.acelerar(100)
    assert e.velocidade == tp.VEL_MAX
    e.pausada = False
    e.avancar(100)
    assert e.terminou


class ProcDuble:
    def __init__(self):
        self.stdin = io.BytesIO()
        self.vivo = True
        self.stdin.close = lambda: setattr(self, "vivo", False)

    def poll(self):
        return None if self.vivo else 0


def test_faixa_fala_com_o_processo_por_linhas_json():
    lancados = []

    def lancar(args, **kw):
        lancados.append((args, kw))
        return ProcDuble()

    f = tp.Faixa(lancar=lancar)
    assert f.abrir(GUIAO, modo="voz") and f.ativa
    args, kw = lancados[0]
    assert args[1:] == ["-m", "interfaces.faixa_teleponto"]
    assert kw["stdin"] == subprocess.PIPE
    assert kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = f._proc
    f.ouvir("olá pessoal")
    linhas = [json.loads(x) for x in proc.stdin.getvalue().decode("utf-8").splitlines()]
    assert linhas == [{"roteiro": GUIAO, "modo": "voz"}, {"falado": "olá pessoal"}]
    assert f.fechar() and not f.ativa and not proc.vivo
    assert not f.ouvir("depois de fechada")


def test_a_janela_da_faixa_importa_sem_abrir_nada():
    """O módulo da janela só toca no Tk quando a janela é criada."""
    import interfaces.faixa_teleponto as faixa_mod

    assert faixa_mod.WDA_EXCLUDEFROMCAPTURE == 0x11


# ------------------------------------------------------------ no assistente
def test_no_assistente_a_fala_vai_para_a_faixa_e_so_parar_e_ordem(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    a.teleponto_faixa = faixa = FaixaDuble()
    faixa.abrir(GUIAO)
    eventos = list(a.ask("olá pessoal, hoje vou mostrar que horas são"))
    assert faixa.ouvido == ["olá pessoal, hoje vou mostrar que horas são"]
    final = eventos[-1]
    assert final.kind == "done" and final.text == "" and final.timings["silencioso"] == 1.0
    final = [e for e in a.ask("Jarvis, para o teleponto") if e.kind == "done"][-1]
    assert final.text == "Teleponto fechado." and faixa.fechada
    assert a.llm.completou is False


def test_no_assistente_pela_siri_a_faixa_nao_engole_o_pedido(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    a.teleponto_faixa = faixa = FaixaDuble()
    faixa.abrir(GUIAO)
    a.modo_rapido = True
    final = [e for e in a.ask("que horas são?") if e.kind == "done"][-1]
    assert faixa.ouvido == [] and final.timings["modo"] == "relogio"


@pytest.mark.parametrize("frase", ["Ativar teleprompter", "ativa o teleponto",
                                    "podes abrir o teleprompter?"])
def test_ativar_e_pedido_educado_abrem(frase):
    """23/10, ao vivo: "Ativar teleprompter" ia ao modelo, que inventava
    um "Jarvis, reproduz" que não existe."""
    from core import teleponto

    assert teleponto.detectar(frase) == "abrir"
