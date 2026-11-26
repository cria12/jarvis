# -*- coding: utf-8 -*-
"""Agente de código: projetos novos e auto-debug pelo Claude Code CLI.

NENHUM TESTE CORRE O CLAUDE A SÉRIO: `executar_claude` é sempre um dublê
(a fixture automática abaixo faz o verdadeiro rebentar), a sessão e o
executável são fingidos, e o navegador nunca abre. Tudo o que é escrito fica
dentro de tmp_path.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import agente_codigo as ac
from core.generator import remover_vocativo
from core.seguranca import Nivel, SecurityManager
from core.tools import pedido_do_pc

sys.path.insert(0, str(Path(__file__).parent))
from test_voice import montar_assistente  # noqa: E402

# A verdadeira, guardada antes de a fixture a trocar: os testes da lista de
# pastas proibidas precisam dela.
PASTAS_PROIBIDAS_REAL = ac._pastas_proibidas
ESTADO_DA_SESSAO_REAL = ac.estado_da_sessao


@pytest.fixture(autouse=True)
def _sem_claude_nem_navegador(monkeypatch):
    def proibido(*_a, **_k):
        raise AssertionError("teste a correr o claude de verdade")

    abertos = []
    monkeypatch.setattr(ac, "executar_claude", proibido)
    monkeypatch.setattr(ac, "abrir_no_navegador", lambda c: abertos.append(c) or True)
    monkeypatch.setattr(ac, "encontrar_claude", lambda configurado="": "claude-falso")
    monkeypatch.setattr(ac, "estado_da_sessao", lambda exe, prazo_s=0: None)
    monkeypatch.setattr(ac, "matar", lambda proc: None)
    # O tmp_path do Windows mora em AppData, que é pasta proibida. Aqui só a
    # pasta de dados do JARVIS conta; a lista real tem testes próprios.
    monkeypatch.setattr(ac, "_pastas_proibidas", lambda pasta_dados: [Path(pasta_dados)])
    return abertos


def _resposta(texto="Criei o index.html com a paleta quente do Ember.", **extra):
    dados = {"type": "result", "subtype": "success", "is_error": False,
             "result": texto, "num_turns": 7}
    dados.update(extra)
    return json.dumps(dados)


class Duble:
    """Faz o papel do `claude -p`: guarda o que recebeu e, se pedido,
    escreve ficheiros na pasta de trabalho como o agente faria."""

    def __init__(self, saida=None, efeito=None, codigo=0, erro="", levanta=None,
                 espera: threading.Event = None):
        self.saida = _resposta() if saida is None else saida
        self.efeito = efeito
        self.codigo = codigo
        self.erro = erro
        self.levanta = levanta
        self.espera = espera
        self.chamadas = []

    def __call__(self, cmd, entrada, cwd, prazo_s, ao_iniciar=None):
        self.chamadas.append({"cmd": cmd, "entrada": entrada, "cwd": Path(cwd),
                              "prazo_s": prazo_s})
        if ao_iniciar is not None:
            ao_iniciar(SimpleNamespace(pid=0, poll=lambda: None))
        if self.espera is not None:
            self.espera.wait(5)
        if self.levanta is not None:
            raise self.levanta
        if self.efeito is not None:
            self.efeito(Path(cwd))
        return self.codigo, self.saida, self.erro


def _site(pasta: Path):
    (pasta / "index.html").write_text("<!doctype html><title>Ember</title>", encoding="utf-8")
    (pasta / "style.css").write_text("body{background:#fff3e0}", encoding="utf-8")


def _agente(tmp_path, avisos=None, **kw):
    avisos = [] if avisos is None else avisos
    kw.setdefault("nome_dono", "Tiago")
    return ac.AgenteCodigo(tmp_path / "dados",
                           notificar=lambda w, f: avisos.append((w, f)), **kw)


PEDIDO_EMBER = "preciso de uma landing page para um café chamado Ember, quente e clara"


# ================================================================ deteção
LIGAM = [
    ("Jarvis, " + PEDIDO_EMBER, "landing page", "Ember"),
    ("cria um site para a padaria chamada Casa do Pão que vende bolos", "site", "Casa do Pão"),
    ("faz-me um script que renomeia as fotos por data", "script", ""),
    ("podes criar um site para o meu café?", "site", ""),
    ("quero que faças um portfólio para mim", "portfólio", ""),
    ("constrói uma landing page chamada Ember quente e clara", "landing page", "Ember"),
    ("por favor, desenvolve uma app de lembretes chamada Lembra Já", "app", "Lembra Já"),
]
NAO_LIGAM = [
    "como se faz um site?",
    "quero um site de receitas",                    # quer uma recomendação
    "preciso de um site para comparar preços",
    "faz um jogo comigo",
    "faz um site?",
    "cria um programa de treino",
    "faz uma apresentação",
    "o que é uma landing page?",
    "quanto custa fazer um site?",
]


@pytest.mark.parametrize("frase,tipo,nome", LIGAM)
def test_deteta_pedidos_de_projeto(frase, tipo, nome):
    p = ac.detectar_projeto(remover_vocativo(frase))
    assert p is not None, frase
    assert (p.tipo, p.nome) == (tipo, nome)


@pytest.mark.parametrize("frase", NAO_LIGAM)
def test_conversa_sobre_sites_nao_e_ordem(frase):
    assert ac.detectar_projeto(remover_vocativo(frase)) is None


@pytest.mark.parametrize("frase", ["corrige o bug", "Jarvis, corrige este ficheiro",
                                   "corrige o erro deste código", "conserta o código",
                                   "modo auto debug", "ativa o auto-debugging mode",
                                   "aplica a correção sugerida", "resolve o bug",
                                   "podes corrigir o bug, por favor?"])
def test_deteta_pedidos_de_correcao(frase):
    assert ac.detectar_correcao(remover_vocativo(frase))


@pytest.mark.parametrize("frase", ["resolve o problema", "corrige a mensagem",
                                   "debuga este código", "como corrigir um bug?"])
def test_nao_confunde_correcao(frase):
    assert not ac.detectar_correcao(remover_vocativo(frase))


def test_desfazer_nao_rouba_as_janelas():
    assert ac.detectar_desfazer("desfaz") and ac.detectar_desfazer("desfaz a correção")
    assert not ac.detectar_desfazer("desfaz as janelas")
    assert not ac.detectar_desfazer("desfaz como estava")


def test_estado_exige_nomear_o_projeto():
    assert ac.detectar_estado("como está o projeto Ember?")
    assert ac.detectar_estado("o site já está pronto?")
    assert ac.detectar_estado("como vai o Ember?", ("Ember",))
    assert not ac.detectar_estado("como está o tempo?", ("Ember",))


def test_pasta_do_projeto_e_slug_e_nunca_sai_da_base(tmp_path):
    base = tmp_path / "projetos"
    p = ac.detectar_projeto(PEDIDO_EMBER)
    assert ac.nome_da_pasta(p) == "ember"
    primeira = ac.pasta_nova(base, "ember")
    assert primeira == (base / "ember").resolve()
    primeira.mkdir(parents=True)
    (primeira / "index.html").write_text("x")
    assert ac.pasta_nova(base, "ember").name == "ember-2"
    # Um "nome" com caminho vira slug: não há como sair de data/projetos.
    assert ac.pasta_nova(base, "../../Windows").parent == base.resolve()


# ======================================================== linha de comando
def test_comando_do_projeto_nao_tem_terminal_nem_web():
    cmd = ac.montar_comando("claude", ac.FERRAMENTAS_PROJETO, "acceptEdits", 60)
    assert cmd[:2] == ["claude", "-p"]
    assert cmd[cmd.index("--tools") + 1] == "Read,Write,Edit,Glob,Grep"
    assert cmd[cmd.index("--permission-mode") + 1] == "acceptEdits"
    assert cmd[cmd.index("--max-turns") + 1] == "60"
    for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in cmd
    assert cmd[cmd.index("--permission-prompts") + 1] == "none"
    negadas = cmd[cmd.index("--disallowedTools") + 1]
    assert "Bash" in negadas and "WebFetch" in negadas
    permitidas = cmd[cmd.index("--allowedTools") + 1]
    assert "Bash" not in permitidas and "Web" not in permitidas
    # O pedido vai pelo stdin, nunca na linha de comando.
    assert not any("landing" in c for c in cmd)


def test_interpretar_saida():
    assert ac.interpretar_saida(0, _resposta("Feito."), "").ok
    r = ac.interpretar_saida(1, _resposta("", subtype="error_max_turns", is_error=True,
                                          num_turns=60), "")
    assert not r.ok and "limite de 60 passos" in r.motivo
    r = ac.interpretar_saida(1, _resposta("Not logged in · Please run /login", is_error=True), "")
    assert not r.ok and "claude auth login" in r.motivo
    r = ac.interpretar_saida(1, "", "Error: something exploded\nstack")
    assert not r.ok and r.motivo == "Error: something exploded"


def test_resumo_curto_tira_markdown_e_corta():
    texto = "**Criei** o `index.html`. Usei laranja e creme. E mais isto. E aquilo."
    assert ac.resumo_curto(texto) == "Criei o index.html. Usei laranja e creme."


# ========================================================== projeto novo
def test_landing_page_ember_do_pedido_ao_aviso(tmp_path, monkeypatch, _sem_claude_nem_navegador):
    duble = Duble(efeito=_site)
    monkeypatch.setattr(ac, "executar_claude", duble)
    avisos = []
    agente = _agente(tmp_path, avisos)

    pergunta = agente.tratar(PEDIDO_EMBER, pelo_pc=True)
    assert "Confirma?" in pergunta and "projetos/ember" in pergunta
    assert "para um café chamado Ember" in pergunta
    assert not (tmp_path / "dados" / "projetos").exists()   # nada antes do "sim"
    assert duble.chamadas == []

    assert agente.tratar("sim") == "A começar a tua landing page, Tiago. Aviso quando estiver pronta."
    assert agente.aguardar(5)

    chamada = duble.chamadas[0]
    pasta = (tmp_path / "dados" / "projetos" / "ember").resolve()
    assert chamada["cwd"] == pasta
    assert PEDIDO_EMBER in chamada["entrada"] and "index.html" in chamada["entrada"]
    assert chamada["prazo_s"] == ac.PRAZO_PADRAO_S

    (whatsapp, falado), = avisos
    assert whatsapp.startswith("✅ A landing page Ember está pronta: ")
    assert str(pasta / "index.html") in whatsapp
    assert "paleta quente" in whatsapp
    assert falado.startswith("A landing page Ember está pronta.") and "Abri no navegador" in falado
    assert _sem_claude_nem_navegador == [pasta / "index.html"]
    assert agente.estado().startswith("A landing page Ember ficou pronta às")


def test_pedido_pela_siri_avisa_so_no_whatsapp(tmp_path, monkeypatch, _sem_claude_nem_navegador):
    monkeypatch.setattr(ac, "executar_claude", Duble(efeito=_site))
    avisos = []
    agente = _agente(tmp_path, avisos)
    agente.tratar(PEDIDO_EMBER, pelo_pc=False)
    agente.tratar("sim")
    assert agente.aguardar(5)
    (whatsapp, falado), = avisos
    assert whatsapp.startswith("✅") and falado is None
    assert _sem_claude_nem_navegador == []        # longe do PC: não abre nada lá


def test_nao_cancela_e_mudar_de_assunto_esquece(tmp_path):
    agente = _agente(tmp_path)
    agente.tratar(PEDIDO_EMBER)
    assert agente.tratar("não") == "Cancelado, não comecei nada."
    assert not agente.aguardando
    agente.tratar(PEDIDO_EMBER)
    assert agente.tratar("que horas são?") is None     # segue o caminho normal
    assert not agente.aguardando


def test_pedido_sem_descricao_pergunta_o_que(tmp_path):
    assert "Que landing page" in _agente(tmp_path).tratar("quero uma landing page")


def test_claude_nao_instalado(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "encontrar_claude", lambda configurado="": None)
    agente = _agente(tmp_path)
    assert "não está instalado" in agente.tratar(PEDIDO_EMBER)
    assert not agente.aguardando


def test_claude_sem_sessao(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "estado_da_sessao",
                        lambda exe, prazo_s=0: ac._motivo_legivel("Not logged in"))
    resposta = _agente(tmp_path).tratar(PEDIDO_EMBER)
    assert "não tem sessão iniciada" in resposta and "claude auth login" in resposta


def test_estado_da_sessao_le_o_json(monkeypatch):
    """`claude auth status --json` (só lê a conta) — com o subprocess fingido."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    pedidos = []

    def run_falso(saida):
        def run(cmd, **_k):
            pedidos.append(cmd)
            return SimpleNamespace(returncode=0, stdout=saida, stderr="")
        return run

    monkeypatch.setattr(ac.subprocess, "run", run_falso(json.dumps({"loggedIn": True})))
    assert ESTADO_DA_SESSAO_REAL("claude-falso") is None
    monkeypatch.setattr(ac.subprocess, "run", run_falso(json.dumps({"loggedIn": False})))
    assert "claude auth login" in ESTADO_DA_SESSAO_REAL("claude-falso")
    assert pedidos[0] == ["claude-falso", "auth", "status", "--json"]


