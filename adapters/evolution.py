"""Cliente mínimo da Evolution API v2 (WhatsApp), só com o que o JARVIS usa.

O endereço vem de EVOLUTION_URL. Na VPS, a Evolution é outro serviço do
Easypanel (projeto "exemplo", serviço "evolution"), alcançável pela rede
interna em http://exemplo_evolution:8080 — sem sair para a internet.

A CHAVE: a v2 manda o token da instância em cada webhook ("apikey"). O JARVIS
responde com ESSE token e guarda-o (data/whatsapp_canal.json) para os avisos
que nascem dele (lembretes). Assim a chave global da Evolution nunca precisa
de estar no JARVIS.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from collections import deque
from typing import Optional, Tuple

URL_PADRAO = "http://exemplo_evolution:8080"
AGENTE = "JARVIS-whatsapp/1"


def url_base() -> str:
    return (os.environ.get("EVOLUTION_URL") or URL_PADRAO).strip().rstrip("/")


def _pedir(caminho: str, apikey: str, corpo: Optional[dict] = None,
           timeout: float = 30.0) -> Tuple[int, dict]:
    pedido = urllib.request.Request(
        url_base() + caminho,
        data=json.dumps(corpo).encode("utf-8") if corpo is not None else None,
        headers={"content-type": "application/json", "apikey": apikey,
                 "user-agent": AGENTE},
        method="POST" if corpo is not None else "GET")
    try:
        with urllib.request.urlopen(pedido, timeout=timeout) as r:
            bruto = r.read().decode("utf-8") or "{}"
            try:
                return r.status, json.loads(bruto)
            except ValueError:
                return r.status, {"bruto": bruto[:300]}
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:
            return exc.code, {}
    except Exception as exc:
        return 0, {"erro": f"{type(exc).__name__}: {exc}"}


# Ids das mensagens que o JARVIS mandou. No número PESSOAL do dono elas
# voltam pelo webhook como "enviadas por mim" na conversa consigo mesmo — e
# têm de ser reconhecidas como eco, não como ordem nova.
_ENVIADAS: "deque[str]" = deque(maxlen=300)


def foi_enviada(msg_id: str) -> bool:
    return bool(msg_id) and msg_id in _ENVIADAS


def _guardar_id(dados: dict) -> None:
    chave = dados.get("key") if isinstance(dados, dict) else None
    if isinstance(chave, dict) and chave.get("id"):
        _ENVIADAS.append(str(chave["id"]))


def enviar_texto(instancia: str, apikey: str, numero: str, texto: str) -> bool:
    status, dados = _pedir(f"/message/sendText/{instancia}", apikey,
                           {"number": numero, "text": texto})
    _guardar_id(dados)
    return 200 <= status < 300


def enviar_audio(instancia: str, apikey: str, numero: str, wav: bytes) -> bool:
    """Nota de voz. `encoding: true` pede à Evolution que converta para o
    formato de "áudio gravado" (ptt) do WhatsApp — o WAV do Piper não serve
    tal como está."""
    status, dados = _pedir(f"/message/sendWhatsAppAudio/{instancia}", apikey,
                           {"number": numero, "audio": base64.b64encode(wav).decode("ascii"),
                            "encoding": True}, timeout=60.0)
    _guardar_id(dados)
    return 200 <= status < 300


def baixar_midia(instancia: str, apikey: str, chave: dict) -> bytes:
    """O áudio de uma mensagem recebida (quando o webhook não o trouxe)."""
    status, dados = _pedir(f"/chat/getBase64FromMediaMessage/{instancia}", apikey,
                           {"message": {"key": chave}, "convertToMp4": False},
                           timeout=60.0)
    b64 = dados.get("base64") if isinstance(dados, dict) else None
    if not (200 <= status < 300) or not b64:
        return b""
    try:
        return base64.b64decode(b64)
    except Exception:
        return b""


def lid_do_numero(instancia: str, apikey: str, numero: str) -> str:
    """O id anónimo ("…@lid") deste número, só os dígitos ("" se não souber).

    No número pessoal, a conversa consigo mesmo chega só com o @lid do dono;
    /chat/whatsappNumbers diz qual é (visto a 10/10 na v2.3.0)."""
    status, dados = _pedir(f"/chat/whatsappNumbers/{instancia}", apikey,
                           {"numbers": [numero]}, timeout=15.0)
    if not (200 <= status < 300) or not isinstance(dados, list):
        return ""
    for item in dados:
        lid = str(item.get("lid") or "") if isinstance(item, dict) else ""
        if lid.endswith("@lid"):
            return lid.split("@")[0].split(":")[0]
    return ""


def marcar_a_gravar(instancia: str, apikey: str, numero: str) -> None:
    """"a gravar áudio…" no WhatsApp do dono enquanto o JARVIS pensa."""
    _pedir(f"/chat/sendPresence/{instancia}", apikey,
           {"number": numero, "presence": "recording", "delay": 8000}, timeout=10.0)
