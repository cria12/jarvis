"""Roteador VPS⇄PC dos áudios do WhatsApp (remoto/controle) e o controlo
remoto pcct (remoto/pcct): tudo com dublês — sem Evolution, Whisper, Redis
nem teclado reais."""
import base64
import sqlite3
import time
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from remoto.controle import pc_sync_agent as agente
from remoto.controle import vps_router as vr

DONO = "351912345678"
SEGREDO = "segredo-webhook"
TOKEN = "token-agente"


def _payload(msg_id="M1", numero=DONO, audio=b"OGG-falso", texto=None):
    msg = {"conversation": texto} if texto else {"audioMessage": {}, "base64": base64.b64encode(audio).decode()}
    return {"event": "messages.upsert", "instance": "exemplo", "apikey": "chave-inst",
            "data": {"key": {"remoteJid": f"{numero}@s.whatsapp.net", "fromMe": False, "id": msg_id},
                     "messageType": "conversation" if texto else "audioMessage", "message": msg}}


@pytest.fixture
def ambiente(monkeypatch):
    monkeypatch.setenv("ROUTER_WEBHOOK_SECRET", SEGREDO)
    monkeypatch.setenv("ROUTER_AGENT_TOKEN", TOKEN)
    enviados, transcritos = [], []

    async def enviar(inst, apikey, numero, texto):
        enviados.append((inst, apikey, numero, texto))
        return True

    async def baixar(*_a):
        return b""

    async def transcrever(audio, mime="audio/ogg"):
        transcritos.append(audio)
        return "que horas são"

    async def gerar(texto, ctx):
        return f"resposta da VPS a: {texto}"

    rt = vr.Roteador(vr.MemoriaStore(), enviar=enviar, baixar=baixar, transcrever=transcrever,
                     gerar=gerar, dono=DONO)
    with TestClient(vr.criar_app(rt)) as c:
        yield c, rt, enviados, transcritos


def _esperar(cond, s=3.0):
    fim = time.time() + s
    while time.time() < fim:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _pendentes(c, rt):
    return c.portal.call(rt.store.contar_pendentes)


