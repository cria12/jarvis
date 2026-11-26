# -*- coding: utf-8 -*-
"""Ações no ecrã por UI Automation: detetor, correspondência, salvaguardas.

Tudo com dublês — a UIA, a janela da frente e o anel. O conftest já faz
falhar qualquer teste que toque na UIA real ou abra o processo do realce.
"""
import os

import pytest

from adapters import uia as U
from core import acoes_ecra as A
from core.seguranca import CAPACIDADES, Nivel, SecurityManager


# --------------------------------------------------------------- dublês
def ctl(nome, tipo=U.BOTAO, ret=(10, 10, 80, 30), ativado=True, padroes=None,
        marcado=None, senha=False, so_leitura=False):
    if padroes is None:
        padroes = {U.BOTAO: {"invocar"}, U.CAIXA: {"alternar"}, U.OPCAO: {"selecionar"},
                   U.CAMPO: {"valor"}, U.LIGACAO: {"invocar"}}.get(tipo, {"invocar"})
    return U.Controlo(nome=nome, tipo=tipo, retangulo=ret, ativado=ativado,
                      padroes=frozenset(padroes), marcado=marcado, senha=senha,
                      so_leitura=so_leitura)


class LeitorFalso:
    """A mesma forma do LeitorUIA, a registar o que lhe pedem."""

    def __init__(self, controlos, titulo="Loja - Google Chrome", hwnd=100, pid=4242,
                 classe="Chrome_WidgetWin_1", ok=True):
        self.controlos = list(controlos)
        self.janela = U.JanelaFrente(hwnd=hwnd, titulo=titulo, classe=classe, pid=pid)
        self.ok = ok
        self.feito = []
        self.listagens = 0

    def disponivel(self):
        return (True, "") if self.ok else (False, "falta o pacote comtypes")

    def janela_da_frente(self):
        return self.janela

    def listar(self, hwnd):
        self.listagens += 1
        return list(self.controlos)

    def invocar(self, c):
        U._barreira(c)
        self.feito.append(("invocar", c.nome))

    def alternar(self, c):
        U._barreira(c)
        self.feito.append(("alternar", c.nome))

    def selecionar(self, c):
        U._barreira(c)
        self.feito.append(("selecionar", c.nome))

    def escrever(self, c, texto):
        U._barreira(c)
        self.feito.append(("escrever", c.nome, texto))


def seguranca_edicao():
    s = SecurityManager()
    s.solicitar(Nivel.EDICAO)
    s.confirmar("sim")
    return s


def acoes(controlos, seguranca=None, **kw):
    leitor = LeitorFalso(controlos, **kw)
    realces = []
    a = A.AcoesEcra(seguranca=seguranca if seguranca is not None else seguranca_edicao(),
                    leitor=leitor, realcar=lambda r: realces.append(r) or True)
    return a, leitor, realces


# --------------------------------------------------------------- detetor
@pytest.mark.parametrize("frase,acao,alvo,valor", [
    ("clica em entrar", "clicar", "entrar", ""),
    ("Clique em Seguinte.", "clicar", "Seguinte", ""),
    ("carrega no botão exportar", "clicar", "exportar", ""),
    ("aperta o botão OK", "clicar", "OK", ""),
    ("pode clicar em Seguinte, por favor", "clicar", "Seguinte", ""),
    ("toca no botão play", "clicar", "play", ""),
    ("marca o filtro em stock", "marcar", "stock", ""),
    ("desmarca a caixa newsletter", "desmarcar", "newsletter", ""),
    ("tira o visto da newsletter", "desmarcar", "newsletter", ""),
    ("escolhe envio expresso", "escolher", "envio expresso", ""),
    ("escolhe a opção Portugal", "escolher", "Portugal", ""),
    ("preenche o meu nome como Tiago", "escrever", "nome", "Tiago"),
    ("preenche o campo nome com Tiago", "escrever", "nome", "Tiago"),
    ("escreve Tiago no campo nome", "escrever", "nome", "Tiago"),
    ("põe 4000-123 no campo código postal", "escrever", "código postal", "4000-123"),
    ("onde está o botão exportar?", "mostrar", "exportar", ""),
    ("mostra-me onde clicar para exportar", "mostrar", "exportar", ""),
    ("onde é que eu clico para fazer login?", "mostrar", "login", ""),
])
def test_detetor_reconhece_as_ordens(frase, acao, alvo, valor):
    p = A.detectar(frase)
    assert p is not None and (p.acao, p.alvo, p.valor) == (acao, alvo, valor)


