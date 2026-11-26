"""Testes do Modo Aula e do cooldown.

O cenário testado é o do usuário: ele está gravando uma aula, fala
naturalmente, e o assistente precisa sugerir o que abrir SEM falar e SEM
encher a fila de repetições.
"""
from __future__ import annotations

import time

import pytest

from adapters.catalogo import Catalogo
from core.aula import ModoAula
from core.cooldown import CooldownManager


@pytest.fixture
def aula(tmp_path):
    cat = Catalogo(tmp_path / "c.db")
    return ModoAula(catalogo=cat, cooldown=CooldownManager(duracao_s=1800))


def test_nao_sugere_nada_desligado(aula):
    assert aula.processar("vou mostrar o Claude") == []


def test_o_cenario_do_usuario(aula):
    """A frase exata que ele deu como exemplo."""
    aula.ativar()
    novas = aula.processar(
        "fala pessoal, bem vindos a mais uma aula, e na aula de hoje vou "
        "mostrar como conectar o Claude com o 9router")
    tipos = {(s.tipo, s.alvo) for s in novas}
    assert ("abrir", "Claude") in tipos, "ferramenta do catálogo -> abrir"
    assert ("buscar", "9router") in tipos, "termo desconhecido -> buscar no Google"


def test_saudacao_sem_verbo_gatilho_nao_sugere(aula):
    aula.ativar()
    assert aula.processar("fala pessoal, bem vindos a mais uma aula") == []
    assert aula.processar("então é isso, valeu galera") == []


def test_negacao_bloqueia(aula):
    """"não vamos usar o ChatGPT" não pode abrir o ChatGPT."""
    aula.ativar()
    assert aula.processar("hoje não vamos usar o ChatGPT") == []
    assert aula.processar("vou mostrar sem o Midjourney dessa vez") == []
    assert aula.processar("em vez de usar o Gemini, vamos de Claude") == []


def test_nao_duplica_na_fila(aula):
    aula.ativar()
    aula.processar("vou mostrar o Claude")
    novas = aula.processar("vou mostrar o Claude de novo")
    assert novas == [], "já está pendente na fila"
    assert len(aula.pendentes()) == 1


def test_cooldown_por_ferramenta_e_independente(aula):
    aula.ativar()
    aula.processar("vou mostrar o Claude")
    aula.aceitar(aula.pendentes()[0].id)

    # Claude entra em cooldown...
    assert aula.processar("vou usar o Claude outra vez") == []
    # ...mas outra ferramenta não é afetada
    novas = aula.processar("agora vou testar o Ollama")
    assert {s.alvo for s in novas} == {"Ollama"}


def test_cooldown_conta_as_mencoes_suprimidas(aula):
    """A linha do tempo mostra 'mencionado mais N vezes' — informação útil
    sobre a aula, em vez de silêncio."""
    aula.ativar()
    aula.processar("vou mostrar o Claude")
    aula.aceitar(aula.pendentes()[0].id)
    for _ in range(3):
        aula.processar("olha o Claude aqui")
    assert aula.cooldown.suprimidas("Claude") == 3


def test_recusar_tira_da_fila(aula):
    aula.ativar()
    aula.processar("vou mostrar o Claude")
    s = aula.pendentes()[0]
    assert aula.recusar(s.id)
    assert aula.pendentes() == []


def test_aceitar_duas_vezes_nao_repete_cooldown(aula):
    aula.ativar()
    aula.processar("vou mostrar o Claude")
    s = aula.pendentes()[0]
    assert aula.aceitar(s.id) is not None
    assert aula.aceitar(s.id) is None, "sugestão já usada não pode ser reaceita"


def test_ruido_tecnico_nao_vira_sugestao(aula):
    """'pdf', 'mp4', 'python3' passam pelo regex de produto mas não são
    ferramentas para abrir."""
    aula.ativar()
    novas = aula.processar("vou mostrar como exportar em mp4 e pdf no python3")
    assert [s.alvo for s in novas] == []


