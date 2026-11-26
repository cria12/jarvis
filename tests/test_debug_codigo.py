"""Modo debug: "Jarvis, debuga este código" — analisa e explica, nunca altera.

Nenhum teste aqui olha para janelas reais nem precisa do VS Code instalado:
a janela, as pastas do editor e o Bloco de notas são dublês.
"""
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from adapters import editor
from adapters.janelas import Janela
from core import debug_codigo as dbg
from core.generator import remover_vocativo
from core.tools import detectar_debug, pedido_do_pc

sys.path.insert(0, str(Path(__file__).parent))
from test_voice import montar_assistente  # noqa: E402


@pytest.fixture(autouse=True)
def _sem_bloco_de_notas(monkeypatch):
    """O relatório abriria um Bloco de notas a sério no PC de quem testa."""
    abertos = []
    monkeypatch.setattr(dbg, "abrir_no_bloco", lambda c: abertos.append(c) or True)
    return abertos


def _janela(titulo, processo="Code.exe", hwnd=1):
    return Janela(hwnd=hwnd, titulo=titulo, processo=processo,
                  x=0, y=0, largura=800, altura=600)


# ----------------------------------------------------------------- deteção
LIGAM = [
    "Jarvis, debuga este código",
    "debuga este código",
    "debuga isto",
    "depura o script",
    "faz o debug deste código",
    "pode debugar este código?",
    "o que está errado neste código?",
    "o que é que há de errado com este código?",
    "o que está errado com isto?",
    "analisa o erro",
    "Jarvis, analisa o erro.",
    "analisa este erro",
    "explica este erro",
    "revisa o meu código",
    "por que é que isto não funciona?",
    "Jarvis, por que é que isto não funciona?",
    "porque é que isso não funciona",
    "por que este código não compila?",
    "por que isto está a dar erro?",
    "qual é o erro deste código?",
    "onde está o bug?",
    "tem algum erro neste código?",
]
NAO_LIGAM = [
    "por que é que o céu é azul?",
    "por que a internet não funciona?",
    "por que não funciona?",
    "qual é o erro mais comum em Python?",
    "como debugar código Python?",
    "debugar é difícil",
    "o que é um bug?",
    "explica este código",        # quer saber o que FAZ, não o que está errado
    "o que está errado?",
    "onde está o erro?",
    "analisa a tela",
    "acha o arquivo do contrato",
    "o que há de errado com o mundo",
    "analisa os dados de vendas",
    "qual a multa?",
]


@pytest.mark.parametrize("frase", LIGAM)
def test_frases_que_ligam_o_debug(frase):
    assert detectar_debug(remover_vocativo(frase)), frase


@pytest.mark.parametrize("frase", NAO_LIGAM)
def test_conversa_normal_nao_liga_o_debug(frase):
    assert not detectar_debug(remover_vocativo(frase)), frase


def test_na_vps_o_pedido_e_reconhecido_como_do_pc():
    # "onde está o bug?" também casaria na busca de arquivos; a recusa tem de
    # nomear o editor, não "procurar arquivos".
    assert pedido_do_pc("onde está o bug?") == "analisar o código aberto no editor"
    assert pedido_do_pc("Jarvis, debuga este código") == "analisar o código aberto no editor"


# ------------------------------------------------------------------ título
@pytest.mark.parametrize("titulo,processo,nome,projeto,editor_nome,sujo", [
    ("● app.py - jarvis - Visual Studio Code", "Code.exe", "app.py", "jarvis", "VS Code", True),
    ("app.py - meu-projeto - Cursor", "Cursor.exe", "app.py", "meu-projeto", "Cursor", False),
    ("main.py - jarvis - Visual Studio Code [Administrator]", "", "main.py", "jarvis", "VS Code", False),
    ("util.py - x [Restricted Mode] - Visual Studio Code", "Code.exe", "util.py", "x", "VS Code", False),
    ("[Restricted Mode] util.py - x - Visual Studio Code", "Code.exe", "util.py", "x", "VS Code", False),
    ("● core.py - api - Cursor [Administrator]", "", "core.py", "api", "Cursor", True),
    ("app.py (Working Tree) - jarvis - Visual Studio Code", "Code.exe", "app.py", "jarvis", "VS Code", False),
    ("script.js - Visual Studio Code", "Code.exe", "script.js", "", "VS Code", False),
    ("Dockerfile - infra - Cursor", "Cursor.exe", "Dockerfile", "infra", "Cursor", False),
])
def test_titulo_real_do_editor(titulo, processo, nome, projeto, editor_nome, sujo):
    t = editor.analisar_titulo(titulo, processo)
    assert t is not None
    assert (t.nome, t.projeto, t.editor, t.por_gravar) == (nome, projeto, editor_nome, sujo)


