"""O JARVIS no WhatsApp (core/canal_whatsapp.py + /api/whatsapp/<segredo>).

Pedido de 09/10: falar com o JARVIS pelo número da Exemplo, de graça, e só o
número do dono. Nenhum teste fala com a Evolution a sério: os envios são
gravados por dublês.
"""
from __future__ import annotations

import time

import pytest

from core.canal_whatsapp import (AVISO_CHAMADA, DONO_PADRAO, Vistos, e_do_dono,
                                 extrair)
from tests.test_ponte import _um_so_loop
from tests.test_remoto import cliente  # noqa: F401  (fixture)

DONO_JID = "351912345678@s.whatsapp.net"


def _msg(texto=None, jid=DONO_JID, from_me=False, audio=False, extra_key=None,
         msg_id="ABC1", evento="messages.upsert"):
    chave = {"remoteJid": jid, "fromMe": from_me, "id": msg_id}
    chave.update(extra_key or {})
    mensagem = {"audioMessage": {"seconds": 3}, "base64": "T0dHUw=="} if audio \
        else {"conversation": texto}
    return {"event": evento, "instance": "exemplo", "apikey": "chave-da-instancia",
            "data": {"key": chave, "pushName": "Tiago", "message": mensagem,
                     "messageType": "audioMessage" if audio else "conversation"}}


# ------------------------------------------------------------- ler o webhook
def test_texto_do_dono():
    e = extrair(_msg("que horas são?"))
    assert (e.tipo, e.numero, e.texto) == ("texto", "351912345678", "que horas são?")
    assert e.instancia == "exemplo" and e.apikey == "chave-da-instancia"


def test_numero_anonimo_lid_usa_o_numero_verdadeiro():
    """O WhatsApp passou a mandar "…@lid" no remoteJid; o número vem ao lado."""
    e = extrair(_msg("oi", jid="123456789012345@lid",
                     extra_key={"remoteJidAlt": DONO_JID}))
    assert e.numero == "351912345678"


def test_audio_com_base64():
    e = extrair(_msg(audio=True))
    assert e.tipo == "audio" and e.audio_base64 == "T0dHUw=="


def test_reencaminhado_pelo_n8n_vem_embrulhado_em_body():
    assert extrair({"body": _msg("oi")}).texto == "oi"


@pytest.mark.parametrize("payload", [
    _msg("oi grupo", jid="1203630@g.us"),
    _msg("estado", jid="status@broadcast"),
    {"event": "connection.update", "data": {"state": "open"}},
    "não é json",
])
def test_o_que_nao_interessa_e_ignorado(payload):
    e = extrair(payload)
    assert e is None or e.tipo == "outro"


def test_chamada():
    e = extrair({"event": "call", "instance": "exemplo", "apikey": "k",
                 "data": {"id": "C1", "from": DONO_JID, "status": "offer"}})
    assert e.tipo == "chamada" and e.numero == "351912345678"


@pytest.mark.parametrize("numero,dono", [
    ("351912345678", True), ("+351 912345678", True), ("912345678", True),
    ("351912345716", False), ("5511912345678", False), ("", False),
])
def test_so_o_dono(numero, dono):
    assert e_do_dono(numero, DONO_PADRAO) is dono


def test_o_mesmo_id_so_e_tratado_uma_vez():
    v = Vistos()
    assert v.novo("X") and not v.novo("X") and v.novo("Y")


# ------------------------------------------------------------- a rota
@pytest.fixture
def canal(cliente, monkeypatch):  # noqa: F811
    http, app_mod = cliente
    from adapters import evolution

    enviados = []
    monkeypatch.setattr(evolution, "enviar_texto",
                        lambda inst, chave, num, txt: enviados.append(("texto", num, txt)) or True)
    monkeypatch.setattr(evolution, "enviar_audio",
                        lambda inst, chave, num, wav: enviados.append(("audio", num, wav)) or True)
    monkeypatch.setattr(evolution, "marcar_a_gravar", lambda *a: None)
    monkeypatch.setattr(evolution, "baixar_midia", lambda *a: b"")
    app_mod._whatsapp_vistos = None
    segredo = app_mod.segredo_whatsapp(app_mod._pasta_dados())
    return http, app_mod, enviados, f"/api/whatsapp/{segredo}"


