"""Testes do chunker — a peça com mais chance de erro silencioso.

Um chunker quebrado não levanta exceção: ele só produz recuperação ruim.
Por isso testamos as invariantes explicitamente.
"""
from core.models import Block
from ingestion.chunker import chunk_blocks, make_token_counter

count = make_token_counter()


def test_texto_curto_vira_um_unico_chunk():
    blocks = [Block(text="Uma frase curta sobre o contrato.", page=3, section="Intro")]
    out = chunk_blocks(blocks, max_tokens=400, overlap_tokens=60, count=count)
    assert len(out) == 1
    assert out[0].page == 3 and out[0].section == "Intro"


def test_nenhum_chunk_excede_o_teto():
    texto = " ".join(f"Esta é a frase número {i} do documento de teste." for i in range(600))
    out = chunk_blocks([Block(text=texto)], max_tokens=400, overlap_tokens=60, count=count)
    assert len(out) > 1
    assert all(count(c.text) <= 400 for c in out), "chunk estourou o teto de tokens"


def test_metadados_sao_herdados_por_todos_os_chunks():
    texto = " ".join(f"Frase {i} com conteúdo suficiente para forçar a divisão." for i in range(400))
    out = chunk_blocks([Block(text=texto, page=7, section="Cláusulas")], 400, 60, count)
    assert len(out) > 1
    assert all(c.page == 7 and c.section == "Cláusulas" for c in out)


def test_overlap_preserva_continuidade():
    frases = [f"Frase {i} com algum conteúdo textual relevante aqui." for i in range(200)]
    out = chunk_blocks([Block(text=" ".join(frases))], max_tokens=120, overlap_tokens=30, count=count)
    assert len(out) > 2
    # O início do segundo chunk deve reaparecer no fim do primeiro.
    primeiro_fim = out[0].text[-40:]
    assert any(p in out[1].text for p in [primeiro_fim[-20:]]), "overlap não foi aplicado"


def test_blocos_vazios_sao_descartados():
    out = chunk_blocks([Block(text="   \n\n  ")], 400, 60, count)
    assert out == []
