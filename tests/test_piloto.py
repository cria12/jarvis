"""Piloto automático por visão (piloto/). Pedido de 27/10: "tudo isso para
ele dirigir sozinho". Nenhuma tecla real, nenhum ecrã real, nenhum processo
real — os quadros de tests/dados/piloto vêm do vídeo do Tiago no How To Drift."""
from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from core import jogo
from piloto.config import ConfigPiloto, carregar
from piloto.driving_logic import Comando, Piloto
from piloto.input_controller import Controlador
from piloto.main import conduzir
from piloto.vision_pipeline import Visao, analisar, mascara_estrada
from piloto.voice_control import DESLIGAR_PILOTO, LIGAR_PILOTO, PilotoAutomatico

DADOS = Path(__file__).parent / "dados" / "piloto"
ESTRADA, RELVA, CARRO = (10, 10, 48), (40, 110, 30), (90, 200, 250)


def _real(nome):
    return np.array(Image.open(DADOS / f"{nome}.png").convert("RGB"))


def _sintetica(fuga_x: float, cfg: ConfigPiloto, larg=192, alt=86):
    """Relva, uma estrada em perspetiva que converge em (fuga_x, cfg.fuga) e o carro."""
    img = np.zeros((alt, larg, 3), np.uint8)
    img[:] = RELVA
    yf = cfg.fuga * alt
    for y in range(int(yf) + 1, alt):
        t = (y - yf) / (alt - yf)                     # 0 no ponto de fuga, 1 em baixo
        centro = fuga_x * larg + (0.5 - fuga_x) * larg * t
        meia = 0.45 * larg * t
        img[y, max(0, int(centro - meia)):min(larg, int(centro + meia))] = ESTRADA
    x0, y0, x1, y1 = cfg.carro
    img[int(y0 * alt):int(y1 * alt), int(x0 * larg):int(x1 * larg)] = CARRO
    return img


# ------------------------------------------------------------------ visão
def test_mascara_separa_asfalto_relva_e_linhas():
    cfg = ConfigPiloto(cor_estrada="noite", hud=[])
    img = np.array([[ESTRADA, RELVA, (250, 250, 250), (93, 122, 216), (40, 120, 120)]], np.uint8)
    #                asfalto  relva  linha branca     rail lilás       monte escuro (H≈180°)
    assert mascara_estrada(img, cfg).tolist() == [[True, False, True, False, False]]


@pytest.mark.parametrize("fuga_x,sinal", [(0.2, -1), (0.5, 0), (0.8, 1)])
def test_desvio_segue_o_ponto_de_fuga(fuga_x, sinal):
    cfg = ConfigPiloto()
    v = analisar(_sintetica(fuga_x, cfg), cfg)
    assert v.estrada_vista
    if sinal == 0:
        assert abs(v.desvio) < 0.08
    else:
        assert v.desvio * sinal > 0.2


def test_sem_estrada_nao_inventa_caminho():
    cfg = ConfigPiloto()
    relva = np.zeros((86, 192, 3), np.uint8)
    relva[:] = RELVA
    v = analisar(relva, cfg)
    # Só o retângulo do carro conta como estrada — à frente dele, nada.
    assert v.curva == 0.0 and all(y >= int(cfg.carro[1] * 86) for (y, _c, _l) in v.linhas)


@pytest.mark.parametrize("nome,minimo,maximo", [
    ("curva_esquerda", -1.0, -0.04),   # a estrada vira à esquerda lá à frente
    ("curva_direita", 0.04, 1.0),
    ("reta_ponte", -0.10, 0.10),       # o monte escuro à direita já não puxa (H≈200°)
    ("reta_noite", -0.10, 0.10),
])
def test_quadros_reais_do_video(nome, minimo, maximo):
    cfg = ConfigPiloto(cor_estrada="noite", hud=[])    # o vídeo era de noite e sem HUD
    v = analisar(_real(nome), cfg)
    assert v.estrada_vista and v.alcance > 0.5
    assert minimo <= v.desvio <= maximo, v.desvio


# ------------------------------------------------------------------ decisão
def _visao(**k):
    base = dict(linhas=[(60, 96.0, 100.0)], alcance=0.8, livre_frente=1.0, movimento=20.0,
                confianca=0.8)
    base.update(k)
    return Visao(**base)


def test_cruzeiro_vira_para_onde_a_estrada_vai():
    p = Piloto(ConfigPiloto(drift=False))
    assert p.decidir(_visao(desvio=0.2), 0.0).volante > 0
    p = Piloto(ConfigPiloto(drift=False))
    c = p.decidir(_visao(desvio=-0.2), 0.0)
    assert c.volante < 0 and c.acelerador > 0 and c.estado == "cruzeiro"


