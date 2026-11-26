"""Adapter do modelo de embeddings (ONNX Runtime, CPU).

Responsabilidade única: transformar texto em vetor. Não sabe o que é um
documento, um chunk ou uma busca — recebe strings, devolve listas de floats.

DECISÃO ARQUITETURAL: roda em CPU. A GPU é território exclusivo do LLM.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, List

from fastembed import TextEmbedding

from core.config import EmbeddingsCfg


class EmbeddingModel:
    def __init__(self, cfg: EmbeddingsCfg, cache_dir: Path | None = None):
        self.cfg = cfg
        # O download (~2,24 GB) acontece aqui, na primeira execução.
        self._model = TextEmbedding(
            model_name=cfg.model,
            cache_dir=str(cache_dir) if cache_dir else None,
            providers=["CPUExecutionProvider"],
        )

    @property
    def dim(self) -> int:
        return self.cfg.dim

    def embed_passages(self, texts: Iterable[str]) -> List[List[float]]:
        """Vetoriza trechos de DOCUMENTO (usado na ingestão).

        Nota crítica: o multilingual-e5 foi treinado com os prefixos
        'query: ' e 'passage: '. Confirmei que o fastembed NÃO os injeta —
        se você indexar sem o prefixo e buscar com ele (ou vice-versa), a
        recuperação piora de forma silenciosa. Por isso adicionamos aqui.
        """
        prefixed = [f"{self.cfg.passage_prefix}{t}" for t in texts]
        return [v.tolist() for v in self._model.embed(prefixed, batch_size=self.cfg.batch_size)]

    def embed_query(self, text: str) -> List[float]:
        """Vetoriza a PERGUNTA do usuário (usado na consulta)."""
        prefixed = f"{self.cfg.query_prefix}{text}"
        return next(iter(self._model.embed([prefixed]))).tolist()
