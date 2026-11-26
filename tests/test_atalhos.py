# -*- coding: utf-8 -*-
"""Carregar-para-falar: premir, segurar, largar — com teclas de mentira.

Nenhum teste lê o teclado real nem manda teclas (ver conftest): o estado das
teclas é um conjunto que o teste enche e esvazia, e o relógio anda à mão.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import adapters.atalhos as at
from adapters.atalhos import COMANDO, DITADO, Atalhos, ditar, vk_da_tecla

sys.path.insert(0, str(Path(__file__).parent))

CTRL_D, ALT_D, CTRL_E, TECLA_C, TECLA_2, CLIQUE = 0xA3, 0xA5, 0xA2, 0x43, 0x32, 0x01
Q = 32 / 1000            # um quadro do microfone: 32 ms


class Teclas:
    """O "teclado": o conjunto de teclas em baixo, e o relógio."""

    def __init__(self):
        self.premidas = set()
        self.agora = 100.0

    def estado(self, vk):
        return vk in self.premidas


def montar(**kw):
    t = Teclas()
    eventos, comecos, mascaras = [], [], []
    opcoes = dict(estado=t.estado, relogio=lambda: t.agora, emitir=eventos.append,
                  mascarar=lambda: mascaras.append(1),
                  ao_comecar=lambda modo: comecos.append(modo) or True,
                  preroll_quadros=3, cauda_s=0.1)
    opcoes.update(kw)
    a = Atalhos(CTRL_D, ALT_D, **opcoes)
    return a, t, SimpleNamespace(eventos=eventos, comecos=comecos, mascaras=mascaras)


def correr(a, t, segundos, mudo=False, marca=b"q"):
    """Passa `segundos` de quadros pelo atalho; devolve os trechos fechados."""
    trechos = []
    for _ in range(int(round(segundos / Q))):
        t.agora += Q
        r = a.passo(marca, mudo=mudo)
        if r is not None:
            trechos.append(r)
    return trechos


# --------------------------------------------------------------- o básico
def test_toque_curto_nao_faz_nada():
    a, t, x = montar()
    correr(a, t, 0.2)
    t.premidas.add(CTRL_D)
    correr(a, t, 0.15)                   # < 250 ms
    assert not a.ocupado
    t.premidas.clear()
    assert correr(a, t, 0.5) == []
    assert x.eventos == [] and x.comecos == []


def test_segurar_e_largar_e_um_comando():
    a, t, x = montar()
    correr(a, t, 0.2, marca=b"a")        # antes: entra no preroll
    t.premidas.add(CTRL_D)
    assert correr(a, t, 0.1, marca=b"b") == []
    assert not a.ocupado, "antes do mínimo o áudio ainda vai ao VAD"
    correr(a, t, 0.5, marca=b"b")
    assert a.ocupado and a.modo == COMANDO
    assert x.comecos == [COMANDO]
    assert {"tipo": "atalho", "modo": COMANDO, "ativo": True} in x.eventos
    t.premidas.clear()
    trechos = correr(a, t, 0.3, marca=b"c")
    assert len(trechos) == 1
    tr = trechos[0]
    assert tr.modo == COMANDO
    assert tr.audio.startswith(b"aaa"), "o preroll apanha a primeira sílaba"
    assert tr.audio.count(b"c") >= 3, "a cauda apanha a última sílaba"
    assert 0.55 <= tr.duracao_s <= 0.7
    assert not a.ocupado
    assert x.eventos[-1]["ativo"] is False


def test_alt_direito_e_ditado_e_mascara_o_menu():
    a, t, x = montar()
    t.premidas.add(ALT_D)
    correr(a, t, 0.5)
    assert a.modo == DITADO
    assert x.mascaras == [1], "largar o Alt sozinho abriria o menu da janela"
    t.premidas.clear()
    assert [tr.modo for tr in correr(a, t, 0.3)] == [DITADO]


def test_ctrl_nao_mascara_nada():
    a, t, x = montar()
    t.premidas.add(CTRL_D)
    correr(a, t, 0.5)
    assert x.mascaras == []


# ------------------------------------------------- as teclas continuam suas
def test_ctrl_c_com_o_ctrl_direito_e_atalho_e_cancela():
    a, t, x = montar()
    t.premidas.add(CTRL_D)
    correr(a, t, 0.4)
    t.premidas.add(TECLA_C)
    assert correr(a, t, 0.1) == []
    assert not a.ocupado
    assert x.eventos[-1]["cancelado"]
    # Largar o C mas manter o Ctrl NÃO recomeça: espera largar tudo.
    t.premidas.discard(TECLA_C)
    correr(a, t, 0.5)
    assert not a.ocupado
    t.premidas.clear()
    assert correr(a, t, 0.3) == []


def test_altgr_do_teclado_portugues_para_o_arroba_nao_grava():
    """AltGr = Ctrl Esquerdo + Alt Direito. AltGr+2 é o @."""
    a, t, x = montar()
    t.premidas |= {CTRL_E, ALT_D}
    correr(a, t, 0.1)
    t.premidas.add(TECLA_2)
    correr(a, t, 0.3)
    t.premidas.clear()
    assert correr(a, t, 0.3) == []
    assert x.comecos == [] and x.mascaras == []


def test_altgr_sozinho_segurado_e_ditado():
    """O Ctrl Esquerdo falso do AltGr é modificador: não conta como atalho."""
    a, t, _ = montar()
    t.premidas |= {CTRL_E, ALT_D}
    correr(a, t, 0.5)
    t.premidas.clear()
    assert [tr.modo for tr in correr(a, t, 0.3)] == [DITADO]


def test_ctrl_clique_e_atalho():
    a, t, _ = montar()
    t.premidas.add(CTRL_D)
    correr(a, t, 0.4)
    t.premidas.add(CLIQUE)
    correr(a, t, 0.1)
    t.premidas.clear()
    assert correr(a, t, 0.3) == []


def test_tecla_ja_premida_antes_e_atalho():
    a, t, x = montar()
    t.premidas |= {TECLA_C, CTRL_D}       # o C veio primeiro
    correr(a, t, 0.5)
    assert x.comecos == []
    t.premidas.clear()
    assert correr(a, t, 0.3) == []


def test_shift_junto_nao_e_atalho():
    a, t, _ = montar()
    t.premidas |= {CTRL_D, 0xA0}
    correr(a, t, 0.5)
    t.premidas.clear()
    assert len(correr(a, t, 0.3)) == 1


# -------------------------------------------------------- mudo e bloqueio
def test_mudo_avisa_e_nao_grava():
    a, t, x = montar()
    t.premidas.add(CTRL_D)
    correr(a, t, 0.5, mudo=True, marca=None)
    assert x.comecos == []
    avisos = [e for e in x.eventos if e.get("tipo") == "log"]
    assert len(avisos) == 1 and "mudo" in avisos[0]["texto"]
    t.premidas.clear()
    assert correr(a, t, 0.3, mudo=True, marca=None) == []


def test_mutar_a_meio_cancela():
    a, t, _ = montar()
    t.premidas.add(CTRL_D)
    correr(a, t, 0.5)
    correr(a, t, 0.1, mudo=True, marca=None)
    t.premidas.clear()
    assert correr(a, t, 0.3) == []


def test_pc_bloqueado_ignora_a_tecla():
    a, t, x = montar(bloqueado=lambda: True)
    t.premidas.add(CTRL_D)
    correr(a, t, 0.5)
    t.premidas.clear()
    assert correr(a, t, 0.3) == []
    assert any("bloqueado" in e.get("texto", "") for e in x.eventos)


def test_quem_recusa_o_comeco_ganha():
    a, t, _ = montar(ao_comecar=lambda modo: False)
    t.premidas.add(CTRL_D)
    correr(a, t, 0.5)
    assert not a.ocupado
    t.premidas.clear()
    assert correr(a, t, 0.3) == []


def test_tecla_esquecida_fecha_no_maximo():
    a, t, _ = montar(max_s=1.0)
    t.premidas.add(CTRL_D)
    trechos = correr(a, t, 1.5)
    assert len(trechos) == 1
    assert correr(a, t, 1.5) == [], "continua premida: não abre outro"
    t.premidas.clear()
    correr(a, t, 0.2)
    t.premidas.add(CTRL_D)
    correr(a, t, 0.5)
    assert a.ocupado, "largou e premiu de novo: volta a ouvir"


def test_som_toca_ao_comecar():
    sons = []
    a, t, _ = montar(som=sons.append)
    t.premidas.add(ALT_D)
    correr(a, t, 0.5)
    assert sons == [DITADO]


# ------------------------------------------------------------- configuração
@pytest.mark.parametrize("nome,vk", [
    ("ctrl_direito", 0xA3), ("Alt Direito", 0xA5), ("alt-esquerdo", 0xA4),
    ("f13", 0x7C), ("F24", 0x87), ("0xA3", 0xA3),
    ("", None), ("nenhuma", None), (None, None), ("tecla_inventada", None),
])
def test_nomes_das_teclas(nome, vk):
    assert vk_da_tecla(nome) == vk


def test_mesma_tecla_nos_dois_modos_fica_o_comando():
    a = Atalhos(CTRL_D, CTRL_D, estado=lambda vk: False)
    assert a.vks == {COMANDO: CTRL_D}


def _cfg(**atalhos):
    from core.config import AtalhosCfg, AudioCfg

    return SimpleNamespace(atalhos=AtalhosCfg(**atalhos), audio=AudioCfg())


def test_desligado_no_config_nao_cria_nada():
    assert at.criar_atalhos(_cfg(habilitados=False)) is None
    assert at.criar_atalhos(_cfg(comando="", ditado="")) is None


@pytest.mark.skipif(sys.platform != "win32", reason="só no Windows há teclas")
def test_criar_atalhos_sonda_sem_hook(monkeypatch):
    """Nada de SetWindowsHookEx: a fábrica só monta a sondagem."""
    lidas = []
    monkeypatch.setattr(at, "_estado_real", lambda vk: lidas.append(vk) or False)
    a = at.criar_atalhos(_cfg())
    assert isinstance(a, Atalhos) and a.vks == {COMANDO: 0xA3, DITADO: 0xA5}
    a.passo(b"q")
    assert set(lidas) == {0xA3, 0xA5}
    assert "SetWindowsHookEx" not in Path(at.__file__).read_text(encoding="utf-8") \
        .split('"""', 2)[2], "o módulo não instala hooks"