@pytest.mark.parametrize("titulo,processo", [
    ("Welcome - Visual Studio Code", "Code.exe"),
    ("jarvis - Cursor", "Cursor.exe"),
    ("Settings - jarvis - Visual Studio Code", "Code.exe"),
    ("app.py - Bloco de notas", "notepad.exe"),          # não é editor de código
    ("YouTube - Google Chrome", "chrome.exe"),
])
def test_titulo_sem_ficheiro_de_codigo(titulo, processo):
    assert editor.analisar_titulo(titulo, processo) is None


def test_janela_em_foco_ganha_e_senao_a_de_cima():
    janelas = [_janela("Painel JARVIS - Google Chrome", "chrome.exe", 10),
               _janela("velho.py - outro - Cursor", "Cursor.exe", 20),
               _janela("novo.py - jarvis - Visual Studio Code", "Code.exe", 30)]
    j, t = editor.janela_do_editor(lambda: janelas, lambda: 30)
    assert t.nome == "novo.py"
    # Foco no painel do JARVIS: vale o editor mais acima na ordem Z.
    j, t = editor.janela_do_editor(lambda: janelas, lambda: 10)
    assert t.nome == "velho.py"


def test_sem_editor_aberto_diz_isso():
    with pytest.raises(editor.FalhaEditor, match="VS Code"):
        editor.localizar_arquivo_aberto(listar=lambda: [], em_foco=lambda: 0)


def test_aba_sem_gravar_pede_para_gravar():
    with pytest.raises(editor.FalhaEditor, match="gravado"):
        editor.localizar_arquivo_aberto(
            listar=lambda: [_janela("● Untitled-1 - Visual Studio Code")],
            em_foco=lambda: 1)


# ---------------------------------------------------- resolução do caminho
def _uri(p: Path) -> str:
    return p.resolve().as_uri()


def test_uri_do_vscode_vira_caminho():
    p = editor.uri_para_caminho("file:///c%3A/Users/User/Downloads/jarvis")
    assert str(p).replace("\\", "/").lower() == "c:/users/user/downloads/jarvis"
    assert editor.uri_para_caminho("vscode-remote://wsl+ubuntu/home/x") is None


def test_pastas_recentes_no_formato_real(tmp_path):
    """storage.json, workspaceStorage e state.vscdb como existem nesta máquina."""
    proj_a, proj_b, proj_c = (tmp_path / n for n in ("proj_a", "proj_b", "proj_c"))
    for p in (proj_a, proj_b, proj_c):
        p.mkdir()
    solto = tmp_path / "solto.py"
    solto.write_text("x = 1\n")

    user = tmp_path / "appdata" / "Cursor" / "User"
    (user / "globalStorage").mkdir(parents=True)
    (user / "globalStorage" / "storage.json").write_text(json.dumps({
        "windowsState": {"lastActiveWindow": {"folder": _uri(proj_a)}, "openedWindows": []},
        "backupWorkspaces": {"folders": [{"folderUri": _uri(proj_a)}]},
        "profileAssociations": {"workspaces": {_uri(tmp_path / "apagada"): "x"}},
    }), encoding="utf-8")
    con = sqlite3.connect(user / "globalStorage" / "state.vscdb")
    con.execute("CREATE TABLE ItemTable (key TEXT, value TEXT)")
    con.execute("INSERT INTO ItemTable VALUES (?, ?)", (
        "history.recentlyOpenedPathsList",
        json.dumps({"entries": [{"folderUri": _uri(proj_b)}, {"fileUri": _uri(solto)}]})))
    con.commit()
    con.close()
    ws = user / "workspaceStorage" / "abc123"
    ws.mkdir(parents=True)
    (ws / "workspace.json").write_text(json.dumps({"folder": _uri(proj_c)}))

    pastas, arquivos = editor.recentes_do_editor("Cursor", appdata=tmp_path / "appdata")
    nomes = [p.name for p in pastas]
    assert nomes[:2] == ["proj_a", "proj_b"] and "proj_c" in nomes
    assert "apagada" not in nomes                 # pasta que já não existe sai
    assert nomes.count("proj_a") == 1             # repetida sai
    assert [a.name for a in arquivos] == ["solto.py"]


