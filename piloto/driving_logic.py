# -*- coding: utf-8 -*-
"""Decisão: da estrada vista (Visao) → volante, acelerador e drift.

  cruzeiro  volante = P·(desvio + peso·posição) + D·(variação do erro);
            acelerador cai com a curva.
  drift     curva forte → travão de mão um instante, volante todo para o
            lado da curva, acelerador quase todo (para manter o ângulo).
  perdido   sem estrada à vista: solta o acelerador; se durar E se estava
            numa estrada há pouco, marcha atrás com o volante ao contrário.
  sem estrada  nunca a viu (menu aberto, outro jogo): larga tudo e espera.
  preso     a acelerar e a imagem não mexe (bateu numa barreira): marcha
            atrás para se soltar.

Pura e determinística (o relógio vem de fora) — os testes correm sem jogo.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from piloto.config import ConfigPiloto
from piloto.vision_pipeline import Visao


@dataclass
class Comando:
    volante: float = 0.0         # -1 (esquerda) … +1 (direita)
    acelerador: float = 0.0      # -1 (trava/marcha atrás) … +1
    travao_mao: bool = False
    estado: str = "parado"       # cruzeiro | drift | perdido | recuar


def _limitar(x: float, a: float = -1.0, b: float = 1.0) -> float:
    return max(a, min(b, x))


class Piloto:
    # Abaixo disto (média de diferença entre quadros, 0-255) a imagem "não mexe".
    MOVIMENTO_PARADO = 1.2

    def __init__(self, cfg: ConfigPiloto):
        self.cfg = cfg
        self._erro_ant: Optional[float] = None
        self._volante_ant = 0.0
        self._perdido_desde: Optional[float] = None
        self._estrada_boa_em: Optional[float] = None
        self._quieto_desde: Optional[float] = None     # a imagem parada, sem contar recuos
        self._parado_desde: Optional[float] = None
        self._recuar_ate = 0.0
        self._recuar_volante = 0.0
        self._drift_ate = 0.0
        self._drift_lado = 0.0
        self._drift_pronto = 0.0

    def decidir(self, v: Visao, agora: float) -> Comando:
        cfg = self.cfg
        # ---- a recuar (decisão de um quadro anterior) ---------------------
        if agora < self._recuar_ate:
            return Comando(self._recuar_volante, -1.0, False, "recuar")

        # ---- perdido: nenhuma estrada à vista -------------------------------
        if (not v.estrada_vista or v.alcance < cfg.alcance_minimo
                or v.confianca < cfg.confianca_minima):
            recente = (self._estrada_boa_em is not None
                       and agora - self._estrada_boa_em <= cfg.recuar_so_apos_estrada_s)
            if not recente:
                # Menu, outro jogo, ecrã de carregamento: nada a conduzir.
                self._perdido_desde = None
                self._volante_ant = 0.0
                return Comando(0.0, 0.0, False, "sem estrada")
            if self._perdido_desde is None:
                self._perdido_desde = agora
            if agora - self._perdido_desde >= cfg.perdido_recuar_s:
                return self._recuar(agora)
            return Comando(self._volante_ant * 0.5, 0.0, False, "perdido")
        self._perdido_desde = None
        self._estrada_boa_em = agora

        # ---- volante: P + D -------------------------------------------------
        erro = v.desvio + cfg.peso_posicao * v.posicao
        d = 0.0 if self._erro_ant is None else erro - self._erro_ant
        self._erro_ant = erro
        volante = _limitar(cfg.sensibilidade_curva * erro + cfg.amortecimento * d)
        if abs(volante) < cfg.zona_morta:
            volante = 0.0

        # ---- preso: a acelerar e nada mexe ----------------------------------
        if v.movimento < self.MOVIMENTO_PARADO:
            if self._parado_desde is None:
                self._parado_desde = agora
            if self._quieto_desde is None:
                self._quieto_desde = agora
            # Já recuou uma vez e a imagem continua parada: não é um carro
            # contra a parede, é um menu ou um ecrã de carregamento (28/10: a
            # loja do "Drive A Kukirin" levava marchas atrás em ciclo).
            if agora - self._quieto_desde >= cfg.parado_recuar_s + cfg.recuo_s + 1.0:
                self._volante_ant = 0.0
                return Comando(0.0, 0.0, False, "imagem parada")
            if agora - self._parado_desde >= cfg.parado_recuar_s:
                return self._recuar(agora)
        else:
            self._parado_desde = None
            self._quieto_desde = None

        # ---- drift assistido ------------------------------------------------
        forca = max(abs(v.desvio), abs(v.curva))
        if agora < self._drift_ate:
            return Comando(self._drift_lado, cfg.drift_acelerador, True, "drift")
        if cfg.drift and forca >= cfg.drift_curva and agora >= self._drift_pronto:
            lado = v.desvio if abs(v.desvio) >= abs(v.curva) else v.curva
            self._drift_lado = 1.0 if lado > 0 else -1.0
            self._drift_ate = agora + cfg.drift_s
            self._drift_pronto = agora + cfg.drift_s + cfg.drift_pausa_s
            self._volante_ant = self._drift_lado
            return Comando(self._drift_lado, cfg.drift_acelerador, True, "drift")

        # ---- cruzeiro -------------------------------------------------------
        acel = cfg.velocidade * (1.0 - cfg.abrandar_curva * min(1.0, forca * 1.5))
        if v.livre_frente < cfg.livre_minimo:
            acel = -0.5                           # algo mesmo à frente: trava
        self._volante_ant = volante
        return Comando(volante, _limitar(acel), False, "cruzeiro")

    def _recuar(self, agora: float) -> Comando:
        # Marcha atrás com o volante AO CONTRÁRIO de onde ia: a traseira
        # roda para o lado certo e a frente fica de novo virada à estrada.
        self._recuar_ate = agora + self.cfg.recuo_s
        self._recuar_volante = -1.0 if self._volante_ant > 0 else 1.0 if self._volante_ant < 0 else 0.0
        self._perdido_desde = None
        self._parado_desde = None
        self._erro_ant = None
        return Comando(self._recuar_volante, -1.0, False, "recuar")