@pytest.mark.parametrize("frase", [
    "toca no Spotify",                      # música, não clique
    "marca uma reunião amanhã às 15",       # agenda
    "escolhe um filme para eu ver",         # conversa
    "seleciona tudo",
    "onde está o bug?",                     # é do modo debug
    "onde está o ficheiro do contrato?",    # é busca de ficheiros
    "abre o chrome",
    "o que é um botão?",
    "",
])
def test_detetor_nao_rouba_outras_frases(frase):
    assert A.detectar(frase) is None


def test_o_botao_dito_desempata_a_favor_dos_botoes():
    assert A.detectar("carrega no botão exportar").tipos_ditos == {U.BOTAO, U.BOTAO_DIVIDIDO}


# ---------------------------------------------------- lista negra e janelas
@pytest.mark.parametrize("nome", [
    "Comprar agora", "Finalizar compra", "Pagar", "Pay now", "Buy", "Checkout",
    "Place order", "Encomendar", "Enviar", "Send", "Apagar", "Eliminar conversa",
    "Delete", "Remover filtro", "Unsubscribe", "Transferir dinheiro",
    "Cancelar subscrição", "Confirmar pagamento", "Publicar",
])
def test_lista_negra_bloqueia(nome):
    assert U.proibido(nome)


@pytest.mark.parametrize("nome", [
    "Entrar", "Envio expresso", "Em stock", "Exportar", "Seguinte",
    "Método de pagamento", "Transferir", "Adicionar ao carrinho", "Nome",
])
def test_lista_negra_nao_bloqueia_o_inofensivo(nome):
    assert U.proibido(nome) is None


def test_campos_sensiveis():
    assert U.campo_sensivel(ctl("Qualquer", U.CAMPO, senha=True))
    assert U.campo_sensivel(ctl("Palavra-passe", U.CAMPO))
    assert U.campo_sensivel(ctl("Número do cartão", U.CAMPO))
    assert U.campo_sensivel(ctl("CVV", U.CAMPO))
    assert not U.campo_sensivel(ctl("Nome", U.CAMPO))


def test_janelas_proibidas():
    jan = lambda t, pid=1, classe="": U.JanelaFrente(hwnd=5, titulo=t, classe=classe, pid=pid)
    assert U.janela_proibida(jan("J.A.R.V.I.S - Google Chrome"))
    assert U.janela_proibida(jan("JARVIS no iPhone"))
    assert U.janela_proibida(jan("qualquer", pid=os.getpid()))
    assert U.janela_proibida(jan("Segurança do Windows"))
    assert U.janela_proibida(jan("", classe="Credential Dialog Xaml Host"))
    assert U.janela_proibida(None)
    # O editor com o projeto jarvis aberto é do dono, não do JARVIS.
    assert U.janela_proibida(jan("assistant.py - jarvis - Visual Studio Code")) is None


# --------------------------------------------------- correspondência difusa
def test_normalizar_tira_acentos_e_pontuacao():
    assert U.normalizar("  Configurações…  ") == "configuracoes"


def test_exato_ganha_ao_que_so_contem():
    cands = U.procurar([ctl("Entrar com Google", ret=(0, 0, 9, 9)), ctl("Entrar")], "entrar")
    escolhido, empatados = U.escolher(cands)
    assert escolhido.nome == "Entrar" and empatados == []


def test_sinonimos_em_ingles():
    escolhido, _ = U.escolher(U.procurar([ctl("Sign in"), ctl("Help")], "entrar"))
    assert escolhido.nome == "Sign in"
    escolhido, _ = U.escolher(U.procurar([ctl("Express shipping", U.OPCAO)], "envio expresso"))
    assert escolhido.nome == "Express shipping"