def test_curva_forte_abranda_e_dispara_o_drift_uma_vez():
    cfg = ConfigPiloto(drift_curva=0.35, drift_s=0.4, drift_pausa_s=1.0)
    p = Piloto(cfg)
    c = p.decidir(_visao(desvio=0.5), 0.0)
    assert c.travao_mao and c.volante == 1.0 and c.estado == "drift"
    assert p.decidir(_visao(desvio=0.5), 0.2).travao_mao          # mantém o ângulo
    depois = p.decidir(_visao(desvio=0.5), 0.6)                    # em pausa: sem travão
    assert not depois.travao_mao and depois.acelerador < cfg.velocidade


def test_perdido_solta_e_depois_recua_com_o_volante_ao_contrario():
    cfg = ConfigPiloto(perdido_recuar_s=1.0, recuo_s=0.5)
    p = Piloto(cfg)
    p.decidir(_visao(desvio=0.3), 0.0)                             # ia a virar à direita
    assert p.decidir(Visao(), 0.1).acelerador == 0.0
    r = p.decidir(Visao(), 1.2)
    assert r.estado == "recuar" and r.acelerador == -1.0 and r.volante == -1.0
    assert p.decidir(_visao(), 1.5).estado == "recuar"             # recua o tempo todo
    assert p.decidir(_visao(), 1.8).estado == "cruzeiro"


def test_a_acelerar_sem_a_imagem_mexer_e_porque_bateu():
    p = Piloto(ConfigPiloto(parado_recuar_s=1.0, drift=False))
    for t in (0.0, 0.5):
        assert p.decidir(_visao(movimento=0.2), t).estado == "cruzeiro"
    assert p.decidir(_visao(movimento=0.2), 1.1).estado == "recuar"


# ------------------------------------------------------------------ teclas
def _ctrl():
    eventos = []
    c = Controlador(ConfigPiloto().teclas, premir=lambda t: eventos.append(("+", tuple(t))),
                    soltar=lambda t: eventos.append(("-", tuple(t))))
    return c, eventos


def test_meio_volante_e_metade_dos_quadros():
    c, _ = _ctrl()
    em_baixo = sum("d" in c.aplicar(Comando(volante=0.5, acelerador=1.0)) for _ in range(20))
    assert em_baixo == 10


def test_so_manda_eventos_quando_muda_e_larga_tudo():
    c, eventos = _ctrl()
    for _ in range(5):
        c.aplicar(Comando(volante=0.0, acelerador=1.0))
    assert eventos == [("+", ("w",))]
    c.aplicar(Comando(volante=-1.0, acelerador=-1.0, travao_mao=True))
    assert eventos[-2:] == [("-", ("w",)), ("+", ("a", "espaco", "s"))]
    c.largar()
    assert eventos[-1][0] == "-" and set(eventos[-1][1]) >= {"w", "a", "s", "d", "espaco"}
    assert c.em_baixo == set()


def test_tecla_desconhecida_falha_ja():
    with pytest.raises(ValueError):
        Controlador({**ConfigPiloto().teclas, "acelerar": "seta_cima"},
                    premir=lambda t: None, soltar=lambda t: None)


# ------------------------------------------------------------------ o laço
class _Relogio:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def dormir(self, s):
        self.t += max(s, 0.01)


class _Captura:
    def __init__(self, cfg):
        self.img = _sintetica(0.5, cfg)

    def quadro(self):
        return self.img


def test_laco_so_tecla_com_o_roblox_a_frente_e_solta_ao_sair():
    cfg = ConfigPiloto(limite_min=0.05)                           # 3 s
    c, eventos = _ctrl()
    rel = _Relogio()
    a_frente = iter([False] * 3 + [True] * 1000)
    motivo = conduzir(cfg, captura=_Captura(cfg), a_frente=lambda: next(a_frente),
                      controlador=c, parar=threading.Event(), relogio=rel,
                      dormir=rel.dormir, pausa_premida=lambda: False)
    assert motivo == "limite de tempo"
    premidos = [e for e in eventos if e[0] == "+"]
    assert premidos and ("+", ("w",)) in premidos
    assert eventos[-1][0] == "-" and c.em_baixo == set()


def test_laco_para_quando_pedem():
    cfg = ConfigPiloto()
    c, _ = _ctrl()
    parar = threading.Event()
    parar.set()
    rel = _Relogio()
    assert conduzir(cfg, captura=_Captura(cfg), a_frente=lambda: True, controlador=c,
                    parar=parar, relogio=rel, dormir=rel.dormir,
                    pausa_premida=lambda: False) == "pedido para parar"