def test_falha_do_agente_avisa_com_o_motivo(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "executar_claude", Duble(
        saida=_resposta("Not logged in · Please run /login", is_error=True), codigo=1))
    avisos = []
    agente = _agente(tmp_path, avisos)
    agente.tratar(PEDIDO_EMBER)
    agente.tratar("sim")
    assert agente.aguardar(5)
    (whatsapp, falado), = avisos
    assert whatsapp.startswith("❌ A landing page Ember não ficou pronta")
    assert "claude auth login" in whatsapp
    assert agente.ultimo.estado == "falhou"


def test_prazo_esgotado(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "executar_claude",
                        Duble(levanta=subprocess.TimeoutExpired("claude", 1200)))
    avisos = []
    agente = _agente(tmp_path, avisos)
    agente.tratar(PEDIDO_EMBER)
    agente.tratar("sim")
    assert agente.aguardar(5)
    assert "passou do prazo de 20 minutos" in avisos[0][0]


def test_limite_de_passos_com_ficheiros_diz_que_ficou_a_meio(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "executar_claude", Duble(
        efeito=_site, codigo=1,
        saida=_resposta("", subtype="error_max_turns", is_error=True, num_turns=60)))
    avisos = []
    agente = _agente(tmp_path, avisos)
    agente.tratar(PEDIDO_EMBER)
    agente.tratar("sim")
    assert agente.aguardar(5)
    assert avisos[0][0].startswith("⚠️ A landing page Ember ficou a meio")
    assert "index.html" in avisos[0][0]