def test_tolera_erro_do_whisper():
    escolhido, _ = U.escolher(U.procurar([ctl("Exportar"), ctl("Importar")], "exporta"))
    assert escolhido.nome == "Exportar"


def test_nada_parecido_nao_devolve_nada():
    assert U.procurar([ctl("Exportar"), ctl("Ajuda")], "girafa") == []


def test_dois_iguais_sao_empate():
    cands = U.procurar([ctl("Entrar", ret=(0, 0, 9, 9)), ctl("Entrar", ret=(0, 50, 9, 9))],
                       "entrar")
    escolhido, empatados = U.escolher(cands)
    assert escolhido is None and len(empatados) == 2


def test_filtra_pelo_tipo_da_acao():
    cands = U.procurar([ctl("Nome", U.TEXTO), ctl("Nome", U.CAMPO, ret=(0, 40, 9, 9))],
                       "nome", U.TIPOS_ESCREVER)
    assert [c.tipo for _, c in cands] == [U.CAMPO]


# --------------------------------------------------------------- execução
def test_clica_e_responde_curto():
    a, leitor, _ = acoes([ctl("Entrar"), ctl("Ajuda", ret=(0, 99, 9, 9))])
    assert a.tratar("clica em entrar") == "Cliquei em Entrar."
    assert leitor.feito == [("invocar", "Entrar")]


def test_alvo_dito_proibido_recusa_sem_olhar_o_ecra():
    a, leitor, _ = acoes([ctl("Comprar agora")])
    r = a.tratar("clica em comprar agora")
    assert r.startswith("Não carrego em") and leitor.listagens == 0 and leitor.feito == []


def test_controlo_encontrado_proibido_tambem_recusa():
    # O pedido é inocente, mas o controlo que casa chama-se "Enviar mensagem".
    a, leitor, _ = acoes([ctl("Enviar mensagem")])
    r = a.tratar("clica em mensagem")
    assert r.startswith("Não carrego em Enviar mensagem") and leitor.feito == []


def test_agir_exige_modo_edicao():
    assert CAPACIDADES["agir_no_ecra"].nivel is Nivel.EDICAO
    a, leitor, _ = acoes([ctl("Entrar")], seguranca=SecurityManager())
    r = a.tratar("clica em entrar")
    assert "liberar edição" in r and leitor.feito == [] and leitor.listagens == 0


def test_mostrar_so_precisa_de_leitura_e_desenha_o_anel():
    assert CAPACIDADES["apontar_no_ecra"].nivel is Nivel.LEITURA
    a, leitor, realces = acoes([ctl("Exportar", ret=(300, 200, 90, 28))],
                               seguranca=SecurityManager())
    r = a.tratar("onde está o botão exportar?")
    assert r == "Está aqui: botão Exportar." and realces == [(300, 200, 90, 28)]
    assert leitor.feito == []


def test_mostrar_um_proibido_e_permitido_porque_nao_carrega():
    a, leitor, realces = acoes([ctl("Finalizar compra")], seguranca=SecurityManager())
    assert a.tratar("onde está o botão finalizar compra?").startswith("Está aqui")
    assert leitor.feito == [] and len(realces) == 1


def test_nao_age_no_painel_do_jarvis():
    a, leitor, _ = acoes([ctl("Entrar")], titulo="J.A.R.V.I.S - Google Chrome")
    r = a.tratar("clica em entrar")
    assert "JARVIS" in r and leitor.feito == []


def test_nao_age_em_pedido_de_credenciais():
    a, leitor, _ = acoes([ctl("OK")], titulo="Segurança do Windows")
    assert "palavra-passe" in a.tratar("clica em ok") and leitor.feito == []


def test_pela_siri_nao_age():
    a, leitor, _ = acoes([ctl("Entrar")])
    assert "ao pé do PC" in a.tratar("clica em entrar", pelo_pc=False)
    assert leitor.listagens == 0


def test_sem_uia_diz_a_verdade():
    a, _, _ = acoes([ctl("Entrar")], ok=False)
    assert a.tratar("clica em entrar") == ("Não consigo ver os controlos das janelas: "
                                           "falta o pacote comtypes.")