# ------------------------------------------------------------- ditar o trecho
class SttFalso:
    def __init__(self, texto):
        self.texto = texto

    def transcribe(self, audio):
        return self.texto


class TecladoFalso:
    def __init__(self, falhar=None):
        self.colado = []
        self.falhar = falhar

    def digitar(self, texto, quebras=False):
        if self.falhar:
            raise RuntimeError(self.falhar)
        self.colado.append(texto)
        return len(texto)


def test_ditar_pole_e_cola():
    tec = TecladoFalso()
    r = ditar(SttFalso("hum, vamos às 5, na verdade, às 6"), b"x", tec,
              foco=lambda: ("Sem título - Bloco de notas", "Notepad.exe"))
    assert r.texto == "Vamos às 6." and r.erro == ""
    assert tec.colado == ["Vamos às 6. "]
    assert r.bruto.startswith("hum") and r.janela.startswith("Sem título")


def test_ditar_usa_o_estilo_da_janela():
    tec = TecladoFalso()
    ditar(SttFalso("chego às 6"), b"x", tec, foco=lambda: ("WhatsApp", "WhatsApp.exe"))
    assert tec.colado == ["Chego às 6 "]


def test_ditar_no_terminal_devolve_o_erro_sem_levantar():
    r = ditar(SttFalso("olá"), b"x", TecladoFalso(falhar="não digito em terminais"),
              foco=lambda: ("", ""))
    assert "terminais" in r.erro


