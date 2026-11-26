# -*- coding: utf-8 -*-
"""Cliente da JointSPACE — a API HTTP que a própria TV Philips expõe na rede.

POR QUE FALAR COM A TV, E NÃO COM O APP DO CELULAR
    O aplicativo "Philips TV Remote" não tem API para outro programa chamar.
    Mas ele não faz mágica: ele conversa com a TV por HTTP, na porta 1925/1926.
    É a mesma porta que este módulo usa. Ou seja, o JARVIS vira mais um controle
    remoto na rede — o celular pode estar desligado na gaveta.

AS DUAS GERAÇÕES (e por que o descobrimento testa quatro combinações)
    2014-2015 (não-Android)   http  :1925  API v1/v5  SEM autenticação
    2016+     (Android/Saphi) https :1926  API v6     COM pareamento por PIN

    Não há como saber qual é a sua sem perguntar à TV, então `sondar`
    pergunta: bate em /system nas quatro combinações e fica com a que responder.

SOBRE O CERTIFICADO AUTOASSINADO
    A TV apresenta um certificado que ela mesma assinou — nenhuma autoridade o
    valida, e não há como validá-lo. Por isso o contexto TLS aqui é
    `_create_unverified_context`. É aceitável porque: (a) o destino é um IP fixo
    na sua rede local, (b) o que trafega é "aumenta o volume", não segredo, e
    (c) o pareamento por PIN já prova que é a SUA TV — um impostor na rede não
    teria como exibir o PIN na tela da sala. Não copie este padrão para tráfego
    que saia da LAN.

SOBRE LIGAR A TV
    Quando a TV apaga, a placa de rede dela apaga junto na maioria dos modelos:
    a API para de responder e nenhum comando HTTP a acorda. Quem acorda é o
    Wake-on-LAN — um pacote UDP com o MAC repetido 16 vezes, que a placa de rede
    escuta mesmo dormindo. Por isso `ligar` manda o WoL PRIMEIRO e só depois
    tenta o HTTP, e por isso o MAC é gravado no pareamento: sem ele, dá para
    desligar a TV mas não para ligar.

    Ainda assim, o WoL só funciona se estiver habilitado no menu da TV
    (Ajustes > Definições gerais > EasyLink / "Ligar TV com Wi-Fi ou rede").
    Isso é configuração no aparelho; nenhum código contorna.

Sem dependência nova: urllib, ssl, hmac e socket são da biblioteca padrão.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import socket
import ssl
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# Chave de assinatura do pareamento. É pública — está no firmware de toda TV
# Philips e em todos os projetos abertos que falam JointSPACE. Não é segredo
# seu: é o que faz a TV reconhecer o formato do pedido. O segredo real é o PIN
# que aparece na sua tela, e esse muda a cada pareamento.
#
# ESTE VALOR NÃO SE ESCREVE DE CABEÇA. A primeira versão deste arquivo trazia
# uma chave parecida com esta, mas corrompida no meio — e o sintoma foi o pior
# possível: a TV aceitava o pedido, mostrava o PIN, e só então respondia
# "Invalid authentication parameters", o que parece erro de PIN ou de relógio.
# Confirmado contra duas implementações independentes:
#   github.com/danielperna84/ha-philipsjs  (integração do Home Assistant)
#   github.com/suborb/philips_android_tv
CHAVE_HA = ("ZmVay1EQVFOaZhwQ4Kv81ypLAZNczV9sG4KkseXWn1NEk6cXmPKO/"
            "MCa9sryslvLCFMnNe4Z4CPXzToowvhHvA==")
# O pylips usa outra chave. Não há consenso sobre a qual geração cada uma
# pertence, e descobrir custa um PIN por tentativa — então as duas entram na
# lista e quem decide é a TV.
CHAVE_PYLIPS = ("JCqdN5AcnAHgJYseUn7ER5k3qgtemfUvMRghQpTfTZq7Cvv8EPQPqfz6"
                "dDxPQPSu4gKFPWkJGw32zyASgJkHwCjU")
SEGREDO_PAREAMENTO = base64.b64decode(CHAVE_HA)

# (porta, https, versão da API) — na ordem em que valem a pena ser testadas: a
# geração Android é a esmagadora maioria das TVs em uso hoje.
COMBINACOES: Tuple[Tuple[int, bool, int], ...] = (
    (1926, True, 6),
    (1925, False, 6),
    (1925, False, 5),
    (1925, False, 1),
)

# A TV RECÉM-ACORDADA É LENTA; A TV QUENTE É RÁPIDA. Medido na 55PUS8009/12:
#
#   minutos após ligar     TCP 40 ms · TLS 92 ms · GET /system 161-210 ms
#   segundos após ligar    GET /system 17-30 s, e às vezes nem responde
#
# O serviço HTTPS dela sobe muito depois da imagem aparecer na tela. Um limite
# de 4 s — folgado para qualquer API moderna — reprovava a TV antes de ela
# abrir a boca, e o erro saía como "a TV não respondeu", mandando procurar o
# problema na rede, onde ele não estava.
#
# Um limite alto não custa nada quando a TV está boa (ele nunca é atingido) e
# é o que salva o primeiro comando depois de ligar. Para o caso de a TV estar
# mesmo desligada, quem responde rápido é o TCP, que falha na hora.
TIMEOUT_PADRAO_S = 12.0
TIMEOUT_PAREAMENTO_S = 45.0

# Quanto esperar a TV nascer depois do Wake-on-LAN. Generoso pelo mesmo motivo
# acima: entre o pacote mágico e a API responder passam dezenas de segundos.
ESPERA_LIGAR_S = 35.0

# Intervalo mínimo entre dois pedidos à mesma TV. Ver a explicação em `pedir`.
INTERVALO_MINIMO_S = 0.5

# Prazo do toque de TCP que decide se a TV está acordada. Ver `estado`.
SONDA_TCP_S = 1.5

# ROTAS QUE PENDURAM A TV — não chame nenhuma delas.
#
# O servidor web da 55PUS8009/12 atende UM pedido de cada vez. Uma rota que
# demora mais que o limite não devolve erro: ela deixa o servidor preso, e a
# partir daí NADA mais responde — nem a porta encriptada, nem a simples. A TV
# continua funcionando como televisão; só a API morre, e só volta com um
# ciclo de energia no aparelho.
#
# Aconteceu aqui com a lista completa de canais. O custo é alto e o benefício
# é zero (o JARVIS muda de canal por número, não precisa da lista), então a
# regra é simples: bloquear na porta de entrada, com o motivo escrito.
ROTAS_PERIGOSAS = {
    "channeldb/tv/channelLists/all": "a lista completa de canais trava o "
                                     "servidor web desta geração de TV",
}

# Teclas do controle remoto, como a TV as nomeia. A lista do firmware é maior;
# estas são as que um comando falado alcança.
TECLAS = {
    "standby": "Standby", "ligar": "Standby", "desligar": "Standby",
    "volume mais": "VolumeUp", "volume menos": "VolumeDown", "mudo": "Mute",
    "canal mais": "ChannelStepUp", "canal menos": "ChannelStepDown",
    "cima": "CursorUp", "baixo": "CursorDown", "esquerda": "CursorLeft",
    "direita": "CursorRight", "ok": "Confirm", "confirmar": "Confirm",
    "voltar": "Back", "inicio": "Home", "menu": "Home",
    "fonte": "Source", "entrada": "Source",
    "play": "PlayPause", "pausar": "PlayPause", "pausa": "PlayPause",
    "parar": "Stop", "proximo": "Next", "anterior": "Previous",
    "opcoes": "Options", "info": "Info", "legenda": "Subtitle",
    "buscar": "Find", "ambilight": "AmbilightOnOff", "tv": "WatchTV",
    # O botão de Smart TV do comando. Nesta geração (NetTV/VEWD) é ele que
    # abre o portal onde Netflix e YouTube vivem — não há rota de API para
    # lançar um aplicativo específico, só a tecla.
    "aplicativos": "Online", "portal": "Online", "smart tv": "Online",
    "vermelho": "RedColour", "verde": "GreenColour",
    "amarelo": "YellowColour", "azul": "BlueColour",
    "gravar": "Record", "avancar": "FastForward", "retroceder": "Rewind",
}

# Passo de espera dentro de uma sequência: "esperar:2" para dois segundos.
PREFIXO_ESPERA = "esperar:"


def _normalizar(texto: str) -> str:
    sem = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in sem if not unicodedata.combining(c)).lower().strip()


def _contexto_tls() -> ssl.SSLContext:
    ctx = ssl._create_unverified_context()
    try:
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")   # firmware antigo negocia cifras velhas
    except ssl.SSLError:
        pass
    return ctx


def difusao_da_rede(host: str) -> str:
    """O endereço de difusão da rede onde o aparelho vive (assume /24).

    Assumir /24 é seguro para rede doméstica — é o que praticamente todo
    roteador entrega. Numa rede com outra máscara, o pior caso é o pacote não
    chegar, que é exatamente o que acontecia antes desta função existir.
    """
    partes = str(host).split(".")
    if len(partes) == 4 and all(p.isdigit() for p in partes):
        return ".".join(partes[:3] + ["255"])
    return "255.255.255.255"


PADRAO_MAC = re.compile(r"([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}")


def mac_pela_arp(host: str) -> str:
    """Lê o MAC do aparelho na tabela ARP do sistema operacional.

    Toca no aparelho antes de perguntar: a entrada ARP só existe se houve
    tráfego recente, e depois de um tempo parada o Windows a descarta.
    """
    try:
        socket.create_connection((host, 1926), timeout=2).close()
    except OSError:
        try:
            socket.create_connection((host, 1925), timeout=2).close()
        except OSError:
            pass                      # sem resposta o ARP pode ainda estar lá
    try:
        import subprocess

        r = subprocess.run(["arp", "-a", host], capture_output=True,
                           creationflags=0x08000000)
        saida = r.stdout.decode("utf-8", "ignore")
    except Exception:
        return ""
    for linha in saida.splitlines():
        if host not in linha:
            continue
        achado = PADRAO_MAC.search(linha)
        if achado and achado.group(0) not in ("00-00-00-00-00-00",
                                              "00:00:00:00:00:00"):
            return achado.group(0)
    return ""


def _interface_para(destino: str) -> str:
    """Qual IP local o sistema usa para falar com este destino."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.connect((destino, 9))
        local = s.getsockname()[0]
        s.close()
        return local
    except OSError:
        return ""


