# -*- coding: utf-8 -*-
"""O laço do piloto: captura → visão → decisão → teclas, a ~30 quadros/s.

    python -m piloto.main                 conduz (o JARVIS lança-o assim)
    python -m piloto.main --calibrar      3 s para pôr o Roblox à frente, tira
                                          UMA imagem com a análise desenhada
                                          (data/piloto/calibracao.png), sem teclas
    python -m piloto.main --quadros PASTA analisa PNGs gravados, sem teclas

Segurança: só carrega em teclas com o Roblox à frente (senão solta tudo e
espera); F8 pausa/retoma; "parar" no stdin, ou o stdin fechar (o JARVIS
morreu), solta tudo e sai; desliga-se sozinho ao fim de `limite_min`.
Uma linha JSON por segundo no stdout diz o estado (o JARVIS lê-a).
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from piloto.config import RAIZ, ConfigPiloto, carregar
from piloto.driving_logic import Piloto
from piloto.input_controller import Controlador
from piloto.vision_pipeline import Captura, Visor, analisar, desenhar, reduzir

PASTA_DEBUG = RAIZ / "data" / "piloto"
VK_F8 = 0x77


def _diz(**campos) -> None:
    try:
        print(json.dumps(campos, ensure_ascii=False), flush=True)
    except Exception:
        pass


def roblox_a_frente() -> bool:
    from core.jogo import roblox_em_foco

    return roblox_em_foco()


def _f8_premido() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return bool(ctypes.windll.user32.GetAsyncKeyState(VK_F8) & 1)


def _vigiar_stdin(parar: threading.Event) -> None:
    try:
        for linha in sys.stdin:
            if linha.strip().lower() in ("parar", "stop", "sair"):
                break
    except Exception:
        pass
    parar.set()                    # "parar" OU o stdin fechou: o JARVIS saiu


def conduzir(cfg: ConfigPiloto, *, captura, a_frente: Callable[[], bool],
             controlador: Controlador, parar: threading.Event,
             relogio: Callable[[], float] = time.monotonic,
             dormir: Callable[[float], None] = time.sleep,
             pausa_premida: Callable[[], bool] = _f8_premido,
             guardar_debug: Optional[Callable] = None) -> str:
    """O laço. Devolve porque parou. Solta SEMPRE as teclas ao sair."""
    visor, piloto = Visor(cfg), Piloto(cfg)
    inicio = relogio()
    periodo = 1.0 / max(5, cfg.fps)
    em_pausa = False
    quadros, ultimo_estado, ultimo_debug = 0, inicio, inicio
    motivo = "parado"
    try:
        while not parar.is_set():
            t0 = relogio()
            if t0 - inicio > cfg.limite_min * 60:
                motivo = "limite de tempo"
                break
            if pausa_premida():
                em_pausa = not em_pausa
                controlador.largar()
                _diz(estado="pausa (F8)" if em_pausa else "a conduzir")
            if em_pausa or not a_frente():
                controlador.largar()
                if t0 - ultimo_estado >= 1.0:
                    _diz(estado="pausa (F8)" if em_pausa else "à espera do Roblox à frente")
                    ultimo_estado = t0
                dormir(0.2)
                continue
            try:
                rgb = captura.quadro()
            except Exception as e:                  # captura falhou: larga e tenta já a seguir
                controlador.largar()
                _diz(estado="erro de captura", erro=str(e)[:120])
                dormir(0.3)
                continue
            if rgb is None:
                controlador.largar()
                dormir(0.1)
                continue
            v = visor.ver(rgb)
            cmd = piloto.decidir(v, t0)
            teclas = controlador.aplicar(cmd)
            quadros += 1
            if t0 - ultimo_estado >= 1.0:
                _diz(estado=cmd.estado, fps=round(quadros / (t0 - ultimo_estado), 1),
                     volante=round(cmd.volante, 2), acelerador=round(cmd.acelerador, 2),
                     desvio=round(v.desvio, 2), posicao=round(v.posicao, 2),
                     alcance=round(v.alcance, 2), teclas=sorted(teclas))
                quadros, ultimo_estado = 0, t0
            if guardar_debug is not None and t0 - ultimo_debug >= 2.0:
                guardar_debug(rgb, v, cmd)
                ultimo_debug = t0
            resto = periodo - (relogio() - t0)
            if resto > 0:
                dormir(resto)
        else:
            motivo = "pedido para parar"
    finally:
        controlador.largar()
    return motivo


def _debug_em_disco(cfg: ConfigPiloto):
    """Guarda as últimas 10 análises (rodam) para afinar depois de um teste."""
    from PIL import Image

    PASTA_DEBUG.mkdir(parents=True, exist_ok=True)
    contador = [0]

    def guardar(rgb, v, cmd):
        try:
            txt = (f"{cmd.estado} vol {cmd.volante:+.2f} acel {cmd.acelerador:+.2f} "
                   f"desvio {v.desvio:+.2f} pos {v.posicao:+.2f}")
            n = contador[0] % 10
            desenhar(rgb, v, cfg, txt).save(PASTA_DEBUG / f"ultimo_{n}.png")
            # A imagem CRUA também (27/10): afinar sobre o desenho escondia
            # as cores reais por baixo do lilás da máscara.
            Image.fromarray(rgb).save(PASTA_DEBUG / f"cru_{n}.png")
            contador[0] += 1
        except Exception:
            pass

    return guardar


def calibrar(cfg: ConfigPiloto) -> Path:
    time.sleep(3.0)
    cap = Captura(cfg)
    try:
        rgb = cap.quadro()
    finally:
        cap.fechar()
    if rgb is None:
        raise SystemExit("não consegui capturar a janela da frente")
    v = analisar(rgb, cfg)
    PASTA_DEBUG.mkdir(parents=True, exist_ok=True)
    destino = PASTA_DEBUG / "calibracao.png"
    desenhar(rgb, v, cfg).save(destino)
    from PIL import Image

    Image.fromarray(rgb).save(PASTA_DEBUG / "calibracao_cru.png")
    _diz(estado="calibração", ficheiro=str(destino), desvio=round(v.desvio, 2),
         alcance=round(v.alcance, 2), linhas=len(v.linhas))
    return destino


def gravar(cfg: ConfigPiloto, segundos: float, pasta: Path = PASTA_DEBUG / "gravacao") -> int:
    """Grava imagens CRUAS do jogo (5 por segundo, 384 px de largura) enquanto
    o Tiago conduz, SEM carregar em tecla nenhuma. É com elas que se afina a
    visão (27/10: as do 1º teste vinham com a máscara desenhada por cima)."""
    from dataclasses import replace

    from PIL import Image

    pasta.mkdir(parents=True, exist_ok=True)
    cap = Captura(replace(cfg, largura_analise=384))
    n, fim = 0, time.monotonic() + segundos
    _diz(estado="a gravar", pasta=str(pasta), segundos=segundos)
    try:
        while time.monotonic() < fim:
            if roblox_a_frente():
                rgb = cap.quadro()
                if rgb is not None:
                    Image.fromarray(rgb).save(pasta / f"g{n:03d}.png")
                    n += 1
            time.sleep(0.2)
    finally:
        cap.fechar()
    _diz(estado="gravação acabada", quadros=n)
    return n


def analisar_pasta(cfg: ConfigPiloto, pasta: Path) -> None:
    from PIL import Image

    saida = pasta / "analise"
    saida.mkdir(exist_ok=True)
    piloto = Piloto(cfg)
    visor = Visor(cfg)
    for i, f in enumerate(sorted(pasta.glob("*.png"))):
        rgb = reduzir(np.array(Image.open(f).convert("RGB")), cfg.largura_analise)
        v = visor.ver(rgb)
        cmd = piloto.decidir(v, i / 30.0)
        txt = f"{f.name} {cmd.estado} vol {cmd.volante:+.2f} acel {cmd.acelerador:+.2f}"
        desenhar(rgb, v, cfg, txt).save(saida / f.name)
        _diz(quadro=f.name, estado=cmd.estado, volante=round(cmd.volante, 2),
             desvio=round(v.desvio, 2), posicao=round(v.posicao, 2))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m piloto.main")
    ap.add_argument("--calibrar", action="store_true")
    ap.add_argument("--quadros", type=Path)
    ap.add_argument("--sem-debug", action="store_true")
    ap.add_argument("--gravar", type=float, metavar="SEGUNDOS",
                    help="grava imagens cruas do Roblox à frente, sem teclas")
    args = ap.parse_args(argv)
    cfg = carregar()
    if args.gravar:
        gravar(cfg, args.gravar)
        return 0
    if args.calibrar:
        calibrar(cfg)
        return 0
    if args.quadros:
        analisar_pasta(cfg, args.quadros)
        return 0

    parar = threading.Event()
    threading.Thread(target=_vigiar_stdin, args=(parar,), daemon=True).start()
    cap = Captura(cfg)
    ctrl = Controlador(cfg.teclas)
    _diz(estado="PILOTO AUTOMÁTICO ATIVADO")
    try:
        motivo = conduzir(cfg, captura=cap, a_frente=roblox_a_frente, controlador=ctrl,
                          parar=parar, guardar_debug=None if args.sem_debug else _debug_em_disco(cfg))
    finally:
        cap.fechar()
        try:
            from adapters import teclas_jogo

            teclas_jogo.largar_tudo()
        except Exception:
            pass
    _diz(estado="PILOTO AUTOMÁTICO DESATIVADO", motivo=motivo)
    return 0


if __name__ == "__main__":
    sys.exit(main())
