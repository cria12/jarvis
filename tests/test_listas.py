"""Listas por voz (core/listas.py) e a lista de tarefas.

Tudo sobre uma MemoriaPermanente real numa pasta temporária: os itens são
fatos com categoria "lista-<nome>", e é isso que os faz viajar pela ponte.
Nada aqui toca em data/jarvis.db.
"""
from __future__ import annotations

import pytest

from core import listas
from core.generator import remover_vocativo
from core.listas import PedidoLista, detectar, executar
from core.memoria_permanente import MemoriaPermanente, validar_item
from core.tools import detectar_memoria, pedido_do_pc


@pytest.fixture
def mem(tmp_path):
    return MemoriaPermanente(tmp_path / "pc.db")


def _fazer(mem, fala):
    pedido = detectar(remover_vocativo(fala))
    assert pedido is not None, fala
    return executar(pedido, mem)


# ------------------------------------------------------------------ deteção
@pytest.mark.parametrize("fala,acao,lista,itens", [
    ("adiciona leite e ovos à lista de compras", "adicionar", "compras", ["leite", "ovos"]),
    ("Jarvis, põe pão na minha lista", "adicionar", "compras", ["pão"]),
    ("coloca o leite na lista, por favor", "adicionar", "compras", ["leite"]),
    ("anota leite na lista de compras", "adicionar", "compras", ["leite"]),
    ("adiciona ovos à lista do supermercado", "adicionar", "compras", ["ovos"]),
    ("adiciona à lista de compras: leite, ovos e pão", "adicionar", "compras",
     ["leite", "ovos", "pão"]),
    ("adiciona na lista de compras leite e ovos", "adicionar", "compras", ["leite", "ovos"]),
    ("põe na lista manteiga", "adicionar", "compras", ["manteiga"]),
    ("adiciona Duna à lista de filmes", "adicionar", "filmes", ["Duna"]),
    ("tira o leite da lista", "tirar", "compras", ["leite"]),
    ("remove o pão de forma da lista de compras", "tirar", "compras", ["pão de forma"]),
    ("o que está na lista de compras?", "mostrar", "compras", []),
    ("lê a minha lista de tarefas", "mostrar", "tarefas", []),
    ("o que preciso comprar?", "mostrar", "compras", []),
    ("lista de compras", "mostrar", "compras", []),
    ("limpa a lista de compras", "limpar", "compras", []),
    ("apaga a lista de compras", "limpar", "compras", []),
    ("apaga tudo da lista de compras", "limpar", "compras", []),
    ("esvazia a lista de filmes", "limpar", "filmes", []),
    ("que listas tenho?", "listas", "compras", []),
    ("quais são as minhas listas", "listas", "compras", []),
])
def test_frases_de_lista(fala, acao, lista, itens):
    p = detectar(remover_vocativo(fala))
    assert p is not None and (p.acao, p.lista, p.itens) == (acao, lista, itens)


@pytest.mark.parametrize("fala,acao,itens", [
    ("adiciona à minha lista de tarefas ligar ao contabilista", "adicionar",
     ["ligar ao contabilista"]),
    # Numa tarefa o "e" é parte dela; só a vírgula separa.
    ("adiciona à minha lista de tarefas: comprar pão e leite, ligar à mãe", "adicionar",
     ["comprar pão e leite", "ligar à mãe"]),
    ("nova tarefa: gravar o vídeo do teleponto", "adicionar", ["gravar o vídeo do teleponto"]),
    ("marca ligar ao João como feito", "feito", ["ligar ao João"]),
    ("terminei a tarefa editar o vídeo", "feito", ["editar o vídeo"]),
    ("a tarefa editar o vídeo está feita", "feito", ["editar o vídeo"]),
    ("quais são as minhas tarefas?", "mostrar", []),
    ("o que tenho para fazer?", "mostrar", []),
])
def test_frases_de_tarefas(fala, acao, itens):
    p = detectar(fala)
    assert p is not None and (p.acao, p.lista, p.itens) == (acao, "tarefas", itens)