def acordar(mac: str, broadcast: str = "255.255.255.255") -> bool:
    """Manda o pacote mágico do Wake-on-LAN. Não há resposta: só se sabe se
    funcionou perguntando à TV depois.

    O ENDEREÇO DE DIFUSÃO IMPORTA, E MUITO. Medido nesta máquina, que tem duas
    redes ao mesmo tempo (Wi-Fi de casa e cabo USB do celular):

        255.255.255.255  ->  sai pela interface 127.0.0.1   (loopback!)
        192.168.1.255    ->  sai pela interface 192.168.1.189 (Wi-Fi, certo)

    Ou seja, a difusão "para todos" era entregue ao próprio computador e a TV
    nunca via nada. Num PC com uma placa só o erro não aparece — e é por isso
    que ele sobreviveu à revisão. Por isso o chamador passa a difusão da rede
    DO APARELHO, e o socket é amarrado à interface daquela rede antes de
    enviar: com duas rotas padrão, deixar o sistema escolher é sorteio.
    """
    limpo = "".join(c for c in mac if c in "0123456789abcdefABCDEF")
    if len(limpo) != 12:
        return False
    pacote = b"\xff" * 6 + bytes.fromhex(limpo) * 16

    destinos = [broadcast]
    if broadcast != "255.255.255.255":
        destinos.append("255.255.255.255")   # cinto e suspensórios
    origem = _interface_para(broadcast)

    enviado = False
    for destino in destinos:
        # Portas 9 e 7 são as duas convenções; manda nas duas porque custa nada.
        for porta in (9, 7):
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                if origem:
                    s.bind((origem, 0))
                s.sendto(pacote, (destino, porta))
                s.close()
                enviado = True
            except OSError:
                pass
    return enviado