def test_falha_de_captura_larga_e_continua():
    cfg = ConfigPiloto(limite_min=0.005)
    c, eventos = _ctrl()
    rel = _Relogio()

    class Partida:
        def quadro(self):
            raise OSError("janela minimizada")

    conduzir(cfg, captura=Partida(), a_frente=lambda: True, controlador=c,
             parar=threading.Event(), relogio=rel, dormir=rel.dormir, pausa_premida=lambda: False)
    assert not [e for e in eventos if e[0] == "+"]


# ------------------------------------------------------------------ voz e processo
@pytest.mark.parametrize("frase", ["piloto automático", "liga o piloto", "conduz sozinho",
                                   "dirige sozinho", "joga sozinho", "conduz tu"])
def test_frases_que_ligam_o_piloto(frase):
    assert LIGAR_PILOTO.match(jogo._limpo(frase))


@pytest.mark.parametrize("frase", ["eu conduzo", "desliga o piloto", "para o piloto automático",
                                   "deixa que eu conduzo"])
def test_frases_que_desligam_o_piloto(frase):
    assert DESLIGAR_PILOTO.match(jogo._limpo(frase))


class _Proc:
    def __init__(self):
        self.vivo, self.escrito = True, []
        self.stdout = None
        outer = self

        class _In:
            def write(self, s):
                outer.escrito.append(s)

            def flush(self):
                pass

            def close(self):
                outer.vivo = False

        self.stdin = _In()

    def poll(self):
        return None if self.vivo else 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.vivo = False


def test_processo_lancado_e_parado_com_as_teclas_soltas():
    lancados, largadas = [], []
    proc = _Proc()
    p = PilotoAutomatico(lancar=lambda cmd: lancados.append(cmd) or proc,
                         largar=lambda: largadas.append(1))
    assert p.iniciar() and p.ativo and lancados[0][-2:] == ["-m", "piloto.main"]
    assert not p.iniciar()                                           # um só de cada vez
    assert p.parar() and proc.escrito == ["parar\n"] and largadas and not p.ativo


class _PilotoFalso:
    def __init__(self):
        self.ativo, self.inicios, self.paragens = False, 0, 0

    def iniciar(self):
        self.ativo = True
        self.inicios += 1
        return True

    def parar(self):
        self.ativo = False
        self.paragens += 1
        return True


def _modo():
    from tests.test_jogo import _Condutor

    pf, c = _PilotoFalso(), _Condutor()
    m = jogo.ModoJogo(roblox_a_frente=lambda: True, roblox_aberto=lambda: True,
                      condutor=c, largar=lambda: None, piloto=pf)
    return m, pf, c


def test_modo_jogo_e_sim_liga_o_piloto():
    m, pf, _ = _modo()
    assert "conduzo sozinho" in m.tratar("Jarvis, modo jogo")
    r = m.tratar("sim")
    assert "Piloto automático ATIVADO" in r and pf.ativo and pf.inicios == 1


def test_eu_conduzo_desliga_e_um_atalho_tira_o_volante_ao_piloto():
    m, pf, c = _modo()
    m.tratar("modo jogo")
    m.tratar("sim")
    assert "DESATIVADO" in m.tratar("eu conduzo") and not pf.ativo
    assert "ATIVADO" in m.tratar("piloto automático") and pf.ativo
    r = m.tratar("drift à esquerda")
    assert r.startswith("Piloto desligado") and not pf.ativo
    assert c.pedidos[-1] == ("toque", ("w", "a", "espaco"), 0.7)


def test_para_solta_o_piloto_tambem():
    m, pf, _ = _modo()
    m.tratar("modo jogo")
    m.tratar("sim")
    assert m.tratar("para") == "Parei." and not pf.ativo