def test_resolve_na_pasta_do_projeto_do_titulo(tmp_path):
    outro = tmp_path / "outro" / "app.py"
    certo = tmp_path / "jarvis" / "core" / "app.py"
    for f in (outro, certo):
        f.parent.mkdir(parents=True)
        f.write_text("x = 1\n")
    # O homónimo de outro projeto é MAIS recente — e mesmo assim perde.
    os.utime(certo, (time.time() - 100, time.time() - 100))
    achado = editor.resolver_caminho("app.py", "jarvis",
                                     pastas=[tmp_path / "outro", tmp_path / "jarvis"])
    assert achado == certo


def test_ambiguidade_escolhe_o_modificado_mais_recente(tmp_path):
    velho = tmp_path / "jarvis" / "a" / "util.py"
    novo = tmp_path / "jarvis" / "b" / "util.py"
    for f in (velho, novo):
        f.parent.mkdir(parents=True)
        f.write_text("x = 1\n")
    os.utime(velho, (time.time() - 3600, time.time() - 3600))
    assert editor.resolver_caminho("util.py", "jarvis", pastas=[tmp_path / "jarvis"]) == novo


def test_nao_desce_no_venv_nem_nas_worktrees(tmp_path):
    raiz = tmp_path / "jarvis"
    for lixo in (".venv/lib/app.py", ".claude/worktrees/x/app.py", "node_modules/m/app.py"):
        (raiz / lixo).parent.mkdir(parents=True)
        (raiz / lixo).write_text("x = 1\n")
    assert editor.resolver_caminho("app.py", "jarvis", pastas=[raiz]) is None


def test_sem_nada_nas_pastas_usa_a_pesquisa_de_arquivos(tmp_path):
    f = tmp_path / "Documentos" / "calc.py"
    f.parent.mkdir()
    f.write_text("x = 1\n")
    pedidos = []

    def buscar(termo):
        pedidos.append(termo)
        return [str(tmp_path / "Documentos" / "calc.py.bak"), str(f)]

    assert editor.resolver_caminho("calc.py", "x", pastas=[], buscar=buscar) == f
    assert pedidos == ["calc.py"]


def test_localiza_o_ficheiro_ponta_a_ponta(tmp_path):
    proj = tmp_path / "meu-projeto"
    alvo = proj / "src" / "app.py"
    alvo.parent.mkdir(parents=True)
    alvo.write_text("print('oi')\n")
    user = tmp_path / "appdata" / "Cursor" / "User" / "globalStorage"
    user.mkdir(parents=True)
    (user / "storage.json").write_text(json.dumps(
        {"windowsState": {"lastActiveWindow": {"folder": _uri(proj)}}}))
    aberto = editor.localizar_arquivo_aberto(
        listar=lambda: [_janela("● app.py - meu-projeto - Cursor", "Cursor.exe", 5)],
        em_foco=lambda: 5, appdata=tmp_path / "appdata",
        buscar=lambda t: pytest.fail("não devia precisar da pesquisa"))
    assert aberto.caminho == alvo and aberto.editor == "Cursor" and aberto.por_gravar


# ------------------------------------------------- verificação sem executar
CODIGO_COM_ERRO = (
    "import os\n"
    "\n"
    "def soma(a, b)\n"          # falta o ':'
    "    return a + b\n"
)


def test_compilacao_apanha_erro_de_sintaxe_e_a_linha(tmp_path):
    f = tmp_path / "ruim.py"
    f.write_text(CODIGO_COM_ERRO)
    v = dbg.verificar_sintaxe(f)
    assert not v.ok and v.linhas == [3]
    assert "SyntaxError" in v.mensagens[0]


def test_compilacao_de_codigo_bom_passa(tmp_path):
    f = tmp_path / "bom.py"
    f.write_text("def soma(a, b):\n    return a + b\n")
    assert dbg.verificar_sintaxe(f).ok


