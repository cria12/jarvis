"""Memória permanente e histórico pesquisável.

DUAS COISAS DIFERENTES, MESMO BANCO:

  FATOS      o que o assistente sabe sobre você e deve lembrar para sempre.
             "Meu editor é o VS Code", "trabalho com IA", "prefiro respostas
             curtas". Entram por comando explícito, não por adivinhação.

  HISTÓRICO  tudo que já foi conversado, pesquisável. A memória de conversa
             (core/memory.py) só devolve os últimos N turnos para o prompt;
             aqui você procura no que ficou para trás.

POR QUE FATOS NÃO SÃO EXTRAÍDOS AUTOMATICAMENTE
Seria tentador pedir ao LLM para "notar coisas importantes" e salvar sozinho.
Mas este projeto já mostrou três vezes que o modelo inventa com confiança —
inventou um contrato de locação, uma data de voo e um fundador de empresa. Uma
memória permanente populada por adivinhação vira uma fonte permanente de erro,
e pior: uma que o próprio assistente passa a citar como verdade. Os fatos
entram quando VOCÊ diz "Jarvis, lembre que ...".

BUSCA COM FTS5, COM QUEDA PARA LIKE
O SQLite do Python normalmente traz FTS5, que dá busca por relevância. Nem
toda build tem — e uma funcionalidade que quebra em outra máquina não serve.
Detectamos na criação e caímos para LIKE quando não houver.

A MESMA MEMÓRIA NO PC E NA VPS
Cada lado tem a sua base: "lembra que…" dito à Siri ficava só na VPS, e dito
ao microfone ficava só no PC. A ponte (interfaces/ponte.py) troca os fatos
quando liga e cada alteração logo a seguir. Para isso cada fato tem uma CHAVE
(o texto normalizado: o mesmo texto é o mesmo fato, venha de onde vier) e a
hora da última operação (`alterado_em`). Esquecer deixa uma LÁPIDE com data
em `fatos_removidos`: sem ela, o fato apagado num lado voltava na próxima
sincronização vindo do outro, que ainda o tinha. Conflito: a operação mais
recente ganha; num empate exato, ganha a remoção.
"""
from __future__ import annotations

import math
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

# Fatos desta categoria vão para TODAS as respostas (ver bloco_para_prompt).
CATEGORIA_IDENTIDADE = "identidade"
# Itens das listas por voz (core/listas.py) são fatos com categoria
# "lista-<nome>": assim viajam pela MESMA sincronização PC↔VPS, sem código
# novo de rede. Mas "leite" na lista de compras não é algo que se saiba sobre
# o dono — por isso estas categorias ficam FORA de `listar()` sem categoria,
# e com isso fora do prompt, do "o que sabes de mim" e do painel de fatos.
# Hífen e não dois-pontos: `validar_item` só aceita [\w-] na categoria, e a
# VPS já implantada transformaria "lista:compras" em "geral".
PREFIXO_LISTA = "lista-"

# O MESMO VALE PARA NOTAS, HÁBITOS E ROTINAS (core/produtividade.py,
# core/rotinas.py): fatos para viajarem pela sincronização, mas não "o que sei
# sobre ti" — "lê as minhas notas" tem o seu caminho, e uma rotina com "abre o
# Spotify" não deve entrar no prompt. Todas estas categorias PRIVADAS ficam
# fora da listagem normal, da busca por relevância e do "esquece…". Também
# com hífen ("habito-ler", "rotina-comecar-o-dia"), pelo mesmo motivo.
CATEGORIAS_PRIVADAS = ("nota",)
PREFIXOS_PRIVADOS = ("habito-", "rotina-", PREFIXO_LISTA)


def categoria_privada(categoria: Optional[str]) -> bool:
    c = categoria or ""
    return c in CATEGORIAS_PRIVADAS or c.startswith(PREFIXOS_PRIVADOS)


