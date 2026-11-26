# -*- coding: utf-8 -*-
"""Afinações do piloto (secção `piloto:` do config.yaml).

Os valores por omissão vêm de um vídeo real do How To Drift à noite (27/10):
estrada azul-marinho muito saturada e escura (H≈238°, S≈1, V≈48), linhas
brancas (S≈0,33, V≈250), relva verde, rails lilás (S≈0,57, V≈216) e uma
berma cinzenta (S≈0,27, V≈90). O céu tem a MESMA cor da estrada — por isso
a visão só procura abaixo do horizonte e pára quando a "estrada" alarga ao
subir (perspetiva: ao longe ela estreita sempre).
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Dict, List, Tuple

RAIZ = Path(__file__).resolve().parent.parent


@dataclass
class ConfigPiloto:
    # ---- visão --------------------------------------------------------
    # "auto" (27/10): a cor da estrada é LIDA do chão ao lado do carro, a cada
    # quadro. O 1º teste do Tiago foi de DIA — asfalto cinzento (~100,98,105) —
    # e as cores fixas, tiradas de um vídeo à noite, viam o céu como estrada.
    # "noite" = as cores fixas abaixo (HSV: H em graus, S 0-1, V 0-255).
    cor_estrada: str = "auto"
    tol_brilho: float = 0.35            # auto: brilho relativo à referência
    tol_cor: float = 0.04               # auto: diferença de cromaticidade (r,g,b)/soma
    # HUD do jogo (frações x0, y0, x1, y1): nunca é estrada, e uma berma que lá
    # chegue não conta (o velocímetro parecia o fim da estrada).
    hud: List[Tuple[float, float, float, float]] = field(default_factory=lambda: [
        (0.0, 0.75, 0.33, 1.0), (0.84, 0.66, 1.0, 1.0), (0.955, 0.0, 1.0, 1.0),
        (0.36, 0.88, 0.64, 1.0)])
    estrada_h: Tuple[float, float] = (225.0, 256.0)  # montes escuros ficam em 185-215°
    estrada_s_min: float = 0.45
    estrada_v: Tuple[float, float] = (8.0, 85.0)
    linha_s_max: float = 0.42           # linhas brancas contam como estrada
    linha_v_min: float = 185.0
    horizonte: float = 0.30             # fração da altura: acima disto é céu
    fuga: float = 0.38                  # altura do ponto de fuga da estrada (câmara do jogo)
    # Retângulo do carro (frações x0, y0, x1, y1 da janela). Conta como
    # estrada; a procura começa por baixo dele. Confirme com --calibrar.
    carro: Tuple[float, float, float, float] = (0.38, 0.41, 0.60, 0.80)
    largura_analise: int = 192          # a imagem é reduzida a esta largura
    # ---- condução -----------------------------------------------------
    sensibilidade_curva: float = 1.6    # ganho do volante (P)
    amortecimento: float = 0.6          # ganho da derivada (D): menos zigue-zague
    peso_posicao: float = 0.5           # quanto conta estar fora do centro da estrada
    zona_morta: float = 0.06            # |volante| abaixo disto = em frente
    velocidade: float = 0.65            # acelerador numa reta (0-1); 0,85 batia (27/10)
    abrandar_curva: float = 0.6         # quanto a curva tira ao acelerador
    # Frente livre abaixo disto = travar. 0 = desligado: na câmara do vídeo o
    # carro tapa a estrada à frente e a medida não é fiável (27/10).
    livre_minimo: float = 0.0
    alcance_minimo: float = 0.15        # estrada vista abaixo disto = perdido
    confianca_minima: float = 0.25      # bermas achadas em menos linhas do que isto = sem estrada
    # Só recua (marcha atrás) se esteve numa estrada boa há pouco: num menu
    # ou noutro jogo, "perdido" é largar tudo e esperar, nunca carregar no S.
    recuar_so_apos_estrada_s: float = 3.0
    # ---- drift assistido ----------------------------------------------
    drift: bool = True
    drift_curva: float = 0.45           # desvio/curva acima disto dispara o drift
    drift_s: float = 0.45               # travão de mão carregado
    drift_pausa_s: float = 1.2          # entre dois drifts
    drift_acelerador: float = 0.9
    # ---- recuperação ----------------------------------------------------
    perdido_recuar_s: float = 1.2       # sem estrada este tempo → marcha atrás
    parado_recuar_s: float = 1.5        # a acelerar sem a imagem mexer → bateu
    recuo_s: float = 1.0
    # ---- teclas e segurança ---------------------------------------------
    teclas: Dict[str, str] = field(default_factory=lambda: {
        "acelerar": "w", "travar": "s", "esquerda": "a", "direita": "d",
        "travao_mao": "espaco"})
    fps: int = 30
    limite_min: float = 15.0            # o piloto desliga-se sozinho ao fim disto


def carregar(caminho: Path | None = None) -> ConfigPiloto:
    """Lê `piloto:` do config.yaml; o que faltar fica com o valor por omissão."""
    cfg = ConfigPiloto()
    try:
        import yaml

        dados = yaml.safe_load((caminho or RAIZ / "config.yaml").read_text(encoding="utf-8")) or {}
        sec = dados.get("piloto") or {}
    except Exception:
        return cfg
    validos = {f.name: f for f in fields(cfg)}
    for chave, valor in sec.items():
        if chave not in validos or valor is None:
            continue
        atual = getattr(cfg, chave)
        if isinstance(atual, list):
            try:
                valor = [tuple(float(x) for x in r) for r in valor if len(r) == 4]
            except (TypeError, ValueError):
                continue
        elif isinstance(atual, str):
            valor = str(valor)
        elif isinstance(atual, tuple):
            valor = tuple(float(v) for v in valor)
            if len(valor) != len(atual):
                continue
        elif isinstance(atual, dict):
            valor = {**atual, **{str(k): str(v) for k, v in dict(valor).items()}}
        elif isinstance(atual, bool):
            valor = bool(valor)
        elif isinstance(atual, int):
            valor = int(valor)
        elif isinstance(atual, float):
            valor = float(valor)
        setattr(cfg, chave, valor)
    return cfg
