"""Registro em SQLite de quais arquivos já foram indexados e com que hash.

É a peça que torna a reindexação viável no dia a dia: sem ela, apontar o
JARVIS para uma pasta com 5.000 arquivos significaria reprocessar tudo a cada
execução. Com ela, um `indexar` sobre uma pasta inalterada leva ~2 segundos.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS indexed_files (
    doc_id      TEXT PRIMARY KEY,
    rel_path    TEXT NOT NULL UNIQUE,
    doc_hash    TEXT NOT NULL,
    mtime       REAL NOT NULL,
    n_chunks    INTEGER NOT NULL,
    indexed_at  REAL NOT NULL
);
"""


class FileRegistry:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        with closing(self._conn()) as con:
            con.executescript(SCHEMA)
            con.commit()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def get_hash(self, doc_id: str) -> Optional[str]:
        with closing(self._conn()) as con:
            row = con.execute(
                "SELECT doc_hash FROM indexed_files WHERE doc_id = ?", (doc_id,)
            ).fetchone()
        return row[0] if row else None

    def upsert(self, doc_id: str, rel_path: str, doc_hash: str, mtime: float, n_chunks: int) -> None:
        import time

        with closing(self._conn()) as con:
            con.execute(
                """INSERT INTO indexed_files (doc_id, rel_path, doc_hash, mtime, n_chunks, indexed_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(doc_id) DO UPDATE SET
                       rel_path=excluded.rel_path, doc_hash=excluded.doc_hash,
                       mtime=excluded.mtime, n_chunks=excluded.n_chunks,
                       indexed_at=excluded.indexed_at""",
                (doc_id, rel_path, doc_hash, mtime, n_chunks, time.time()),
            )
            con.commit()

    def all_doc_ids(self) -> dict[str, str]:
        """Devolve {doc_id: rel_path} de tudo que está indexado."""
        with closing(self._conn()) as con:
            return dict(con.execute("SELECT doc_id, rel_path FROM indexed_files").fetchall())

    def remove(self, doc_id: str) -> None:
        with closing(self._conn()) as con:
            con.execute("DELETE FROM indexed_files WHERE doc_id = ?", (doc_id,))
            con.commit()

    def stats(self) -> tuple[int, int]:
        with closing(self._conn()) as con:
            row = con.execute(
                "SELECT COUNT(*), COALESCE(SUM(n_chunks), 0) FROM indexed_files"
            ).fetchone()
        return int(row[0]), int(row[1])
