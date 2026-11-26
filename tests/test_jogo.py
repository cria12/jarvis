"""Abrir jogos do Roblox e o modo jogo (core/jogo.py, adapters/teclas_jogo.py).
Pedido de 24/10: "faz a parte de abrir o jogo e de jogar por mim". Nenhuma
tecla real, nenhum Roblox real."""
from __future__ import annotations

import time

import pytest

from adapters import teclas_jogo
from core import jogo

RECENTES = [("91374382281493", "How To Drift 🏁 [NEW RACES]"),
            ("74260430392611", "[🎃] Rebirth Champions: Ultimate")]


@pytest.mark.parametrize("frase,place", [
    ("Jarvis, abre o How To Drift", "91374382281493"),
    ("inicia how to drift", "91374382281493"),
    ("abre o como fazer drift", "91374382281493"),      # o nome que o Tiago lhe dá
    ("joga o Rebirth Champions", "74260430392611"),
])
def test_abrir_um_jogo_recente(frase, place):
    abertos = []
    r = jogo.tratar_abrir(frase, abrir=abertos.append, recentes=lambda: RECENTES)
    assert r.startswith("A abrir o ")
    assert abertos == [f"roblox://placeId={place}"]


@pytest.mark.parametrize("frase", ["abre o Spotify", "abre o bloco de notas", "que horas são"])
def test_o_que_nao_e_um_jogo(frase):
    assert jogo.tratar_abrir(frase, abrir=lambda u: None, recentes=lambda: RECENTES) is None


@pytest.mark.parametrize("frase,nome", [
    ("drift à esquerda", "drift_esquerda"), ("Jarvis, drift para a direita", "drift_direita"),
    ("acelera", "acelera"), ("acelera a fundo", "acelera_muito"), ("trava", "trava"),
    ("sobe a marcha", "marcha_acima"), ("desce a marcha", "marcha_abaixo"),
])
def test_atalhos(frase, nome):
    assert jogo.atalho_de(frase).nome == nome


class _Condutor:
    """Dublê do condutor: regista o que o modo jogo lhe pede."""

    def __init__(self):
        self.pedidos, self.acelerando = [], False

    def acelerar(self, devagar=False):
        self.acelerando = True
        self.pedidos.append(("acelerar", devagar))

    def toque(self, teclas, segundos):
        self.pedidos.append(("toque", tuple(teclas), segundos))

    def parar(self, travar=False):
        self.acelerando = False
        self.pedidos.append(("parar", travar))


class _SemPiloto:
    """Dublê do piloto automático (o real lança um processo)."""
    ativo = False

    def iniciar(self):
        self.ativo = True

    def parar(self):
        self.ativo = False


def _modo(a_frente=True):
    largadas = []
    c = _Condutor()
    m = jogo.ModoJogo(roblox_a_frente=lambda: a_frente, roblox_aberto=lambda: True,
                      condutor=c, largar=lambda: largadas.append(1), piloto=_SemPiloto())
    return m, c, largadas


def test_desligado_ate_ligar_e_confirmar():
    m, c, _ = _modo()
    assert m.tratar("drift à esquerda").startswith("O modo jogo está desligado")
    assert "proíbem automatizar" in m.tratar("liga o modo jogo")
    assert m.aguardando
    assert m.tratar("sim").startswith("Modo jogo ligado")
    # 27/10: o "sim" liga o piloto automático; um atalho tira-lhe o volante.
    assert m.tratar("drift à esquerda") == "Piloto desligado, conduzes tu. Drift à esquerda."
    assert c.pedidos == [("parar", False), ("toque", ("w", "a", "espaco"), 0.7)]


def test_nao_confirmar_deixa_desligado():
    m, _, _ = _modo()
    m.tratar("liga o modo jogo")
    assert m.tratar("não") == "Ok, o modo jogo fica desligado." and not m.ligado


def test_sem_o_roblox_a_frente_nao_tecla():
    m, c, _ = _modo(a_frente=False)
    m.ligado = True
    assert "Roblox à frente" in m.tratar("acelera")
    assert c.pedidos == []


