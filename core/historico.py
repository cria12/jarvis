"""Histórico de conversa: quanto tempo fica, e o resumo de cada sessão.

    retenção   historico.retencao_dias (0 = para sempre): no arranque e uma vez
               por dia, apaga os TURNOS mais velhos (e os resumos deles)
    resumo     sem falar há historico.resumo_apos_min, a sessão acabou: um
               resumo curto fica guardado em resumos_sessao
    pergunta   "o que falámos hoje?", "resume a conversa de ontem"

SÓ O HISTÓRICO, NUNCA A MEMÓRIA
A retenção toca em duas tabelas: `turns` (a conversa) e `resumos_sessao`. Os
fatos (`fatos`) e as lápides (`fatos_removidos`) não são histórico: são o que
se pediu para lembrar, e as lápides são o que impede a VPS de devolver um
fato esquecido na sincronização seguinte. Apagar lápides "velhas" traria de
volta exatamente o que se mandou esquecer. O índice de texto dos turnos
(`turnos_idx`) acompanha sozinho, pelo gatilho de DELETE da memória
permanente.

O RESUMO É DO MODELO LOCAL, VIGIADO
O modelo resume com prazo; se falhar, demorar, devolver vazio, o pensamento
(<think>) ou uma recusa, fica o RECUO: "N turnos sobre: tópicos", com os
tópicos tirados das palavras mais repetidas do que o dono disse. Feio mas
verdadeiro — melhor do que um resumo inventado que depois é dito em voz alta
como "o que falámos ontem".

UMA SESSÃO É UM BLOCO DE TURNOS SEM PAUSAS LONGAS
Não há "início de sessão" na base (o Assistant é um só, `session_id` voz, e
o celular entra pelo mesmo). Uma pausa maior que resumo_apos_min parte os
turnos em sessões; um bloco só é resumido depois de fechado, isto é, quando
o último turno já tem esse tempo. Os blocos já resumidos ficam marcados pelo
id do último turno — reiniciar o JARVIS não resume duas vezes.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS resumos_sessao (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    inicio         REAL NOT NULL,
    fim            REAL NOT NULL,
    primeiro_turno INTEGER NOT NULL,
    ultimo_turno   INTEGER NOT NULL,
    n_turnos       INTEGER NOT NULL,
    texto          TEXT NOT NULL,
    origem         TEXT NOT NULL,
    criado_em      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_resumos_inicio ON resumos_sessao(inicio);
"""
DIA_S = 86400.0
# O que vai ao modelo: os últimos turnos de um bloco, cada um cortado. Uma
# sessão de duas horas não cabe no prompt, e o resumo de voz não precisa dela
# inteira.
MAX_TURNOS_PROMPT = 40
MAX_CHARS_TURNO = 240
MAX_CHARS_RESUMO = 500


@dataclass
class Turno:
    id: int
    papel: str
    texto: str
    quando: float


@dataclass
class Bloco:
    turnos: List[Turno] = field(default_factory=list)

    @property
    def inicio(self) -> float:
        return self.turnos[0].quando

    @property
    def fim(self) -> float:
        return self.turnos[-1].quando

    @property
    def n_falas(self) -> int:
        """Quantas vezes o dono falou (a "pergunta" de cada turno)."""
        return sum(1 for t in self.turnos if t.papel == "user") or len(self.turnos)


def _con(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db), timeout=10)
    con.executescript(SCHEMA)
    return con


