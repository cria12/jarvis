"""Catálogo de ferramentas: IAs, programas e sites que o JARVIS sabe abrir.

SUBSTITUI a lista escrita à mão no config.yaml, que tinha 8 itens e não
conhecia nem o Ollama. Aqui o catálogo é um banco SQLite com ficha completa
por ferramenta, semeado com as IAs que o usuário definiu e engordado
automaticamente com o que está instalado na máquina.

DUAS ORIGENS
  semente       as IAs da lista do usuário, com URL e metadados escritos à mão
  menu_iniciar  descoberta automática dos atalhos do Menu Iniciar

POR QUE GUARDAR O CAMINHO DO .lnk EM VEZ DO .exe
Resolver um atalho para o executável final exige COM (WScript.Shell) e falha
em apps da Store, que não têm .exe fixo. Já `os.startfile` de um .lnk funciona
para todos — o próprio Windows resolve. Menos código e mais casos cobertos.
"""
from __future__ import annotations

import difflib
import os
import re
import sqlite3
import sys
import time
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

# Lida em descobrir_apps (os testes da descoberta do Windows fixam "win32").
_PLATAFORMA = sys.platform

SCHEMA = """
CREATE TABLE IF NOT EXISTS ferramentas (
    nome           TEXT PRIMARY KEY,
    icone          TEXT DEFAULT '',
    categoria      TEXT DEFAULT 'App',
    descricao      TEXT DEFAULT '',
    url            TEXT DEFAULT '',
    executavel     TEXT DEFAULT '',
    forma          TEXT DEFAULT 'app',      -- site | app | local
    precisa_login  INTEGER DEFAULT 0,
    tem_api        INTEGER DEFAULT 0,
    status         TEXT DEFAULT 'ativo',    -- ativo | inativo
    confirmacao    INTEGER DEFAULT 1,
    apelidos       TEXT DEFAULT '',
    origem         TEXT DEFAULT 'manual',
    criado_em      REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ferr_status ON ferramentas(status);
CREATE INDEX IF NOT EXISTS idx_ferr_categoria ON ferramentas(categoria);
"""

ICONES = {
    "IA": "🤖", "Imagem": "🎨", "Voz": "🔊", "STT": "🎤",
    "IA Local": "🖥️", "Navegador": "🌐", "Editor": "📝",
    "Comunicação": "💬", "Mídia": "🎵", "Sistema": "⚙️", "App": "📦",
}

# Lançadores que moram junto do projeto. O caminho é derivado de __file__ para
# acompanhar a pasta se o JARVIS for movido ou copiado para outra máquina.
LANCADOR_CLAUDE_CLI = (
    Path(__file__).resolve().parent.parent / "scripts" / "claude-code-cli.cmd"
)

