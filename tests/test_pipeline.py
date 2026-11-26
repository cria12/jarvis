"""Testes de integração da ingestão, com embedder falso.

Por que um embedder falso: a lógica que mais quebra no pipeline não é o
modelo — é o controle de estado (hash, upsert, órfãos). Testar isso com o
modelo real custaria 2,2 GB de download e minutos por execução; com um
embedder determinístico custa 3 segundos, e podemos rodar a cada mudança.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from core.config import (AudioCfg, Config, EmbeddingsCfg, LLMCfg, MemoryCfg,
                         PathsCfg, RerankerCfg, RetrievalCfg)
from ingestion.pipeline import IngestionPipeline

DIM = 32


class FakeEmbedder:
    """Vetor determinístico derivado do texto — sem modelo, sem download."""

    def __init__(self, dim: int = DIM):
        self.dim = dim
        self.calls = 0

    def embed_passages(self, texts):
        self.calls += 1
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)

    def _vec(self, text: str):
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        raw = [digest[i % len(digest)] / 255.0 for i in range(self.dim)]
        norm = sum(x * x for x in raw) ** 0.5 or 1.0
        return [x / norm for x in raw]


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(
        paths=PathsCfg(
            documents=tmp_path / "docs",
            vectordb=tmp_path / "vdb",
            models=tmp_path / "models",
            database=tmp_path / "jarvis.db",
        ),
        llm=LLMCfg(model="qwen3:8b"),
        embeddings=EmbeddingsCfg(model="fake", dim=DIM),
        reranker=RerankerCfg(model="fake"),
        retrieval=RetrievalCfg(chunk_tokens=120, chunk_overlap_ratio=0.15),
        audio=AudioCfg(),
        memory=MemoryCfg(),
    )


def escrever(cfg: Config, nome: str, conteudo: str) -> Path:
    path = cfg.paths.documents / nome
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(conteudo, encoding="utf-8")
    return path


def test_indexa_e_depois_pula_arquivos_inalterados(cfg):
    escrever(cfg, "contrato.md", "# Contrato\n\n" + "Cláusula de rescisão antecipada. " * 60)
    pipe = IngestionPipeline(cfg, embedder=FakeEmbedder())

    r1 = pipe.run()
    assert r1.indexed == 1 and r1.skipped == 0
    assert r1.chunks_written > 1, "documento longo deveria gerar vários chunks"
    total = pipe.store.count_rows()

    r2 = pipe.run()  # nada mudou no disco
    assert r2.indexed == 0 and r2.skipped == 1
    assert pipe.store.count_rows() == total, "reindexação duplicou linhas"


def test_edicao_substitui_chunks_sem_duplicar(cfg):
    escrever(cfg, "notas.md", "# Notas\n\n" + "Texto original do documento. " * 60)
    pipe = IngestionPipeline(cfg, embedder=FakeEmbedder())
    pipe.run()
    antes = pipe.store.count_rows()

    escrever(cfg, "notas.md", "# Notas\n\nAgora o documento ficou bem curto.")
    r = pipe.run()

    assert r.indexed == 1
    assert pipe.store.count_rows() < antes, "chunks da versão antiga não foram removidos"
    assert pipe.store.count_rows() == r.chunks_written


def test_arquivo_apagado_sai_do_indice(cfg):
    p = escrever(cfg, "temporario.txt", "Conteúdo qualquer para indexar. " * 30)
    escrever(cfg, "permanente.txt", "Este arquivo permanece no lugar. " * 30)
    pipe = IngestionPipeline(cfg, embedder=FakeEmbedder())
    pipe.run()
    assert len(pipe.registry.all_doc_ids()) == 2

    p.unlink()
    r = pipe.run()

    assert r.removed == 1
    assert len(pipe.registry.all_doc_ids()) == 1
    restantes = {row["file_name"] for row in pipe.store.all_rows()}
    assert restantes == {"permanente.txt"}


def test_force_reindexa_mesmo_sem_mudanca(cfg):
    escrever(cfg, "a.md", "# A\n\nConteúdo estável. " * 40)
    pipe = IngestionPipeline(cfg, embedder=FakeEmbedder())
    pipe.run()
    r = pipe.run(force=True)
    assert r.indexed == 1 and r.skipped == 0


def test_metadados_de_proveniencia_sao_gravados(cfg):
    escrever(cfg, "sub/pasta/relatorio.md", "# Resumo\n\nO faturamento cresceu. " * 40)
    pipe = IngestionPipeline(cfg, embedder=FakeEmbedder())
    pipe.run()
    row = pipe.store.all_rows()[0]
    assert row["source_path"] == "sub/pasta/relatorio.md"
    assert row["file_name"] == "relatorio.md"
    assert row["file_type"] == "md"
    assert row["section"] == "Resumo"
    assert row["doc_hash"] and row["chunk_id"].startswith(row["doc_id"])


def test_arquivo_corrompido_nao_derruba_a_execucao(cfg):
    escrever(cfg, "bom.md", "# Bom\n\nEste indexa normalmente. " * 40)
    ruim = cfg.paths.documents / "ruim.pdf"
    ruim.write_bytes(b"isto nao e um PDF valido")

    pipe = IngestionPipeline(cfg, embedder=FakeEmbedder())
    r = pipe.run()

    assert r.indexed == 1, "o arquivo bom deveria ter sido indexado"
    assert len(r.errors) == 1 and "ruim.pdf" in r.errors[0][0]


def test_busca_vetorial_recupera_o_chunk_certo(cfg):
    escrever(cfg, "doc.md", "# Único\n\nA senha do cofre é girassol azul.")
    fake = FakeEmbedder()
    pipe = IngestionPipeline(cfg, embedder=fake)
    pipe.run()

    hits = pipe.store.search_dense(fake.embed_query("A senha do cofre é girassol azul."), limit=1)
    assert hits and "girassol azul" in hits[0]["text"]


def test_store_enxerga_documentos_indexados_por_outro_processo(cfg):
    """Indexar com o assistente no ar precisa ter efeito imediato.

    O LanceDB é versionado: um handle aberto continua lendo o snapshot antigo.
    Sem `atualizar()`, rodar `jarvis.py indexar` durante uma sessão de voz não
    mudava nada — a busca devolvia zero candidatos e o assistente respondia de
    cabeça, como se o arquivo não existisse.
    """
    from adapters.vectorstore import VectorStore

    escrever(cfg, "primeiro.md", "# Um\n\nConteúdo inicial do acervo. " * 30)
    pipe = IngestionPipeline(cfg, embedder=FakeEmbedder())
    pipe.run()

    # Segundo handle: simula o servidor de voz, aberto antes da nova indexação.
    leitor = VectorStore(cfg.paths.vectordb, DIM)
    antes = leitor.count_rows()
    assert antes > 0

    escrever(cfg, "segundo.md", "# Dois\n\nDocumento acrescentado depois. " * 30)
    pipe.run()

    leitor.atualizar()
    assert leitor.count_rows() > antes, "o leitor continuou preso ao snapshot antigo"