def test_um_de_cada_vez_estado_e_cancelar(tmp_path, monkeypatch):
    solta = threading.Event()
    monkeypatch.setattr(ac, "executar_claude", Duble(espera=solta, efeito=_site))
    avisos = []
    agente = _agente(tmp_path, avisos)
    agente.tratar(PEDIDO_EMBER)
    agente.tratar("sim")
    assert agente.ocupado

    assert "Um de cada vez" in agente.tratar("cria um site para a padaria chamada Sol")
    assert agente.tratar("como está o projeto Ember?").startswith(
        "Estou a construir a landing page Ember há menos de um minuto")
    assert agente.tratar("cancela o projeto").startswith("Cancelei a landing page Ember")
    solta.set()
    assert agente.aguardar(5)
    assert avisos == []                       # quem cancelou já ouviu a resposta
    assert agente.ultimo.estado == "cancelado" and not agente.ocupado


def test_cancelar_sem_nada_a_correr_nao_rouba_a_tv(tmp_path):
    agente = _agente(tmp_path)
    assert agente.tratar("pára o jogo") is None
    assert agente.tratar("cancela o projeto") == "Não há nenhum projeto a correr."


def test_na_vps_diz_que_precisa_do_pc(tmp_path):
    agente = _agente(tmp_path, disponivel=False)
    assert "preciso do PC" in agente.tratar(PEDIDO_EMBER)
    assert "preciso do PC" in agente.tratar("corrige o bug")


