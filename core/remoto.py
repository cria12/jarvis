# -*- coding: utf-8 -*-
"""Acesso remoto: o que permite o celular mandar um turno para o JARVIS.

O SALTO DE SEGURANÇA QUE ISTO REPRESENTA
    Até aqui o painel só escutava em 127.0.0.1 — ninguém de fora do PC
    alcançava nada, e por isso nenhum endpoint precisou de autenticação.
    Para o iPhone falar com o JARVIS, o servidor passa a escutar na rede
    local. Isso muda o modelo de ameaça: qualquer aparelho no mesmo Wi-Fi
    passa a enxergar a porta.

    Daí a regra deste módulo: SE ESCUTA FORA DO LOCALHOST, EXIGE TOKEN.
    Não é opcional nem configurável — um servidor aberto sem segredo, numa
    máquina que abre programas e controla a TV, é um problema esperando
    acontecer. O token é gerado sozinho na primeira vez, com 32 bytes de
    `secrets`, e fica em data/token.txt (fora do config.yaml, que é arquivo
    que se mostra).

    A comparação usa `compare_digest` em vez de `==` porque comparação de
    string vaza, no tempo que leva, quantos caracteres bateram. É paranoia
    barata: uma linha.

O QUE ISTO NÃO É
    Não é acesso pela internet. Continua valendo só dentro da sua rede. Para
    usar fora de casa, o caminho é uma VPN (Tailscale, WireGuard) — nunca
    abrir a porta no roteador, que exporia este servidor ao mundo inteiro.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import time
from pathlib import Path
from typing import List, Optional

ARQUIVO_TOKEN = "token.txt"
VARIAVEL = "JARVIS_TOKEN"
CABECALHO = "x-jarvis-token"


def caminho_token(pasta: Path) -> Path:
    return Path(pasta) / ARQUIVO_TOKEN


def token_atual(pasta: Path, criar: bool = True) -> str:
    """Ambiente > arquivo > gera um novo. Mesma precedência do resto do
    projeto: a variável existe para trocar sem editar arquivo."""
    do_ambiente = os.environ.get(VARIAVEL, "").strip()
    if do_ambiente:
        return do_ambiente
    caminho = caminho_token(pasta)
    try:
        if caminho.is_file():
            gravado = caminho.read_text(encoding="utf-8").strip()
            if gravado:
                return gravado
    except OSError:
        pass
    if not criar:
        return ""
    novo = secrets.token_urlsafe(32)
    try:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_text(novo, encoding="utf-8")
    except OSError:
        pass
    return novo


def confere(esperado: str, apresentado: Optional[str]) -> bool:
    if not esperado:
        return False
    return hmac.compare_digest(esperado, (apresentado or "").strip())


# ---------------------------------------------------------------- código curto
# POR QUE UM CÓDIGO DE 6 DÍGITOS EXISTE AO LADO DO TOKEN
#
# O token tem 43 caracteres. Isso é ótimo contra força bruta e péssimo contra
# seres humanos: o primeiro acesso pelo celular falhou exatamente aqui — a URL
# partiu-se na cópia e o servidor devolveu "401 token inválido", que parece
# defeito de configuração quando é só um caractere perdido.
#
# O código resolve o ARRANQUE, não o uso: ele só abre a página que mostra o
# token, e é de lá que o token vai para o Atalho por um botão de copiar. A API
# continua exigindo o token de sempre.
#
# O que o torna seguro apesar de curto:
#   - vale 15 minutos e some, e abre a página UMA vez só;
#   - morre depois de 10 tentativas erradas, o que mata a força bruta
#     (10 chances em 1.000.000 não é chance);
#   - só vale dentro da rede local, como todo o resto.
ARQUIVO_CODIGO = "codigo.json"
VALIDADE_CODIGO_S = 15 * 60
MAX_TENTATIVAS = 10


def criar_codigo(pasta: Path) -> str:
    codigo = f"{secrets.randbelow(1000000):06d}"
    dados = {"codigo": codigo, "expira_em": time.time() + VALIDADE_CODIGO_S,
             "tentativas": 0}
    caminho = Path(pasta) / ARQUIVO_CODIGO
    try:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_text(json.dumps(dados), encoding="utf-8")
    except OSError:
        pass
    return codigo


def conferir_codigo(pasta: Path, apresentado: Optional[str]) -> bool:
    """Confere e CONSOME uma tentativa. Devolve False para tudo que não seja
    um código vivo e certo."""
    apresentado = (apresentado or "").strip()
    if not apresentado:
        return False
    caminho = Path(pasta) / ARQUIVO_CODIGO
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    if time.time() > float(dados.get("expira_em", 0)):
        caminho.unlink(missing_ok=True)
        return False
    if int(dados.get("tentativas", 0)) >= MAX_TENTATIVAS:
        caminho.unlink(missing_ok=True)
        return False

    acertou = hmac.compare_digest(str(dados.get("codigo", "")), apresentado)
    if acertou:
        # USO ÚNICO. A página que o código abre mostra o token inteiro; um
        # código que continuasse vivo por 15 minutos seria o token inteiro à
        # disposição de quem o visse por cima do ombro durante esse tempo.
        caminho.unlink(missing_ok=True)
        return True
    dados["tentativas"] = int(dados.get("tentativas", 0)) + 1
    try:
        caminho.write_text(json.dumps(dados), encoding="utf-8")
    except OSError:
        pass
    return False


# ------------------------------------------------------------------ Tailscale
# FORA DE CASA. O Tailscale liga o PC e o celular numa rede privada
# encriptada (WireGuard), sem abrir porta no roteador e sem expor nada à
# internet. Para o JARVIS nada muda: o servidor já escuta em 0.0.0.0, então
# atende também na interface do Tailscale, e o token continua obrigatório —
# um endereço 100.x não é localhost.
#
# O endereço do Tailscale serve em casa E fora dela, desde que a app esteja
# ligada no celular. Por isso, quando existe, é o que o Atalho deve usar.
TAILSCALE_EXE = r"C:\Program Files\Tailscale\tailscale.exe"


URL_PUBLICO_PADRAO = "https://jarvis.example.com"


def url_publica(servidor: Optional[bool] = None) -> str:
    """URL pública do JARVIS quando ele corre num servidor; "" no PC.

    Na VPS `jarvis.local` (mDNS) não existe: o Atalho da Siri tem de usar o
    domínio público. Explícito primeiro (JARVIS_URL_PUBLICO); sem ele, o modo
    servidor assume o domínio de produção. No PC (modo normal) devolve "" e
    tudo fica como era, com jarvis.local.

    `servidor` é o estado real (`not cfg.audio.habilitado`), que também vem do
    config.yaml; quem tem a config deve passá-lo. Sem ele, cai na variável
    JARVIS_AUDIO (o do Dockerfile).
    """
    explicita = os.environ.get("JARVIS_URL_PUBLICO", "").strip().rstrip("/")
    if explicita:
        return explicita
    if servidor is None:
        audio = os.environ.get("JARVIS_AUDIO", "").strip().lower()
        servidor = audio in ("0", "false", "no", "nao", "não", "off")
    return URL_PUBLICO_PADRAO if servidor else ""


def endereco_tailscale() -> dict:
    """{"ip", "nome", "ligado"} deste PC no Tailscale, ou {} se não houver.

    Pergunta ao próprio Tailscale em vez de adivinhar pela faixa 100.64/10:
    ele sabe também o NOME (MagicDNS), que é o que sobrevive a trocas de IP.
    """
    import json
    import subprocess

    exe = TAILSCALE_EXE if Path(TAILSCALE_EXE).is_file() else "tailscale"
    try:
        r = subprocess.run([exe, "status", "--json"], capture_output=True,
                           timeout=6, creationflags=0x08000000)
        dados = json.loads(r.stdout.decode("utf-8", "ignore") or "{}")
    except Exception:
        return {}
    eu = dados.get("Self") or {}
    ips = [ip for ip in (eu.get("TailscaleIPs") or []) if "." in ip]
    if not ips:
        return {}
    return {"ip": ips[0],
            "nome": str(eu.get("DNSName") or "").rstrip("."),
            "ligado": dados.get("BackendState") == "Running"}


def exige_token(host: str) -> bool:
    """Só o localhost dispensa. Qualquer outra ligação é rede."""
    return str(host).strip() not in ("127.0.0.1", "localhost", "::1")


def enderecos_lan() -> List[str]:
    """TODOS os IPs por onde alguém alcança esta máquina, o da rota padrão
    primeiro.

    TRÊS FONTES, PORQUE UMA SÓ MENTE. Medido nesta máquina, que tem Wi-Fi e
    um cabo USB de celular ao mesmo tempo:

        truque do socket UDP        -> só 10.198.144.208 (a rota padrão)
        getaddrinfo(gethostname())  -> só 10.198.144.208 (idem!)
        psutil.net_if_addrs()       -> as duas, inclusive 192.168.1.189

    As duas primeiras concordavam e estavam ambas incompletas — o Wi-Fi de
    casa, justamente a rede onde o celular está, não aparecia em nenhuma. Num
    PC com uma placa só, as três dão o mesmo e a diferença nunca aparece.

    O truque do UDP continua em primeiro lugar por um motivo: ele não lista,
    ele ORDENA. Saber qual interface o sistema prefere é informação que a
    enumeração não dá.
    """
    achados: List[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))      # não envia nada; só resolve a rota
        achados.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        import psutil

        for enderecos in psutil.net_if_addrs().values():
            for e in enderecos:
                ip = getattr(e, "address", "")
                if (getattr(e, "family", None) == socket.AF_INET
                        and ip and not ip.startswith(("127.", "169.254."))
                        and ip not in achados):
                    achados.append(ip)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in achados and not ip.startswith("127."):
                achados.append(ip)
    except OSError:
        pass
    return achados