def test_config_yaml_tem_a_seccao_e_ela_carrega(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("piloto:\n  sensibilidade_curva: 2.5\n  carro: [0.4, 0.5, 0.6, 0.9]\n"
                 "  teclas: {travao_mao: shift}\n  inexistente: 1\n", encoding="utf-8")
    cfg = carregar(f)
    assert cfg.sensibilidade_curva == 2.5 and cfg.carro == (0.4, 0.5, 0.6, 0.9)
    assert cfg.teclas["travao_mao"] == "shift" and cfg.teclas["acelerar"] == "w"


# ------------------------------------------------------------------ de dia (27/10)
CINZA, CEU, MONTANHA = (100, 98, 105), (150, 195, 240), (170, 168, 178)


def _dia(fuga_x: float, cfg: ConfigPiloto, larg=192, alt=101):
    """Como o 1º teste do Tiago: céu azul-claro, montanhas cinza-claro, relva,
    asfalto cinzento-azulado em perspetiva e o carro azul ao centro."""
    img = _sintetica(fuga_x, cfg, larg, alt)
    img[np.all(img == ESTRADA, axis=-1)] = CINZA
    yf = int(cfg.fuga * alt)
    img[:yf // 2] = CEU
    img[yf // 2:yf] = MONTANHA
    return img


def test_de_dia_o_ceu_nao_e_estrada_e_o_asfalto_cinzento_e():
    """O 1º teste ao vivo foi de dia: com as cores fixas da noite, o céu era
    "estrada" e o asfalto cinzento não. A cor agora é lida ao lado do carro."""
    cfg = ConfigPiloto()
    img = _dia(0.5, cfg)
    m = mascara_estrada(img, cfg)
    ceu = np.all(img == CEU, axis=-1)
    asfalto = np.all(img == CINZA, axis=-1)
    assert not (m & ceu).any() and not (m & np.all(img == MONTANHA, axis=-1)).any()
    from piloto.vision_pipeline import mascara_hud

    fora_do_hud = asfalto & ~mascara_hud(cfg, img.shape[1], img.shape[0])
    assert m[fora_do_hud].mean() > 0.95


@pytest.mark.parametrize("fuga_x,sinal", [(0.25, -1), (0.75, 1)])
def test_de_dia_segue_a_estrada(fuga_x, sinal):
    cfg = ConfigPiloto()
    from piloto.vision_pipeline import Visor

    v = Visor(cfg).ver(_dia(fuga_x, cfg))
    assert v.estrada_vista and v.desvio * sinal > 0.15 and v.referencia is not None


def test_relva_nao_vira_referencia_e_saida_da_estrada_nao_a_muda():
    from piloto.vision_pipeline import Visor, referencia_estrada

    cfg = ConfigPiloto()
    relva = np.zeros((101, 192, 3), np.uint8)
    relva[:] = RELVA
    assert referencia_estrada(relva, cfg) is None          # cor viva: não é asfalto
    visor = Visor(cfg)
    visor.ver(_dia(0.5, cfg))
    antes = visor.referencia.copy()
    beje = _dia(0.5, cfg)
    beje[np.all(beje == CINZA, axis=-1)] = (150, 140, 120)  # o carro foi parar à terra
    for _ in range(10):
        visor.ver(beje)
    assert np.allclose(visor.referencia, antes)             # 10 quadros não chegam


def test_hud_nunca_e_estrada():
    cfg = ConfigPiloto()
    img = _dia(0.5, cfg)
    img[int(0.8 * 101):, :int(0.3 * 192)] = CINZA            # um painel cinzento no canto
    assert not mascara_estrada(img, cfg)[int(0.85 * 101):, :int(0.3 * 192)].any()


# ------------------------------------------------------------------ 28/10: menus e outros jogos
def test_menu_ou_jogo_sem_estrada_nao_carrega_em_nada():
    """28/10: na loja do "Drive A Kukirin" o piloto fazia marchas atrás. Sem
    nunca ter visto estrada, "perdido" é largar tudo e esperar."""
    p = Piloto(ConfigPiloto(perdido_recuar_s=0.5))
    for t in (0.0, 1.0, 2.0, 5.0):
        c = p.decidir(_visao(confianca=0.05), t)
        assert (c.volante, c.acelerador, c.estado) == (0.0, 0.0, "sem estrada")


def test_imagem_parada_depois_de_um_recuo_e_um_menu():
    cfg = ConfigPiloto(parado_recuar_s=1.0, recuo_s=0.5, drift=False)
    p = Piloto(cfg)
    estados = [p.decidir(_visao(movimento=0.1), t / 10).estado for t in range(0, 45)]
    assert "recuar" in estados and estados[-1] == "imagem parada"
    assert estados.count("recuar") <= 6                      # um recuo, não um ciclo


def _modo_com_jogo(nome):
    from tests.test_jogo import _Condutor

    pf = _PilotoFalso()
    m = jogo.ModoJogo(roblox_a_frente=lambda: True, roblox_aberto=lambda: True,
                      condutor=_Condutor(), largar=lambda: None, piloto=pf,
                      nome_do_jogo=lambda: nome)
    m.tratar("modo jogo")
    return m.tratar("sim"), pf


def test_piloto_nao_arranca_num_jogo_que_nao_e_de_conduzir():
    r, pf = _modo_com_jogo("[🎃] Rebirth Champions: Ultimate")
    assert "não é de conduzir" in r and not pf.ativo


def test_piloto_avisa_num_jogo_de_conduzir_que_nao_foi_afinado():
    r, pf = _modo_com_jogo("[UPD] Drive A Kukirin!")
    assert pf.ativo and "só o afinei no How To Drift" in r and "Drive A Kukirin" in r
    r, pf = _modo_com_jogo("How To Drift 🏁 [NEW CARS]")
    assert pf.ativo and "Atenção" not in r
