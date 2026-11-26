"""Qual ficheiro está aberto no VS Code ou no Cursor — sem extensão nenhuma.

O modo debug ("Jarvis, debuga este código") precisa de saber DE QUE código se
fala. Nenhum dos dois editores expõe isso a outro programa sem uma extensão
instalada, mas os dois põem o ficheiro ativo no TÍTULO da janela:

    "● app.py - jarvis - Visual Studio Code"
    "app.py - meu-projeto - Cursor"

O título dá o NOME do ficheiro e o nome da PASTA do projeto, não o caminho.
O caminho sai das pastas que o próprio editor guarda como recentes em
%APPDATA%\\<Code|Cursor>\\User — formato real, visto nesta máquina:

    globalStorage/storage.json
        windowsState.lastActiveWindow.folder / openedWindows[].folder
        backupWorkspaces.folders[].folderUri
        profileAssociations.workspaces  (chaves = URIs de pastas)
    globalStorage/state.vscdb  (SQLite, tabela ItemTable)
        history.recentlyOpenedPathsList -> {"entries": [{"folderUri"|"fileUri"|"workspace"}]}
        (no Cursor desta máquina existe; no VS Code, não)
    workspaceStorage/<hash>/workspace.json -> {"folder": uri} ou {"workspace": uri}

Tudo é LIDO, nunca escrito: o SQLite abre em `mode=ro`, e uma falha a ler
qualquer destas fontes só tira essa fonte da lista — o editor pode estar a
gravar o ficheiro naquele instante, e o debug não pode cair por isso.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

# Processo -> nome falado do editor.
PROCESSOS_EDITOR = {
    "code.exe": "VS Code",
    "code - insiders.exe": "VS Code",
    "vscodium.exe": "VS Code",
    "cursor.exe": "Cursor",
}
# O último pedaço do título, para quando o nome do processo não veio (o
# psutil falha em processos elevados — justamente o caso "[Administrator]").
SUFIXOS_EDITOR = (
    ("visual studio code - insiders", "VS Code"),
    ("visual studio code", "VS Code"),
    ("vscodium", "VS Code"),
    ("cursor", "Cursor"),
)
# Pasta de dados de cada editor dentro de %APPDATA%.
PASTA_DADOS = {"VS Code": ("Code", "Code - Insiders", "VSCodium"),
               "Cursor": ("Cursor",)}

# Ficheiros sem extensão que são código de verdade. Fora estes, um "nome"
# sem ponto no título é uma aba que não é ficheiro: "Welcome", "Settings",
# "Extension: Python", "Untitled-1".
SEM_EXTENSAO_VALIDOS = {"dockerfile", "makefile", "procfile", "jenkinsfile",
                        "gemfile", "rakefile", "vagrantfile"}

# Pastas que nunca têm o código que a pessoa está a editar e que, varridas,
# custariam segundos: o .venv do JARVIS sozinho tem dezenas de milhares de
# ficheiros, e um "app.py" lá dentro seria a resposta errada.
PASTAS_PULADAS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__",
                  "site-packages", ".mypy_cache", ".pytest_cache", ".tox",
                  "dist", "build", ".next", "target", ".idea", ".vs",
                  # Worktrees do Claude Code: cópias inteiras do repositório
                  # dentro dele. Em C:\...\jarvis havia várias, cada uma com
                  # o seu core/assistant.py — e a mais recente nem sempre é a
                  # que está aberta no editor.
                  ".claude"}
MAX_ENTRADAS_POR_PASTA = 30000

_SEPARADOR = re.compile(r"\s+[-\u2013\u2014]\s+")
_ETIQUETA = re.compile(r"\s*\[[^\]]*\]\s*")          # [Administrator], [Restricted Mode]
_PARENTESE_FINAL = re.compile(r"\s*\((?:workspace|espa[çc]o de trabalho|working tree|"
                              r"index|deleted|read-only|readonly|somente leitura|"
                              r"\d+)\)\s*$", re.IGNORECASE)
_MARCA_SUJO = re.compile(r"^[\s\u25cf\u2022*]+")   # ● do ficheiro por gravar


@dataclass
class TituloEditor:
    editor: str            # "VS Code" | "Cursor"
    nome: str              # "app.py" (pode trazer "src/app.py" num título configurado)
    projeto: str = ""      # "jarvis" — a pasta raiz, quando o título a mostra
    por_gravar: bool = False


@dataclass
class ArquivoAberto:
    editor: str
    caminho: Path
    projeto: str = ""
    por_gravar: bool = False
    titulo: str = ""


class FalhaEditor(Exception):
    """Motivo, já em forma de frase falada, de não haver ficheiro para analisar."""


# ----------------------------------------------------------------- título
def editor_da_janela(titulo: str, processo: str = "") -> Optional[str]:
    """"VS Code", "Cursor" ou None."""
    p = (processo or "").strip().lower()
    if p in PROCESSOS_EDITOR:
        return PROCESSOS_EDITOR[p]
    t = _ETIQUETA.sub(" ", titulo or "").strip().lower()
    for sufixo, nome in SUFIXOS_EDITOR:
        if t.endswith(sufixo):
            return nome
    return None


def _limpar(pedaco: str) -> str:
    pedaco = _ETIQUETA.sub(" ", pedaco)
    pedaco = _PARENTESE_FINAL.sub("", pedaco)
    return pedaco.strip()


def parece_ficheiro(nome: str) -> bool:
    base = re.split(r"[\\/]", nome)[-1]
    if base.lower() in SEM_EXTENSAO_VALIDOS:
        return True
    return bool(re.search(r"[^.\s]\.[A-Za-z0-9_+-]{1,12}$", base))


def analisar_titulo(titulo: str, processo: str = "") -> Optional[TituloEditor]:
    """Nome do ficheiro e pasta do projeto a partir do título da janela.

    Os pedaços são separados por " - ". O primeiro é a aba ativa; o último,
    o nome do programa; o segundo, quando há três ou mais, é a pasta raiz.
    Etiquetas entre colchetes ("[Administrator]", "[Restricted Mode]",
    "[Extension Development Host]") podem aparecer em qualquer ponta e saem
    antes da divisão — senão "Visual Studio Code [Administrator]" deixaria de
    ser reconhecido como o nome do programa.
    """
    editor = editor_da_janela(titulo, processo)
    if editor is None or not titulo:
        return None
    sem_etiquetas = _ETIQUETA.sub(" ", titulo).strip()
    marca = _MARCA_SUJO.match(sem_etiquetas)
    por_gravar = bool(marca and marca.group(0).strip())
    sem_etiquetas = _MARCA_SUJO.sub("", sem_etiquetas)
    pedacos = [_limpar(p) for p in _SEPARADOR.split(sem_etiquetas)]
    pedacos = [p for p in pedacos if p]
    # Tira o nome do programa do fim, se lá estiver.
    if pedacos and editor_da_janela(pedacos[-1]) is not None:
        pedacos = pedacos[:-1]
    if not pedacos:
        return None
    nome = pedacos[0]
    projeto = pedacos[1] if len(pedacos) >= 2 else ""
    if not parece_ficheiro(nome):
        return None
    return TituloEditor(editor=editor, nome=nome, projeto=projeto,
                        por_gravar=por_gravar)


# ------------------------------------------------- pastas que o editor guarda
def uri_para_caminho(uri: str) -> Optional[Path]:
    """"file:///c%3A/Users/User/jarvis" -> Path("c:/Users/User/jarvis").

    URIs remotas (vscode-remote://wsl+..., ssh) não têm caminho neste disco.
    """
    if not uri or not isinstance(uri, str):
        return None
    u = urlparse(uri)
    if u.scheme != "file":
        return None
    caminho = unquote(u.path)
    if re.match(r"^/[A-Za-z]:", caminho):
        caminho = caminho[1:]
    if u.netloc:                       # \\servidor\partilha
        caminho = f"//{u.netloc}{caminho}"
    return Path(caminho)


def _ler_json(caminho: Path):
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except Exception:
        return None


def _pastas_do_workspace(arquivo: Path) -> List[Path]:
    """Pastas de um .code-workspace. O formato aceita comentários e vírgulas
    soltas (é JSONC); se o json não engolir, o workspace fica de fora."""
    dados = _ler_json(arquivo)
    pastas = []
    for item in (dados or {}).get("folders", []) if isinstance(dados, dict) else []:
        if not isinstance(item, dict):
            continue
        if item.get("uri"):
            p = uri_para_caminho(item["uri"])
        elif item.get("path"):
            p = Path(item["path"])
            if not p.is_absolute():
                p = arquivo.parent / p
        else:
            p = None
        if p is not None:
            pastas.append(p)
    return pastas


def _recentes_do_sqlite(state: Path) -> Tuple[List[Path], List[Path]]:
    """history.recentlyOpenedPathsList do state.vscdb, só de leitura."""
    pastas: List[Path] = []
    arquivos: List[Path] = []
    if not state.is_file():
        return pastas, arquivos
    try:
        con = sqlite3.connect(f"{state.resolve().as_uri()}?mode=ro", uri=True, timeout=1)
        try:
            linha = con.execute("SELECT value FROM ItemTable WHERE key = ?",
                                ("history.recentlyOpenedPathsList",)).fetchone()
        finally:
            con.close()
        dados = json.loads(linha[0]) if linha else {}
    except Exception:
        return pastas, arquivos
    for e in dados.get("entries", []) if isinstance(dados, dict) else []:
        if not isinstance(e, dict):
            continue
        if e.get("folderUri"):
            p = uri_para_caminho(e["folderUri"])
            if p is not None:
                pastas.append(p)
        elif e.get("fileUri"):
            p = uri_para_caminho(e["fileUri"])
            if p is not None:
                arquivos.append(p)
        elif isinstance(e.get("workspace"), dict):
            p = uri_para_caminho(e["workspace"].get("configPath", ""))
            if p is not None:
                pastas.extend(_pastas_do_workspace(p))
    return pastas, arquivos


def recentes_do_editor(editor: str, appdata: Optional[Path] = None
                       ) -> Tuple[List[Path], List[Path]]:
    """(pastas, ficheiros) que o editor lembra, os mais recentes primeiro.

    Pastas repetidas saem; pastas que já não existem também.
    """
    base = appdata or os.environ.get("APPDATA")
    raiz_appdata = Path(base) if base else None
    pastas: List[Path] = []
    arquivos: List[Path] = []
    if raiz_appdata is None:
        return pastas, arquivos

    for nome_pasta in PASTA_DADOS.get(editor, ()):
        user = raiz_appdata / nome_pasta / "User"
        if not user.is_dir():
            continue
        storage = _ler_json(user / "globalStorage" / "storage.json")
        if isinstance(storage, dict):
            estado = storage.get("windowsState") or {}
            janelas = [estado.get("lastActiveWindow") or {}] + list(
                estado.get("openedWindows") or [])
            for j in janelas:
                if isinstance(j, dict) and j.get("folder"):
                    p = uri_para_caminho(j["folder"])
                    if p is not None:
                        pastas.append(p)
            for f in (storage.get("backupWorkspaces") or {}).get("folders", []) or []:
                if isinstance(f, dict):
                    p = uri_para_caminho(f.get("folderUri", ""))
                    if p is not None:
                        pastas.append(p)
            for uri in ((storage.get("profileAssociations") or {})
                        .get("workspaces") or {}):
                p = uri_para_caminho(uri)
                if p is not None:
                    if p.suffix.lower() == ".code-workspace":
                        pastas.extend(_pastas_do_workspace(p))
                    else:
                        pastas.append(p)

        p_sql, a_sql = _recentes_do_sqlite(user / "globalStorage" / "state.vscdb")
        pastas.extend(p_sql)
        arquivos.extend(a_sql)

        # workspaceStorage: uma pasta por projeto já aberto; a data de
        # modificação dela diz quando foi usado pela última vez.
        ws = user / "workspaceStorage"
        try:
            entradas = sorted((d for d in ws.iterdir() if d.is_dir()),
                              key=lambda d: d.stat().st_mtime, reverse=True)
        except Exception:
            entradas = []
        for d in entradas:
            dados = _ler_json(d / "workspace.json")
            if not isinstance(dados, dict):
                continue
            if dados.get("folder"):
                p = uri_para_caminho(dados["folder"])
                if p is not None:
                    pastas.append(p)
            elif dados.get("workspace"):
                p = uri_para_caminho(dados["workspace"])
                if p is not None:
                    pastas.extend(_pastas_do_workspace(p))

    return _unicos_existentes(pastas, Path.is_dir), _unicos_existentes(arquivos, Path.is_file)


def _unicos_existentes(caminhos: Iterable[Path], existe: Callable[[Path], bool]) -> List[Path]:
    vistos = set()
    saida = []
    for p in caminhos:
        chave = os.path.normcase(str(p))
        if chave in vistos:
            continue
        vistos.add(chave)
        try:
            if existe(p):
                saida.append(p)
        except OSError:
            continue
    return saida


# ------------------------------------------------------- achar o ficheiro
def _procurar_na_pasta(pasta: Path, nome: str) -> List[Path]:
    """Ficheiros com este nome dentro da pasta, sem descer no lixo."""
    alvo = nome.lower()
    achados: List[Path] = []
    contados = 0
    for raiz, dirs, ficheiros in os.walk(pasta):
        dirs[:] = [d for d in dirs if d.lower() not in PASTAS_PULADAS]
        contados += len(ficheiros) + len(dirs)
        for f in ficheiros:
            if f.lower() == alvo:
                achados.append(Path(raiz) / f)
        if contados > MAX_ENTRADAS_POR_PASTA:
            break
    return achados


def _dentro_de_projeto(caminho: Path, projeto: str) -> bool:
    if not projeto:
        return False
    alvo = projeto.lower()
    return any(p.name.lower() == alvo for p in caminho.parents)


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def resolver_caminho(nome: str, projeto: str = "",
                     pastas: Sequence[Path] = (), recentes: Sequence[Path] = (),
                     buscar: Optional[Callable[[str], Sequence[Path]]] = None
                     ) -> Optional[Path]:
    """Caminho completo do ficheiro que o título mostra.

    Ordem das fontes: ficheiros recentes do editor, pastas recentes (a do
    projeto do título primeiro) e, só se nada aparecer, a pesquisa do índice
    do Windows (`buscar`). Entre vários candidatos ganha o que está numa pasta
    com o nome do projeto do título; empatado isso, o modificado há menos
    tempo — é quase sempre o que a pessoa acabou de gravar.
    """
    nome = (nome or "").strip()
    if not nome:
        return None
    relativo = nome.replace("\\", "/")
    base = relativo.split("/")[-1]
    candidatos: List[Path] = []

    for r in recentes:
        if r.name.lower() == base.lower() and r.is_file():
            candidatos.append(r)

    # A pasta com o nome do projeto do título primeiro. Se ela tiver o
    # ficheiro, basta: varrer as outras só gasta tempo e traz homónimos de
    # outros projetos (todo projeto Python tem um "main.py").
    do_projeto = [p for p in pastas if projeto and p.name.lower() == projeto.lower()]
    outras = [p for p in pastas if p not in do_projeto]
    for grupo in (do_projeto, outras):
        achados_grupo: List[Path] = []
        for pasta in grupo:
            if "/" in relativo:                  # título com caminho relativo
                direto = pasta / relativo
                if direto.is_file():
                    achados_grupo.append(direto)
                    continue
            achados_grupo.extend(_procurar_na_pasta(pasta, base))
        candidatos.extend(achados_grupo)
        if achados_grupo:
            break

    if not candidatos and buscar is not None:
        try:
            candidatos = [Path(c) for c in buscar(base)
                          if Path(c).name.lower() == base.lower()]
        except Exception:
            candidatos = []

    existentes = _unicos_existentes(candidatos, Path.is_file)
    if not existentes:
        return None
    if "/" in relativo:
        exatos = [c for c in existentes
                  if c.as_posix().lower().endswith("/" + relativo.lower())]
        existentes = exatos or existentes
    return max(existentes, key=lambda c: (_dentro_de_projeto(c, projeto), _mtime(c)))


# ------------------------------------------------------- a janela certa
def _janela_em_foco() -> int:
    from adapters import janelas

    if not janelas.EH_WINDOWS:
        return 0
    try:
        return int(janelas._user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def janela_do_editor(listar: Optional[Callable] = None,
                     em_foco: Optional[Callable[[], int]] = None):
    """(janela, TituloEditor) do editor a usar, ou None.

    A janela EM FOCO ganha se for de um editor. Senão, a primeira da lista —
    o EnumWindows devolve na ordem Z, de cima para baixo, então a primeira é a
    usada há menos tempo. Isto importa porque o pedido costuma vir quando o
    foco está noutro lado: no painel do JARVIS, ou no celular.
    """
    if listar is None:
        from adapters import janelas

        listar = lambda: janelas.listar(incluir_minimizadas=True)  # noqa: E731
    em_foco = em_foco or _janela_em_foco
    try:
        todas = list(listar())
    except Exception:
        todas = []
    foco = em_foco()
    editores = [(j, analisar_titulo(j.titulo, j.processo)) for j in todas
                if editor_da_janela(j.titulo, j.processo)]
    editores.sort(key=lambda par: par[0].hwnd != foco)   # estável: foco primeiro
    # Prefere uma janela com ficheiro aberto; a de cima sem ficheiro só serve
    # para dizer "não vejo ficheiro aberto".
    for j, t in editores:
        if t is not None:
            return j, t
    if editores:
        return editores[0][0], None
    return None


def localizar_arquivo_aberto(listar=None, em_foco=None, appdata=None,
                             buscar=None) -> ArquivoAberto:
    """O ficheiro aberto no VS Code/Cursor, ou FalhaEditor com o motivo."""
    achado = janela_do_editor(listar, em_foco)
    if achado is None:
        raise FalhaEditor("Não encontrei nenhuma janela do VS Code nem do Cursor aberta.")
    janela, titulo = achado
    if titulo is None:
        if re.search(r"untitled|sem\s+t[íi]tulo", janela.titulo or "", re.IGNORECASE):
            raise FalhaEditor("O arquivo aberto no editor ainda não foi gravado. "
                              "Grave-o primeiro para eu poder analisar.")
        raise FalhaEditor("Vejo o editor aberto, mas nenhum arquivo de código em primeiro plano.")
    if re.match(r"untitled-\d+", titulo.nome, re.IGNORECASE):
        raise FalhaEditor("O arquivo aberto no editor ainda não foi gravado. "
                          "Grave-o primeiro para eu poder analisar.")

    pastas, recentes = recentes_do_editor(titulo.editor, appdata)
    if buscar is None:
        def buscar(termo: str):
            from adapters import arquivos

            return [a.caminho for a in arquivos.buscar(termo, limite=10)]
    caminho = resolver_caminho(titulo.nome, titulo.projeto, pastas, recentes, buscar)
    if caminho is None:
        onde = f" do projeto {titulo.projeto}" if titulo.projeto else ""
        raise FalhaEditor(f"Vejo o {titulo.nome}{onde} aberto no {titulo.editor}, "
                          f"mas não encontrei esse arquivo no disco.")
    return ArquivoAberto(editor=titulo.editor, caminho=caminho,
                         projeto=titulo.projeto, por_gravar=titulo.por_gravar,
                         titulo=janela.titulo)


__all__ = ["ArquivoAberto", "FalhaEditor", "TituloEditor", "analisar_titulo",
           "editor_da_janela", "janela_do_editor", "localizar_arquivo_aberto",
           "recentes_do_editor", "resolver_caminho", "uri_para_caminho"]
