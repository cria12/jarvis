"""Ponte PC ⇄ VPS: o PC liga-se PARA FORA e atende o que a VPS lhe passa.

O PROBLEMA (01/10): pela Siri o pedido chega à VPS, e a VPS não tem os
arquivos do PC, o teclado do PC (ditado), a rede de casa (TV) nem o WhatsApp
do PC. "Procura o contrato" e "modo de transcrição" pela Siri não podiam
funcionar — a VPS só sabia conversar.

A SOLUÇÃO: o JARVIS do PC abre um WebSocket para a VPS e deixa-o aberto. É
uma ligação de SAÍDA — atravessa o router e a firewall como qualquer site,
sem abrir porta nenhuma e sem Tailscale na VPS. Enquanto ela está de pé, a
VPS reencaminha cada pedido da Siri para o PC, que o trata como trataria um
pedido do celular na rede de casa (o mesmo /api/falar, a mesma segurança).
Com o PC desligado, a ligação cai e a VPS volta a responder sozinha.

O token que a ponte usa é o da VPS, e chega ao PC pelo mesmo código de 6
dígitos do celular (`python jarvis.py ponte parear CODIGO`): vai direto da
VPS para data/ponte.json, sem passar por ninguém.

A MESMA MEMÓRIA NOS DOIS (09/10): "lembra que…" dito à Siri ficava só na VPS,
e dito ao microfone só no PC. Pela mesma ligação passam agora os FATOS da
memória permanente (core/memoria_permanente.py). Mensagens de memória têm
"tipo" e nunca "id" — não se confundem com pedido/resposta:

  {"tipo": "memoria", "v": 1, "acao": "estado"|"mudanca", "itens": [...]}

  item vivo:     {"texto", "categoria", "origem", "criado_em", "em", "removido": false}
  item apagado:  {"texto", "em", "removido": true}

Ao ligar, cada lado manda o seu "estado" inteiro (fatiado em mensagens de
até ITENS_POR_MENSAGEM itens); depois, cada fato criado ou esquecido segue
logo como "mudanca". Quem recebe funde (aplicar_sync: a operação mais recente
ganha) e não reenvia — não há eco. Uma versão antiga do outro lado ignora o
que não conhece: a VPS antiga não acha o "id" e descarta; o PC antigo
responde "rota desconhecida" com id nulo, que a VPS nova também descarta.
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

ARQUIVO = "ponte.json"
AGENTE = "JARVIS-ponte/1"
# Espera entre tentativas de ligação: começa curta (a VPS a reiniciar volta
# em segundos) e cresce até um minuto (VPS fora do ar não merece martelo).
ESPERA_MIN_S, ESPERA_MAX_S = 2.0, 60.0
# Ver _uma_ligacao: a rede do PC é lenta a abrir e tem soluços.
#
#
# PING_S ERA 25 (11/11). O registo do PC desse dia, 12 quedas com 1006 numa
# hora: a ligação durou 25,4 · 49,7 · 300,0 · 50,0 · 150,1 · 50,1 · 500,1 ·
# 576,9 · 175,0 · 50,1 · 600,1 · 475,0 s. Dez das doze são múltiplos de 25 s
# ao décimo de segundo — e 25 s era o intervalo do ping dos DOIS lados (este
# e o ws_ping_interval do uvicorn, em interfaces/cli.py). Uma rede que falha
# ao acaso não acerta no relógio do ping. Duas leituras, e não se sabe qual:
#   1. a ligação já estava morta e só o pacote seguinte (o ping) o descobria
#      — um intermediário (NAT do router ou do operador, Cloudflare, Traefik,
#      a rede do Docker) que esquece um fluxo calado há ~25 s, às vezes;
#   2. os dois pings, nascidos no mesmo instante e com o mesmo período,
#      cruzam-se sempre no caminho, e algum proxy tropeça nisso.
# Em loopback, com as mesmas bibliotecas e os mesmos prazos, não cai (170 s,
# zero quedas): o defeito não está no protocolo dos dois lados, está no
# caminho. A correção serve às duas leituras: aqui 10 s (o fluxo nunca fica
# calado mais do que isso) e na VPS 17 s (os dois relógios deixam de bater
# juntos; só coincidem de 170 em 170 s). O prazo de resposta continua largo
# (60 s), para o soluço de rede de 10/10 não derrubar nada.
# NÃO ESTÁ PROVADO ao vivo. Conferir pelas quedas por hora (`estado`) e pela
# duração de cada ligação no registo: quedas em múltiplos de 10 s apontam
# para a leitura 1 com um limite ainda mais curto; em múltiplos de 170 s,
# para a leitura 2.
TEMPO_ABRIR_S, PING_S, PING_PRAZO_S = 40.0, 10.0, 60.0
# O ping do lado que ACEITA a ligação (ws_ping_interval do uvicorn, na VPS).
PING_SERVIDOR_S = 17.0
# Sem ponte configurada, a thread só espreita de vez em quando se o
# ficheiro apareceu — parear não obriga a reiniciar o JARVIS.
ESPREITAR_S = 20.0

Emissor = Callable[[str, str], None]

# ------------------------------------------------- memória pela ponte
TIPO_MEMORIA = "memoria"
# Do PC para a VPS: "manda isto ao WhatsApp do dono" (um lembrete que tocou).
TIPO_WHATSAPP = "whatsapp"
# A agenda do PC (data/contatos.json), mandada a cada ligação. Visto a 10/10:
# "manda mensagem ao Papai" pelo WhatsApp chegava ao PC, que a "enviava" pelo
# WhatsApp Desktop (Enter numa janela) — e nada saía. A VPS manda-a pela
# Evolution, mas só sabe quem é o "Papai" com esta lista.
TIPO_CONTATOS = "contatos"
# Da VPS para o PC: "já ninguém espera por esta pergunta" (11/11). A VPS deu
# ao PC um prazo, ele não cumpriu, e ela respondeu com o modelo dela; o turno
# do PC é largado para não haver duas respostas (ver app._atender).
TIPO_ABANDONAR = "abandonar"
MAX_CONTATOS = 3000
# Do PC para a VPS (11/11), para a vigia (core/vigia.py) avisar no WhatsApp
# quando algo do PC avaria: o Ollama Cloud ficou sem créditos e o Tiago só
# soube ao falar com o JARVIS — ninguém olha para o painel. O PC manda um
# resumo da saúde ao ligar e a cada RELATORIO_S:
#   {"tipo": "saude_pc", "v": 1, "ram": {"percent"}, "ollama": {"ok", "detalhe"},
#    "voz": {componente: detalhe, ...só os falhados}, "ocioso_s"}
# e, quando sai a bem (JARVIS a fechar, Windows a encerrar ou a suspender):
#   {"tipo": "vou_desligar", "motivo": "..."}
# para a VPS não tomar o PC desligado à noite por avaria. Uma VPS antiga
# ignora os dois (tipo desconhecido).
TIPO_SAUDE = "saude_pc"
TIPO_DESLIGAR = "vou_desligar"
RELATORIO_S = 60.0

# Os testes e trabalhos (core/avaliacoes.py, 11/11): a VPS monta o bom dia
# das 7h30, mas o Tiago fala quase sempre ao PC. Cada lado manda a lista
# INTEIRA (com as lápides dos apagados) ao ligar e a cada mudança sua:
#
#   {"tipo": "avaliacoes", "v": 1, "itens": [{"id", "tipo", "disciplina",
#    "data", "estado", "criado_em", "em"}, ...]}
#
# Quem recebe funde item a item (ganha o "em" mais recente) e não reenvia.
# São dezenas de itens: mandar tudo é mais simples, e mais robusto, que
# mandar só a diferença — uma mensagem perdida corrige-se na seguinte.
TIPO_AVALIACOES = "avaliacoes"
ACOES_MEMORIA = ("estado", "mudanca")
# Uma mensagem leva no máximo isto; o estado inteiro vai em várias. Com o
# texto limitado a MAX_TEXTO_SYNC, cabe folgado no max_size da ligação.
ITENS_POR_MENSAGEM = 200


def mensagens_memoria(acao: str, itens: List[dict]) -> List[dict]:
    """O estado ou a mudança, fatiado em mensagens do protocolo."""
    return [{"tipo": TIPO_MEMORIA, "v": 1, "acao": acao,
             "itens": itens[i:i + ITENS_POR_MENSAGEM]}
            for i in range(0, len(itens), ITENS_POR_MENSAGEM)]


def aplicar_mensagem_memoria(memoria: Any, msg: dict) -> int:
    """Funde uma mensagem de memória do outro lado; 0 se não é uma válida.

    O que vem pela ponte é dado: só fatos, e só até ITENS_POR_MENSAGEM por
    mensagem — o resto é descartado, nunca executado (ver validar_item).
    """
    if memoria is None or not isinstance(msg, dict):
        return 0
    if msg.get("tipo") != TIPO_MEMORIA or msg.get("acao") not in ACOES_MEMORIA:
        return 0
    itens = msg.get("itens")
    if not isinstance(itens, list):
        return 0
    return int(memoria.aplicar_sync(itens[:ITENS_POR_MENSAGEM]) or 0)


def mensagem_avaliacoes(itens: List[dict]) -> dict:
    from core.avaliacoes import MAX_SYNC

    return {"tipo": TIPO_AVALIACOES, "v": 1, "itens": list(itens)[:MAX_SYNC]}


def aplicar_mensagem_avaliacoes(lista: Any, msg: dict) -> int:
    """Funde a lista do outro lado; 0 se a mensagem não é uma válida. Os
    itens são dados, validados um a um (core/avaliacoes._item_valido)."""
    if lista is None or not hasattr(lista, "fundir") or not isinstance(msg, dict):
        return 0
    if msg.get("tipo") != TIPO_AVALIACOES or not isinstance(msg.get("itens"), list):
        return 0
    return int(lista.fundir(msg["itens"]) or 0)


def caminho(pasta: Path) -> Path:
    return Path(pasta) / ARQUIVO


def ler(pasta: Path) -> Optional[dict]:
    try:
        dados = json.loads(caminho(pasta).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not dados.get("url") or not dados.get("token"):
        return None
    return dados


def _url_ws(base: str) -> str:
    base = base.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    return base + "/api/ponte"


def parear(pasta: Path, base: str, codigo: str, timeout: float = 15.0) -> Tuple[bool, str]:
    """Troca o código de 6 dígitos pelo token da VPS e grava a ponte."""
    base = base.rstrip("/")
    pedido = urllib.request.Request(
        base + "/api/ponte/parear",
        data=json.dumps({"codigo": str(codigo).strip()}).encode("utf-8"),
        headers={"content-type": "application/json", "user-agent": AGENTE},
        method="POST")
    try:
        with urllib.request.urlopen(pedido, timeout=timeout) as r:
            resposta = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return False, ("código errado ou expirado — peça outro na VPS"
                       if exc.code == 401 else f"a VPS respondeu {exc.code}")
    except Exception as exc:
        return False, f"não consegui falar com a VPS ({type(exc).__name__}: {exc})"
    token = str(resposta.get("token") or "")
    if not token:
        return False, "a VPS não devolveu o token"
    destino = caminho(pasta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps({"url": _url_ws(base), "token": token}),
                       encoding="utf-8")
    return True, f"ponte configurada para {base} (token {token[:4]}…)"


class Ponte:
    """A thread que mantém a ligação e atende os pedidos reencaminhados."""

    def __init__(self, pasta: Path, porta_local: int = 8765,
                 emitir: Optional[Emissor] = None,
                 memoria: Optional[Callable[[], Any]] = None,
                 abandonar: Optional[Callable[[str], Any]] = None,
                 saude: Optional[Callable[[], Optional[dict]]] = None) -> None:
        self.pasta = Path(pasta)
        self.porta = porta_local
        self._emitir = emitir or (lambda texto, nivel: None)
        # Larga o turno de uma pergunta que a VPS já respondeu (TIPO_ABANDONAR).
        self._abandonar = abandonar or (lambda texto: "")
        # Quedas de ligações que estiveram de pé (hora de relógio de cada
        # uma), para as "quedas na última hora" do registo e de /api/ponte.
        self._quedas: List[float] = []
        self._ligada_em = 0.0
        self._ultima_queda: Optional[dict] = None
        # Uma FUNÇÃO que devolve a MemoriaPermanente (ou None), não a memória:
        # a ponte nasce com o servidor e o assistente pode subir depois.
        self._obter_memoria = memoria or (lambda: None)
        # O resumo da saúde para a vigia da VPS (ver TIPO_SAUDE); None = não manda.
        self._obter_saude = saude
        self._despedido = False
        self._parar = threading.Event()
        self._envio = threading.Lock()
        self.ligada = False
        self._thread: Optional[threading.Thread] = None

    # ---------------------------------------------------------------- vida
    def iniciar(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._laco, name="ponte-vps",
                                        daemon=True)
        self._thread.start()

    def parar(self) -> None:
        self._parar.set()

    def _laco(self) -> None:
        espera = ESPERA_MIN_S
        while not self._parar.is_set():
            cfg = ler(self.pasta)
            if cfg is None:
                self._parar.wait(ESPREITAR_S)
                continue
            self._chegou_a_ligar = False
            try:
                self._ligar(cfg)
                espera = ESPERA_MIN_S          # caiu depois de ligada: volta já
            except Exception as exc:
                # Visto a 10/10: a queda de uma ligação que ESTEVE de pé chega
                # aqui como exceção (1006/1011), e a espera seguia a dobrar —
                # depois de umas quedas, o PC ficava 60 s fora a cada uma.
                # Quem chegou a ligar volta já; só as falhas seguidas esperam.
                if self._chegou_a_ligar:
                    espera = ESPERA_MIN_S
                    self._parar.wait(espera)
                    continue
                # Também as tentativas que nem chegam a ligar — mas só quando
                # o motivo muda, para uma VPS em baixo não encher o registo.
                motivo = f"{type(exc).__name__}: {str(exc)[:80]}"
                if motivo != getattr(self, "_ultimo_motivo", None):
                    self._emitir(f"ponte com a VPS: falhou ({motivo})", "aviso")
                    self._ultimo_motivo = motivo
                self.ligada = False
            self._parar.wait(espera)
            espera = min(ESPERA_MAX_S, espera * 2)

    _ultimo_ip: Optional[str] = None
    _chegou_a_ligar = False

    def _ligar(self, cfg: dict) -> None:
        """Liga pelo nome; se o DNS do PC falhar, pelo último IP que serviu.

        Visto a 10/10: "getaddrinfo failed" a meio do dia, com a VPS de pé e a
        internet a voltar segundos depois. O certificado continua a ser
        verificado contra o NOME (server_hostname), por isso o IP guardado não
        abre porta a outro servidor qualquer."""
        try:
            self._uma_ligacao(cfg)
        except socket.gaierror:
            if not self._ultimo_ip:
                raise
            self._uma_ligacao(cfg, ip=self._ultimo_ip)

    def _uma_ligacao(self, cfg: dict, ip: Optional[str] = None) -> None:
        from websockets.sync.client import connect

        extra: dict = {}
        if ip:
            alvo = urllib.parse.urlsplit(cfg["url"])
            porta = alvo.port or (443 if alvo.scheme == "wss" else 80)
            extra = {"sock": socket.create_connection((ip, porta), timeout=TEMPO_ABRIR_S),
                     "server_hostname": alvo.hostname}
        # Tempos largos de propósito (10/10): na internet deste PC abrir uma
        # ligação TCP chegou a levar 13–18 s, e com 15 s de prazo metade das
        # tentativas morria; e um ping a 20 s caía (1011) num soluço da rede.
        with connect(cfg["url"], additional_headers={
                "x-jarvis-token": cfg["token"], "user-agent": AGENTE},
                open_timeout=TEMPO_ABRIR_S, ping_interval=PING_S,
                ping_timeout=PING_PRAZO_S, max_size=2 ** 20, **extra) as ws:
            self._chegou_a_ligar = True
            try:
                self._ultimo_ip = ws.socket.getpeername()[0]
            except (OSError, AttributeError, IndexError):
                pass
            self.ligada = True
            self._ws = ws
            self._ligada_em = time.monotonic()
            self._emitir("ponte com a VPS ligada: a Siri chega a este PC", "info")
            desligar_memoria = self._ligar_memoria(ws)
            self._enviar_contatos(ws)
            self._iniciar_relatorio(ws)
            causa = ""
            desligar_avaliacoes = self._ligar_avaliacoes(ws)
            try:
                for bruto in ws:
                    if self._parar.is_set():
                        return
                    try:
                        msg = json.loads(bruto)
                    except ValueError:
                        continue
                    self._receber(ws, msg)
            except Exception as exc:
                # A exceção de baixo (ConnectionResetError = alguém a meio
                # respondeu RST; EOFError = fecharam o TCP sem quadro de
                # fecho) diz QUEM cortou; o 1006 sozinho não distingue.
                causa = type(exc.__cause__ or exc).__name__
                raise
            finally:
                desligar_memoria()
                desligar_avaliacoes()
                self.ligada = False
                self._ws = None
                # O PORQUÊ da queda (10/10: caía a cada 1–2 min e o registo só
                # dizia "desligada"): o código de fecho do WebSocket separa a
                # VPS a reiniciar (1001/1006), o porteiro a recusar (1008) e
                # os pings sem resposta (1011).
                codigo = getattr(ws, "close_code", None)
                motivo = (getattr(ws, "close_reason", "") or "")[:60]
                if not self._parar.is_set():
                    self._emitir(self._registar_queda(ws, codigo, motivo, causa),
                                 "aviso")

    _ws = None

    def _registar_queda(self, ws, codigo, motivo: str, causa: str) -> str:
        """Conta a queda e devolve a linha do registo.

        A duração e a latência do último ping estão lá para se ver o padrão
        sem ferramentas (11/11: foi a duração, sempre múltipla de 25 s, que
        apontou para o intervalo do ping); as quedas por hora são a medida
        para conferir ao vivo se uma correção resultou.
        """
        durou = max(0.0, time.monotonic() - self._ligada_em)
        try:
            latencia = float(getattr(ws, "latency", 0.0) or 0.0)
        except (TypeError, ValueError):
            latencia = 0.0
        self._quedas.append(time.time())
        quedas = self.quedas_na_ultima_hora()
        self._ultima_queda = {"codigo": codigo, "causa": causa, "motivo": motivo,
                              "durou_s": round(durou, 1),
                              "latencia_s": round(latencia, 3), "em": time.time()}
        partes = [f"código {codigo}"]
        if motivo:
            partes.append(motivo)
        if causa:
            partes.append(causa)
        partes.append(f"durou {durou:.0f} s")
        if latencia:
            partes.append(f"ping {latencia * 1000:.0f} ms")
        return ("ponte com a VPS desligada (" + ", ".join(partes) + f"; {quedas} "
                f"queda{'s' if quedas != 1 else ''} na última hora)")

    def quedas_na_ultima_hora(self) -> int:
        agora = time.time()
        self._quedas[:] = [t for t in self._quedas if agora - t < 3600.0]
        return len(self._quedas)

    def estado(self) -> dict:
        """O estado da ponte para /api/ponte: ligada, há quanto tempo, e as
        quedas da última hora (a medida da estabilidade)."""
        estado: dict = {"ligada": self.ligada,
                        "quedas_1h": self.quedas_na_ultima_hora(),
                        "ping_s": PING_S}
        if self.ligada:
            estado["ligada_ha_s"] = round(time.monotonic() - self._ligada_em)
        if self._ultima_queda:
            estado["ultima_queda"] = dict(self._ultima_queda)
        return estado

    def avisar_no_whatsapp(self, texto: str) -> bool:
        """Pede à VPS que mande `texto` ao WhatsApp do dono.

        O caso é o lembrete que toca no PC: fala-se na sala, mas o dono pode
        estar longe. Só a VPS chega à Evolution (rede interna do Easypanel),
        por isso vai pela ponte. False se a ponte está em baixo.
        """
        ws = self._ws
        if ws is None or not texto:
            return False
        try:
            with self._envio:
                ws.send(json.dumps({"tipo": TIPO_WHATSAPP, "texto": str(texto)[:1000]}))
            return True
        except Exception:
            return False

    # ------------------------------------------------- saúde para a vigia
    def _iniciar_relatorio(self, ws) -> None:
        # Ligação nova = o PC está de pé (acordou, ou o JARVIS reiniciou):
        # uma despedida antiga já não vale.
        self._despedido = False
        if self._obter_saude is None:
            return
        threading.Thread(target=self._relatar, args=(ws,), name="ponte-saude",
                         daemon=True).start()

    def _relatar(self, ws) -> None:
        """Um resumo já ao ligar e depois a cada RELATORIO_S, enquanto ESTA
        ligação for a de pé. Numa thread: medir o Ollama pode levar segundos,
        e a leitura da ligação não pode esperar por isso."""
        while self._ws is ws and not self._parar.is_set():
            self.enviar_saude(ws)
            self._parar.wait(RELATORIO_S)

    def enviar_saude(self, ws=None) -> bool:
        ws = ws or self._ws
        if ws is None or self._obter_saude is None or self._despedido:
            return False
        try:
            dados = self._obter_saude()
        except Exception:
            return False
        if not isinstance(dados, dict):
            return False
        try:
            with self._envio:
                ws.send(json.dumps({**dados, "tipo": TIPO_SAUDE}, ensure_ascii=False))
            return True
        except Exception:
            return False

    def despedir(self, motivo: str = "desligar") -> bool:
        """Diz à VPS que este PC vai desligar A BEM, para a vigia não o tomar
        por avaria (ver core/vigia.py, `_passo_ponte`). Daí em diante, até
        `retomar` ou uma ligação nova, não vão relatórios: um que saísse
        depois apagaria a despedida.

        O cadeado com prazo: quem chama pode ser o Windows a encerrar, e um
        envio encravado noutra thread não pode prender o encerramento."""
        self._despedido = True
        ws = self._ws
        if ws is None or not self._envio.acquire(timeout=1.5):
            return False
        try:
            ws.send(json.dumps({"tipo": TIPO_DESLIGAR, "motivo": str(motivo)[:20]}))
            return True
        except Exception:
            return False
        finally:
            self._envio.release()

    def retomar(self) -> None:
        """O encerramento foi cancelado, ou o PC acordou com a ligação de pé:
        voltam os relatórios, e o primeiro desfaz a despedida na VPS."""
        self._despedido = False
        self.enviar_saude()

    def _receber(self, ws, msg) -> None:
        """Separa as mensagens: com "tipo" são avisos (memória, ou algo que
        uma VPS mais nova mande e este PC não conhece — ignorado); sem
        "tipo" são pedidos da Siri, como sempre."""
        if not isinstance(msg, dict):
            return
        if "tipo" in msg:
            if msg.get("tipo") == TIPO_MEMORIA:
                self._memoria_recebida(msg)
            elif msg.get("tipo") == TIPO_ABANDONAR:
                # Noutra thread: abandonar pega travas do turno de voz, e
                # quem lê a ligação não pode ficar à espera delas.
                threading.Thread(target=self._largar, name="ponte-abandonar",
                                 args=(str(msg.get("texto") or "")[:2000],),
                                 daemon=True).start()
            elif msg.get("tipo") == TIPO_AVALIACOES:
                self._avaliacoes_recebidas(msg)
            return
        # Cada pedido na sua thread: um turno longo não pode
        # calar a ligação (os pings e os outros pedidos).
        threading.Thread(target=self._atender, args=(ws, msg),
                         name="ponte-pedido", daemon=True).start()

    def _largar(self, texto: str) -> None:
        if not texto.strip():
            return
        try:
            onde = self._abandonar(texto)
        except Exception as exc:
            self._emitir(f"ponte: não consegui largar o turno ({type(exc).__name__})",
                         "aviso")
            return
        if onde:
            self._emitir("ponte: a VPS respondeu primeiro; larguei o turno "
                         f"({onde})", "info")

    def _enviar_contatos(self, ws) -> None:
        try:
            dados = json.loads((self.pasta / "contatos.json").read_text(encoding="utf-8"))
            itens = [{"nome": str(c["nome"])[:80], "numero": str(c["numero"])[:20],
                      "apelidos": [str(a)[:40] for a in c.get("apelidos") or []][:10]}
                     for c in dados.get("contatos", [])[:MAX_CONTATOS]
                     if isinstance(c, dict) and c.get("nome") and c.get("numero")]
        except (OSError, ValueError, TypeError, KeyError):
            return
        try:
            with self._envio:
                ws.send(json.dumps({"tipo": TIPO_CONTATOS, "v": 1, "itens": itens},
                                   ensure_ascii=False))
        except Exception:
            pass

    # ------------------------------------------------------------ memória
    def _memoria(self) -> Any:
        try:
            memoria = self._obter_memoria()
        except Exception:
            return None
        return memoria if hasattr(memoria, "aplicar_sync") else None

    def _ligar_memoria(self, ws) -> Callable[[], None]:
        """Ao ligar: passa a avisar a VPS de cada mudança e manda o estado.

        O observador entra ANTES de exportar: um fato lembrado entre os dois
        passos iria na mudança, em vez de se perder até à próxima ligação.
        Devolve a função que desliga o observador (quando a ligação cai).
        """
        memoria = self._memoria()
        if memoria is None:
            return lambda: None

        def ao_mudar(itens: List[dict]) -> None:
            # Noutra thread: quem lembra é o turno de voz, que não pode
            # ficar à espera da internet.
            threading.Thread(target=self._enviar_memoria,
                             args=(ws, "mudanca", itens),
                             name="ponte-memoria", daemon=True).start()

        cancelar = memoria.observar(ao_mudar)
        try:
            self._enviar_memoria(ws, "estado", memoria.exportar_sync())
        except Exception:
            pass
        return cancelar

    def _enviar_memoria(self, ws, acao: str, itens: List[dict]) -> None:
        for msg in mensagens_memoria(acao, itens):
            with self._envio:
                try:
                    ws.send(json.dumps(msg))
                except Exception:
                    return

    def _memoria_recebida(self, msg: dict) -> None:
        try:
            n = aplicar_mensagem_memoria(self._memoria(), msg)
        except Exception as exc:
            self._emitir(f"memória vinda da VPS recusada: {type(exc).__name__}",
                         "aviso")
            return
        if n:
            self._emitir(f"memória: {n} alteraç{'ões' if n != 1 else 'ão'} "
                         f"vinda{'s' if n != 1 else ''} da VPS", "info")

    # ------------------------------------------------- testes e trabalhos
    # Quem dá a lista (core/avaliacoes.loja): o app liga-a depois de criar a
    # ponte, como a memória. Sem ela, a ponte não manda nem recebe nada.
    obter_avaliacoes: Optional[Callable[[], Any]] = None

    def _avaliacoes(self) -> Any:
        try:
            lista = self.obter_avaliacoes() if self.obter_avaliacoes else None
        except Exception:
            return None
        return lista if hasattr(lista, "fundir") else None

    def _ligar_avaliacoes(self, ws) -> Callable[[], None]:
        """Ao ligar: observa a lista (cada mudança daqui segue inteira) e
        manda já o estado — os itens anotados com a ponte em baixo vão aqui."""
        lista = self._avaliacoes()
        if lista is None:
            return lambda: None

        def ao_mudar(itens: List[dict]) -> None:
            threading.Thread(target=self._enviar_avaliacoes, args=(ws, itens),
                             name="ponte-avaliacoes", daemon=True).start()

        cancelar = lista.observar(ao_mudar)
        try:
            itens = lista.exportar_sync()
            if itens:                   # lista vazia: não há o que fundir lá
                self._enviar_avaliacoes(ws, itens)
        except Exception:
            pass
        return cancelar

    def _enviar_avaliacoes(self, ws, itens: List[dict]) -> None:
        with self._envio:
            try:
                ws.send(json.dumps(mensagem_avaliacoes(itens), ensure_ascii=False))
            except Exception:
                pass

    def _avaliacoes_recebidas(self, msg: dict) -> None:
        try:
            n = aplicar_mensagem_avaliacoes(self._avaliacoes(), msg)
        except Exception as exc:
            self._emitir(f"testes e trabalhos vindos da VPS recusados: {type(exc).__name__}",
                         "aviso")
            return
        if n:
            self._emitir(f"testes e trabalhos: {n} vindo{'s' if n != 1 else ''} da VPS", "info")

    # ------------------------------------------------------------ pedidos
    ROTAS = {"falar": "/api/falar", "casa": "/api/casa"}

    def _atender(self, ws, msg: dict) -> None:
        rota = self.ROTAS.get(str(msg.get("rota")))
        corpo = msg.get("corpo") or {}
        if rota is None:
            resposta = {"ok": False, "erro": "rota desconhecida"}
        else:
            if rota == "/api/falar":
                self._emitir(f"Siri (pela VPS): \"{str(corpo.get('texto', ''))[:50]}\"", "info")
            resposta = self.pedir_local(rota, corpo,
                                        float(corpo.get("limite_s") or 20) + 10)
        with self._envio:
            try:
                ws.send(json.dumps({"id": msg.get("id"), "corpo": resposta}))
            except Exception:
                pass

    def pedir_local(self, rota: str, corpo: dict, timeout: float) -> dict:
        """O mesmo pedido que o celular faria na rede de casa, ao próprio PC.

        Pelo localhost não há token a pedir, e TUDO o resto é igual: o
        portão de segurança, a resposta atrasada ("e então"), o registo.
        """
        pedido = urllib.request.Request(
            f"http://127.0.0.1:{self.porta}{rota}",
            data=json.dumps(corpo).encode("utf-8"),
            headers={"content-type": "application/json", "user-agent": AGENTE},
            method="POST")
        try:
            with urllib.request.urlopen(pedido, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode("utf-8"))
            except Exception:
                return {"ok": False, "erro": f"o PC respondeu {exc.code}"}
        except Exception as exc:
            return {"ok": False, "erro": f"o PC falhou: {type(exc).__name__}"}