# O mesmo filtro em SQL. COALESCE: numa base antiga a categoria pode ser
# NULL, e `NULL NOT IN (...)` é NULL — o fato sumiria da listagem.
_SQL_SO_PUBLICAS = (
    "COALESCE(categoria, '') NOT IN ("
    + ",".join(f"'{c}'" for c in CATEGORIAS_PRIVADAS) + ")"
    + "".join(f" AND substr(COALESCE(categoria, ''), 1, {len(p)}) != '{p}'"
              for p in PREFIXOS_PRIVADOS))

SCHEMA = """
CREATE TABLE IF NOT EXISTS fatos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    texto      TEXT NOT NULL,
    categoria  TEXT DEFAULT 'geral',
    origem     TEXT DEFAULT 'usuario',
    criado_em  REAL NOT NULL,
    usado_em   REAL DEFAULT 0,
    usos       INTEGER DEFAULT 0,
    chave      TEXT,
    alterado_em REAL
);
CREATE INDEX IF NOT EXISTS idx_fatos_cat ON fatos(categoria);
CREATE TABLE IF NOT EXISTS fatos_removidos (
    chave       TEXT PRIMARY KEY,
    texto       TEXT NOT NULL,
    removido_em REAL NOT NULL
);
"""

# Sincronização (ver o topo do módulo). O que vem do outro lado é DADO, e
# entra limitado: só texto curto, categoria com cara de categoria, datas que
# são números. Nada disto é executado — vira uma linha na tabela de fatos.
MAX_TEXTO_SYNC = 500
MAX_ITENS_SYNC = 5000
# Um relógio adiantado do outro lado não pode dar a uma operação uma data
# "do futuro" que ganharia de tudo o que se fizesse aqui até lá.
FOLGA_RELOGIO_S = 60.0
# Uma operação local fica sempre ESTRITAMENTE depois da que ela desfaz, mesmo
# com duas no mesmo tique do relógio: num empate, a remoção ganharia, e
# "lembra" logo após "esquece" não chegaria ao outro lado.
_PASSO = 1e-3
_ROTULO_OK = re.compile(r"^[\w-]{1,40}$", re.UNICODE)

Observador = Callable[[List[dict]], None]


def chave_do_texto(texto: str) -> str:
    """O mesmo fato, escrito com outra caixa ou outros espaços, é o mesmo.

    `casefold` e não o lower() do SQLite: esse só conhece ASCII, e "Café" e
    "café" passavam por fatos diferentes.
    """
    t = (texto or "").strip().rstrip(".").strip()
    return " ".join(t.casefold().split())


def _numero(valor) -> Optional[float]:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    valor = float(valor)
    return valor if math.isfinite(valor) and valor > 0 else None


def validar_item(item, agora: float) -> Optional[dict]:
    """Um item de sincronização vindo do outro lado, limpo — ou None."""
    if not isinstance(item, dict):
        return None
    texto = item.get("texto")
    if not isinstance(texto, str):
        return None
    # Sem quebras de linha nem caracteres de controlo: o fato entra no prompt
    # como "- texto", e uma linha a mais seria uma instrução a mais.
    texto = " ".join("".join(c if c.isprintable() else " " for c in texto).split())
    texto = texto.rstrip(".").strip()
    if not 3 <= len(texto) <= MAX_TEXTO_SYNC:
        return None
    em = _numero(item.get("em"))
    if em is None:
        return None
    em = min(em, agora + FOLGA_RELOGIO_S)
    categoria = item.get("categoria")
    origem = item.get("origem")
    return {
        "texto": texto,
        "removido": item.get("removido") is True,
        "em": em,
        "criado_em": min(_numero(item.get("criado_em")) or em, em),
        "categoria": categoria if isinstance(categoria, str)
                     and _ROTULO_OK.match(categoria) else "geral",
        "origem": origem if isinstance(origem, str)
                  and _ROTULO_OK.match(origem) else "usuario",
    }


_NAO_PALAVRA = re.compile(r"[^\w]+", re.UNICODE)


