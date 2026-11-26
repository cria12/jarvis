# -*- coding: utf-8 -*-
"""Agendador: tarefas que o JARVIS executa sozinho, na hora marcada.

Portado do `openjarvis.scheduler`: três tipos de horário, tarefas guardadas
em SQLite para sobreviverem a reinícios, e uma thread que acorda a cada
minuto para ver o que venceu.

    once      uma vez, numa data-hora            "2026-09-15T08:00"
    interval  a cada N segundos                  "3600"
    cron      cinco campos, minuto hora dia mês dow  "0 8 * * 1-5"

O QUE UMA TAREFA FAZ: manda uma PERGUNTA ao assistente, como se você tivesse
falado. É tudo. "resumo do dia" às oito vira o resumo falado às oito;
"indexar documentos" à meia-noite vira reindexação à meia-noite — pelo mesmo
caminho, com o mesmo portão de segurança, que a voz usa. Não existe um segundo
jeito de executar coisas só porque agora é o relógio quem fala.

CRON SEM DEPENDÊNCIA
O OpenJarvis usa `croniter` quando disponível e um parser mínimo sem ele.
Aqui só existe o parser mínimo, e ele cobre o que uma pessoa realmente
escreve: números, `*`, listas (1,3,5), faixas (1-5) e passos (*/15). Não
cobre nomes de mês, `L`, `W` nem `#` — e recusa em vez de adivinhar.

Fuso: LOCAL, sempre. O OpenJarvis usa UTC; para "às oito da manhã" ser às
oito da manhã, aqui é a hora do relógio da máquina.
"""
from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS tarefas (
    id          TEXT PRIMARY KEY,
    pergunta    TEXT NOT NULL,
    tipo        TEXT NOT NULL,          -- once | interval | cron
    valor       TEXT NOT NULL,
    falar       INTEGER DEFAULT 1,
    estado      TEXT DEFAULT 'ativa',   -- ativa | pausada | concluida | cancelada
    proxima     REAL,
    criada_em   REAL NOT NULL,
    ultima_em   REAL,
    execucoes   INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS execucoes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tarefa_id   TEXT NOT NULL,
    inicio      REAL NOT NULL,
    fim         REAL,
    ok          INTEGER,
    resultado   TEXT
);
CREATE INDEX IF NOT EXISTS idx_tarefas_proxima ON tarefas(estado, proxima);
"""

TIPOS = ("once", "interval", "cron")
INTERVALO_MINIMO_S = 60


# ------------------------------------------------------------------ cron
def _campo(expr: str, minimo: int, maximo: int) -> set:
    """Expande um campo cron em conjunto de inteiros. Levanta se não entender."""
    valores: set = set()
    for parte in expr.split(","):
        parte = parte.strip()
        passo = 1
        if "/" in parte:
            parte, p = parte.split("/", 1)
            passo = int(p)
            if passo <= 0:
                raise ValueError(f"passo inválido em '{expr}'")
        if parte == "*":
            ini, fim = minimo, maximo
        elif "-" in parte:
            a, b = parte.split("-", 1)
            ini, fim = int(a), int(b)
        else:
            ini = fim = int(parte)
        if not (minimo <= ini <= maximo and minimo <= fim <= maximo and ini <= fim):
            raise ValueError(f"'{parte}' fora de {minimo}-{maximo}")
        valores.update(range(ini, fim + 1, passo))
    return valores


def analisar_cron(expr: str) -> dict:
    partes = (expr or "").split()
    if len(partes) != 5:
        raise ValueError("cron precisa de 5 campos: minuto hora dia mês dia-da-semana")
    m, h, d, mes, dow = partes
    return {"min": _campo(m, 0, 59), "hora": _campo(h, 0, 23),
            "dia": _campo(d, 1, 31), "mes": _campo(mes, 1, 12),
            # cron: 0 e 7 são domingo. datetime.weekday(): segunda=0.
            "dow": {(x % 7) for x in _campo(dow, 0, 7)}}


def proxima_cron(expr: str, depois: datetime) -> datetime:
    """Primeiro instante depois de `depois` que casa. Varre minuto a minuto,
    limitado a um ano — cron inválido de propósito (30 de fevereiro) não pode
    virar laço infinito."""
    c = analisar_cron(expr)
    t = (depois + timedelta(minutes=1)).replace(second=0, microsecond=0)
    limite = depois + timedelta(days=366)
    while t < limite:
        if (t.minute in c["min"] and t.hour in c["hora"] and t.day in c["dia"]
                and t.month in c["mes"] and ((t.weekday() + 1) % 7) in c["dow"]):
            return t
        # pula rápido quando o dia não serve
        if t.day not in c["dia"] or t.month not in c["mes"] \
                or ((t.weekday() + 1) % 7) not in c["dow"]:
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        t += timedelta(minutes=1)
    raise ValueError(f"'{expr}' não acontece nos próximos 366 dias")


def calcular_proxima(tipo: str, valor: str, agora: Optional[float] = None) -> Optional[float]:
    agora = agora or time.time()
    if tipo == "once":
        alvo = datetime.fromisoformat(valor)
        return alvo.timestamp()
    if tipo == "interval":
        seg = float(valor)
        if seg < INTERVALO_MINIMO_S:
            raise ValueError(f"intervalo mínimo é {INTERVALO_MINIMO_S} s")
        return agora + seg
    if tipo == "cron":
        return proxima_cron(valor, datetime.fromtimestamp(agora)).timestamp()
    raise ValueError(f"tipo desconhecido: {tipo}. Use {', '.join(TIPOS)}")


# ---------------------------------------------------------------- modelo
@dataclass
class Tarefa:
    id: str
    pergunta: str
    tipo: str
    valor: str
    falar: bool
    estado: str
    proxima: Optional[float]
    criada_em: float
    ultima_em: Optional[float]
    execucoes: int

    def para_json(self) -> dict:
        d = self.__dict__.copy()
        d["proxima_txt"] = (time.strftime("%d/%m %H:%M", time.localtime(self.proxima))
                            if self.proxima else "")
        d["ultima_txt"] = (time.strftime("%d/%m %H:%M", time.localtime(self.ultima_em))
                           if self.ultima_em else "")
        return d


TENTATIVAS_LEMBRETE = 5
REPETIR_EM_S = 60.0


class Agendador:
    """Guarda as tarefas e as dispara. Quem executa é o `executor` injetado:
    `executor(pergunta, falar) -> str`. O agendador não sabe o que é um LLM."""

    def __init__(self, db_path: Path, executor: Optional[Callable[[str, bool], str]] = None,
                 intervalo_s: float = 60.0):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.executor = executor
        self.intervalo_s = intervalo_s
        self._parar = threading.Event()
        self._thread: Optional[threading.Thread] = None
        with closing(self._con()) as con:
            con.executescript(SCHEMA)
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, check_same_thread=False)
        con.row_factory = sqlite3.Row
        return con

    # ------------------------------------------------------------ CRUD
    def criar(self, pergunta: str, tipo: str, valor: str, falar: bool = True) -> Tarefa:
        pergunta = (pergunta or "").strip()
        if not pergunta:
            raise ValueError("a tarefa precisa de uma pergunta/ordem")
        if tipo not in TIPOS:
            raise ValueError(f"tipo deve ser um de {', '.join(TIPOS)}")
        proxima = calcular_proxima(tipo, valor)     # valida o valor também
        if tipo == "once" and proxima <= time.time():
            raise ValueError("essa data já passou")
        t = Tarefa(id=uuid.uuid4().hex[:12], pergunta=pergunta, tipo=tipo,
                   valor=valor, falar=falar, estado="ativa", proxima=proxima,
                   criada_em=time.time(), ultima_em=None, execucoes=0)
        with closing(self._con()) as con:
            con.execute(
                "INSERT INTO tarefas (id,pergunta,tipo,valor,falar,estado,proxima,"
                "criada_em,ultima_em,execucoes) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (t.id, t.pergunta, t.tipo, t.valor, int(t.falar), t.estado,
                 t.proxima, t.criada_em, None, 0))
            con.commit()
        return t

    def listar(self, estado: Optional[str] = None) -> List[Tarefa]:
        sql, args = "SELECT * FROM tarefas", []
        if estado:
            sql += " WHERE estado=?"
            args.append(estado)
        sql += " ORDER BY COALESCE(proxima, 1e18), criada_em"
        with closing(self._con()) as con:
            return [self._para_tarefa(r) for r in con.execute(sql, args)]

    def obter(self, id_: str) -> Optional[Tarefa]:
        with closing(self._con()) as con:
            r = con.execute("SELECT * FROM tarefas WHERE id=?", (id_,)).fetchone()
        return self._para_tarefa(r) if r else None

    def pausar(self, id_: str) -> bool:
        return self._mudar_estado(id_, "pausada", proxima=None)

    def retomar(self, id_: str) -> bool:
        t = self.obter(id_)
        if t is None or t.estado != "pausada":
            return False
        try:
            proxima = calcular_proxima(t.tipo, t.valor)
        except ValueError:
            return False
        return self._mudar_estado(id_, "ativa", proxima=proxima)

    def cancelar(self, id_: str) -> bool:
        return self._mudar_estado(id_, "cancelada", proxima=None)

    def _mudar_estado(self, id_: str, estado: str, proxima) -> bool:
        with closing(self._con()) as con:
            cur = con.execute("UPDATE tarefas SET estado=?, proxima=? WHERE id=?",
                              (estado, proxima, id_))
            con.commit()
            return cur.rowcount > 0

    def execucoes(self, id_: str, limite: int = 10) -> List[dict]:
        with closing(self._con()) as con:
            rows = con.execute(
                "SELECT * FROM execucoes WHERE tarefa_id=? ORDER BY id DESC LIMIT ?",
                (id_, limite)).fetchall()
        return [dict(r) for r in rows]

    def _para_tarefa(self, r: sqlite3.Row) -> Tarefa:
        return Tarefa(id=r["id"], pergunta=r["pergunta"], tipo=r["tipo"],
                      valor=r["valor"], falar=bool(r["falar"]), estado=r["estado"],
                      proxima=r["proxima"], criada_em=r["criada_em"],
                      ultima_em=r["ultima_em"], execucoes=r["execucoes"])

    # -------------------------------------------------------- execução
    def vencidas(self, agora: Optional[float] = None) -> List[Tarefa]:
        agora = agora or time.time()
        with closing(self._con()) as con:
            rows = con.execute(
                "SELECT * FROM tarefas WHERE estado='ativa' AND proxima IS NOT NULL "
                "AND proxima <= ? ORDER BY proxima", (agora,)).fetchall()
        return [self._para_tarefa(r) for r in rows]

    def executar(self, t: Tarefa) -> dict:
        """Roda UMA tarefa e reagenda. Nunca levanta: a thread não pode morrer."""
        inicio = time.time()
        ok, resultado = False, ""
        try:
            if self.executor is None:
                raise RuntimeError("agendador sem executor")
            resultado = self.executor(t.pergunta, t.falar) or ""
            ok = True
        except Exception as exc:
            resultado = f"{type(exc).__name__}: {exc}"
        fim = time.time()

        # Reagenda A PARTIR DE AGORA, não da hora prevista: se a máquina
        # dormiu e a tarefa venceu três vezes, roda uma e segue — não três.
        if t.tipo == "once" and not ok and t.execucoes < TENTATIVAS_LEMBRETE - 1:
            # Um lembrete que NÃO foi entregue (fila cheia, assistente fora
            # do ar) não está concluído. Antes ficava "concluida" do mesmo
            # jeito, e o painel mostrava como feito um aviso que ninguém ouviu.
            estado, proxima = "ativa", fim + REPETIR_EM_S
        elif t.tipo == "once":
            estado, proxima = "concluida", None
        else:
            estado = "ativa"
            try:
                proxima = calcular_proxima(t.tipo, t.valor, fim)
            except ValueError:
                estado, proxima = "pausada", None
        with closing(self._con()) as con:
            con.execute("INSERT INTO execucoes (tarefa_id,inicio,fim,ok,resultado) "
                        "VALUES (?,?,?,?,?)", (t.id, inicio, fim, int(ok), resultado[:2000]))
            con.execute("UPDATE tarefas SET estado=?, proxima=?, ultima_em=?, "
                        "execucoes=execucoes+1 WHERE id=?", (estado, proxima, fim, t.id))
            con.commit()
        return {"id": t.id, "ok": ok, "resultado": resultado, "proxima": proxima}

    def tique(self) -> List[dict]:
        """Uma volta do laço: executa tudo que venceu. Chamável por fora (testes)."""
        return [self.executar(t) for t in self.vencidas()]

    def iniciar(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._parar.clear()
        self._thread = threading.Thread(target=self._laco, name="agendador", daemon=True)
        self._thread.start()

    def parar(self) -> None:
        self._parar.set()

    def _laco(self) -> None:
        while not self._parar.wait(self.intervalo_s):
            try:
                self.tique()
            except Exception:
                pass    # a thread do relógio não morre por causa de uma tarefa

    def para_json(self) -> dict:
        return {"tarefas": [t.para_json() for t in self.listar()],
                "rodando": bool(self._thread and self._thread.is_alive())}
