# -*- coding: utf-8 -*-
"""Anuncia o JARVIS na rede como `jarvis.local`, para o celular nunca perder o rumo.

O PROBLEMA QUE ISTO RESOLVE
    O Atalho do iPhone guarda uma URL fixa. O IP deste PC vem de DHCP, ou
    seja, o roteador pode trocá-lo a qualquer reinício — e quando trocar, o
    Atalho para de funcionar sem dizer por quê. O usuário vê "não foi possível
    ligar" e não tem como adivinhar que o endereço mudou.

    Com um nome, o Atalho aponta para `jarvis.local` e o endereço deixa de
    importar: quem responde é quem estiver com aquele nome naquele momento.

POR QUE ESCREVER UM RESPONDEDOR EM VEZ DE USAR O DO WINDOWS
    O Windows 10+ tem um respondedor mDNS, e `Resolve-DnsName DESKTOP-XXX.local`
    funciona — mas funciona LOCALMENTE. Medido nesta máquina: uma pergunta de
    verdade, em multicast 224.0.0.251:5353, não recebeu resposta nenhuma. Ou
    seja, o iPhone não acharia o PC. O teste local dava a impressão contrária,
    que é o pior tipo de teste.

    Escrever o respondedor também dá o nome que queremos. "jarvis.local" é
    digitável; "DESKTOP-1PN9J3J.local" é um convite a erro de digitação.

O QUE ESTE MÓDULO NÃO É
    Não é uma implementação completa de mDNS. Ele responde a UMA pergunta —
    o registro A do nosso nome — e ignora todo o resto. Descoberta de
    serviços, PTR, SRV, TXT, sondagem de conflito de nomes: nada disso está
    aqui, porque nada disso é necessário para o celular achar um endereço.
    Um mDNS completo é um projeto; isto é um respondedor de um nome só.

Sem dependência nova: socket e struct são da biblioteca padrão.
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Callable, List, Optional

GRUPO = "224.0.0.251"
PORTA = 5353
TIPO_A = 1
TIPO_QUALQUER = 255
CLASSE_IN = 1
# TTL baixo de propósito: se o IP mudar, a rede esquece rápido a resposta
# velha. Dois minutos é o que o Bonjour usa para registros de host.
TTL_S = 120

NOME_PADRAO = "jarvis"


def _codificar_nome(nome: str) -> bytes:
    saida = b""
    for parte in nome.split("."):
        if parte:
            saida += bytes([len(parte)]) + parte.encode("ascii", "ignore")
    return saida + b"\x00"


def _ler_nome(dados: bytes, pos: int) -> tuple:
    """Lê um nome DNS. Segue ponteiros de compressão, com limite para não
    entrar em laço se o pacote for malicioso ou quebrado."""
    partes: List[str] = []
    saltos = 0
    pos_final = None
    while pos < len(dados):
        tamanho = dados[pos]
        if tamanho == 0:
            pos += 1
            break
        if tamanho & 0xC0 == 0xC0:                 # ponteiro
            if pos + 1 >= len(dados) or saltos > 8:
                return "", len(dados)
            if pos_final is None:
                pos_final = pos + 2
            pos = ((tamanho & 0x3F) << 8) | dados[pos + 1]
            saltos += 1
            continue
        pos += 1
        partes.append(dados[pos:pos + tamanho].decode("ascii", "ignore"))
        pos += tamanho
    return ".".join(partes), (pos_final if pos_final is not None else pos)


class RespondedorMDNS:
    """Escuta perguntas de mDNS e responde só pelo nosso nome."""

    def __init__(self, nome: str = NOME_PADRAO,
                 ip_atual: Optional[Callable[[], str]] = None):
        self.nome = f"{nome.strip('.')}.local"
        self.alvo = self.nome.lower()
        self._ip_atual = ip_atual or _ip_preferido
        self._parar = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.respostas = 0
        self.erro = ""

    # ------------------------------------------------------------ ciclo de vida
    def iniciar(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        try:
            self._sock = self._abrir()
        except OSError as exc:
            # Porta 5353 ocupada (Bonjour da Apple, iTunes) não é motivo para
            # derrubar o assistente: perde-se o nome, não a voz.
            self.erro = f"mDNS indisponível: {exc}"
            return False
        self._parar.clear()
        self._thread = threading.Thread(target=self._laco, daemon=True,
                                        name="mdns")
        self._thread.start()
        self._anunciar()
        return True

    def parar(self) -> None:
        self._parar.set()
        try:
            self._sock.close()
        except Exception:
            pass

    @property
    def ativo(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------------ rede
    def _abrir(self) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", PORTA))
        # Entra no grupo por TODAS as interfaces: esta máquina tem mais de uma
        # rede, e a do celular não é necessariamente a rota padrão.
        for ip in _ips_locais():
            try:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             socket.inet_aton(GRUPO) + socket.inet_aton(ip))
            except OSError:
                pass
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        s.settimeout(1.0)
        return s

    def _laco(self) -> None:
        while not self._parar.is_set():
            try:
                dados, origem = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                if self._pergunta_por_nos(dados):
                    self._responder(origem)
            except Exception:
                continue          # pacote torto não derruba o respondedor

    def _pergunta_por_nos(self, dados: bytes) -> bool:
        if len(dados) < 12:
            return False
        _, flags, qtd_perguntas = struct.unpack("!HHH", dados[:6])
        if flags & 0x8000:                      # é resposta, não pergunta
            return False
        pos = 12
        for _ in range(min(qtd_perguntas, 8)):
            nome, pos = _ler_nome(dados, pos)
            if pos + 4 > len(dados):
                return False
            qtipo, _qclasse = struct.unpack("!HH", dados[pos:pos + 4])
            pos += 4
            if (nome.lower() == self.alvo
                    and qtipo in (TIPO_A, TIPO_QUALQUER)):
                return True
        return False

    def _pacote_resposta(self, ip: str) -> bytes:
        cab = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 0)
        # Bit de cache-flush (0x8000) na classe: manda a rede descartar o que
        # tinha guardado deste nome. É o que faz a troca de IP ser notada.
        registro = (_codificar_nome(self.nome)
                    + struct.pack("!HHIH", TIPO_A, CLASSE_IN | 0x8000,
                                  TTL_S, 4)
                    + socket.inet_aton(ip))
        return cab + registro

    def _responder(self, origem) -> None:
        ip = self._ip_atual()
        if not ip:
            return
        pacote = self._pacote_resposta(ip)
        # Resposta em multicast: é o que o Bonjour espera, e ainda aproveita
        # para atualizar os outros aparelhos da rede de graça.
        try:
            self._sock.sendto(pacote, (GRUPO, PORTA))
            self.respostas += 1
        except OSError:
            pass

    def _anunciar(self) -> None:
        """Anúncio espontâneo ao subir, para quem já estava escutando."""
        ip = self._ip_atual()
        if not ip:
            return
        for _ in range(2):
            try:
                self._sock.sendto(self._pacote_resposta(ip), (GRUPO, PORTA))
            except OSError:
                return
            time.sleep(0.25)


def _ips_locais() -> List[str]:
    from core.remoto import enderecos_lan

    return enderecos_lan()


def _ip_preferido() -> str:
    """O IP a anunciar. Lido a CADA resposta, nunca guardado: o endereço
    mudar é exatamente o caso que este módulo existe para cobrir."""
    ips = _ips_locais()
    if not ips:
        return ""
    # Prefere a rede onde há um aparelho pareado — a mesma heurística do
    # comando `celular`: o telefone está onde a TV está.
    try:
        from core.config import load_config
        from core.dispositivos import ARQUIVO_PADRAO, GerenciadorDispositivos

        cfg = load_config()
        reg = GerenciadorDispositivos(cfg.paths.database.parent / ARQUIVO_PADRAO)
        for item in reg.para_json():
            rede = ".".join(str(item.get("host", "")).split(".")[:3])
            for ip in ips:
                if ip.startswith(rede + "."):
                    return ip
    except Exception:
        pass
    return ips[0]