def _esperar(lista, n=1, prazo=3.0):
    fim = time.time() + prazo
    while time.time() < fim and len(lista) < n:
        time.sleep(0.02)
    return lista


def test_segredo_errado_e_recusado(canal):
    http, _, enviados, _ = canal
    r = http.post("/api/whatsapp/errado", json=_msg("oi"))
    assert r.status_code == 401 and enviados == []


def test_mensagem_do_dono_e_respondida(canal):
    http, app_mod, enviados, rota = canal
    with _um_so_loop(http, app_mod):
        assert http.post(rota, json=_msg("que horas são?")).json()["ok"]
        _esperar(enviados)
    assert enviados == [("texto", "351912345678", "🤖 são vinte e duas horas")]
    assert app_mod._loop_voz.recebidos[0][0] == "que horas são?"


def test_cliente_do_numero_nunca_chega_ao_jarvis(canal):
    """O número é de um negócio: "o que sabes do Tiago?" de um cliente não
    pode chegar ao assistente pessoal."""
    http, app_mod, enviados, rota = canal
    with _um_so_loop(http, app_mod):
        r = http.post(rota, json=_msg("abre os arquivos", jid="351911111111@s.whatsapp.net"))
        time.sleep(0.2)
    assert r.json().get("ignorado") and enviados == []
    assert app_mod._loop_voz.recebidos == []


def test_audio_do_dono_volta_em_audio(canal, monkeypatch):
    http, app_mod, enviados, rota = canal

    class Ouvir:
        def transcrever(self, bruto):
            assert bruto == b"OGGS"
            return "que horas são?"

    class Falar:
        def falar(self, texto):
            return b"RIFF-wav-" + texto.encode()

    monkeypatch.setattr(app_mod, "_voz_do_servidor", lambda: (Ouvir(), Falar()))
    with _um_so_loop(http, app_mod):
        http.post(rota, json=_msg(audio=True))
        _esperar(enviados)
    assert enviados[0][0] == "audio" and enviados[0][2].startswith(b"RIFF-wav-")


def test_chamada_do_dono_pede_um_audio_e_a_de_outros_nao(canal):
    http, app_mod, enviados, rota = canal
    chamada = {"event": "call", "instance": "exemplo", "apikey": "k",
               "data": {"id": "C1", "from": DONO_JID}}
    estranho = {"event": "call", "instance": "exemplo", "apikey": "k",
                "data": {"id": "C2", "from": "351911111111@s.whatsapp.net"}}
    with _um_so_loop(http, app_mod):
        http.post(rota, json=estranho)
        http.post(rota, json=chamada)
        _esperar(enviados)
    assert enviados == [("texto", "351912345678", "🤖 " + AVISO_CHAMADA)]


def test_webhook_repetido_nao_responde_duas_vezes(canal):
    http, app_mod, enviados, rota = canal
    with _um_so_loop(http, app_mod):
        http.post(rota, json=_msg("oi", msg_id="MESMO"))
        r = http.post(rota, json=_msg("oi", msg_id="MESMO"))
        _esperar(enviados)
        time.sleep(0.2)
    assert r.json().get("repetido") and len(enviados) == 1


def test_lembrete_chega_ao_whatsapp_pelo_canal_guardado(canal):
    http, app_mod, enviados, rota = canal
    with _um_so_loop(http, app_mod):
        http.post(rota, json=_msg("oi", msg_id="G1"))
        _esperar(enviados)
    assert app_mod.avisar_no_whatsapp("⏰ Lembrete: beber água")
    assert enviados[-1] == ("texto", "351912345678", "⏰ Lembrete: beber água")


def test_lembrete_que_toca_chama_o_aviso(tmp_path, monkeypatch):
    from tests.test_voice_loop import montar_loop

    loop, _ = montar_loop(tmp_path, [], monkeypatch)
    avisos = []
    loop.avisar = avisos.append
    monkeypatch.setattr(loop, "processar_texto", lambda *a, **k: True)
    loop._executar_agendada("lembrete: beber água", True)
    loop._executar_agendada("faça o resumo do dia", True)
    assert avisos == ["⏰ Lembrete: beber água"]