def test_linha_do_tempo_e_export(aula):
    aula.ativar()
    aula.processar("vou mostrar o Claude")
    aula.aceitar(aula.pendentes()[0].id)
    md = aula.exportar_markdown()
    assert "# Aula" in md
    assert "**Claude**" in md
    assert "## Transcrição" in md
    assert "vou mostrar o Claude" in md


def test_desativar_resume_a_sessao(aula):
    aula.ativar()
    aula.processar("vou mostrar o Claude")
    resumo = aula.desativar()
    assert "encerrado" in resumo
    assert not aula.ativa


# ---------------------------------------------------------------- cooldown
def test_cooldown_expira():
    cd = CooldownManager(duracao_s=1)
    cd.registrar("Claude")
    assert cd.em_cooldown("Claude")
    # Folga de 0,5 s e não de 0,1: com a suíte inteira a correr, 100 ms não
    # chegavam e o teste falhava de vez em quando sem nada estar errado.
    time.sleep(1.5)
    assert not cd.em_cooldown("Claude")


def test_cooldown_liberar_manual():
    cd = CooldownManager(duracao_s=1800)
    cd.registrar("Chrome")
    assert cd.liberar("Chrome")
    assert not cd.em_cooldown("Chrome")


def test_cooldown_ignora_maiusculas_e_espacos():
    cd = CooldownManager(duracao_s=1800)
    cd.registrar("VS Code")
    assert cd.em_cooldown("vs code")
    assert cd.em_cooldown("  VS CODE  ")


# ------------------------------------------------- filtro por perfil ativo
def test_o_perfil_de_trabalho_nao_esconde_ferramenta_de_ia_local(tmp_path):
    """Regressão do bug achado ao vivo.

    Os perfis listavam categorias inventadas ("desenvolvimento",
    "produtividade") em vez das que o catálogo produz. Em Trabalho, dizer
    "roda isso no Ollama" não gerava sugestão alguma: a categoria real é
    "IA Local", não estava na lista, e o filtro barrava sem deixar rastro.
    """
    from core.perfis import GerenciadorPerfis

    cat = Catalogo(tmp_path / "c.db")
    perfis = GerenciadorPerfis()                    # começa em Trabalho
    a = ModoAula(catalogo=cat, cooldown=CooldownManager(duracao_s=1800),
                 perfis=perfis)
    a.ativar()
    novas = a.processar("depois a gente roda isso no Ollama")
    assert [(s.tipo, s.alvo) for s in novas] == [("abrir", "Ollama")]


def test_o_perfil_barra_categoria_fora_dele_e_registra_o_motivo(tmp_path):
    """Barrar é correto; barrar em silêncio é como o bug acima passou."""
    from core.perfis import GerenciadorPerfis

    cat = Catalogo(tmp_path / "c.db")
    perfis = GerenciadorPerfis()
    a = ModoAula(catalogo=cat, cooldown=CooldownManager(duracao_s=1800),
                 perfis=perfis)
    a.ativar()

    # Uma ferramenta de Mídia: fora do perfil Trabalho, dentro de Casa.
    cat.upsert(nome="Spotify", categoria="Mídia", descricao="música",
               url="https://open.spotify.com", forma="site")

    assert a.processar("vou mostrar o Spotify pra vocês") == []
    motivos = [i.detalhe for i in a.linha if i.tipo == "suprimida"]
    assert any("perfil" in m for m in motivos), \
        f"o descarte precisa dizer o porquê; anotações: {motivos}"

    perfis.trocar("casa")
    a.cooldown.limpar()
    novas = a.processar("agora sim, vou abrir o Spotify")
    assert [s.alvo for s in novas] == ["Spotify"]


# ------------------- abertura automática: o gatilho é a autorização
@pytest.fixture
def aula_auto(tmp_path):
    cat = Catalogo(tmp_path / "c.db")
    return ModoAula(catalogo=cat, cooldown=CooldownManager(duracao_s=1800),
                    automatico=True)


@pytest.mark.parametrize("fala", [
    "vamos abrir o Claude",
    "abre o Claude aí",
    "abra o Claude pra gente ver",
    "agora vou abrir o Claude",
    "abrindo o Claude aqui",
])
def test_pedido_explicito_de_abrir_dispensa_o_cartao(aula_auto, fala):
    """"Abrir" é inequívoco — e é por isso que pode dispensar a confirmação."""
    aula_auto.ativar()
    novas = aula_auto.processar(fala)
    assert len(novas) == 1 and novas[0].automatica is True