# As ferramentas que o usuário definiu, com a ficha que ele pediu.
SEMENTE: List[dict] = [
    dict(nome="ChatGPT", categoria="IA", descricao="Conversas e código",
         url="https://chat.openai.com", forma="site", precisa_login=1, tem_api=1,
         apelidos="chat gpt,gpt,open ai,openai"),
    dict(nome="Claude", categoria="IA", descricao="Escrita e programação",
         url="https://claude.ai", forma="site", precisa_login=1, tem_api=1,
         apelidos="claude ai,anthropic,cloud,clod"),
    dict(nome="Gemini", categoria="IA", descricao="Pesquisa e multimodal",
         url="https://gemini.google.com", forma="site", precisa_login=1, tem_api=1,
         apelidos="gemini google,bard"),
    dict(nome="Perplexity", categoria="IA", descricao="Pesquisa web",
         url="https://www.perplexity.ai", forma="site", precisa_login=1, tem_api=1,
         apelidos="perplexidade,perplexity ai"),
    dict(nome="Grok", categoria="IA", descricao="IA da X",
         url="https://grok.com", forma="site", precisa_login=1, tem_api=1,
         apelidos="grok x,groq x"),
    dict(nome="Midjourney", categoria="Imagem", descricao="Artes",
         url="https://www.midjourney.com", forma="site", precisa_login=1, tem_api=0,
         apelidos="mid journey,midjorney"),
    dict(nome="Flux", categoria="Imagem", descricao="Geração local de imagens",
         url="https://blackforestlabs.ai", forma="site", precisa_login=0, tem_api=1,
         apelidos="flux ai,black forest"),
    dict(nome="ElevenLabs", categoria="Voz", descricao="Síntese de voz (TTS)",
         url="https://elevenlabs.io", forma="site", precisa_login=1, tem_api=1,
         apelidos="eleven labs,11 labs,eleven"),
    dict(nome="Whisper", categoria="STT", descricao="Reconhecimento de voz — integrado ao JARVIS",
         url="", forma="local", precisa_login=0, tem_api=1, confirmacao=0,
         apelidos="uisper,whisper ai"),
    dict(nome="Ollama", categoria="IA Local", descricao="Modelos de linguagem locais",
         url="http://localhost:11434", forma="local", precisa_login=0, tem_api=1,
         apelidos="olama,ollama ai,olhama"),
    # Aplicativo da Loja (MSIX). Não dá para apontar para o .exe dentro de
    # WindowsApps: a pasta é protegida por ACL e o caminho carrega a versão.
    # `shell:AppsFolder\<família>!<app>` é o endereço estável, e o ShellExecute
    # resolve. Se o aplicativo não estiver instalado, `url` é o plano B.
    #
    # Os apelidos são erros REAIS de transcrição, não variações imaginadas:
    # numa aula gravada o usuário disse "Cloud Code" e o Whisper transcreveu
    # assim mesmo.
    dict(nome="Claude Code", categoria="IA",
         descricao="Assistente de programação da Anthropic",
         url="https://claude.ai/code",
         executavel=r"shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude",
         forma="app", precisa_login=1, tem_api=1,
         apelidos="cloud code,claud code,clode code,claudi code,cloude code"),
    # O CLI, no terminal. Aponta para um LANÇADOR e não para o claude.exe: o
    # caminho do executável carrega o número da versão
    # (…\claude-code\2.1.260\claude.exe) e quebraria na próxima atualização.
    # O script descobre a versão instalada na hora e abre a janela.
    dict(nome="Claude Code CLI", categoria="IA",
         descricao="Claude Code no terminal",
         url="", executavel=str(LANCADOR_CLAUDE_CLI),
         forma="app", precisa_login=1, tem_api=1,
         apelidos="claude cli,cli do claude,claude code terminal,"
                  "claude no terminal,cloud code cli,claude terminal"),
]

# Pastas de atalho que só poluem o catálogo.
IGNORAR_ATALHO = re.compile(
    r"desinstal|uninstall|readme|leia-?me|licen|help|ajuda|manual|"
    r"website|site oficial|documenta|report|relatar|feedback|"
    r"prompt de comando|windows powershell|registry|regedit",
    re.IGNORECASE,
)


def _normalizar(texto: str) -> str:
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFD", texto or "")
        if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"[^a-z0-9 ]+", " ", sem_acento.lower()).strip()


@dataclass
class Ferramenta:
    nome: str
    icone: str
    categoria: str
    descricao: str
    url: str
    executavel: str
    forma: str
    precisa_login: bool
    tem_api: bool
    status: str
    confirmacao: bool
    apelidos: str
    origem: str

    @property
    def alvo(self) -> str:
        """O que efetivamente será aberto."""
        return self.url if self.forma == "site" else (self.executavel or self.url)

    def para_json(self) -> dict:
        d = self.__dict__.copy()
        d["apelidos"] = [a for a in (self.apelidos or "").split(",") if a]
        return d


def _sem_engolidas(achadas):
    """Descarta a menção que só existe DENTRO de outra maior.

    Dizer "Claude Code" numa aula produzia TRÊS cartões: Claude Code, Claude
    (contido no nome) e Visual Studio Code (pelo apelido automático "code").
    Três aprovações para uma única ferramenta citada é pior que nenhuma
    sugestão — vira ruído, e ruído no meio de uma gravação é o que o Modo Aula
    existe para evitar. Quem foi citado é a expressão mais longa; as outras são
    pedaços dela.
    """
    resultado = []
    for chave, f in achadas:
        if any(outra != chave and chave in outra for outra, _ in achadas):
            continue
        resultado.append(f)
    return resultado


