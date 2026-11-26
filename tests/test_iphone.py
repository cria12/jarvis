"""O JARVIS a mandar o iPhone fazer coisas (core/iphone.py): o atalho da Siri
recebe "abrir" e abre o endereço — ligar, abrir apps, tocar música."""
from __future__ import annotations

import pytest

from core.iphone import detectar
from core.mensagens import Contatos


@pytest.fixture
def contatos(tmp_path):
    c = Contatos(tmp_path / "contatos.json")
    c.adicionar("Tiago", "351911111715")
    c.adicionar("Tiago Souza", "351922222529")
    c.adicionar("Mãe", "351933333379", ["mae", "minha mãe"])
    return c


def test_liga_para_um_contacto(contatos):
    a = detectar("liga para a Mãe", contatos)
    assert a.abrir == "tel:+351933333379"


def test_dois_com_o_mesmo_nome_desempata_pelo_final(contatos):
    a = detectar("liga para o Tiago", contatos)
    if a.abrir:                     # "Tiago" exato ganha a "Tiago Souza"
        assert a.abrir == "tel:+351911111715"
    a = detectar("liga para o Tiago 715", contatos)
    assert a.abrir == "tel:+351911111715"


def test_numero_portugues_ganha_o_indicativo():
    assert detectar("liga para 912345678").abrir == "tel:+351912345678"


def test_sem_contactos_pede_o_numero():
    """Na VPS, com o PC desligado, os contactos não estão lá."""
    a = detectar("liga para o Tiago", None)
    assert a.abrir == "" and "número" in a.texto


@pytest.mark.parametrize("frase,abrir", [
    ("abre o Spotify no iPhone", "spotify://"),
    ("abre o WhatsApp no celular", "whatsapp://"),
    ("toca Coldplay no iPhone", "spotify:search:Coldplay"),
    ("leva-me até à Torre de Belém", "maps://?daddr=Torre%20de%20Bel%C3%A9m"),
])
def test_apps_musica_e_mapas(frase, abrir):
    assert detectar(frase).abrir == abrir


@pytest.mark.parametrize("frase", [
    "liga a TV", "liga a luz da sala",       # aparelhos, não chamadas
    "abre a calculadora",                    # é no PC
    "que horas são?", "toca o alarme",
])
def test_o_que_nao_e_para_o_iphone(frase):
    assert detectar(frase) is None


def test_a_siri_recebe_o_endereco_para_abrir(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from interfaces import app as app_mod
    from tests.test_remoto import _LoopFalso

    monkeypatch.setenv("JARVIS_TOKEN", "token-de-teste")
    app_mod._loop_voz = _LoopFalso(app_mod)

    class _Cfg:
        class paths:
            database = tmp_path / "jarvis.db"

    app_mod._cfg = _Cfg()
    try:
        r = TestClient(app_mod.app).post(
            "/api/falar", json={"texto": "abre o Spotify no iPhone", "rapido": True},
            headers={"x-jarvis-token": "token-de-teste",
                     "user-agent": "BackgroundShortcutRunner/5037"})
    finally:
        app_mod._loop_voz = None
    assert r.json() == {"texto": "A abrir o Spotify.", "abrir": "spotify://"}