@pytest.mark.parametrize("fala", [
    "vou mostrar o Claude pra vocês",
    "dá pra conectar o Claude com outras coisas",
    "hoje vamos usar o Claude",
    "roda isso no Claude",
])
def test_falar_sobre_a_ferramenta_continua_sendo_so_sugestao(aula_auto, fala):
    """Numa aula você cita ferramentas o tempo todo.

    Nenhuma dessas frases é um pedido para a janela pular na frente da câmera
    no meio da gravação.
    """
    aula_auto.ativar()
    novas = aula_auto.processar(fala)
    assert len(novas) == 1 and novas[0].automatica is False


def test_negacao_bloqueia_ate_com_o_verbo_abrir(aula_auto):
    """"Não vamos abrir o ChatGPT" não pode abrir o ChatGPT."""
    aula_auto.ativar()
    assert aula_auto.processar("hoje não vamos abrir o ChatGPT") == []


def test_termo_desconhecido_nunca_abre_sozinho(aula_auto):
    """Abrir algo que ele não conhece seria jogar uma busca na tela."""
    aula_auto.ativar()
    novas = aula_auto.processar("vamos abrir o 9router pra ver como é")
    assert [(s.tipo, s.automatica) for s in novas] == [("buscar", False)]


def test_com_automatico_desligado_nada_abre_sozinho(tmp_path):
    """A chave do config continua sendo o interruptor mestre."""
    cat = Catalogo(tmp_path / "c.db")
    a = ModoAula(catalogo=cat, cooldown=CooldownManager(duracao_s=1800),
                 automatico=False)
    a.ativar()
    novas = a.processar("vamos abrir o Claude")
    assert len(novas) == 1 and novas[0].automatica is False


def test_o_perfil_e_o_cooldown_continuam_valendo(tmp_path):
    """Abrir sem cartão não pode furar as outras barreiras."""
    from core.perfis import GerenciadorPerfis

    cat = Catalogo(tmp_path / "c.db")
    cat.upsert(nome="Spotify", categoria="Mídia", url="https://open.spotify.com",
               forma="site")
    cool = CooldownManager(duracao_s=1800)
    a = ModoAula(catalogo=cat, cooldown=cool, automatico=True,
                 perfis=GerenciadorPerfis())      # Trabalho: sem Mídia
    a.ativar()
    assert a.processar("vamos abrir o Spotify") == [], "o perfil tem de barrar"

    novas = a.processar("vamos abrir o Claude")
    assert novas[0].automatica is True
    cool.registrar("Claude")
    assert a.processar("vamos abrir o Claude de novo") == [], "cooldown tem de barrar"


def test_todo_gatilho_de_abertura_passa_pelo_gatilho_geral():
    """Invariante entre as duas listas.

    GATILHO_ABERTURA só é consultado depois que VERBOS_GATILHO deixa passar.
    Uma forma verbal presente lá e ausente aqui vira um pedido de abertura
    ignorado em silêncio — foi o que aconteceu com "abra" e "abrindo".
    """
    from core.aula import GATILHO_ABERTURA, VERBOS_GATILHO

    for forma in ("abre", "abra", "abram", "abrir", "abrindo"):
        frase = f"{forma} o Claude"
        assert GATILHO_ABERTURA.search(frase), forma
        assert VERBOS_GATILHO.search(frase), (
            f"{forma!r} autoriza abrir mas não passa no gatilho geral")


def test_pedir_para_abrir_promove_o_cartao_que_ja_estava_na_fila(aula_auto):
    """Falha vista ao vivo, na sequência mais natural de uma aula.

    "Vou mostrar o X" cria a sugestão; o "vamos abrir o X" logo depois era
    descartado pela deduplicação e não abria nada. O pedido explícito não é
    duplicata — é a autorização do cartão que está pendente.
    """
    aula_auto.ativar()
    primeiro = aula_auto.processar("hoje vou mostrar o Claude pra vocês")
    assert [s.automatica for s in primeiro] == [False]

    segundo = aula_auto.processar("então vamos abrir o Claude agora")
    assert len(segundo) == 1, "o pedido explícito foi engolido pela dedup"
    assert segundo[0].automatica is True
    assert segundo[0].id == primeiro[0].id, "deve ser o MESMO cartão, promovido"