class Catalogo:
    def __init__(self, db_path: Path, semear: bool = True):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        with closing(self._con()) as con:
            con.executescript(SCHEMA)
            con.commit()
        if semear and self.total() == 0:
            self.semear()

    def _con(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    # ------------------------------------------------------------ escrita
    def upsert(self, **campos) -> None:
        campos.setdefault("icone", ICONES.get(campos.get("categoria", "App"), "📦"))
        campos.setdefault("criado_em", time.time())
        colunas = ", ".join(campos)
        marcas = ", ".join("?" for _ in campos)
        # Preserva a curadoria do usuário: uma redescoberta não pode reativar
        # o que ele desligou nem sobrescrever apelidos que ele criou.
        atualiza = ", ".join(
            f"{c}=excluded.{c}" for c in campos
            if c not in ("nome", "status", "apelidos", "confirmacao", "criado_em")
        )
        with closing(self._con()) as con:
            con.execute(
                f"INSERT INTO ferramentas ({colunas}) VALUES ({marcas}) "
                f"ON CONFLICT(nome) DO UPDATE SET {atualiza}"
                if atualiza else
                f"INSERT OR IGNORE INTO ferramentas ({colunas}) VALUES ({marcas})",
                tuple(campos.values()),
            )
            con.commit()

    def semear(self) -> int:
        for item in SEMENTE:
            self.upsert(origem="semente", **item)
        return len(SEMENTE)

    def definir(self, nome: str, **campos) -> bool:
        if not campos:
            return False
        sets = ", ".join(f"{c}=?" for c in campos)
        with closing(self._con()) as con:
            cur = con.execute(f"UPDATE ferramentas SET {sets} WHERE nome=?",
                              (*campos.values(), nome))
            con.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------ leitura
    def total(self, so_ativos: bool = False) -> int:
        sql = "SELECT COUNT(*) FROM ferramentas"
        if so_ativos:
            sql += " WHERE status='ativo'"
        with closing(self._con()) as con:
            return int(con.execute(sql).fetchone()[0])

    def listar(self, categoria: Optional[str] = None,
               so_ativos: bool = True) -> List[Ferramenta]:
        sql = "SELECT * FROM ferramentas"
        cond, args = [], []
        if so_ativos:
            cond.append("status='ativo'")
        if categoria:
            cond.append("categoria=?")
            args.append(categoria)
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY categoria, nome"
        with closing(self._con()) as con:
            return [self._para_obj(r) for r in con.execute(sql, args)]

    def categorias(self) -> Dict[str, int]:
        with closing(self._con()) as con:
            return {r["categoria"]: r["n"] for r in con.execute(
                "SELECT categoria, COUNT(*) n FROM ferramentas "
                "WHERE status='ativo' GROUP BY categoria ORDER BY n DESC")}

    def resolver(self, termo: str) -> Optional[Ferramenta]:
        """Casa um nome falado com uma ferramenta ativa.

        Mesma escada do resolvedor de apps: exato, contido, aproximado. O
        aproximado existe porque o STT erra nomes — "olhama" precisa virar
        Ollama, senão o comando falha por causa de uma vogal.
        """
        alvo = _normalizar(termo)
        if not alvo:
            return None
        itens = self.listar(so_ativos=True)

        indice: Dict[str, Ferramenta] = {}
        for f in itens:
            indice[_normalizar(f.nome)] = f
            for ap in (f.apelidos or "").split(","):
                if _apelido_util(_normalizar(ap)):
                    indice.setdefault(_normalizar(ap), f)

        if alvo in indice:
            return indice[alvo]
        # CONTIDO, PREFERINDO A CHAVE MAIS LONGA.
        #
        # Antes vencia a primeira da ordem de inserção, e isso escolhia errado
        # de um jeito difícil de perceber: o Visual Studio Code ganha o apelido
        # automático "code", que está contido em "claude code" — então falar
        # "Claude Code" numa aula abria o VS Code. A chave mais longa é a que
        # explica mais do que a pessoa disse, e é sempre a aposta melhor.
        #
        # E POR PALAVRA INTEIRA. Por pedaço de palavra, o apelido "obs" (do OBS
        # Studio) estava contido em "obsidian": "abre o Obsidian" abria o OBS,
        # e na aula o Obsidian nunca virava sugestão (visto a 01/10).
        com_espacos = f" {alvo} "
        dentro = [(chave, f) for chave, f in indice.items()
                  if chave and f" {chave} " in com_espacos]
        if dentro:
            return max(dentro, key=lambda par: len(par[0]))[1]
        # O CONTRÁRIO — o que se disse é PARTE de um nome — prefere o nome
        # MAIS CURTO: é o que menos acrescenta ao que a pessoa disse. Com o
        # mais longo, "google" abria o "Google Cloud SDK Shell". E uma
        # palavra genérica sozinha ("app", "studio") não escolhe ninguém.
        if alvo not in APELIDOS_GENERICOS:
            contem = [(chave, f) for chave, f in indice.items()
                      if chave and com_espacos in f" {chave} "]
            if contem:
                return min(contem, key=lambda par: len(par[0]))[1]
        perto = difflib.get_close_matches(alvo, list(indice), n=1, cutoff=0.78)
        return indice[perto[0]] if perto else None

    def mencoes(self, texto: str) -> List[Ferramenta]:
        """Todas as ferramentas citadas num texto — base do Modo Aula.

        Casa por PALAVRA INTEIRA, senão "IA" acharia "Ollama" e "grok" acharia
        "grokking". Custo zero de LLM: é só varrer o dicionário.
        """
        alvo = f" {_normalizar(texto)} "
        achadas, vistos = [], set()
        for f in self.listar(so_ativos=True):
            if f.nome in vistos:
                continue
            chaves = [f.nome] + [a for a in (f.apelidos or "").split(",")
                                 if _apelido_util(_normalizar(a))]
            for chave in chaves:
                c = _normalizar(chave)
                if len(c) >= 3 and f" {c} " in alvo:
                    achadas.append((c, f))
                    vistos.add(f.nome)
                    break
        return _sem_engolidas(achadas)

    def _para_obj(self, r: sqlite3.Row) -> Ferramenta:
        return Ferramenta(
            nome=r["nome"], icone=r["icone"], categoria=r["categoria"],
            descricao=r["descricao"], url=r["url"], executavel=r["executavel"],
            forma=r["forma"], precisa_login=bool(r["precisa_login"]),
            tem_api=bool(r["tem_api"]), status=r["status"],
            confirmacao=bool(r["confirmacao"]), apelidos=r["apelidos"],
            origem=r["origem"],
        )

    # ------------------------------------------------------- descoberta
    def descobrir_apps(self) -> int:
        """Varre o Menu Iniciar e cadastra o que estiver instalado.

        NÃO toca no que veio da semente. A primeira versão sobrescrevia: o
        Ollama, que tinha descrição "Modelos de linguagem locais" e categoria
        "IA Local", virou "programa instalado" / "App" assim que o atalho dele
        apareceu no Menu Iniciar. Descoberta automática enriquece o catálogo,
        não rebaixa a ficha que uma pessoa escreveu.
        """
        curadas = {
            _normalizar(f.nome) for f in self.listar(so_ativos=False)
            if f.origem == "semente"
        }
        novos = 0
        if _PLATAFORMA.startswith("linux"):
            return self._descobrir_desktop(curadas)
        for lnk in _atalhos_do_menu_iniciar():
            nome = lnk.stem.strip()
            if not nome or IGNORAR_ATALHO.search(nome):
                continue
            if _normalizar(nome) in curadas:
                # Já existe com ficha curada: só completa o executável, que a
                # semente não tinha como saber.
                self.definir(nome, executavel=str(lnk))
                continue
            self.upsert(
                nome=nome,
                categoria=_categorizar(nome),
                descricao="programa instalado",
                executavel=str(lnk),
                forma="app",
                origem="menu_iniciar",
                apelidos=_apelidos_de(nome),
            )
            novos += 1
        # Apps da Loja (MSIX): não têm .lnk no Menu Iniciar. Visto a 23/10:
        # "abre o Spotify" respondia "não está na lista de permitidos" — o
        # Spotify do Tiago é o da Microsoft Store. O Windows abre-as por
        # shell:AppsFolder\<AppID>, como um clique no Menu Iniciar.
        conhecidos = {_normalizar(f.nome) for f in self.listar(so_ativos=False)
                      if f.executavel or f.origem != "semente"}
        for nome, app_id in _apps_da_loja():
            if IGNORAR_ATALHO.search(nome):
                continue
            alvo = "shell:AppsFolder\\" + app_id
            chave = _normalizar(nome)
            if chave in curadas:
                if chave not in conhecidos:
                    self.definir(nome, executavel=alvo)
                continue
            if chave in conhecidos:
                continue
            self.upsert(
                nome=nome,
                categoria=_categorizar(nome),
                descricao="app da Microsoft Store",
                executavel=alvo,
                forma="app",
                origem="loja",
                apelidos=_apelidos_de(nome),
            )
            novos += 1
        return novos


    def _descobrir_desktop(self, curadas) -> int:
        """Linux: os .desktop são o Menu Iniciar. Uma ficha cujo executável
        é do Windows (veio no catálogo copiado do PC antigo) passa a apontar
        para o .desktop com o mesmo nome; as fichas curadas só ganham o
        executável."""
        from adapters import apps_linux

        novos = 0
        for app in apps_linux.apps_instaladas():
            nome = app.nome.strip()
            if not nome or IGNORAR_ATALHO.search(nome):
                continue
            alvo = "desktop:" + app.id
            if _normalizar(nome) in curadas:
                self.definir(nome, executavel=alvo)
                continue
            ja = self.resolver(nome)
            if ja is not None and _normalizar(ja.nome) == _normalizar(nome):
                if ja.executavel != alvo:
                    self.definir(ja.nome, executavel=alvo)
                continue
            self.upsert(nome=nome, categoria=_categorizar(nome),
                        descricao=app.nome_generico or "programa instalado",
                        executavel=alvo, forma="app", origem="desktop",
                        apelidos=_apelidos_de(nome))
            novos += 1
        return novos


def _apps_da_loja(timeout: float = 20.0) -> List[tuple]:
    """(nome, AppID) das apps empacotadas (AppID com "!"), via Get-StartApps.

    Sem consola a piscar (CREATE_NO_WINDOW) e com prazo: um PowerShell lento
    não pode atrasar o arranque do JARVIS para sempre."""
    if sys.platform != "win32":
        return []
    import json
    import subprocess

    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
            capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        dados = json.loads((r.stdout or b"[]").decode("utf-8", "replace") or "[]")
    except Exception:
        return []
    if isinstance(dados, dict):
        dados = [dados]
    return [(str(d.get("Name") or "").strip(), str(d.get("AppID") or ""))
            for d in dados if isinstance(d, dict) and "!" in str(d.get("AppID") or "")
            and str(d.get("Name") or "").strip()]


def _atalhos_do_menu_iniciar() -> List[Path]:
    pastas = [
        Path(os.environ.get("ProgramData", "")) / "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
    ]
    achados: List[Path] = []
    for pasta in pastas:
        if pasta.exists():
            achados.extend(pasta.rglob("*.lnk"))
    return achados


def _categorizar(nome: str) -> str:
    n = nome.lower()
    if any(k in n for k in ("chrome", "firefox", "edge", "brave", "opera")):
        return "Navegador"
    if any(k in n for k in ("code", "cursor", "pycharm", "sublime", "notepad", "obsidian")):
        return "Editor"
    if any(k in n for k in ("discord", "whatsapp", "telegram", "teams", "slack", "zoom")):
        return "Comunicação"
    if any(k in n for k in ("spotify", "vlc", "obs", "audacity", "premiere")):
        return "Mídia"
    if any(k in n for k in ("ollama", "lm studio", "comfyui")):
        return "IA Local"
    return "App"


# Palavras que viram apelido automático (a primeira ou a última do nome) mas
# não identificam programa nenhum. "NVIDIA App" ganhava o apelido "app" — e
# "abre o whats app" abria a NVIDIA App. Filtradas também na LEITURA, porque
# os apelidos já gravados no catálogo foram gerados antes desta lista.
APELIDOS_GENERICOS = {
    "app", "apps", "studio", "player", "launcher", "center", "manager",
    "tools", "tool", "setup", "desktop", "web", "online", "pro", "the",
    "for", "and", "microsoft", "windows", "google", "help", "uninstall",
    "install", "documentation", "website", "readme", "faq",
}


def _apelido_util(apelido: str) -> bool:
    return bool(apelido) and apelido not in APELIDOS_GENERICOS


def _apelidos_de(nome: str) -> str:
    """Apelidos plausíveis: sem sufixo de versão e sem o nome da fabricante."""
    base = re.sub(r"\s*(?:\d+(?:\.\d+)*|x64|x86|64-?bit|32-?bit)\s*$", "", nome).strip()
    apelidos = {base.lower()}
    partes = base.split()
    if len(partes) > 1:
        apelidos.add(partes[-1].lower())   # "Google Chrome" -> "chrome"
        apelidos.add(partes[0].lower())
    apelidos.discard(nome.lower())
    return ",".join(sorted(a for a in apelidos
                           if len(a) >= 3 and _apelido_util(a)))