def test_ditar_silencio_nao_cola_nada():
    tec = TecladoFalso()
    r = ditar(SttFalso(""), b"x", tec, foco=lambda: ("", ""))
    assert r.texto == "" and tec.colado == [] and r.erro == ""
    r = ditar(SttFalso("hum."), b"x", tec, foco=lambda: ("", ""))
    assert r.texto == "" and tec.colado == []


def test_ditar_sem_teclado():
    r = ditar(SttFalso("olá"), b"x", None)
    assert "Windows" in r.erro


# ------------------------------------------------- dentro do loop de voz
def _loop_com_atalhos(tmp_path, monkeypatch, texto_stt, eventos=None):
    from test_voice_loop import EVENTOS_PADRAO, montar_loop

    loop, emitidos = montar_loop(tmp_path, eventos or EVENTOS_PADRAO, monkeypatch,
                                 texto_stt=texto_stt)
    t = Teclas()
    loop.atalhos = Atalhos(CTRL_D, ALT_D, estado=t.estado, relogio=lambda: t.agora,
                           emitir=loop._emitir, ao_comecar=loop._atalho_comecou,
                           mascarar=lambda: None, cauda_s=0.05)
    loop.desmutar()
    return loop, emitidos, t


def _segurar(loop, t, vk, segundos=0.6):
    t.premidas.add(vk)
    consumidos = []
    for _ in range(int(segundos / Q)):
        t.agora += Q
        consumidos.append(loop._passo_atalhos(b"\x00\x00" * 512))
    t.premidas.clear()
    for _ in range(5):
        t.agora += Q
        consumidos.append(loop._passo_atalhos(b"\x00\x00" * 512))
    return consumidos


