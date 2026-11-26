"""Adapter do Ollama. É o ÚNICO ponto do sistema que fala com a GPU.

Streaming é obrigatório aqui, não um detalhe de conforto: sem ele, o TTS só
começaria depois da resposta inteira pronta, e a latência percebida saltaria
de ~1,5 s para ~4 s.

MODELOS QUE PENSAM EM VOZ ALTA
O DeepSeek-R1 e parentes emitem o raciocínio em `<think>...</think>` dentro do
próprio texto, e versões recentes do Ollama o devolvem num campo separado
(`message.thinking`). As duas formas convivem no parque de modelos, então
tratamos as duas — e o que sai daqui é sempre RESPOSTA, nunca raciocínio.
Quem quiser ver o raciocínio liga `debug_pensamento` e lê em `.pensamento`.

MODELO QUE NÃO EXISTE NA MÁQUINA
Trocar o modelo no config e esquecer o `ollama pull` deixava o assistente mudo
com um erro de HTTP no log. Agora a troca é verificada na construção e cai
para o `modelo_reserva` com aviso — um assistente de voz que emudece é o pior
resultado possível.

MODELO QUE O HOST REMOTO RECUSA (Ollama Cloud)
A lista de modelos NÃO prova que se pode usá-los. O ollama.com devolve em
/api/tags o catálogo inteiro, mas o plano da conta só inclui parte dele — visto
a 08/10: `deepseek-v4.1-flash` constava da lista, `_escolher_modelo` deu-o como
disponível, e TODAS as perguntas falharam com "ResponseError: this model is not
included in your…", que a Siri leu cru e cortado. Nada no arranque avisou.
Por isso, num host que não é desta máquina nem da rede local, a construção faz
UM pedido mínimo (1 token) ao modelo escolhido; recusa por plano ou por chave
(401/403) marca o LLM como indisponível com um aviso em português e cai para a
reserva, se ela responder. Só no arranque: o caminho de cada pergunta não paga
nada a mais. Se a recusa vier mesmo assim a meio da conversa, ela sobe como
`LLMRecusado` com o mesmo aviso, e quem fala com a pessoa usa `frase_de_erro`.
Limite de uso (429) e erros do servidor (5xx) NÃO são recusa, mesmo que o
texto fale em "upgrade"; e um pedido que passa desfaz uma recusa já marcada.
"""
from __future__ import annotations

import ipaddress
import os
import re
from typing import Iterator, List, Optional
from urllib.parse import urlsplit

import httpx
import ollama

from core.config import LLMCfg
from core.pensamento import FiltroPensamento, limpar


# Famílias que emitem raciocínio. A checagem é por SUBSTRING do nome porque as
# tags variam muito ("deepseek-r1:7b", "deepseek-r1:8b-llama-distill-q4_K_M").
FAMILIAS_QUE_RACIOCINAM = ("deepseek-r1", "qwq", "marco-o1", "r1-distill")


def _raciocina(modelo: str) -> bool:
    baixo = (modelo or "").lower()
    return any(f in baixo for f in FAMILIAS_QUE_RACIOCINAM)


def _tem(instalados: List[str], alvo: str) -> bool:
    """O Ollama aceita 'llama3' para 'llama3:latest'; a comparação segue isso."""
    alvo = (alvo or "").strip().lower()
    if not alvo:
        return False
    for nome in instalados:
        n = nome.lower()
        if n == alvo or n == f"{alvo}:latest" or n.split(":")[0] == alvo:
            return True
    return False


class LLMRecusado(RuntimeError):
    """O host recusou o modelo (plano) ou a chave. A mensagem já é o aviso em
    português — é ela que chega ao painel, ao log e, via `frase_de_erro`, à Siri."""