def _para_fts(termo: str) -> str:
    """Transforma texto falado numa consulta FTS5 segura.

    O MATCH do FTS5 não recebe texto livre: recebe uma EXPRESSÃO. Aspas,
    asteriscos, dois-pontos, parênteses e hífens têm significado, e um deles
    solto vira erro de sintaxe — que aqui cairia calado no ramo do LIKE. Cada
    palavra vira uma frase entre aspas, e o AND implícito do FTS5 exige todas.
    """
    palavras = [p for p in _NAO_PALAVRA.split(termo or "") if p]
    return " ".join(f'"{p}"' for p in palavras)


@dataclass
class Fato:
    id: int
    texto: str
    categoria: str
    origem: str
    criado_em: float
    usos: int = 0

    def para_json(self) -> dict:
        return {
            "id": self.id, "texto": self.texto, "categoria": self.categoria,
            "origem": self.origem, "usos": self.usos,
            "criado_txt": time.strftime("%d/%m/%Y", time.localtime(self.criado_em)),
        }


@dataclass
class Ocorrencia:
    """Um turno encontrado no histórico."""
    papel: str
    conteudo: str
    em: float
    sessao: str = ""

    def para_json(self) -> dict:
        return {"papel": self.papel, "conteudo": self.conteudo,
                "sessao": self.sessao,
                "quando": time.strftime("%d/%m %H:%M", time.localtime(self.em))}