def test_pc_desligado_a_vps_responde_e_guarda_para_sincronizar(ambiente):
    c, rt, enviados, transcritos = ambiente
    r = c.post(f"/webhook/whatsapp/{SEGREDO}", json=_payload())
    assert r.json()["pc_online"] is False
    assert _esperar(lambda: enviados)
    assert enviados[0][3] == "resposta da VPS a: que horas são"
    assert enviados[0][2] == DONO and enviados[0][1] == "chave-inst"
    assert transcritos == [b"OGG-falso"]
    assert _pendentes(c, rt) == 1
    rec = c.portal.call(rt.store.pendentes, 10)[0]
    assert rec["synced"] is False and rec["transcript"] == "que horas são"
    assert base64.b64decode(rec["audio_payload"]) == b"OGG-falso"

    # O PC arranca: PC_ONLINE -> lote -> ACK -> fila vazia.
    with c.websocket_connect("/ws/agent", headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
        ws.send_json({"type": "PC_ONLINE", "agent": "teste"})
        lote = ws.receive_json()
        assert lote["type"] == "SYNC_CACHE_BATCH" and len(lote["items"]) == 1
        assert lote["items"][0]["ai_response"].startswith("resposta da VPS")
        ws.send_json({"type": "SYNC_ACK", "batch_id": lote["batch_id"],
                      "ids": [i["id"] for i in lote["items"]]})
        fim = ws.receive_json()
        assert fim == {"type": "SYNC_DONE", "v": 1, "synced": 1, "remaining": 0}
    assert _pendentes(c, rt) == 0
    assert len(enviados) == 1          # a sincronização não reenvia nada ao WhatsApp


def test_sem_ack_a_fila_fica(ambiente, monkeypatch):
    c, rt, enviados, _ = ambiente
    c.post(f"/webhook/whatsapp/{SEGREDO}", json=_payload("M9"))
    assert _esperar(lambda: _pendentes(c, rt) == 1)
    with c.websocket_connect("/ws/agent", headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
        ws.send_json({"type": "PC_ONLINE"})
        lote = ws.receive_json()
        ws.send_json({"type": "SYNC_ACK", "batch_id": lote["batch_id"], "ids": []})
        assert ws.receive_json()["remaining"] == 1
    assert _pendentes(c, rt) == 1


def test_pc_ligado_atende_e_a_vps_so_entrega(ambiente):
    c, rt, enviados, transcritos = ambiente
    with c.websocket_connect("/ws/agent", headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
        ws.send_json({"type": "HEARTBEAT", "ts": 1})
        assert ws.receive_json()["type"] == "HEARTBEAT_ACK"
        assert rt.pc_online()
        assert c.post(f"/webhook/whatsapp/{SEGREDO}", json=_payload("M2")).json()["pc_online"]
        ev = ws.receive_json()
        assert ev["type"] == "AUDIO_EVENT" and ev["chat_id"] == DONO
        assert base64.b64decode(ev["audio_b64"]) == b"OGG-falso"
        ws.send_json({"type": "REPLY", "id": ev["id"], "ok": True,
                      "transcript": "liga a luz", "reply": "Luz ligada."})
        assert _esperar(lambda: enviados)
    assert enviados[0][3] == "Luz ligada."
    assert transcritos == []           # a VPS não transcreveu
    assert _pendentes(c, rt) == 0      # o PC já tem a conversa


def test_pc_falha_a_vps_assume(ambiente):
    c, rt, enviados, _ = ambiente
    with c.websocket_connect("/ws/agent", headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
        ws.send_json({"type": "HEARTBEAT", "ts": 1})
        ws.receive_json()
        c.post(f"/webhook/whatsapp/{SEGREDO}", json=_payload("M3"))
        ev = ws.receive_json()
        ws.send_json({"type": "REPLY", "id": ev["id"], "ok": False, "error": "JARVIS em baixo"})
        assert _esperar(lambda: enviados)
    assert enviados[0][3].startswith("resposta da VPS")
    assert _pendentes(c, rt) == 1


def test_seguranca_e_filtros(ambiente):
    c, rt, enviados, _ = ambiente
    assert c.post("/webhook/whatsapp/errado", json=_payload()).status_code == 404
    assert c.post(f"/webhook/whatsapp/{SEGREDO}", json=_payload("X1", numero="5511999999999")
                  ).json()["ignorado"] == "não é o dono"
    c.post(f"/webhook/whatsapp/{SEGREDO}", json=_payload("R1"))
    assert c.post(f"/webhook/whatsapp/{SEGREDO}", json=_payload("R1")).json()["ignorado"] == "repetido"
    with pytest.raises(Exception):
        with c.websocket_connect("/ws/agent", headers={"Authorization": "Bearer errado"}) as ws:
            ws.receive_json()
    assert c.get("/estado").status_code == 401
    assert c.get("/estado", headers={"Authorization": f"Bearer {TOKEN}"}).json()["ok"]


def test_texto_tambem_passa(ambiente):
    c, rt, enviados, transcritos = ambiente
    c.post(f"/webhook/whatsapp/{SEGREDO}", json=_payload("T1", texto="olá"))
    assert _esperar(lambda: enviados)
    assert enviados[0][3] == "resposta da VPS a: olá" and transcritos == []


def test_pc_grava_o_lote_no_historico_sem_repetir(tmp_path):
    db = tmp_path / "jarvis.db"
    itens = [{"id": "A", "chat_id": DONO, "kind": "audio", "transcript": "que dia é hoje",
              "ai_response": "Quarta-feira.", "timestamp": 1764100000.0,
              "audio_payload": base64.b64encode(b"ogg").decode(), "answered_by": "vps"}]
    assert agente.gravar_lote(db, itens) == ["A"]
    assert agente.gravar_lote(db, itens) == ["A"]          # repetido: confirma sem gravar
    with closing(sqlite3.connect(db)) as con:
        turnos = con.execute("SELECT session_id, role, content FROM turns ORDER BY id").fetchall()
        audio = con.execute("SELECT audio_path FROM whatsapp_sync").fetchone()[0]
    assert len(turnos) == 2 and turnos[0][0] == agente.SESSAO
    assert turnos[0][1] == "user" and "que dia é hoje" in turnos[0][2] and "WhatsApp" in turnos[0][2]
    assert turnos[1] == (agente.SESSAO, "assistant", "Quarta-feira.")
    assert open(audio, "rb").read() == b"ogg"


def test_pcct_teclas():
    from remoto.pcct import server

    assert server.combinacao(["ctrl", "C"]) == ["Control_L", "c"]
    assert server.combinacao(["alt", "Tab"]) == ["Alt_L", "Tab"]
    assert server.combinacao(["Super"]) == ["Super_L"]
    assert server.traduzir_tecla("Backspace") == "BackSpace"
    assert server.traduzir_tecla("Enter") == "Return"
    assert server.traduzir_tecla("ã") is None              # texto: vai por digitar


def test_pcct_eventos_viram_x11(monkeypatch):
    from remoto.pcct import server

    feito = []
    monkeypatch.setattr(server.x11, "mover", lambda x, y: feito.append(("mover", x, y)))
    monkeypatch.setattr(server.x11, "botao", lambda b, baixo: feito.append(("botao", b, baixo)))
    monkeypatch.setattr(server.x11, "teclar_keysyms", lambda n: feito.append(("teclas", list(n))))
    monkeypatch.setattr(server.x11, "digitar", lambda t, quebra_com_shift=True: feito.append(("texto", t)))
    s = server.Sessao.__new__(server.Sessao)
    s.mons = [{"i": 0, "x": 0, "y": 0, "w": 3840, "h": 1080},
              {"i": 1, "x": 0, "y": 0, "w": 1920, "h": 1080},
              {"i": 2, "x": 1920, "y": 0, "w": 1920, "h": 1080}]
    s.monitor, s.botoes, s.scroll_x, s.scroll_y = 2, set(), 0.0, 0.0
    s.aplicar({"type": "mousemove", "x": 0.5, "y": 1.0})
    assert feito[-1] == ("mover", 1920 + 960, 1079)        # 2.º monitor, sem sair do ecrã
    s.aplicar({"type": "click", "button": "right"})
    assert feito[-2:] == [("botao", 3, True), ("botao", 3, False)]
    s.aplicar({"type": "scroll", "deltaY": 100})
    assert [f for f in feito if f[:2] == ("botao", 5)] == [("botao", 5, True), ("botao", 5, False)] * 2
    s.aplicar({"type": "keydown", "key": "é"})
    s.aplicar({"type": "keydown", "key": "Enter"})
    s.aplicar({"type": "combo", "keys": ["ctrl", "v"]})
    assert feito[-3:] == [("texto", "é"), ("teclas", ["Return"]), ("teclas", ["Control_L", "v"])]
    s.aplicar({"type": "mousedown", "button": "left"})
    s.largar_tudo()
    assert feito[-1] == ("botao", 1, False)


def test_pcct_qualidade_automatica_desce_e_volta():
    from remoto.pcct import server

    a = server.Adaptador(70, 1280)
    t = 0.0
    for _ in range(20):                  # rede lenta: qualidade primeiro, depois largura
        t += 1.1
        a.medir(600, agora=t)
    assert a.q == server.QUALIDADE_MIN and a.w < 1280
    for _ in range(60):                  # rede boa: volta ao que o utilizador pediu
        t += 1.1
        a.medir(40, agora=t)
    assert (a.q, a.w) == (70, 1280)
    a.pedir(50, 1024)                    # o utilizador baixa: nunca passa do pedido
    assert (a.q, a.w) == (50, 1024)


def test_pcct_acoes(monkeypatch):
    import asyncio
    import json as _json

    from remoto.pcct import server

    enviados = []

    class WS:
        async def send(self, m):
            enviados.append(_json.loads(m))

    monkeypatch.setattr(server, "ler_clipboard", lambda: "olá do PC")
    monkeypatch.setattr(server, "perguntar_ao_jarvis", lambda t: f"resposta a {t}")
    monkeypatch.setattr(server, "media", lambda a: {"type": "media", "volume": 40, "mudo": False})

    async def correr():
        for ev in ({"type": "clip_get", "id": 1}, {"type": "jarvis", "text": "que horas são", "id": 2},
                   {"type": "media", "action": "vol_up", "id": 3}, {"type": "jarvis", "text": " ", "id": 4}):
            await server._acao(WS(), ev)

    asyncio.run(correr())
    assert enviados[0] == {"type": "clip", "text": "olá do PC", "ok": True, "id": 1}
    assert enviados[1]["text"] == "resposta a que horas são"
    assert enviados[2]["volume"] == 40
    assert enviados[3]["type"] == "erro" and enviados[3]["para"] == "jarvis"


def test_pcct_ficheiros_da_app_existem():
    from remoto.pcct import server

    for nome, _tipo in server.ESTATICOS.values():
        assert (server.AQUI / nome).is_file(), nome
    html = server.PAGINA.read_text(encoding="utf-8")
    assert 'rel="manifest"' in html and 'id="acts"' in html


def _ler_mensagem(msg):
    """Desfaz o formato binário do pcct: (flags, largura, altura, [(x, y, w, h, jpeg)])."""
    from remoto.pcct import server
    _, versao, flags, fw, fh, n = server.CABECALHO.unpack_from(msg, 0)
    assert versao == 1
    o, out = server.CABECALHO.size, []
    for _ in range(n):
        x, y, w, h, ln = server.REMENDO.unpack_from(msg, o)
        o += server.REMENDO.size
        out.append((x, y, w, h, msg[o:o + ln]))
        o += ln
    assert o == len(msg)
    return flags, fw, fh, out


def test_pcct_so_manda_o_que_mudou():
    import io

    import numpy as np
    from PIL import Image
    from remoto.pcct import server

    w, h = 640, 360
    a = np.zeros((h, w, 4), np.uint8)
    a[..., 3] = 255
    b = a.copy()
    b[100:120, 200:260, :3] = 200            # um "cursor de texto" a piscar
    b[300:310, 10:20, 1] = 90
    zonas = server.zonas_mudadas(b.tobytes(), a.tobytes(), w, h)
    assert zonas == [(200, 100, 260, 120), (10, 300, 20, 310)]
    assert server.zonas_mudadas(a.tobytes(), a.tobytes(), w, h) == []

    # Tamanho nativo: remendos alinhados a 16 px e muito mais pequenos que o ecrã.
    flags, fw, fh, rem = _ler_mensagem(server.codificar(b.tobytes(), w, h, zonas, 1920, 70, False))
    assert (flags, fw, fh) == (0, w, h)
    for x, y, rw, rh, jpg in rem:
        assert x % 16 == 0 and y % 16 == 0
        im = Image.open(io.BytesIO(jpg))
        assert im.size == (rw, rh)
    x, y, rw, rh, jpg = rem[0]
    px = np.asarray(Image.open(io.BytesIO(jpg)).convert("RGB"))
    assert abs(int(px[110 - y, 230 - x, 0]) - 200) < 25    # BGRX -> cores certas

    # Reduzido a metade, o ecrã inteiro parte-se em faixas que cobrem tudo.
    flags, fw, fh, rem = _ler_mensagem(
        server.codificar(b.tobytes(), w, h, [(0, 0, w, h)], 320, 60, True))
    assert (flags, fw, fh) == (1, 320, 180)
    assert sum(r[3] for r in rem) == 180 and all(r[2] == 320 for r in rem)


def test_pcct_janela_cresce_e_encolhe():
    from remoto.pcct import server

    j = server.Janela()
    t = 0.0
    for _ in range(40):                       # rede rápida e cheia: abre a janela
        t += 0.3
        j.medir(40, True, t)
    assert j.n == server.EM_VOO_MAX
    for _ in range(40):                       # imagens a fazer fila: fecha
        t += 0.3
        j.medir(600, False, t)
    assert j.n == 1


def test_pcct_refina_a_zona_que_mexeu():
    from remoto.pcct import server

    cap = server.Captura()
    try:
        import numpy as np
        w, h = 320, 240
        cap._ultimo = np.zeros((h, w, 4), np.uint8).tobytes()
        cap._tam = (w, h, 1, w)
        cap._sujar([(30, 40, 50, 60)])
        cap._sujar([(100, 10, 120, 20)])
        flags, fw, fh, rem = _ler_mensagem(cap.refinar(1920, 90))
        assert flags == 0 and rem[0][:2] == (16, 0)
        assert cap.sujo is None and cap.refinar(1920, 90) is None
    finally:
        cap.fechar()


def test_pcct_mudar_a_largura_manda_o_ecra_inteiro():
    """Regressão: a qualidade automática baixava a largura, a página recomeçava
    a imagem nesse tamanho e só recebia remendos -> ecrã preto com borrões."""
    import types

    import numpy as np
    from remoto.pcct import server

    w, h = 640, 360
    ecra = np.zeros((h, w, 4), np.uint8)

    class FalsoMss:
        monitors = [{"left": 0, "top": 0, "width": w, "height": h}] * 2

        def grab(self, mon):
            return types.SimpleNamespace(size=(w, h), raw=bytearray(ecra.tobytes()))

        def close(self):
            pass

    cap = server.Captura()
    cap._mss = FalsoMss()
    try:
        flags, fw, _, _ = _ler_mensagem(cap.imagem(1, 1920, 60, False))
        assert (flags, fw) == (1, w)
        ecra[10:20, 10:20] = 255
        flags, _, _, rem = _ler_mensagem(cap.imagem(1, 1920, 60, False))
        assert flags == 0 and len(rem) == 1               # só o remendo
        ecra[30:40, 30:40] = 255
        flags, fw, fh, rem = _ler_mensagem(cap.imagem(1, 320, 50, False))
        assert (flags, fw, fh) == (1, 320, 180)            # largura nova: ecrã inteiro
        assert sum(r[3] for r in rem) == 180
        assert cap.imagem(1, 320, 50, False) is None       # e depois volta a ser só o que muda
        _, fw, _, _ = _ler_mensagem(cap.refinar(1920, 90))
        assert fw == 320                                  # a nitidez vem na largura atual
    finally:
        cap.fechar()