# --------------------------------------------------------------- retenção
def aplicar_retencao(db: Path, dias: int, agora: Optional[float] = None) -> dict:
    """Apaga turnos (e resumos) com mais de `dias`. 0 = não apaga nada."""
    feito = {"turnos": 0, "resumos": 0}
    if int(dias or 0) <= 0 or not Path(db).exists():
        return feito
    limite = (agora if agora is not None else time.time()) - int(dias) * DIA_S
    with closing(_con(Path(db))) as con:
        try:
            feito["turnos"] = con.execute("DELETE FROM turns WHERE created_at < ?",
                                          (limite,)).rowcount
        except sqlite3.OperationalError:
            pass                              # base sem conversas ainda
        feito["resumos"] = con.execute("DELETE FROM resumos_sessao WHERE fim < ?",
                                       (limite,)).rowcount
        con.commit()
        if feito["turnos"]:
            # Como em core/privacidade.py: sem o VACUUM o texto apagado fica
            # nas páginas livres do ficheiro. Ocupado (outra ligação a meio
            # de escrever) fica para a passagem de amanhã.
            try:
                con.execute("VACUUM")
            except sqlite3.OperationalError:
                pass
    return feito


# ----------------------------------------------------------------- blocos
def _turnos_depois(con: sqlite3.Connection, depois_de: int) -> List[Turno]:
    try:
        linhas = con.execute("SELECT id, role, content, created_at FROM turns "
                             "WHERE id > ? ORDER BY id", (depois_de,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [Turno(int(i), str(p), str(c or ""), float(q or 0)) for i, p, c, q in linhas]


def _partir(turnos: List[Turno], pausa_s: float) -> List[Bloco]:
    blocos: List[Bloco] = []
    for t in turnos:
        if not blocos or t.quando - blocos[-1].fim > pausa_s:
            blocos.append(Bloco())
        blocos[-1].turnos.append(t)
    return blocos


def blocos_pendentes(db: Path, pausa_s: float,
                     agora: Optional[float] = None) -> Tuple[List[Bloco], Optional[Bloco]]:
    """(blocos fechados por resumir, bloco aberto ou None)."""
    if not Path(db).exists():
        return [], None
    agora = agora if agora is not None else time.time()
    with closing(_con(Path(db))) as con:
        ultimo = con.execute("SELECT COALESCE(MAX(ultimo_turno), 0) "
                             "FROM resumos_sessao").fetchone()[0]
        blocos = _partir(_turnos_depois(con, int(ultimo)), pausa_s)
    if blocos and agora - blocos[-1].fim < pausa_s:
        return blocos[:-1], blocos[-1]
    return blocos, None


# ----------------------------------------------------------------- resumir
_PARAGEM = set("""
a o as os um uma uns umas de da do das dos em na no nas nos por para pra pro
com sem sobre que quem qual quais quando onde como porque porquê se nao não
sim e ou mas mais menos muito muita muitos muitas pouco ja já ainda tambem
também so só isso isto aquilo esse essa este esta esses essas estes estas ele
ela eles elas eu tu voce você voces vocês nos nós me te lhe lhes meu minha
meus minhas teu tua seu sua nosso nossa aqui ali la lá agora hoje ontem
amanha amanhã dia vez vezes coisa coisas favor obrigado obrigada jarvis
olá ola bom boa tarde noite manhã manha entao então pode podes poderia quero
queria preciso faz fazer diz dizer abre abrir mete pôr poe põe tem ter estou
esta está estão sao são ser foi era vai vou ver dar fica ficar qualquer
""".split())


def _sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto)
                   if unicodedata.category(c) != "Mn")


def topicos(turnos: List[Turno], n: int = 4) -> List[str]:
    """As palavras com conteúdo mais repetidas no que o DONO disse. As
    respostas do JARVIS ficam de fora: repetem a pergunta e enchem-se de
    "claro" e "aqui está"."""
    contagem: Counter = Counter()
    primeira: dict = {}
    for i, t in enumerate(x for x in turnos if x.papel == "user"):
        for p in re.findall(r"[\wÀ-ÿ]+", t.texto.lower()):
            if len(p) < 4 or p.isdigit() or p in _PARAGEM or _sem_acento(p) in _PARAGEM:
                continue
            contagem[p] += 1
            primeira.setdefault(p, i)
    ordem = sorted(contagem, key=lambda p: (-contagem[p], primeira[p]))
    return ordem[:n]


