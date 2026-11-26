"""Privacidade: exportar tudo o que o JARVIS guarda, e apagar com rede.

    "exporta os meus dados"  -> data/exportacoes/<data>.json
    "apaga o meu histórico"  -> pergunta; "confirmo" -> cópia + apaga as conversas
    "apaga a memória"        -> pergunta; "confirmo" -> cópia + esquece os fatos

A EXPORTAÇÃO É LEGÍVEL, NÃO UM DUMP
Um JSON com secções que uma pessoa entende (memória, notas, hábitos, rotinas,
agendamentos, histórico), não a cópia da base SQLite. Ficam de FORA de
propósito o token, o pareamento da ponte e as credenciais do WhatsApp: a
exportação é para levar os SEUS dados, e um ficheiro destes acaba anexado a
e-mails; segredos não têm nada que ir lá.

APAGAR PEDE A PALAVRA CERTA, E FAZ CÓPIA ANTES
"Sim" solto não chega: o "sim" a seguir a uma pergunta qualquer é o que mais
se diz ao JARVIS, e um mal-entendido aqui não tem volta. Pede "confirmo" (ou
"sim, apaga"). E antes de apagar, sempre, uma cópia de segurança da base pela
API de backup do SQLite — consistente mesmo com o JARVIS a escrever nela — em
data/backups. Apagar sem cópia seria a única operação do projeto sem desfazer.

ESQUECER, NÃO DELETE CRU
A memória apaga-se fato a fato com `esquecer`, que deixa a lápide: a ponte
leva-a à VPS e o fato some lá também. Um DELETE direto na tabela apagaria só
deste lado, e a próxima sincronização traria tudo de volta da VPS.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

JANELA_CONFIRMACAO_S = 60.0
_FIM = r"\s*[.!?]*\s*$"

PADRAO_EXPORTAR = re.compile(
    r"^\s*(?:export[ae]r?|descarreg[ae]r?|baix[ae]r?|guard[ae]r?)\s+"
    r"(?:(?:todos\s+)?os\s+)?(?:meus\s+)?dados(?:\s+tod[oa]s)?" + _FIM,
    re.IGNORECASE,
)
PADRAO_APAGAR_HISTORICO = re.compile(
    r"^\s*(?:apag[ae]r?|limp[ae]r?|delet[ae]r?|elimin[ae]r?|esvazi[ae]r?)\s+"
    r"(?:todo\s+)?(?:o\s+)?(?:meu\s+|nosso\s+|teu\s+)?hist[óo]rico"
    r"(?:\s+(?:de|das)\s+conversas?)?(?:\s+todo)?" + _FIM
    + r"|^\s*(?:apag[ae]r?|limp[ae]r?)\s+(?:as\s+)?(?:nossas\s+|minhas\s+)?conversas" + _FIM,
    re.IGNORECASE,
)
PADRAO_APAGAR_MEMORIA = re.compile(
    r"^\s*(?:apag[ae]r?|limp[ae]r?|delet[ae]r?|elimin[ae]r?|esvazi[ae]r?|zer[ae]r?)\s+"
    r"(?:toda\s+)?(?:a\s+)?(?:tua\s+|sua\s+|minha\s+)?mem[óo]ria(?:\s+toda|\s+inteira)?" + _FIM
    + r"|^\s*esque[çc][ae]\s+tudo(?:\s+(?:sobre|de)\s+mim)?" + _FIM,
    re.IGNORECASE,
)
CONFIRMA = re.compile(
    r"^\s*(?:confirmo|confirmado|sim[,\s]+(?:pode\s+)?apag[ae]r?(?:\s+tudo)?"
    r"|pode\s+apagar|apaga(?:\s+tudo)?|sim[,\s]+confirmo)" + _FIM,
    re.IGNORECASE,
)
NEGA = re.compile(r"^\s*(?:n[ãa]o|cancela|deixa|esquece|para|nada|sim)\b", re.IGNORECASE)
# "sim" solto conta como NÃO de propósito (ver o topo): quem o diz recebe
# "não apaguei nada" e sabe que tem de dizer "confirmo".


def detectar(texto: str):
    t = (texto or "").strip()
    if PADRAO_EXPORTAR.match(t):
        return "exportar"
    if PADRAO_APAGAR_HISTORICO.match(t):
        return "apagar_historico"
    if PADRAO_APAGAR_MEMORIA.match(t):
        return "apagar_memoria"
    return None


class Privacidade:
    """`pasta` é a pasta de dados (a de jarvis.db); `db` a base das conversas
    e da memória; o resto é opcional e entra na exportação quando existe."""

    def __init__(self, pasta: Path, db: Path, memoria=None, agendador=None,
                 relogio: Callable[[], float] = time.time):
        self.pasta = Path(pasta)
        self.db = Path(db)
        self.memoria = memoria
        self.agendador = agendador
        self._relogio = relogio
        self._pendente: Optional[str] = None
        self._pedido_em = 0.0

    # ----------------------------------------------------------- exportar
    def dados(self) -> dict:
        from core.produtividade import Habitos, Notas
        from core.rotinas import Rotinas

        saida: dict = {"exportado_em": datetime.now().isoformat(timespec="seconds"),
                       "memoria": [], "notas": [], "listas": {}, "habitos": {}, "rotinas": {},
                       "agendamentos": [], "historico": []}
        if self.memoria is not None:
            from core.memoria_permanente import PREFIXO_LISTA

            saida["memoria"] = [f.para_json() for f in self.memoria.listar(limite=100000)]
            listas: dict = {}
            for f in reversed(self.memoria.listar(prefixo=PREFIXO_LISTA, limite=100000)):
                listas.setdefault(f.categoria[len(PREFIXO_LISTA):], []).append(f.texto)
            saida["listas"] = listas
            saida["notas"] = [n.para_json() for n in Notas(self.memoria).listar(limite=100000)]
            saida["habitos"] = Habitos(self.memoria).resumo()
            saida["rotinas"] = Rotinas(self.memoria).listar()
        if self.agendador is not None:
            saida["agendamentos"] = [t.para_json() for t in self.agendador.listar()]
        saida["historico"] = self._historico()
        saida["resumos_sessao"] = self._resumos()
        return saida

    def _resumos(self) -> list:
        """Os resumos das sessões (core/historico.py) também são dados teus."""
        if not self.db.exists():
            return []
        try:
            with closing(sqlite3.connect(self.db)) as con:
                linhas = con.execute("SELECT inicio, n_turnos, texto FROM resumos_sessao "
                                     "ORDER BY inicio").fetchall()
        except sqlite3.OperationalError:
            return []
        return [{"quando": datetime.fromtimestamp(float(i)).isoformat(timespec="minutes"),
                 "turnos": int(n), "texto": t} for i, n, t in linhas]

    def _historico(self) -> list:
        if not self.db.exists():
            return []
        try:
            with closing(sqlite3.connect(self.db)) as con:
                linhas = con.execute("SELECT session_id, role, content, created_at "
                                     "FROM turns ORDER BY id").fetchall()
        except sqlite3.OperationalError:
            return []                         # base sem conversas ainda
        return [{"sessao": s, "papel": p, "texto": c,
                 "quando": datetime.fromtimestamp(float(e or 0)).isoformat(timespec="seconds")}
                for s, p, c, e in linhas]

    def exportar(self) -> Path:
        pasta = self.pasta / "exportacoes"
        pasta.mkdir(parents=True, exist_ok=True)
        agora = datetime.fromtimestamp(self._relogio())
        destino = pasta / f"{agora:%Y-%m-%d}.json"
        if destino.exists():
            # Duas exportações no mesmo dia: a segunda não apaga a primeira.
            destino = pasta / f"{agora:%Y-%m-%d_%H%M%S}.json"
        destino.write_text(json.dumps(self.dados(), ensure_ascii=False, indent=2,
                                      default=str), encoding="utf-8")
        return destino

    def copia_de_seguranca(self) -> Optional[Path]:
        """Cópia consistente de jarvis.db (API de backup do SQLite)."""
        if not self.db.exists():
            return None
        pasta = self.pasta / "backups"
        pasta.mkdir(parents=True, exist_ok=True)
        agora = datetime.fromtimestamp(self._relogio())
        destino = pasta / f"{self.db.stem}-{agora:%Y-%m-%d_%H%M%S}.db"
        with closing(sqlite3.connect(self.db)) as origem, \
                closing(sqlite3.connect(destino)) as copia:
            origem.backup(copia)
        return destino

    # ------------------------------------------------------------- apagar
    def contar(self, alvo: str) -> int:
        if alvo == "apagar_memoria":
            return len(self.memoria.listar(limite=100000)) if self.memoria else 0
        try:
            with closing(sqlite3.connect(self.db)) as con:
                return int(con.execute("SELECT COUNT(*) FROM turns").fetchone()[0])
        except sqlite3.OperationalError:
            return 0

    def apagar_historico(self) -> int:
        with closing(sqlite3.connect(self.db)) as con:
            try:
                n = con.execute("DELETE FROM turns").rowcount
            except sqlite3.OperationalError:
                return 0
            # Os resumos das sessões (core/historico.py) SÃO o histórico, em
            # curto: apagar as conversas e deixá-los seria guardar o resumo
            # do que se pediu para apagar.
            try:
                con.execute("DELETE FROM resumos_sessao")
            except sqlite3.OperationalError:
                pass                          # ainda não houve resumo nenhum
            con.commit()
            # Sem o VACUUM o texto apagado continua nas páginas livres do
            # ficheiro, legível por quem abrir a base num editor hexadecimal.
            con.execute("VACUUM")
        return int(n)

    def apagar_memoria(self) -> int:
        if self.memoria is None:
            return 0
        n = 0
        for f in self.memoria.listar(limite=100000):
            n += int(self.memoria.esquecer(f.id))
        return n

    @property
    def aguardando(self) -> bool:
        if self._pendente and self._relogio() - self._pedido_em > JANELA_CONFIRMACAO_S:
            self._pendente = None
        return self._pendente is not None

    def pedir(self, alvo: str) -> str:
        n = self.contar(alvo)
        if alvo == "apagar_historico":
            if n == 0:
                return "O histórico de conversas já está vazio."
            oque = ("a mensagem" if n == 1 else f"as {n} mensagens") + " do histórico de conversas"
        else:
            if n == 0:
                return "A memória já está vazia."
            oque = (("o fato" if n == 1 else f"os {n} fatos")
                    + " que guardei sobre ti, aqui e na VPS. Notas, listas, hábitos e rotinas ficam")
        self._pendente, self._pedido_em = alvo, self._relogio()
        return (f"Isto apaga {oque}. Antes faço uma cópia de segurança. "
                f"Para apagar mesmo, diz: confirmo.")

    def confirmar(self, resposta: str) -> Optional[str]:
        """A resposta à pergunta. None = era outra conversa: o pedido de
        apagar cai e a fala segue o caminho normal (não se engole a pergunta
        seguinte só porque ficou um "confirma?" para trás)."""
        alvo, self._pendente = self._pendente, None
        if alvo is None:
            return None
        if not CONFIRMA.match(resposta or ""):
            if re.match(r"^\s*sim\b", resposta or "", re.IGNORECASE):
                return ("Para apagar preciso que digas a palavra confirmo. "
                        "Não apaguei nada; pede de novo se quiseres.")
            if NEGA.match(resposta or ""):
                return "Está bem, não apaguei nada."
            return None
        try:
            copia = self.copia_de_seguranca()
        except (OSError, sqlite3.Error) as exc:
            # Sem cópia, não se apaga: é a promessa feita na pergunta.
            return f"Não consegui fazer a cópia de segurança ({exc}), por isso não apaguei nada."
        if alvo == "apagar_historico":
            n = self.apagar_historico()
            feito = f"Apaguei {n} mensage{'m' if n == 1 else 'ns'} do histórico"
        else:
            n = self.apagar_memoria()
            feito = f"Esqueci {n} fato{'' if n == 1 else 's'}"
        onde = f" A cópia ficou em backups, {copia.name}." if copia else ""
        return feito + "." + onde

    def responder(self, acao: str) -> str:
        if acao == "exportar":
            destino = self.exportar()
            return f"Exportei os teus dados para a pasta exportacoes, ficheiro {destino.name}."
        return self.pedir(acao)
