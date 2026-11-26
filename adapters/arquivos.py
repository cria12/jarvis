"""Busca de arquivos pelo índice do Windows — sem varrer disco.

POR QUE O ÍNDICE E NÃO `os.walk`
Varrer o disco atrás de "contrato" levaria minutos e ainda perderia o conteúdo
dos PDFs. O Windows já mantém um índice de nome E conteúdo, atualizado
continuamente, e responde em milissegundos. Verificado nesta máquina: a
consulta funciona e devolve caminhos reais.

POR QUE VIA POWERSHELL E NÃO COM DIRETO
Falar com o provedor `Search.CollatorDSO` a partir do Python exigiria pywin32
ou comtypes — mais uma dependência com binário nativo, justamente a categoria
que o Smart App Control desta máquina anda bloqueando. O PowerShell já está
instalado e o custo é um subprocesso de ~300 ms, aceitável para uma busca que
o usuário pediu em voz alta.

FRONTEIRA DE PRIVACIDADE
O índice cobre o computador inteiro, incluindo AppData, caches de navegador e
arquivos de configuração com credenciais. As buscas ficam restritas às RAÍZES
PERMITIDAS do config, e o resultado é filtrado de novo em Python — defesa em
profundidade, para o caso de o SCOPE da consulta falhar silenciosamente.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

# Extensões que não interessam numa busca falada: binários, temporários e
# artefatos de build enchem o resultado e escondem o que a pessoa quer.
EXT_IGNORADAS = {
    ".tmp", ".log", ".bak", ".dll", ".pyd", ".exe", ".sys", ".dat", ".db-wal",
    ".db-shm", ".lock", ".pyc", ".obj", ".pdb", ".cache", ".etl", ".evtx",
}
# As mesmas pastas, em forma de URL, para o filtro dentro da consulta.
PASTAS_EXCLUIDAS_SQL = ("AppData", "node_modules", ".git", "__pycache__",
                        ".venv", "venv", "site-packages")

PASTAS_IGNORADAS = re.compile(
    r"\\(?:AppData|node_modules|\.git|__pycache__|\.venv|venv|"
    r"Windows|Program Files|ProgramData|\$Recycle\.Bin)\\",
    re.IGNORECASE,
)


@dataclass
class Arquivo:
    caminho: str
    nome: str
    tamanho: int
    modificado: float
    tipo: str = ""

    @property
    def extensao(self) -> str:
        return Path(self.caminho).suffix.lower()

    @property
    def pasta(self) -> str:
        return str(Path(self.caminho).parent)

    def para_json(self) -> dict:
        return {
            "caminho": self.caminho, "nome": self.nome, "pasta": self.pasta,
            "tamanho": self.tamanho, "extensao": self.extensao,
            "modificado": self.modificado,
            "modificado_txt": time.strftime("%d/%m/%Y %H:%M",
                                            time.localtime(self.modificado)),
        }


def raizes_padrao() -> List[str]:
    """Pastas onde o usuário guarda o que é dele."""
    perfil = Path(os.environ.get("USERPROFILE", str(Path.home())))
    candidatas = [
        perfil / "Documents", perfil / "Documentos",
        perfil / "Downloads", perfil / "Desktop", perfil / "Área de Trabalho",
        perfil / "Pictures", perfil / "Imagens",
    ]
    return [str(c) for c in candidatas if c.exists()]


# Aspas de TODOS os tipos. O PowerShell trata as aspas curvas ‘ ’ ‚ ‛ “ ” „
# como aspas retas — e o modelo, ou um texto colado, escreve-as sem querer.
ASPAS = r"[\"'`‘’‚‛“”„]"
EXTENSAO_VALIDA = re.compile(r"^\.?[a-z0-9]{1,10}$")
VARIAVEL_SQL = "JARVIS_BUSCA_SQL"


def _escapar(termo: str) -> str:
    """Neutraliza aspas — a consulta vai dentro de uma string SQL."""
    return re.sub(ASPAS, " ", termo or "").strip()


def _extensoes_validas(extensoes: Optional[Sequence[str]]) -> List[str]:
    """Só letras e dígitos. As extensões vêm do MODELO (argumento de
    ferramenta), e o que o modelo escreve pode ter sido ditado por um texto
    malicioso que ele leu. Uma "extensão" como `pdf'') OR (1=1` ia direto
    para a consulta; agora simplesmente não é extensão."""
    validas = []
    for e in extensoes or []:
        e = str(e).strip().lower()
        if EXTENSAO_VALIDA.match(e):
            validas.append(e if e.startswith(".") else "." + e)
    return validas


def _dentro_das_raizes(caminho: str, raizes: Sequence[str]) -> bool:
    try:
        p = Path(caminho).resolve()
    except Exception:
        return False
    for r in raizes:
        try:
            p.relative_to(Path(r).resolve())
            return True
        except ValueError:
            continue
    return False


def buscar(termo: str, raizes: Optional[Sequence[str]] = None, limite: int = 10,
           dias: Optional[int] = None, extensoes: Optional[Sequence[str]] = None,
           timeout: float = 12.0) -> List[Arquivo]:
    """Consulta o índice do Windows dentro das raízes permitidas."""
    termo = _escapar(termo)
    extensoes = _extensoes_validas(extensoes)
    # Termo vazio é válido QUANDO há filtro: "acha o PDF de ontem" não tem
    # nome nenhum para procurar, tem tipo e data. Antes, o tipo virava termo
    # ("pdf"), e a busca exigia "pdf" no NOME do arquivo — não achava nada.
    if (not termo and not (extensoes or dias)) or sys.platform != "win32":
        return []
    raizes = list(raizes or raizes_padrao())
    if not raizes:
        return []

    escopos = " OR ".join(
        "SCOPE='file:{}'".format(
            str(Path(r)).replace("\\", "/").replace("'", "''"))
        for r in raizes
    )
    condicoes = [f"({escopos})"]
    # EXCLUIR NO SQL, NÃO SÓ EM PYTHON. A consulta pede os N mais recentes;
    # se as pastas a ignorar só fossem tiradas depois, os N podiam ser TODOS
    # lixo. Medido: "onde está a planilha" devolvia 0 porque os 32 CSVs mais
    # recentes eram dados de teste do numpy dentro do .venv do próprio JARVIS
    # — e as planilhas de verdade nunca chegavam a entrar na lista.
    for pasta in PASTAS_EXCLUIDAS_SQL:
        condicoes.append(f"NOT System.ItemUrl LIKE '%/{pasta}/%'")
    # Busca por NOME (com prefixo) ou por CONTEÚDO. As duas juntas cobrem
    # "acha o contrato" (nome) e "acha onde falo de rescisão" (conteúdo).
    if termo:
        condicoes.append(
            f"(CONTAINS(System.ItemNameDisplay, '\"{termo}*\"') "
            f"OR FREETEXT('{termo}'))"
        )
    if dias:
        condicoes.append(
            f"System.DateModified > '{time.strftime('%Y-%m-%d', time.localtime(time.time() - int(dias) * 86400))}'"
        )
    if extensoes:
        alvos = " OR ".join(
            f"System.FileExtension='{e}'" for e in extensoes
        )
        condicoes.append(f"({alvos})")

    sql = (
        # System.ItemUrl e NÃO ItemPathDisplay: o "display" vem LOCALIZADO
        # ("C:\Usuários\User\Documentos"), que não existe no sistema de
        # arquivos. Comparar isso com a raiz real fazia o filtro de segurança
        # descartar 100% dos resultados — a busca parecia quebrada quando na
        # verdade só o caminho estava no idioma da interface.
        f"SELECT TOP {max(1, min(limite * 4, 80))} System.ItemUrl, "
        f"System.ItemNameDisplay, System.Size, System.DateModified "
        f"FROM SYSTEMINDEX WHERE " + " AND ".join(condicoes) +
        " ORDER BY System.DateModified DESC"
    )

    # A CONSULTA NÃO ENTRA NO TEXTO DO SCRIPT. Ela vai por variável de
    # ambiente, e o script só a lê. Antes, o SQL era colado dentro de uma
    # string do PowerShell: bastava uma aspa que escapasse do tratamento —
    # e as aspas curvas escapavam — para o resto do texto virar CÓDIGO
    # executado no PC. Por variável de ambiente, o pior que um texto
    # malicioso consegue é uma consulta de busca que não acha nada.
    #
    # UTF-8 NA SAÍDA DO POWERSHELL. O 5.1 escreve na página de código da
    # consola (cp850), e o Python lê em UTF-8: "Cópia de Plano.xlsx" chegava
    # como "C�pia" — e era isso que a Siri ia ler em voz alta.
    script = f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference='Stop'
$c = New-Object -ComObject ADODB.Connection
$c.Open('Provider=Search.CollatorDSO;Extended Properties="Application=Windows"')
$rs = $c.Execute($env:{VARIAVEL_SQL})
$saida = @()
while (-not $rs.EOF) {{
  $saida += [pscustomobject]@{{
    caminho = $rs.Fields.Item(0).Value
    nome    = $rs.Fields.Item(1).Value
    tamanho = $rs.Fields.Item(2).Value
    mod     = $rs.Fields.Item(3).Value
  }}
  $rs.MoveNext()
}}
$c.Close()
$saida | ConvertTo-Json -Compress -Depth 3
"""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=timeout,
            creationflags=SEM_JANELA, encoding="utf-8", errors="replace",
            env={**os.environ, VARIAVEL_SQL: sql},
        )
    except Exception:
        return []

    bruto = (proc.stdout or "").strip()
    if not bruto:
        return []
    try:
        dados = json.loads(bruto)
    except Exception:
        return []
    if isinstance(dados, dict):
        dados = [dados]

    achados: List[Arquivo] = []
    for d in dados:
        caminho = _url_para_caminho((d.get("caminho") or "").strip())
        if not caminho or PASTAS_IGNORADAS.search(caminho):
            continue
        if Path(caminho).suffix.lower() in EXT_IGNORADAS:
            continue
        # Segunda checagem, em Python: o SCOPE pode falhar em silêncio.
        if not _dentro_das_raizes(caminho, raizes):
            continue
        achados.append(Arquivo(
            caminho=caminho,
            nome=(d.get("nome") or Path(caminho).name),
            tamanho=int(d.get("tamanho") or 0),
            modificado=_para_epoch(d.get("mod")),
        ))
        if len(achados) >= limite:
            break
    return achados


