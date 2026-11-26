# -*- coding: utf-8 -*-
"""Perfis e plugins.

O que estes testes seguram: um perfil é conveniência, não elevação de
privilégio; e um plugin não pode se auto-conceder permissão nem derrubar o
assistente ao quebrar.
"""
import pytest

from core.perfis import GerenciadorPerfis, detectar_perfil
from core.plugins import GerenciadorPlugins


# ----------------------------------------------------------------- perfis
def test_perfil_comeca_em_trabalho():
    assert GerenciadorPerfis().ativo.nome == "trabalho"


def test_trocar_de_perfil_muda_o_que_e_sugerido():
    g = GerenciadorPerfis()
    assert not g.permite_categoria("Mídia")     # Trabalho não oferece Spotify
    g.trocar("casa")
    assert g.permite_categoria("Mídia")         # Casa oferece tudo


def test_todo_perfil_usa_categorias_QUE_O_CATALOGO_PRODUZ():
    """Regressão de um bug silencioso: slugs inventados barravam ferramentas.

    Os perfis listavam "desenvolvimento", "produtividade", "automacao" — nomes
    que o catálogo nunca gera. Resultado: em Trabalho, "roda isso no Ollama"
    não virava sugestão, porque a categoria real é "IA Local" e o filtro
    barrava calado. Este teste amarra as duas pontas.
    """
    from adapters.catalogo import ICONES

    conhecidas = {c.lower() for c in ICONES}
    for perfil in GerenciadorPerfis().perfis.values():
        invalidas = [c for c in perfil.categorias if c.lower() not in conhecidas]
        assert not invalidas, (
            f"perfil {perfil.nome} lista categorias que o catálogo não usa: "
            f"{invalidas}. As válidas são {sorted(ICONES)}")


def test_categoria_acentuada_do_catalogo_e_reconhecida():
    """O catálogo escreve para humano ler; comparar literal já custou caro."""
    g = GerenciadorPerfis()
    assert g.permite_categoria("Comunicação")
    assert g.permite_categoria("comunicacao")   # como a fala chegaria
    assert g.permite_categoria("IA Local")


def test_ferramenta_de_ia_local_e_sugerida_no_trabalho():
    """O caso exato que falhou ao vivo."""
    assert GerenciadorPerfis().permite_categoria("IA Local")


def test_perfil_desconhecido_nao_troca_nada():
    g = GerenciadorPerfis()
    assert g.trocar("academia") is None
    assert g.ativo.nome == "trabalho"


def test_nenhum_perfil_eleva_o_nivel_de_seguranca():
    """A regra que impede 'modo trabalho' de virar um atalho para escrita."""
    g = GerenciadorPerfis()
    for nome in list(g.perfis):
        g.trocar(nome)
        assert g.ativo.nivel == "leitura"


def test_perfil_ativo_sobrevive_ao_reinicio(tmp_path):
    arq = tmp_path / "perfil.json"
    GerenciadorPerfis(arquivo=arq).trocar("estudos")
    assert GerenciadorPerfis(arquivo=arq).ativo.nome == "estudos"


def test_arquivo_de_perfil_corrompido_nao_impede_de_subir(tmp_path):
    arq = tmp_path / "perfil.json"
    arq.write_text("{isto não é json", encoding="utf-8")
    assert GerenciadorPerfis(arquivo=arq).ativo.nome == "trabalho"


def test_o_tom_do_perfil_entra_no_prompt():
    g = GerenciadorPerfis()
    assert "Trabalho" in g.bloco_para_prompt()
    g.trocar("casa")
    assert "Casa" in g.bloco_para_prompt()


@pytest.mark.parametrize("frase,acao", [
    ("modo trabalho", "trocar"),
    ("Jarvis, muda pra modo casa", "trocar"),
    ("perfil de estudos", "trocar"),
    ("qual o meu perfil?", "qual"),
    ("que perfil está ativo", "qual"),
])
def test_comando_de_perfil_e_reconhecido(frase, acao):
    r = detectar_perfil(frase)
    assert r is not None and r[0] == acao


@pytest.mark.parametrize("frase", ["modo aula", "modo seguro", "abre o Chrome",
                                   "liberar edição", "o que tem na tela?"])
def test_perfil_nao_sequestra_as_outras_ordens_de_modo(frase):
    """'modo aula' e 'modo seguro' já têm dono; o perfil não pode roubá-los."""
    assert detectar_perfil(frase) is None


# ---------------------------------------------------------------- plugins
def _escrever(pasta, nome, corpo):
    (pasta / nome).write_text(corpo, encoding="utf-8")