def test_conducao_continua_acelera_e_vira_por_cima():
    """24/10: "o carro anda, mas fica a bater em tudo" — W de 2,5 s às cegas.
    Agora o acelerador fica carregado e as curvas são toques por cima."""
    m, c, _ = _modo()
    m.ligado = True
    m.tratar("acelera")
    m.tratar("esquerda")
    m.tratar("vai devagar")
    m.tratar("trava")
    assert c.pedidos == [("acelerar", False), ("toque", ("a",), 0.35),
                         ("acelerar", True), ("parar", True)]


def test_para_solta_tudo_e_desligar_tambem():
    m, c, largadas = _modo()
    m.ligado = True
    assert m.tratar("para") == "Parei." and largadas and ("parar", False) in c.pedidos
    assert m.tratar("desliga o modo jogo") == "Modo jogo desligado." and not m.ligado


def test_segurar_larga_sempre_e_para_a_meio():
    enviados = []
    ok = teclas_jogo.segurar(["w", "a"], 1.0, pode_continuar=lambda: len(enviados) < 1,
                             enviar=lambda s, soltar: enviados.append((list(s), soltar)),
                             dormir=lambda s: None)
    assert ok is False
    assert enviados[0] == ([0x11, 0x1E], False) and enviados[-1] == ([0x1E, 0x11], True)


def test_condutor_real_solta_o_acelerador_ao_travar_e_no_limite(monkeypatch):
    eventos = []
    c = jogo.Condutor(lambda: True, lambda t: eventos.append(("premir", tuple(t))),
                      lambda t: eventos.append(("soltar", tuple(t))))
    monkeypatch.setattr(jogo.Condutor, "LIMITE_S", 0.2)
    c.acelerar()
    time.sleep(0.5)                                   # passa o limite de segurança
    assert ("premir", ("w",)) in eventos and ("soltar", ("w",)) in eventos
    assert not c.acelerando


def test_condutor_solta_se_o_roblox_sair_da_frente():
    a_frente = [True]
    eventos = []
    c = jogo.Condutor(lambda: a_frente[0], lambda t: eventos.append(("premir", tuple(t))),
                      lambda t: eventos.append(("soltar", tuple(t))))
    c.acelerar()
    time.sleep(0.1)
    a_frente[0] = False
    time.sleep(0.2)
    assert eventos[-1] == ("soltar", ("w",)) and not c.acelerando


@pytest.mark.parametrize("frase,nome", [
    # 24/10, ao vivo: nenhuma destas era um atalho, e o modelo fingia.
    ("Jarvis, vai pra frente.", "acelera"), ("Agora vira a direita.", "vira_direita"),
    ("Jarvis, comece a dirigir o carro.", "acelera"), ("faz um drift para a esquerda", "drift_esquerda"),
    ("drifta à direita", "drift_direita"), ("trava aí", "trava"), ("acelera o carro", "acelera"),
])
def test_como_o_tiago_fala(frase, nome):
    assert jogo.atalho_de(frase).nome == nome


@pytest.mark.parametrize("frase", ["Jarvis, modo jogo.", "liga o modo de jogo", "joga por mim"])
def test_ligar_o_modo_jogo_sem_o_verbo(frase):
    assert jogo.LIGAR.match(jogo._limpo(frase))


def test_desligado_com_o_roblox_aberto_diz_como_ligar_em_vez_de_fingir():
    m = jogo.ModoJogo(roblox_a_frente=lambda: True, roblox_aberto=lambda: True,
                      condutor=_Condutor(), largar=lambda: None)
    assert m.tratar("vai pra frente").startswith("O modo jogo está desligado")
    sem_roblox = jogo.ModoJogo(roblox_aberto=lambda: False, condutor=_Condutor())
    assert sem_roblox.tratar("vai pra frente") is None


def test_com_modo_jogo_os_atalhos_passam_sem_o_nome(tmp_path, monkeypatch):
    from tests.test_voice_loop import montar_loop

    loop, _ = montar_loop(tmp_path, [], monkeypatch)
    monkeypatch.setattr(loop.cfg.audio, "exigir_nome", True, raising=False)
    m, _c, _ = _modo()
    loop.assistant.modo_jogo = m
    assert not loop._passa_pelo_nome("drift à esquerda", "")
    m.ligado = True
    assert loop._passa_pelo_nome("drift à esquerda", "")
    assert loop._passa_pelo_nome("para", "")
    assert not loop._passa_pelo_nome("e é por isso que", "")