def resumo_de_recuo(bloco: Bloco) -> str:
    n = bloco.n_falas
    base = f"{n} turno{'' if n == 1 else 's'}"
    ts = topicos(bloco.turnos)
    return f"{base} sobre: {', '.join(ts)}" if ts else base


def _prompt(bloco: Bloco) -> List[dict]:
    linhas = []
    for t in bloco.turnos[-MAX_TURNOS_PROMPT:]:
        quem = "Utilizador" if t.papel == "user" else "JARVIS"
        texto = " ".join(t.texto.split())[:MAX_CHARS_TURNO]
        linhas.append(f"{quem}: {texto}")
    return [
        {"role": "system", "content": (
            "Resume os ASSUNTOS desta conversa entre o utilizador e o JARVIS "
            "numa ou duas frases curtas, no máximo 40 palavras, em português. "
            "Só o que aparece na conversa; não inventes nada; sem saudações, "
            "sem listas, sem comentários sobre o pedido.")},
        {"role": "user", "content": "\n".join(linhas)},
    ]


_RECUSA = re.compile(r"^\s*(?:desculp|lamento|não posso|nao posso|como (?:um )?modelo|"
                     r"sou um modelo|i can|i'm sorry|sorry)", re.IGNORECASE)


def _resumo_aceitavel(texto: str) -> str:
    """O texto limpo, ou "" se não serve como resumo."""
    t = re.sub(r"<think>.*?(?:</think>|$)", "", texto or "", flags=re.DOTALL | re.IGNORECASE)
    t = " ".join(t.replace("*", "").split()).strip(" \"'")
    if len(t) < 8 or len(t) > MAX_CHARS_RESUMO or _RECUSA.match(t):
        return ""
    return t


def _com_prazo(fn: Callable[[], str], prazo_s: float) -> Optional[str]:
    """Corre `fn` numa thread; None se não acabar no prazo ou levantar. A
    thread que passou do prazo é abandonada (daemon): o Ollama acaba sozinho,
    e o resumo não fica à espera dele."""
    saida: dict = {}

    def correr():
        try:
            saida["t"] = fn()
        except Exception as exc:          # registado como recuo, não propagado
            saida["e"] = exc

    th = threading.Thread(target=correr, name="resumo-sessao", daemon=True)
    th.start()
    th.join(max(0.1, float(prazo_s)))
    if th.is_alive() or "e" in saida:
        return None
    return saida.get("t")


def resumir(bloco: Bloco, gerar: Optional[Callable[[List[dict]], str]] = None,
            prazo_s: float = 45.0) -> Tuple[str, str]:
    """(texto, origem) — origem "modelo" ou "recuo"."""
    if gerar is not None:
        texto = _resumo_aceitavel(_com_prazo(lambda: gerar(_prompt(bloco)), prazo_s) or "")
        if texto:
            return texto, "modelo"
    return resumo_de_recuo(bloco), "recuo"


def guardar(db: Path, bloco: Bloco, texto: str, origem: str,
            agora: Optional[float] = None) -> None:
    with closing(_con(Path(db))) as con:
        con.execute(
            "INSERT INTO resumos_sessao (inicio, fim, primeiro_turno, ultimo_turno, "
            "n_turnos, texto, origem, criado_em) VALUES (?,?,?,?,?,?,?,?)",
            (bloco.inicio, bloco.fim, bloco.turnos[0].id, bloco.turnos[-1].id,
             bloco.n_falas, texto, origem, agora if agora is not None else time.time()))
        con.commit()


def resumir_fechados(db: Path, pausa_s: float, gerar=None, prazo_s: float = 45.0,
                     agora: Optional[float] = None, limite: int = 20) -> int:
    """Resume e guarda os blocos fechados ainda sem resumo. Devolve quantos."""
    fechados, _aberto = blocos_pendentes(db, pausa_s, agora)
    feitos = 0
    for bloco in fechados[:limite]:
        texto, origem = resumir(bloco, gerar, prazo_s)
        guardar(db, bloco, texto, origem, agora)
        feitos += 1
    return feitos


