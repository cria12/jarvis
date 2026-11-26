"""Um só ponto de entrada para rotinas, modo agente, foco, notas, hábitos e
privacidade.

O orquestrador (core/assistant.py) chama `tratar` uma vez, cedo no turno, e
recebe eventos ou None. Toda a lógica mora nos módulos de cada coisa; aqui
só a ORDEM entre eles — e a ordem é o contrato:

  1. respostas pendentes: o "confirmo" de apagar, o "sim" de um passo
     destrutivo de rotina. Têm de ganhar de tudo, como a confirmação da
     segurança ganha no orquestrador;
  2. modo agente e rotinas — só FORA de um plano a correr (um passo de
     rotina que dissesse o nome de outra rotina seria um laço);
  3. privacidade — idem: "apaga a memória" nunca vem de dentro de um plano;
  4. foco, hábitos e notas.

Vem ANTES da memória no orquestrador porque três frases daqui casavam lá:
"anota que…" (era guardar fato), "apaga o meu histórico" e "apaga a rotina
X" (eram "esquece…"). E antes das janelas: "foco de 25 minutos" casava com
"foco <janela>".
"""
from __future__ import annotations

import importlib
from pathlib import Path
from typing import Callable, Iterator, Optional

from core import foco as foco_mod
from core import historico as hist_mod
from core import privacidade as priv_mod
from core import produtividade as prod
from core.foco import Foco
from core import temporizador as temporizador_mod
from core.temporizador import Temporizadores
from core.modo_agente import ModoAgente
from core.plano import evento, resposta_final
from core.privacidade import Privacidade
from core.rotinas import Rotinas


def _com_acao(ferramenta: str, argumentos: dict, eventos: Iterator) -> Iterator:
    """Os eventos do turno precedidos de um "acao" — o mesmo formato que o
    loop de voz já repassa ao WebSocket ({"tipo": "acao", ...})."""
    yield evento("acao", ferramenta, sources=[{"argumentos": argumentos}])
    yield from eventos


def _de_outro_modulo(texto: str) -> bool:
    """A fala é de um detetor MAIS ESPECÍFICO que o "anota…" das notas?

    "anota leite na lista de compras" é da lista (core/listas.py), e "cria
    uma nota com as ideias do vídeo" pode ser do modo escrever. Os dois vêm
    depois do organizador no orquestrador; sem isto, a nota roubava-lhes a
    fala. Só para notas: "marca o hábito ler como feito" também casa nas
    listas ("marca X como feito"), mas "hábito" é o mais específico.
    E (11/11) "anota que tenho teste de Matemática na sexta" é dos testes e
    trabalhos (core/avaliacoes.py): ganha a data, a contagem e os lembretes.
    """
    for nome in ("core.listas", "core.escrever", "core.avaliacoes"):
        try:
            if importlib.import_module(nome).detectar(texto) is not None:
                return True
        except Exception:
            continue                       # módulo ausente neste ramo
    return False