BOM = '''
NOME = "somar"
DESCRICAO = "soma dois números"
CAPACIDADE = "ler_documentos"
PARAMETROS = {"a": {"type": "number"}, "b": {"type": "number"}}
OBRIGATORIOS = ["a", "b"]
def executar(argumentos):
    return {"ok": True, "texto": str(argumentos["a"] + argumentos["b"])}
'''


def test_plugin_valido_e_carregado_e_executa(tmp_path):
    _escrever(tmp_path, "somar.py", BOM)
    g = GerenciadorPlugins(tmp_path)
    assert list(g.plugins) == ["somar"]
    assert g.executar("somar", {"a": 2, "b": 3})["texto"] == "5"
    assert g.problemas == []


def test_plugin_com_capacidade_inventada_e_recusado(tmp_path):
    """A regra central: permissão não mora no plugin."""
    _escrever(tmp_path, "mau.py",
              BOM.replace('"ler_documentos"', '"fazer_tudo"'))
    g = GerenciadorPlugins(tmp_path)
    assert g.plugins == {}
    assert "fazer_tudo" in g.problemas[0]["motivo"]


def test_plugin_sem_capacidade_e_recusado(tmp_path):
    _escrever(tmp_path, "sem.py",
              BOM.replace('CAPACIDADE = "ler_documentos"\n', ""))
    g = GerenciadorPlugins(tmp_path)
    assert g.plugins == {}
    assert "CAPACIDADE" in g.problemas[0]["motivo"]


def test_plugin_nao_pode_sequestrar_ferramenta_nativa(tmp_path):
    _escrever(tmp_path, "ladrao.py", BOM.replace('"somar"', '"abrir_no_computador"'))
    g = GerenciadorPlugins(tmp_path, nomes_reservados={"abrir_no_computador"})
    assert g.plugins == {}
    assert "nativa" in g.problemas[0]["motivo"]


def test_plugin_quebrado_nao_derruba_os_outros(tmp_path):
    _escrever(tmp_path, "bom.py", BOM)
    _escrever(tmp_path, "ruim.py", "isto não é python válido ((((")
    g = GerenciadorPlugins(tmp_path)
    assert list(g.plugins) == ["somar"]
    assert len(g.problemas) == 1


def test_excecao_dentro_do_plugin_vira_texto_e_nao_estoura(tmp_path):
    _escrever(tmp_path, "explode.py", BOM.replace(
        'return {"ok": True, "texto": str(argumentos["a"] + argumentos["b"])}',
        'raise RuntimeError("boom")'))
    r = GerenciadorPlugins(tmp_path).executar("somar", {"a": 1, "b": 2})
    assert r["ok"] is False and "boom" in r["texto"]


def test_arquivo_com_underscore_e_ignorado(tmp_path):
    _escrever(tmp_path, "_ajudante.py", BOM)
    assert GerenciadorPlugins(tmp_path).plugins == {}


def test_pasta_inexistente_apenas_nao_carrega_nada(tmp_path):
    g = GerenciadorPlugins(tmp_path / "nao_existe")
    assert g.plugins == {} and g.problemas == []


def test_definicao_sai_no_formato_de_tool_calling(tmp_path):
    _escrever(tmp_path, "somar.py", BOM)
    d = GerenciadorPlugins(tmp_path).definicoes()[0]
    assert d["type"] == "function"
    assert d["function"]["name"] == "somar"
    assert set(d["function"]["parameters"]["properties"]) == {"a", "b"}


def test_o_plugin_de_exemplo_do_projeto_carrega():
    """Se hora.py quebrar, o exemplo que documenta o contrato mentiu."""
    from pathlib import Path
    pasta = Path(__file__).resolve().parent.parent / "plugins"
    g = GerenciadorPlugins(pasta)
    assert "que_horas_sao" in g.plugins, g.problemas
    assert g.executar("que_horas_sao", {})["ok"] is True


# ------------------------------------------------------- comandos nomeados
def _cfg_com_comandos(comandos):
    from core.config import ComandoCfg, ComandosCfg, FerramentasCfg
    cfg = FerramentasCfg()
    cfg.comandos = ComandosCfg(
        habilitados=True,
        lista=[ComandoCfg(**c) for c in comandos])
    return cfg


def _ferramentas(cfg, seguranca=None):
    from core.tools import Ferramentas
    return Ferramentas(cfg, seguranca=seguranca)


def test_comando_do_catalogo_roda_e_devolve_a_saida():
    import sys
    from core.tools import NOME_COMANDO
    cfg = _cfg_com_comandos([{"nome": "eco",
                              "comando": [sys.executable, "-c", "print('oi')"]}])
    r = _ferramentas(cfg).executar(NOME_COMANDO, {"nome": "eco"})
    assert r["ok"] is True and "oi" in r["saida"]