@dataclass
class Resumo:
    inicio: float
    fim: float
    n_turnos: int
    texto: str
    origem: str

    def para_json(self) -> dict:
        return {"inicio": datetime.fromtimestamp(self.inicio).isoformat(timespec="minutes"),
                "fim": datetime.fromtimestamp(self.fim).isoformat(timespec="minutes"),
                "turnos": self.n_turnos, "texto": self.texto, "origem": self.origem}


def resumos_entre(db: Path, de: float, ate: float) -> List[Resumo]:
    if not Path(db).exists():
        return []
    with closing(_con(Path(db))) as con:
        linhas = con.execute("SELECT inicio, fim, n_turnos, texto, origem FROM resumos_sessao "
                             "WHERE inicio >= ? AND inicio < ? ORDER BY inicio",
                             (de, ate)).fetchall()
    return [Resumo(float(a), float(b), int(n), str(t), str(o)) for a, b, n, t, o in linhas]


# ---------------------------------------------------------- a pergunta
_FALAMOS = r"(?:fal[aá]mos|falamos|convers[aá]mos|conversamos)"
_DIA = r"(hoje|ontem|anteontem)"
PADRAO = re.compile(
    r"^\s*(?:"
    # "o que (é que) falámos hoje?", "sobre o que falamos ontem", "do que conversámos hoje"
    r"(?:(?:sobre|de)\s+)?(?:o\s+)?(?:que|qu[eê])\s+(?:[eé]\s+que\s+)?(?:n[oó]s\s+)?"
    + _FALAMOS + r"\s+" + _DIA +
    r"|(?:do|sobre\s+o)\s+que\s+(?:[eé]\s+que\s+)?(?:n[oó]s\s+)?" + _FALAMOS + r"\s+" + _DIA +
    # "resume a conversa de ontem", "faz um resumo das conversas de hoje"
    r"|(?:resume|resumir|resuma|faz(?:-me)?\s+um\s+resumo|fa[çc]a\s+um\s+resumo|resumo)"
    r"\s+(?:d?[ao]s?\s+)?(?:nossas?\s+)?conversas?\s+(?:de\s+)?" + _DIA +
    r")\s*[?.!]*\s*$",
    re.IGNORECASE,
)


def detectar(texto: str) -> Optional[int]:
    """Quantos dias para trás (0 hoje, 1 ontem, 2 anteontem), ou None."""
    m = PADRAO.match(texto or "")
    if not m:
        return None
    dia = next((g for g in m.groups() if g), "hoje").lower()
    return {"hoje": 0, "ontem": 1, "anteontem": 2}[dia]


def _janela_do_dia(dias_atras: int, agora: float) -> Tuple[float, float]:
    hoje = datetime.fromtimestamp(agora).replace(hour=0, minute=0, second=0, microsecond=0)
    ini = hoje - timedelta(days=dias_atras)
    return ini.timestamp(), (ini + timedelta(days=1)).timestamp()


