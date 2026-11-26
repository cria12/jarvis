"""Gerenciador de janelas: organiza o que está aberto dentro do monitor.

Zero dependência nova — `ctypes` sobre a user32, que já existe no Windows.
Verificado nesta máquina: mover, redimensionar e maximizar funcionam, e a área
útil (1920x1032) já vem descontada da barra de tarefas.

O DESAFIO REAL AQUI NÃO É MOVER, É ESCOLHER O QUE MOVER.
A primeira enumeração devolveu "NVIDIA GeForce Overlay", "Experiência de
Entrada do Windows" e "Cua.AgentCursorOverlay" junto com o Chrome. Arrastar
um overlay de sistema para o canto da tela seria pior que não fazer nada. Por
isso a filtragem abaixo é mais longa que o código de movimentação: descarta
janelas-ferramenta, janelas ocultas pelo compositor (UWP em segundo plano) e
as classes da própria área de trabalho.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

EH_WINDOWS = sys.platform == "win32"

if EH_WINDOWS:
    _user32 = ctypes.windll.user32
    _dwm = ctypes.windll.dwmapi
    try:
        _user32.SetProcessDPIAware()
    except Exception:
        pass
else:  # pragma: no cover - o projeto é Windows-only, isto é só para importar
    _user32 = None
    _dwm = None

SPI_GETWORKAREA = 0x0030
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
DWMWA_CLOAKED = 14
SWP_NOZORDER = 0x0004
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9
VK_F24, KEYEVENTF_KEYUP = 0x87, 0x0002

# Classes da casca do Windows. Nunca são "janelas do usuário".
CLASSES_IGNORADAS = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "ApplicationFrameWindow_Hidden",
    "MultitaskingViewFrame", "ForegroundStaging", "XamlExplorerHostIslandWindow",
}
# Títulos que denunciam overlay/HUD em vez de janela de aplicativo.
TITULOS_IGNORADOS = (
    "nvidia geforce overlay", "experiência de entrada do windows",
    "experiencia de entrada do windows", "agentcursoroverlay",
    "program manager", "configurações de exibição",
)

TAMANHO_MINIMO = (260, 180)


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


@dataclass
class Janela:
    hwnd: int
    titulo: str
    processo: str
    x: int
    y: int
    largura: int
    altura: int
    minimizada: bool = False

    def para_json(self) -> dict:
        return {"hwnd": self.hwnd, "titulo": self.titulo, "processo": self.processo,
                "x": self.x, "y": self.y, "largura": self.largura,
                "altura": self.altura, "minimizada": self.minimizada}


@dataclass
class Arranjo:
    """Um layout aplicado, guardado para permitir desfazer."""
    layout: str
    anterior: Dict[int, Tuple[int, int, int, int]] = field(default_factory=dict)
    afetadas: List[str] = field(default_factory=list)


def area_util() -> Tuple[int, int, int, int]:
    """(x, y, largura, altura) da área utilizável — sem a barra de tarefas."""
    if not EH_WINDOWS:
        return (0, 0, 1920, 1080)
    r = _RECT()
    _user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0)
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def _oculta_pelo_compositor(hwnd: int) -> bool:
    """UWP em segundo plano continua "visível" para a API antiga, mas está
    escondida pelo compositor. Sem esta checagem, apps da Store fechados
    apareceriam na lista para arrastar."""
    valor = ctypes.c_int(0)
    try:
        _dwm.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_CLOAKED,
                                   ctypes.byref(valor), ctypes.sizeof(valor))
    except Exception:
        return False
    return valor.value != 0


def _nome_processo(hwnd: int) -> str:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    try:
        import psutil

        return psutil.Process(pid.value).name()
    except Exception:
        return ""


def listar(incluir_minimizadas: bool = False) -> List[Janela]:
    """Janelas de aplicativo do usuário, já filtradas."""
    if not EH_WINDOWS:
        return []
    achadas: List[Janela] = []

    CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def visita(hwnd, _lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        n = _user32.GetWindowTextLengthW(hwnd)
        if not n:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        titulo = buf.value.strip()
        if not titulo or titulo.lower() in TITULOS_IGNORADOS:
            return True

        classe = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, classe, 256)
        if classe.value in CLASSES_IGNORADAS:
            return True

        estilo = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if estilo & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE):
            return True
        if _oculta_pelo_compositor(hwnd):
            return True

        r = _RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        larg, alt = r.right - r.left, r.bottom - r.top
        minimizada = bool(_user32.IsIconic(hwnd))
        if minimizada and not incluir_minimizadas:
            return True
        if not minimizada and (larg < TAMANHO_MINIMO[0] or alt < TAMANHO_MINIMO[1]):
            return True

        achadas.append(Janela(
            hwnd=int(hwnd), titulo=titulo, processo=_nome_processo(hwnd),
            x=r.left, y=r.top, largura=larg, altura=alt, minimizada=minimizada))
        return True

    _user32.EnumWindows(CB(visita), 0)
    return achadas


def mover(hwnd: int, x: int, y: int, largura: int, altura: int) -> bool:
    """Posiciona uma janela, restaurando-a antes se preciso.

    RESTAURAR NÃO É DETALHE: numa janela MAXIMIZADA o SetWindowPos é aceito
    (retorna True) mas não muda nada na tela — o Windows mantém o estado
    maximizado por cima. Verificado ao vivo: o arranjo "lado a lado" moveu só
    a janela que não estava maximizada e as outras duas ficaram como estavam,
    parecendo que o comando falhou pela metade.
    """
    if not EH_WINDOWS:
        return False
    if _user32.IsIconic(hwnd) or _user32.IsZoomed(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(_user32.SetWindowPos(hwnd, 0, x, y, largura, altura, SWP_NOZORDER))


def maximizar(hwnd: int) -> bool:
    return bool(_user32.ShowWindow(hwnd, SW_MAXIMIZE)) if EH_WINDOWS else False


def minimizar(hwnd: int) -> bool:
    return bool(_user32.ShowWindow(hwnd, SW_MINIMIZE)) if EH_WINDOWS else False


def focar(hwnd: int) -> bool:
    if not EH_WINDOWS:
        return False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(_user32.SetForegroundWindow(hwnd))


def trazer_para_frente(hwnd: int) -> bool:
    """Põe a janela À FRENTE mesmo quando o pedido vem de um processo de fundo.

    O Windows só deixa mudar o foco a quem tem a entrada do utilizador; o
    JARVIS (servidor, sem janela) nunca a tem, e o SetForegroundWindow sozinho
    só faz piscar a barra de tarefas. Ligar a nossa thread à da janela em
    foco (AttachThreadInput) empresta-nos essa permissão. Sem tecla sintética:
    o truque do Alt abria o menu da janela que perdia o foco.
    """
    if not EH_WINDOWS:
        return False
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    atual = _user32.GetForegroundWindow()
    if atual == hwnd:
        return True
    # Uma tecla sintética faz de NÓS quem recebeu a última entrada — a
    # condição que o Windows exige para mudar o foco. F24 porque nenhum
    # programa a usa; o Alt (usado no WhatsApp) abria o menu da janela.
    _user32.keybd_event(VK_F24, 0, 0, 0)
    _user32.keybd_event(VK_F24, 0, KEYEVENTF_KEYUP, 0)
    eu = ctypes.windll.kernel32.GetCurrentThreadId()
    dela = _user32.GetWindowThreadProcessId(atual, None) if atual else 0
    ligado = bool(dela and dela != eu and _user32.AttachThreadInput(eu, dela, True))
    try:
        _user32.BringWindowToTop(hwnd)
        _user32.SetForegroundWindow(hwnd)
    finally:
        if ligado:
            _user32.AttachThreadInput(eu, dela, False)
    return _user32.GetForegroundWindow() == hwnd


def focar_quando_abrir(antes: set, nome: str, prazo_s: float = 8.0,
                       intervalo_s: float = 0.2,
                       listar_fn: Optional[Callable[[], List[Janela]]] = None,
                       focar_fn: Optional[Callable[[int], bool]] = None) -> Optional[int]:
    """Espera a janela do programa que acabou de abrir e põe-na à frente.

    O caso: "abre o bloco de notas" respondia "abri", mas o Bloco de notas
    nascia ATRÁS do Chrome — e o ditado que se seguia ia parar ao Chrome.
    Primeiro procura uma janela NOVA (não estava em `antes`); se o programa já
    estava aberto e só reaproveitou a janela (o Bloco de notas do Windows 11
    abre um separador), cai para a janela cujo título tem o nome pedido.
    """
    listar_fn = listar_fn or (lambda: listar(incluir_minimizadas=True))
    focar_fn = focar_fn or trazer_para_frente
    nome = (nome or "").strip().lower()
    fim = time.monotonic() + prazo_s
    meio = time.monotonic() + prazo_s / 2
    escolhida, firmes = None, 0
    while time.monotonic() < fim:
        if escolhida is None:
            janelas = listar_fn()
            novas = [j for j in janelas if j.hwnd not in antes]
            if not novas and nome and time.monotonic() >= meio:
                novas = [j for j in janelas if nome in j.titulo.lower()]
            if novas:
                escolhida = novas[0].hwnd
        if escolhida is not None:
            # FOCAR UMA VEZ NÃO CHEGA. Visto ao vivo: a janela do Bloco de
            # notas foi focada ainda a nascer, e o próprio arranque dela
            # devolveu a frente à Calculadora. Só conta quando fica à frente
            # duas verificações seguidas.
            firmes = firmes + 1 if focar_fn(escolhida) else 0
            if firmes >= 2:
                return escolhida
        time.sleep(intervalo_s)
    return escolhida


# ------------------------------------------------------------------ layouts
def _fatias(layout: str, n: int, area: Tuple[int, int, int, int]) -> List[Tuple[int, int, int, int]]:
    x, y, L, A = area
    if n <= 0:
        return []
    if layout == "foco" or n == 1:
        return [(x, y, L, A)]
    if layout == "lado_a_lado" or n == 2:
        m = L // 2
        return [(x, y, m, A), (x + m, y, L - m, A)]
    if layout == "tres_colunas" or (layout == "auto" and n == 3):
        t = L // 3
        return [(x, y, t, A), (x + t, y, t, A), (x + 2 * t, y, L - 2 * t, A)]
    if layout == "principal_lateral":
        # 2/3 para a janela em foco, o resto empilhado na coluna da direita.
        principal = (L * 2) // 3
        alt = A // max(1, n - 1)
        fatias = [(x, y, principal, A)]
        for i in range(n - 1):
            fatias.append((x + principal, y + i * alt, L - principal,
                           A - i * alt if i == n - 2 else alt))
        return fatias
    # grade: o padrão para 4 ou mais
    colunas = 2 if n <= 4 else 3
    linhas = (n + colunas - 1) // colunas
    lc, la = L // colunas, A // linhas
    return [(x + (i % colunas) * lc, y + (i // colunas) * la, lc, la) for i in range(n)]


class GerenciadorJanelas:
    """Aplica layouts e sabe desfazer o último.

    Desfazer não é luxo: um arranjo automático que erra durante uma aula ao
    vivo precisa ser revertido em um clique, não na mão janela por janela.
    """

    def __init__(self) -> None:
        self._ultimo: Optional[Arranjo] = None

    def organizar(self, layout: str = "auto",
                  filtro: Optional[Callable[[Janela], bool]] = None,
                  limite: int = 6) -> dict:
        janelas = [j for j in listar() if (filtro is None or filtro(j))][:limite]
        if not janelas:
            return {"ok": False, "texto": "não há janelas abertas para organizar"}

        area = area_util()
        fatias = _fatias(layout, len(janelas), area)
        anterior = {j.hwnd: (j.x, j.y, j.largura, j.altura) for j in janelas}

        if layout == "foco":
            maximizar(janelas[0].hwnd)
            for j in janelas[1:]:
                minimizar(j.hwnd)
        else:
            for j, (x, y, L, A) in zip(janelas, fatias):
                mover(j.hwnd, x, y, L, A)

        self._ultimo = Arranjo(layout=layout, anterior=anterior,
                               afetadas=[j.titulo for j in janelas])
        return {
            "ok": True,
            "layout": layout,
            "janelas": [j.titulo for j in janelas],
            "texto": f"Organizei {len(janelas)} janelas.",
        }

    def focar_em(self, termo: str) -> dict:
        """Deixa uma janela grande e minimiza o resto."""
        alvo = (termo or "").lower().strip()
        janelas = listar()
        escolhida = next(
            (j for j in janelas
             if alvo in j.titulo.lower() or alvo in (j.processo or "").lower()),
            None,
        )
        if escolhida is None:
            return {"ok": False,
                    "texto": f"não achei nenhuma janela chamada {termo}"}
        anterior = {j.hwnd: (j.x, j.y, j.largura, j.altura) for j in janelas}
        maximizar(escolhida.hwnd)
        focar(escolhida.hwnd)
        for j in janelas:
            if j.hwnd != escolhida.hwnd:
                minimizar(j.hwnd)
        self._ultimo = Arranjo(layout="foco", anterior=anterior,
                               afetadas=[escolhida.titulo])
        return {"ok": True, "texto": f"Foco em {escolhida.titulo}.",
                "janelas": [escolhida.titulo]}

    def desfazer(self) -> dict:
        if self._ultimo is None:
            return {"ok": False, "texto": "não há arranjo para desfazer"}
        n = 0
        for hwnd, (x, y, L, A) in self._ultimo.anterior.items():
            if mover(hwnd, x, y, L, A):
                n += 1
        layout = self._ultimo.layout
        self._ultimo = None
        return {"ok": True, "texto": f"Desfiz o arranjo '{layout}'.", "restauradas": n}

    def estado(self) -> dict:
        x, y, L, A = area_util()
        return {
            "area_util": {"x": x, "y": y, "largura": L, "altura": A},
            "janelas": [j.para_json() for j in listar()],
            "pode_desfazer": self._ultimo is not None,
        }
