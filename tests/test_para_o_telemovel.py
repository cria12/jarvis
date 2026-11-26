"""Mandar para o telemóvel do dono (core/para_o_telemovel.py).

Pedido de 18/10, do vídeo: "Pinging the quickest route to your phone now".
Nenhum teste manda nada a sério: o `avisar` (ponte -> VPS -> WhatsApp) é
sempre um dublê que só grava, e não há rede.
"""
from __future__ import annotations

import time

import pytest

from core import iphone, mensagens
from core.generator import remover_vocativo
from core.para_o_telemovel import (LIMITE_MENSAGEM, SEM_LIGACAO, ParaOTelemovel,
                                   Pedido, detectar, e_o_proprio_telemovel,
                                   link_rota, link_rota_google)
from core.tools import detectar_agendamento, pedido_do_pc


def _detectar(fala):
    # O assistente tira o "Jarvis," antes de qualquer detector.
    return detectar(remover_vocativo(fala))


# ------------------------------------------------------------------ detecção
@pytest.mark.parametrize("fala,tipo,destino", [
    ("Jarvis, manda a rota para o Continente para o meu telemóvel", "rota", "Continente"),
    ("manda a rota pro Continente pro meu celular", "rota", "Continente"),
    ("manda a rota até ao Pingo Doce para o meu iPhone.", "rota", "Pingo Doce"),
    ("me manda a rota mais rápida para o aeroporto no meu celular", "rota", "aeroporto"),
    ("podes mandar a rota para o Continente para o meu telemóvel?", "rota", "Continente"),
    ("manda a rota para o Continente no meu WhatsApp", "rota", "Continente"),
    ("manda para o meu celular o endereço do Continente", "endereco", "Continente"),
    ("manda para o meu celular o endereço de Rua Augusta 10, Lisboa", "endereco",
     "Rua Augusta 10, Lisboa"),
    ("manda isto para o telemóvel", "isto", ""),
    ("Jarvis, manda isso pro meu celular", "isto", ""),
    ("manda a resposta para o meu iPhone", "isto", ""),
    ("manda este link para o celular", "link", ""),
    ("envia-me o resumo no WhatsApp", "resumo", ""),
    ("me envia o resumo do dia no zap", "resumo", ""),
])
def test_pedidos_para_o_proprio_telemovel(fala, tipo, destino):
    p = _detectar(fala)
    assert p is not None and p.tipo == tipo and p.destino == destino


@pytest.mark.parametrize("fala,texto", [
    ("manda para o meu telemóvel: comprar pão e leite", "comprar pão e leite"),
    # Depois dos dois pontos é texto livre: "isto" ali não é "a última resposta".
    ("manda para o meu telemóvel: isto é um teste", "isto é um teste"),
    ("manda para o meu celular a dizer que tenho reunião às 3", "que tenho reunião às 3"),
    ("manda um whatsapp para mim: compra pão", "compra pão"),
    ("manda uma mensagem para o meu telemóvel: oi", "oi"),
])
def test_texto_livre(fala, texto):
    assert _detectar(fala) == Pedido("texto", texto=texto)


def test_a_frase_fala_com_artigo_e_o_link_leva_so_o_nome():
    p = _detectar("manda a rota pro Continente pro meu celular")
    assert p.falado == "o Continente"
    p = _detectar("manda a rota até à praia da Aveiro para o meu telemóvel")
    assert (p.destino, p.falado) == ("praia da Aveiro", "a praia da Aveiro")


# ---------------------------------------- a fronteira com core/mensagens.py
@pytest.mark.parametrize("fala", [
    "manda uma mensagem para o Papai",
    "manda mensagem pro Papai dizendo que chego tarde",
    "manda mensagem no WhatsApp para o Papai",
    "manda um zap pro Papai: olá",
    "Jarvis, envia uma mensagem para o Papai: estou a chegar",
])
def test_mensagem_para_outra_pessoa_nao_e_para_o_telemovel(fala):
    """O mesmo verbo, outro destinatário: é do Mensageiro, com confirmação."""
    ordem = remover_vocativo(fala)
    assert detectar(ordem) is None
    cmd = mensagens.detectar(ordem)
    assert cmd is not None and cmd[0] == "iniciar" and cmd[1] == "Papai"