def test_lembrete_do_pc_vai_ao_whatsapp_pela_ponte(tmp_path):
    """No PC não há Evolution: o aviso segue pela ponte e a VPS manda-o."""
    import json as _json

    from interfaces.ponte import TIPO_WHATSAPP, Ponte

    class _Ws:
        def __init__(self):
            self.enviados = []

        def send(self, texto):
            self.enviados.append(_json.loads(texto))

    p = Ponte(tmp_path)
    assert p.avisar_no_whatsapp("⏰ Lembrete: beber água") is False   # sem ponte
    p._ws = _Ws()
    assert p.avisar_no_whatsapp("⏰ Lembrete: beber água")
    assert p._ws.enviados == [{"tipo": TIPO_WHATSAPP, "texto": "⏰ Lembrete: beber água"}]


def test_a_vps_manda_ao_whatsapp_o_aviso_do_pc(canal, monkeypatch):
    import asyncio

    http, app_mod, enviados, rota = canal
    with _um_so_loop(http, app_mod):
        http.post(rota, json=_msg("oi", msg_id="G2"))      # guarda o canal
        _esperar(enviados)
    asyncio.run(app_mod._aviso_do_pc({"tipo": "whatsapp", "texto": "⏰ Lembrete: sair"}))
    assert enviados[-1] == ("texto", "351912345678", "⏰ Lembrete: sair")



def test_numero_pessoal_so_a_conversa_consigo_mesmo():
    """09/10: a Evolution ficou no número PESSOAL do dono. Fala-se com o
    JARVIS na conversa "Tu"; o eco das respostas dele não é ordem nova."""
    from core.canal_whatsapp import MARCA, deve_responder

    eu = _msg("que horas são?", from_me=True)
    assert deve_responder(extrair(eu), DONO_PADRAO)
    para_amigo = _msg("bora jantar?", jid="351911111111@s.whatsapp.net", from_me=True)
    assert not deve_responder(extrair(para_amigo), DONO_PADRAO)
    do_amigo = _msg("oi", jid="351911111111@s.whatsapp.net")
    assert not deve_responder(extrair(do_amigo), DONO_PADRAO)
    eco = _msg(MARCA + "São 19 horas.", from_me=True, msg_id="R1")
    assert not deve_responder(extrair(eco), DONO_PADRAO)
    assert not deve_responder(extrair(_msg("x", from_me=True, msg_id="R2")), DONO_PADRAO,
                              ja_enviada=lambda i: i == "R2")
    audio_dele = _msg(audio=True, from_me=True, msg_id="A1")
    assert not deve_responder(extrair(audio_dele), DONO_PADRAO, a_falar_ate=10, agora=5)


def test_webhook_by_events_acrescenta_o_evento_ao_caminho(canal):
    """Evolution com "Webhook by Events": POST <url>/messages-upsert."""
    http, app_mod, enviados, rota = canal
    with _um_so_loop(http, app_mod):
        r = http.post(rota + "/messages-upsert", json=_msg("que horas são?", msg_id="E1"))
        _esperar(enviados)
    assert r.status_code == 200 and enviados


def test_diagnostico_diz_porque_sem_mostrar_conversas(canal):
    http, app_mod, enviados, rota = canal
    app_mod._whatsapp_diagnostico.clear()
    with _um_so_loop(http, app_mod):
        http.post(rota, json=_msg("segredo do amigo", jid="351911111111@s.whatsapp.net"))
        http.post(rota, json=_msg("oi", msg_id="D1"))
        _esperar(enviados)
    d = http.get("/api/whatsapp-diagnostico",
                 headers={"x-jarvis-token": "token-de-teste"}).json()
    decisoes = [w["decisao"] for w in d["webhooks"]]
    assert decisoes == ["não é o dono", "a responder"]
    assert "segredo do amigo" not in str(d) and "351911111111" not in str(d)