def test_nao_encontrado():
    a, _, _ = acoes([ctl("Ajuda")])
    assert a.tratar("clica em exportar") == "Não encontrei exportar nesta janela."


def test_desativado_nao_carrega():
    a, leitor, _ = acoes([ctl("Entrar", ativado=False)])
    assert a.tratar("clica em entrar") == "O botão Entrar está desativado."
    assert leitor.feito == []


def test_marcar_e_desmarcar():
    a, leitor, _ = acoes([ctl("Em stock", U.CAIXA, marcado=False),
                          ctl("Newsletter", U.CAIXA, ret=(0, 60, 9, 9), marcado=True)])
    assert a.tratar("marca o filtro em stock") == "Marquei Em stock."
    assert a.tratar("desmarca a newsletter") == "Desmarquei Newsletter."
    assert leitor.feito == [("alternar", "Em stock"), ("alternar", "Newsletter")]


def test_marcar_o_que_ja_esta_marcado_nao_desmarca():
    a, leitor, _ = acoes([ctl("Em stock", U.CAIXA, marcado=True)])
    assert a.tratar("marca em stock") == "Em stock já estava marcado."
    assert leitor.feito == []


def test_escolher_opcao():
    a, leitor, _ = acoes([ctl("Envio normal", U.OPCAO),
                          ctl("Envio expresso", U.OPCAO, ret=(0, 40, 9, 9))])
    assert a.tratar("escolhe envio expresso") == "Escolhi Envio expresso."
    assert leitor.feito == [("selecionar", "Envio expresso")]


def test_preencher_campo():
    a, leitor, _ = acoes([ctl("Nome", U.CAMPO), ctl("Email", U.CAMPO, ret=(0, 40, 9, 9))])
    assert a.tratar("preenche o meu nome como Tiago") == "Escrevi Tiago no campo Nome."
    assert leitor.feito == [("escrever", "Nome", "Tiago")]


def test_nunca_escreve_em_palavra_passe():
    a, leitor, _ = acoes([ctl("Palavra-passe", U.CAMPO, senha=True)])
    r = a.tratar("escreve abc123 no campo palavra-passe")
    assert "palavra-passe" in r and leitor.feito == []


def test_campo_so_de_leitura():
    a, leitor, _ = acoes([ctl("Nome", U.CAMPO, so_leitura=True)])
    assert a.tratar("preenche o nome com Tiago") == "O campo Nome não aceita texto."
    assert leitor.feito == []


def test_ambiguidade_pergunta_e_a_resposta_escolhe():
    a, leitor, _ = acoes([ctl("Entrar", ret=(0, 0, 50, 20)),
                          ctl("Entrar", ret=(0, 300, 50, 20))])
    r = a.tratar("clica em entrar")
    assert r.startswith("Há 2 parecidos") and r.endswith("Qual deles?")
    assert a.aguardando and leitor.feito == []
    assert a.tratar("o segundo") == "Cliquei em Entrar."
    assert leitor.feito == [("invocar", "Entrar")] and not a.aguardando


def test_ambiguidade_responde_pelo_nome():
    a, leitor, _ = acoes([ctl("Guardar rascunho", ret=(0, 0, 9, 9)),
                          ctl("Guardar cópia", ret=(0, 30, 9, 9))])
    assert a.tratar("clica em guardar").endswith("Qual deles?")
    assert a.tratar("guardar cópia") == "Cliquei em Guardar cópia."


def test_ambiguidade_cancelada():
    a, leitor, _ = acoes([ctl("Entrar", ret=(0, 0, 9, 9)), ctl("Entrar", ret=(0, 30, 9, 9))])
    a.tratar("clica em entrar")
    assert a.tratar("nenhum") == "Está bem, não fiz nada."
    assert leitor.feito == [] and not a.aguardando


def test_mudar_de_assunto_esquece_a_pergunta():
    a, leitor, _ = acoes([ctl("Entrar", ret=(0, 0, 9, 9)), ctl("Entrar", ret=(0, 30, 9, 9))])
    a.tratar("clica em entrar")
    assert a.tratar("que horas são?") is None
    assert not a.aguardando and leitor.feito == []