class Organizador:
    def __init__(self, pasta: Path, db: Path, memoria=None, agendador=None,
                 gerar: Optional[Callable] = None, foco: Optional[Foco] = None,
                 historico_cfg=None):
        self.memoria = memoria
        self.notas = prod.Notas(memoria) if memoria is not None else None
        self.habitos = prod.Habitos(memoria) if memoria is not None else None
        self.rotinas = Rotinas(memoria) if memoria is not None else None
        self.agente = ModoAgente(gerar=gerar)
        self.privacidade = Privacidade(pasta, db, memoria=memoria, agendador=agendador)
        self.foco = foco or Foco()
        # "O que falámos hoje?" (core/historico.py): os resumos das sessões.
        self.historico = hist_mod.ConsultaHistorico(db, gerar=gerar, cfg=historico_cfg)
        # Profundidade de planos a correr (rotina ou agente). Os turnos são
        # sequenciais, mas um passo é um `ask` DENTRO do turno do plano.
        self._em_plano = 0
        # Quem leva o fim do foco: fala no PC e WhatsApp (ver ligar_avisos).
        self.falar: Optional[Callable[[str], object]] = None
        self.avisar: Optional[Callable[[str], object]] = None
        self.foco.notificar = self._fim_do_foco
        # "defina um temporizador de 1 minuto" (25/11): vários, em memória.
        self.temporizadores = Temporizadores(notificar=self._fim_do_foco)

    # --------------------------------------------------------- avisos
    def ligar_avisos(self, falar=None, avisar=None) -> None:
        """O loop de voz liga isto ao subir: `falar` diz no PC, `avisar`
        manda para o WhatsApp do dono (o mesmo dos lembretes)."""
        self.falar, self.avisar = falar, avisar

    def _fim_do_foco(self, texto: str) -> None:
        _notificacao_desktop(texto)
        for destino, prefixo in ((self.falar, ""), (self.avisar, "⏱️ ")):
            if destino is None:
                continue
            try:
                destino(prefixo + texto)
            except Exception:
                pass                  # um caminho a falhar não cala o outro

    # -------------------------------------------------------- despacho
    def tratar(self, assistente, ordem: str, stop_flag=None) -> Optional[Iterator]:
        """Eventos do turno, ou None se a fala não é de nenhum destes módulos."""
        t = (ordem or "").strip()
        if not t:
            return None

        # 1. respostas pendentes
        if self.privacidade.aguardando:
            texto = self.privacidade.confirmar(t)
            if texto is not None:
                return self._pronto(texto, "privacidade")
        if self.rotinas is not None and self.rotinas.aguardando:
            eventos = self.rotinas.continuar_pendente(assistente, t, stop_flag)
            if eventos is not None:
                return self._dentro_de_plano(eventos)

        if not self._em_plano:
            # 2. modo agente e rotinas
            pedido = self.agente.detectar(t)
            if pedido is not None:
                return self._dentro_de_plano(self.agente.tratar(assistente, pedido, stop_flag))
            if self.rotinas is not None:
                cmd = self.rotinas.detectar(t)
                if cmd is not None:
                    acao, arg = cmd
                    if acao == "correr":
                        return self._dentro_de_plano(
                            self.rotinas.correr(assistente, arg, stop_flag))
                    return self._pronto(self.rotinas.responder(acao, arg), "rotina")
            # 3. privacidade
            acao = priv_mod.detectar(t)
            if acao is not None:
                return self._pronto(self.privacidade.responder(acao), "privacidade")

        # 4. histórico, foco, hábitos, notas. O histórico primeiro: "o que
        # falámos hoje?" é uma pergunta sobre a conversa, não uma nota.
        dias = hist_mod.detectar(t)
        if dias is not None:
            return self._pronto(self.historico.responder(dias), "historico")
        cmd = temporizador_mod.detectar(t, ativo=self.temporizadores.ativo)
        if cmd is not None:
            return self._pronto(self.temporizadores.responder(*cmd), "temporizador",
                                dados=self.temporizadores.para_json())
        cmd = foco_mod.detectar(t, ativo=self.foco.ativo)
        if cmd is not None:
            return self._pronto(self.foco.responder(*cmd), "foco",
                                dados=self.foco.para_json())
        if self.memoria is not None:
            cmd = prod.detectar(t)
            if cmd is not None and cmd[0] == "nota" and _de_outro_modulo(t):
                cmd = None          # "anota leite na lista de compras" é da lista
            if cmd is not None:
                acao, arg = cmd
                modo = "habito" if "habito" in acao or acao == "sequencia" else "nota"
                if acao == "listar_habitos":
                    modo = "habito"
                texto = prod.responder(acao, arg, self.notas, self.habitos)
                dados = ({"notas": [n.para_json() for n in self.notas.listar(limite=20)]}
                         if modo == "nota" else {"habitos": self.habitos.resumo()})
                eventos = self._pronto(texto, modo, dados=dados)
                if acao == "nota":
                    # Como as listas (core/assistant.py): um evento "acao" diz
                    # que se ACRESCENTOU — a pílula mostra o cartão da nota.
                    eventos = _com_acao("nota", {"acao": "adicionar", "lista": "notas"},
                                        eventos)
                return eventos
        return None

    def _dentro_de_plano(self, eventos: Iterator) -> Iterator:
        """Marca o plano a correr enquanto os eventos dele são consumidos."""
        self._em_plano += 1
        try:
            yield from eventos
        finally:
            self._em_plano -= 1

    @staticmethod
    def _pronto(texto: str, modo: str, dados: Optional[dict] = None) -> Iterator:
        def gerar():
            yield evento("log", f"{modo}: {texto}")
            yield from resposta_final(texto, texto, modo, dados=dados)
        return gerar()


def _notificacao_desktop(texto: str) -> None:
    """Linux: um balão no ambiente de trabalho (notify-send), com som de
    alarme do tema. Quem tirou o headset ainda VÊ que o tempo acabou."""
    import shutil
    import subprocess
    import sys

    if not sys.platform.startswith("linux") or not shutil.which("notify-send"):
        return
    try:
        subprocess.Popen(["notify-send", "-u", "critical", "-a", "JARVIS",
                          "-h", "string:sound-name:alarm-clock-elapsed",
                          "JARVIS", texto], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception:
        pass
