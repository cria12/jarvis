"""Recuperação híbrida: denso + lexical, fundidos, rerankeados e filtrados.

Por que híbrido e não só vetorial: a busca densa entende paráfrase mas erra em
nomes próprios, siglas, números de contrato e códigos — justamente o que o
usuário mais pergunta. A lexical acerta esses e erra a paráfrase. Uma cobre o
buraco da outra.

Comprovação prática do teste em português: o stemmer marcou 'contrato' e
'contratual' como radicais diferentes, então a busca lexical sozinha devolveu
zero para 'contrato'. A densa recuperou o trecho certo. O inverso ocorre com
'IGP-M', que o vetor dilui e o BM25 acha na hora.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional

from adapters.embeddings import EmbeddingModel
from adapters.reranker import Reranker
from adapters.vectorstore import VectorStore
from core.config import Config


@dataclass
class RetrievedChunk:
    text: str
    file_name: str
    source_path: str
    page: int
    section: str
    fusion_score: float          # RRF do LanceDB (denso + lexical)
    rerank_score: float = 0.0    # cross-encoder; é este que decide

    @property
    def citation(self) -> str:
        origem = self.file_name
        if self.page > 0:
            origem += f", p. {self.page}"
        if self.section:
            origem += f" — {self.section}"
        return origem


@dataclass
class RetrievalResult:
    query: str
    chunks: List[RetrievedChunk] = field(default_factory=list)
    confident: bool = False       # passou no portão de confiança?
    elapsed_ms: float = 0.0
    best_score: Optional[float] = None
    partes: dict = field(default_factory=dict)   # ms por passo (atualizar, vetor, lancedb, rerank)

    @property
    def has_context(self) -> bool:
        return self.confident and bool(self.chunks)


class Retriever:
    def __init__(
        self,
        cfg: Config,
        store: VectorStore,
        embedder: EmbeddingModel,
        reranker: Optional[Reranker] = None,
    ):
        self.cfg = cfg
        self.store = store
        self.embedder = embedder
        self.reranker = reranker

    def retrieve(self, query: str) -> RetrievalResult:
        t0 = time.perf_counter()
        r = self.cfg.retrieval

        # Pega documentos indexados por outro processo enquanto o assistente
        # está no ar. Custa ~1 ms e evita o pior sintoma possível: você roda
        # `jarvis.py indexar`, pergunta sobre o arquivo, e o JARVIS responde
        # de cabeça porque ainda enxerga a base vazia.
        partes = {}
        marca = [t0]

        def passo(nome):
            agora = time.perf_counter()
            partes[nome] = round((agora - marca[0]) * 1000, 1)
            marca[0] = agora

        self.store.atualizar()
        passo("atualizar")

        vector = self.embedder.embed_query(query)
        passo("vetor")
        raw = self.store.search_hybrid(
            vector=vector,
            text=query,
            limit=max(r.top_k_vector, r.top_k_fts),
        )
        passo("lancedb")

        candidates = [
            RetrievedChunk(
                text=row["text"],
                file_name=row.get("file_name", ""),
                source_path=row.get("source_path", ""),
                page=int(row.get("page", -1)),
                section=row.get("section", "") or "",
                fusion_score=float(row.get("_relevance_score", 0.0) or 0.0),
            )
            for row in raw
        ]

        if not candidates:
            return RetrievalResult(query=query, elapsed_ms=(time.perf_counter() - t0) * 1000,
                                   partes=partes)

        # --- rerank: o passo que realmente decide a ordem e a confiança ---
        if self.reranker is not None:
            scores = self.reranker.scores(query, [c.text for c in candidates])
            for chunk, score in zip(candidates, scores):
                chunk.rerank_score = score
            candidates.sort(key=lambda c: c.rerank_score, reverse=True)
            gate_score = candidates[0].rerank_score
            confident = gate_score >= r.min_rerank_score
            passo("rerank")
        else:
            # Sem reranker não há portão confiável; assume-se que há contexto.
            gate_score = candidates[0].fusion_score
            confident = True

        top = candidates[: r.top_n_rerank]
        return RetrievalResult(
            query=query,
            chunks=top if confident else [],
            confident=confident,
            best_score=gate_score,
            elapsed_ms=(time.perf_counter() - t0) * 1000,
            partes=partes,
        )