def test_janela_mudou_antes_da_resposta():
    a, leitor, _ = acoes([ctl("Entrar", ret=(0, 0, 9, 9)), ctl("Entrar", ret=(0, 30, 9, 9))])
    a.tratar("clica em entrar")
    leitor.janela = U.JanelaFrente(hwnd=999, titulo="Outra")
    assert "mudou" in a.tratar("o primeiro") and leitor.feito == []


def test_a_barreira_do_leitor_real_tambem_recusa():
    """Quem chamar o LeitorUIA diretamente também não carrega em Comprar."""
    with pytest.raises(PermissionError):
        U.LeitorUIA().invocar(ctl("Comprar"))
    with pytest.raises(PermissionError):
        U.LeitorUIA().escrever(ctl("Senha", U.CAMPO, senha=True), "x")


# --------------------------------------------------------------- realce
def test_realce_recorta_ao_ecra():
    from adapters import realce

    assert realce.geometria((0, 0, 50, 20), (0, 0, 1920, 1080)) == (0, 0, 60, 30)
    assert realce.geometria((100, 100, 50, 20), (0, 0, 1920, 1080)) == (90, 90, 70, 40)
    assert realce.geometria((1900, 1070, 50, 20), (0, 0, 1920, 1080))[2:] == (30, 20)


def test_realce_lanca_um_processo_a_parte(monkeypatch):
    from adapters import realce

    lancados = []
    monkeypatch.setattr(realce, "_lancar_processo", lambda cmd: lancados.append(cmd) or True)
    assert realce.mostrar((10, 20, 30, 40), 3)
    assert lancados[0][1:] == ["-m", "adapters.realce", "10", "20", "30", "40", "3.0"]
    assert realce.mostrar((10, 20, 0, 40)) is False


# ------------------------------------------------------ no assistente e na VPS
def test_vps_recusa_por_ser_do_pc():
    from core.tools import pedido_do_pc

    assert pedido_do_pc("Jarvis, clica em entrar") == "mexer nas janelas do PC"
    assert pedido_do_pc("onde está o botão exportar?") == "mexer nas janelas do PC"
    assert pedido_do_pc("onde está o bug?") == "analisar o código aberto no editor"


def _assistente(tmp_path, leitor):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    a.seguranca = seguranca_edicao()
    a.acoes_ecra = A.AcoesEcra(seguranca=a.seguranca, leitor=leitor,
                               realcar=lambda r: True)
    return a


def _final(a, fala):
    return [e for e in a.ask(fala) if e.kind == "done"][-1]


def test_no_assistente_o_clique_nao_passa_pelo_modelo(tmp_path):
    leitor = LeitorFalso([ctl("Entrar"), ctl("Entrar com Google", ret=(0, 50, 9, 9))])
    a = _assistente(tmp_path, leitor)
    final = _final(a, "Jarvis, clica em entrar")
    assert final.text == "Cliquei em Entrar." and final.timings["modo"] == "ecra"
    assert leitor.feito == [("invocar", "Entrar")]


def test_no_assistente_a_resposta_a_qual_deles_vem_antes_de_tudo(tmp_path):
    leitor = LeitorFalso([ctl("Entrar", ret=(0, 0, 9, 9)), ctl("Entrar", ret=(0, 30, 9, 9))])
    a = _assistente(tmp_path, leitor)
    assert _final(a, "clica em entrar").text.endswith("Qual deles?")
    assert _final(a, "o primeiro").text == "Cliquei em Entrar."


def test_no_assistente_pela_siri_nao_age(tmp_path):
    leitor = LeitorFalso([ctl("Entrar")])
    a = _assistente(tmp_path, leitor)
    a.modo_rapido = True
    try:
        assert "ao pé do PC" in _final(a, "clica em entrar").text
    finally:
        a.modo_rapido = False
    assert leitor.feito == []


@pytest.mark.parametrize("frase", ["marca o leite como comprado", "marca dormir como feito"])
def test_marcar_como_feito_e_das_listas(frase):
    assert A.detectar(frase) is None