@dataclass
class Credencial:
    """O que o pareamento produz e o que precisa sobreviver a um reinício."""
    host: str
    porta: int = 1926
    versao: int = 6
    segura: bool = True
    usuario: str = ""
    senha: str = ""
    mac: str = ""
    nome: str = "TV"
    # Qual variante de assinatura esta TV aceitou no pareamento. Guardado
    # porque é a única prova de qual das implementações abertas está certa
    # para este modelo — e porque um dia vai poupar esta investigação inteira.
    variante: str = ""
    # Sequências de teclas aprendidas para esta TV, por nome:
    #   {"netflix": ["Online", "esperar:3", "CursorRight", "Confirm"]}
    # Vivem na credencial porque são PROPRIEDADE DO APARELHO: a ordem dos
    # ícones do portal muda de modelo para modelo e de firmware para
    # firmware. Codificar isso no core seria inventar um padrão que não
    # existe; guardar junto da TV é reconhecer que é ela quem decide.
    atalhos: dict = field(default_factory=dict)

    def para_json(self) -> dict:
        return {"host": self.host, "porta": self.porta, "versao": self.versao,
                "segura": self.segura, "usuario": self.usuario,
                "senha": self.senha, "mac": self.mac, "nome": self.nome,
                "variante": self.variante, "atalhos": self.atalhos}

    @classmethod
    def de_json(cls, d: dict) -> "Credencial":
        return cls(host=str(d.get("host", "")), porta=int(d.get("porta", 1926)),
                   versao=int(d.get("versao", 6)), segura=bool(d.get("segura", True)),
                   usuario=str(d.get("usuario", "")), senha=str(d.get("senha", "")),
                   mac=str(d.get("mac", "")), nome=str(d.get("nome", "TV")),
                   variante=str(d.get("variante", "")),
                   atalhos=dict(d.get("atalhos") or {}))