def _hora(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M")


class ConsultaHistorico:
    """Responde a "o que falámos hoje/ontem?" a partir dos resumos."""

    def __init__(self, db: Path, gerar=None, cfg=None,
                 relogio: Callable[[], float] = time.time):
        self.db = Path(db)
        self.gerar = gerar
        self.cfg = cfg                   # HistoricoCfg EM USO: lido a cada pergunta
        self._relogio = relogio

    @property
    def pausa_s(self) -> float:
        return float(getattr(self.cfg, "resumo_apos_min", 30.0) or 30.0) * 60.0

    def responder(self, dias_atras: int) -> str:
        agora = self._relogio()
        de, ate = _janela_do_dia(dias_atras, agora)
        nome = {0: "Hoje", 1: "Ontem", 2: "Anteontem"}[dias_atras]
        # Quem pergunta está à espera: o modelo tem um prazo curto, e o que
        # não couber nele fica com o recuo (guardado na mesma).
        gerar = self.gerar if getattr(self.cfg, "resumo_com_modelo", True) else None
        try:
            resumir_fechados(self.db, self.pausa_s, gerar, prazo_s=8.0, agora=agora)
        except sqlite3.Error:
            pass
        partes = [f"às {_hora(r.inicio)}, {r.texto.rstrip('.')}"
                  for r in resumos_entre(self.db, de, ate)]
        _fechados, aberto = blocos_pendentes(self.db, self.pausa_s, agora)
        if aberto is not None and de <= aberto.inicio < ate:
            partes.append(f"desde as {_hora(aberto.inicio)}, {resumo_de_recuo(aberto)}")
        if not partes:
            return f"{nome} ainda não conversámos." if dias_atras == 0 \
                else f"{nome} não conversámos, ou essa conversa já não está guardada."
        partes = partes[-5:]
        if len(partes) == 1:
            return f"{nome} falámos uma vez: {partes[0]}."
        return f"{nome} tivemos {len(partes)} conversas: " + "; ".join(partes) + "."


# ------------------------------------------------------------- a vigia
class VigiaHistorico:
    """A thread que aplica a retenção (no arranque e uma vez por dia) e
    resume as sessões que acabaram. `cfg` devolve o HistoricoCfg em uso —
    uma função, para as definições do painel valerem sem reiniciar.

    `ocupado` diz se há um turno a correr: o resumo não disputa o Ollama com
    quem está à espera de uma resposta."""

    INTERVALO_S = 60.0

    def __init__(self, db: Path, cfg: Callable[[], object], gerar=None,
                 ocupado: Callable[[], bool] = lambda: False,
                 registar: Callable[[str], None] = lambda t: None,
                 relogio: Callable[[], float] = time.time):
        self.db = Path(db)
        self._cfg = cfg
        self.gerar = gerar
        self._ocupado = ocupado
        self._registar = registar
        self._relogio = relogio
        self._ultima_retencao: Optional[float] = None
        self._parar = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def passo(self) -> dict:
        """Uma passagem; devolve o que fez (os testes chamam isto direto)."""
        cfg = self._cfg()
        agora = self._relogio()
        feito = {"retencao": None, "resumos": 0}
        if self._ultima_retencao is None or agora - self._ultima_retencao >= DIA_S:
            self._ultima_retencao = agora
            dias = int(getattr(cfg, "retencao_dias", 0) or 0)
            if dias > 0:
                r = aplicar_retencao(self.db, dias, agora)
                feito["retencao"] = r
                if r["turnos"] or r["resumos"]:
                    self._registar(f"histórico: apaguei {r['turnos']} mensagens e "
                                   f"{r['resumos']} resumos com mais de {dias} dias")
        if getattr(cfg, "resumos", True) and not self._ocupado():
            pausa = float(getattr(cfg, "resumo_apos_min", 30.0) or 30.0) * 60.0
            gerar = self.gerar if getattr(cfg, "resumo_com_modelo", True) else None
            feito["resumos"] = resumir_fechados(
                self.db, pausa, gerar, float(getattr(cfg, "prazo_resumo_s", 45.0)),
                agora, limite=3)
        return feito

    def _laco(self) -> None:
        while not self._parar.is_set():
            try:
                self.passo()
            except Exception as exc:        # a vigia nunca morre por um erro
                self._registar(f"histórico: {type(exc).__name__}: {exc}")
            self._parar.wait(self.INTERVALO_S)

    def iniciar(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._laco, name="historico",
                                            daemon=True)
            self._thread.start()

    def parar(self) -> None:
        self._parar.set()
