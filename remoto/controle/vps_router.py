"""controle.example.com — roteador dos áudios do WhatsApp entre a VPS e o PC.

    uvicorn vps_router:app --host 127.0.0.1 --port 8780

FLUXO
  Evolution ──webhook──► POST /webhook/whatsapp/{segredo}
                              │
                 PC online? (WebSocket aberto e HEARTBEAT há < 5 s)
                 ├─ sim ─► AUDIO_EVENT ──ws──► pc_sync_agent (Whisper na GPU + JARVIS)
                 │                ◄── REPLY ──┘
                 │         a VPS manda a resposta ao WhatsApp
                 └─ não (ou o PC falhou/demorou) ─► a VPS responde sozinha:
                           transcreve (CPU ou API) → gera (JARVIS da VPS ou Ollama)
                           → WhatsApp → Redis: registo com synced:false
  PC arranca ──ws──► PC_ONLINE ──► SYNC_CACHE_BATCH (lotes) ──► SYNC_ACK ──► apaga

PORQUÊ A RESPOSTA SAI SEMPRE DA VPS (e não do PC direto para o WhatsApp):
a Evolution está na rede interna do Easypanel (http://exemplo_evolution:8080)
e a chave da instância chega em cada webhook. Assim nenhuma das duas sai da
VPS, e o PC só precisa do token do agente.

A FILA SÓ SE LIMPA COM CONFIRMAÇÃO: o PC responde SYNC_ACK com os ids que
gravou; só esses saem do Redis. Uma ligação que cai a meio do lote não perde
nada (o lote volta a ir na ligação seguinte; o PC ignora repetidos).

Payloads: remoto/controle/ESQUEMAS.md. Deploy: remoto/controle/DEPLOY.md.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import io
import json
import logging
import os
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

# A lógica do canal (quem é o dono, o que é áudio, ecos) é a mesma do JARVIS:
# core/canal_whatsapp.py, sem dependências. Na VPS basta copiá-lo para ao
# lado deste ficheiro, ou correr dentro do repositório.
_AQUI = Path(__file__).resolve().parent
for _p in (_AQUI, *_AQUI.parents[1:2]):   # solto em /app não há pais
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
try:
    from core import canal_whatsapp as canal
except ImportError:                       # pragma: no cover - deploy solto
    import canal_whatsapp as canal       # type: ignore

log = logging.getLogger("vps_router")

VERSAO = 1
HEARTBEAT_S = float(os.environ.get("ROUTER_HEARTBEAT_S", "5"))
PC_TIMEOUT_S = float(os.environ.get("ROUTER_PC_TIMEOUT_S", "45"))
CACHE_TTL_S = int(os.environ.get("ROUTER_CACHE_TTL_S", str(30 * 86400)))
CONTEXTO_TURNOS = int(os.environ.get("ROUTER_CONTEXTO_TURNOS", "12"))
LOTE = int(os.environ.get("ROUTER_SYNC_LOTE", "20"))
SYNC_COM_AUDIO = os.environ.get("ROUTER_SYNC_AUDIO", "1") != "0"
AUDIO_MAX = 16 * 1024 * 1024


def _agora() -> float:
    return time.time()


# =================================================================== cache
class MemoriaStore:
    """O mesmo que o RedisStore, em memória (testes, ou REDIS_URL=memory://).
    Perde tudo num reinício: em produção, Redis."""

    def __init__(self) -> None:
        self.registos: Dict[str, Tuple[float, dict]] = {}
        self.vistos: Dict[str, float] = {}
        self.ctx: Dict[str, List[Tuple[str, str]]] = {}

    async def novo(self, msg_id: str, ttl: int = 3600) -> bool:
        agora = _agora()
        self.vistos = {k: v for k, v in self.vistos.items() if v > agora}
        if msg_id in self.vistos:
            return False
        self.vistos[msg_id] = agora + ttl
        return True

    async def guardar_pendente(self, rec: dict) -> None:
        self.registos[rec["id"]] = (_agora() + CACHE_TTL_S, rec)

    async def pendentes(self, limite: int, depois_de: float = -1.0) -> List[dict]:
        agora = _agora()
        vivos = sorted((r for exp, r in self.registos.values() if exp > agora),
                       key=lambda r: (r["timestamp"], r["id"]))
        return [r for r in vivos if r["timestamp"] > depois_de][:limite]

    async def contar_pendentes(self) -> int:
        agora = _agora()
        return sum(1 for exp, _ in self.registos.values() if exp > agora)

    async def remover(self, ids: List[str]) -> int:
        n = 0
        for i in ids:
            n += self.registos.pop(i, None) is not None
        return n

    async def contexto(self, chat_id: str) -> List[Tuple[str, str]]:
        return list(self.ctx.get(chat_id, []))

    async def juntar_contexto(self, chat_id: str, papel: str, texto: str) -> None:
        lst = self.ctx.setdefault(chat_id, [])
        lst.append((papel, texto))
        del lst[:-CONTEXTO_TURNOS]

    async def fechar(self) -> None:
        pass


class RedisStore:
    """pending_sync (ZSET por timestamp) + sync:rec:{id} (JSON com TTL).
    Um registo expirado some sozinho; o id que fica no ZSET é limpo na leitura."""

    FILA = "pending_sync"

    def __init__(self, url: str, prefixo: str = "jarvis:") -> None:
        import redis.asyncio as redis

        self.r = redis.from_url(url, decode_responses=True)
        self.p = prefixo

    def _k(self, *partes: str) -> str:
        return self.p + ":".join(partes)

    async def novo(self, msg_id: str, ttl: int = 3600) -> bool:
        return bool(await self.r.set(self._k("visto", msg_id), "1", nx=True, ex=ttl))

    async def guardar_pendente(self, rec: dict) -> None:
        pipe = self.r.pipeline()
        pipe.set(self._k("sync", "rec", rec["id"]), json.dumps(rec, ensure_ascii=False),
                 ex=CACHE_TTL_S)
        pipe.zadd(self._k(self.FILA), {rec["id"]: rec["timestamp"]})
        await pipe.execute()

    async def pendentes(self, limite: int, depois_de: float = -1.0) -> List[dict]:
        ids = await self.r.zrangebyscore(self._k(self.FILA), f"({depois_de}", "+inf",
                                         start=0, num=limite * 2)
        if not ids:
            return []
        brutos = await self.r.mget([self._k("sync", "rec", i) for i in ids])
        saida, mortos = [], []
        for i, b in zip(ids, brutos):
            if b is None:
                mortos.append(i)           # expirou (TTL): tira-se da fila
            else:
                saida.append(json.loads(b))
        if mortos:
            await self.r.zrem(self._k(self.FILA), *mortos)
        return saida[:limite]

    async def contar_pendentes(self) -> int:
        return int(await self.r.zcard(self._k(self.FILA)))

    async def remover(self, ids: List[str]) -> int:
        if not ids:
            return 0
        pipe = self.r.pipeline()
        pipe.zrem(self._k(self.FILA), *ids)
        pipe.delete(*[self._k("sync", "rec", i) for i in ids])
        r = await pipe.execute()
        return int(r[0])

    async def contexto(self, chat_id: str) -> List[Tuple[str, str]]:
        brutos = await self.r.lrange(self._k("ctx", chat_id), 0, -1)
        out = []
        for b in brutos:
            try:
                d = json.loads(b)
                out.append((d["papel"], d["texto"]))
            except Exception:
                pass
        return out

    async def juntar_contexto(self, chat_id: str, papel: str, texto: str) -> None:
        k = self._k("ctx", chat_id)
        pipe = self.r.pipeline()
        pipe.rpush(k, json.dumps({"papel": papel, "texto": texto}, ensure_ascii=False))
        pipe.ltrim(k, -CONTEXTO_TURNOS, -1)
        pipe.expire(k, CACHE_TTL_S)
        await pipe.execute()

    async def fechar(self) -> None:
        await self.r.aclose()


def criar_store(url: Optional[str] = None):
    url = url if url is not None else os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
    if not url or url.startswith("memory"):
        return MemoriaStore()
    return RedisStore(url, os.environ.get("REDIS_PREFIX", "jarvis:"))


# =================================================================== serviços
async def _post_json(url: str, corpo: dict, headers: Optional[dict] = None,
                     timeout: float = 30.0) -> Tuple[int, Any]:
    import httpx

    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.post(url, json=corpo, headers=headers or {})
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"bruto": r.text[:300]}


async def enviar_whatsapp_evolution(instancia: str, apikey: str, numero: str, texto: str) -> bool:
    base = (os.environ.get("EVOLUTION_URL") or "http://exemplo_evolution:8080").rstrip("/")
    ok = True
    for parte in canal.fatias(canal.MARCA + texto):
        st, _ = await _post_json(f"{base}/message/sendText/{instancia}",
                                 {"number": numero, "text": parte},
                                 {"apikey": apikey}, timeout=30)
        ok = ok and 200 <= st < 300
    return ok


async def baixar_midia_evolution(instancia: str, apikey: str, chave: dict) -> bytes:
    base = (os.environ.get("EVOLUTION_URL") or "http://exemplo_evolution:8080").rstrip("/")
    st, dados = await _post_json(f"{base}/chat/getBase64FromMediaMessage/{instancia}",
                                 {"message": {"key": chave}, "convertToMp4": False},
                                 {"apikey": apikey}, timeout=60)
    b64 = dados.get("base64") if isinstance(dados, dict) else None
    if not (200 <= st < 300) or not b64:
        return b""
    try:
        return base64.b64decode(b64)
    except Exception:
        return b""


def decodificar_audio(audio: bytes):
    """OGG/Opus, MP3, WAV… -> float32 mono 16 kHz, como o Whisper quer.

    Não se usa o decode_audio do faster-whisper 1.2.1: ele chama
    av.open(…, metadata_errors=…), que o PyAV 19 já não aceita (TypeError
    visto a 25/11/2026). Ler o áudio aqui funciona com o PyAV antigo e novo.
    """
    import av
    import numpy as np

    partes = []
    with av.open(io.BytesIO(audio)) as c:
        rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for quadro in c.decode(audio=0):
            for o in rs.resample(quadro):
                partes.append(o.to_ndarray().reshape(-1))
        for o in rs.resample(None):
            partes.append(o.to_ndarray().reshape(-1))
    if not partes:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(partes).astype(np.float32) / 32768.0


_whisper = {}


def _transcrever_local(audio: bytes) -> str:
    """faster-whisper no CPU da VPS ("small" int8 ≈ 0,5 GB de RAM)."""
    if "m" not in _whisper:
        from faster_whisper import WhisperModel

        _whisper["m"] = WhisperModel(os.environ.get("ROUTER_STT_MODELO", "small"),
                                     device="cpu", compute_type="int8",
                                     download_root=os.environ.get("ROUTER_STT_PASTA") or None)
    segs, _ = _whisper["m"].transcribe(decodificar_audio(audio), language="pt", beam_size=1,
                                       vad_filter=True, condition_on_previous_text=False,
                                       initial_prompt="Jarvis.")
    return " ".join(s.text.strip() for s in segs).strip()


async def transcrever_fallback(audio: bytes, mime: str = "audio/ogg") -> str:
    """API compatível com a OpenAI (STT_API_URL + STT_API_KEY) ou Whisper local."""
    url = os.environ.get("STT_API_URL", "").strip()
    if url:
        import httpx

        async with httpx.AsyncClient(timeout=90) as c:
            r = await c.post(url, headers={"Authorization": f"Bearer {os.environ.get('STT_API_KEY', '')}"},
                             data={"model": os.environ.get("STT_API_MODELO", "whisper-1"),
                                   "language": "pt"},
                             files={"file": ("audio.ogg", audio, mime or "audio/ogg")})
            r.raise_for_status()
            return str(r.json().get("text", "")).strip()
    return await asyncio.to_thread(_transcrever_local, audio)


SISTEMA = ("És o JARVIS, o assistente pessoal do dono. O PC dele está desligado, "
           "por isso respondes a partir do servidor: sem acesso aos ficheiros, ao "
           "ecrã nem aos programas do PC. Responde em português, curto e direto. "
           "Se o pedido precisar do PC, diz que fica registado para quando ele ligar.")


async def gerar_fallback(texto: str, contexto: List[Tuple[str, str]]) -> str:
    """O JARVIS da VPS (JARVIS_VPS_URL, já tem memória e ferramentas) ou, sem
    ele, o Ollama direto com o contexto guardado no Redis."""
    jarvis = os.environ.get("JARVIS_VPS_URL", "").strip().rstrip("/")
    if jarvis:
        st, d = await _post_json(f"{jarvis}/api/falar",
                                 {"texto": texto, "falar": False, "limite_s": 40},
                                 {"x-jarvis-token": os.environ.get("JARVIS_VPS_TOKEN", "")},
                                 timeout=60)
        if 200 <= st < 300 and isinstance(d, dict) and d.get("texto"):
            return str(d["texto"]).strip()
        log.warning("JARVIS da VPS falhou (%s): a tentar o Ollama", st)
    base = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    from datetime import datetime
    from zoneinfo import ZoneInfo

    agora = datetime.now(ZoneInfo(os.environ.get("ROUTER_TZ", "Europe/Lisbon")))
    dias = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")
    # Sem a hora no prompt o modelo inventa-a (visto a 25/11: "são 09:30" às 22:00).
    sistema = (f"{SISTEMA} Agora: {dias[agora.weekday()]}-feira, "
               f"{agora:%d/%m/%Y %H:%M} ({agora.tzname()}). Não inventes factos que não sabes.")
    sistema = sistema.replace("sábado-feira", "sábado").replace("domingo-feira", "domingo")
    msgs = [{"role": "system", "content": sistema}]
    msgs += [{"role": "user" if p == "user" else "assistant", "content": t} for p, t in contexto]
    msgs.append({"role": "user", "content": texto})
    st, d = await _post_json(f"{base}/api/chat",
                             {"model": os.environ.get("OLLAMA_MODEL", "qwen3:1.7b"),
                              "messages": msgs, "stream": False, "think": False,
                              "options": {"num_ctx": 4096}}, timeout=90)
    if 200 <= st < 300 and isinstance(d, dict):
        return str((d.get("message") or {}).get("content", "")).strip()
    raise RuntimeError(f"sem modelo para responder (Ollama {st})")


# =================================================================== roteador
@dataclass
class Mensagem:
    id: str
    chat_id: str           # número do dono, só dígitos
    instancia: str
    apikey: str
    tipo: str              # "audio" | "texto"
    texto: str = ""
    audio: bytes = b""
    mime: str = "audio/ogg; codecs=opus"
    lid: str = ""
    timestamp: float = 0.0

    @property
    def destino(self) -> str:
        return f"{self.lid}@lid" if self.lid else self.chat_id


class Agente:
    """A ligação do PC (há no máximo uma)."""

    def __init__(self, ws: WebSocket, info: dict) -> None:
        self.ws = ws
        self.info = info
        self.visto = _agora()
        self.envio = asyncio.Lock()
        self.espera: Dict[str, asyncio.Future] = {}

    async def enviar(self, obj: dict) -> None:
        async with self.envio:
            await self.ws.send_text(json.dumps(obj, ensure_ascii=False))


class Roteador:
    def __init__(self, store=None, *,
                 enviar: Callable[..., Awaitable[bool]] = enviar_whatsapp_evolution,
                 baixar: Callable[..., Awaitable[bytes]] = baixar_midia_evolution,
                 transcrever: Callable[..., Awaitable[str]] = transcrever_fallback,
                 gerar: Callable[..., Awaitable[str]] = gerar_fallback,
                 dono: Optional[str] = None) -> None:
        self.store = store if store is not None else criar_store()
        self.enviar = enviar
        self.baixar = baixar
        self.transcrever = transcrever
        self.gerar = gerar
        self.dono = dono or os.environ.get("WHATSAPP_DONO", canal.DONO_PADRAO)
        self.agente: Optional[Agente] = None
        self.tarefas: set = set()
        self.ultimo_estado = {"caminho": "", "em": 0.0}

    # --- estado do PC
    def pc_online(self) -> bool:
        a = self.agente
        return a is not None and _agora() - a.visto < HEARTBEAT_S

    # --- entrada
    async def webhook(self, payload: dict) -> dict:
        e = canal.extrair(payload)
        if e is None or e.tipo not in ("audio", "texto"):
            return {"ok": True, "ignorado": "evento"}
        lid_dono = canal.so_digitos(os.environ.get("WHATSAPP_DONO_LID", ""))
        if not e.numero and e.lid and lid_dono and e.lid == lid_dono:
            e.numero = self.dono      # número pessoal: a conversa "Tu" só traz o @lid
        if not canal.deve_responder(e, self.dono):
            return {"ok": True, "ignorado": "não é o dono"}
        if not await self.store.novo(e.msg_id or uuid.uuid4().hex):
            return {"ok": True, "ignorado": "repetido"}
        audio = b""
        if e.tipo == "audio" and e.audio_base64:
            try:
                audio = base64.b64decode(e.audio_base64)
            except Exception:
                audio = b""
        m = Mensagem(id=e.msg_id or uuid.uuid4().hex, chat_id=canal.so_digitos(e.numero) or self.dono,
                     instancia=e.instancia, apikey=e.apikey, tipo=e.tipo, texto=e.texto,
                     audio=audio, lid=e.lid, timestamp=_agora())
        t = asyncio.create_task(self.tratar(m, e.chave))
        self.tarefas.add(t)
        t.add_done_callback(self.tarefas.discard)
        return {"ok": True, "id": m.id, "pc_online": self.pc_online()}

    async def tratar(self, m: Mensagem, chave: Optional[dict] = None) -> str:
        """Devolve o caminho seguido: "pc" ou "vps"."""
        try:
            if m.tipo == "audio" and not m.audio and chave:
                m.audio = await self.baixar(m.instancia, m.apikey, chave)
            if m.tipo == "audio" and len(m.audio) > AUDIO_MAX:
                await self.enviar(m.instancia, m.apikey, m.destino, "O áudio é grande demais.")
                return "erro"
            if self.pc_online():
                r = await self._pelo_pc(m)
                if r is not None:
                    transcricao, resposta = r
                    await self.store.juntar_contexto(m.chat_id, "user", transcricao)
                    await self.store.juntar_contexto(m.chat_id, "assistant", resposta)
                    await self._entregar(m, resposta)
                    self.ultimo_estado = {"caminho": "pc", "em": _agora()}
                    return "pc"
            await self._pela_vps(m)
            self.ultimo_estado = {"caminho": "vps", "em": _agora()}
            return "vps"
        except Exception as exc:
            log.exception("falhou a tratar %s: %s", m.id, exc)
            try:
                await self.enviar(m.instancia, m.apikey, m.destino, canal.AVISO_SEM_AUDIO)
            except Exception:
                pass
            return "erro"

    async def _pelo_pc(self, m: Mensagem) -> Optional[Tuple[str, str]]:
        a = self.agente
        if a is None:
            return None
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        a.espera[m.id] = fut
        try:
            await a.enviar({
                "type": "AUDIO_EVENT" if m.tipo == "audio" else "TEXT_EVENT", "v": VERSAO,
                "id": m.id, "chat_id": m.chat_id, "timestamp": m.timestamp,
                "mime": m.mime if m.tipo == "audio" else None,
                "audio_b64": base64.b64encode(m.audio).decode("ascii") if m.tipo == "audio" else None,
                "text": m.texto if m.tipo == "texto" else None,
            })
            r = await asyncio.wait_for(fut, PC_TIMEOUT_S)
        except Exception as exc:
            log.warning("PC não respondeu a %s (%s): a VPS assume", m.id, type(exc).__name__)
            return None
        finally:
            a.espera.pop(m.id, None)
        if not r.get("ok") or not str(r.get("reply", "")).strip():
            log.warning("PC devolveu erro para %s: %s", m.id, r.get("error"))
            return None
        return str(r.get("transcript") or m.texto), str(r["reply"]).strip()

    async def _pela_vps(self, m: Mensagem) -> None:
        texto = m.texto
        if m.tipo == "audio":
            texto = await self.transcrever(m.audio, m.mime) if m.audio else ""
            if not texto:
                await self.enviar(m.instancia, m.apikey, m.destino, canal.AVISO_SEM_AUDIO)
                return
        ctx = await self.store.contexto(m.chat_id)
        resposta = canal.limpar_para_whatsapp(await self.gerar(texto, ctx))
        if not resposta:
            resposta = "Não consegui responder agora. Tento de novo quando o PC ligar."
        # A resposta fica no cache MESMO que a entrega ao WhatsApp falhe: o
        # PC tem de saber o que foi perguntado e respondido.
        entregue = await self._entregar(m, resposta)
        await self.store.juntar_contexto(m.chat_id, "user", texto)
        await self.store.juntar_contexto(m.chat_id, "assistant", resposta)
        await self.store.guardar_pendente({
            "id": m.id, "chat_id": m.chat_id, "kind": m.tipo,
            "audio_payload": base64.b64encode(m.audio).decode("ascii") if m.audio else None,
            "mime": m.mime if m.audio else None,
            "transcript": texto, "ai_response": resposta,
            "timestamp": m.timestamp, "answered_by": "vps", "delivered": entregue,
            "synced": False,
        })

    async def _entregar(self, m: Mensagem, texto: str) -> bool:
        try:
            return bool(await self.enviar(m.instancia, m.apikey, m.destino, texto))
        except Exception as exc:
            log.error("WhatsApp: não entreguei a resposta de %s (%s: %s)", m.id,
                      type(exc).__name__, exc)
            return False

    # --- PC
    async def sincronizar(self, a: Agente) -> int:
        """Manda a fila inteira, em lotes; cada lote espera pelo SYNC_ACK.
        Devolve quantos registos o PC confirmou."""
        total, depois = 0, -1.0
        while self.agente is a:
            recs = await self.store.pendentes(LOTE, depois)
            if not recs:
                break
            depois = recs[-1]["timestamp"]
            if not SYNC_COM_AUDIO:
                recs = [{**r, "audio_payload": None} for r in recs]
            lote_id = uuid.uuid4().hex
            fut: asyncio.Future = asyncio.get_running_loop().create_future()
            a.espera["sync:" + lote_id] = fut
            restam = await self.store.contar_pendentes()
            await a.enviar({"type": "SYNC_CACHE_BATCH", "v": VERSAO, "batch_id": lote_id,
                            "items": recs, "remaining": max(0, restam - len(recs))})
            try:
                ack = await asyncio.wait_for(fut, 60)
            except asyncio.TimeoutError:
                log.warning("sem SYNC_ACK do lote %s: fica para a próxima ligação", lote_id)
                break
            finally:
                a.espera.pop("sync:" + lote_id, None)
            ids = [str(i) for i in ack.get("ids", []) if str(i) in {r["id"] for r in recs}]
            total += await self.store.remover(ids)
        await a.enviar({"type": "SYNC_DONE", "v": VERSAO, "synced": total,
                        "remaining": await self.store.contar_pendentes()})
        log.info("sincronização: %d registo(s) entregues ao PC", total)
        return total

    async def receber_do_agente(self, a: Agente, msg: dict) -> None:
        a.visto = _agora()
        tipo = msg.get("type")
        if tipo == "HEARTBEAT":
            await a.enviar({"type": "HEARTBEAT_ACK", "ts": msg.get("ts"), "server_ts": _agora()})
        elif tipo == "REPLY":
            fut = a.espera.get(str(msg.get("id")))
            if fut and not fut.done():
                fut.set_result(msg)
        elif tipo == "SYNC_ACK":
            fut = a.espera.get("sync:" + str(msg.get("batch_id")))
            if fut and not fut.done():
                fut.set_result(msg)
        elif tipo == "PC_ONLINE":
            t = asyncio.create_task(self.sincronizar(a))
            self.tarefas.add(t)
            t.add_done_callback(self.tarefas.discard)
        elif tipo == "PC_OFFLINE":
            a.visto = 0.0            # despedida limpa: deixa de contar já


def _token_ok(apresentado: str, esperado: str) -> bool:
    return bool(esperado) and hmac.compare_digest(apresentado.encode(), esperado.encode())


def criar_app(roteador: Optional[Roteador] = None) -> FastAPI:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def vida(app_: FastAPI):
        yield
        if app_.state.roteador is not None:
            await app_.state.roteador.store.fechar()

    app = FastAPI(title="controle.example.com — roteador WhatsApp", docs_url=None,
                  redoc_url=None, openapi_url=None, lifespan=vida)
    app.state.roteador = roteador

    def rt() -> Roteador:
        if app.state.roteador is None:
            app.state.roteador = Roteador()
        return app.state.roteador

    @app.get("/saude")
    async def saude():
        return {"ok": True}

    @app.get("/estado")
    @app.get("/router/estado")      # o mesmo, pelo domínio público (só este caminho vai para cá)
    async def estado(request: Request):
        if not _token_ok(request.headers.get("authorization", "").removeprefix("Bearer "),
                         os.environ.get("ROUTER_AGENT_TOKEN", "")):
            return JSONResponse({"ok": False}, status_code=401)
        r = rt()
        a = r.agente
        return {"ok": True, "pc_online": r.pc_online(),
                "heartbeat_ha_s": round(_agora() - a.visto, 1) if a else None,
                "pendentes": await r.store.contar_pendentes(), "ultimo": r.ultimo_estado}

    @app.post("/webhook/whatsapp/{segredo}")
    @app.post("/webhook/whatsapp/{segredo}/{evento}")
    async def webhook(segredo: str, request: Request, evento: str = ""):
        if not _token_ok(segredo, os.environ.get("ROUTER_WEBHOOK_SECRET", "")):
            return JSONResponse({"ok": False}, status_code=404)
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "erro": "json"}, status_code=400)
        if evento and isinstance(payload, dict) and "event" not in payload:
            payload["event"] = evento.replace("-", ".")
        # Responde já: a Evolution reenvia o webhook se a resposta tardar.
        return await rt().webhook(payload)

    @app.websocket("/ws/agent")
    async def ws_agente(ws: WebSocket):
        token = (ws.headers.get("authorization", "").removeprefix("Bearer ")
                 or ws.query_params.get("token", ""))
        if not _token_ok(token, os.environ.get("ROUTER_AGENT_TOKEN", "")):
            await ws.close(code=4401)
            return
        await ws.accept()
        r = rt()
        a = Agente(ws, {})
        anterior, r.agente = r.agente, a
        if anterior is not None:
            try:
                await anterior.ws.close(code=4000)    # o PC religou: fica a nova
            except Exception:
                pass
        log.info("PC ligado")
        try:
            while True:
                bruto = await ws.receive_text()
                try:
                    msg = json.loads(bruto)
                except ValueError:
                    continue
                if msg.get("type") == "PC_ONLINE":
                    a.info = {k: msg.get(k) for k in ("agent", "version", "host", "gpu")}
                await r.receber_do_agente(a, msg)
        except WebSocketDisconnect:
            pass
        finally:
            if r.agente is a:
                r.agente = None
            for f in a.espera.values():
                if not f.done():
                    f.set_exception(ConnectionError("o PC desligou-se"))
            log.info("PC desligado")

    return app


logging.basicConfig(level=os.environ.get("ROUTER_LOG", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
app = criar_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=os.environ.get("ROUTER_HOST", "127.0.0.1"),
                port=int(os.environ.get("ROUTER_PORT", "8780")),
                ws_ping_interval=20, ws_ping_timeout=20, proxy_headers=True)
