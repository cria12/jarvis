"""O JARVIS no WhatsApp, pela Evolution API: falar com ele por áudio ou texto.

O PEDIDO (09/10): "um modo para eu ligar para o JARVIS", sem pagar, com a
Evolution que já existe e o número da Exemplo — e só o número do dono.

O QUE O WHATSAPP DEIXA: a Evolution (WhatsApp Web) não atende chamadas de voz
com áudio a correr — o protocolo não o permite. O mais próximo, e grátis, é a
conversa por notas de voz: o dono manda um áudio, o JARVIS transcreve,
responde e devolve um áudio na voz dele. Uma chamada é rejeitada (pela
Evolution) e o dono recebe "manda um áudio que eu respondo".

Este módulo é só a LÓGICA (ler o que a Evolution manda e decidir o que fazer),
sem rede nem modelos — por isso é testável. A rede está em adapters/evolution.py
e a orquestração em interfaces/app.py.

SÓ O DONO. Tudo o que não vem do número do dono é ignorado em silêncio: o
número é de um negócio, e um cliente que mandasse "abre os meus arquivos" ou
"o que sabes sobre o Tiago?" não pode chegar ao JARVIS.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional

# O número do dono, só dígitos, com o indicativo do país (Portugal: 351).
DONO_PADRAO = "351912345678"

EVENTOS_MENSAGEM = {"messages.upsert", "messages_upsert"}
EVENTOS_CHAMADA = {"call", "calls", "call.upsert", "call_upsert"}

_JID_TELEFONE = re.compile(r"(\d{8,15})@s\.whatsapp\.net")
_JID_LID = re.compile(r"^(\d{6,20})(?::\d+)?@lid$")


@dataclass
class Entrada:
    """O que chegou do WhatsApp, já arrumado."""
    tipo: str                      # "texto" | "audio" | "chamada" | "outro"
    numero: str = ""               # só dígitos, com indicativo
    texto: str = ""
    msg_id: str = ""
    instancia: str = ""
    apikey: str = ""               # token da instância (vem no webhook da v2)
    audio_base64: str = ""         # quando a Evolution manda o áudio já em base64
    chave: dict = field(default_factory=dict)   # key da mensagem (para baixar mídia)
    nome: str = ""
    de_mim: bool = False           # fromMe: enviada pelo número da instância
    lid: str = ""                  # "…@lid" sem número ao lado: só os dígitos


def so_digitos(texto: str) -> str:
    return re.sub(r"\D", "", texto or "")


def _numeros_em(*valores) -> List[str]:
    """Todos os números de telefone em JIDs "<num>@s.whatsapp.net".

    O WhatsApp passou a usar IDs anónimos ("123…@lid") no remoteJid; o número
    verdadeiro vem então noutros campos (remoteJidAlt, senderPn, participantAlt).
    Procura-se em todos, e um "@lid" nunca é tomado por número.
    """
    achados = []
    for v in valores:
        if isinstance(v, str):
            achados += _JID_TELEFONE.findall(v)
    return achados


def _texto_da_mensagem(msg: dict) -> str:
    if not isinstance(msg, dict):
        return ""
    for caminho in (("conversation",), ("extendedTextMessage", "text"),
                    ("ephemeralMessage", "message", "conversation"),
                    ("ephemeralMessage", "message", "extendedTextMessage", "text")):
        atual = msg
        for passo in caminho:
            atual = atual.get(passo) if isinstance(atual, dict) else None
        if isinstance(atual, str) and atual.strip():
            return atual.strip()
    return ""


def _e_audio(msg: dict, tipo: str) -> bool:
    if tipo in ("audioMessage", "pttMessage"):
        return True
    return isinstance(msg, dict) and isinstance(msg.get("audioMessage"), dict)


def extrair(payload: dict) -> Optional[Entrada]:
    """Lê o corpo do webhook da Evolution v2 (direto ou reencaminhado pelo n8n).

    Devolve None para o que não interessa: mensagens do próprio número
    (fromMe — senão as respostas do JARVIS voltavam a ele em ciclo), grupos,
    estados e eventos que não são mensagem nem chamada.
    """
    if not isinstance(payload, dict):
        return None
    # O n8n costuma embrulhar o corpo original em {"body": {...}}.
    if "event" not in payload and isinstance(payload.get("body"), dict):
        payload = payload["body"]
    evento = str(payload.get("event", "")).strip().lower().replace("_", ".")
    instancia = str(payload.get("instance") or "")
    apikey = str(payload.get("apikey") or "")
    dados = payload.get("data")
    if isinstance(dados, list):
        dados = dados[0] if dados else {}
    if not isinstance(dados, dict):
        return None

    if evento.replace(".", "_") in {e.replace(".", "_") for e in EVENTOS_CHAMADA}:
        numero = (_numeros_em(dados.get("from"), dados.get("chatId"),
                              dados.get("fromAlt"), dados.get("callerPn"))
                  or [so_digitos(str(dados.get("from", "")).split("@")[0])])[0]
        return Entrada(tipo="chamada", numero=numero, instancia=instancia,
                       apikey=apikey, msg_id=str(dados.get("id") or ""))

    if evento.replace(".", "_") not in {e.replace(".", "_") for e in EVENTOS_MENSAGEM}:
        return None
    chave = dados.get("key") if isinstance(dados.get("key"), dict) else {}
    de_mim = bool(chave.get("fromMe"))
    remoto = str(chave.get("remoteJid") or "")
    if remoto.endswith("@g.us") or remoto.startswith("status@"):
        return None
    numeros = _numeros_em(remoto, chave.get("remoteJidAlt"), chave.get("senderPn"),
                          chave.get("participantAlt"), dados.get("senderPn"),
                          dados.get("sender") if dados.get("sender") != remoto else None)
    numero = numeros[0] if numeros else ""

    msg = dados.get("message") if isinstance(dados.get("message"), dict) else {}
    tipo_msg = str(dados.get("messageType") or "")
    entrada = Entrada(tipo="outro", numero=numero, instancia=instancia, apikey=apikey,
                      msg_id=str(chave.get("id") or ""), chave=dict(chave),
                      nome=str(dados.get("pushName") or ""), de_mim=de_mim)
    if not numero:
        # Visto a 10/10 no número pessoal do dono: a conversa "Tu" chega só
        # com "<id>@lid" e mais nada. Quem é esse id, só a Evolution sabe
        # (interfaces/app.py pergunta-lhe o id do dono).
        m = _JID_LID.match(remoto)
        entrada.lid = m.group(1) if m else ""
    if _e_audio(msg, tipo_msg):
        entrada.tipo = "audio"
        entrada.audio_base64 = str(msg.get("base64") or dados.get("base64") or "")
        return entrada
    texto = _texto_da_mensagem(msg)
    if texto:
        entrada.tipo, entrada.texto = "texto", texto
    return entrada


# As respostas do JARVIS começam por isto. No número PESSOAL do dono, a
# conversa com o JARVIS é a "mensagem para ti mesmo": as respostas caem na
# mesma conversa, como "enviadas por mim", e sem esta marca ele responderia
# a si próprio sem fim.
MARCA = "🤖 "


def deve_responder(e: Entrada, dono: str, ja_enviada=lambda _id: False,
                   a_falar_ate: float = 0.0, agora: float = 0.0) -> bool:
    """Responder a esta entrada? Dois modos, os dois só para o dono:

    - número DEDICADO ao JARVIS: o dono escreve-lhe — chega com fromMe falso.
    - número PESSOAL do dono (a instância É o dono): só a conversa consigo
      mesmo conta (fromMe e remetente = o próprio número). As conversas dele
      com outras pessoas, e o que elas lhe mandam, nunca chegam ao JARVIS.
    """
    if not e_do_dono(e.numero, dono):
        return False
    if not e.de_mim:
        return True
    if e.tipo == "chamada":
        return False
    if ja_enviada(e.msg_id):
        return False                       # uma resposta do próprio JARVIS
    if e.tipo == "texto" and e.texto.startswith(MARCA.strip()):
        return False
    if e.tipo == "audio" and agora < a_falar_ate:
        return False                       # a nota de voz que ele acabou de mandar
    return True


def e_do_dono(numero: str, dono: str = DONO_PADRAO) -> bool:
    """Compara só dígitos, e tolera o número guardado sem o indicativo."""
    n, d = so_digitos(numero), so_digitos(dono)
    if not n or not d:
        return False
    return n == d or (len(n) >= 9 and len(d) >= 9 and n[-9:] == d[-9:]
                      and (n.endswith(d) or d.endswith(n)))


class Vistos:
    """Ids já tratados: a Evolution reenvia o webhook quando a resposta tarda,
    e sem isto o mesmo áudio era respondido duas vezes."""

    def __init__(self, limite: int = 300) -> None:
        self._ids: List[str] = []
        self.limite = limite

    def novo(self, msg_id: str) -> bool:
        if not msg_id:
            return True
        if msg_id in self._ids:
            return False
        self._ids.append(msg_id)
        del self._ids[:-self.limite]
        return True

    def ja_tem(self, msg_id: str) -> bool:
        return bool(msg_id) and msg_id in self._ids


AVISO_CHAMADA = ("Não consigo atender chamadas pelo WhatsApp. Manda um áudio "
                 "ou escreve, que eu respondo na hora.")
AVISO_SEM_AUDIO = ("Recebi o teu áudio mas não o consegui ouvir. Podes "
                   "mandar de novo, ou escrever?")


def limpar_para_whatsapp(texto: str) -> str:
    """O texto que vai em mensagem: sem as instruções pensadas para a Siri."""
    t = (texto or "").strip()
    t = t.replace('Diga "e então" para o resto.', 'Escreve "e então" para o resto.')
    t = t.replace('Diga "e então" daqui a uns segundos.',
                  'Manda "e então" daqui a uns segundos.')
    return t


def fatias(texto: str, tamanho: int = 3500) -> Iterable[str]:
    """O WhatsApp aceita mensagens longas, mas a Evolution corta perto de 4096."""
    t = texto or ""
    for i in range(0, len(t), tamanho):
        yield t[i:i + tamanho]
