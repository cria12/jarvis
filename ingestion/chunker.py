"""Divisão de blocos em chunks com orçamento de tokens.

Estratégia: divisão HIERÁRQUICA, não por janela fixa. Tentamos cortar em
fronteiras cada vez menores — parágrafo, linha, frase, palavra — e só descemos
um nível quando o pedaço ainda não cabe. Isso evita o defeito clássico do
chunking ingênuo: partir uma frase no meio e produzir um vetor sem sentido.

SOBRE A CONTAGEM DE TOKENS
O multilingual-e5 usa o tokenizador XLM-RoBERTa (teto de 512 tokens), mas
contar com ele exigiria carregar o modelo só para dividir texto. Usamos o
tiktoken (cl100k) como estimador barato. Para português ele SUBESTIMA em
~10-20% frente ao XLM-R, e é exatamente por isso que o alvo é 400 tokens e não
512: a margem absorve a diferença e ainda sobra espaço para o prefixo
'passage: '. Não mexa nesse número sem refazer a conta.
"""
from __future__ import annotations

import re
from typing import Callable, List, Sequence

from core.models import Block

# Fronteiras da mais forte para a mais fraca.
SEPARATORS = ["\n\n", "\n", ". ", "; ", ", ", " "]


def make_token_counter() -> Callable[[str], int]:
    import tiktoken

    enc = tiktoken.get_encoding("cl100k_base")
    return lambda text: len(enc.encode(text, disallowed_special=()))


def _split_recursive(text: str, max_tokens: int, count: Callable[[str], int],
                     seps: Sequence[str] = SEPARATORS) -> List[str]:
    """Quebra `text` em pedaços que cabem em `max_tokens`."""
    if count(text) <= max_tokens:
        return [text] if text.strip() else []
    if not seps:
        # Sem fronteiras restantes: corte duro por caracteres (raro; ocorre em
        # tabelas densas ou strings base64 dentro de código).
        approx_chars = max(1, len(text) * max_tokens // max(1, count(text)))
        return [text[i:i + approx_chars] for i in range(0, len(text), approx_chars)]

    sep, rest = seps[0], seps[1:]
    parts = text.split(sep)
    out: List[str] = []
    buf = ""
    for part in parts:
        candidate = f"{buf}{sep}{part}" if buf else part
        if count(candidate) <= max_tokens:
            buf = candidate
        else:
            if buf:
                out.append(buf)
            # o pedaço isolado ainda pode ser grande demais: desce um nível
            if count(part) > max_tokens:
                out.extend(_split_recursive(part, max_tokens, count, rest))
                buf = ""
            else:
                buf = part
    if buf.strip():
        out.append(buf)
    return [p for p in out if p.strip()]


def _tail_overlap(text: str, overlap_tokens: int, count: Callable[[str], int]) -> str:
    """Devolve o final de `text` com ~overlap_tokens, cortando em frase.

    O overlap existe para que uma resposta que atravessa a fronteira de dois
    chunks continue recuperável. Cortar em frase (e não em palavra) mantém o
    trecho repetido legível dentro do prompt.
    """
    if overlap_tokens <= 0:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    tail: List[str] = []
    total = 0
    for sent in reversed(sentences):
        t = count(sent)
        if total + t > overlap_tokens and tail:
            break
        tail.insert(0, sent)
        total += t
    return " ".join(tail).strip()


def chunk_blocks(
    blocks: Sequence[Block],
    max_tokens: int,
    overlap_tokens: int,
    count: Callable[[str], int] | None = None,
) -> List[Block]:
    """Converte blocos brutos em blocos do tamanho certo, preservando metadados.

    O `page` e o `section` do bloco de origem são herdados por todos os chunks
    que dele derivam — é isso que sustenta a citação da fonte na resposta.
    """
    count = count or make_token_counter()
    out: List[Block] = []

    for block in blocks:
        pieces = _split_recursive(block.text, max_tokens, count)
        carry = ""
        for piece in pieces:
            text = f"{carry}\n{piece}".strip() if carry else piece.strip()
            # O overlap pode estourar o teto; se estourar, descartamos o overlap.
            if count(text) > max_tokens:
                text = piece.strip()
            if text:
                out.append(Block(text=text, page=block.page, section=block.section))
            carry = _tail_overlap(piece, overlap_tokens, count)
    return out
