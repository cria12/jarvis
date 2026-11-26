"""Apps no Linux: ficheiros .desktop e equivalentes dos programas do Windows.

POR QUE ISTO EXISTE (25/11/2026)
O catálogo (data/catalogo.db) veio do PC Windows: "Bloco de notas" aponta
para shell:AppsFolder\\Microsoft.WindowsNotepad…, o VS Code para um .lnk em
C:\\Users\\User… No Linux nada disso abre — "abrir Bloco de Notas" respondia
"não encontrei o programa 'shell:AppsFolder…'".

Aqui:
  * `apps_instaladas()`  lê os .desktop (o "Menu Iniciar" do Linux);
  * `equivalente(nome)`  traduz um programa do Windows para o que há nesta
                         máquina (Bloco de notas -> editor de texto, …);
  * `comando_linux()`    decide o que lançar, nunca por shell.

O editor de texto NUNCA é o vim/gvim, mesmo havendo: "digite hello world"
num vim em modo normal executa h, e, l, l, o… como comandos.
"""
from __future__ import annotations

import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence

PASTAS_DESKTOP = (
    Path.home() / ".local/share/applications",
    Path("/usr/local/share/applications"),
    Path("/usr/share/applications"),
)


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


# nome falado / programa do Windows -> ids .desktop por preferência
EQUIVALENTES: Dict[str, Sequence[str]] = {
    "editor": ("org.xfce.mousepad", "mousepad", "org.gnome.TextEditor",
               "org.gnome.gedit", "gedit", "org.kde.kate", "kate", "xed", "pluma",
               "code"),
    "calculadora": ("org.gnome.Calculator", "gnome-calculator", "galculator",
                    "org.kde.kcalc", "qalculate-gtk", "mate-calc"),
    "ficheiros": ("thunar", "org.gnome.Nautilus", "nautilus", "org.kde.dolphin",
                  "pcmanfm", "nemo", "caja"),
    "terminal": ("xfce4-terminal", "org.gnome.Terminal", "gnome-terminal",
                 "org.kde.konsole", "konsole", "xterm"),
    "tarefas": ("xfce4-taskmanager", "org.gnome.SystemMonitor",
                "gnome-system-monitor", "org.kde.plasma-systemmonitor"),
    "definicoes": ("xfce-settings-manager", "org.gnome.Settings", "gnome-control-center",
                   "systemsettings"),
    "imagem": ("org.xfce.ristretto", "ristretto", "org.gnome.eog", "eog", "gimp",
               "org.kde.gwenview"),
    "pintura": ("org.kde.kolourpaint", "kolourpaint", "pinta", "gimp"),
    "navegador": ("google-chrome", "com.google.Chrome", "chromium", "firefox",
                  "xfce4-web-browser"),
    "captura": ("xfce4-screenshooter", "org.gnome.Screenshot", "flameshot"),
    "vscode": ("code",),
}

# Palavras que levam a cada grupo (sem acento, minúsculas).
_SINONIMOS = (
    ("editor", r"bloco de notas|notepad|editor de texto|editor|text editor|mousepad|gedit"),
    ("calculadora", r"calculadora|calc|calculator"),
    ("ficheiros", r"explorador|explorer|gestor de ficheiros|gerenciador de arquivos"
                  r"|arquivos|ficheiros|pastas|file explorer|files|thunar"),
    ("terminal", r"terminal|prompt de comando|linha de comando|cmd|powershell|consola|console"),
    ("tarefas", r"gerenciador de tarefas|gestor de tarefas|task manager|taskmgr|monitor do sistema"),
    ("definicoes", r"configuracoes|definicoes|settings|ms settings|painel de controlo|painel de controle"),
    ("pintura", r"paint|mspaint|pintura"),
    ("imagem", r"visualizador de imagens|fotos|photos|imagens"),
    ("captura", r"captura de ecra|captura de tela|print screen|screenshot|ferramenta de recorte|snipping"),
    ("vscode", r"vs code|vscode|visual studio code|code"),
    ("navegador", r"navegador|browser|google chrome|chrome"),
)
_EXE = {"notepad": "editor", "calc": "calculadora", "explorer": "ficheiros",
        "cmd": "terminal", "powershell": "terminal", "wt": "terminal",
        "taskmgr": "tarefas", "mspaint": "pintura", "snippingtool": "captura",
        "code": "vscode", "chrome": "navegador", "msedge": "navegador"}


@dataclass(frozen=True)
class AppDesktop:
    id: str            # "org.xfce.mousepad" (o nome do .desktop sem extensão)
    nome: str          # Name[pt] ou Name
    nome_generico: str
    exec_: str
    caminho: Path