@pytest.mark.parametrize("fala", [
    "põe esta música na lista de reprodução",       # é do Spotify
    "lista os ficheiros da pasta",
    "quero comprar um carro",
    "já fiz o jantar",                               # conversa, sem "tarefa"
    "cria uma tarefa às 8 para ligar ao banco",      # tem hora: é do agendador
    "lembra que gosto de café",
    "vou fazer o jantar",
])
def test_nao_e_lista(fala):
    assert detectar(fala) is None


def test_lembrar_continua_a_ser_da_memoria():
    """A deteção das listas não rouba o "lembra que" da memória."""
    assert detectar("lembra que o meu carro é azul") is None
    assert detectar_memoria("lembra que o meu carro é azul")[0] == "lembrar"


# ----------------------------------------------------------------- execução
def test_adicionar_mostrar_tirar_limpar(mem):
    assert _fazer(mem, "adiciona leite e ovos à lista de compras") == \
        "Coloquei leite e ovos na lista de compras."
    assert _fazer(mem, "põe o leite e pão na lista") == \
        "Coloquei pão na lista de compras; leite já estava lá."
    assert _fazer(mem, "o que está na lista de compras?") == \
        "Na lista de compras: leite, ovos e pão."
    assert _fazer(mem, "tira os ovos e o queijo da lista") == \
        "Tirei ovos da lista de compras; queijo não estava lá."
    assert _fazer(mem, "limpa a lista de compras") == \
        "Limpei a lista de compras: tirei 2 itens."
    assert _fazer(mem, "o que preciso comprar?") == "A lista de compras está vazia."


def test_listas_com_nome_e_resumo(mem):
    assert _fazer(mem, "que listas tenho?").startswith("Você ainda não tem listas")
    _fazer(mem, "adiciona Duna e Alien à lista de filmes")
    _fazer(mem, "põe leite na lista")
    assert _fazer(mem, "quais são as minhas listas?") == \
        "Você tem 2 listas: filmes, com 2 itens e compras, com 1 item."
    assert _fazer(mem, "o que tem na lista de filmes?") == "Na lista de filmes: Duna e Alien."


def test_o_mesmo_item_em_listas_diferentes_nao_se_mistura(mem):
    """O nome da lista vai no TEXTO do fato: a memória identifica fatos pelo
    texto, e "leite" nas duas listas seria um fato só."""
    _fazer(mem, "adiciona leite à lista de compras")
    _fazer(mem, "adiciona leite à lista da festa")
    _fazer(mem, "tira o leite da lista de compras")
    assert _fazer(mem, "o que está na lista da festa?") == "Na lista de festa: leite."


def test_tirar_aceita_o_item_contido_sem_ambiguidade(mem):
    _fazer(mem, "adiciona leite magro e iogurte grego à lista")
    assert _fazer(mem, "tira o leite da lista") == "Tirei leite magro da lista de compras."
    _fazer(mem, "adiciona iogurte natural à lista")
    # Dois iogurtes: "iogurte" é ambíguo, não se tira nenhum.
    assert _fazer(mem, "tira o iogurte da lista").startswith("Não encontrei iogurte")


def test_tarefas_feitas(mem):
    _fazer(mem, "adiciona à minha lista de tarefas: ligar ao contabilista, editar o vídeo")
    _fazer(mem, "adiciona leite à lista de compras")
    assert _fazer(mem, "marca ligar ao contabilista como feito") == \
        "Feito! Tirei ligar ao contabilista da lista de tarefas."
    # Sem lista nomeada, procura também nas outras.
    assert _fazer(mem, "marca o leite como comprado") == \
        "Feito! Tirei leite da lista de compras."
    assert _fazer(mem, "quais são as minhas tarefas?") == "Na lista de tarefas: editar o vídeo."
    assert _fazer(mem, "marca dormir como feito").startswith("Não encontrei dormir")