def test_conversa_tu_so_com_lid_e_do_dono(canal, monkeypatch):
    """10/10: no número pessoal, a conversa "Tu" chega com remoteJid
    "<id>@lid" e nada mais. O id do dono pergunta-se à Evolution."""
    http, app_mod, enviados, rota = canal
    from adapters import evolution

    perguntas = []
    monkeypatch.setattr(evolution, "lid_do_numero",
                        lambda inst, chave, num: perguntas.append(num) or "111222333444560")
    app_mod._whatsapp_lid_dono.clear()
    with _um_so_loop(http, app_mod):
        http.post(rota, json=_msg("que horas são?", jid="111222333444560@lid",
                                  from_me=True, msg_id="L1"))
        _esperar(enviados)
        r = http.post(rota, json=_msg("oi", jid="999888777666555@lid",
                                      from_me=True, msg_id="L2"))
        time.sleep(0.2)
    # A resposta volta pelo mesmo @lid: pelo número, o iPhone mostrava
    # "A aguardar mensagem" durante 3 minutos.
    assert enviados == [("texto", "111222333444560@lid", "🤖 são vinte e duas horas")]
    assert r.json().get("ignorado")                 # o @lid de outra pessoa
    assert perguntas == ["351912345678"]           # perguntado uma vez só


def test_lid_sem_resposta_da_evolution_nao_passa_por_dono(canal, monkeypatch):
    http, app_mod, enviados, rota = canal
    from adapters import evolution

    monkeypatch.setattr(evolution, "lid_do_numero", lambda *a: "")
    app_mod._whatsapp_lid_dono.clear()
    with _um_so_loop(http, app_mod):
        r = http.post(rota, json=_msg("oi", jid="111222333444560@lid",
                                      from_me=True, msg_id="L3"))
        time.sleep(0.2)
    assert r.json().get("ignorado") and enviados == []


def test_extrair_guarda_o_lid_so_quando_nao_ha_numero():
    assert extrair(_msg("oi", jid="111222333444560@lid")).lid == "111222333444560"
    com_numero = extrair(_msg("oi", jid="111222333444560@lid",
                              extra_key={"remoteJidAlt": DONO_JID}))
    assert com_numero.lid == "" and com_numero.numero == "351912345678"


def test_evolution_recusa_o_lid_e_a_resposta_vai_pelo_numero(canal, monkeypatch):
    http, app_mod, enviados, rota = canal
    from adapters import evolution

    monkeypatch.setattr(evolution, "lid_do_numero", lambda *a: "111222333444560")
    monkeypatch.setattr(evolution, "enviar_texto",
                        lambda inst, chave, num, txt: enviados.append(num) or "@lid" not in num)
    app_mod._whatsapp_lid_dono.clear()
    with _um_so_loop(http, app_mod):
        http.post(rota, json=_msg("que horas são?", jid="111222333444560@lid",
                                  from_me=True, msg_id="L4"))
        _esperar(enviados, 2)
    assert enviados == ["111222333444560@lid", "351912345678"]
    assert app_mod.avisar_no_whatsapp("⏰ Lembrete: sair")   # o lid ficou guardado
    assert enviados[-2:] == ["111222333444560@lid", "351912345678"]


# ------------------------------------------------- mensagens para outras pessoas
def _vps_com_canal(app_mod, monkeypatch, contatos):
    import json as _json

    from core.mensagens import ARQUIVO_CONTATOS

    pasta = app_mod._pasta_dados()
    (pasta / app_mod.ARQUIVO_CANAL_WHATSAPP).write_text(
        _json.dumps({"instancia": "cli-2", "apikey": "k", "lid": ""}), encoding="utf-8")
    (pasta / ARQUIVO_CONTATOS).write_text(_json.dumps({"contatos": contatos}),
                                          encoding="utf-8")
    monkeypatch.setattr(app_mod, "_sou_a_vps", lambda: True)
    app_mod._mensageiro_vps = None