def test_repetir_a_citacao_sem_pedir_para_abrir_continua_deduplicando(aula_auto):
    """Promover é só para quem pede; citar de novo continua sendo ruído."""
    aula_auto.ativar()
    aula_auto.processar("vou mostrar o Claude")
    assert aula_auto.processar("vou mostrar o Claude de novo") == []


# ------------------------------------------ o verbo vale para a oração dele
def test_so_sugere_o_que_vem_depois_do_verbo(aula):
    """"o gemini é bom mas vou mostrar o perplexity" sugeria os DOIS; o
    Gemini só tinha sido comentado (simulação de 28/09)."""
    aula.ativar()
    alvos = {s.alvo for s in aula.processar("o gemini é bom mas vou mostrar o perplexity")}
    assert alvos == {"Perplexity"}


def test_negacao_de_outra_oracao_nao_bloqueia(aula):
    aula.ativar()
    alvos = {s.alvo for s in aula.processar(
        "o gemini não é bom pra isso, mas vou mostrar o perplexity")}
    assert alvos == {"Perplexity"}


def test_nomes_em_minusculas_viram_busca(aula):
    """O Whisper escreve "langchain", sem a maiúscula que o detector pedia."""
    aula.ativar()
    alvos = {(s.tipo, s.alvo) for s in aula.processar(
        "vou usar o langchain e o llama index nesse exemplo")}
    assert alvos == {("buscar", "langchain"), ("buscar", "llama index")}


@pytest.mark.parametrize("fala", [
    "vou mostrar o código agora", "vou usar o prompt que fizemos",
    "vamos rodar o script", "vou mostrar como fazer o deploy",
    "vamos configurar o ambiente virtual", "vou mostrar no notebook",
])
def test_palavras_comuns_de_aula_nao_viram_cartao(aula, fala):
    aula.ativar()
    assert aula.processar(fala) == []


# ------------------------------------------------------- vistos a 01/10
def _alvos(sugestoes):
    return [(s.tipo, s.alvo) for s in sugestoes]


def test_nome_com_maiuscula_vira_busca(aula):
    """"Abram o Canva" não sugeria nada: "Canva" não tem cara de estrangeiro
    nem mistura letras e números — só a maiúscula no meio da frase o denuncia."""
    aula.ativar()
    s = aula.processar("Hoje vamos estudar a fotossíntese. Abram o Canva para fazermos um esquema.")
    assert ("buscar", "Canva") in _alvos(s)


def test_nome_de_varias_palavras_fica_inteiro(aula):
    aula.ativar()
    s = aula.processar("Agora vou usar o Visual Studio Code para isso.")
    assert ("buscar", "Visual Studio Code") in _alvos(s) or \
        any(t == "abrir" for t, _ in _alvos(s))


def test_pedido_de_pesquisa_vira_busca_do_tema(aula):
    """"Pesquisem sobre o ciclo de Calvin no Google": o pedido é o tema."""
    aula.ativar()
    s = aula.processar("A fórmula dá glicose. Pesquisem sobre o ciclo de Calvin no Google.")
    assert ("buscar", "ciclo de Calvin") in _alvos(s)
    s = aula.processar("Busquem por fotossíntese C4 na internet.")
    assert ("buscar", "fotossíntese C4") in _alvos(s)


def test_pesquisa_negada_ou_no_passado_nao_sugere(aula):
    aula.ativar()
    assert aula.processar("Não pesquisem sobre isso agora.") == []
    assert aula.processar("Eu procurei isso ontem e não achei nada.") == []


def test_o_nome_do_assistente_nao_vira_produto(aula):
    aula.ativar()
    assert aula.processar("Vamos ver o que o Jarvis acha.") == []
