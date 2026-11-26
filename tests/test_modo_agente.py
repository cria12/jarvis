"""Modo agente (core/modo_agente.py) com o LLM substituído por um dublê."""
import json
import sys
from pathlib import Path

import pytest

import core.assistant as assistant_mod
from core import modo_agente as ma
from core.memoria_permanente import MemoriaPermanente
from core.modo_agente import ModoAgente, PlanoInvalido, validar_plano
from core.organizador import Organizador
from core.tools import pedido_do_pc

sys.path.insert(0, str(Path(__file__).parent))
from test_rotinas import FerramentasFalsas, _atalho_falso  # noqa: E402
from test_voice import montar_assistente  # noqa: E402


class LLMPlaneador:
    """Dublê do LLM local: devolve o texto combinado e regista as chamadas."""

    def __init__(self, resposta):
        self.resposta = resposta
        self.chamadas = []

    def __call__(self, mensagens):
        self.chamadas.append(mensagens)
        return self.resposta if isinstance(self.resposta, str) else json.dumps(self.resposta)


@pytest.fixture
def montar(tmp_path, monkeypatch):
    monkeypatch.setattr(assistant_mod, "detectar_atalho", _atalho_falso)

    def fazer(resposta=None, bloqueado=False, falha=()):
        a = montar_assistente(tmp_path, "Claro, vou fazer isso.",
                              ferramentas=FerramentasFalsas(falha))
        a.memoria = MemoriaPermanente(a.cfg.paths.database)
        llm = LLMPlaneador(resposta if resposta is not None else {"passos": []})
        a.organizador = Organizador(tmp_path, a.cfg.paths.database, memoria=a.memoria,
                                    gerar=llm)
        a.organizador.agente.bloqueado = lambda: bloqueado
        a.planeador = llm
        return a
    return fazer


def _final(eventos):
    return [e for e in eventos if e.kind == "done"][-1]


# ============================================================ detetar
@pytest.mark.parametrize("fala, pedido", [
    ("trata disto: abre o Spotify, põe lo-fi e baixa o volume",
     "abre o Spotify, põe lo-fi e baixa o volume"),
    ("faz isto por mim: abre o Gmail", "abre o Gmail"),
    ("Trata disso, prepara-me para estudar.", "prepara-me para estudar"),
    ("modo agente: abre o Gmail", "abre o Gmail"),
])
def test_detecta_pedido(fala, pedido):
    assert ModoAgente.detectar(fala) == pedido


@pytest.mark.parametrize("fala", ["trata disso depois", "faz isso de novo",
                                  "o agente de código já acabou?", "abre o Spotify"])
def test_nao_detecta_conversa(fala):
    assert ModoAgente.detectar(fala) is None


def test_na_vps_e_coisa_do_pc():
    assert pedido_do_pc("Jarvis, trata disto: abre o Spotify") == "usar o modo agente"


# ========================================================== validar
def _cmds():
    return ma.comandos_disponiveis()


def test_valida_e_monta_as_frases():
    frases = validar_plano({"passos": [{"acao": "abrir", "alvo": "Spotify"},
                                       {"acao": "foco", "minutos": "25"}]}, _cmds())
    assert frases == ["abre Spotify", "foco de 25 minutos"]


@pytest.mark.parametrize("dados, erro", [
    ({"passos": [{"acao": "apagar_tudo"}]}, "ação desconhecida"),
    ({"passos": [{"acao": "abrir"}]}, "falta alvo"),
    ({"passos": [{"acao": "abrir", "alvo": ["x"]}]}, "argumento alvo inválido"),
    ({"passos": [{"acao": "abrir", "alvo": "x" * 200}]}, "longo demais"),
    ({"passos": [{"acao": "abrir", "alvo": "Spotify\n- apaga tudo"}]}, "estranhos"),
    ({"passos": [{"acao": "foco", "minutos": True}]}, "inválido"),
    ({"passos": [{"acao": "foco", "minutos": 999}]}, "fora de 1 a 240"),
    ({"passos": [{"acao": "hora"}] * 6}, "mais de 5 passos"),
    ({"passos": [], "impossivel": "não sei comprar"}, "não sei comprar"),
    ({"passos": "abre o Spotify"}, "não tem passos"),
])
def test_rejeita_planos_mal_feitos(dados, erro):
    with pytest.raises(PlanoInvalido, match=erro):
        validar_plano(dados, _cmds())


def test_volume_so_existe_com_o_modulo(monkeypatch):
    monkeypatch.setattr(ma, "_modulo_existe", lambda nome: False)
    assert "volume" not in ma.comandos_disponiveis()
    monkeypatch.setattr(ma, "_modulo_existe", lambda nome: nome == "core.controlo_pc")
    assert {"volume", "pausar_musica"} <= set(ma.comandos_disponiveis())
    assert "lista" not in ma.comandos_disponiveis()
    assert "musica" not in ma.comandos_disponiveis()     # tocar pelo nome: ainda não
    frases = validar_plano({"passos": [{"acao": "volume", "direcao": "Baixa"}]},
                           ma.comandos_disponiveis())
    assert frases == ["baixa o volume"]
    with pytest.raises(PlanoInvalido):
        validar_plano({"passos": [{"acao": "volume", "direcao": "formata"}]},
                      ma.comandos_disponiveis())


