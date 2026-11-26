"""Leitores de arquivo: transformam um caminho em uma lista de `Block`.

Cada loader preserva a fronteira natural do formato — página no PDF, seção no
Markdown, planilha no XLSX. É isso que permite responder "isso está na página 7
do contrato" em vez de "isso está em algum lugar do seu disco".
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, List

from core.models import Block

# Extensões tratadas como texto simples: código-fonte, configuração, notas,
# legendas. Todas caem no mesmo loader porque o conteúdo já é texto — o que
# muda entre elas é só o nome. Manter a lista larga é barato e evita a
# frustração de largar um arquivo na pasta e ele ser ignorado em silêncio.
CODE_EXT = {
    # linguagens
    ".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
    ".java", ".kt", ".kts", ".go", ".rs", ".rb", ".php", ".swift", ".scala",
    ".c", ".cpp", ".cc", ".h", ".hpp", ".cs", ".fs", ".vb", ".dart", ".lua",
    ".pl", ".r", ".jl", ".ex", ".exs", ".clj", ".hs", ".nim", ".zig", ".asm",
    # web e estilo
    ".css", ".scss", ".sass", ".less",
    # dados e configuração
    ".sql", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".properties", ".env", ".proto", ".graphql", ".tf", ".hcl",
    # scripts
    ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd", ".gradle",
    # texto e notas
    ".log", ".rst", ".tex", ".org", ".adoc", ".nfo",
}


def _read_text(path: Path) -> str:
    """Leitura tolerante a encoding.

    No Windows o padrão do `open()` é cp1252 — ler um .md em UTF-8 sem dizer
    isso corrompe todos os acentos. Tentamos UTF-8 e caímos para latin-1, que
    nunca falha, apenas no pior caso degrada.
    """
    for enc in ("utf-8", "utf-8-sig", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_bytes().decode("utf-8", errors="replace")


def load_pdf(path: Path) -> List[Block]:
    import pymupdf

    blocks: List[Block] = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc, start=1):
            text = page.get_text("text").strip()
            if text:
                blocks.append(Block(text=text, page=i))
    return blocks


def load_markdown(path: Path) -> List[Block]:
    """Divide por cabeçalhos, guardando o título da seção como metadado."""
    raw = _read_text(path)
    parts = re.split(r"^(#{1,6}\s+.*)$", raw, flags=re.MULTILINE)
    blocks: List[Block] = []
    current_section = ""
    # parts alterna: [texto, cabeçalho, texto, cabeçalho, ...]
    if parts and parts[0].strip():
        blocks.append(Block(text=parts[0].strip(), section=""))
    for i in range(1, len(parts), 2):
        current_section = parts[i].lstrip("#").strip()
        body = parts[i + 1].strip() if i + 1 < len(parts) else ""
        content = f"{current_section}\n\n{body}".strip()
        if content:
            blocks.append(Block(text=content, section=current_section))
    return blocks


def load_txt(path: Path) -> List[Block]:
    text = _read_text(path).strip()
    return [Block(text=text)] if text else []


def load_docx(path: Path) -> List[Block]:
    """Parágrafos agrupados por cabeçalho; tabelas viradas em texto tabulado."""
    import docx

    doc = docx.Document(str(path))
    blocks: List[Block] = []
    buffer: List[str] = []
    section = ""

    def flush() -> None:
        nonlocal buffer
        if buffer:
            text = "\n".join(buffer).strip()
            if text:
                blocks.append(Block(text=text, section=section))
            buffer = []

    for para in doc.paragraphs:
        style = (para.style.name or "").lower()
        text = para.text.strip()
        if not text:
            continue
        if style.startswith("heading") or style.startswith("título"):
            flush()
            section = text
            buffer.append(text)
        else:
            buffer.append(text)
    flush()

    for t_i, table in enumerate(doc.tables, start=1):
        rows = ["\t".join(cell.text.strip() for cell in row.cells) for row in table.rows]
        content = "\n".join(r for r in rows if r.strip())
        if content:
            blocks.append(Block(text=content, section=f"Tabela {t_i}"))
    return blocks


def load_xlsx(path: Path) -> List[Block]:
    """Uma planilha = um bloco. Cabeçalho repetido em cada linha para dar
    sentido semântico à linha isolada quando ela virar um chunk."""
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    blocks: List[Block] = []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        header = [str(c) if c is not None else "" for c in rows[0]]
        lines: List[str] = []
        for row in rows[1:]:
            pairs = [
                f"{h}: {v}"
                for h, v in zip(header, row)
                if v is not None and str(v).strip()
            ]
            if pairs:
                lines.append(" | ".join(pairs))
        if lines:
            blocks.append(Block(text="\n".join(lines), section=ws.title))
    wb.close()
    return blocks


def load_csv(path: Path) -> List[Block]:
    """CSV/TSV: cada linha vira "coluna: valor", como no XLSX.

    Repetir o cabeçalho em cada linha parece redundante, mas é o que dá sentido
    semântico a uma linha isolada quando ela vira um chunk sozinha. Sem isso, o
    embedding de "João; 1500; ativo" não significa nada.
    """
    import csv

    texto = _read_text(path)
    delimitador = "\t" if path.suffix.lower() == ".tsv" else None
    if delimitador is None:
        try:
            delimitador = csv.Sniffer().sniff(texto[:4096], delimiters=",;\t|").delimiter
        except csv.Error:
            delimitador = ","

    linhas = list(csv.reader(texto.splitlines(), delimiter=delimitador))
    if not linhas:
        return []
    cabecalho = [c.strip() for c in linhas[0]]
    saida = []
    for linha in linhas[1:]:
        pares = [f"{h}: {v.strip()}" for h, v in zip(cabecalho, linha) if v and v.strip()]
        if pares:
            saida.append(" | ".join(pares))
    if not saida:
        return [Block(text=texto.strip())] if texto.strip() else []
    return [Block(text="\n".join(saida), section=path.stem)]


# Tags que representam quebra visual. Sem inserir separador depois delas, o
# `text_content()` do lxml cola o fim de um elemento no começo do próximo e
# produz lixo como "Relatório AnualO faturamento cresceu" — que além de feio
# estraga o embedding, porque "AnualO" não é palavra nenhuma.
TAGS_BLOCO = {"p", "div", "br", "li", "tr", "td", "th", "section", "article",
              "header", "footer", "blockquote", "pre", "figcaption", "item",
              "h1", "h2", "h3", "h4", "h5", "h6"}


def _texto_de_html(bruto: str) -> str:
    """Extrai texto legível de HTML/XML, descartando script, style e navegação."""
    from lxml import html as lxml_html

    try:
        arvore = lxml_html.fromstring(bruto)
    except Exception:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", bruto)).strip()

    for tag in arvore.xpath("//script | //style | //nav | //noscript"):
        pai = tag.getparent()
        if pai is not None:
            pai.remove(tag)

    for el in arvore.iter():
        nome = el.tag if isinstance(el.tag, str) else ""
        if nome.lower() in TAGS_BLOCO:
            el.tail = (el.tail or "") + "\n"

    texto = arvore.text_content()
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r" *\n *", "\n", texto)
    return re.sub(r"\n{3,}", "\n\n", texto).strip()


# Índice, tempo (SRT ou VTT) e marcações de posição da legenda.
LEGENDA_RUIDO = re.compile(
    r"^\s*(?:\d+|WEBVTT.*|NOTE.*|"
    r"\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}\s*-->.*)\s*$",
    re.IGNORECASE,
)


def load_legenda(path: Path) -> List[Block]:
    """Legendas (.srt/.vtt) viram transcrição corrida.

    Um arquivo de legenda é uma transcrição de reunião ou vídeo — conteúdo tão
    válido quanto um .docx. Mas os índices e timestamps precisam sair: eles
    dominariam o embedding e o trecho recuperado apareceria como
    "1 00:00:01,000 --> 00:00:04,000" em vez da frase dita.
    """
    linhas = []
    anterior = None
    for linha in _read_text(path).splitlines():
        limpa = linha.strip()
        if not limpa or LEGENDA_RUIDO.match(limpa):
            continue
        limpa = re.sub(r"<[^>]+>", "", limpa)          # tags de estilo do VTT
        if limpa and limpa != anterior:                # legendas repetem falas
            linhas.append(limpa)
            anterior = limpa
    texto = " ".join(linhas).strip()
    return [Block(text=texto, section="transcrição")] if texto else []


def load_html(path: Path) -> List[Block]:
    texto = _texto_de_html(_read_text(path))
    return [Block(text=texto)] if texto else []


def load_pptx(path: Path) -> List[Block]:
    """Uma apresentação: cada SLIDE vira um bloco, com o título como seção.

    Slide é a fronteira natural aqui, do mesmo jeito que página é no PDF —
    permite responder "isso está no slide 7".
    """
    from pptx import Presentation

    apresentacao = Presentation(str(path))
    blocos: List[Block] = []
    for i, slide in enumerate(apresentacao.slides, start=1):
        partes: List[str] = []
        titulo = ""
        for forma in slide.shapes:
            if forma.has_text_frame:
                conteudo = forma.text_frame.text.strip()
                if conteudo:
                    if not titulo:
                        titulo = conteudo.splitlines()[0][:80]
                    partes.append(conteudo)
            if getattr(forma, "has_table", False):
                for linha in forma.table.rows:
                    celulas = "\t".join(c.text.strip() for c in linha.cells)
                    if celulas.strip():
                        partes.append(celulas)
        if slide.has_notes_slide:
            notas = slide.notes_slide.notes_text_frame.text.strip()
            if notas:
                partes.append(f"Notas do apresentador: {notas}")
        texto = "\n".join(partes).strip()
        if texto:
            blocos.append(Block(text=texto, page=i, section=titulo or f"Slide {i}"))
    return blocos


def load_rtf(path: Path) -> List[Block]:
    from striprtf.striprtf import rtf_to_text

    texto = rtf_to_text(_read_text(path), errors="ignore").strip()
    return [Block(text=texto)] if texto else []


def load_epub(path: Path) -> List[Block]:
    """EPUB é um ZIP de XHTML — lemos direto, sem biblioteca dedicada.

    Cada capítulo (documento interno) vira um bloco, preservando a ordem do
    arquivo, que é a ordem de leitura na prática.
    """
    import zipfile

    blocos: List[Block] = []
    with zipfile.ZipFile(path) as z:
        nomes = [n for n in z.namelist()
                 if n.lower().endswith((".xhtml", ".html", ".htm"))]
        for i, nome in enumerate(sorted(nomes), start=1):
            try:
                bruto = z.read(nome).decode("utf-8", errors="replace")
            except Exception:
                continue
            texto = _texto_de_html(bruto)
            if len(texto) > 40:  # descarta capa, sumário vazio e páginas técnicas
                blocos.append(Block(text=texto, page=i,
                                    section=Path(nome).stem.replace("_", " ")))
    return blocos


LOADERS: dict[str, Callable[[Path], List[Block]]] = {
    # documentos
    ".pdf": load_pdf,
    ".docx": load_docx,
    ".pptx": load_pptx,
    ".rtf": load_rtf,
    ".epub": load_epub,
    # texto estruturado
    ".md": load_markdown,
    ".markdown": load_markdown,
    ".txt": load_txt,
    # planilhas e tabelas
    ".xlsx": load_xlsx,
    ".xlsm": load_xlsx,
    ".csv": load_csv,
    ".tsv": load_csv,
    # marcação
    ".html": load_html,
    ".htm": load_html,
    ".xml": load_html,
    # legendas viram transcrição limpa, sem timestamps
    ".srt": load_legenda,
    ".vtt": load_legenda,
    # código, configuração e notas
    **{ext: load_txt for ext in CODE_EXT},
}

SUPPORTED_EXTENSIONS = set(LOADERS)


def load(path: Path) -> List[Block]:
    loader = LOADERS.get(path.suffix.lower())
    if loader is None:
        raise ValueError(f"Extensão não suportada: {path.suffix}")
    return loader(path)