def _url_para_caminho(url: str) -> str:
    r"""Converte `file:C:/Users/...` no caminho nativo `C:\Users\...`."""
    if not url:
        return ""
    if url.lower().startswith("file:"):
        url = url[5:]
    url = url.lstrip("/")
    return str(Path(url.replace("/", os.sep)))


def _para_epoch(valor) -> float:
    """A data vem do PowerShell como '/Date(1757...)/' ou ISO."""
    if not valor:
        return 0.0
    texto = str(valor)
    m = re.search(r"/Date\((\d+)", texto)
    if m:
        return int(m.group(1)) / 1000.0
    for formato in ("%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return time.mktime(time.strptime(texto[:19], formato))
        except Exception:
            continue
    return 0.0


def abrir_arquivo(caminho: str, raizes: Optional[Sequence[str]] = None) -> tuple:
    """Abre um arquivo no programa padrão, se estiver dentro das raízes."""
    raizes = list(raizes or raizes_padrao())
    if not _dentro_das_raizes(caminho, raizes):
        return False, "esse caminho está fora das pastas permitidas"
    if not Path(caminho).exists():
        return False, "o arquivo não existe mais"
    try:
        from adapters.sistema import abrir_no_sistema

        abrir_no_sistema(caminho)
        return True, caminho
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