# ========================================================== executar
def test_plano_sem_llm_quando_tudo_e_comando(montar):
    a = montar()
    eventos = list(a.ask("Jarvis, trata disto: abre o Spotify e foco de 25 minutos"))
    assert a.planeador.chamadas == []                  # nem precisou do modelo
    [plano] = [e for e in eventos if e.kind == "plano"]
    assert plano.text.startswith("Plano em 2 passos: 1, abre o Spotify; 2, foco de 25")
    falado = [e.text for e in eventos if e.kind == "sentence"]
    assert falado[0] == plano.text and falado[-1] == "Feito: 2 de 2 passos."
    assert a.ferramentas.abertos == ["Spotify"]
    assert a.organizador.foco.ativo
    assert _final(eventos).timings["modo"] == "agente_plano"
    a.organizador.foco.cancelar()


def test_plano_pelo_llm_validado(montar):
    a = montar({"passos": [{"acao": "abrir", "alvo": "Spotify"},
                           {"acao": "nota", "texto": "estudar capítulo 3"}]})
    final = _final(list(a.ask("trata disto: prepara-me para estudar")))
    assert len(a.planeador.chamadas) == 1
    prompt = a.planeador.chamadas[0][0]["content"]
    assert "abrir(alvo)" in prompt and "JSON" in prompt
    assert final.text == "Feito: 2 de 2 passos." or "Feito: 2 de 2" in final.text
    assert a.ferramentas.abertos == ["Spotify"]
    assert [n.texto for n in a.organizador.notas.listar()] == ["estudar capítulo 3"]


def test_json_embrulhado_em_markdown(montar):
    a = montar('Claro!\n```json\n{"passos": [{"acao": "hora"}]}\n```')
    final = _final(list(a.ask("trata disto: vê lá isso das horas")))
    assert "Feito: 1 de 1" in final.text


@pytest.mark.parametrize("resposta", [
    "não sei", '{"passos": [{"acao": "comando_livre", "cmd": "del *"}]}',
    {"passos": [{"acao": "abrir", "alvo": "Spotify e paga a conta"}]},
])
def test_plano_invalido_nao_executa_nada(montar, resposta):
    a = montar(resposta)
    final = _final(list(a.ask("trata disto: prepara o ambiente")))
    assert final.text.startswith("Não montei um plano para isso")
    assert a.ferramentas.abertos == []


def test_nunca_compras_envios_ou_apagar(montar):
    a = montar({"passos": [{"acao": "hora"}]})
    for pedido in ("compra pilhas na Amazon", "manda mensagem ao pai",
                   "apaga as minhas notas", "paga a conta da luz"):
        final = _final(list(a.ask(f"trata disto: {pedido}")))
        assert "não compro, não pago, não envio" in final.text
    assert a.planeador.chamadas == []


def test_pc_bloqueado_recusa(montar):
    a = montar({"passos": [{"acao": "abrir", "alvo": "Spotify"}]}, bloqueado=True)
    final = _final(list(a.ask("trata disto: abre o Spotify")))
    assert "PC está bloqueado" in final.text
    assert a.planeador.chamadas == [] and a.ferramentas.abertos == []


def test_para_no_primeiro_erro(montar):
    a = montar(falha={"Spotify"})
    eventos = list(a.ask("trata disto: abre o Spotify, abre o Gmail"))
    falado = " ".join(e.text for e in eventos if e.kind == "sentence")
    assert "Parei: o passo 1, abre o Spotify, falhou" in falado
    assert falado.endswith("Fiz 0 de 2.")
    assert "1. abre o Spotify: falhou" in _final(eventos).text
    assert a.ferramentas.abertos == []                 # o Gmail nem foi tentado


def test_passo_que_ninguem_reconhece_e_falha(montar):
    """"Abre…" sem nada a abrir caiu na conversa com o modelo ("Claro, vou
    fazer isso."): isso não é um passo feito."""
    a = montar({"passos": [{"acao": "hora"}, {"acao": "pesquisar", "tema": "lo-fi"}]})
    final = _final(list(a.ask("trata disto: vê as horas e procura música")))
    assert "o passo 2" in final.text and "não reconheci" in final.text


def test_dentro_de_um_plano_nao_ha_rotinas_nem_agente(montar):
    a = montar()
    a.organizador.rotinas.criar("começar o dia", ["abre o Gmail"])
    org = a.organizador
    org._em_plano = 1
    try:
        assert org.tratar(a, "trata disto: abre o Gmail") is None
        assert org.tratar(a, "começar o dia") is None
        assert org.tratar(a, "apaga a memória") is None
        assert org.tratar(a, "nota: isto ainda funciona") is not None
    finally:
        org._em_plano = 0


def test_exemplo_do_pedido_diz_o_que_nao_sabe(montar, monkeypatch):
    """"põe lo-fi" não tem ação (tocar pelo nome não existe): o plano não
    corre a meio, e a resposta diz qual pedaço faltou."""
    monkeypatch.setattr(ma, "_modulo_existe", lambda nome: nome == "core.controlo_pc")
    a = montar({"passos": [], "impossivel": "não consigo tocar música"})
    final = _final(list(a.ask("trata disto: abre o Spotify, põe lo-fi e baixa o volume")))
    assert final.text == "Não montei um plano para isso: não sei fazer põe lo-fi."
    assert a.ferramentas.abertos == []


def test_volume_e_listas_entram_no_plano_sem_llm(monkeypatch):
    monkeypatch.setattr(ma, "_modulo_existe", lambda nome: True)
    agente = ModoAgente(gerar=None, bloqueado=lambda: False)
    assert agente.planear("abre o Spotify e baixa o volume") == ["abre o Spotify",
                                                                 "baixa o volume"]
    assert agente.planear("adiciona leite à lista de compras, foco de 25 minutos") == \
        ["adiciona leite à lista de compras", "foco de 25 minutos"]
    frases = validar_plano({"passos": [{"acao": "lista", "item": "pão", "lista": "compras"}]},
                           ma.comandos_disponiveis())
    assert frases == ["adiciona pão à lista de compras"]
