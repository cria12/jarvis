"""Tocar uma música pelo nome no Spotify do PC (core/musica.py). Pedido de
23/10: "ele não consegue pesquisar a música pedida no Spotify". Nada de
Spotify, UIA nem os.startfile reais."""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from core import musica


@pytest.mark.parametrize("frase,esperado", [
    ("põe lo-fi no Spotify", ("lo-fi", True)),
    ("toca Calema", ("Calema", True)),
    ("Jarvis, toca a música Bohemian Rhapsody", ("Bohemian Rhapsody", True)),
    ("quero ouvir Bad Bunny", ("Bad Bunny", True)),
    ("põe lo-fi a tocar", ("lo-fi", True)),
    ("põe a playlist Top Brasil", ("Top Brasil", True)),
    ("procura Coldplay no Spotify", ("Coldplay", False)),
])
def test_detetar(frase, esperado):
    assert musica.detectar(frase) == esperado


@pytest.mark.parametrize("frase", [
    "põe isto em tópicos", "põe o volume a 30", "toca no botão entrar",
    "toca a próxima", "toca outra vez", "coloca o meu nome no campo",
])
def test_o_que_nao_e_musica(frase):
    assert musica.detectar(frase) is None


@dataclass
class _C:
    nome: str
    retangulo: tuple
    tipo: int = 50000


JANELA = (0, 0, 1800, 1000)
CONTROLOS = [
    _C("Tocar Calema", (184, 544, 48, 48)),          # biblioteca à esquerda
    _C("Play", (944, 893, 32, 33)),                  # barra do leitor
    _C("Play", (1377, 222, 49, 48)),                 # melhor resultado ← este
    _C("Tocar LOFI COVERS", (578, 322, 49, 48)),
]


def test_escolhe_o_play_do_melhor_resultado():
    assert musica.escolher_play(CONTROLOS, JANELA).retangulo == (1377, 222, 49, 48)


def test_tocar_abre_a_pesquisa_e_carrega_no_play():
    abertos, carregados = [], []

    class Leitor:
        def listar(self, hwnd):
            return CONTROLOS

        def invocar(self, c):
            carregados.append(c.retangulo)

    r = musica.tocar("lofi beats", abrir=abertos.append, leitor=Leitor(),
                     janela_spotify=lambda: 7, retangulo=lambda h: JANELA,
                     dormir=lambda s: None)
    assert r == "A tocar lofi beats no Spotify."
    assert abertos == ["spotify:search:lofi%20beats"]
    assert carregados == [(1377, 222, 49, 48)]


def test_sem_botao_diz_a_verdade():
    class Vazio:
        def listar(self, hwnd):
            return []

    r = musica.tocar("x", abrir=lambda u: None, leitor=Vazio(), janela_spotify=lambda: 7,
                     retangulo=lambda h: JANELA, esperar_s=0.0, dormir=lambda s: None)
    assert "não consegui carregar no play" in r


@pytest.mark.parametrize("frase,esperado", [
    # 23/10, ao vivo: não eram ouvidas.
    ("Pode colocar a música mais ouvida atual no meu Spotify", ("Top 50 Global", True)),
    ("consegues pôr Calema no Spotify?", ("Calema", True)),
    ("quero que toques lo-fi", ("lo-fi", True)),
])
def test_pedidos_educados(frase, esperado):
    assert musica.detectar(frase) == esperado