@pytest.mark.parametrize("fala", [
    "manda para o Papai no WhatsApp: olá",            # o WhatsApp é o canal
    "manda o endereço do Continente para o Papai no WhatsApp",
    "manda a rota para o Continente para o Papai no WhatsApp",
    "manda isso para o celular do Papai",             # o telemóvel de outro
    "manda isso",                                     # sem destino nenhum
    "manda a rota para o Continente",
    "abre o Spotify no iPhone",
])
def test_terceiros_e_pedidos_sem_o_proprio_telemovel_nao_casam(fala):
    assert _detectar(fala) is None


@pytest.mark.parametrize("fala", [
    "manda a rota para o Continente para o meu telemóvel",
    "manda isto para o telemóvel",
    "manda uma mensagem para o meu telemóvel: oi",
    "manda um whatsapp para mim: compra pão",
    "envia-me o resumo no WhatsApp",
    "manda este link para o celular",
])
def test_o_mensageiro_nao_procura_um_contacto_chamado_meu_telemovel(fala):
    """O outro lado da fronteira: nem no PC nem na VPS (_mensagem_na_vps)
    estas frases viram "Não tenho o contacto meu telemóvel"."""
    assert mensagens.detectar(remover_vocativo(fala)) is None


@pytest.mark.parametrize("fala", [
    "Jarvis, manda a rota para o Continente para o meu telemóvel",
    "manda isto para o telemóvel",
    "manda para o meu telemóvel: comprar pão",
    "envia-me o resumo no WhatsApp",
    "manda este link para o celular",
    "manda para o meu celular o endereço do Continente",
])
def test_a_vps_sem_o_pc_nao_recusa_nem_desvia(fala):
    """Na VPS sem ponte, `_atender` recusa o que é do PC e manda ao iPhone o
    que é do iPhone. Mandar para o telemóvel não é nenhum dos dois: segue
    para o assistente da VPS, que manda direto pela Evolution."""
    assert pedido_do_pc(fala) is None
    assert iphone.detectar(fala) is None
    assert detectar_agendamento(remover_vocativo(fala)) is None


@pytest.mark.parametrize("destino,proprio", [
    ("meu telemóvel", True), ("o meu celular", True), ("mim", True),
    ("meu iPhone", True), ("telemovel", True), ("meu WhatsApp", True),
    ("Papai", False), ("Tiago", False), ("telefone 912345678", False),
])
def test_e_o_proprio_telemovel(destino, proprio):
    assert e_o_proprio_telemovel(destino) is proprio


# --------------------------------------------------------------------- links
def test_links_de_rota_abrem_no_iphone_e_vem_codificados():
    assert link_rota("Continente") == "https://maps.apple.com/?daddr=Continente"
    assert link_rota("Rua Augusta 10, Lisboa") == \
        "https://maps.apple.com/?daddr=Rua%20Augusta%2010%2C%20Lisboa"
    assert link_rota_google("Pingo Doce & Cia") == \
        "https://www.google.com/maps/dir/?api=1&destination=Pingo%20Doce%20%26%20Cia"


# -------------------------------------------------------------------- envio
def _dubles():
    enviados = []

    def avisar(texto):
        enviados.append(texto)
        return True
    return enviados, avisar


def test_rota_manda_o_link_e_responde_curto():
    enviados, avisar = _dubles()
    t = ParaOTelemovel()
    ok, frase = t.executar(_detectar("manda a rota para o Continente para o meu telemóvel"),
                           avisar)
    assert ok and frase == "Mandei a rota para o Continente para o teu telemóvel."
    assert enviados == ["📍 Rota para o Continente: https://maps.apple.com/?daddr=Continente"
                        "\nGoogle Maps: https://www.google.com/maps/dir/?api=1"
                        "&destination=Continente"]


def test_endereco():
    enviados, avisar = _dubles()
    ok, frase = ParaOTelemovel().executar(
        _detectar("manda para o meu celular o endereço do Continente"), avisar)
    assert ok and frase == "Mandei o endereço do Continente para o teu telemóvel."
    assert enviados[0].startswith("📍 Continente: https://maps.apple.com/?q=Continente")


def test_isto_e_a_ultima_resposta_ou_o_site_que_ela_abriu():
    enviados, avisar = _dubles()
    t = ParaOTelemovel()
    t.anotar_turno("A multa é de três aluguéis.")
    assert t.executar(Pedido("isto"), avisar) == (True, "Mandei para o teu telemóvel.")
    t.anotar_turno("Pronto, abri o YouTube pra você.", "https://www.youtube.com")
    assert t.executar(Pedido("isto"), avisar) == (True, "Mandei o link para o teu telemóvel.")
    # Um turno sem site depois: "isto" volta a ser a resposta; o link fica.
    t.anotar_turno("São dez horas.")
    t.executar(Pedido("isto"), avisar)
    t.executar(Pedido("link"), avisar)
    assert enviados == ["A multa é de três aluguéis.", "🔗 https://www.youtube.com",
                        "São dez horas.", "🔗 https://www.youtube.com"]


