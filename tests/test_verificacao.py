"""Verificação do sistema (core/verificacao.py, POST /api/verificacao).

Nada de hardware nem de rede: o loop de voz, o Ollama, o PowerShell do OCR,
o `claude auth status` e a UIA são dublês passados no Contexto. O microfone
NUNCA é aberto: o nível vem do MedidorNivel que o laço alimenta.
"""
from __future__ import annotations

import math
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from core import verificacao as v
from core.config import (AgenteCodigoCfg, AtalhosCfg, AudioCfg, LLMCfg, PilulaCfg)
from core.doutor import AVISO, ERRO, OK, PULADO


def _cfg(**kw):
    base = dict(audio=AudioCfg(), llm=LLMCfg(model="qwen3:8b"), pilula=PilulaCfg(),
                atalhos=AtalhosCfg(), agente_codigo=AgenteCodigoCfg(),
                definicoes_aplicadas=[])
    base.update(kw)
    return SimpleNamespace(**base)


class _Relogio:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _quadro(amplitude: int) -> bytes:
    return (np.ones(512, dtype=np.int16) * amplitude).tobytes()


def _loop(mudo=False, nivel=None, **kw):
    med = v.MedidorNivel(relogio=_Relogio())
    if nivel is not None:
        med.medir(_quadro(nivel))
    pronto = threading.Event()
    pronto.set()
    comp = {"stt": {"ok": True}, "tts": {"ok": True}, "saida_audio": {"ok": True}}
    base = dict(mic=SimpleNamespace(device_nome="HyperX SoloCast",
                                    device_origem="nome 'HyperX' do config", tentativas=[]),
                _mudo=mudo, nivel_entrada=med, _audio_pronto=pronto,
                stt=SimpleNamespace(modelo="medium", device="cuda", _model=object()),
                tts=object(), atalhos=object(),
                saude=SimpleNamespace(componentes=comp),
                assistant=SimpleNamespace(llm=SimpleNamespace(model="qwen3:8b"), catalogo=None))
    base.update(kw)
    return SimpleNamespace(**base)


def _ctx(**kw):
    base = dict(cfg=_cfg(), loop=_loop(nivel=3000), plataforma="win32",
                obter_json=lambda url, t: {"models": [{"name": "qwen3:8b"}]},
                correr=lambda cmd, t: (0, "", ""), uia=lambda: (True, ""),
                encontrar_claude=lambda exe: None)
    base.update(kw)
    return v.Contexto(**base)


def _item(rel, nome):
    return next(i for i in rel.itens if i.nome == nome)


# ------------------------------------------------------------- nível
def test_medidor_guarda_o_pico_dos_ultimos_segundos():
    rel = _Relogio()
    med = v.MedidorNivel(relogio=rel)
    assert med.ha_s() == math.inf
    med.medir(_quadro(16000))                 # fala
    alto = med.pico_db
    rel.t += 1.0
    med.medir(_quadro(10))                    # pausa entre palavras
    assert med.pico_db == alto                # ainda é o pico da fala
    rel.t += 3.5
    med.medir(_quadro(10))
    assert med.pico_db < -60                  # passou a janela: o ruído da sala
    med.medir(b"")                            # quadro vazio não rebenta
    assert med.quadros == 4


def test_microfone_ok_com_nivel_medido_pelo_laco():
    it = v._microfone(_ctx())
    assert it.estado == OK and "HyperX" in it.detalhe and "dBFS" in it.detalhe


def test_microfone_mudo_quase_silencio_e_sem_audio():
    assert v._microfone(_ctx(loop=_loop(mudo=True, nivel=3000))).estado == AVISO
    baixo = v._microfone(_ctx(loop=_loop(nivel=1)))
    assert baixo.estado == AVISO and "Windows" in baixo.acao
    calado = v._microfone(_ctx(loop=_loop(nivel=None)))
    assert calado.estado == ERRO and "sem áudio" in calado.detalhe
    sem_mic = v._microfone(_ctx(loop=_loop(mic=None)))
    assert sem_mic.estado == ERRO and "input_device" in sem_mic.acao


def test_microfone_de_recurso_avisa():
    loop = _loop(nivel=3000, mic=SimpleNamespace(device_nome="Realtek", tentativas=[],
                                                 device_origem="fallback: Realtek"))
    assert v._microfone(_ctx(loop=loop)).estado == AVISO


