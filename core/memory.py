"""Histórico de conversa em SQLite.

Guardamos em disco (e não só em RAM) porque o assistente é reiniciado com
frequência durante o desenvolvimento e perder o fio da conversa a cada
reinício torna impossível testar acompanhamento de contexto.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import List, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, id);
"""


class ConversationMemory:
    def __init__(self, db_path: Path, session_id: str = "default", max_turns: int = 6):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.session_id = session_id
        self.max_turns = max_turns
        with closing(sqlite3.connect(self.db_path)) as con:
            con.executescript(SCHEMA)
            con.commit()

    def add(self, role: str, content: str) -> None:
        with closing(sqlite3.connect(self.db_path)) as con:
            con.execute(
                "INSERT INTO turns (session_id, role, content, created_at) VALUES (?,?,?,?)",
                (self.session_id, role, content, time.time()),
            )
            con.commit()

    def recent(self) -> List[Tuple[str, str]]:
        """Últimos N turnos em ordem cronológica (papel, conteúdo)."""
        with closing(sqlite3.connect(self.db_path)) as con:
            rows = con.execute(
                "SELECT role, content FROM turns WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (self.session_id, self.max_turns * 2),
            ).fetchall()
        return list(reversed(rows))

    def clear(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as con:
            con.execute("DELETE FROM turns WHERE session_id = ?", (self.session_id,))
            con.commit()