def _ler_desktop(caminho: Path) -> Optional[AppDesktop]:
    try:
        texto = caminho.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    campos: Dict[str, str] = {}
    secao = ""
    for linha in texto.splitlines():
        linha = linha.strip()
        if linha.startswith("["):
            secao = linha
            continue
        if secao != "[Desktop Entry]" or "=" not in linha:
            continue
        k, v = linha.split("=", 1)
        campos.setdefault(k.strip(), v.strip())
    if campos.get("Type", "Application") != "Application":
        return None
    if campos.get("NoDisplay", "").lower() == "true" or campos.get("Hidden", "").lower() == "true":
        return None
    exec_ = campos.get("Exec", "")
    if not exec_:
        return None
    binario = exec_.split()[0].strip('"')
    if campos.get("TryExec") and not shutil.which(campos["TryExec"]):
        return None
    if not (os.path.isabs(binario) and os.path.exists(binario)) and not shutil.which(binario):
        return None
    nome = (campos.get("Name[pt_PT]") or campos.get("Name[pt_BR]") or campos.get("Name[pt]")
            or campos.get("Name", caminho.stem))
    generico = (campos.get("GenericName[pt_PT]") or campos.get("GenericName[pt_BR]")
                or campos.get("GenericName[pt]") or campos.get("GenericName", ""))
    return AppDesktop(caminho.stem, nome, generico, exec_, caminho)


def apps_instaladas(pastas: Sequence[Path] = PASTAS_DESKTOP) -> List[AppDesktop]:
    """As apps visíveis no menu, uma por id (a pasta do utilizador ganha)."""
    vistas: Dict[str, AppDesktop] = {}
    for pasta in pastas:
        try:
            ficheiros = sorted(pasta.glob("*.desktop"))
        except OSError:
            continue
        for f in ficheiros:
            if f.stem in vistas:
                continue
            app = _ler_desktop(f)
            if app is not None:
                vistas[app.id] = app
    return list(vistas.values())


def _existe(app_id: str, instaladas: Sequence[AppDesktop]) -> bool:
    return any(a.id == app_id for a in instaladas)


def grupo_de(nome: str) -> Optional[str]:
    """"Bloco de notas" -> "editor"; "notepad.exe" -> "editor"; None = sem par."""
    bruto = str(nome or "").strip()
    base = re.split(r"[\\/]", bruto)[-1]
    base = re.sub(r"\.(exe|lnk)$", "", base, flags=re.I)
    m = re.search(r"Microsoft\.Windows(\w+?)_", bruto)
    if m:
        base = m.group(1)                       # shell:AppsFolder\Microsoft.WindowsNotepad_…
    n = _norm(base)
    if n in _EXE:
        return _EXE[n]
    for grupo, padrao in _SINONIMOS:
        if re.fullmatch(r"(?:o |a |os |as )?(?:" + padrao + r")", n):
            return grupo
    return None


def equivalente(nome: str, instaladas: Optional[Sequence[AppDesktop]] = None) -> Optional[str]:
    """O id .desktop instalado que faz o papel deste programa, ou None."""
    grupo = grupo_de(nome)
    if grupo is None:
        return None
    instaladas = apps_instaladas() if instaladas is None else instaladas
    for app_id in EQUIVALENTES[grupo]:
        if _existe(app_id, instaladas):
            return app_id
    return None


def por_nome(nome: str, instaladas: Optional[Sequence[AppDesktop]] = None) -> Optional[str]:
    """Um .desktop pelo nome falado ("visual studio code", "thunar")."""
    alvo = _norm(nome)
    if not alvo:
        return None
    instaladas = apps_instaladas() if instaladas is None else instaladas
    for a in instaladas:
        if alvo in (_norm(a.nome), _norm(a.id), _norm(a.id.split(".")[-1])):
            return a.id
    return None


def e_alvo_windows(comando: str) -> bool:
    c = str(comando or "").strip().lower()
    return (c.startswith("shell:") or c.startswith("ms-") or c.endswith((".exe", ".lnk"))
            or bool(re.match(r"^[a-z]:\\", c)))


def comando_linux(chave: str, comando: str,
                  instaladas: Optional[Sequence[AppDesktop]] = None) -> Optional[List[str]]:
    """O argv a lançar para (nome, alvo do catálogo), ou None se não há
    nada nesta máquina que o faça. Nunca uma linha de shell."""
    comando = str(comando or "").strip()
    if comando.startswith("desktop:"):
        return ["gtk-launch", comando[len("desktop:"):]]
    if comando and not e_alvo_windows(comando):
        exe = comando.split()[0]
        if shutil.which(exe):
            return [exe]
    instaladas = apps_instaladas() if instaladas is None else instaladas
    for candidato in (comando, chave):
        app_id = equivalente(candidato, instaladas) if candidato else None
        if app_id:
            return ["gtk-launch", app_id]
    app_id = por_nome(chave, instaladas)
    if app_id:
        return ["gtk-launch", app_id]
    return None