def test_verificacao_nunca_toca_no_portaudio(monkeypatch):
    try:
        import sounddevice as sd
    except Exception as exc:          # sem servidor de som (CI): PortAudioError ao importar
        pytest.skip(f"sounddevice não importa aqui: {exc}")

    def proibido(*_a, **_k):
        raise AssertionError("a verificação abriu o PortAudio")

    for nome in ("query_devices", "InputStream", "OutputStream", "rec"):
        monkeypatch.setattr(sd, nome, proibido)
    rel = v.verificar(_ctx())
    assert _item(rel, "Microfone").estado == OK


# ------------------------------------------------------------- Ollama
def test_ollama_carregado_baixado_e_fora_do_ar():
    def json_de(ps):
        return lambda url, t: ({"models": [{"name": "qwen3:8b"}]} if url.endswith("/api/tags")
                               else {"models": ps})

    assert v._ollama(_ctx(obter_json=json_de([{"name": "qwen3:8b"}]))).estado == OK
    frio = v._ollama(_ctx(obter_json=json_de([])))
    assert frio.estado == AVISO and "não está carregado" in frio.detalhe

    def caiu(url, t):
        raise ConnectionRefusedError()

    assert v._ollama(_ctx(obter_json=caiu)).estado == ERRO
    falta = v._ollama(_ctx(obter_json=lambda u, t: {"models": [{"name": "llama3:8b"}]}))
    assert falta.estado == ERRO and falta.acao == "ollama pull qwen3:8b"


# ----------------------------------------------------- Claude, OCR, UIA
def test_claude_code_so_auth_status():
    chamados = []

    def correr(cmd, t):
        chamados.append(cmd)
        return 0, '{"loggedIn": true, "authMethod": "claude.ai"}', ""

    it = v._claude(_ctx(encontrar_claude=lambda e: r"C:\x\claude.exe", correr=correr))
    assert it.estado == OK
    assert chamados == [[r"C:\x\claude.exe", "auth", "status"]]
    sem_sessao = v._claude(_ctx(encontrar_claude=lambda e: "claude",
                                correr=lambda c, t: (1, '{"loggedIn": false}', "")))
    assert sem_sessao.estado == AVISO and "/login" in sem_sessao.acao
    assert v._claude(_ctx()).estado == AVISO            # não instalado


def test_ocr_com_e_sem_portugues():
    assert v._ocr(_ctx(correr=lambda c, t: (0, "pt-PT,en-US\r\n", ""))).estado == OK
    assert v._ocr(_ctx(correr=lambda c, t: (0, "en-US", ""))).estado == AVISO
    nenhum = v._ocr(_ctx(correr=lambda c, t: (0, "", "")))
    assert nenhum.estado == ERRO and "idioma" in nenhum.acao
    assert v._ocr(_ctx(plataforma="linux")).estado == PULADO


def test_uia_indisponivel():
    it = v._uia(_ctx(uia=lambda: (False, "falta o pacote comtypes")))
    assert it.estado == ERRO and "comtypes" in it.detalhe


# ------------------------------------------------ pílula, teclas, ponte
def test_pilula_a_correr_caida_e_desligada():
    viva = SimpleNamespace(pid=42, poll=lambda: None)
    assert v._pilula(_ctx(pilula=viva)).estado == OK
    assert v._pilula(_ctx(pilula=SimpleNamespace(pid=1, poll=lambda: 3))).estado == ERRO
    assert v._pilula(_ctx(pilula=None)).estado == ERRO
    desligada = _cfg(pilula=PilulaCfg(habilitada=False))
    assert v._pilula(_ctx(cfg=desligada)).estado == PULADO


def test_teclas_ativas_e_inativas():
    assert v._teclas(_ctx()).estado == OK
    assert v._teclas(_ctx(loop=_loop(nivel=3000, atalhos=None))).estado == ERRO


def test_ponte_no_pc_e_na_vps(tmp_path):
    ligada = SimpleNamespace(ligada=True)
    assert v._ponte(_ctx(ponte_pc=ligada, pasta=tmp_path)).estado == OK
    # Sem ficheiro de pareamento: não pareada (só a EXISTÊNCIA é vista).
    assert v._ponte(_ctx(ponte_pc=SimpleNamespace(ligada=False), pasta=tmp_path)).estado == PULADO
    vps = _cfg(audio=AudioCfg(habilitado=False))
    assert v._ponte(_ctx(cfg=vps, pc_ligado=True)).estado == OK
    assert v._ponte(_ctx(cfg=vps, pc_ligado=False)).estado == AVISO


