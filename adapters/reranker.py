"""Cross-encoder de reranking (ONNX, CPU).

Diferença fundamental para o embedding: o bi-encoder vetoriza pergunta e
documento SEPARADAMENTE e compara vetores — rápido, mas grosseiro. O
cross-encoder lê os dois JUNTOS e devolve um score de relevância — caro, mas
muito mais preciso. Por isso ele só vê os ~20 candidatos que a busca já filtrou.

É também a única fonte confiável para o portão de confiança: medimos que a
similaridade de cosseno do e5 fica em 0,80-0,87 tanto para acerto quanto para
erro grosseiro, enquanto o reranker separa -0,10 (relevante) de -3,70 (lixo).
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Sequence

from fastembed.rerank.cross_encoder import TextCrossEncoder

from core.config import RerankerCfg


class Reranker:
    def __init__(self, cfg: RerankerCfg, cache_dir: Path | None = None):
        self.cfg = cfg
        self._model = TextCrossEncoder(
            model_name=cfg.model,
            cache_dir=str(cache_dir) if cache_dir else None,
        )

    def scores(self, query: str, documents: Sequence[str]) -> List[float]:
        if not documents:
            return []
        return [float(s) for s in self._model.rerank(query, list(documents))]
