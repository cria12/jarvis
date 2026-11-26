# -*- coding: utf-8 -*-
"""As "pequenas coisas" do Windows: volume, teclas multimédia, tema, bloquear.

ZERO DEPENDÊNCIA NOVA. Tudo com ctypes sobre a user32/ole32 e o `winreg` da
biblioteca padrão — pelo mesmo motivo de adapters/janelas.py e teclado.py: o
Smart App Control desta máquina bloqueia binários nativos novos (pycaw,
comtypes e winsdk são exatamente essa categoria).

O VOLUME VAI PELA API DE ÁUDIO, NÃO POR TECLAS
"Volume a 30%" com teclas seria chutar: cada VK_VOLUME_UP sobe 2 pontos, mas
não se sabe de onde se parte (e o Windows mostra o OSD a cada tecla). O
IAudioEndpointVolume do Core Audio responde "está em 47" e aceita "põe em
30" — exato. É COM, mas COM é só uma tabela de funções: chamar pelo índice da
vtable com ctypes dispensa o comtypes. As teclas ficam de plano B, para o caso
de o COM falhar (serviço de áudio parado, nenhum dispositivo de saída).

ESTE MÓDULO NÃO DECIDE NADA. Quem decide se a janela em foco é um navegador,
se o painel do JARVIS está à frente ou se o pedido passa no portão de
segurança é core/controlo_pc.py. Aqui só se executa — e cada efeito real
passa por uma função `_aplicar_*`/`_enviar_teclas` de módulo, que o
tests/conftest.py troca por um "proibido": nenhum teste mexe no volume, no
registo ou no teclado de quem os corre.
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from typing import List, Optional, Tuple

EH_WINDOWS = sys.platform == "win32"
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0) if EH_WINDOWS else 0

# ------------------------------------------------------------ teclas virtuais
VK_SHIFT, VK_CONTROL, VK_MENU = 0x10, 0x11, 0x12
VK_PRIOR, VK_NEXT, VK_END, VK_HOME = 0x21, 0x22, 0x23, 0x24
VK_LEFT = 0x25
VK_0, VK_T, VK_W = 0x30, 0x54, 0x57
# Ctrl + "+" do TECLADO NUMÉRICO, e não o VK_OEM_PLUS: a tecla "+" principal
# muda de lugar (e de código) entre o layout PT e o US, e o numérico é igual
# em todos. Chrome, Edge e Firefox aceitam os dois para o zoom.
VK_ADD, VK_SUBTRACT = 0x6B, 0x6D
VK_F5 = 0x74
VK_VOLUME_MUTE, VK_VOLUME_DOWN, VK_VOLUME_UP = 0xAD, 0xAE, 0xAF
VK_MEDIA_NEXT, VK_MEDIA_PREV, VK_MEDIA_STOP, VK_MEDIA_PLAY_PAUSE = 0xB0, 0xB1, 0xB2, 0xB3

# Teclas "estendidas": sem a bandeira, o Page Down sintético pode chegar como
# o 3 do teclado numérico (com o Num Lock desligado) e as multimédia podem
# ser ignoradas por quem lê o scancode.
_ESTENDIDAS = {VK_PRIOR, VK_NEXT, VK_END, VK_HOME, VK_LEFT, VK_VOLUME_MUTE,
               VK_VOLUME_DOWN, VK_VOLUME_UP, VK_MEDIA_NEXT, VK_MEDIA_PREV,
               VK_MEDIA_STOP, VK_MEDIA_PLAY_PAUSE}
_MODIFICADORES = {VK_SHIFT, VK_CONTROL, VK_MENU}
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002

# Cada VK_VOLUME_UP/DOWN mexe 2 pontos no Windows 10/11.
PONTOS_POR_TECLA = 2

if EH_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
else:  # pragma: no cover - o projeto é Windows; isto é só para importar
    _user32 = None


# --------------------------------------------------------------- teclado
def _eventos(vks) -> list:
    """Modificadores descem primeiro e sobem por último, na ordem inversa —
    como um dedo faria. Ctrl solto antes do T vira só um T na janela."""
    from adapters.teclado import INPUT_KEYBOARD, _INPUT, _INPUTUNION, _KEYBDINPUT

    def ev(vk: int, solta: bool):
        bandeiras = (KEYEVENTF_EXTENDEDKEY if vk in _ESTENDIDAS else 0) | \
                    (KEYEVENTF_KEYUP if solta else 0)
        scan = _user32.MapVirtualKeyW(vk, 0) if _user32 is not None else 0
        return _INPUT(type=INPUT_KEYBOARD,
                      u=_INPUTUNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=bandeiras,
                                                   time=0, dwExtraInfo=0)))

    vks = list(vks)
    mods = [v for v in vks if v in _MODIFICADORES]
    resto = [v for v in vks if v not in _MODIFICADORES]
    seq = [ev(v, False) for v in mods]
    for v in resto:
        seq += [ev(v, False), ev(v, True)]
    seq += [ev(v, True) for v in reversed(mods)]
    return seq


def _enviar_teclas(vks) -> None:
    """O ÚNICO ponto que tecla de verdade (o conftest proíbe-o nos testes)."""
    if not EH_WINDOWS:
        from adapters import x11

        x11.teclar_vks(list(vks))
        return
    from adapters.teclado import _INPUT

    eventos = _eventos(vks)
    vetor = (_INPUT * len(eventos))(*eventos)
    enviados = _user32.SendInput(len(eventos), vetor, ctypes.sizeof(_INPUT))
    if enviados != len(eventos):
        codigo = ctypes.get_last_error()
        raise OSError(f"o Windows aceitou {enviados} de {len(eventos)} teclas "
                      f"(erro {codigo})" + (": a janela em foco roda como "
                                            "administrador?" if codigo == 5 else ""))


# --------------------------------------------------------------- áudio (COM)
class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


def _guid(texto: str) -> _GUID:
    # bytes_le já é o layout de memória do GUID do Windows (os três primeiros
    # campos em little-endian).
    return _GUID.from_buffer_copy(uuid.UUID(texto).bytes_le)


CLSID_MMDeviceEnumerator = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_IMMDeviceEnumerator = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_IAudioEndpointVolume = "5CDF2C82-841E-4546-9722-0CF74078229A"
CLSCTX_ALL = 23
E_RENDER, E_CONSOLE = 0, 0
RPC_E_CHANGED_MODE = -2147417850      # 0x80010106: a thread já tem outro modelo

# Índices na vtable (contando os 3 do IUnknown). Errar um índice chama OUTRA
# função com os argumentos desta — por isso ficam nomeados, um a um.
_RELEASE = 2
_GET_DEFAULT_AUDIO_ENDPOINT = 4       # IMMDeviceEnumerator
_ACTIVATE = 3                         # IMMDevice
_SET_MASTER_SCALAR = 7                # IAudioEndpointVolume
_GET_MASTER_SCALAR = 9
_SET_MUTE = 14
_GET_MUTE = 15


def _metodo(ptr: ctypes.c_void_p, indice: int, *argtypes):
    """A função `indice` da vtable do objeto COM `ptr`, já com o `this`.

    restype HRESULT: o ctypes levanta OSError sozinho quando a chamada
    falha, em vez de devolver um número negativo que ninguém confere.
    """
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototipo = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)
    fn = prototipo(vtbl[indice])
    return lambda *a: fn(ptr, *a)


def _soltar(ptr: ctypes.c_void_p) -> None:
    if ptr:
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[_RELEASE])(ptr)


def _com_volume(acao):
    """Abre o IAudioEndpointVolume da saída padrão, chama `acao(vol)` e
    fecha tudo. Cada pedido abre e fecha: o turno de voz corre numa thread
    qualquer, e um objeto COM guardado entre threads é pedir problema."""
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    # c_long e não HRESULT: aqui o "erro" RPC_E_CHANGED_MODE é resposta
    # válida (a thread já tem COM noutro modelo) e não pode virar exceção.
    ole32.CoInitializeEx.restype = ctypes.c_long
    hr = ole32.CoInitializeEx(None, 0x0)       # COINIT_MULTITHREADED
    iniciou = hr in (0, 1)
    if hr not in (0, 1, RPC_E_CHANGED_MODE):
        raise OSError(f"CoInitializeEx falhou ({hr:#x})")
    enum = ctypes.c_void_p()
    disp = ctypes.c_void_p()
    vol = ctypes.c_void_p()
    try:
        clsid, iid_enum = _guid(CLSID_MMDeviceEnumerator), _guid(IID_IMMDeviceEnumerator)
        ole32.CoCreateInstance.argtypes = (ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.c_void_p, ctypes.c_void_p)
        ole32.CoCreateInstance.restype = ctypes.HRESULT
        ole32.CoCreateInstance(ctypes.byref(clsid), None, CLSCTX_ALL,
                               ctypes.byref(iid_enum), ctypes.byref(enum))
        _metodo(enum, _GET_DEFAULT_AUDIO_ENDPOINT, ctypes.c_int, ctypes.c_int,
                ctypes.c_void_p)(E_RENDER, E_CONSOLE, ctypes.byref(disp))
        iid_vol = _guid(IID_IAudioEndpointVolume)
        _metodo(disp, _ACTIVATE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                ctypes.c_void_p)(ctypes.byref(iid_vol), CLSCTX_ALL, None, ctypes.byref(vol))
        return acao(vol)
    finally:
        for p in (vol, disp, enum):
            try:
                _soltar(p)
            except Exception:
                pass
        if iniciou:
            ole32.CoUninitialize()


# ------------------------------------------------- Linux: PipeWire (wpctl)
# A 25/11 esta máquina não tem pactl/amixer de pé: o PipeWire responde pelo
# wpctl. Volume em fração (0.40 = 40%), "[MUTED]" quando mudo.
_SINK = "@DEFAULT_AUDIO_SINK@"


def _wpctl(*args: str) -> str:
    r = subprocess.run(["wpctl", *args], capture_output=True, text=True, timeout=3)
    if r.returncode != 0:
        raise OSError(r.stderr.strip() or f"wpctl {' '.join(args)} falhou")
    return r.stdout


def _ler_volume_linux() -> Tuple[int, bool]:
    import re

    saida = _wpctl("get-volume", _SINK)
    m = re.search(r"Volume:\s*([\d.]+)", saida)
    if not m:
        raise OSError(f"resposta inesperada do wpctl: {saida!r}")
    return int(round(float(m.group(1)) * 100)), "MUTED" in saida


def _ler_volume_com() -> Tuple[int, bool]:
    if not EH_WINDOWS:
        return _ler_volume_linux()
    return _ler_volume_com_windows()


def _ler_volume_com_windows() -> Tuple[int, bool]:
    def ler(vol):
        nivel = ctypes.c_float()
        mudo = wintypes.BOOL()
        _metodo(vol, _GET_MASTER_SCALAR, ctypes.c_void_p)(ctypes.byref(nivel))
        _metodo(vol, _GET_MUTE, ctypes.c_void_p)(ctypes.byref(mudo))
        return int(round(nivel.value * 100)), bool(mudo.value)

    return _com_volume(ler)


def _aplicar_volume(nivel: int) -> None:
    if not EH_WINDOWS:
        _wpctl("set-volume", _SINK, f"{max(0, min(100, int(nivel)))}%")
        return
    """Põe o volume em `nivel` (0-100). Proibido nos testes (conftest)."""
    escalar = max(0, min(100, int(nivel))) / 100.0

    def definir(vol):
        _metodo(vol, _SET_MASTER_SCALAR, ctypes.c_float, ctypes.c_void_p)(
            ctypes.c_float(escalar), None)

    _com_volume(definir)


def _aplicar_mudo(mudo: bool) -> None:
    if not EH_WINDOWS:
        _wpctl("set-mute", _SINK, "1" if mudo else "0")
        return
    """Liga/desliga o mudo da saída padrão. Proibido nos testes (conftest)."""
    def definir(vol):
        _metodo(vol, _SET_MUTE, wintypes.BOOL, ctypes.c_void_p)(bool(mudo), None)

    _com_volume(definir)


# --------------------------------------------------------------- tema
CHAVE_TEMA = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
WM_SETTINGCHANGE, HWND_BROADCAST, SMTO_ABORTIFHUNG = 0x001A, 0xFFFF, 0x0002


# ------------------------------------------------- Linux: tema do Xfce
def _xfconf(*args: str) -> str:
    r = subprocess.run(["xfconf-query", "-c", "xsettings", *args],
                       capture_output=True, text=True, timeout=3)
    if r.returncode != 0:
        raise OSError(r.stderr.strip() or "xfconf-query falhou")
    return r.stdout.strip()


def _temas_instalados() -> List[str]:
    from pathlib import Path

    nomes = set()
    for base in (Path.home() / ".themes", Path.home() / ".local/share/themes",
                 Path("/usr/share/themes")):
        try:
            nomes.update(p.name for p in base.iterdir() if (p / "gtk-3.0").is_dir())
        except OSError:
            pass
    return sorted(nomes)


def tema_par(atual: str, claro: bool, instalados: List[str]) -> Optional[str]:
    """O tema irmão de `atual` na outra cor: "WhiteSur-Dark-solid" ->
    "WhiteSur-Light-solid"; "Adwaita-dark" -> "Adwaita". None = sem par."""
    import re

    if claro:
        trocas = [(r"(?i)-dark", "-Light"), (r"(?i)-dark", "-light"), (r"(?i)-dark", ""),
                  (r"(?i)dark", "Light"), (r"(?i)dark", "light")]
    else:
        trocas = [(r"(?i)-light", "-Dark"), (r"(?i)-light", "-dark"),
                  (r"(?i)light", "Dark"), (r"(?i)light", "dark"), (r"$", "-dark"),
                  (r"$", "-Dark")]
    for de, para in trocas:
        candidato = re.sub(de, para, atual, count=1)
        if candidato != atual and candidato in instalados:
            return candidato
    return None


def _ler_tema_claro() -> Optional[bool]:
    if not EH_WINDOWS:
        try:
            return "dark" not in _xfconf("-p", "/Net/ThemeName").lower()
        except Exception:
            return None
    return _ler_tema_claro_windows()


def _ler_tema_claro_windows() -> Optional[bool]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CHAVE_TEMA) as chave:
            valor, _ = winreg.QueryValueEx(chave, "AppsUseLightTheme")
        return bool(valor)
    except OSError:
        return None


def _escrever_registo(claro: bool) -> None:
    if not EH_WINDOWS:
        atual = _xfconf("-p", "/Net/ThemeName")
        par = tema_par(atual, claro, _temas_instalados())
        if par is None and (("dark" in atual.lower()) != (not claro)):
            raise RuntimeError(f"não encontrei a versão {'clara' if claro else 'escura'} "
                               f"do tema {atual}")
        if par:
            _xfconf("-p", "/Net/ThemeName", "-s", par)
        # Apps GTK4/libadwaita leem a preferência de cor, não o nome do tema.
        try:
            subprocess.run(["gsettings", "set", "org.gnome.desktop.interface",
                            "color-scheme", "default" if claro else "prefer-dark"],
                           capture_output=True, timeout=3)
        except Exception:
            pass
        return
    """Grava as DUAS chaves: só a das apps deixaria a barra de tarefas e o
    menu Iniciar no tema antigo. Proibido nos testes (conftest)."""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CHAVE_TEMA, 0,
                        winreg.KEY_SET_VALUE) as chave:
        for nome in ("AppsUseLightTheme", "SystemUsesLightTheme"):
            winreg.SetValueEx(chave, nome, 0, winreg.REG_DWORD, 1 if claro else 0)


def _difundir_mudanca_de_tema() -> None:
    if not EH_WINDOWS:
        return          # o xsettingsd/xfsettingsd já avisa as apps sozinho
    """Sem este aviso o registo muda e nada na tela muda: o Explorador e as
    apps só releem o tema ao receber "ImmersiveColorSet". SendMessageTimeout
    com ABORTIFHUNG: uma janela pendurada não pode pendurar o JARVIS."""
    resultado = ctypes.c_size_t()
    _user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0,
                                ctypes.c_wchar_p("ImmersiveColorSet"),
                                SMTO_ABORTIFHUNG, 3000, ctypes.byref(resultado))


# --------------------------------------------------------------- outros
def _bloquear_estacao() -> bool:
    """Proibido nos testes (conftest)."""
    if not EH_WINDOWS:
        import shutil

        for cmd in (["xflock4"], ["loginctl", "lock-session"]):
            if shutil.which(cmd[0]):
                return subprocess.run(cmd, capture_output=True, timeout=10).returncode == 0
        return False
    return bool(_user32.LockWorkStation())


def _abrir_explorador(caminho: str) -> None:
    """`explorer /select,"C:\\...\\x.pdf"`: abre a pasta com o ficheiro já
    selecionado. Como TEXTO e não como lista: o Explorador interpreta a
    própria linha de comando à sua maneira, e é esta a forma documentada.
    O caminho vem de uma busca já validada (raízes permitidas, existe) e um
    caminho do Windows não pode conter aspas. Proibido nos testes."""
    if not EH_WINDOWS:
        import os

        alvo = caminho if os.path.isdir(caminho) else os.path.dirname(caminho)
        abrir_no_sistema(alvo)
        return
    subprocess.Popen(f'explorer /select,"{caminho}"', creationflags=0)


def _abrir_uri(uri: str) -> None:
    """Protocolos de apps da Store ("microsoft.windows.camera:"): o
    os.startfile entrega-os ao Windows como um duplo clique. Proibido nos
    testes (conftest)."""
    abrir_no_sistema(uri)


def abrir_no_sistema(alvo: str) -> None:
    """O "duplo clique" do sistema: os.startfile no Windows, xdg-open no
    Linux (ficheiro, pasta, URL ou esquema como spotify:). Não espera."""
    import os

    if EH_WINDOWS:
        os.startfile(alvo)  # type: ignore[attr-defined]
        return
    subprocess.Popen(["xdg-open", str(alvo)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


# --------------------------------------------------------------- estado
def _gpu_nvidia(timeout: float = 3.0) -> Optional[dict]:
    """Uso da GPU pelo nvidia-smi, se existir. Sem ele (ou sem placa NVIDIA)
    a GPU simplesmente fica de fora da frase — não é erro."""
    import shutil

    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=timeout, creationflags=SEM_JANELA)
        uso, usada, total, temp = [x.strip() for x in proc.stdout.splitlines()[0].split(",")]
        return {"uso": float(uso), "mem_usada_mb": float(usada),
                "mem_total_mb": float(total), "temperatura": float(temp)}
    except Exception:
        return None


def _estado_do_pc() -> dict:
    import os

    import psutil

    mem = psutil.virtual_memory()
    unidade = (os.environ.get("SystemDrive", "C:") + "\\") if EH_WINDOWS else "/"
    disco = psutil.disk_usage(unidade)
    estado = {
        # interval curto: sem ele o primeiro cpu_percent devolve 0.0 (mede
        # desde a chamada anterior, que não houve).
        "cpu": psutil.cpu_percent(interval=0.3),
        "ram": mem.percent, "ram_total_gb": mem.total / 2**30,
        "disco_unidade": unidade.rstrip("\\"), "disco_livre_gb": disco.free / 2**30,
        "disco_pct": disco.percent,
        "gpu": _gpu_nvidia(), "bateria": None,
    }
    try:
        bat = psutil.sensors_battery()
    except Exception:
        bat = None
    if bat is not None:
        estado["bateria"] = {"pct": bat.percent, "na_tomada": bool(bat.power_plugged)}
    return estado


# --------------------------------------------------------------- janelas
@dataclass
class JanelaFoco:
    titulo: str = ""
    classe: str = ""
    processo: str = ""


def _texto_janela(hwnd) -> str:
    n = _user32.GetWindowTextLengthW(hwnd)
    if not n:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _processo_de(hwnd) -> str:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        import psutil

        return psutil.Process(pid.value).name()
    except Exception:
        return ""


class Sistema:
    """Os efeitos reais, num objeto só — para o core receber um dublê."""

    # ------------------------------------------------------- teclas
    def teclar(self, *vks: int) -> None:
        """Uma combinação (Ctrl+T) ou uma tecla. Levanta se não deu."""
        from adapters import teclado

        if teclado.pc_bloqueado():
            raise RuntimeError("o PC está bloqueado, e com o ecrã bloqueado o "
                               "Windows recusa teclas")
        _enviar_teclas(vks)

    def repetir(self, vk: int, vezes: int) -> None:
        for _ in range(max(0, int(vezes))):
            self.teclar(vk)

    # ------------------------------------------------------- volume
    def volume(self) -> Optional[Tuple[int, bool]]:
        """(nível 0-100, mudo), ou None se a API de áudio não respondeu."""
        try:
            return _ler_volume_com()
        except Exception:
            return None

    def definir_volume(self, nivel: int) -> bool:
        try:
            _aplicar_volume(nivel)
            return True
        except Exception:
            return False

    def definir_mudo(self, mudo: bool) -> bool:
        try:
            _aplicar_mudo(mudo)
            return True
        except Exception:
            return False

    # ------------------------------------------------------- tema
    def tema_claro(self) -> Optional[bool]:
        return _ler_tema_claro()

    def definir_tema(self, claro: bool) -> None:
        _escrever_registo(claro)
        try:
            _difundir_mudanca_de_tema()
        except Exception:
            pass           # o registo já mudou; no pior caso aplica-se no próximo login

    # ------------------------------------------------------- janelas
    def janela_em_foco(self) -> JanelaFoco:
        if not EH_WINDOWS:
            from adapters import x11

            titulo, classe, pid = x11.janela_ativa()
            return JanelaFoco(titulo=titulo, classe=classe,
                              processo=x11.nome_do_processo(pid))
        if _user32 is None:
            return JanelaFoco()
        try:
            hwnd = _user32.GetForegroundWindow()
            if not hwnd:
                return JanelaFoco()
            classe = ctypes.create_unicode_buffer(256)
            _user32.GetClassNameW(hwnd, classe, 256)
            return JanelaFoco(titulo=_texto_janela(hwnd), classe=classe.value,
                              processo=_processo_de(hwnd))
        except Exception:
            return JanelaFoco()

    def titulos_de_janelas(self) -> List[Tuple[str, str]]:
        """(processo, título) de TODAS as janelas de topo, visíveis ou não.

        Invisíveis também: o Spotify fechado para a bandeja continua a tocar,
        com a janela escondida — e o título dela continua a dizer a música.
        """
        if not EH_WINDOWS:
            return _titulos_x11()
        if _user32 is None:
            return []
        achadas: List[Tuple[str, str]] = []
        CB = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def visita(hwnd, _lparam):
            titulo = _texto_janela(hwnd).strip()
            if titulo:
                achadas.append((_processo_de(hwnd), titulo))
            return True

        try:
            _user32.EnumWindows(CB(visita), 0)
        except Exception:
            return []
        return achadas

    # ------------------------------------------------------- outros
    def bloquear(self) -> bool:
        return _bloquear_estacao()

    def mostrar_no_explorador(self, caminho: str) -> None:
        _abrir_explorador(caminho)

    def abrir_uri(self, uri: str) -> None:
        _abrir_uri(uri)

    def estado(self) -> dict:
        return _estado_do_pc()


def _titulos_x11() -> List[Tuple[str, str]]:
    """(processo, título) das janelas geridas pelo gestor de janelas (X11)."""
    import re

    from adapters import x11

    lista = x11._xprop("-root", "_NET_CLIENT_LIST").get("_NET_CLIENT_LIST", "")
    achadas: List[Tuple[str, str]] = []
    for wid in re.findall(r"0x[0-9a-f]+", lista):
        props = x11._xprop("-id", wid, "_NET_WM_NAME", "_NET_WM_PID")
        titulo = props.get("_NET_WM_NAME", "")
        if not titulo.startswith('"'):
            continue
        try:
            pid = int(props.get("_NET_WM_PID", "0").split()[0])
        except ValueError:
            pid = 0
        achadas.append((x11.nome_do_processo(pid), titulo.strip('"')))
    return achadas
