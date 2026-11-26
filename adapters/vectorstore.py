"""Adapter do LanceDB: schema, upsert e índices.

Tudo que é específico do LanceDB mora aqui. Se um dia trocarmos por Qdrant,
só este arquivo muda.

Duas lições que só apareceram testando de verdade:
  1. A coluna de vetor PRECISA de schema PyArrow explícito
     (pa.list_(pa.float32(), dim)). Sem isso o LanceDB não a reconhece como
     coluna vetorial e a busca falha com "There is no vector column".
  2. `create_fts_index()` está deprecado desde a 0.25. A API correta é
     `create_index(coluna, config=FTS(...))` — e ela aceita `language` e
     `ascii_folding`, o que muda tudo para português.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Sequence

import lancedb
import pyarrow as pa
from lancedb.index import FTS

from core.models import Chunk

TABLE_NAME = "chunks"

# Acima deste número de linhas, a busca por força bruta deixa de compensar e
# criamos um índice IVF_PQ. Abaixo disso, o LanceDB varre tudo em ~20 ms.
VECTOR_INDEX_MIN_ROWS = 20_000


def build_schema(dim: int) -> pa.Schema:
    return pa.schema(
        [
            pa.field("chunk_id", pa.string()),
            pa.field("doc_id", pa.string()),
            pa.field("text", pa.string()),
            pa.field("vector", pa.list_(pa.float32(), dim)),  # fixed_size_list!
            pa.field("ordinal", pa.int32()),
            pa.field("token_count", pa.int32()),
            pa.field("source_path", pa.string()),
            pa.field("file_name", pa.string()),
            pa.field("file_type", pa.string()),
            pa.field("page", pa.int32()),
            pa.field("section", pa.string()),
            pa.field("mtime", pa.float64()),
            pa.field("doc_hash", pa.string()),
        ]
    )


class VectorStore:
    def __init__(self, db_path: Path, dim: int):
        db_path.mkdir(parents=True, exist_ok=True)
        self.dim = dim
        self.db = lancedb.connect(str(db_path))
        self.schema = build_schema(dim)
        # Abrir-ou-criar precisa ser à prova de corrida: dois processos podem
        # tocar a base ao mesmo tempo (rodar `indexar` com o `voz` no ar é o
        # caso óbvio), e checar list_tables() antes de criar abre uma janela
        # entre a checagem e a criação.
        try:
            self.table = self.db.open_table(TABLE_NAME)
        except Exception:
            try:
                self.table = self.db.create_table(TABLE_NAME, schema=self.schema)
            except Exception:
                self.table = self.db.open_table(TABLE_NAME)  # outro processo criou

    # ------------------------------------------------------------------ escrita
    def replace_document(self, doc_id: str, chunks: Sequence[Chunk], vectors: Sequence[list]) -> int:
        """Upsert atômico do ponto de vista lógico: apaga o antigo, insere o novo.

        Fazemos delete-então-insert em vez de merge porque o número de chunks
        muda quando o documento é editado — um merge por chunk_id deixaria
        chunks órfãos da versão anterior.
        """
        self.delete_document(doc_id)
        if not chunks:
            return 0
        rows = []
        for ch, vec in zip(chunks, vectors):
            row = ch.model_dump()
            row["vector"] = vec
            rows.append(row)
        self.table.add(rows)
        return len(rows)

    def delete_document(self, doc_id: str) -> None:
        # doc_id é sempre um hex de SHA-1 gerado por nós: seguro para interpolar.
        self.table.delete(f"doc_id = '{doc_id}'")

    # ------------------------------------------------------------------ índices
    def ensure_fts_index(self) -> None:
        """Índice lexical (BM25) com tratamento de português.

        `language='Portuguese'` liga o stemmer; `ascii_folding=True` faz
        'rescisão' casar com 'rescisao' — indispensável, porque o usuário
        raramente digita acentos ao falar com um assistente.
        """
        if self.table.count_rows() == 0:
            return
        self.table.create_index(
            "text",
            config=FTS(
                language="Portuguese",
                stem=True,
                remove_stop_words=True,
                ascii_folding=True,
            ),
            replace=True,
        )

    def ensure_vector_index(self) -> None:
        n = self.table.count_rows()
        if n < VECTOR_INDEX_MIN_ROWS:
            return  # força bruta ainda é mais rápida e mais precisa
        self.table.create_index(metric="cosine", vector_column_name="vector", replace=True)

    # ------------------------------------------------------------------ leitura
    def atualizar(self) -> bool:
        """Sincroniza com a versão mais recente da tabela no disco.

        O LanceDB é versionado e um handle aberto continua lendo o snapshot que
        existia quando a tabela foi aberta. Sem isto, rodar `jarvis.py indexar`
        com o assistente no ar não tem efeito NENHUM até reiniciar o servidor —
        e o sintoma é péssimo: a busca devolve zero candidatos e o assistente
        responde de cabeça, como se o documento não existisse.

        Custa uma leitura de metadados (~1 ms), então roda antes de cada busca.
        Devolve True se a versão mudou.
        """
        try:
            anterior = self.table.version
            self.table.checkout_latest()
            return self.table.version != anterior
        except Exception:
            return False

    def count_rows(self) -> int:
        return self.table.count_rows()

    def all_rows(self) -> list[dict]:
        """Despeja a tabela inteira. Uso: testes e depuração — nunca em runtime.

        Usa Arrow em vez de pandas de propósito: pandas custaria ~100 MB de
        dependência para nada, já que o LanceDB já devolve Arrow nativamente.
        """
        return self.table.to_arrow().to_pylist()

    def has_fts_index(self) -> bool:
        try:
            return any(getattr(i, "name", "") == "text_idx" or "text" in str(i)
                       for i in self.table.list_indices())
        except Exception:
            return False

    def search_hybrid(self, vector: List[float], text: str, limit: int = 20) -> list[dict]:
        """Busca híbrida: densa + BM25, fundidas por RRF pelo próprio LanceDB.

        O campo `_relevance_score` do resultado já é a fusão. Não reimplementamos
        RRF: o LanceDB faz em Rust, e uma fusão em Python sobre 40 candidatos
        custaria mais que a própria busca.

        Se o índice FTS ainda não existe (base recém-criada), degradamos para
        busca densa em vez de estourar — o assistente continua respondendo.
        """
        try:
            return (
                self.table.search(query_type="hybrid", vector_column_name="vector")
                .vector(vector)
                .text(text)
                .limit(limit)
                .to_list()
            )
        except Exception:
            rows = self.search_dense(vector, limit=limit)
            for row in rows:
                # Normaliza para a mesma chave que o caminho híbrido devolve.
                row["_relevance_score"] = 1.0 - float(row.get("_distance", 1.0))
            return rows

    def search_dense(self, vector: List[float], limit: int = 5) -> list[dict]:
        """Busca vetorial pura — usada para verificar a ingestão.

        A busca híbrida completa (denso + BM25 + rerank) vem na Etapa 3.2.
        """
        return (
            self.table.search(vector, vector_column_name="vector")
            .metric("cosine")
            .limit(limit)
            .to_list()
        )