def _esperar(loop, limite=5.0):
    fim = time.monotonic() + limite
    while loop._turno is not None and loop._turno.is_alive() and time.monotonic() < fim:
        time.sleep(0.01)


def test_ctrl_direito_manda_o_comando_sem_dizer_jarvis(tmp_path, monkeypatch):
    loop, emitidos, t = _loop_com_atalhos(tmp_path, monkeypatch, "abre o bloco de notas")
    consumidos = _segurar(loop, t, CTRL_D)
    _esperar(loop)
    assert any(consumidos), "durante a tecla o VAD não recebe os quadros"
    assert {"tipo": "estado", "estado": "ouvindo", "atalho": COMANDO} in emitidos
    trans = [e for e in emitidos if e.get("tipo") == "transcricao"]
    assert trans and trans[0]["texto"] == "abre o bloco de notas"


def test_alt_direito_cola_o_ditado_polido(tmp_path, monkeypatch):
    loop, emitidos, t = _loop_com_atalhos(
        tmp_path, monkeypatch, "hum, olá vírgula tudo bem ponto de interrogação")
    tec = TecladoFalso()
    loop.assistant.teclado = tec
    _segurar(loop, t, ALT_D)
    _esperar(loop)
    assert tec.colado == ["Olá, tudo bem? "]
    ditados = [e for e in emitidos if e.get("tipo") == "ditado"]
    assert ditados and ditados[0]["dados"]["origem"] == "atalho"
    assert not any(e.get("tipo") == "transcricao" for e in emitidos), \
        "o ditado não vai ao assistente como pergunta"
    assert loop.estado.value == "ouvindo"


def test_tecla_com_o_jarvis_a_falar_corta_a_resposta(tmp_path, monkeypatch):
    from interfaces.voice_loop import Estado

    loop, emitidos, t = _loop_com_atalhos(tmp_path, monkeypatch, "x")
    loop._estado = Estado.FALANDO
    import threading
    parar = threading.Event()
    loop._turno = threading.Thread(target=parar.wait, daemon=True)
    loop._turno.start()
    try:
        assert loop._atalho_comecou(COMANDO) is True
        assert {"tipo": "interrompido", "origem": "atalho"} in emitidos
        assert loop._interrompido.is_set()
    finally:
        parar.set()


def test_pedido_mudo_de_fora_nao_e_cortado_pela_tecla(tmp_path, monkeypatch):
    import threading

    from interfaces.voice_loop import Estado

    loop, emitidos, _ = _loop_com_atalhos(tmp_path, monkeypatch, "x")
    loop._estado = Estado.PROCESSANDO
    loop._turno_interrompivel = False     # um pedido do celular
    parar = threading.Event()
    loop._turno = threading.Thread(target=parar.wait, daemon=True)
    loop._turno.start()
    try:
        assert loop._atalho_comecou(COMANDO) is False
        assert not loop._interrompido.is_set()
    finally:
        parar.set()


def test_microfone_mudo_a_tecla_so_avisa(tmp_path, monkeypatch):
    loop, emitidos, t = _loop_com_atalhos(tmp_path, monkeypatch, "x")
    loop.mutar()
    t.premidas.add(CTRL_D)
    for _ in range(20):
        t.agora += Q
        loop._passo_atalhos(None)
    t.premidas.clear()
    for _ in range(5):
        t.agora += Q
        loop._passo_atalhos(None)
    assert any("mudo" in e.get("texto", "") for e in emitidos if e.get("tipo") == "log")
    assert not any(e.get("tipo") == "transcricao" for e in emitidos)


def test_falha_nas_teclas_nao_cala_o_microfone(tmp_path, monkeypatch):
    loop, emitidos, _ = _loop_com_atalhos(tmp_path, monkeypatch, "x")

    class Rebenta:
        def passo(self, *a, **k):
            raise OSError("user32 sumiu")

    loop.atalhos = Rebenta()
    assert loop._passo_atalhos(b"q") is False
    assert loop.atalhos is None
    assert any("teclas de falar" in e.get("texto", "") for e in emitidos)