def test_vps_sem_pc_recusa_honestamente():
    assert pedido_do_pc("Jarvis, " + PEDIDO_EMBER) == \
        "construir projetos e corrigir código com o agente de código"
    assert pedido_do_pc("corrige o bug") == \
        "construir projetos e corrigir código com o agente de código"
    assert pedido_do_pc("como está o projeto Ember?") == \
        "construir projetos e corrigir código com o agente de código"
    assert pedido_do_pc("quem pintou a Mona Lisa?") is None


# ============================================================ auto-debug
CODIGO_COM_ERRO = "def soma(a, b)\n    return a + b\n\nprint(soma(1, 2))\n"
CODIGO_CORRIGIDO = "def soma(a, b):\n    return a + b\n\nprint(soma(1, 2))\n"


@pytest.fixture
def ficheiro(tmp_path):
    arq = tmp_path / "projeto" / "ruim.py"
    arq.parent.mkdir()
    arq.write_text(CODIGO_COM_ERRO, encoding="utf-8")
    (arq.parent / "outro.py").write_text("x = 1\n", encoding="utf-8")
    return arq


def _com_edicao():
    seg = SecurityManager()
    seg.solicitar(Nivel.EDICAO)
    assert seg.confirmar("sim")[0]
    return seg


def _agente_debug(tmp_path, ficheiro, avisos, seguranca=None, por_gravar=False):
    aberto = SimpleNamespace(caminho=ficheiro, editor="VS Code", por_gravar=por_gravar)
    return _agente(tmp_path, avisos, seguranca=seguranca or _com_edicao(),
                   localizar_arquivo=lambda: aberto)


