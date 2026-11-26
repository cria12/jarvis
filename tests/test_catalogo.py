"""Testes do catálogo de ferramentas.

O foco: resolução de nome falado (onde o STT erra) e detecção de menções (a
base do Modo Aula). A descoberta do Menu Iniciar depende da máquina e por isso
não é testada aqui — foi verificada ao vivo, com 81 atalhos encontrados.
"""
from __future__ import annotations

import pytest

from adapters.catalogo import Catalogo


@pytest.fixture
def cat(tmp_path):
    return Catalogo(tmp_path / "cat.db")


def test_semeia_as_ferramentas_do_usuario(cat):
    from adapters.catalogo import SEMENTE

    assert cat.total() == len(SEMENTE)
    nomes = {f.nome for f in cat.listar()}
    assert {"ChatGPT", "Claude", "Gemini", "Perplexity", "Grok",
            "Midjourney", "Flux", "ElevenLabs", "Whisper", "Ollama"} <= nomes


def test_ficha_completa_por_ferramenta(cat):
    claude = cat.resolver("claude")
    assert claude.categoria == "IA"
    assert claude.url == "https://claude.ai"
    assert claude.precisa_login is True
    assert claude.tem_api is True
    assert claude.icone and claude.descricao
    assert claude.forma == "site"


def test_resolve_apesar_de_erro_do_stt(cat):
    """O Whisper erra nomes próprios o tempo todo; exigir grafia exata
    faria o comando falhar por causa de uma vogal."""
    casos = {"olhama": "Ollama", "olama": "Ollama", "chat gpt": "ChatGPT",
             "perplexidade": "Perplexity", "eleven labs": "ElevenLabs",
             "mid journey": "Midjourney", "cloud": "Claude"}
    for falado, esperado in casos.items():
        f = cat.resolver(falado)
        assert f is not None and f.nome == esperado, f"{falado!r} -> {f}"


def test_nao_inventa_ferramenta(cat):
    assert cat.resolver("programa que nao existe em lugar nenhum") is None
    assert cat.resolver("") is None


def test_mencoes_na_frase_de_aula(cat):
    """O caso que motivou o Modo Aula, com a frase do usuário."""
    frase = ("fala pessoal, bem vindos a mais uma aula, e na aula de hoje vou "
             "mostrar como conectar o Claude com o 9router")
    achadas = {f.nome for f in cat.mencoes(frase)}
    assert "Claude" in achadas
    assert "9router" not in achadas, "termo desconhecido não vira menção — vai para a web"


def test_mencoes_casam_palavra_inteira(cat):
    """Sem esta regra, 'IA' acharia 'Ollama' e 'grok' acharia 'grokking'."""
    assert cat.mencoes("estava grokking o problema") == []
    assert {f.nome for f in cat.mencoes("usei o Grok ontem")} == {"Grok"}


def test_desligar_ferramenta_a_esconde(cat):
    cat.definir("Grok", status="inativo")
    assert cat.resolver("grok") is None
    assert "Grok" not in {f.nome for f in cat.listar()}
    from adapters.catalogo import SEMENTE

    assert cat.total(so_ativos=False) == len(SEMENTE), "desligar não apaga o registro"


def test_apelido_do_usuario_sobrevive(cat):
    """Curadoria manual não pode ser sobrescrita por redescoberta."""
    cat.definir("Claude", apelidos="claudinho,meu assistente")
    cat.semear()                      # simula reexecução da semeadura
    assert cat.resolver("claudinho").nome == "Claude"


def test_categorias_agrupam(cat):
    cats = cat.categorias()
    from adapters.catalogo import SEMENTE

    esperado = sum(1 for i in SEMENTE if i["categoria"] == "IA")
    assert cats.get("IA") == esperado
    assert cats.get("Imagem") == 2


def test_alvo_depende_da_forma(cat):
    assert cat.resolver("claude").alvo.startswith("https://")
    ollama = cat.resolver("ollama")
    assert ollama.forma == "local"


# ------------------------------------- desambiguação por chave mais longa
def test_claude_code_nao_e_sequestrado_pelo_apelido_code(tmp_path):
    """Falha real numa aula gravada: "Claude Code" abria o Visual Studio Code.

    O VS Code ganha o apelido automático "code", que está contido em
    "claude code". Vencia a primeira chave da ordem de inserção; agora vence
    a mais longa, que é a que explica mais do que a pessoa disse.
    """
    cat = Catalogo(tmp_path / "c.db")
    cat.upsert(nome="Visual Studio Code", categoria="Editor",
               executavel="code.exe", forma="app", apelidos="code,visual")
    # Frases, não nomes exatos: é assim que o alvo chega quando vem da fala,
    # e é só nesse estágio "contido" que a chave mais longa decide. Um nome
    # escrito certinho nem chega lá — casa exato antes.
    assert cat.resolver("abre o claude code pra mim").nome == "Claude Code"
    assert cat.resolver("abre o visual studio code ai").nome == "Visual Studio Code"
    assert cat.resolver("Claude Code").nome == "Claude Code"
    assert cat.resolver("code").nome == "Visual Studio Code"