class ErroTV(Exception):
    """Falha de comunicação com a TV, já traduzida para português falável."""


class TVPhilips:
    def __init__(self, cred: Credencial, timeout_s: float = TIMEOUT_PADRAO_S):
        self.cred = cred
        self.timeout_s = timeout_s
        self._abridor = self._montar_abridor()
        self._ultimo_pedido = 0.0

    # ------------------------------------------------------------- transporte
    def _montar_abridor(self):
        handlers = [urllib.request.HTTPSHandler(context=_contexto_tls())]
        if self.cred.usuario and self.cred.senha:
            # A API v6 usa digest: a senha nunca vai na rede em claro, e o
            # urllib refaz o desafio sozinho a cada 401.
            gerente = urllib.request.HTTPPasswordMgrWithDefaultRealm()
            gerente.add_password(None, self._base(), self.cred.usuario, self.cred.senha)
            handlers.append(urllib.request.HTTPDigestAuthHandler(gerente))
        return urllib.request.build_opener(*handlers)

    def _base(self) -> str:
        esquema = "https" if self.cred.segura else "http"
        return f"{esquema}://{self.cred.host}:{self.cred.porta}"

    def _url(self, caminho: str) -> str:
        limpo = caminho.lstrip("/")
        return f"{self._base()}/{self.cred.versao}/{limpo}"

    def pedir(self, caminho: str, dados: Optional[dict] = None,
              timeout: Optional[float] = None) -> dict:
        """GET quando `dados` é None, POST quando não é. Devolve dict — vazio
        quando a TV responde 200 sem corpo, que é o caso de quase todo POST."""
        motivo = ROTAS_PERIGOSAS.get(caminho.strip("/"))
        if motivo:
            raise ErroTV(f"não vou pedir isso à TV: {motivo}")

        # ESPAÇAMENTO OBRIGATÓRIO ENTRE PEDIDOS. Cada chamada abre uma ligação
        # TLS nova, e a pilha SSL desta TV de 2014 não aguenta handshakes em
        # rajada: sondando rotas em sequência, ela parou de responder até ao
        # aperto de mão, e o sintoma ("a TV não respondeu") apontava para rede
        # caída — que estava perfeita, com router e MEOBox a 100%.
        #
        # Meio segundo é invisível para quem fala ("liga a TV" faz um pedido,
        # não vinte) e é o que mantém a TV viva quando o código faz uma
        # sequência, como ao digitar um número de canal.
        espera = INTERVALO_MINIMO_S - (time.time() - self._ultimo_pedido)
        if espera > 0:
            time.sleep(espera)
        self._ultimo_pedido = time.time()

        corpo = None if dados is None else json.dumps(dados).encode("utf-8")
        req = urllib.request.Request(self._url(caminho), data=corpo,
                                     headers={"Content-Type": "application/json"})
        try:
            with self._abridor.open(req, timeout=timeout or self.timeout_s) as r:
                cru = r.read().decode("utf-8", "ignore").strip()
        except urllib.error.HTTPError as exc:
            # As mensagens são FRASES COMPLETAS de propósito: elas são faladas
            # em voz alta tal como estão. "403" não diz nada a ninguém; "a TV
            # recusou, este modelo pode não ter esse recurso" diz tudo.
            if exc.code == 401:
                raise ErroTV("a TV recusou a credencial; é preciso parear de "
                             "novo") from exc
            if exc.code == 403:
                # MEDIDO NA 55PUS8009/12: /applications responde 403 mesmo
                # com credencial válida. Não é permissão faltando, é recurso
                # que o firmware dela não oferece.
                raise ErroTV("a TV recusou esse comando; o modelo dela pode "
                             "não ter esse recurso") from exc
            raise ErroTV(f"a TV respondeu com erro {exc.code}") from exc
        except (urllib.error.URLError, socket.timeout, OSError) as exc:
            raise ErroTV("a TV não respondeu; ela pode estar desligada ou "
                         "fora da rede") from exc
        if not cru:
            return {}
        try:
            return json.loads(cru)
        except json.JSONDecodeError:
            return {"cru": cru}

    # ---------------------------------------------------------------- leitura
    def sistema(self) -> dict:
        return self.pedir("system")

    def acessivel(self) -> bool:
        try:
            self.sistema()
            return True
        except ErroTV:
            return False

    def estado(self) -> str:
        """'ligada', 'desligada' ou 'inacessível'.

        A distinção que importa: 'desligada' é a TV respondendo que está em
        standby (rede acordada); 'inacessível' é ela nem responder — o que
        também costuma significar desligada, mas pode ser rede errada.
        """
        # SONDA RÁPIDA ANTES DO PEDIDO. Em standby a placa de rede da TV dorme:
        # não chega recusa nenhuma, só silêncio, e o pedido HTTPS esperava o
        # limite inteiro — 12 s para dizer "está desligada". Medido na Siri,
        # isso bastava para o atalho expirar. Um toque de TCP com prazo curto
        # separa "dormindo" de "acordada" em 1,5 s. (Quando a TV está acordada
        # mas lenta a subir o HTTPS, o TCP aceita na hora e seguimos para o
        # pedido com o limite longo — os dois casos não se confundem.)
        if not self._porta_responde():
            return "inacessível"
        try:
            r = self.pedir("powerstate")
        except ErroTV:
            return "inacessível"
        estado = str(r.get("powerstate", "")).lower()
        if estado == "on":
            return "ligada"
        if estado:
            return "desligada"
        return "ligada" if r else "inacessível"

    def _porta_responde(self, limite_s: float = SONDA_TCP_S) -> bool:
        try:
            socket.create_connection((self.cred.host, self.cred.porta),
                                     timeout=limite_s).close()
            return True
        except OSError:
            return False

    def volume(self) -> dict:
        return self.pedir("audio/volume")

    def aplicativos(self) -> List[dict]:
        r = self.pedir("applications")
        return list(r.get("applications", []))

    def mac_pela_rede(self) -> str:
        """O MAC da interface que a TV está REALMENTE usando.

        Duas fontes, e a ordem importa. A própria TV responde em
        /network/devices, mas ela lista as interfaces que TEM — e uma TV com
        Wi-Fi e Ethernet pode devolver primeiro a placa de cabo, que está
        desconectada. Mandar Wake-on-LAN para um MAC que não está na rede é
        gritar para uma porta fechada.

        A tabela ARP do sistema não tem essa ambiguidade: ela guarda o MAC de
        quem respondeu neste IP, que é por definição a interface ligada. Por
        isso ela vem primeiro, e a TV é só a reserva.
        """
        pela_arp = mac_pela_arp(self.cred.host)
        if pela_arp:
            return pela_arp
        try:
            r = self.pedir("network/devices")
        except ErroTV:
            return ""
        itens = r if isinstance(r, list) else r.get("devices", [])
        for item in itens:
            if isinstance(item, dict) and str(item.get("mac", "")).strip():
                return str(item["mac"]).strip()
        return ""

    # ------------------------------------------------------------------ ações
    def tecla(self, nome: str) -> bool:
        chave = TECLAS.get(_normalizar(nome), nome)
        self.pedir("input/key", {"key": chave})
        return True

    def ligar(self, espera_s: float = ESPERA_LIGAR_S) -> bool:
        """WoL primeiro, HTTP depois, e confirma pelo estado — não pelo 'mandei
        o comando'. Ligar é justamente o caso em que mandar e funcionar são
        coisas diferentes."""
        if self.estado() == "ligada":
            return True
        if self.cred.mac:
            acordar(self.cred.mac, difusao_da_rede(self.cred.host))
        limite = time.time() + espera_s
        while time.time() < limite:
            try:
                self.pedir("powerstate", {"powerstate": "On"}, timeout=6.0)
            except ErroTV:
                pass
            if self.estado() == "ligada":
                return True
            time.sleep(1.0)
        return False

    def desligar(self, espera_s: float = 6.0) -> bool:
        """Desliga e CONFIRMA pelo estado, não pela resposta.

        MEDIDO NA 55PUS8009/12: o POST em /powerstate responde
        `<html>...Ok...</html>` — com 200, com cara de sucesso — e não faz
        absolutamente nada. Quem desliga é a tecla Standby, a mesma do
        comando. Se a confirmação fosse a resposta HTTP, este método mentiria
        e o JARVIS diria "TV desligada" para uma TV acesa.

        Por isso as duas formas são tentadas em sequência, e entre elas quem
        decide é o `estado()`. A ordem mantém o POST primeiro porque em
        modelos mais novos ele funciona e é mais limpo que simular um botão.
        """
        inicial = self.estado()
        if inicial == "inacessível":
            # NÃO contar isto como sucesso. "Não respondeu" e "está em
            # standby" parecem a mesma coisa daqui, mas a primeira também
            # cobre rede caída e IP trocado. Dizer "TV desligada" quando a
            # verdade é "não falei com ela" esconde justamente o problema que
            # o usuário precisa saber.
            raise ErroTV("a TV não responde; ou já está desligada, ou saiu da rede")
        if inicial == "desligada":
            return True
        for tentar in (lambda: self.pedir("powerstate", {"powerstate": "Standby"}),
                       lambda: self.tecla("Standby")):
            try:
                tentar()
            except ErroTV:
                continue
            limite = time.time() + espera_s
            while time.time() < limite:
                time.sleep(1.0)
                if self.estado() != "ligada":
                    return True
        return self.estado() != "ligada"

    def definir_volume(self, valor: int) -> int:
        atual = self.volume()
        minimo = int(atual.get("min", 0))
        maximo = int(atual.get("max", 60)) or 60
        alvo = max(minimo, min(maximo, int(valor)))
        self.pedir("audio/volume", {"muted": False, "current": alvo})
        return alvo

    def ajustar_volume(self, passos: int) -> None:
        for _ in range(min(abs(int(passos)), 20)):
            self.tecla("VolumeUp" if passos > 0 else "VolumeDown")
            time.sleep(0.12)

    def mudo(self, ligado: bool = True) -> bool:
        atual = self.volume()
        self.pedir("audio/volume", {"muted": bool(ligado),
                                    "current": int(atual.get("current", 10))})
        return ligado

    def ambilight(self, ligado: bool) -> bool:
        self.pedir("ambilight/power", {"power": "On" if ligado else "Off"})
        return ligado

    def sequencia(self, passos: List[str]) -> int:
        """Toca uma sequência de teclas, como quem pega no comando.

        POR QUE ISTO EXISTE. Nesta geração de TV não há rota de API que lance
        um aplicativo: `/applications` responde 403 porque a rota nasceu nos
        modelos Android, de 2016 em diante. O que sobra é o que um humano
        faria — apertar os botões na ordem certa.

        É FRÁGIL POR NATUREZA, e o código não deve fingir o contrário: a
        sequência depende da posição dos ícones no portal, que muda com o
        firmware. Por isso ela não mora aqui; mora na credencial da TV, onde
        o usuário a grava e corrige. Aqui só se executa.

        Um passo é o nome de uma tecla ou "esperar:N" — a espera importa,
        porque o portal demora a desenhar e uma tecla enviada cedo demais cai
        no vazio.
        """
        feitos = 0
        for passo in passos:
            texto = str(passo).strip()
            if texto.lower().startswith(PREFIXO_ESPERA):
                try:
                    time.sleep(min(float(texto.split(":", 1)[1]), 15.0))
                except (ValueError, IndexError):
                    pass
                continue
            self.tecla(texto)
            feitos += 1
        return feitos

    def abrir_aplicativo(self, nome: str) -> str:
        """Casa pelo nome exibido, sem acento e sem caixa. Devolve o nome real
        aberto — que é o que o JARVIS vai falar de volta."""
        alvo = _normalizar(nome)
        for app in self.aplicativos():
            rotulo = str(app.get("label", ""))
            if alvo and alvo in _normalizar(rotulo):
                self.pedir("activities/launch", {"intent": app.get("intent", {})})
                return rotulo
        raise ErroTV(f"não encontrei o aplicativo '{nome}' na TV")