# O texto do Ollama Cloud não é contrato (e chegou cortado à Siri); o status
# é. Os padrões cobrem o que se viu e o que é provável ver em proxies à frente
# de um Ollama — e só contam quando o status é de acesso (401/403) ou não há
# status (-1). O limite de uso chega como 429 com "upgrade for higher limits"
# no texto: lido sem o status, virava "troque OLLAMA_MODEL" e trocava o modelo
# para sempre por um aperto que passa sozinho em minutos.
_SINAIS_CHAVE = re.compile(r"unauthori[sz]ed|api[ _-]?key|invalid token|"
                           r"missing token|authentication", re.IGNORECASE)
_SINAIS_PLANO = re.compile(r"not included|subscription|upgrade|your plan|"
                           r"forbidden|not allowed", re.IGNORECASE)
_STATUS_DE_ACESSO = (-1, 401, 403)
LIMITE_DE_USO = ("atingi o limite de uso do Ollama Cloud — tente daqui a "
                 "pouco")
# 402 (11/11): "Add usage credits or subscribe". O uso gratuito da conta
# acabou: não passa sozinho em minutos como o 429, nem se resolve trocando de
# modelo. Antes caía no erro genérico e o JARVIS da VPS ficava calado.
SEM_CREDITOS = ("acabaram os créditos do Ollama Cloud — adicione créditos em "
                "ollama.com ou use um Ollama local")

# Nomes que só resolvem dentro de casa (ou do Docker/Tailscale): o mesmo que
# um IP privado, não um serviço na internet.
_SUFIXOS_PRIVADOS = (".local", ".lan", ".internal", ".home.arpa", ".ts.net")
_CREDENCIAIS = re.compile(r"(?<=//)[^/@\s]+@")


def _sem_credenciais(texto: str) -> str:
    """`http://user:pass@host` → `http://***@host`: o aviso vai ao painel e ao
    log, e a senha de um proxy não tem nada que fazer lá."""
    return _CREDENCIAIS.sub("***@", texto or "")