def test_lista_longa_e_resumida_na_fala(mem):
    itens = ", ".join(f"item {i}" for i in range(20))
    _fazer(mem, f"adiciona à lista de compras: {itens}")
    frase = _fazer(mem, "o que está na lista de compras?")
    assert frase.startswith("Na lista de compras há 20 itens:") and frase.endswith("e mais 5.")


def test_sem_memoria_responde_sem_rebentar():
    assert "memória não está disponível" in executar(PedidoLista("mostrar"), None)


# ------------------------------------------------- memória: fora do prompt
def test_itens_de_lista_nao_entram_no_prompt_nem_no_que_sabes(mem):
    mem.lembrar("O usuário se chama Tiago", categoria="identidade")
    mem.lembrar("Gosto de leite com café")
    _fazer(mem, "adiciona leite à lista de compras")
    textos = [f.texto for f in mem.listar()]
    assert "Lista de compras: leite" not in textos and len(textos) == 2
    assert all("Lista de" not in f.texto for f in mem.relevantes("leite"))
    bloco = mem.bloco_para_prompt("quero leite")
    assert "Gosto de leite" in bloco and "Lista de compras" not in bloco
    assert "Lista de" not in mem.bloco_identidade()
    # "esquece o leite" é sobre fatos: não apaga o item da lista.
    assert mem.esquecer_por_texto("leite") == 1
    assert listas.itens_da_lista(mem, "compras")[0][1] == "leite"


# ------------------------------------------------------- sincronização PC↔VPS
def test_listas_sincronizam_pela_memoria(tmp_path):
    """A ponte troca `exportar_sync`/`aplicar_sync`; não há código novo."""
    pc = MemoriaPermanente(tmp_path / "pc.db")
    vps = MemoriaPermanente(tmp_path / "vps.db")
    mudancas = []
    pc.observar(mudancas.extend)
    _fazer(pc, "adiciona leite e ovos à lista de compras")
    assert len(mudancas) == 2                      # cada item vai à ponte na hora
    vps.aplicar_sync(pc.exportar_sync())
    assert _fazer(vps, "o que está na lista de compras?") == \
        "Na lista de compras: leite e ovos."
    # Tirado na VPS (Siri com o PC desligado), sai do PC quando a ponte volta.
    _fazer(vps, "tira o leite da lista")
    pc.aplicar_sync(vps.exportar_sync())
    assert _fazer(pc, "o que está na lista de compras?") == "Na lista de compras: ovos."


def test_a_categoria_passa_pela_validacao_da_sincronizacao():
    """Uma VPS já implantada valida a categoria com [\\w-]: "lista:compras"
    viraria "geral" do outro lado; "lista-compras" passa."""
    item = {"texto": "Lista de compras: leite", "em": 1000.0,
            "categoria": listas.categoria_da_lista("compras")}
    assert validar_item(item, 2000.0)["categoria"] == "lista-compras"
    assert listas.categoria_da_lista("músicas de verão") == "lista-musicas_de_verao"
    assert len(listas.categoria_da_lista("x" * 200)) <= 40


# ----------------------------------------------------------------- na VPS
@pytest.mark.parametrize("fala", ["adiciona leite à lista de compras",
                                  "o que está na lista de compras?",
                                  "marca ligar ao João como feito"])
def test_a_vps_trata_listas_sem_o_pc(fala):
    assert pedido_do_pc(fala) is None


# ------------------------------------------------------------ no assistente
def test_no_assistente_antes_da_memoria_e_sem_o_modelo(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    a.memoria = MemoriaPermanente(tmp_path / "j.db")
    final = [e for e in a.ask("Jarvis, anota leite na lista de compras")
             if e.kind == "done"][-1]
    assert final.text == "Coloquei leite na lista de compras."
    assert final.timings["modo"] == "lista"
    assert a.llm.completou is False
    assert a.memoria.listar() == []                # não virou um "fato" sobre o dono