def test_comando_fora_do_catalogo_nao_roda():
    """A regra central: o nome serve para ACHAR, nunca para virar comando."""
    from core.tools import NOME_COMANDO
    cfg = _cfg_com_comandos([{"nome": "eco", "comando": ["cmd", "/c", "echo oi"]}])
    r = _ferramentas(cfg).executar(NOME_COMANDO, {"nome": "formatar o disco"})
    assert r["ok"] is False and "não conheço" in r["texto"]


def test_comando_exige_nivel_de_edicao():
    """No Modo PC Seguro (padrão) nada roda, mesmo estando no catálogo."""
    import sys
    from core.seguranca import SecurityManager
    from core.tools import NOME_COMANDO
    cfg = _cfg_com_comandos([{"nome": "eco",
                              "comando": [sys.executable, "-c", "print(1)"]}])
    r = _ferramentas(cfg, seguranca=SecurityManager()).executar(
        NOME_COMANDO, {"nome": "eco"})
    assert r["ok"] is False and r["tipo"] == "negada"


def test_programa_inexistente_vira_texto_e_nao_excecao():
    from core.tools import NOME_COMANDO
    cfg = _cfg_com_comandos([{"nome": "fantasma",
                              "comando": ["programa_que_nao_existe_xyz"]}])
    r = _ferramentas(cfg).executar(NOME_COMANDO, {"nome": "fantasma"})
    assert r["ok"] is False and "não achei" in r["texto"]


def test_atalho_de_voz_so_dispara_com_nome_conhecido():
    from core.tools import NOME_COMANDO, detectar_comando
    cfg = _cfg_com_comandos([{"nome": "status do ollama", "comando": ["ollama", "list"]}])
    assert detectar_comando("roda o status do ollama", cfg)[0] == NOME_COMANDO
    # Acento e caixa não podem atrapalhar: a fala erra os dois.
    assert detectar_comando("EXECUTA O STATUS DO OLLAMA", cfg) is not None
    for frase in ("roda o vídeo de novo", "abre o Chrome", "faz um resumo disso"):
        assert detectar_comando(frase, cfg) is None


def test_sem_comandos_no_config_o_atalho_nunca_dispara():
    from core.tools import detectar_comando
    assert detectar_comando("roda o backup", _cfg_com_comandos([])) is None


def test_os_comandos_do_config_do_projeto_sao_validos():
    """Se o exemplo do config.yaml não carregar, ele ensina errado."""
    from core.config import load_config
    lista = load_config().ferramentas.comandos.lista
    assert lista, "o config.yaml deveria trazer exemplos"
    for c in lista:
        assert c.comando, f"{c.nome} está sem nada para rodar"
        assert isinstance(c.comando, list)


# ------------------------------- o resultado do plugin chega até o usuário
def test_a_resposta_do_plugin_e_falada_em_vez_de_reescrita(tmp_path):
    """Regressão de uma falha vista AO VIVO.

    Sem o ramo de plugin no orquestrador, o resultado da ferramenta caía no
    vazio e o modelo gerava do zero: perguntado das horas, o JARVIS chamou o
    plugin certo e respondeu "Entendi! Se precisar de ajuda para organizar
    algo...". O texto do plugin é a resposta; o modelo não deve reescrevê-lo.
    """
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
    from test_voice import montar_assistente

    from core.plugins import GerenciadorPlugins

    pasta = tmp_path / "plugins"
    pasta.mkdir()
    (pasta / "oi.py").write_text(
        'NOME = "diz_oi"\n'
        'DESCRICAO = "diz oi"\n'
        'CAPACIDADE = "ler_documentos"\n'
        'PARAMETROS = {}\n'
        'def executar(argumentos):\n'
        '    return {"ok": True, "texto": "São quinze horas em ponto."}\n',
        encoding="utf-8")

    a = montar_assistente(tmp_path, "texto que o modelo geraria sozinho",
                          com_contexto=False)
    a.plugins = GerenciadorPlugins(pasta)

    class FerramentasFalsas:
        def executar(self, nome, argumentos):
            return a.plugins.executar(nome, argumentos)

    a.ferramentas = FerramentasFalsas()
    a.llm.decidir = lambda msgs, defs: {
        "texto": "", "chamadas": [{"nome": "diz_oi", "argumentos": {}}]}

    # Pergunta neutra de propósito: "que horas são?" agora é respondida
    # pelo relógio antes de chegar a qualquer plugin (core/relogio.py), e
    # este teste é sobre o plugin ser falado sem reescrita, não sobre horas.
    final = [e for e in a.ask("me cumprimenta") if e.kind == "done"][-1]
    assert final.text == "São quinze horas em ponto."
    assert final.timings["modo"] == "plugin"