def _host_remoto(host: str) -> bool:
    """Fora desta máquina E fora da rede local (ex.: ollama.com).

    Só esses pedem a verificação no arranque. Loopback, nomes sem ponto (o
    serviço `jarvis_ollama` do Docker), nomes privados (`.local`, `.lan`,
    `.internal` — `host.docker.internal` incluído —, `.home.arpa`, `.ts.net`
    do Tailscale) e IPs privados/Tailscale (100.64/10 não é "global") ficam de
    fora: não exigem chave nem plano, e sondar um Ollama de CPU frio custaria
    a carga inteira do modelo.
    """
    bruto = (host or "").strip()
    if not bruto:
        return False
    if "://" not in bruto:
        bruto = "http://" + bruto
    try:
        nome = (urlsplit(bruto).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if not nome or nome == "localhost":
        return False
    if any(nome.endswith(s) or nome == s[1:] for s in _SUFIXOS_PRIVADOS):
        return False
    try:
        return ipaddress.ip_address(nome).is_global
    except ValueError:
        return "." in nome


def recusa_de_acesso(exc: BaseException, modelo: str) -> str:
    """O aviso em português se `exc` é recusa de chave/plano; '' se não é.

    Erro de outro tipo (rede, 404, 429, 500) devolve '' de propósito: quem
    chama trata-o como antes, à vista, sem o disfarçar de problema de plano.
    O texto só é lido com status de acesso (401/403) ou sem status: um 429
    ("upgrade for higher limits") ou um 500 que fale em "upgrade" não são
    recusa — passam, e marcá-los prenderia o LLM em "recusado".
    """
    if isinstance(exc, LLMRecusado):
        return str(exc)
    if not isinstance(exc, ollama.ResponseError):
        return ""
    status = getattr(exc, "status_code", -1)
    if status == 402:
        return SEM_CREDITOS
    if status not in _STATUS_DE_ACESSO:
        return ""
    texto = str(getattr(exc, "error", "") or exc)
    if status == 401 or _SINAIS_CHAVE.search(texto):
        falta = not (os.environ.get("OLLAMA_API_KEY") or "").strip()
        return ("chave OLLAMA_API_KEY " + ("em falta" if falta else "inválida")
                + " — confira a chave da conta do Ollama Cloud")
    if status == 403 or _SINAIS_PLANO.search(texto):
        return (f"o modelo {modelo} não está incluído no seu plano do Ollama "
                f"Cloud — troque OLLAMA_MODEL")
    return ""


def frase_de_erro(texto: str) -> str:
    """A frase curta para quem OUVE (Siri), se o erro do turno é de acesso.

    Recebe o texto do evento de erro ("LLMRecusado: …", ou um ResponseError
    cru que tenha escapado por outro caminho). '' = não é deste tipo; aí o
    chamador segue com o tratamento genérico.
    """
    texto = texto or ""
    m = re.search(r"LLMRecusado:\s*(.+)", texto, re.DOTALL)
    s = re.search(r"status code: (\d{3})\b", texto)
    status = int(s.group(1)) if s else -1
    if m:
        aviso = m.group(1).strip()
    elif "ResponseError" in texto and status == 402:
        aviso = SEM_CREDITOS
    elif "ResponseError" in texto and status == 429:
        # Limite de uso: passa sozinho, nada a trocar — e não é recusa.
        aviso = LIMITE_DE_USO
    elif "ResponseError" in texto and status in _STATUS_DE_ACESSO and (
            status != -1 or _SINAIS_PLANO.search(texto)
            or _SINAIS_CHAVE.search(texto)):
        chave = status == 401 or _SINAIS_CHAVE.search(texto)
        aviso = ("chave OLLAMA_API_KEY inválida ou em falta" if chave
                 else "o modelo configurado não está incluído no seu plano do "
                      "Ollama Cloud — troque OLLAMA_MODEL")
    else:
        return ""
    # "x — troque y" é para ler; para ouvir, duas frases: "x. Troque y."
    partes = [p.strip().rstrip(".") for p in aviso.split(" — ") if p.strip()]
    corpo = ". ".join([partes[0]] + [p[:1].upper() + p[1:] for p in partes[1:]])
    return f"Não consigo responder agora: {corpo}."


# O Ollama em baixo, a arrancar, sem o modelo ou fora do prazo (11/11: a VPS
# passou a ter um Ollama local, `jarvis_ollama`, que pode estar a reiniciar
# ou sem o modelo puxado). Antes, quem OUVIA recebia o erro cru em inglês:
# "tive um problema a responder: ConnectError: [Errno 111] Connection
# refused". O cru continua no registo; a frase é para a Siri ler.
_SINAIS_INDISPONIVEL = re.compile(
    r"ConnectError|ConnectTimeout|ConnectionError|ConnectionRefused|"
    r"ConnectionReset|ReadTimeout|ReadError|TimeoutException|TimeoutError|"
    r"RemoteProtocolError|Failed to connect|status code: (?:404|5\d\d)\b|"
    r"model\b.{0,60}\bnot found", re.IGNORECASE)
INDISPONIVEL = ("Não consigo responder agora: o modelo de linguagem não está a "
                "responder. Tente de novo daqui a pouco.")


def frase_de_indisponivel(texto: str) -> str:
    """A frase para quem OUVE quando o LLM está fora (ligação, prazo, 5xx,
    modelo em falta); '' se o erro não é desse tipo.

    Separada de `frase_de_erro` de propósito: aquela é a recusa de chave ou
    plano (há algo a fazer na conta); esta passa sozinha ou pede um olhar ao
    serviço do Ollama. Um erro de programação (KeyError…) não casa com
    nenhuma das duas e segue à vista, como antes.
    """
    return INDISPONIVEL if _SINAIS_INDISPONIVEL.search(texto or "") else ""


def _ler_chamada(c) -> dict:
    """Uma tool_call do Ollama em {"nome", "argumentos"}."""
    funcao = c.get("function", {}) or {}
    argumentos = funcao.get("arguments") or {}
    if isinstance(argumentos, str):
        import json
        try:
            argumentos = json.loads(argumentos)
        except Exception:
            argumentos = {"consulta": argumentos, "alvo": argumentos}
    return {"nome": funcao.get("name", ""), "argumentos": argumentos}


def _medidas(part) -> dict:
    """O que o Ollama mede no último pedaço: tokens lidos (os NOVOS — o resto
    veio da cache de prefixo) e gerados, e quanto tempo levou cada parte."""
    def n(chave):
        try:
            return part.get(chave) or 0
        except Exception:
            return 0
    return {"lidos": int(n("prompt_eval_count")),
            "ler_s": round(n("prompt_eval_duration") / 1e9, 2),
            "gerados": int(n("eval_count")),
            "gerar_s": round(n("eval_duration") / 1e9, 2),
            "carregar_s": round(n("load_duration") / 1e9, 2)}


class OllamaLLM:
    def __init__(self, cfg: LLMCfg, verificar: bool = True):
        self.cfg = cfg
        # Ligar é rápido ou não é: 5 s para conectar. Ler tem o prazo do config.
        self.client = ollama.Client(
            host=cfg.host,
            timeout=httpx.Timeout(cfg.timeout_s, connect=5.0))
        self.model = cfg.model
        self.pensamento = ""      # raciocínio do último turno, para depuração
        self.aviso = ""           # por que o modelo em uso não é o do config
        self.disponivel = True
        # Recusa de plano/chave: separada de `disponivel` porque "Ollama
        # offline" também o desliga, e esse pode subir depois sozinho.
        self.recusado = False
        self._sondado = False     # o host remoto já respondeu a um pedido real
        if verificar:
            self._escolher_modelo()

    # ------------------------------------------------------------ modelo
    def modelos(self) -> List[str]:
        """Modelos baixados nesta máquina. Lista vazia = Ollama fora do ar."""
        try:
            bruto = self.client.list()
        except Exception:
            return []
        nomes = []
        for m in (bruto.get("models") or []):
            nome = m.get("model") or m.get("name") or ""
            if nome:
                nomes.append(nome)
        return nomes

    def _escolher_modelo(self) -> None:
        """Confirma que o modelo do config existe — e, num host remoto, que o
        host o ACEITA (ver o cabeçalho); senão, cai para a reserva."""
        instalados = self.modelos()
        if not instalados:
            # Ollama offline. Não é fatal na construção: ele pode subir depois,
            # e derrubar o assistente inteiro por isso seria pior.
            self.disponivel = False
            self.aviso = (f"Ollama não respondeu em "
                          f"{_sem_credenciais(self.cfg.host)}. "
                          f"Inicie o serviço e recarregue.")
            return

        if not _tem(instalados, self.cfg.model):
            reserva = (self.cfg.modelo_reserva or "").strip()
            if not (reserva and _tem(instalados, reserva)):
                self.disponivel = False
                self.aviso = (f"'{self.cfg.model}' não está baixado e não há "
                              f"reserva disponível. Rode: ollama pull {self.cfg.model}")
                return
            self.model = reserva
            self.aviso = (f"'{self.cfg.model}' não está baixado; usando "
                          f"'{reserva}'. Rode: ollama pull {self.cfg.model}")

        if _host_remoto(self.cfg.host):
            self._verificar_acesso(instalados)

    # Prazo de LEITURA só da sonda. O `timeout_s` do config (90 s) é para
    # respostas longas; 1 token num host remoto que está bem sai em segundos,
    # e esperar 90 s por um que não está atrasaria a abertura da porta.
    SONDA_TIMEOUT_S = 15.0

    def _cliente_sonda(self):
        prazo = min(self.SONDA_TIMEOUT_S, float(self.cfg.timeout_s or self.SONDA_TIMEOUT_S))
        return ollama.Client(host=self.cfg.host,
                             timeout=httpx.Timeout(prazo, connect=5.0))

    def _sondar(self, modelo: str) -> str:
        """Um pedido de 1 token. '' = respondeu; senão, o aviso da recusa.

        Falha que NÃO é recusa (rede, 500, prazo) não desliga nada — pode ser
        passageira — mas também não passa calada: vira aviso, que o
        aquecimento põe no log e o /api/llm mostra.
        """
        try:
            self._cliente_sonda().chat(
                model=modelo,
                messages=[{"role": "user", "content": "ok"}],
                think=False,
                keep_alive=self.cfg.keep_alive,
                options={"num_ctx": self.cfg.num_ctx, "num_predict": 1},
            )
            self._sondado = True
            return ""
        except Exception as exc:
            recusa = recusa_de_acesso(exc, modelo)
            if not recusa:
                falha = _sem_credenciais(
                    f"não consegui confirmar '{modelo}' em {self.cfg.host}: "
                    f"{type(exc).__name__}: {str(exc)[:160]}")
                self.aviso = f"{self.aviso}; {falha}" if self.aviso else falha
            return recusa

    def _verificar_acesso(self, instalados: List[str]) -> None:
        """Host remoto: a lista não prova acesso; um pedido real prova."""
        recusa = self._sondar(self.model)
        if not recusa:
            return
        reserva = (self.cfg.modelo_reserva or "").strip()
        if (reserva and reserva != self.model and _tem(instalados, reserva)
                and not self._sondar(reserva)):
            self.aviso = f"{recusa}; usando a reserva '{reserva}'"
            self.model = reserva
            return
        self._marcar_recusa(recusa)

    def _marcar_recusa(self, aviso: str) -> None:
        self.disponivel = False
        self.recusado = True
        self.aviso = aviso

    def _marcar_sucesso(self) -> None:
        """Um pedido passou: a recusa vista antes já não vale (o plano mudou,
        a chave foi corrigida). Sem isto, /api/saude e a saúde do painel
        diriam "recusado" até reiniciar, com o LLM a responder."""
        if getattr(self, "recusado", False):
            self.recusado = False
            self.disponivel = True
            self.aviso = ""
        elif getattr(self, "disponivel", True) is False:
            # "Ollama não respondeu" visto no arranque (09/10: o JARVIS subiu
            # antes do Ollama) e o pedido agora passou: o serviço subiu. Sem
            # isto o painel e a saúde diziam "indisponível" até reiniciar.
            self.disponivel = True
            self.aviso = ""

    def reconfirmar_recusa(self) -> bool:
        """Com o modelo recusado, um pedido de 1 token para ver se já passou.

        A recusa só se desfaz com um pedido que passe (ver _marcar_sucesso).
        Visto a 11/11 (402, sem créditos): sem ninguém a falar com o JARVIS,
        a VPS continuaria "recusada" depois de o Tiago carregar a conta — e a
        vigia (core/vigia.py) nunca diria "resolvido". Quem chama decide de
        quanto em quanto tempo; um pedido recusado não gasta créditos, e o
        primeiro que passa desfaz a recusa (daí em diante isto não pede nada).
        True = não há recusa (ou deixou de haver)."""
        if not getattr(self, "recusado", False):
            return True
        try:
            self._cliente_sonda().chat(
                model=self.model,
                messages=[{"role": "user", "content": "ok"}],
                think=False,
                keep_alive=self.cfg.keep_alive,
                options={"num_ctx": self.cfg.num_ctx, "num_predict": 1},
            )
        except Exception as exc:
            recusa = recusa_de_acesso(exc, self.model)
            if recusa:
                self.aviso = recusa       # a recusa pode ter mudado (402 → 403)
            return False
        self._marcar_sucesso()
        return True

    def _traduzir(self, exc: BaseException) -> None:
        """Recusa de plano/chave a meio da conversa sobe como `LLMRecusado`;
        qualquer outro erro sobe intacto (quem chama o mostra como antes).
        Só num host remoto: plano e chave são coisa dele; num Ollama desta
        máquina ou da rede local, um 403 qualquer (de um proxy) sobe intacto."""
        if not _host_remoto(self.cfg.host):
            return
        recusa = recusa_de_acesso(exc, self.model)
        if recusa and not isinstance(exc, LLMRecusado):
            self._marcar_recusa(recusa)
            raise LLMRecusado(recusa) from exc

    @property
    def raciocina(self) -> bool:
        """Modelos de raciocínio precisam do filtro de <think> no streaming."""
        return _raciocina(self.model)

    def stream(self, messages: List[dict], stop_flag=None) -> Iterator[str]:
        """Gera tokens de texto. `stop_flag` permite abortar no meio (barge-in).

        `keep_alive` vai no request e não depende de variável de ambiente:
        medimos 67 s de cold start quando o modelo é descarregado.
        """
        options = {
            "num_ctx": self.cfg.num_ctx,
            "temperature": self.cfg.temperature,
        }
        # Teto de tokens por resposta (o modo rápido da Siri põe um): uma
        # resposta que se alonga no CPU da VPS segura o assistente inteiro.
        if getattr(self, "limite_tokens", 0):
            options["num_predict"] = int(self.limite_tokens)
        # `think` é uma NEGOCIAÇÃO, não uma garantia. Em modelos de raciocínio
        # o Ollama aceita o pedido de desligar em algumas versões e ignora em
        # outras — e o DeepSeek-R1 foi treinado para pensar sempre. Por isso o
        # filtro abaixo existe mesmo quando pedimos think=False.
        try:
            stream = self.client.chat(
                model=self.model,
                messages=messages,
                stream=True,
                think=self.cfg.think,   # False: raciocínio custa +1,7 s sem ganho em RAG
                keep_alive=self.cfg.keep_alive,
                options=options,
            )
        except Exception as exc:
            self._traduzir(exc)
            raise
        filtro = FiltroPensamento() if self.raciocina else None
        self.pensamento = ""
        self.medidas = None
        try:
            for part in stream:
                # Um pedaço lido = o host aceitou o pedido (o erro HTTP vem
                # antes dele); uma recusa antiga deixa de valer.
                self._marcar_sucesso()
                if stop_flag is not None and stop_flag():
                    return
                if part.get("done"):
                    self.medidas = _medidas(part)
                msg = part.get("message", {}) or {}
                # Campo separado (Ollama recente): já vem fora do texto.
                pensado = msg.get("thinking") or ""
                if pensado:
                    self.pensamento += pensado
                chunk = msg.get("content") or ""
                if not chunk:
                    continue
                if filtro is None:
                    yield chunk
                    continue
                for limpo in filtro.push(chunk):
                    if limpo:
                        yield limpo

            # O flush fica AQUI, no fim normal do laço, e não no `finally`.
            # Um `yield` dentro do finally estoura com "generator ignored
            # GeneratorExit" quando alguém fecha o gerador — que é exatamente
            # o que o barge-in faz, com `gerador.close()` explícito.
            if filtro is not None:
                resto = filtro.flush()
                if resto:
                    yield resto
        except Exception as exc:
            # A biblioteca só levanta o erro HTTP ao ler o 1.º pedaço, não na
            # chamada — é aqui que a recusa do plano aparece de verdade.
            self._traduzir(exc)
            raise
        finally:
            if filtro is not None:
                self.pensamento += filtro.pensamento
            # O `finally` é o ponto crítico do barge-in. Quem consome pode
            # abandonar este gerador no meio (break, exceção, close()); sem
            # fechar o stream aqui, o Ollama continuaria gerando tokens na GPU
            # para uma resposta que ninguém vai ouvir.
            try:
                stream.close()
            except Exception:
                pass

    def decidir(self, messages: List[dict], tools: List[dict]) -> dict:
        """Uma chamada NÃO-streaming para o modelo escolher uma ferramenta.

        Streaming não serve aqui: precisamos do `tool_calls` completo antes de
        agir. O custo medido é de 0,8 a 1,9 s, e só acontece quando a pergunta
        não foi respondida pelos documentos — perguntas sobre o acervo do
        usuário não pagam esse pedágio.

        Se o modelo responder direto (bate-papo), devolvemos o texto pronto e
        não fazemos uma segunda inferência só para "streamar" o que já temos.
        """
        try:
            resposta = self.client.chat(
                model=self.model,
                messages=messages,
                tools=tools,
                stream=False,
                think=self.cfg.think,
                keep_alive=self.cfg.keep_alive,
                options={"num_ctx": self.cfg.num_ctx, "temperature": 0.1},
            )
        except Exception as exc:
            self._traduzir(exc)
            raise
        self._marcar_sucesso()
        msg = resposta.get("message", {}) or {}
        self.pensamento = (msg.get("thinking") or "").strip()
        chamadas = [_ler_chamada(c) for c in (msg.get("tool_calls") or [])]
        # `limpar` sempre, não só quando `raciocina`: um modelo qualquer pode
        # imitar a tag, e nesse caminho o texto vira resposta falada direto.
        texto = limpar(msg.get("content") or "")
        return {"texto": texto, "chamadas": chamadas}

    def decidir_stream(self, messages: List[dict], tools: List[dict],
                       stop_flag=None) -> Iterator[dict]:
        """O mesmo que `decidir`, mas em streaming.

        `decidir` só devolvia depois da resposta INTEIRA — e quando o modelo
        respondia direto (bate-papo), a voz esperava a última palavra para
        dizer a primeira. Aqui o texto sai pedaço a pedaço ({"texto": ...}) e
        as chamadas de ferramenta chegam como {"chamada": ...} quando o
        Ollama as entrega. Quem consome decide o que fazer com cada um.
        """
        try:
            stream = self.client.chat(
                model=self.model,
                messages=messages,
                tools=tools,
                stream=True,
                think=self.cfg.think,
                keep_alive=self.cfg.keep_alive,
                options={"num_ctx": self.cfg.num_ctx, "temperature": 0.1},
            )
        except Exception as exc:
            self._traduzir(exc)
            raise
        # Filtro SEMPRE, como o `limpar` de `decidir`: um modelo qualquer pode
        # imitar a tag, e este texto vira fala direto.
        filtro = FiltroPensamento()
        self.pensamento = ""
        try:
            for part in stream:
                self._marcar_sucesso()
                if stop_flag is not None and stop_flag():
                    return
                if part.get("done"):
                    # Também aqui (27/10): a maioria das conversas responde
                    # DESTA chamada, e sem isto não se via onde ia o tempo.
                    self.medidas = _medidas(part)
                msg = part.get("message", {}) or {}
                self.pensamento += msg.get("thinking") or ""
                for c in (msg.get("tool_calls") or []):
                    yield {"chamada": _ler_chamada(c)}
                for limpo in filtro.push(msg.get("content") or ""):
                    if limpo:
                        yield {"texto": limpo}
            resto = filtro.flush()
            if resto:
                yield {"texto": resto}
        except Exception as exc:
            self._traduzir(exc)
            raise
        finally:
            self.pensamento += filtro.pensamento
            try:
                stream.close()
            except Exception:
                pass

    def warmup(self) -> None:
        """Força o modelo para a VRAM antes do primeiro turno de voz.

        No host remoto a sonda da construção já fez este mesmo pedido, e lá
        não há VRAM nossa para aquecer: repetir só atrasaria o arranque.
        """
        if self._sondado:
            return
        try:
            self.client.chat(
                model=self.model,
                messages=[{"role": "user", "content": "ok"}],
                think=False,
                keep_alive=self.cfg.keep_alive,
                options={"num_ctx": self.cfg.num_ctx, "num_predict": 1},
            )
        except Exception as exc:
            # Recusa de plano/chave (host remoto criado sem verificar) fica
            # registada; o resto não: o assistente funciona, só o 1º turno
            # será lento. Num host local não há plano nem chave a recusar.
            if not _host_remoto(self.cfg.host):
                return
            recusa = recusa_de_acesso(exc, self.model)
            if recusa:
                self._marcar_recusa(recusa)
            return
        self._marcar_sucesso()
