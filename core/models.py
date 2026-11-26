"""Contratos de dados que atravessam as camadas.

Estes tipos são a fronteira entre ingestão, armazenamento e recuperação.
Se um módulo precisar de um campo que não está aqui, ele muda AQUI primeiro —
é isso que impede o acoplamento entre o parser de PDF e o banco vetorial.
"""
from __future__ import annotations

import hashlib
from typing import Optional

from pydantic import BaseModel


class Block(BaseModel):
    """Unidade bruta devolvida por um loader, antes do chunking.

    Um bloco corresponde a uma fronteira natural do documento: uma página de
    PDF, uma seção de Markdown, uma planilha. Preservar essa fronteira é o que
    permite citar 'página 7' na resposta final.
    """

    text: str
    page: Optional[int] = None
    section: Optional[str] = None


class Chunk(BaseModel):
    """Unidade indexável: o que vira um vetor e uma linha no LanceDB."""

    chunk_id: str
    doc_id: str
    text: str
    ordinal: int
    token_count: int
    # --- metadados de proveniência (achatados: LanceDB filtra melhor assim) ---
    source_path: str
    file_name: str
    file_type: str
    page: int = -1  # -1 = não aplicável (LanceDB não gosta de nulos em filtros)
    section: str = ""
    mtime: float = 0.0
    doc_hash: str = ""


def make_doc_id(relative_path: str) -> str:
    """Identidade ESTÁVEL do documento: derivada do caminho, não do conteúdo.

    Assim, quando um arquivo é editado, o doc_id continua o mesmo e o upsert
    substitui os chunks antigos em vez de duplicá-los.
    """
    return hashlib.sha1(relative_path.encode("utf-8")).hexdigest()


def make_chunk_id(doc_id: str, ordinal: int) -> str:
    return f"{doc_id}:{ordinal:05d}"