def test_sem_nada_para_mandar_nao_manda():
    enviados, avisar = _dubles()
    t = ParaOTelemovel()
    ok, frase = t.executar(Pedido("isto"), avisar)
    assert not ok and "Ainda não disse nada" in frase
    ok, frase = t.executar(Pedido("link"), avisar)
    assert not ok and "Não abri nenhum site" in frase
    ok, frase = t.executar(Pedido("rota"), avisar)
    assert not ok and frase.startswith("Rota para onde?")
    assert enviados == []


@pytest.mark.parametrize("avisar", [
    None,                                   # PC sem ponte configurada
    lambda texto: False,                    # ponte em baixo / VPS sem canal
    lambda texto: (_ for _ in ()).throw(OSError("rede")),   # e se rebentar
])
def test_sem_ligacao_diz_a_verdade(avisar):
    ok, frase = ParaOTelemovel().executar(Pedido("texto", texto="oi"), avisar)
    assert not ok and frase == SEM_LIGACAO


def test_resumo_e_texto_longo_cortados_como_na_ponte():
    enviados, avisar = _dubles()
    ok, frase = ParaOTelemovel().executar(Pedido("resumo"), avisar,
                                          obter_resumo=lambda: "x" * 5000)
    assert ok and frase == "Mandei o resumo para o teu telemóvel."
    assert len(enviados[0]) == LIMITE_MENSAGEM and enviados[0].endswith("…")
    ok, frase = ParaOTelemovel().executar(Pedido("resumo"), avisar, obter_resumo=lambda: "")
    assert not ok and len(enviados) == 1


# -------------------------------------------------------- dentro do assistente
def _assistente(tmp_path, avisar):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    a.avisar_dono = avisar
    return a


def _final(a, fala):
    return [e for e in a.ask(fala) if e.kind == "done"][-1]


def test_no_assistente_a_rota_nao_passa_pelo_modelo(tmp_path):
    enviados, avisar = _dubles()
    a = _assistente(tmp_path, avisar)
    final = _final(a, "Jarvis, manda a rota para o Continente para o meu telemóvel")
    assert final.text == "Mandei a rota para o Continente para o teu telemóvel."
    assert final.timings["modo"] == "telemovel"
    assert len(enviados) == 1 and "maps.apple.com/?daddr=Continente" in enviados[0]


def test_no_assistente_isto_e_a_resposta_anterior_e_nao_o_proprio_mandei(tmp_path):
    enviados, avisar = _dubles()
    a = _assistente(tmp_path, avisar)
    assert _final(a, "quanto é 37 vezes 12?").text == "37 vezes 12 é 444."
    _final(a, "manda isso para o meu celular")
    _final(a, "manda isso para o meu celular")      # de novo: a mesma conta
    assert enviados == ["37 vezes 12 é 444.", "37 vezes 12 é 444."]


def test_no_assistente_o_site_aberto_neste_turno_e_o_isto(tmp_path, monkeypatch):
    import adapters.tools as at

    abertos = []
    monkeypatch.setattr(at.webbrowser, "open", lambda url, new=0: abertos.append(url))
    monkeypatch.setattr(at, "_ultima_url_aberta", {"url": "", "n": 0})
    enviados, avisar = _dubles()
    a = _assistente(tmp_path, avisar)
    # Um turno que abre um site (aqui à mão, sem ferramentas nem catálogo).
    real = a._ask

    def turno_que_abre(pergunta, stop_flag=None):
        if pergunta == "abre o youtube":
            at.abrir_url("https://www.youtube.com")
            yield from a._responder_pronto("Pronto, abri o YouTube.", time.perf_counter(),
                                           0.0, modo="acao")
            return
        yield from real(pergunta, stop_flag)

    a._ask = turno_que_abre
    _final(a, "abre o youtube")
    _final(a, "manda isto para o telemóvel")
    _final(a, "manda este link para o celular")
    assert abertos == ["https://www.youtube.com"]
    assert enviados == ["🔗 https://www.youtube.com", "🔗 https://www.youtube.com"]