def test_corrigir_exige_modo_edicao(tmp_path, ficheiro):
    agente = _agente_debug(tmp_path, ficheiro, [], seguranca=SecurityManager())
    resposta = agente.tratar("corrige o bug")
    assert "liberar edição" in resposta and not agente.aguardando


def test_corrige_o_bug_com_copia_diff_e_desfaz(tmp_path, monkeypatch, ficheiro):
    def corrigir(pasta):
        (pasta / "ruim.py").write_text(CODIGO_CORRIGIDO, encoding="utf-8")

    duble = Duble(efeito=corrigir,
                  saida=_resposta("Faltavam os dois pontos na linha 1, depois de def soma(a, b)."))
    monkeypatch.setattr(ac, "executar_claude", duble)
    avisos = []
    agente = _agente_debug(tmp_path, ficheiro, avisos)

    pergunta = agente.tratar("corrige o bug", pelo_pc=True)
    assert "corrigir ruim.py" in pergunta and "cópia de segurança" in pergunta
    assert pergunta.endswith("Confirma?")
    assert agente.tratar("sim").startswith("A corrigir ruim.py, Tiago.")
    assert agente.aguardar(10)

    # A cópia existe e é o original.
    copias = list((tmp_path / "dados" / "debug" / "copias").glob("*-ruim.py"))
    assert len(copias) == 1 and copias[0].read_text(encoding="utf-8") == CODIGO_COM_ERRO

    # O agente trabalhou na pasta do ficheiro, só com Edit desse ficheiro.
    chamada = duble.chamadas[0]
    cmd = chamada["cmd"]
    assert chamada["cwd"] == ficheiro.parent
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert cmd[cmd.index("--tools") + 1] == "Read,Edit,Glob,Grep"         # sem Write
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,Glob,Grep,Edit(./ruim.py)"
    assert "SyntaxError" in chamada["entrada"]       # a verificação foi junto

    (whatsapp, falado), = avisos
    assert falado.startswith("Corrigi ruim.py: 1 linha mudou.")
    assert "A sintaxe está correta" in falado and "desfaz" in falado
    relatorios = list((tmp_path / "dados" / "debug").glob("*_ruim.py_correcao.md"))
    assert len(relatorios) == 1
    texto = relatorios[0].read_text(encoding="utf-8")
    assert "-def soma(a, b)" in texto and "+def soma(a, b):" in texto
    assert str(relatorios[0]) in whatsapp

    assert agente.tratar("desfaz") == "Repus ruim.py como estava antes da correção."
    assert ficheiro.read_text(encoding="utf-8") == CODIGO_COM_ERRO
    assert agente.tratar("desfaz") is None            # nada mais para desfazer


def test_desfaz_nao_apaga_o_que_a_pessoa_editou_depois(tmp_path, monkeypatch, ficheiro):
    monkeypatch.setattr(ac, "executar_claude", Duble(
        efeito=lambda p: (p / "ruim.py").write_text(CODIGO_CORRIGIDO, encoding="utf-8")))
    agente = _agente_debug(tmp_path, ficheiro, [])
    agente.tratar("corrige o bug")
    agente.tratar("sim")
    assert agente.aguardar(10)
    ficheiro.write_text(CODIGO_CORRIGIDO + "# trabalho novo\n", encoding="utf-8")
    assert "não o reponho" in agente.tratar("desfaz a correção")
    assert "trabalho novo" in ficheiro.read_text(encoding="utf-8")


def test_desfaz_sozinho_caduca(tmp_path, monkeypatch, ficheiro):
    monkeypatch.setattr(ac, "executar_claude", Duble(
        efeito=lambda p: (p / "ruim.py").write_text(CODIGO_CORRIGIDO, encoding="utf-8")))
    agente = _agente_debug(tmp_path, ficheiro, [])
    agente.tratar("corrige o bug")
    agente.tratar("sim")
    assert agente.aguardar(10)
    agente.ultima_correcao.fim -= ac.JANELA_DESFAZER_S + 1
    assert agente.tratar("desfaz") is None
    assert agente.tratar("desfaz a correção").startswith("Repus ruim.py")


