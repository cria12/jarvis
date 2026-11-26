# -*- coding: utf-8 -*-
"""Alertas de avaria no WhatsApp (core/vigia.py) — sem rede e sem WhatsApp.

O caso real (11/11): o Ollama Cloud passou a responder 402 a tudo, a VPS
calou-se, e o Tiago só deu por isso ao tentar falar com ela. Aqui a vigia
corre com relógio de mentira e `enviar` é uma lista.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from core import vigia
from core.vigia import Vigia
from tests.test_remoto import cliente  # noqa: F401  (fixture)
from tests.test_whatsapp import _vps_com_canal, canal  # noqa: F401  (fixtures)

LISBOA = timezone(timedelta(0))           # em novembro, Lisboa = UTC
TERCA_10H = datetime(2026, 11, 10, 10, 0, tzinfo=LISBOA)
SEM_CREDITOS = ("acabaram os créditos do Ollama Cloud — adicione créditos em "
                "ollama.com ou use um Ollama local")


class _Mundo:
    """O que a vigia mede, mexido à mão pelo teste."""

    def __init__(self):
        self.llm = {"disponivel": True, "recusado": False, "aviso": ""}
        self.sonda = True
        self.sondas = 0
        self.ponte = False
        self.enviados = []
        self.aceita = True

    def sondar(self):
        self.sondas += 1
        return self.sonda

    def enviar(self, texto):
        if self.aceita:
            self.enviados.append(texto)
        return self.aceita


def _vigia(tmp_path, mundo, **kw):
    return Vigia(tmp_path, enviar=mundo.enviar, estado_llm=lambda: dict(mundo.llm),
                 sondar_llm=mundo.sondar, ponte_ligada=lambda: mundo.ponte,
                 agora=lambda: TERCA_10H, **kw)


def _correr(v, inicio, minutos, passo_s=30):
    """Passos de 30 s durante `minutos`; devolve o dt final."""
    dt = inicio
    for _ in range(int(minutos * 60 / passo_s) + 1):
        v.passo(dt)
        dt += timedelta(seconds=passo_s)
    return dt - timedelta(seconds=passo_s)


def _relatorio(ram=50.0, ollama=True, voz=None, ocioso=10):
    return vigia.resumo_de_saude(
        {"componentes": {n: {"ok": False, "detalhe": d} for n, d in (voz or {}).items()}},
        {"percent": ram}, ollama, "", ocioso)


def _pc(v, mundo, inicio, minutos, **rel):
    """O PC ligado a mandar um relatório por minuto, com passos de 30 s."""
    mundo.ponte = True
    dt = inicio
    for i in range(int(minutos * 2) + 1):
        if i % 2 == 0:
            v.mensagem_do_pc(_relatorio(**rel), dt)
        v.passo(dt)
        dt += timedelta(seconds=30)
    return dt - timedelta(seconds=30)


# ------------------------------------------------------------ o LLM da VPS
def test_recusa_do_ollama_cloud_avisa_uma_vez(tmp_path):
    """11/11: o 402 calou a VPS. Agora vai um aviso — um só."""
    m = _Mundo()
    v = _vigia(tmp_path, m)
    m.llm = {"disponivel": False, "recusado": True, "aviso": SEM_CREDITOS}
    _correr(v, TERCA_10H, 1.5)
    assert m.enviados == [], "antes dos 2 min não avisa (pode ser passageiro)"
    _correr(v, TERCA_10H + timedelta(minutes=2), 30)
    assert len(m.enviados) == 1
    assert m.enviados[0].startswith("⚠️ JARVIS: o modelo da VPS está a ser recusado")
    assert "acabaram os créditos" in m.enviados[0] and "ollama.com" in m.enviados[0]


def test_resolvido_so_depois_de_estar_bom_um_bocado(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    m.llm = {"disponivel": False, "recusado": True, "aviso": SEM_CREDITOS}
    fim = _correr(v, TERCA_10H, 5)
    assert len(m.enviados) == 1
    m.llm = {"disponivel": True, "recusado": False, "aviso": ""}
    _correr(v, fim + timedelta(seconds=30), 1)
    assert len(m.enviados) == 1, "1 min bom não chega para dizer resolvido"
    _correr(v, fim + timedelta(minutes=2), 10)
    assert len(m.enviados) == 2
    assert m.enviados[1] == "✅ JARVIS: resolvido — o modelo da VPS voltou a responder."


def test_ollama_da_vps_que_cai_sem_ninguem_falar_e_apanhado_pela_sonda(tmp_path):
    """As bandeiras só mudam com turnos; a sonda (/api/tags) vê-o na mesma."""
    m = _Mundo()
    v = _vigia(tmp_path, m)
    _correr(v, TERCA_10H, 10)
    assert m.sondas <= 4, "tudo bem: uma sonda a cada 3 min, não a cada passo"
    m.sonda = False
    _correr(v, TERCA_10H + timedelta(minutes=10, seconds=30), 10)
    assert len(m.enviados) == 1
    assert "o Ollama da VPS não responde há" in m.enviados[0]
    assert "Easypanel" in m.enviados[0]


def test_sem_o_modelo_baixado_diz_o_que_correr(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    m.llm = {"disponivel": False, "recusado": False,
             "aviso": "'qwen3:1.7b' não está baixado e não há reserva disponível. "
                      "Rode: ollama pull qwen3:1.7b"}
    _correr(v, TERCA_10H, 5)
    assert len(m.enviados) == 1 and "ollama pull qwen3:1.7b" in m.enviados[0]


def test_reconfirmar_recusa_desfaz_quando_a_conta_volta(monkeypatch):
    """Sem isto, a VPS ficava "recusada" depois de o Tiago carregar a conta,
    e o "resolvido" nunca chegava."""
    from tests.test_llm_recusa import SEM_CREDITO, _ClienteFalso, _llm

    cli = _ClienteFalso(["gemma4:31b"], {"gemma4:31b": SEM_CREDITO})
    llm = _llm(monkeypatch, cli, model="gemma4:31b")
    assert llm.recusado is True
    assert llm.reconfirmar_recusa() is False and llm.recusado is True
    cli.erros.clear()                                    # créditos carregados
    assert llm.reconfirmar_recusa() is True
    assert llm.recusado is False and llm.disponivel is True
    n = len(cli.chats)
    assert llm.reconfirmar_recusa() is True and len(cli.chats) == n, \
        "sem recusa não gasta pedido nenhum"


# ------------------------------------------------------------------ o PC
def test_ram_critica_5_min_seguidos_avisa_com_o_que_fazer(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    _pc(v, m, TERCA_10H, 4, ram=96.0)
    assert m.enviados == []
    _pc(v, m, TERCA_10H + timedelta(minutes=4, seconds=30), 5, ram=96.0)
    assert len(m.enviados) == 1
    assert m.enviados[0].startswith("⚠️ JARVIS: o PC está com a RAM a 96% há ")
    assert "wsl --shutdown" in m.enviados[0]


def test_ram_que_desce_um_minuto_recomeca_a_contagem(tmp_path):
    """Este PC vive a 93–96%: só conta se for SEGUIDO."""
    m = _Mundo()
    v = _vigia(tmp_path, m)
    dt = TERCA_10H
    for minuto in range(12):
        v.mensagem_do_pc(_relatorio(ram=90.0 if minuto % 4 == 3 else 96.0), dt)
        v.passo(dt)
        dt += timedelta(minutes=1)
    assert m.enviados == []


def test_ram_a_94_nao_e_resolvido_histerese(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    fim = _pc(v, m, TERCA_10H, 6, ram=96.0)
    _pc(v, m, fim + timedelta(seconds=30), 10, ram=94.0)
    assert len(m.enviados) == 1
    _pc(v, m, fim + timedelta(minutes=11), 5, ram=80.0)
    assert m.enviados[-1] == "✅ JARVIS: resolvido — a RAM do PC voltou ao normal."


def test_ollama_do_pc_em_baixo(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    _pc(v, m, TERCA_10H, 5, ollama=False)
    assert len(m.enviados) == 1
    assert "o Ollama do PC não responde" in m.enviados[0]


def test_microfone_falhado(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    _pc(v, m, TERCA_10H, 5, voz={"microfone": "PortAudioError: Device unavailable"})
    assert len(m.enviados) == 1
    assert m.enviados[0].startswith("⚠️ JARVIS: no PC falhou o microfone (PortAudioError")
    assert "Reinicie o JARVIS" in m.enviados[0]


def test_pc_desligado_nao_e_resolvido_e_quando_volta_bom_e(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    from interfaces.ponte import TIPO_DESLIGAR

    fim = _pc(v, m, TERCA_10H, 6, ram=97.0)
    assert len(m.enviados) == 1
    v.mensagem_do_pc({"tipo": TIPO_DESLIGAR, "motivo": "windows"}, fim)
    m.ponte = False                          # o PC desligou-se (sem relatórios)
    _correr(v, fim + timedelta(seconds=30), 30)
    assert all("RAM do PC voltou" not in t for t in m.enviados), \
        "PC desligado não é RAM resolvida"
    _pc(v, m, fim + timedelta(hours=2), 4, ram=60.0)
    assert m.enviados[-1] == "✅ JARVIS: resolvido — a RAM do PC voltou ao normal."


def test_resumo_do_pc_so_leva_a_voz_falhada():
    r = vigia.resumo_de_saude(
        {"componentes": {"microfone": {"ok": False, "detalhe": "x" * 500},
                         "stt": {"ok": True, "detalhe": ""},
                         "llm": {"ok": False, "detalhe": "não é voz"},
                         "tts": {"ok": None, "detalhe": "a carregar"}}},
        {"percent": 91.5, "usado_gb": 14.6}, True, "", 42.7)
    assert r == {"tipo": "saude_pc", "v": 1, "ram": {"percent": 91.5},
                 "ollama": {"ok": True, "detalhe": ""}, "voz": {"microfone": "x" * 120},
                 "ocioso_s": 42}


def test_relatorio_do_pc_e_dado_e_lixo_fica_de_fora():
    r = vigia.ler_relatorio({"tipo": "saude_pc", "ram": {"percent": "rm -rf"},
                             "ollama": {"ok": "sim"}, "voz": {"__class__": "x", "tts": 7},
                             "ocioso_s": "?"})
    assert r == {"voz": {"tts": "7"}, "ocioso_s": None}


# ---------------------------------------------------- horas de silêncio
def test_de_noite_fica_na_fila_e_sai_de_manha(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    m.llm = {"disponivel": False, "recusado": True, "aviso": SEM_CREDITOS}
    noite = datetime(2026, 11, 11, 2, 0, tzinfo=LISBOA)
    _correr(v, noite, 60)
    assert m.enviados == [], "nada entre as 00:00 e as 07:30"
    v.passo(datetime(2026, 11, 11, 7, 29, tzinfo=LISBOA))
    assert m.enviados == []
    v.passo(datetime(2026, 11, 11, 7, 30, tzinfo=LISBOA))
    assert len(m.enviados) == 1 and "acabaram os créditos" in m.enviados[0]


def test_o_que_se_resolve_de_noite_nao_manda_nada(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    m.sonda = False
    fim = _correr(v, datetime(2026, 11, 11, 3, 0, tzinfo=LISBOA), 10)
    m.sonda = True
    _correr(v, fim + timedelta(minutes=5), 10)
    v.passo(datetime(2026, 11, 11, 8, 0, tzinfo=LISBOA))
    assert m.enviados == []
    assert v.estado()["fila"] == []


def test_resolvido_de_noite_sai_de_manha(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    m.sonda = False
    _correr(v, datetime(2026, 11, 10, 23, 40, tzinfo=LISBOA), 10)
    assert len(m.enviados) == 1
    m.sonda = True
    _correr(v, datetime(2026, 11, 11, 1, 0, tzinfo=LISBOA), 10)
    assert len(m.enviados) == 1
    v.passo(datetime(2026, 11, 11, 7, 31, tzinfo=LISBOA))
    assert m.enviados[-1].startswith("✅ JARVIS: resolvido")


# ------------------------------------------------------- limite por dia
def test_limite_de_alertas_por_dia(tmp_path, monkeypatch):
    monkeypatch.setattr(vigia, "MAX_POR_DIA", 2)
    m = _Mundo()
    v = _vigia(tmp_path, m)
    m.llm = {"disponivel": False, "recusado": True, "aviso": SEM_CREDITOS}
    _pc(v, m, TERCA_10H, 6, ram=97.0, ollama=False)       # 3 avarias de uma vez
    assert len(m.enviados) == 2
    _pc(v, m, TERCA_10H + timedelta(hours=6), 10, ram=97.0, ollama=False)
    assert len(m.enviados) == 2, "o 3.º espera pelo dia seguinte"
    _pc(v, m, datetime(2026, 11, 11, 7, 30, tzinfo=LISBOA), 1, ram=97.0, ollama=False)
    assert len(m.enviados) == 3


def test_flapping_nao_passa_do_limite(tmp_path, monkeypatch):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    dt = TERCA_10H
    for _ in range(12):                      # avaria e volta, doze vezes
        m.sonda = False
        dt = _correr(v, dt, 4) + timedelta(seconds=30)
        m.sonda = True
        dt = _correr(v, dt, 4) + timedelta(seconds=30)
    alertas = [t for t in m.enviados if t.startswith("⚠️")]
    assert len(alertas) == vigia.MAX_POR_DIA


def test_envio_recusado_tenta_de_novo_em_5_min(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    m.aceita = False
    m.llm = {"disponivel": False, "recusado": True, "aviso": SEM_CREDITOS}
    fim = _correr(v, TERCA_10H, 3)
    m.aceita = True
    _correr(v, fim + timedelta(seconds=30), 3)
    assert m.enviados == [], "dentro dos 5 min de espera"
    _correr(v, fim + timedelta(minutes=5), 1)
    assert len(m.enviados) == 1


# ------------------------------------------------- reinício do contentor
def test_reinicio_nao_repete_o_aviso(tmp_path):
    m = _Mundo()
    m.llm = {"disponivel": False, "recusado": True, "aviso": SEM_CREDITOS}
    fim = _correr(_vigia(tmp_path, m), TERCA_10H, 5)
    assert len(m.enviados) == 1
    assert json.loads((tmp_path / "vigia.json").read_text(encoding="utf-8"))
    nova = _vigia(tmp_path, m)                # o Easypanel trocou o contentor
    fim = _correr(nova, fim + timedelta(minutes=1), 30)
    assert len(m.enviados) == 1
    m.llm = {"disponivel": True, "recusado": False, "aviso": ""}
    _correr(nova, fim + timedelta(seconds=30), 5)
    assert m.enviados[-1].startswith("✅ JARVIS: resolvido"), \
        "o resolvido vem do contentor novo"


def test_estado_estragado_comeca_do_zero(tmp_path):
    (tmp_path / "vigia.json").write_text("{nada", encoding="utf-8")
    m = _Mundo()
    v = _vigia(tmp_path, m)
    assert v.estado()["fila"] == []


# ----------------------------------------------------------- a ponte
def _pc_ligado_ate(v, m, ate, ocioso=10):
    """PC a relatar de minuto a minuto até `ate`; aí a ponte cai."""
    _pc(v, m, ate - timedelta(minutes=5), 5, ocioso=ocioso)
    m.ponte = False


def test_ponte_que_cai_de_dia_sem_aviso_avisa_uma_vez(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    _pc_ligado_ate(v, m, TERCA_10H)
    _correr(v, TERCA_10H + timedelta(seconds=30), 14)
    assert m.enviados == [], "15 min de folga: o JARVIS a reiniciar volta antes"
    fim = _correr(v, TERCA_10H + timedelta(minutes=15), 30)
    assert len(m.enviados) == 1
    assert m.enviados[0].startswith("⚠️ JARVIS: o PC deixou de falar com a VPS há ")
    # Volta, cai outra vez no mesmo dia: não repete.
    _pc(v, m, fim + timedelta(seconds=30), 4)
    assert m.enviados[-1] == "✅ JARVIS: resolvido — o PC voltou a ligar-se à VPS."
    m.ponte = False
    _correr(v, fim + timedelta(minutes=5), 60)
    assert len([t for t in m.enviados if t.startswith("⚠️")]) == 1


def test_pc_desligado_a_noite_nao_avisa(tmp_path):
    """O Tiago desliga o PC todas as noites — e o Windows mata o JARVIS sem
    despedida. Às 23:55 cai; 15 min depois já é 00:10: nada, nem de manhã."""
    m = _Mundo()
    v = _vigia(tmp_path, m)
    _pc_ligado_ate(v, m, datetime(2026, 11, 10, 23, 55, tzinfo=LISBOA))
    _correr(v, datetime(2026, 11, 10, 23, 55, 30, tzinfo=LISBOA), 60 * 9)
    assert m.enviados == []
    assert v.estado()["fila"] == []


def test_desligar_a_bem_de_dia_nao_avisa(tmp_path):
    from interfaces.ponte import TIPO_DESLIGAR

    m = _Mundo()
    v = _vigia(tmp_path, m)
    _pc(v, m, TERCA_10H - timedelta(minutes=5), 5)
    v.mensagem_do_pc({"tipo": TIPO_DESLIGAR, "motivo": "windows"}, TERCA_10H)
    m.ponte = False
    _correr(v, TERCA_10H + timedelta(seconds=30), 60)
    assert m.enviados == []


def test_despedida_antiga_nao_vale_depois_de_um_relatorio(tmp_path):
    """O Windows cancelou o encerramento: o PC continua e manda relatórios;
    se a ponte cair depois, é avaria."""
    from interfaces.ponte import TIPO_DESLIGAR

    m = _Mundo()
    v = _vigia(tmp_path, m)
    _pc(v, m, TERCA_10H - timedelta(minutes=10), 2)
    v.mensagem_do_pc({"tipo": TIPO_DESLIGAR, "motivo": "windows"},
                     TERCA_10H - timedelta(minutes=8))
    _pc_ligado_ate(v, m, TERCA_10H)
    _correr(v, TERCA_10H + timedelta(seconds=30), 20)
    assert len(m.enviados) == 1


def test_pc_esquecido_que_adormece_nao_avisa(tmp_path):
    m = _Mundo()
    v = _vigia(tmp_path, m)
    _pc_ligado_ate(v, m, TERCA_10H, ocioso=2 * 3600)
    _correr(v, TERCA_10H + timedelta(seconds=30), 60)
    assert m.enviados == []


# --------------------------------------------- ligado ao app e à ponte
def test_desligado_pelo_env(cliente, monkeypatch):  # noqa: F811
    _http, app_mod = cliente
    monkeypatch.setattr(app_mod, "_vigia", None)
    monkeypatch.setenv("JARVIS_ALERTAS", "0")
    app_mod._iniciar_vigia()
    assert app_mod._vigia is None
    assert vigia.ligado("") is True and vigia.ligado("off") is False


def test_na_vps_a_recusa_chega_ao_whatsapp_do_dono(canal, monkeypatch):  # noqa: F811
    http, app_mod, enviados, rota = canal
    _vps_com_canal(app_mod, monkeypatch, [])
    monkeypatch.setattr(app_mod, "_vigia", None)
    monkeypatch.setattr(Vigia, "iniciar", lambda self: None)       # sem thread
    monkeypatch.delenv("JARVIS_ALERTAS", raising=False)
    pedidos = []
    llm = SimpleNamespace(recusado=True, disponivel=False, aviso=SEM_CREDITOS, model="g",
                          modelos=lambda: ["g"],
                          reconfirmar_recusa=lambda: pedidos.append(1) or False)
    monkeypatch.setattr(app_mod._loop_voz.assistant, "llm", llm, raising=False)
    monkeypatch.setattr(app_mod, "_sonda_recusa_em", None)
    app_mod._iniciar_vigia()
    _correr(app_mod._vigia, TERCA_10H, 5)
    assert [(t, n) for t, n, _ in enviados] == [("texto", "351912345678")]
    assert "acabaram os créditos" in enviados[0][2]
    assert len(pedidos) == 1, "o pedido de 1 token só de 15 em 15 min"
    app_mod._vigia = None


def test_relatorio_do_pc_atravessa_a_ponte(cliente, tmp_path, monkeypatch):  # noqa: F811
    """O resumo que a Ponte do PC escreve chega à vigia da VPS pelo
    WebSocket verdadeiro; e a despedida também."""
    from interfaces.ponte import Ponte
    from tests.test_ponte import TOKEN, _um_so_loop

    http, app_mod = cliente
    v = Vigia(tmp_path / "vps", enviar=lambda t: True)
    monkeypatch.setattr(app_mod, "_vigia", v)

    class _WsDoPc:                       # o lado do PC: guarda o que mandaria
        def __init__(self):
            self.saidas = []

        def send(self, texto):
            self.saidas.append(texto)

    pc = Ponte(tmp_path / "pc", saude=lambda: _relatorio(ram=97.5, ocioso=5,
                                                         voz={"tts": "sem voz"}))
    fio = _WsDoPc()
    assert pc.enviar_saude(fio) is True
    pc._ws = fio
    assert pc.despedir("windows") is True
    assert pc.enviar_saude(fio) is False, "depois da despedida não vão relatórios"
    relatorio, despedida = (json.loads(s) for s in fio.saidas)
    assert relatorio["tipo"] == "saude_pc" and despedida == {"tipo": "vou_desligar",
                                                             "motivo": "windows"}

    with _um_so_loop(http, app_mod), http.websocket_connect("/api/ponte", headers=TOKEN) as ws:
        ws.send_text(fio.saidas[0])
        fim = time.time() + 3
        while time.time() < fim and v.estado()["ponte"]["relatorio_em"] is None:
            time.sleep(0.02)
        ws.send_text(fio.saidas[1])
        while time.time() < fim and not v.estado()["ponte"]["limpo"]:
            time.sleep(0.02)
    e = v.estado()
    assert e["ponte"]["relatorio_em"] is not None and e["ponte"]["ocioso_s"] == 5
    assert e["ponte"]["limpo"] is True
    assert e["condicoes"]["pc_ram"]["detalhe"] == {"percent": 97.5}
    assert e["condicoes"]["pc_voz"]["detalhe"] == {"falhas": {"tts": "sem voz"}}
    pc.retomar()
    assert json.loads(fio.saidas[-1])["tipo"] == "saude_pc", "retomar volta a relatar"


def test_relatorio_para_numa_ligacao_que_ja_nao_e_a_de_pe(tmp_path, monkeypatch):
    from interfaces import ponte as ponte_mod

    monkeypatch.setattr(ponte_mod, "RELATORIO_S", 0.01)
    enviados = []

    class _Ws:
        def send(self, texto):
            enviados.append(texto)

    pc = ponte_mod.Ponte(tmp_path, saude=lambda: _relatorio())
    ws = _Ws()
    pc._ws = ws
    pc._iniciar_relatorio(ws)
    fim = time.time() + 3
    while time.time() < fim and len(enviados) < 3:
        time.sleep(0.01)
    pc._ws = None                                   # a ligação caiu
    time.sleep(0.1)
    n = len(enviados)
    time.sleep(0.1)
    assert n >= 3 and len(enviados) == n


@pytest.mark.parametrize("plataforma", ["linux", "darwin"])
def test_fora_do_windows_a_sessao_nao_faz_nada(monkeypatch, plataforma):
    from interfaces import sessao_windows

    monkeypatch.setattr(sessao_windows.sys, "platform", plataforma)
    assert sessao_windows.segundos_ocioso() is None
    assert sessao_windows.vigiar(lambda m: None) is False
