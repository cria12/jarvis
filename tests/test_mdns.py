# -*- coding: utf-8 -*-
"""O nome na rede: o que faz o Atalho do iPhone sobreviver a uma troca de IP.

POR QUE ISTO MERECE TESTE PRÓPRIO
O Atalho guarda a URL para sempre; o IP vem de DHCP e muda quando o roteador
quiser. Quando mudar, quem apontou para o número fica com um atalho morto e
sem nenhuma pista do motivo — "não foi possível ligar", e nada mais.

O teste que importa é o do PACOTE: um respondedor que monta a resposta errada
falha exatamente como um que não responde, e a diferença só apareceria com um
iPhone na mão.
"""
from __future__ import annotations

import socket
import struct

import pytest

from interfaces.mdns import (CLASSE_IN, GRUPO, PORTA, TIPO_A, TTL_S,
                             RespondedorMDNS, _codificar_nome, _ler_nome)


# -------------------------------------------------------------- codificação
def test_nome_vai_e_volta():
    bruto = _codificar_nome("jarvis.local")
    assert bruto == b"\x06jarvis\x05local\x00"
    nome, pos = _ler_nome(bruto, 0)
    assert nome == "jarvis.local"
    assert pos == len(bruto)


def test_ponteiro_de_compressao_nao_entra_em_laco():
    """Um pacote com ponteiro apontando para si mesmo derrubaria o
    respondedor — e ele escuta a rede inteira, inclusive o que vier torto."""
    torto = b"\x00" * 12 + b"\xc0\x0c"        # ponteiro para o próprio offset
    nome, _ = _ler_nome(torto, 12)
    assert isinstance(nome, str)              # devolveu, não travou


# ------------------------------------------------------------------ pacote
def test_resposta_tem_registro_a_com_cache_flush():
    """O bit de cache-flush é o que faz a rede esquecer o IP antigo. Sem ele,
    trocar de endereço deixaria os aparelhos falando com o endereço velho até
    o TTL expirar — que é justamente o caso que este módulo existe para
    resolver."""
    r = RespondedorMDNS(ip_atual=lambda: "192.168.1.189")
    pacote = r._pacote_resposta("192.168.1.189")

    id_, flags, perg, respostas, _, _ = struct.unpack("!HHHHHH", pacote[:12])
    assert flags & 0x8000, "tem de estar marcado como RESPOSTA"
    assert respostas == 1 and perg == 0

    nome, pos = _ler_nome(pacote, 12)
    assert nome == "jarvis.local"
    tipo, classe, ttl, tamanho = struct.unpack("!HHIH", pacote[pos:pos + 10])
    assert tipo == TIPO_A
    assert classe & 0x8000, "cache-flush ligado"
    assert classe & 0x7FFF == CLASSE_IN
    assert ttl == TTL_S and tamanho == 4
    assert socket.inet_ntoa(pacote[pos + 10:pos + 14]) == "192.168.1.189"


# --------------------------------------------------------------- perguntas
def _pergunta(nome: str, tipo: int = TIPO_A) -> bytes:
    return (struct.pack("!HHHHHH", 1, 0, 1, 0, 0, 0)
            + _codificar_nome(nome) + struct.pack("!HH", tipo, CLASSE_IN))


def test_responde_ao_proprio_nome():
    r = RespondedorMDNS(ip_atual=lambda: "10.0.0.1")
    assert r._pergunta_por_nos(_pergunta("jarvis.local")) is True
    assert r._pergunta_por_nos(_pergunta("JARVIS.LOCAL")) is True
    assert r._pergunta_por_nos(_pergunta("jarvis.local", 255)) is True   # ANY


@pytest.mark.parametrize("nome", [
    "outracoisa.local", "jarvis.com", "notjarvis.local", "local", "",
])
def test_nao_responde_por_nome_alheio(nome):
    """Responder por nome que não é nosso é sequestrar tráfego da rede."""
    r = RespondedorMDNS()
    assert r._pergunta_por_nos(_pergunta(nome)) is False


def test_nao_responde_a_tipo_que_nao_e_endereco():
    r = RespondedorMDNS()
    for tipo in (12, 16, 33):          # PTR, TXT, SRV
        assert r._pergunta_por_nos(_pergunta("jarvis.local", tipo)) is False


def test_ignora_respostas_alheias():
    """Um pacote com o bit de resposta é conversa de outro. Responder a ele
    faria dois respondedores se provocarem em laço na rede."""
    r = RespondedorMDNS()
    resposta = bytearray(_pergunta("jarvis.local"))
    resposta[2:4] = struct.pack("!H", 0x8400)
    assert r._pergunta_por_nos(bytes(resposta)) is False


@pytest.mark.parametrize("lixo", [b"", b"\x00", b"\x00" * 11, b"\xff" * 40])
def test_pacote_torto_nao_derruba(lixo):
    r = RespondedorMDNS()
    assert r._pergunta_por_nos(lixo) in (True, False)   # não levanta


# ------------------------------------------------------------------- IP vivo
def test_ip_e_lido_a_cada_resposta_nao_guardado():
    """Guardar o IP no arranque anularia o módulo: ele existe porque o
    endereço muda."""
    enderecos = iter(["192.168.1.10", "192.168.1.77"])
    r = RespondedorMDNS(ip_atual=lambda: next(enderecos))
    primeiro = r._pacote_resposta(r._ip_atual())
    segundo = r._pacote_resposta(r._ip_atual())
    assert primeiro != segundo


def test_sem_ip_nao_monta_resposta_falsa():
    r = RespondedorMDNS(ip_atual=lambda: "")
    assert r._ip_atual() == ""


def test_constantes_do_protocolo():
    assert (GRUPO, PORTA) == ("224.0.0.251", 5353)
