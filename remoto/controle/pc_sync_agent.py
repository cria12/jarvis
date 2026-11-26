"""Agente do PC para controle.example.com: atende os áudios do WhatsApp
quando o PC está ligado e recebe o que a VPS respondeu enquanto esteve desligado.

    python remoto/controle/pc_sync_agent.py

O QUE FAZ
  1. Liga-se a wss://controle.example.com/ws/agent (ligação de SAÍDA: sem
     portas abertas em casa) e manda PC_ONLINE; depois HEARTBEAT a cada 2 s.
     Cai? Volta a ligar sozinho (1 s, 2 s, 4 s … até 30 s).
  2. AUDIO_EVENT: transcreve com o faster-whisper na GPU (RTX 5060), pergunta
     ao JARVIS local (POST 127.0.0.1:8765/api/falar, o mesmo caminho do
     telemóvel na rede de casa) e devolve REPLY. É a VPS que entrega no
     WhatsApp (ver vps_router.py, "porquê a resposta sai sempre da VPS").
  3. SYNC_CACHE_BATCH: grava cada conversa que a VPS teve sozinha em
     data/jarvis.db — na tabela `turns` (o histórico que o JARVIS lê como
     contexto, e que a pesquisa do histórico indexa) e em `whatsapp_sync`
     (para nunca gravar duas vezes) — e responde SYNC_ACK com os ids
     gravados. Nada é reenviado ao WhatsApp.

A GPU É PARTILHADA: o JARVIS já tem o Whisper e o qwen3:8b na VRAM (sobram
1,2–1,8 GB de 8). O modelo deste agente só vai para a GPU se houver VRAM
livre para ele (adapters/cuda_setup.vram_livre_mib); senão corre no CPU. Um
"out of memory" do CTranslate2 prende a VRAM, por isso mede-se antes.

Configuração: variáveis de ambiente ou data/controle_agente.json
  {"url": "wss://controle.example.com/ws/agent", "token": "..."}
"""
from __future__ import annotations

import asyncio
import base64
import gc
import json
import logging
import os
import platform
import random
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

RAIZ = Path(__file__).resolve().parents[2]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

log = logging.getLogger("pc_sync_agent")

VERSAO = "1.0"
HEARTBEAT_S = 2.0
ESPERA_MIN_S, ESPERA_MAX_S = 1.0, 30.0
DB_PADRAO = RAIZ / "data" / "jarvis.db"
CONFIG = RAIZ / "data" / "controle_agente.json"
SESSAO = os.environ.get("JARVIS_SESSAO", "voz")      # a sessão do assistente de voz
VRAM_MODELO_MIB = {"tiny": 350, "base": 500, "small": 1000, "medium": 2200,
                   "large-v3-turbo": 1900, "large-v3": 3500}