def test_mensagem_ao_papai_sai_pela_evolution_com_confirmacao(canal, monkeypatch):
    """10/10: pelo WhatsApp, "manda mensagem ao Papai" ia ao PC, que dizia
    "enviada" depois de um Enter no WhatsApp Desktop — e nada saía."""
    import asyncio

    http, app_mod, enviados, rota = canal
    _vps_com_canal(app_mod, monkeypatch, [
        {"nome": "Papai", "numero": "351929078227", "apelidos": ["Rui", "Irã"]}])

    def atender(t):
        return asyncio.run(app_mod._atender(t, False, True, 10.0))["texto"]

    assert atender("Jarvis, envia uma mensagem para Irã dizendo que chego às 8") == \
        "Vou mandar para Papai: Chego às 8. Confirma?"
    assert enviados == []                                # nada sai sem o "sim"
    assert atender("sim") == "Mensagem enviada para Papai."
    assert enviados == [("texto", "351929078227", "Chego às 8.")]


def test_mensagem_por_passos_e_cancelar(canal, monkeypatch):
    import asyncio

    http, app_mod, enviados, rota = canal
    _vps_com_canal(app_mod, monkeypatch, [
        {"nome": "Papai", "numero": "351929078227", "apelidos": []}])

    def atender(t):
        return asyncio.run(app_mod._atender(t, False, True, 10.0))["texto"]

    assert atender("mande uma mensagem para papai") == "Qual é a mensagem para Papai?"
    assert atender("67").endswith("Confirma?")
    assert atender("não") == "Cancelado, não mandei nada."
    assert enviados == []


def test_contacto_desconhecido_nao_envia(canal, monkeypatch):
    import asyncio

    http, app_mod, enviados, rota = canal
    _vps_com_canal(app_mod, monkeypatch, [])
    r = asyncio.run(app_mod._atender("mensagem para o Zé: oi", False, True, 10.0))
    assert r["texto"].startswith("Não tenho o contacto Zé") and enviados == []


def test_sem_whatsapp_na_vps_a_mensagem_nao_e_tratada_la(canal, monkeypatch):
    http, app_mod, enviados, rota = canal
    monkeypatch.setattr(app_mod, "_sou_a_vps", lambda: True)
    (app_mod._pasta_dados() / app_mod.ARQUIVO_CANAL_WHATSAPP).unlink(missing_ok=True)
    assert app_mod._mensagem_na_vps("mensagem para o Papai: oi") is None


def test_a_agenda_do_pc_chega_a_vps(canal, tmp_path):
    import asyncio
    import json as _json

    from core.mensagens import ARQUIVO_CONTATOS, Contatos
    from interfaces.ponte import TIPO_CONTATOS, Ponte

    http, app_mod, enviados, rota = canal
    (tmp_path / ARQUIVO_CONTATOS).write_text(_json.dumps({"contatos": [
        {"nome": "Papai", "numero": "351929078227", "apelidos": ["Rui"]},
        {"nome": "Sem número", "numero": ""}]}), encoding="utf-8")

    class _Ws:
        def __init__(self):
            self.enviados = []

        def send(self, texto):
            self.enviados.append(_json.loads(texto))

    ws = _Ws()
    Ponte(tmp_path)._enviar_contatos(ws)
    assert ws.enviados[0]["tipo"] == TIPO_CONTATOS
    asyncio.run(app_mod._aviso_do_pc(ws.enviados[0]))
    agenda = Contatos(app_mod._pasta_dados() / ARQUIVO_CONTATOS)
    assert [(c.nome, c.numero) for c in agenda.lista] == [("Papai", "351929078227")]
    assert agenda.achar("Rui")[0].nome == "Papai"


@pytest.mark.parametrize("frase,destino,corpo", [
    ("Mande uma mensagem para papai falando 67", "papai", "67"),
    ("mensagem para a mãe com a mensagem estou a chegar", "mãe", "estou a chegar"),
    ("envia uma mensagem para Irã dizendo que se atrasa", "Irã", "se atrasa"),
])
def test_onde_acaba_o_nome_e_comeca_o_recado(frase, destino, corpo):
    from core.mensagens import detectar

    assert detectar(frase) == ("iniciar", destino, corpo)