def test_agente_que_nao_muda_nada_diz_isso(tmp_path, monkeypatch, ficheiro):
    monkeypatch.setattr(ac, "executar_claude",
                        Duble(saida=_resposta("Não encontrei nenhum bug real.")))
    avisos = []
    agente = _agente_debug(tmp_path, ficheiro, avisos)
    agente.tratar("corrige o bug")
    agente.tratar("sim")
    assert agente.aguardar(10)
    assert avisos[0][1].startswith("O agente não alterou ruim.py.")
    assert agente.ultima_correcao is None


def test_avisa_se_outro_ficheiro_mudou(tmp_path, monkeypatch, ficheiro):
    def mexe_em_dois(pasta):
        (pasta / "ruim.py").write_text(CODIGO_CORRIGIDO, encoding="utf-8")
        time.sleep(0.01)
        (pasta / "outro.py").write_text("x = 2\n", encoding="utf-8")
        os.utime(pasta / "outro.py", None)

    monkeypatch.setattr(ac, "executar_claude", Duble(efeito=mexe_em_dois))
    avisos = []
    agente = _agente_debug(tmp_path, ficheiro, avisos)
    agente.tratar("corrige o bug")
    agente.tratar("sim")
    assert agente.aguardar(10)
    assert "mudaram também outro.py" in avisos[0][1]


def test_aproveita_o_relatorio_do_modo_debug(tmp_path, monkeypatch, ficheiro):
    debug = tmp_path / "dados" / "debug"
    debug.mkdir(parents=True)
    (debug / "2026-10-18_1500_ruim.py.md").write_text(
        f"# Debug de `ruim.py`\n\n- **Arquivo:** `{ficheiro}`\n\n## Análise\n\n"
        f"Falta ':' na linha 1.\n", encoding="utf-8")
    duble = Duble()
    monkeypatch.setattr(ac, "executar_claude", duble)
    agente = _agente_debug(tmp_path, ficheiro, [])
    agente.tratar("aplica a correção sugerida")
    agente.tratar("sim")
    assert agente.aguardar(10)
    assert "Falta ':' na linha 1." in duble.chamadas[0]["entrada"]


def test_ficheiro_por_gravar_e_recusado(tmp_path, ficheiro):
    agente = _agente_debug(tmp_path, ficheiro, [], por_gravar=True)
    assert "Ctrl+S" in agente.tratar("corrige o bug")


def test_sitios_inseguros_sao_recusados(tmp_path, monkeypatch):
    dados = tmp_path / "dados"
    (dados / "x").mkdir(parents=True)
    segredo = dados / "x" / "token.py"
    segredo.write_text("x = 1\n")
    assert "sistema ou de configuração" in ac.motivo_para_nao_corrigir(segredo, dados)

    sistema = tmp_path / "Windows" / "System32"
    sistema.mkdir(parents=True)
    alvo = sistema / "coisa.py"
    alvo.write_text("x = 1\n")
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    assert "sistema" in PASTAS_PROIBIDAS_REAL_MOTIVO(alvo, dados)

    estranho = tmp_path / "proj" / "a(1).py"
    estranho.parent.mkdir()
    estranho.write_text("x = 1\n")
    assert "caracteres" in ac.motivo_para_nao_corrigir(estranho, dados)

    assert "Não encontro" in ac.motivo_para_nao_corrigir(tmp_path / "nao_existe.py", dados)

    bom = tmp_path / "proj" / "bom.py"
    bom.write_text("x = 1\n")
    assert ac.motivo_para_nao_corrigir(bom, dados) is None


def PASTAS_PROIBIDAS_REAL_MOTIVO(alvo, dados):
    """motivo_para_nao_corrigir com a lista de pastas proibidas VERDADEIRA."""
    original = ac._pastas_proibidas
    ac._pastas_proibidas = PASTAS_PROIBIDAS_REAL
    try:
        return ac.motivo_para_nao_corrigir(alvo, dados)
    finally:
        ac._pastas_proibidas = original