# --------------------------------------------------------------- descobrimento
def sondar(host: str, timeout_s: float = 2.0) -> Optional[Credencial]:
    """Descobre porta e versão da API perguntando à TV. None se não é Philips
    (ou se está com a rede dormindo)."""
    for porta, segura, versao in COMBINACOES:
        cred = Credencial(host=host, porta=porta, versao=versao, segura=segura)
        try:
            info = TVPhilips(cred, timeout_s=timeout_s).sistema()
        except ErroTV:
            continue
        if not isinstance(info, dict) or not info:
            continue
        cred.nome = str(info.get("name") or info.get("model") or "TV Philips")
        api = info.get("api_version") or {}
        if isinstance(api, dict) and api.get("Major"):
            cred.versao = int(api["Major"])
        return cred
    return None


def varrer(prefixo: str, inicio: int = 1, fim: int = 254,
           timeout_s: float = 0.35, trabalhadores: int = 64) -> List[Credencial]:
    """Varre a faixa da rede local atrás de TVs. Só bate na porta da API — não
    é um scanner de portas, é uma pergunta em endereço conhecido."""
    from concurrent.futures import ThreadPoolExecutor

    def testar(n: int) -> Optional[Credencial]:
        host = f"{prefixo}.{n}"
        # Antes do HTTP, um toque de TCP: 254 handshakes TLS completos seriam
        # eternos, e a esmagadora maioria dos endereços não tem ninguém.
        for porta in (1926, 1925):
            try:
                with socket.create_connection((host, porta), timeout=timeout_s):
                    pass
            except OSError:
                continue
            return sondar(host, timeout_s=3.0)
        return None

    achados: List[Credencial] = []
    with ThreadPoolExecutor(max_workers=trabalhadores) as pool:
        for cred in pool.map(testar, range(inicio, fim + 1)):
            if cred is not None:
                achados.append(cred)
    return achados