def test_no_assistente_sem_ligacao(tmp_path):
    a = _assistente(tmp_path, None)
    assert _final(a, "manda para o meu telemóvel: oi").text == SEM_LIGACAO


def test_no_assistente_o_resumo_ja_feito_e_reaproveitado(tmp_path):
    enviados, avisar = _dubles()
    a = _assistente(tmp_path, avisar)
    a.ultimo_resumo = type("R", (), {"texto": lambda self: "Hoje: sol e duas reuniões."})()
    assert _final(a, "envia-me o resumo no WhatsApp").text == \
        "Mandei o resumo para o teu telemóvel."
    assert enviados == ["Hoje: sol e duas reuniões."]


def test_no_assistente_mensagem_ao_papai_continua_no_mensageiro(tmp_path):
    """"Específico antes de genérico" ao contrário: o Mensageiro, que pede
    confirmação, não pode perder o pedido para este atalho sem confirmação."""
    enviados, avisar = _dubles()
    a = _assistente(tmp_path, avisar)

    class MensageiroFalso:
        aguardando = False
        iniciados = []

        def iniciar(self, destino, texto):
            self.iniciados.append((destino, texto))
            return f"Vou mandar para {destino}: {texto}. Confirma?"

    a.mensageiro = MensageiroFalso()
    final = _final(a, "manda uma mensagem para o Papai: chego às 8")
    assert final.text == "Vou mandar para Papai: chego às 8. Confirma?"
    assert MensageiroFalso.iniciados == [("Papai", "chego às 8")] and enviados == []


# ------------------------------------------------------------- loop de voz
def test_o_loop_liga_o_assistente_ao_avisar_lido_na_hora(tmp_path):
    """O app liga `avisar` DEPOIS de construir o loop (quando a ponte sobe):
    o assistente tem de ver o valor de agora, não o do arranque."""
    import interfaces.voice_loop as vl

    enviados, avisar = _dubles()
    a = _assistente(tmp_path, None)
    a.cfg.audio.habilitado = False                  # modo servidor: sem áudio
    emitidos = []
    loop = vl.VoiceLoop(a.cfg, a, on_event=emitidos.append)
    assert a.avisar_dono("oi") is False             # ainda sem caminho
    loop.avisar = avisar
    loop.processar_texto("Jarvis, manda a rota para o Continente para o meu telemóvel",
                         falar=False)
    for _ in range(100):
        if any(e.get("tipo") == "resposta" for e in emitidos):
            break
        time.sleep(0.05)
    resposta = [e for e in emitidos if e.get("tipo") == "resposta"][-1]
    assert resposta["texto"] == "Mandei a rota para o Continente para o teu telemóvel."
    assert len(enviados) == 1 and enviados[0].startswith("📍 Rota para o Continente")


# ------------------------------------------------------------------ na VPS
def test_na_vps_o_pedido_nao_vai_ao_mensageiro_da_evolution(tmp_path, monkeypatch):
    """Na VPS `_atender` passa primeiro por `_mensagem_na_vps`: a rota para
    o telemóvel não pode virar "Não tenho o contacto meu telemóvel"."""
    import json

    import interfaces.app as app_mod

    (tmp_path / app_mod.ARQUIVO_CANAL_WHATSAPP).write_text(
        json.dumps({"instancia": "i", "apikey": "k", "lid": ""}), encoding="utf-8")
    monkeypatch.setattr(app_mod, "_pasta_dados", lambda: tmp_path)
    monkeypatch.setattr(app_mod, "_sou_a_vps", lambda: True)
    monkeypatch.setattr(app_mod, "_mensageiro_vps", None)
    for fala in ("manda a rota para o Continente para o meu telemóvel",
                 "manda uma mensagem para o meu telemóvel: oi",
                 "manda isto para o telemóvel"):
        assert app_mod._mensagem_na_vps(fala) is None


def test_manda_o_tempo_vai_a_previsao_e_nao_as_palavras(tmp_path, monkeypatch):
    """18/10, revisão do merge: mandava literalmente "o tempo"."""
    from core import info_agora

    monkeypatch.setattr(info_agora, "responder",
                        lambda pedido, cfg=None, assistente=None: "Na Aveiro faz 22 graus.")
    enviados, avisar = _dubles()
    a = _assistente(tmp_path, avisar)
    _final(a, "manda o tempo para o meu celular")
    assert enviados == ["Na Aveiro faz 22 graus."]
    assert pedido_do_pc("manda o tempo para o meu celular") is None   # a VPS faz
