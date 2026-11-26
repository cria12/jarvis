"""Orquestração da ingestão: pasta -> banco vetorial.

Fluxo (o mesmo do diagrama 1.3 da Etapa 1):
    varrer -> hash -> pular se inalterado -> parsear -> chunk -> embed
           -> upsert no LanceDB -> registrar -> remover órfãos -> indexar

O pipeline é deliberadamente SÍNCRONO e sem paralelismo. O gargalo real é o
embedding em CPU, e o fastembed já usa todos os núcleos internamente —
paralelizar por arquivo aqui só criaria contenção e uso de RAM imprevisível.
"""
from __future__ import annotations

import hashlib
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

from adapters.embeddings import EmbeddingModel
from adapters.registry import FileRegistry
from adapters.vectorstore import VectorStore
from core.config import Config
from core.models import Chunk, make_chunk_id, make_doc_id
from ingestion import loaders
from ingestion.chunker import chunk_blocks, make_token_counter

# Pastas que nunca devem ser indexadas, mesmo que contenham arquivos suportados.
IGNORED_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode"}


@dataclass
class IngestionReport:
    indexed: int = 0
    skipped: int = 0
    removed: int = 0
    chunks_written: int = 0
    errors: List[tuple[str, str]] = field(default_factory=list)


def file_hash(path: Path) -> str:
    """SHA-256 do conteúdo, lido em blocos para não carregar PDFs grandes na RAM."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def discover_files(root: Path) -> List[Path]:
    out: List[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in IGNORED_DIRS for part in path.parts):
            continue
        if path.suffix.lower() in loaders.SUPPORTED_EXTENSIONS:
            out.append(path)
    return out


class IngestionPipeline:
    def __init__(self, cfg: Config, embedder: Optional[EmbeddingModel] = None):
        self.cfg = cfg
        self.store = VectorStore(cfg.paths.vectordb, cfg.embeddings.dim)
        self.registry = FileRegistry(cfg.paths.database)
        self.embedder = embedder or EmbeddingModel(cfg.embeddings, cache_dir=cfg.paths.models)
        self.count_tokens = make_token_counter()

    def _build_chunks(self, path: Path, rel_path: str, doc_id: str, doc_hash: str) -> List[Chunk]:
        blocks = loaders.load(path)
        sized = chunk_blocks(
            blocks,
            max_tokens=self.cfg.retrieval.chunk_tokens,
            overlap_tokens=self.cfg.retrieval.chunk_overlap_tokens,
            count=self.count_tokens,
        )
        mtime = path.stat().st_mtime
        return [
            Chunk(
                chunk_id=make_chunk_id(doc_id, i),
                doc_id=doc_id,
                text=b.text,
                ordinal=i,
                token_count=self.count_tokens(b.text),
                source_path=rel_path,
                file_name=path.name,
                file_type=path.suffix.lower().lstrip("."),
                page=b.page if b.page is not None else -1,
                section=b.section or "",
                mtime=mtime,
                doc_hash=doc_hash,
            )
            for i, b in enumerate(sized)
        ]

    def run(self, force: bool = False,
            on_progress: Callable[[str, str], None] | None = None) -> IngestionReport:
        report = IngestionReport()
        root = self.cfg.paths.documents
        root.mkdir(parents=True, exist_ok=True)

        def notify(event: str, detail: str) -> None:
            if on_progress:
                on_progress(event, detail)

        files = discover_files(root)
        seen_doc_ids: set[str] = set()

        for path in files:
            rel_path = path.relative_to(root).as_posix()
            doc_id = make_doc_id(rel_path)
            seen_doc_ids.add(doc_id)
            try:
                doc_hash = file_hash(path)
                if not force and self.registry.get_hash(doc_id) == doc_hash:
                    report.skipped += 1
                    notify("skip", rel_path)
                    continue

                notify("index", rel_path)
                chunks = self._build_chunks(path, rel_path, doc_id, doc_hash)
                if not chunks:
                    # Arquivo suportado mas sem texto extraível (ex.: PDF escaneado).
                    report.errors.append((rel_path, "nenhum texto extraível (PDF escaneado?)"))
                    continue

                vectors = self.embedder.embed_passages([c.text for c in chunks])
                written = self.store.replace_document(doc_id, chunks, vectors)
                self.registry.upsert(doc_id, rel_path, doc_hash, path.stat().st_mtime, written)
                report.indexed += 1
                report.chunks_written += written
            except Exception as exc:  # um arquivo ruim não derruba a execução
                report.errors.append((rel_path, f"{type(exc).__name__}: {exc}"))
                notify("error", f"{rel_path}: {exc}")
                if __debug__:
                    traceback.print_exc()

        # --- remoção de órfãos: arquivos apagados do disco saem do índice ---
        for doc_id, rel_path in self.registry.all_doc_ids().items():
            if doc_id not in seen_doc_ids:
                self.store.delete_document(doc_id)
                self.registry.remove(doc_id)
                report.removed += 1
                notify("remove", rel_path)

        # --- índices: só fazem sentido depois que os dados estão lá ---
        notify("index_build", "construindo índices FTS/vetorial")
        self.store.ensure_fts_index()
        self.store.ensure_vector_index()
        return report