# ------------------------------------------------------------------ pareamento
def _assinar(timestamp: int, pin: str, chave: bytes = SEGREDO_PAREAMENTO) -> str:
    """A assinatura como o Home Assistant a faz: base64 do digest CRU."""
    assinatura = hmac.new(chave, (str(timestamp) + str(pin)).encode("utf-8"),
                          hashlib.sha1)
    return base64.b64encode(assinatura.digest()).decode("utf-8")


def _variantes_de_assinatura(timestamp: int, pin: str) -> List[Tuple[str, str]]:
    """Todas as formas plausíveis da assinatura, da mais confiável para a menos.

    POR QUE UMA LISTA, E NÃO UMA FÓRMULA SÓ. Os projetos abertos que falam com
    estas TVs discordam entre si em dois pontos — qual a chave e se o que se
    assina em base64 é o digest cru ou o hexdigest. Não há documentação oficial
    para desempatar, e cada tentativa empírica custa um PIN novo lido na tela
    pelo usuário.

    Como um pedido leva ~200 ms e a TV dá 30 segundos, cabem todas as variantes
    dentro de uma única janela. Trocar seis tentativas de um segundo por seis
    idas e vindas ao usuário é o negócio óbvio.

    A ordem não é arbitrária: primeiro a do Home Assistant, que é a
    implementação mais usada e mantida das três.
    """
    chaves = (("ha", base64.b64decode(CHAVE_HA)),
              ("pylips", base64.b64decode(CHAVE_PYLIPS)))
    variantes: List[Tuple[str, str]] = []
    for nome_chave, chave in chaves:
        bruto = hmac.new(chave, (str(timestamp) + str(pin)).encode("utf-8"),
                         hashlib.sha1)
        cru = base64.b64encode(bruto.digest()).decode("utf-8")
        hexa = base64.b64encode(bruto.hexdigest().encode("utf-8")).decode("utf-8")
        variantes.append((f"{nome_chave}/digest", cru))
        variantes.append((f"{nome_chave}/hexdigest", hexa))
        # O pylips e o philips_android_tv fazem `str(b64encode(...))`, que em
        # Python 3 produz literalmente "b'...'" — com o b e as aspas. Parece
        # defeito, mas se as TVs aceitam esses projetos, pode ser o que elas
        # esperam. Entra por último, justamente por ser a hipótese mais
        # esquisita.
        variantes.append((f"{nome_chave}/str-bytes",
                          str(base64.b64encode(bruto.hexdigest().encode("utf-8")))))
    return variantes


