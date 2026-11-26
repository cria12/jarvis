"""Testes do gerenciador de segurança.

É o módulo mais importante para testar bem: ele é a única coisa entre o modelo
e ações que alteram o computador. Uma falha silenciosa aqui não aparece como
bug — aparece como o assistente fazendo algo que ninguém autorizou.
"""
from __future__ import annotations

import time

import pytest

from core.seguranca import CAPACIDADES, Nivel, SecurityManager


def test_comeca_em_leitura():
    s = SecurityManager()
    assert s.nivel == Nivel.LEITURA


def test_leitura_libera_o_que_nao_altera_nada():
    s = SecurityManager()
    for cap in ("ler_documentos", "buscar_web", "buscar_arquivos", "ler_tela",
                "abrir_app", "organizar_janelas"):
        pode, motivo = s.permite(cap)
        assert pode, f"{cap} deveria passar em modo leitura ({motivo})"


def test_leitura_bloqueia_o_que_altera():
    s = SecurityManager()
    for cap in ("escrever_arquivo", "mover_arquivo", "executar_comando",
                "excluir_arquivo", "comando_livre"):
        pode, motivo = s.permite(cap)
        assert not pode, f"{cap} NÃO pode passar em modo leitura"
        assert "exige o modo" in motivo


def test_capacidade_desconhecida_e_negada():
    """A regra que faz uma ferramenta nova nascer barrada."""
    s = SecurityManager()
    pode, motivo = s.permite("ferramenta_inventada_agora")
    assert not pode
    assert "não está registrada" in motivo


def test_elevacao_exige_confirmacao_explicita():
    s = SecurityManager()
    pergunta = s.solicitar(Nivel.EDICAO)
    assert "Confirma?" in pergunta
    assert s.nivel == Nivel.LEITURA, "solicitar NÃO pode elevar sozinho"

    liberou, resposta = s.confirmar("sim")
    assert liberou and s.nivel == Nivel.EDICAO
    assert s.permite("escrever_arquivo")[0]


def test_resposta_ambigua_nao_libera():
    """"Talvez" não é autorização. Na dúvida, continua seguro."""
    s = SecurityManager()
    s.solicitar(Nivel.EDICAO)
    liberou, resposta = s.confirmar("sei lá, talvez")
    assert not liberou
    assert s.nivel == Nivel.LEITURA
    assert "modo seguro" in resposta


def test_negacao_cancela():
    s = SecurityManager()
    s.solicitar(Nivel.EDICAO)
    liberou, _ = s.confirmar("não")
    assert not liberou and s.nivel == Nivel.LEITURA


def test_elevacao_expira_sozinha():
    """Um assistente que fica em modo escrita para sempre é um acidente."""
    s = SecurityManager(duracao_elevacao_s=1)
    s.solicitar(Nivel.EDICAO)
    s.confirmar("sim")
    assert s.nivel == Nivel.EDICAO
    time.sleep(1.2)
    assert s.nivel == Nivel.LEITURA, "a elevação precisa expirar"
    assert not s.permite("escrever_arquivo")[0]


def test_pedido_esquecido_nao_fica_pendurado():
    """Se o usuário pedir e não responder, o pedido não pode ficar armado."""
    s = SecurityManager(janela_confirmacao_s=1)
    s.solicitar(Nivel.EDICAO)
    assert s.aguardando_confirmacao
    time.sleep(1.2)
    assert not s.aguardando_confirmacao
    liberou, _ = s.confirmar("sim")
    assert not liberou, "um 'sim' tardio não pode liberar um pedido esquecido"


def test_rebaixar_volta_para_leitura():
    s = SecurityManager()
    s.solicitar(Nivel.EDICAO)
    s.confirmar("sim")
    s.rebaixar()
    assert s.nivel == Nivel.LEITURA


def test_admin_nao_e_concedido_pela_elevacao_de_edicao():
    """Liberar edição não pode abrir a porta do destrutivo."""
    s = SecurityManager()
    s.solicitar(Nivel.EDICAO)
    s.confirmar("sim")
    assert s.nivel == Nivel.EDICAO
    assert not s.permite("excluir_arquivo")[0]
    assert not s.permite("comando_livre")[0]


def test_toda_capacidade_declara_nivel_e_descricao():
    for nome, cap in CAPACIDADES.items():
        assert cap.nome == nome
        assert isinstance(cap.nivel, Nivel)
        assert cap.descricao, f"{nome} sem descrição legível para o usuário"


def test_json_para_o_painel():
    s = SecurityManager()
    d = s.para_json()
    assert d["nivel"] == "leitura"
    assert d["capacidades"]["abrir_app"]["liberada"] is True
    assert d["capacidades"]["excluir_arquivo"]["liberada"] is False