def test_lista_real_inclui_dados_e_appdata(tmp_path):
    lista = [os.path.normcase(str(p)) for p in PASTAS_PROIBIDAS_REAL(tmp_path / "dados")]
    assert os.path.normcase(str(tmp_path / "dados")) in lista
    assert os.path.normcase(str(Path.home() / "AppData")) in lista


# ===================================================== ligado ao assistente
def _assistente(tmp_path):
    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    a.agente_codigo = _agente(tmp_path)
    a.agente_codigo.notificar = a._avisar_do_agente
    return a


def _final(eventos):
    return [e for e in eventos if e.kind == "done"][-1]


def test_assistente_do_pedido_ao_aviso_falado(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "executar_claude", Duble(efeito=_site))
    a = _assistente(tmp_path)
    whatsapp, falas = [], []
    a.avisar_fora = whatsapp.append
    a.falar_depois = falas.append

    final = _final(list(a.ask("Jarvis, " + PEDIDO_EMBER)))
    assert final.timings["modo"] == "agente" and final.text.endswith("Confirma?")
    assert _final(list(a.ask("sim"))).text.startswith("A começar a tua landing page, Tiago.")
    assert a.agente_codigo.aguardar(5)
    assert a.llm.completou is False                   # o LLM local nem foi chamado
    assert whatsapp[0].startswith("✅ A landing page Ember está pronta")
    assert falas[0].startswith("A landing page Ember está pronta.")


def test_assistente_pela_siri_nao_fala_no_pc(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "executar_claude", Duble(efeito=_site))
    a = _assistente(tmp_path)
    whatsapp, falas = [], []
    a.avisar_fora = whatsapp.append
    a.falar_depois = falas.append
    a.modo_rapido = True
    list(a.ask(PEDIDO_EMBER))
    list(a.ask("sim"))
    a.modo_rapido = False
    assert a.agente_codigo.aguardar(5)
    assert len(whatsapp) == 1 and falas == []


def test_aviso_com_prefixo_e_dito_tal_e_qual(tmp_path):
    a = _assistente(tmp_path)
    eventos = list(a.ask(f"{ac.PREFIXO_AVISO} A landing page Ember está pronta."))
    assert [e.text for e in eventos if e.kind == "sentence"] == ["A landing page Ember está pronta."]
    assert _final(eventos).timings["modo"] == "agente"


def test_assistente_sem_agente_segue_normal(tmp_path):
    a = montar_assistente(tmp_path, "Resposta normal.")
    assert a.agente_codigo is None
    assert _final(list(a.ask("quem pintou a Mona Lisa?"))).timings["modo"] != "agente"


def test_voice_loop_liga_os_avisos(tmp_path):
    from interfaces.voice_loop import VoiceLoop

    a = _assistente(tmp_path)
    a.agendador = None
    loop = VoiceLoop.__new__(VoiceLoop)
    loop.assistant = a
    loop.avisar = None
    enfileirados = []
    loop.processar_texto = lambda texto, falar=True, rapido=False: enfileirados.append((texto, falar))
    loop._thread = None
    loop._rodando = threading.Event()
    loop._run = lambda: None
    loop.start()
    assert a.avisar_fora("x") is False                 # sem ponte, não rebenta
    recebidos = []
    loop.avisar = recebidos.append
    a.avisar_fora("✅ pronto")
    a.falar_depois("Está pronta.")
    assert recebidos == ["✅ pronto"]
    assert enfileirados == [(f"{ac.PREFIXO_AVISO} Está pronta.", True)]


def test_estado_sem_projeto_nenhum_responde_logo(tmp_path):
    """23/10, ao vivo: "como está o projeto?" ia ao modelo (10 s, vago)."""
    ag = _agente(tmp_path)
    assert ac.detectar_estado("como está o projeto?")
    assert "Não há nenhum projeto" in (ag.tratar("como está o projeto?", pelo_pc=True) or "")
    assert ag.tratar("como está o tempo?", pelo_pc=True) is None


def test_pedido_e_sim_na_mesma_fala_comeca_logo():
    """23/10: "cria uma landing page para o café Ember, sim" — nada começava."""
    p = ac.detectar_projeto("cria uma landing page para o café Ember, sim")
    assert p.confirmado and p.nome == "Ember" and p.descricao == "para o café Ember"
    assert not ac.detectar_projeto("cria uma landing page para o café Ember").confirmado


def test_nome_sem_chamado():
    assert ac.detectar_projeto("faz um site para a padaria Sol Nascente com cores quentes").nome \
        == "Sol Nascente"