def _identidade(device_id: str) -> dict:
    return {"device_name": "JARVIS", "device_os": "Windows",
            "app_name": "JARVIS Local", "type": "native",
            "app_id": "jarvis.local", "id": device_id}


def pedir_pareamento(cred: Credencial) -> Tuple[str, str, int]:
    """Passo 1: pede o par. A TV mostra um PIN de 4 dígitos na tela. Devolve
    (device_id, auth_key, timestamp) para o passo 2."""
    device_id = base64.b64encode(
        hashlib.sha1(str(time.time()).encode()).digest()).decode()[:16]
    anonima = Credencial.de_json({**cred.para_json(), "usuario": "", "senha": ""})
    r = TVPhilips(anonima).pedir(
        "pair/request",
        {"scope": ["read", "write", "control"], "device": _identidade(device_id)},
        timeout=TIMEOUT_PAREAMENTO_S)
    if str(r.get("error_id", "")).upper() != "SUCCESS":
        raise ErroTV(f"a TV recusou o pareamento: {r.get('error_text') or r}")
    return device_id, str(r.get("auth_key", "")), int(r.get("timestamp", 0))


def confirmar_pareamento(cred: Credencial, device_id: str, auth_key: str,
                         timestamp: int, pin: str) -> Credencial:
    """Passo 2: devolve o PIN assinado. A partir daqui a credencial é
    permanente — a TV a aceita até você removê-la no menu dela."""
    autenticada = Credencial.de_json({**cred.para_json(),
                                      "usuario": device_id, "senha": auth_key})
    pin = str(pin).strip()
    tv = TVPhilips(autenticada)
    ultimo = ""
    for rotulo, assinatura in _variantes_de_assinatura(timestamp, pin):
        try:
            r = tv.pedir("pair/grant", {
                "auth": {"auth_AppId": "1", "pin": pin,
                         "auth_timestamp": timestamp,
                         "auth_signature": assinatura},
                "device": _identidade(device_id)}, timeout=TIMEOUT_PAREAMENTO_S)
        except ErroTV as exc:
            ultimo = f"{rotulo}: {exc}"
            continue
        if str(r.get("error_id", "")).upper() in ("SUCCESS", ""):
            autenticada.variante = rotulo
            if not autenticada.mac:
                autenticada.mac = TVPhilips(autenticada).mac_pela_rede()
            return autenticada
        ultimo = f"{rotulo}: {r.get('error_text') or r}"
    raise ErroTV(f"PIN recusado em todas as variantes de assinatura ({ultimo})")