def test_verificar_nao_executa_nem_altera_nada(tmp_path):
    """O código tem efeitos ao ser importado — e nenhum pode acontecer."""
    marca = tmp_path / "EXECUTOU.txt"
    f = tmp_path / "perigoso.py"
    f.write_text(f"open(r'{marca}', 'w').write('x')\n")
    antes = (f.read_bytes(), f.stat().st_mtime_ns)
    for v in dbg.verificar(f):
        assert v.ok, v.mensagens
    assert not marca.exists(), "o código do utilizador foi EXECUTADO"
    assert (f.read_bytes(), f.stat().st_mtime_ns) == antes
    # `python -m py_compile` deixaria aqui um __pycache__ com o .pyc.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["perigoso.py"]


def test_arquivo_que_nao_e_python_nao_e_verificado(tmp_path):
    f = tmp_path / "app.js"
    f.write_text("const x = ;\n")
    assert dbg.verificar(f) == []


def test_binario_nao_e_lido(tmp_path):
    f = tmp_path / "coisa.py"
    f.write_bytes(b"\x00\x01\x02" * 10)
    with pytest.raises(dbg.CodigoIlegivel):
        dbg.ler_codigo(f)


def test_arquivo_grande_manda_a_zona_do_erro():
    texto = "\n".join(f"x{i} = {i}" for i in range(1, 5001))
    trecho, primeira, ultima = dbg.trecho_numerado(texto, [4000], max_chars=2000)
    assert primeira < 4000 < ultima
    assert "4000| x4000 = 4000" in trecho
    assert len(trecho) <= 2000


# ------------------------------------------------ fala curta x relatório
def test_separador_fala_so_o_resumo_mesmo_em_pedacos():
    resposta = ("RESUMO: Falta os dois pontos na linha 3. A função soma não compila.\n"
                "===\n## Problemas\n- **Linha 3**: falta ':'.\n\n## Correção sugerida\n"
                "```python\ndef soma(a, b):\n```\n")
    s = dbg.SeparadorResumo()
    falado = "".join(s.push(resposta[i:i + 3]) for i in range(0, len(resposta), 3))
    falado += s.fechar()
    assert falado.strip() == "Falta os dois pontos na linha 3. A função soma não compila."
    assert "RESUMO" not in falado and "=" not in falado
    assert s.relatorio.startswith("## Problemas") and "def soma" in s.relatorio


def test_separador_sem_formato_fala_tudo_e_relatorio_leva_tudo():
    s = dbg.SeparadorResumo()
    falado = s.push("O erro está na linha 3.") + s.fechar()
    assert falado == "O erro está na linha 3."
    assert s.relatorio == "O erro está na linha 3."


def test_relatorio_gravado_com_o_nome_certo(tmp_path):
    arq = tmp_path / "app.py"
    arq.write_text("x = 1\n")
    agora = time.mktime((2026, 10, 9, 14, 32, 0, 0, 0, -1))
    destino = dbg.gravar_relatorio(tmp_path / "debug", arq, "Resumo.", "## Problemas\n- nada",
                                   [dbg.Verificacao("compilação", True)], "debuga",
                                   editor="VS Code", agora=agora)
    assert destino.name == "2026-10-09_1432_app.py.md"
    texto = destino.read_text(encoding="utf-8")
    assert "## Problemas" in texto and "nada foi alterado nem executado" in texto
    # Segundo debug no mesmo minuto não apaga o primeiro.
    outro = dbg.gravar_relatorio(tmp_path / "debug", arq, "R", "A", [], "x", agora=agora)
    assert outro != destino and destino.exists()


# ------------------------------------------------------ no assistente
RESPOSTA_LLM = ("RESUMO: Falta os dois pontos no fim da linha 3, na definição da função soma. "
                "Por isso o arquivo inteiro nem chega a compilar. "
                "O resto do código parece correto. "
                "Esta quarta frase já não deve ser falada.\n"
                "===\n## Problemas\n- **Linha 3**: falta ':' depois de `def soma(a, b)`.\n\n"
                "## Correção sugerida\n```python\ndef soma(a, b):  # faltava ':'\n"
                "    return a + b\n```\n")


@pytest.fixture
def projeto(tmp_path, monkeypatch):
    arq = tmp_path / "projeto" / "ruim.py"
    arq.parent.mkdir()
    arq.write_text(CODIGO_COM_ERRO)
    aberto = editor.ArquivoAberto(editor="VS Code", caminho=arq, projeto="projeto")
    monkeypatch.setattr(editor, "localizar_arquivo_aberto", lambda: aberto)
    monkeypatch.setattr(sys, "platform", "win32")
    return arq