def test_catalogo_conta_apps_e_procura_o_spotify():
    cat = SimpleNamespace(total=lambda so_ativos=True: 84,
                          resolver=lambda t: object() if t == "spotify" else None)
    loop = _loop(nivel=3000, assistant=SimpleNamespace(llm=None, catalogo=cat))
    it = v._catalogo(_ctx(loop=loop))
    assert it.estado == OK and "84 apps" in it.detalhe and "Spotify" in it.detalhe
    sem = SimpleNamespace(total=lambda so_ativos=True: 10, resolver=lambda t: None)
    loop = _loop(nivel=3000, assistant=SimpleNamespace(llm=None, catalogo=sem))
    assert v._catalogo(_ctx(loop=loop)).estado == AVISO


def test_palavra_de_ativacao_pela_dica_do_whisper():
    assert v._palavra(_ctx()).estado == OK
    sem = _cfg(audio=AudioCfg(stt_dica=""))
    assert v._palavra(_ctx(cfg=sem)).estado == AVISO


def test_na_vps_o_que_e_do_pc_e_pulado():
    vps = _cfg(audio=AudioCfg(habilitado=False))
    rel = v.verificar(_ctx(cfg=vps, loop=SimpleNamespace(assistant=None)))
    for nome in ("Microfone", "Reconhecimento (Whisper)", "Voz (TTS)", "Pílula",
                 "Teclas de falar", "OCR do Windows", "Automação de interface (UIA)",
                 "Catálogo de apps", "Claude Code"):
        assert _item(rel, nome).estado == PULADO, nome


def test_um_item_que_rebenta_vira_erro_e_os_outros_seguem():
    def rebenta():
        raise RuntimeError("COM partido")

    rel = v.verificar(_ctx(uia=rebenta))
    assert _item(rel, "Automação de interface (UIA)").estado == ERRO
    assert "COM partido" in _item(rel, "Automação de interface (UIA)").detalhe
    assert len(rel.itens) == len(v.VERIFICACOES)
    assert [i.nome for i in rel.itens] == [n for n, _ in v.VERIFICACOES]


def test_item_preso_nao_segura_a_verificacao():
    preso = threading.Event()
    rel = v.verificar(_ctx(uia=lambda: (preso.wait(5), "")), prazo_s=0.5)
    assert _item(rel, "Automação de interface (UIA)").estado == ERRO
    preso.set()


def test_definicoes_ignoradas_aparecem():
    cfg = _cfg(definicoes_aplicadas=["pilula.cor_olhos", "ignorado: pilula.posicao (x)"])
    assert v._definicoes(_ctx(cfg=cfg)).estado == AVISO
    cfg = _cfg(definicoes_aplicadas=["pilula.cor_olhos"])
    it = v._definicoes(_ctx(cfg=cfg))
    assert it.estado == OK and "1 por cima" in it.detalhe


# ------------------------------------------------------------- a rota
def test_rota_exige_post_json_e_corre(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from interfaces import app as app_mod

    monkeypatch.setattr(app_mod, "_cfg", _cfg(paths=SimpleNamespace(database=tmp_path / "j.db")))
    monkeypatch.setattr(app_mod, "_loop_voz", None)
    monkeypatch.setattr(v, "verificar", lambda ctx: v.Relatorio(
        itens=[v.Item("Microfone", OK, "teste")]))
    http = TestClient(app_mod.app, client=("127.0.0.1", 50000))
    local = {"host": "127.0.0.1:8765"}
    assert http.get("/api/verificacao", headers=local).status_code == 405
    assert http.post("/api/verificacao", headers=local, content=b"{}").status_code == 415
    d = http.post("/api/verificacao", headers={**local, "content-type": "application/json"},
                  content=b"{}").json()
    assert d["ok"] and d["itens"][0]["nome"] == "Microfone" and d["saudavel"]
    monkeypatch.setenv("JARVIS_TOKEN", "token-de-teste")
    de_fora = TestClient(app_mod.app)
    assert de_fora.post("/api/verificacao", json={}).status_code == 401