@pytest.mark.parametrize("dito", ["Cloud Code", "cloud code", "claud code",
                                  "clode code", "Claude Code"])
def test_erros_de_transcricao_de_claude_code_resolvem(tmp_path, dito):
    """Os apelidos são erros REAIS do Whisper, não variações imaginadas."""
    assert Catalogo(tmp_path / "c.db").resolver(dito).nome == "Claude Code"


def test_toda_semente_usa_categoria_que_o_catalogo_conhece():
    """Guarda contra o erro que eu mesmo cometi ao cadastrar o Claude Code.

    Uma categoria fora de ICONES não tem ícone e, pior, some das sugestões do
    Modo Aula: o filtro de perfil compara contra esse mesmo vocabulário.
    """
    from adapters.catalogo import ICONES, SEMENTE

    invalidas = {i["nome"]: i["categoria"] for i in SEMENTE
                 if i["categoria"] not in ICONES}
    assert not invalidas, (
        f"categorias desconhecidas: {invalidas}. Válidas: {sorted(ICONES)}")


def test_uma_ferramenta_citada_nao_vira_tres_cartoes(tmp_path):
    """Falha real: dizer "Claude Code" na aula sugeria três coisas.

    "Claude" está contido no nome, e "code" é o apelido automático do VS Code.
    Três aprovações para uma única ferramenta citada é ruído — e ruído no meio
    de uma gravação é exatamente o que o Modo Aula existe para evitar.
    """
    cat = Catalogo(tmp_path / "c.db")
    cat.upsert(nome="Visual Studio Code", categoria="Editor",
               executavel="code.exe", forma="app", apelidos="code,visual")
    assert [f.nome for f in cat.mencoes("vou mostrar o Claude Code de novo")] \
        == ["Claude Code"]


def test_ferramentas_diferentes_na_mesma_frase_continuam_todas(tmp_path):
    """Desambiguar não pode virar engolir: duas citações, dois cartões."""
    cat = Catalogo(tmp_path / "c.db")
    achadas = {f.nome for f in cat.mencoes("vou usar o Claude e depois o Ollama")}
    assert achadas == {"Claude", "Ollama"}


def test_citar_so_a_parte_menor_ainda_funciona(tmp_path):
    """"Claude" sozinho continua sendo o Claude, não o Claude Code."""
    cat = Catalogo(tmp_path / "c.db")
    assert [f.nome for f in cat.mencoes("vou abrir o Claude hoje")] == ["Claude"]


# ------------------------------------------------ resolver por palavra (01/10)
def _com_apps_do_pc(cat):
    """Como a descoberta do Menu Iniciar grava (apelidos automáticos)."""
    from adapters.catalogo import _apelidos_de

    for nome in ("OBS Studio", "NVIDIA App", "Google Cloud SDK Shell",
                 "Google Drive", "Android Studio"):
        cat.upsert(nome=nome, icone="", categoria="App", descricao="",
                   url="", executavel=f"C:/{nome}.lnk", forma="app",
                   origem="menu_iniciar", apelidos=_apelidos_de(nome))
    # Como estavam gravados ANTES do filtro de genéricos.
    cat.definir("NVIDIA App", apelidos="app,nvidia")
    return cat


def test_obsidian_nao_e_o_obs(cat):
    """O apelido "obs" estava contido em "obsidian": abria o OBS Studio."""
    _com_apps_do_pc(cat)
    assert cat.resolver("Obsidian") is None
    assert cat.resolver("obs").nome == "OBS Studio"


def test_apelido_generico_nao_escolhe_programa(cat):
    """"NVIDIA App" tinha o apelido "app": "whatsapp"/"whats app" abriam a NVIDIA."""
    _com_apps_do_pc(cat)
    for dito in ("whats app", "whatsapp", "app", "studio"):
        r = cat.resolver(dito)
        assert r is None or r.nome not in ("NVIDIA App", "OBS Studio", "Android Studio"), dito
    assert cat.resolver("nvidia").nome == "NVIDIA App"


def test_parte_do_nome_escolhe_o_nome_mais_curto(cat):
    _com_apps_do_pc(cat)
    assert cat.resolver("google drive").nome == "Google Drive"
    assert cat.resolver("cloud sdk shell").nome == "Google Cloud SDK Shell"


def test_apelidos_novos_ja_nascem_sem_genericos():
    from adapters.catalogo import _apelidos_de

    assert "app" not in _apelidos_de("NVIDIA App").split(",")
    assert "studio" not in _apelidos_de("OBS Studio").split(",")
    assert "chrome" in _apelidos_de("Google Chrome").split(",")
