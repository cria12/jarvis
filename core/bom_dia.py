# -*- coding: utf-8 -*-
"""Bom dia no WhatsApp: a VPS manda ao dono, todas as manhãs, o essencial.

O PEDIDO (18/10): acordar com uma mensagem do JARVIS — a data, o tempo da
Aveiro, o que toca hoje e duas ou três manchetes —, também com o
PC desligado. O resumo do dia já existia, mas era FALADO e só no PC: o dono
tinha de estar na sala, de manhã, e lembrar-se de o pedir.

Só na VPS (é ela que está sempre ligada e tem o canal do WhatsApp) e só se
o canal existir. A hora vem de JARVIS_BOM_DIA ("07:30" por omissão; "" ou
"0" desliga), sempre na hora de Portugal — o contentor pode estar em UTC.

UMA VEZ POR DIA, e o dia fica escrito em data/bom_dia.json: um contentor
que reinicia às 8h05 (o Easypanel substitui-o sem avisar) não pode mandar
o segundo bom dia. E com JANELA: se a VPS esteve em baixo e volta às 15h,
um "bom dia" à tarde é pior do que nenhum.

E o "bom dia" FALADO (ver `BomDiaFalado`): "Jarvis, bom dia" de manhã dá o
resumo do dia com as aulas — no PC pelo assistente, na VPS por
core/info_agora — uma vez por manhã; depois é só cumprimento.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Tuple

from core import avaliacoes, info_agora, look_do_dia
from core.resumo_dia import DIAS, MESES

ARQUIVO = "bom_dia.json"
HORA_PADRAO = "07:30"         # 22/10: o Tiago pediu 7:30 (antes das aulas das 8:30)
JANELA_H = 3            # depois da hora marcada, ainda vale a pena mandar
ESPERA_FALHA_S = 300.0  # a Evolution recusou: tentar de novo daqui a 5 min
INTERVALO_S = 30.0
MANCHETES = 3

# "O usuário se chama Tiago" é como a memória guarda o nome (ver
# memoria_permanente.bloco_para_prompt); as outras formas são as que o dono
# diz ("lembra que o meu nome é Tiago").
_NOME = re.compile(
    r"(?:se\s+chama|chama-se|me\s+chamo|chamo-me|meu\s+nome\s+[ée]|nome\s+(?:do\s+"
    r"(?:usu[áa]rio|utilizador|dono)\s+)?[ée])\s+(?P<nome>[A-ZÀ-Ú][a-zà-ÿ]+)")


def hora_marcada(valor: Optional[str] = None) -> Optional[Tuple[int, int]]:
    """(hora, minuto) de JARVIS_BOM_DIA, ou None (desligado ou ilegível)."""
    bruto = os.environ.get("JARVIS_BOM_DIA", HORA_PADRAO) if valor is None else valor
    bruto = (bruto or "").strip().lower()
    if bruto in ("", "0", "nao", "não", "off", "false"):
        return None
    m = re.fullmatch(r"(\d{1,2})(?:[:h](\d{2}))?", bruto)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if h > 23 or mi > 59:
        return None
    return h, mi


def nome_do_dono(memoria=None) -> str:
    """Da memória, se der; senão JARVIS_NOME_DONO; senão nenhum.

    O fato MAIS RECENTE ganha: o nome já foi corrigido uma vez (era Rui, o
    nome do pai; o dono é o Tiago), e o fato velho pode ainda estar lá."""
    if memoria is not None:
        try:
            for f in memoria.listar(limite=200):        # do mais novo ao mais velho
                m = _NOME.search(f.texto or "")
                if m:
                    return m.group("nome")
        except Exception:
            pass
    return (os.environ.get("JARVIS_NOME_DONO") or "").strip()


def montar_mensagem(cfg=None, assistente=None, agora: Optional[datetime] = None,
                    nome: Optional[str] = None) -> str:
    """O texto do bom dia. Cada parte falha sozinha: sem tempo ou sem notícias
    a mensagem sai na mesma, só mais curta."""
    from concurrent.futures import ThreadPoolExecutor

    agora = agora or info_agora.agora_local()
    if nome is None:
        nome = nome_do_dono(getattr(assistente, "memoria", None))
    linhas = [f"☀️ Bom dia{', ' + nome if nome else ''}! Hoje é "
              f"{DIAS[agora.weekday()]}, {agora.day} de {MESES[agora.month - 1]}."]
    with ThreadPoolExecutor(max_workers=3) as ex:
        f_tempo = ex.submit(info_agora.tempo, cfg, "hoje")
        f_noticias = ex.submit(info_agora.secao_noticias, cfg)
        try:
            from core import horario

            aulas = horario.para_o_bom_dia(agora.replace(tzinfo=None))
        except Exception:
            aulas = ""
        try:
            tarefas = info_agora.tarefas_de_hoje(assistente, agora)
        except Exception:
            tarefas = []
        f_look = None
        if look_do_dia.ligado():          # 07/11: o look do app Guarda-Roupa
            agenda = look_do_dia.resumo_da_agenda(agora.replace(tzinfo=None), tarefas)
            f_look = ex.submit(look_do_dia.secao, agenda)
        tempo = info_agora._resultado(f_tempo)
        if tempo:
            linhas.append(f"🌤️ {tempo}")
        if aulas:
            linhas.append(aulas)
        # 11/11: a contagem dos testes e trabalhos das próximas duas semanas
        # (core/avaliacoes.py), logo a seguir às aulas. Sem nada, não aparece.
        aval = avaliacoes.para_o_bom_dia(cfg, assistente, agora.replace(tzinfo=None))
        if aval:
            linhas.append(aval)
        if tarefas:
            linhas.append("⏰ Para hoje:\n" + "\n".join(f"• {h} {o}" for h, o in tarefas[:6]))
        if f_look is not None:
            try:
                look = f_look.result(timeout=look_do_dia.TIMEOUT_S + 5)
            except Exception:
                look = f"{look_do_dia.TITULO}: o Guarda-Roupa não respondeu a tempo."
            if look:
                linhas.append(look)
        sec = info_agora._resultado(f_noticias)
        itens = list(getattr(sec, "itens", None) or []) if sec is not None else []
        itens = [i for i in itens if isinstance(i, dict) and i.get("titulo")]
        if itens:
            linhas.append("📰 Manchetes:\n" + "\n".join(
                f"• {i['titulo']}" + (f" ({i['fonte']})" if i.get("fonte") else "")
                for i in itens[:MANCHETES]))
    return "\n\n".join(linhas)


# ================================================== "bom dia" FALADO
# O PEDIDO (23/10): "Jarvis, bom dia" de manhã devia dar o resumo do dia — a
# data, o tempo, as aulas de hoje — sem ter de dizer "resumo do dia". Mas só
# UMA VEZ por manhã: ao segundo "bom dia" (a entrar na cozinha, a voltar ao
# PC), ouvir o boletim inteiro outra vez é castigo. Daí em diante, "bom dia"
# volta a ser cumprimento.
#
# SÓ O CUMPRIMENTO SOZINHO: "bom dia, segue o relatório" ditado, "manda bom
# dia ao pai" ou "bom dia, quais são as permissões?" não são isto — têm
# mais coisa, e essa coisa é o pedido.
ARQUIVO_FALADO = "bom_dia_falado.json"
MANHA = (5, 12)          # das 5h ao meio-dia: depois disso é "boa tarde"
_SO_BOM_DIA = re.compile(
    r"^\s*(?:(?:ei|oi|ol[áa])[\s,!.]*)?bo[mn]\s+dia(?:[\s,!.]+(?:a\s+todos|pessoal|chefe))?"
    r"[\s,!.?]*$", re.IGNORECASE)


def e_bom_dia(texto: str) -> bool:
    """A fala é só "bom dia" (com ou sem o nome do JARVIS)?"""
    from core.generator import remover_vocativo

    return bool(_SO_BOM_DIA.match(remover_vocativo(texto or "")))


def agora() -> datetime:
    """A hora do PC (já é a de casa). Função à parte para os testes."""
    return datetime.now()


def de_manha(agora: datetime) -> bool:
    return MANHA[0] <= agora.hour < MANHA[1]


class BomDiaFalado:
    """Quando o "bom dia" falado ainda dá o resumo: de manhã, uma vez por
    dia. O dia fica em data/bom_dia_falado.json — reiniciar o JARVIS às 9h
    (ou o contentor da VPS) não pode dar direito a um segundo boletim."""

    def __init__(self, pasta: Path) -> None:
        self.arquivo = Path(pasta) / ARQUIVO_FALADO

    def ultimo(self) -> str:
        try:
            return str(json.loads(self.arquivo.read_text(encoding="utf-8")).get("ultimo", ""))
        except (OSError, ValueError, AttributeError):
            return ""

    def pendente(self, agora: datetime) -> bool:
        return de_manha(agora) and self.ultimo() != agora.date().isoformat()

    def marcar(self, agora: datetime) -> None:
        try:
            self.arquivo.parent.mkdir(parents=True, exist_ok=True)
            self.arquivo.write_text(json.dumps({"ultimo": agora.date().isoformat()}),
                                    encoding="utf-8")
        except OSError:
            pass


def aulas_de_hoje(agora: datetime) -> str:
    """"Hoje, sexta-feira, há 3 aulas: …" — ou "" sem horário ou sem aulas
    (ao sábado, "não há aulas" no bom dia é ruído)."""
    try:
        from core import horario

        h = horario.carregar()
        dia = agora.date()
        if h is None or not h.aulas(dia):
            return ""
        return horario.lista_do_dia(h, dia, dia)
    except Exception:
        return ""


def cumprimento(nome: str = "") -> str:
    """O "bom dia" de volta, quando o resumo de hoje já foi dado."""
    return f"Bom dia{', ' + nome if nome else ''}! Em que posso ajudar?"


class RotinaBomDia:
    """Decide QUANDO mandar; o que mandar e por onde vem de fora (testável
    sem rede, sem WhatsApp e sem relógio verdadeiro)."""

    def __init__(self, pasta: Path, enviar: Callable[[str], bool],
                 montar: Callable[[], str], tem_canal: Callable[[], bool],
                 hora: Tuple[int, int], agora: Callable[[], datetime] = info_agora.agora_local,
                 registar: Callable[[str], object] = lambda _t: None) -> None:
        self.arquivo = Path(pasta) / ARQUIVO
        self.enviar, self.montar, self.tem_canal = enviar, montar, tem_canal
        self.hora, self.agora, self.registar = hora, agora, registar
        self._proxima_tentativa = 0.0
        self._parar = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------ estado
    def ultimo_envio(self) -> str:
        try:
            return str(json.loads(self.arquivo.read_text(encoding="utf-8")).get("ultimo", ""))
        except (OSError, ValueError, AttributeError):
            return ""

    def _marcar(self, dia: str) -> None:
        try:
            self.arquivo.write_text(json.dumps({"ultimo": dia}), encoding="utf-8")
        except OSError:
            pass

    # ----------------------------------------------------------- decidir
    def verificar(self, agora: Optional[datetime] = None) -> bool:
        """Manda se for a hora, ainda não tiver ido hoje e houver canal."""
        agora = agora or self.agora()
        dia = agora.date().isoformat()
        minutos = agora.hour * 60 + agora.minute
        inicio = self.hora[0] * 60 + self.hora[1]
        if not (inicio <= minutos < inicio + JANELA_H * 60):
            return False
        if self.ultimo_envio() == dia or time.time() < self._proxima_tentativa:
            return False
        if not self.tem_canal():
            return False
        try:
            texto = self.montar()
            ok = bool(texto) and bool(self.enviar(texto))
        except Exception as exc:
            ok = False
            self.registar(f"bom dia: falhou ({type(exc).__name__}: {exc})")
        if not ok:
            self._proxima_tentativa = time.time() + ESPERA_FALHA_S
            self.registar("bom dia: o WhatsApp não aceitou; tento de novo em 5 min")
            return False
        self._marcar(dia)
        self.registar("bom dia: enviado no WhatsApp")
        return True

    # ------------------------------------------------------------- laço
    def iniciar(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._laco, name="bom-dia", daemon=True)
        self._thread.start()

    def parar(self) -> None:
        self._parar.set()

    def _laco(self) -> None:
        # Uma exceção aqui mataria a thread em silêncio, e o bom dia deixava
        # de chegar sem ninguém saber porquê. Engole e tenta no próximo giro.
        while not self._parar.is_set():
            try:
                self.verificar()
            except Exception as exc:
                self.registar(f"bom dia: erro no laço ({type(exc).__name__}: {exc})")
            self._parar.wait(INTERVALO_S)