SCHEMA_SYNC = """
CREATE TABLE IF NOT EXISTS whatsapp_sync (
    id           TEXT PRIMARY KEY,
    chat_id      TEXT NOT NULL,
    kind         TEXT,
    transcript   TEXT,
    ai_response  TEXT,
    answered_by  TEXT,
    timestamp    REAL NOT NULL,
    audio_path   TEXT,
    synced_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS turns (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""


def configuracao() -> dict:
    cfg = {}
    if CONFIG.is_file():
        try:
            cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        except ValueError:
            log.error("data/controle_agente.json inválido")
    return {
        "url": os.environ.get("CONTROLE_WS_URL") or cfg.get("url")
        or "wss://controle.example.com/ws/agent",
        "token": os.environ.get("CONTROLE_AGENT_TOKEN") or cfg.get("token") or "",
        "jarvis": (os.environ.get("JARVIS_LOCAL_URL") or cfg.get("jarvis")
                   or "http://127.0.0.1:8765").rstrip("/"),
        "modelo": os.environ.get("WHISPER_MODELO") or cfg.get("modelo") or "small",
        "db": Path(os.environ.get("JARVIS_DB") or cfg.get("db") or DB_PADRAO),
    }


# =================================================================== Whisper
class Transcritor:
    """Carrega no primeiro áudio e DESCARREGA ao fim de OCIOSO_S sem uso: a
    VRAM que fica livre é a que o JARVIS mede ao escolher o Whisper dele."""

    OCIOSO_S = float(os.environ.get("WHISPER_OCIOSO_S", "300"))

    def __init__(self, modelo: str = "small") -> None:
        self.nome = modelo
        self._m = None
        self.dispositivo = ""
        self._trava = threading.Lock()
        self._temporizador: Optional[threading.Timer] = None

    def _descarregar(self) -> None:
        with self._trava:
            if self._m is not None:
                self._m = None
                gc.collect()
                log.info("Whisper descarregado (%.0f s sem áudios)", self.OCIOSO_S)

    def _carregar(self):
        if self._m is not None:
            return self._m
        from faster_whisper import WhisperModel

        pasta = str(RAIZ / "data" / "models" / "whisper")
        try:
            from adapters import cuda_setup

            livre = cuda_setup.vram_livre_mib() if cuda_setup.cuda_disponivel() else None
        except Exception:
            livre = None
        precisa = VRAM_MODELO_MIB.get(self.nome, 1500)
        if livre is not None and livre >= precisa + 300:
            try:
                self._m = WhisperModel(self.nome, device="cuda", compute_type="float16",
                                       download_root=pasta)
                self.dispositivo = "cuda/float16"
            except Exception as exc:
                log.warning("Whisper na GPU falhou (%s): CPU", exc)
        elif livre is not None:
            log.info("VRAM livre %d MiB < %d: Whisper %s no CPU", livre, precisa + 300, self.nome)
        if self._m is None:
            self._m = WhisperModel(self.nome, device="cpu", compute_type="int8",
                                   download_root=pasta, cpu_threads=max(2, (os.cpu_count() or 4) // 2))
            self.dispositivo = "cpu/int8"
        log.info("Whisper %s em %s", self.nome, self.dispositivo)
        return self._m

    def transcrever(self, audio: bytes) -> str:
        with self._trava:
            if self._temporizador is not None:
                self._temporizador.cancel()
            m = self._carregar()
            try:
                return self._transcrever(m, audio)
            finally:
                self._temporizador = threading.Timer(self.OCIOSO_S, self._descarregar)
                self._temporizador.daemon = True
                self._temporizador.start()

    @staticmethod
    def _transcrever(m, audio: bytes) -> str:
        from adapters.voz_servidor import decodificar_audio

        segs, _ = m.transcribe(decodificar_audio(audio), language="pt", beam_size=1, vad_filter=True,
                               condition_on_previous_text=False, temperature=0.0,
                               initial_prompt="Jarvis.")
        return " ".join(s.text.strip() for s in segs).strip()


# =================================================================== JARVIS
def perguntar_ao_jarvis(base: str, texto: str, limite_s: float = 35.0) -> str:
    """O mesmo /api/falar do telemóvel; pelo localhost não pede token."""
    corpo = json.dumps({"texto": texto, "falar": False, "limite_s": limite_s}).encode()
    pedido = urllib.request.Request(f"{base}/api/falar", data=corpo, method="POST",
                                    headers={"content-type": "application/json",
                                             "user-agent": "JARVIS-pc_sync_agent/1"})
    with urllib.request.urlopen(pedido, timeout=limite_s + 15) as r:
        d = json.loads(r.read().decode("utf-8"))
    if not d.get("ok", True) or not str(d.get("texto", "")).strip():
        raise RuntimeError(d.get("erro") or "o JARVIS não respondeu")
    return str(d["texto"]).strip()


# =================================================================== SQLite
def gravar_lote(db: Path, itens: List[dict], pasta_audio: Optional[Path] = None) -> List[str]:
    """Grava o que a VPS respondeu sozinha. Devolve os ids gravados (os já
    gravados antes também contam: o ACK diz "podes apagar")."""
    db.parent.mkdir(parents=True, exist_ok=True)
    pasta_audio = pasta_audio or db.parent / "whatsapp_audio"
    ok: List[str] = []
    with closing(sqlite3.connect(db, timeout=10)) as con:
        con.executescript(SCHEMA_SYNC)
        for it in sorted(itens, key=lambda i: float(i.get("timestamp") or 0)):
            rid = str(it.get("id") or "")
            if not rid:
                continue
            if con.execute("SELECT 1 FROM whatsapp_sync WHERE id = ?", (rid,)).fetchone():
                ok.append(rid)
                continue
            ts = float(it.get("timestamp") or time.time())
            pergunta = str(it.get("transcript") or "").strip()
            resposta = str(it.get("ai_response") or "").strip()
            caminho_audio = None
            if it.get("audio_payload"):
                try:
                    pasta_audio.mkdir(parents=True, exist_ok=True)
                    p = pasta_audio / f"{datetime.fromtimestamp(ts):%Y%m%d-%H%M%S}-{rid[:12]}.ogg"
                    p.write_bytes(base64.b64decode(it["audio_payload"]))
                    caminho_audio = str(p)
                except Exception as exc:
                    log.warning("áudio de %s não gravado: %s", rid, exc)
            quando = datetime.fromtimestamp(ts).strftime("%d/%m %H:%M")
            with con:
                con.execute(
                    "INSERT INTO whatsapp_sync (id, chat_id, kind, transcript, ai_response, "
                    "answered_by, timestamp, audio_path, synced_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (rid, str(it.get("chat_id") or ""), it.get("kind"), pergunta, resposta,
                     it.get("answered_by") or "vps", ts, caminho_audio, time.time()))
                if pergunta:
                    con.execute("INSERT INTO turns (session_id, role, content, created_at) "
                                "VALUES (?,?,?,?)",
                                (SESSAO, "user", f"[WhatsApp {quando}, PC desligado] {pergunta}", ts))
                if resposta:
                    con.execute("INSERT INTO turns (session_id, role, content, created_at) "
                                "VALUES (?,?,?,?)",
                                (SESSAO, "assistant", resposta, ts + 0.001))
            ok.append(rid)
    return ok


# =================================================================== agente
class Agente:
    def __init__(self, cfg: dict, transcritor: Optional[Transcritor] = None,
                 jarvis: Optional[Callable[[str], str]] = None) -> None:
        self.cfg = cfg
        self.stt = transcritor or Transcritor(cfg["modelo"])
        self.jarvis = jarvis or (lambda t: perguntar_ao_jarvis(cfg["jarvis"], t))
        self.parar = asyncio.Event()
        self.ligado = False

    async def correr(self) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus

        espera = ESPERA_MIN_S
        while not self.parar.is_set():
            t0 = time.monotonic()
            try:
                async with connect(self.cfg["url"],
                                   additional_headers={"Authorization": f"Bearer {self.cfg['token']}"},
                                   max_size=64 * 2 ** 20, ping_interval=20, ping_timeout=20,
                                   open_timeout=15, user_agent_header="JARVIS-pc_sync_agent/1") as ws:
                    await self.sessao(ws)
            except InvalidStatus as exc:
                log.error("a VPS recusou a ligação (%s)", exc.response.status_code)
            except (OSError, asyncio.TimeoutError) as exc:
                log.warning("sem ligação à VPS: %s", exc)
            except Exception as exc:
                log.warning("ligação caiu: %s: %s", type(exc).__name__, exc)
            self.ligado = False
            if time.monotonic() - t0 > 60:
                espera = ESPERA_MIN_S          # esteve de pé: volta depressa
            atraso = espera * (0.8 + 0.4 * random.random())
            try:
                await asyncio.wait_for(self.parar.wait(), atraso)
            except asyncio.TimeoutError:
                pass
            espera = min(ESPERA_MAX_S, espera * 2)

    async def sessao(self, ws) -> None:
        envio = asyncio.Lock()

        async def enviar(obj: dict) -> None:
            async with envio:
                await ws.send(json.dumps(obj, ensure_ascii=False))

        await enviar({"type": "PC_ONLINE", "v": 1, "agent": "pc_sync_agent", "version": VERSAO,
                      "host": platform.node(), "gpu": "RTX 5060", "ts": time.time()})
        self.ligado = True
        log.info("ligado à VPS (%s)", self.cfg["url"])

        async def batimento():
            while True:
                await asyncio.sleep(HEARTBEAT_S)
                await enviar({"type": "HEARTBEAT", "ts": time.time()})

        tarefas = {asyncio.create_task(batimento())}
        try:
            async for bruto in ws:
                if isinstance(bruto, bytes):
                    continue
                try:
                    msg = json.loads(bruto)
                except ValueError:
                    continue
                tipo = msg.get("type")
                if tipo in ("AUDIO_EVENT", "TEXT_EVENT"):
                    t = asyncio.create_task(self.atender(msg, enviar))
                    tarefas.add(t)
                    t.add_done_callback(tarefas.discard)
                elif tipo == "SYNC_CACHE_BATCH":
                    itens = msg.get("items") or []
                    ids = await asyncio.to_thread(gravar_lote, self.cfg["db"], itens)
                    log.info("sincronizados %d de %d (faltam %s na VPS)", len(ids), len(itens),
                             msg.get("remaining"))
                    await enviar({"type": "SYNC_ACK", "v": 1, "batch_id": msg.get("batch_id"),
                                   "ids": ids})
                elif tipo == "SYNC_DONE":
                    log.info("sincronização concluída: %s registo(s)", msg.get("synced"))
        finally:
            for t in tarefas:
                t.cancel()

    async def atender(self, msg: dict, enviar) -> None:
        rid = msg.get("id")
        t0 = time.perf_counter()
        try:
            if msg.get("type") == "AUDIO_EVENT":
                audio = base64.b64decode(msg.get("audio_b64") or "")
                texto = await asyncio.to_thread(self.stt.transcrever, audio)
            else:
                texto = str(msg.get("text") or "").strip()
            t_stt = time.perf_counter() - t0
            if not texto:
                raise RuntimeError("áudio sem fala")
            resposta = await asyncio.to_thread(self.jarvis, texto)
            await enviar({"type": "REPLY", "v": 1, "id": rid, "ok": True, "transcript": texto,
                          "reply": resposta, "stt_ms": round(t_stt * 1000),
                          "total_ms": round((time.perf_counter() - t0) * 1000)})
            log.info("respondido %s em %.1f s (stt %.1f s)", rid, time.perf_counter() - t0, t_stt)
        except Exception as exc:
            log.warning("não consegui atender %s: %s", rid, exc)
            try:
                await enviar({"type": "REPLY", "v": 1, "id": rid, "ok": False,
                              "error": f"{type(exc).__name__}: {exc}"[:300]})
            except Exception:
                pass


async def principal() -> None:
    import signal

    cfg = configuracao()
    if not cfg["token"]:
        raise SystemExit("falta o token: CONTROLE_AGENT_TOKEN ou data/controle_agente.json")
    ag = Agente(cfg)
    laco = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            laco.add_signal_handler(s, ag.parar.set)
        except NotImplementedError:
            pass
    await ag.correr()


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("AGENTE_LOG", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(principal())