class MemoriaPermanente:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.tem_fts = False
        # Quem quer saber de cada fato criado ou esquecido (a ponte com a
        # VPS). A memória não sabe que existe rede: só avisa.
        self._observadores: List[Observador] = []
        self._agora = time.time        # trocável nos testes de conflito
        with closing(self._con()) as con:
            con.executescript(SCHEMA)
            self._migrar(con)
            self.tem_fts = self._preparar_fts(con)
            con.commit()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def _migrar(self, con: sqlite3.Connection) -> None:
        """Bases de antes da sincronização: acrescenta, nunca recria.

        A base do PC tem fatos reais. ALTER TABLE ADD COLUMN não toca nas
        linhas existentes; as colunas novas são preenchidas a partir do que
        já lá está (a chave a partir do texto, a data a partir da criação).
        O índice da chave nasce aqui e não no SCHEMA: numa base antiga o
        SCHEMA corre antes de a coluna existir. Não é UNIQUE de propósito —
        uma base antiga pode ter "Café" e "café" (o lower() do SQLite não os
        juntava), e um índice único falharia e impediria o JARVIS de subir.
        """
        colunas = {r[1] for r in con.execute("PRAGMA table_info(fatos)")}
        if "chave" not in colunas:
            con.execute("ALTER TABLE fatos ADD COLUMN chave TEXT")
        if "alterado_em" not in colunas:
            con.execute("ALTER TABLE fatos ADD COLUMN alterado_em REAL")
        sem_chave = con.execute(
            "SELECT id, texto FROM fatos WHERE chave IS NULL").fetchall()
        con.executemany("UPDATE fatos SET chave=? WHERE id=?",
                        [(chave_do_texto(r["texto"]), r["id"]) for r in sem_chave])
        con.execute("UPDATE fatos SET alterado_em = criado_em "
                    "WHERE alterado_em IS NULL")
        con.execute("CREATE INDEX IF NOT EXISTS idx_fatos_chave ON fatos(chave)")

    # -------------------------------------------------------- observadores
    def observar(self, callback: Observador) -> Callable[[], None]:
        """Chama `callback(itens)` a cada fato criado ou esquecido AQUI.

        Devolve a função que desliga o aviso. O que chega por aplicar_sync
        não é avisado: devolvê-lo ao lado que o mandou seria um eco.
        """
        self._observadores.append(callback)

        def cancelar() -> None:
            try:
                self._observadores.remove(callback)
            except ValueError:
                pass
        return cancelar

    def _avisar(self, itens: List[dict]) -> None:
        if not itens:
            return
        for callback in list(self._observadores):
            try:
                callback(itens)
            except Exception:
                pass        # a rede a falhar nunca impede lembrar ou esquecer

    def _preparar_fts(self, con: sqlite3.Connection) -> bool:
        """Cria o índice de texto sobre os turnos, se o FTS5 existir.

        ÍNDICE COM CONTEÚDO PRÓPRIO, não `content='turns'`.

        A primeira versão usava conteúdo externo — o FTS5 lia o texto da
        própria tabela `turns` em vez de guardar uma cópia. Elegante e errado:
        a coluna do índice se chamava `conteudo` e a de `turns` se chama
        `content`, então TODA consulta morria com "no such column: T.conteudo".
        Como o erro é um OperationalError, ele caía no mesmo `except` que trata
        "esta build não tem FTS5" — e a busca passou a usar LIKE em silêncio,
        parecendo funcionar. Uma cópia do texto custa alguns megabytes e
        elimina o acoplamento ao nome da coluna alheia.

        A tabela velha é derrubada na subida: manter as duas seria carregar o
        bug junto.
        """
        try:
            con.execute("DROP TABLE IF EXISTS turnos_fts")
            for velho in ("turnos_ai", "turnos_ad"):
                con.execute(f"DROP TRIGGER IF EXISTS {velho}")
            con.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS turnos_idx "
                "USING fts5(conteudo)"
            )
            # Gatilhos mantêm o índice em dia sem ninguém precisar lembrar.
            for gatilho in (
                "CREATE TRIGGER IF NOT EXISTS turnos_idx_ai AFTER INSERT ON turns "
                "BEGIN INSERT INTO turnos_idx(rowid, conteudo) "
                "VALUES (new.id, new.content); END",
                "CREATE TRIGGER IF NOT EXISTS turnos_idx_ad AFTER DELETE ON turns "
                "BEGIN DELETE FROM turnos_idx WHERE rowid = old.id; END",
            ):
                con.execute(gatilho)
            # Backfill do que já existia antes do índice.
            con.execute(
                "INSERT INTO turnos_idx(rowid, conteudo) "
                "SELECT id, content FROM turns WHERE id NOT IN "
                "(SELECT rowid FROM turnos_idx)"
            )
            # PROVA DE VIDA: uma consulta de verdade. Criar a tabela sem nunca
            # consultá-la foi exatamente o que deixou o bug acima passar.
            con.execute("SELECT rowid FROM turnos_idx "
                        "WHERE turnos_idx MATCH 'a' LIMIT 1").fetchall()
            return True
        except sqlite3.OperationalError:
            return False   # sem FTS5 nesta build; a busca usa LIKE

    # ------------------------------------------------------------- fatos
    def lembrar(self, texto: str, categoria: str = "geral",
                origem: str = "usuario") -> Optional[Fato]:
        texto = (texto or "").strip().rstrip(".")
        if len(texto) < 3:
            return None
        chave = chave_do_texto(texto)
        # Evita duplicar o mesmo fato dito de novo com outras palavras exatas.
        with closing(self._con()) as con:
            ja = con.execute(
                "SELECT id FROM fatos WHERE chave=? ORDER BY id LIMIT 1", (chave,)
            ).fetchone()
            if ja:
                return self.obter(int(ja["id"]))
            agora = self._agora()
            lapide = con.execute(
                "SELECT removido_em FROM fatos_removidos WHERE chave=?",
                (chave,)).fetchone()
            em = agora if lapide is None else max(agora, float(lapide[0]) + _PASSO)
            cur = con.execute(
                "INSERT INTO fatos (texto, categoria, origem, criado_em, chave, "
                "alterado_em) VALUES (?,?,?,?,?,?)",
                (texto, categoria, origem, agora, chave, em))
            # Lembrar de novo o que foi esquecido: a lápide sai, o fato volta.
            con.execute("DELETE FROM fatos_removidos WHERE chave=?", (chave,))
            con.commit()
            novo = int(cur.lastrowid)
        fato = self.obter(novo)
        if fato is not None:
            self._avisar([{"texto": texto, "categoria": categoria, "origem": origem,
                           "criado_em": agora, "em": em, "removido": False}])
        return fato

    def obter(self, id_fato: int) -> Optional[Fato]:
        with closing(self._con()) as con:
            r = con.execute("SELECT * FROM fatos WHERE id=?", (id_fato,)).fetchone()
        return self._para_fato(r) if r else None

    def esquecer(self, id_fato: int) -> bool:
        with closing(self._con()) as con:
            r = con.execute("SELECT chave FROM fatos WHERE id=?", (id_fato,)).fetchone()
            if r is None:
                return False
            itens = self._enterrar(con, [r["chave"]])
            con.commit()
        self._avisar(itens)
        return True

    def esquecer_por_texto(self, trecho: str) -> int:
        trecho = (trecho or "").strip()
        if len(trecho) < 3:
            return 0
        with closing(self._con()) as con:
            # "esquece o leite" é sobre um fato; tirar da lista, apagar uma nota
            # ou uma rotina são outras ordens, e um LIKE solto levava-as junto.
            linhas = con.execute("SELECT chave FROM fatos WHERE texto LIKE ? AND "
                                 + _SQL_SO_PUBLICAS, (f"%{trecho}%",)).fetchall()
            chaves = list(dict.fromkeys(r["chave"] for r in linhas))
            antes = con.execute("SELECT COUNT(*) FROM fatos").fetchone()[0]
            itens = self._enterrar(con, chaves)
            depois = con.execute("SELECT COUNT(*) FROM fatos").fetchone()[0]
            con.commit()
        self._avisar(itens)
        return int(antes - depois)

    def _enterrar(self, con: sqlite3.Connection, chaves: List[str]) -> List[dict]:
        """Apaga os fatos destas chaves e deixa a lápide de cada um.

        Apaga TODAS as linhas da chave (uma base antiga pode ter "Café" e
        "café"): deixar uma viva com a lápide ao lado seria um estado que a
        sincronização não sabe ler.
        """
        itens = []
        for chave in chaves:
            vivos = con.execute(
                "SELECT texto, alterado_em FROM fatos WHERE chave=?",
                (chave,)).fetchall()
            if not vivos:
                continue
            ultimo = max(float(v["alterado_em"] or 0) for v in vivos)
            em = max(self._agora(), ultimo + _PASSO)
            texto = vivos[0]["texto"]
            con.execute("DELETE FROM fatos WHERE chave=?", (chave,))
            con.execute("INSERT OR REPLACE INTO fatos_removidos "
                        "(chave, texto, removido_em) VALUES (?,?,?)",
                        (chave, texto, em))
            itens.append({"texto": texto, "em": em, "removido": True})
        return itens

    # ------------------------------------------------------ sincronização
    def exportar_sync(self) -> List[dict]:
        """Tudo o que o outro lado precisa para se fundir com este: os fatos
        vivos e as lápides, cada um com a data da última operação."""
        with closing(self._con()) as con:
            vivos = con.execute(
                "SELECT texto, categoria, origem, criado_em, alterado_em FROM fatos "
                "WHERE length(texto) <= ? ORDER BY alterado_em DESC LIMIT ?",
                (MAX_TEXTO_SYNC, MAX_ITENS_SYNC)).fetchall()
            lapides = con.execute(
                "SELECT texto, removido_em FROM fatos_removidos "
                "WHERE length(texto) <= ? ORDER BY removido_em DESC LIMIT ?",
                (MAX_TEXTO_SYNC, MAX_ITENS_SYNC)).fetchall()
        itens = [{"texto": r["texto"], "categoria": r["categoria"] or "geral",
                  "origem": r["origem"] or "usuario",
                  "criado_em": float(r["criado_em"]),
                  "em": float(r["alterado_em"] or r["criado_em"]),
                  "removido": False} for r in vivos]
        itens += [{"texto": r["texto"], "em": float(r["removido_em"]),
                   "removido": True} for r in lapides]
        return itens

    def aplicar_sync(self, itens) -> int:
        """Funde o que veio do outro lado. Devolve quantas coisas mudaram aqui.

        Por chave, a operação mais recente ganha; num empate, a remoção (é
        preferível perder um fato a ressuscitar um que se mandou esquecer).
        A regra é a mesma nos dois lados e não depende da ordem de chegada,
        por isso os dois convergem seja qual for a ordem das mensagens.
        """
        if not isinstance(itens, list):
            return 0
        agora = self._agora()
        validos = [v for v in (validar_item(i, agora) for i in itens[:MAX_ITENS_SYNC])
                   if v is not None]
        if not validos:
            return 0
        mudou = 0
        with closing(self._con()) as con:
            # IMMEDIATE: ler e escrever cada chave sem outro escritor no meio
            # (o turno de voz pode estar a lembrar algo ao mesmo tempo).
            con.execute("BEGIN IMMEDIATE")
            for item in validos:
                mudou += self._fundir(con, item)
            con.commit()
        return mudou

    def _fundir(self, con: sqlite3.Connection, item: dict) -> int:
        chave = chave_do_texto(item["texto"])
        em = item["em"]
        vivos = con.execute("SELECT categoria, alterado_em FROM fatos WHERE chave=?",
                            (chave,)).fetchall()
        lapide = con.execute("SELECT removido_em FROM fatos_removidos WHERE chave=?",
                             (chave,)).fetchone()
        if item["removido"]:
            if vivos:
                if max(float(v["alterado_em"] or 0) for v in vivos) > em:
                    return 0               # foi (re)lembrado aqui depois
                con.execute("DELETE FROM fatos WHERE chave=?", (chave,))
            elif lapide is not None and float(lapide[0]) >= em:
                return 0
            # A lápide fica também do lado que nunca teve o fato: é ela que
            # impede uma cópia antiga, vinda de onde vier, de o trazer de volta.
            con.execute("INSERT OR REPLACE INTO fatos_removidos "
                        "(chave, texto, removido_em) VALUES (?,?,?)",
                        (chave, item["texto"], em))
            return 1
        if lapide is not None and float(lapide[0]) >= em:
            return 0                       # esquecido depois de criado
        if vivos:
            local = max(float(v["alterado_em"] or 0) for v in vivos)
            if em <= local:
                return 0
            mudou_categoria = any(v["categoria"] != item["categoria"] for v in vivos)
            con.execute("UPDATE fatos SET categoria=?, alterado_em=? WHERE chave=?",
                        (item["categoria"], em, chave))
            return 1 if mudou_categoria else 0
        con.execute(
            "INSERT INTO fatos (texto, categoria, origem, criado_em, chave, "
            "alterado_em) VALUES (?,?,?,?,?,?)",
            (item["texto"], item["categoria"], item["origem"], item["criado_em"],
             chave, em))
        con.execute("DELETE FROM fatos_removidos WHERE chave=?", (chave,))
        return 1

    def listar(self, categoria: Optional[str] = None, limite: int = 100,
               incluir_listas: bool = False,
               prefixo: Optional[str] = None) -> List[Fato]:
        """Fatos do mais novo ao mais velho. Sem `categoria` nem `prefixo`, só
        os fatos "sobre ti": as categorias privadas (listas, notas, hábitos,
        rotinas) ficam de fora, salvo `incluir_listas` — que tira o filtro."""
        sql = "SELECT * FROM fatos"
        args: list = []
        if categoria:
            sql += " WHERE categoria=?"
            args.append(categoria)
        elif prefixo:
            sql += " WHERE substr(categoria, 1, ?) = ?"
            args += [len(prefixo), prefixo]
        elif not incluir_listas:
            sql += " WHERE " + _SQL_SO_PUBLICAS
        sql += " ORDER BY criado_em DESC LIMIT ?"
        args.append(limite)
        with closing(self._con()) as con:
            return [self._para_fato(r) for r in con.execute(sql, args)]

    def relevantes(self, pergunta: str, limite: int = 5) -> List[Fato]:
        """Fatos que têm chance de importar para esta pergunta.

        Casa por palavra do texto do fato. Simples de propósito: são dezenas
        de fatos, não milhares, e um embedding aqui custaria mais que vale.
        """
        # Sem pontuação: "café?" tem de casar com "café" (antes não casava).
        palavras = {p for p in _NAO_PALAVRA.split((pergunta or "").lower())
                    if len(p) > 3}
        if not palavras:
            return []
        achados = []
        for f in self.listar(limite=200):
            corpo = f.texto.lower()
            if any(p in corpo for p in palavras):
                achados.append(f)
        return achados[:limite]

    def marcar_uso(self, ids: List[int]) -> None:
        if not ids:
            return
        with closing(self._con()) as con:
            con.executemany(
                "UPDATE fatos SET usos = usos + 1, usado_em = ? WHERE id = ?",
                [(time.time(), i) for i in ids])
            con.commit()

    def _para_fato(self, r: sqlite3.Row) -> Fato:
        return Fato(id=int(r["id"]), texto=r["texto"], categoria=r["categoria"],
                    origem=r["origem"], criado_em=float(r["criado_em"]),
                    usos=int(r["usos"] or 0))

    # ---------------------------------------------------------- histórico
    def procurar(self, termo: str, limite: int = 20) -> List[Ocorrencia]:
        termo = (termo or "").strip()
        if len(termo) < 2:
            return []
        with closing(self._con()) as con:
            try:
                if self.tem_fts and _para_fts(termo):
                    rows = con.execute(
                        "SELECT t.role, t.content, t.created_at, t.session_id "
                        "FROM turnos_idx f JOIN turns t ON t.id = f.rowid "
                        "WHERE turnos_idx MATCH ? ORDER BY rank LIMIT ?",
                        (_para_fts(termo), limite)).fetchall()
                else:
                    raise sqlite3.OperationalError("sem fts")
            except sqlite3.OperationalError:
                try:
                    rows = con.execute(
                        "SELECT role, content, created_at, session_id FROM turns "
                        "WHERE content LIKE ? ORDER BY id DESC LIMIT ?",
                        (f"%{termo}%", limite)).fetchall()
                except sqlite3.OperationalError:
                    # Banco novo: a tabela de turnos só nasce na primeira
                    # conversa. Procurar antes disso não é erro, é vazio.
                    return []
        return [Ocorrencia(papel=r[0], conteudo=r[1], em=float(r[2] or 0),
                           sessao=r[3] or "") for r in rows]

    def estatisticas(self) -> dict:
        with closing(self._con()) as con:
            fatos = con.execute("SELECT COUNT(*) FROM fatos").fetchone()[0]
            try:
                turnos = con.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
                sessoes = con.execute(
                    "SELECT COUNT(DISTINCT session_id) FROM turns").fetchone()[0]
            except sqlite3.OperationalError:
                turnos = sessoes = 0
        return {"fatos": int(fatos), "turnos": int(turnos),
                "sessoes": int(sessoes), "fts": self.tem_fts}

    def bloco_identidade(self) -> str:
        """Só os fatos de IDENTIDADE — o que não muda de pergunta para
        pergunta e por isso pode ficar na parte cacheada do prompt."""
        fatos = self.listar(categoria=CATEGORIA_IDENTIDADE, limite=8)
        if not fatos:
            return ""
        linhas = "\n".join(f"- {f.texto}" for f in fatos)
        return f"O QUE VOCÊ SABE SOBRE O USUÁRIO:\n{linhas}"

    def bloco_para_prompt(self, pergunta: str, limite: int = 5,
                          identidade: bool = True) -> str:
        """Os fatos relevantes, prontos para entrar no prompt do sistema.

        Os de categoria IDENTIDADE entram SEMPRE. "Quem sou eu?" não tem
        palavra nenhuma em comum com "O usuário se chama Rui", e a busca por
        palavra deixava-o de fora justamente quando mais importava: o
        assistente tem de saber com quem fala antes de qualquer pergunta.
        """
        identidade_toda = self.listar(categoria=CATEGORIA_IDENTIDADE, limite=8)
        sempre = identidade_toda if identidade else []
        ids = {f.id for f in identidade_toda}
        fatos = sempre + [f for f in self.relevantes(pergunta, limite)
                          if f.id not in ids]
        if not fatos:
            return ""
        self.marcar_uso([f.id for f in fatos])
        linhas = "\n".join(f"- {f.texto}" for f in fatos)
        return f"O QUE VOCÊ SABE SOBRE O USUÁRIO:\n{linhas}"