def test_debug_fala_curto_e_grava_o_relatorio(tmp_path, projeto, _sem_bloco_de_notas):
    a = montar_assistente(tmp_path, RESPOSTA_LLM)
    antes = (projeto.read_bytes(), projeto.stat().st_mtime_ns)
    pedidos = []
    stream_original = a.llm.stream
    a.llm.stream = lambda msgs, stop_flag=None: (pedidos.append(msgs), stream_original(msgs, stop_flag))[1]

    eventos = list(a.ask("Jarvis, debuga este código"))
    frases = [e.text for e in eventos if e.kind == "sentence"]
    # Três frases do resumo + o aviso do relatório; a quarta não é falada.
    assert len(frases) == 4
    assert "linha 3" in frases[0] and "quarta" not in " ".join(frases)
    assert not any("=" in f or "RESUMO" in f or "def " in f for f in frases)
    assert "Bloco de notas" in frases[-1]

    relatorios = list((tmp_path / "debug").glob("*_ruim.py.md"))
    assert len(relatorios) == 1 and _sem_bloco_de_notas == relatorios
    texto = relatorios[0].read_text(encoding="utf-8")
    assert "def soma(a, b):  # faltava ':'" in texto
    assert "linha 3" in texto                     # a verificação automática

    # O modelo recebeu o código numerado e o erro do compilador.
    conteudo = pedidos[0][-1]["content"]
    assert "3| def soma(a, b)" in conteudo and "SyntaxError" in conteudo
    # Nada mudou no projeto do utilizador.
    assert (projeto.read_bytes(), projeto.stat().st_mtime_ns) == antes
    assert sorted(p.name for p in projeto.parent.iterdir()) == ["ruim.py"]
    final = [e for e in eventos if e.kind == "done"][-1]
    assert final.timings["modo"] == "debug"


def test_debug_vem_antes_da_busca_de_arquivos(tmp_path, projeto):
    """"onde está o bug?" também casa na busca ("onde está <termo>")."""
    class FerramentasQueNaoPodemCorrer:
        def executar(self, *_a, **_k):
            raise AssertionError("foi procurar um arquivo chamado 'bug'")

    a = montar_assistente(tmp_path, RESPOSTA_LLM, ferramentas=FerramentasQueNaoPodemCorrer())
    eventos = list(a.ask("onde está o bug?"))
    assert [e for e in eventos if e.kind == "done"][-1].timings["modo"] == "debug"


def test_modo_servidor_responde_que_precisa_do_pc(tmp_path, monkeypatch):
    a = montar_assistente(tmp_path, "nao deve ser chamado")
    a.cfg.ferramentas.habilitadas = False
    monkeypatch.setattr(editor, "localizar_arquivo_aberto",
                        lambda: pytest.fail("no servidor não há editor para procurar"))
    eventos = list(a.ask("Jarvis, o que está errado neste código?"))
    final = [e for e in eventos if e.kind == "done"][-1]
    assert "preciso do PC" in final.text
    assert not a.llm.completou


def test_sem_editor_responde_o_motivo_sem_chamar_o_modelo(tmp_path, monkeypatch):
    a = montar_assistente(tmp_path, "nao deve ser chamado")
    monkeypatch.setattr(sys, "platform", "win32")

    def sem_editor():
        raise editor.FalhaEditor("Não encontrei nenhuma janela do VS Code nem do Cursor aberta.")

    monkeypatch.setattr(editor, "localizar_arquivo_aberto", sem_editor)
    final = [e for e in a.ask("debuga este código") if e.kind == "done"][-1]
    assert "Não encontrei nenhuma janela" in final.text
    assert not a.llm.completou


def test_portao_de_seguranca_e_consultado(tmp_path, projeto):
    a = montar_assistente(tmp_path, RESPOSTA_LLM)
    perguntas = []
    permite = a.seguranca.permite

    def espiao(cap):
        perguntas.append(cap)
        return permite(cap)

    a.seguranca.permite = espiao
    list(a.ask("debuga este código"))
    assert "debugar_codigo" in perguntas
    assert permite("debugar_codigo") == (True, "")   # nível de leitura
