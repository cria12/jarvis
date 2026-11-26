# -*- coding: utf-8 -*-
"""O que está a tocar em QUALQUER leitor do Windows — e os botões dele.

O Windows junta numa só lista tudo o que toca e se deixa comandar: Spotify,
o YouTube no Chrome/Edge/Firefox, o Reprodutor Multimédia, o VLC recente...
É a "sessão multimédia" (Global System Media Transport Controls) que aparece
no quadro do volume do Windows 11. Ler daqui é melhor do que adivinhar pelo
título das janelas (core/controlo_pc.py::interpretar_tocando, que fica de
recuo): diz o artista mesmo no browser, sabe se está EM PAUSA (o título do
YouTube não muda quando se pausa), dá a posição e a duração (o progresso da
pílula) e a capa. E os botões vão à sessão certa, em vez de uma tecla
multimédia que vai a quem o Windows achar.

PORQUE O PACOTE `winrt` E NÃO O POWERSHELL
  Medido a 23/10 nesta máquina: o PowerShell 5.1 a ler a sessão leva ~560 ms
  por chamada (arrancar o .NET e carregar o WinRT de cada vez). O pacote
  `winrt-Windows.Media.Control` lê em ~40 ms dentro do processo, depois de
  um import de ~0,3 s feito uma vez. A pílula pergunta a cada segundo: com o
  PowerShell seria um processo novo a cada poucos segundos, o dia inteiro.
  Os pacotes são pequenos (~600 KB ao todo) e o import passou o Smart App
  Control (o que bloqueou as DLLs do pyarrow) — testado logo a seguir a
  instalar, como manda essa lição. O PowerShell fica de RECUO: se um dia o
  winrt faltar (um .venv antigo) ou for bloqueado, a leitura continua, mais
  lenta, com cache mais longa e sem capa. Não vai para o
  requirements-servidor.txt: na VPS não há leitor nenhum.

UMA THREAD SÓ PARA O WinRT
  As chamadas assíncronas do WinRT são esperadas com `.get()`, que bloqueia.
  Numa thread STA (a do Tk; e o comtypes inicializa COM como STA na thread
  que o importa) esperar assim pode encravar. Por isso tudo o que toca no
  WinRT corre numa thread daemon própria, em MTA, com prazo: uma sessão
  encravada atrasa uma leitura, não congela a pílula nem o turno de voz.

CACHE
  Uma leitura serve 1 s (4 s pelo PowerShell). A pílula pergunta a cada
  segundo e o "o que está a tocar?" pode vir no mesmo instante — sem cache,
  seriam duas idas ao Windows para a mesma resposta. Mandar um comando
  invalida-a: a leitura seguinte já mostra a faixa nova.

TESTES
  Os pontos que tocam no Windows real são as funções `_ler_winrt`,
  `_capa_winrt`, `_controlar_winrt`, `_ler_powershell` e
  `_controlar_powershell`; o tests/conftest.py troca-as por "nada a tocar".
  A lógica (escolher a sessão, ler os campos, a cache) recebe dublês.
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

EH_WINDOWS = sys.platform == "win32"
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0) if EH_WINDOWS else 0

CACHE_WINRT_S = 1.0
CACHE_POWERSHELL_S = 4.0
PRAZO_WINRT_S = 2.0
PRAZO_POWERSHELL_S = 5.0
MAX_CAPA_BYTES = 2 * 1024 * 1024

# GlobalSystemMediaTransportControlsSessionPlaybackStatus, pelo número: assim
# a lógica pura não precisa de importar o winrt (nem os testes).
_ESTADOS = {0: "parado", 1: "parado", 2: "a_mudar", 3: "parado", 4: "a_tocar", 5: "pausa"}
A_TOCAR = 4

ACOES = ("tocar", "pausar", "alternar", "seguinte", "anterior")


@dataclass(frozen=True)
class EstadoMedia:
    """Um instante da sessão multimédia. `posicao_s` é a posição NO MOMENTO
    DA LEITURA (já corrigida — ver `_posicao_agora`)."""
    titulo: str
    artista: str = ""
    album: str = ""
    estado: str = "parado"            # a_tocar | pausa | parado | a_mudar
    posicao_s: Optional[float] = None
    duracao_s: Optional[float] = None
    app_id: str = ""                  # o AppUserModelID cru ("Spotify.exe", "Chrome"...)
    app: str = ""                     # o nome para dizer ("Spotify", "Chrome"...)
    miniatura: Optional[bytes] = None  # a capa (JPEG/PNG), quando pedida

    @property
    def a_tocar(self) -> bool:
        return self.estado == "a_tocar"

    @property
    def pausado(self) -> bool:
        return self.estado in ("pausa", "parado")

    @property
    def chave(self) -> tuple:
        """O que identifica a faixa: pausar e retomar não a muda."""
        return (self.app_id, self.artista, self.titulo)


# ------------------------------------------------------------ peças puras
# O AppUserModelID diz quem toca, mas em código: "SpotifyAB.SpotifyMusic_…!
# Spotify" (o da Loja), "Microsoft.ZuneMusic_…" (o Reprodutor Multimédia), e
# o Firefox regista-se com um hash do caminho de instalação. As apps
# instaladas a partir do Chrome ("Chrome._crx_<id>") dizem-se pelo id: visto
# a 23/10, o YouTube instalado como app aparece assim.
_NOMES_APP = (
    ("agimnkijcamfeangaknmldooml", "YouTube"), ("cinhimbnkkaeohfgghhklpknlkffjgod", "YouTube Music"),
    ("spotify", "Spotify"), ("zunemusic", "Reprodutor Multimédia"),
    ("zunevideo", "Filmes e TV"), ("msedge", "Edge"), ("chrome", "Chrome"),
    ("firefox", "Firefox"), ("308046b0af4a39cb", "Firefox"), ("brave", "Brave"),
    ("opera", "Opera"), ("vivaldi", "Vivaldi"), ("vlc", "VLC"),
    ("foobar2000", "foobar2000"), ("itunes", "iTunes"), ("applemusic", "Apple Music"),
    ("deezer", "Deezer"), ("tidal", "TIDAL"), ("youtube", "YouTube"),
)


def nome_da_app(app_id: str) -> str:
    """Nome curto e falável a partir do AppUserModelID."""
    bruto = (app_id or "").strip()
    baixo = bruto.lower()
    for pista, nome in _NOMES_APP:
        if pista in baixo:
            return nome
    if not bruto:
        return ""
    # "Editora.Leitor_hash!App": o nome está ANTES do "!" (depois vem quase
    # sempre um "App" genérico) e antes do "_hash" da Loja.
    nome = bruto.split("!")[0]
    if nome.lower().endswith(".exe"):
        nome = nome[:-4]
    nome = nome.split("_")[0].split(".")[-1] or nome
    return nome[:1].upper() + nome[1:]


def _segundos(valor) -> Optional[float]:
    """timedelta (pywinrt), número de segundos (PowerShell) ou None."""
    if valor is None:
        return None
    if isinstance(valor, timedelta):
        return valor.total_seconds()
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def _epoca(valor) -> Optional[float]:
    """Instante em segundos desde 1970. O WinRT dá datetime (UTC, às vezes
    sem fuso); o PowerShell dá milissegundos. Uma data "vazia" do WinRT é o
    ano 1601 — não é um instante, é a ausência dele."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        if valor.year < 2000:
            return None
        if valor.tzinfo is None:
            valor = valor.replace(tzinfo=timezone.utc)
        return valor.timestamp()
    try:
        ms = float(valor)
    except (TypeError, ValueError):
        return None
    return ms / 1000.0 if ms > 946684800000 else None      # depois de 2000


def _posicao_agora(posicao: Optional[float], duracao: Optional[float],
                   atualizado: Optional[float], a_tocar: bool,
                   agora: float) -> Optional[float]:
    """A posição que a sessão dá é a do instante `atualizado`, não a de agora.
    O Spotify só a atualiza quando algo muda (play, salto, faixa nova): a meio
    de uma música, a posição "crua" diria 0:00 durante minutos. A tocar,
    soma-se o tempo que passou desde então (com teto na duração)."""
    if posicao is None:
        return None
    if a_tocar and atualizado is not None:
        posicao += max(0.0, agora - atualizado)
    if duracao:
        posicao = min(posicao, duracao)
    return max(0.0, posicao)


def montar_estado(app_id: str, titulo: str, artista: str = "", album: str = "",
                  estado_num: int = 0, posicao=None, inicio=None, fim=None,
                  atualizado=None, agora: Optional[float] = None) -> Optional[EstadoMedia]:
    """Os campos crus (do winrt ou do JSON do PowerShell) → EstadoMedia.
    Sem título não há nada para mostrar nem dizer: None."""
    titulo = (titulo or "").strip()
    if not titulo:
        return None
    estado = _ESTADOS.get(int(estado_num or 0), "parado")
    ini = _segundos(inicio) or 0.0
    fim_s = _segundos(fim)
    duracao = (fim_s - ini) if fim_s and fim_s > ini else None
    pos = _segundos(posicao)
    if pos is not None:
        pos -= ini
    agora = time.time() if agora is None else agora
    pos = _posicao_agora(pos, duracao, _epoca(atualizado), estado == "a_tocar", agora)
    return EstadoMedia(titulo=titulo, artista=(artista or "").strip(),
                       album=(album or "").strip(), estado=estado,
                       posicao_s=pos, duracao_s=duracao, app_id=app_id or "",
                       app=nome_da_app(app_id))


def estado_de_json(texto: str, agora: Optional[float] = None) -> Optional[EstadoMedia]:
    """A saída do guião PowerShell → EstadoMedia (ou None)."""
    try:
        d = json.loads((texto or "").strip() or "null")
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    return montar_estado(d.get("app", ""), d.get("titulo", ""), d.get("artista", ""),
                         d.get("album", ""), d.get("estado", 0), d.get("posicao"),
                         d.get("inicio"), d.get("fim"), d.get("atualizado"), agora)


def _estado_num(sessao) -> int:
    try:
        return int(sessao.get_playback_info().playback_status)
    except Exception:
        return 0


def escolher_sessao(sessoes: Iterable, atual=None):
    """Qual das sessões é "a música"? A que está A TOCAR ganha — o Windows
    chama "atual" à última que mexeu, e essa pode ser o Spotify em pausa
    enquanto o YouTube toca. Se a atual toca, é ela. Nenhuma a tocar: a
    atual (para "continua a música" retomar a certa), ou a primeira."""
    sessoes = [s for s in (sessoes or []) if s is not None]
    if atual is not None and _estado_num(atual) == A_TOCAR:
        return atual
    for s in sessoes:
        if _estado_num(s) == A_TOCAR:
            return s
    if atual is not None:
        return atual
    return sessoes[0] if sessoes else None


def estado_da_sessao(sessao, agora: Optional[float] = None) -> Optional[EstadoMedia]:
    """Uma sessão winrt (ou um dublê com a mesma forma) → EstadoMedia."""
    if sessao is None:
        return None
    props = sessao.try_get_media_properties_async().get()
    if props is None:
        return None
    tl = sessao.get_timeline_properties()
    return montar_estado(
        getattr(sessao, "source_app_user_model_id", "") or "",
        getattr(props, "title", "") or "", getattr(props, "artist", "") or "",
        getattr(props, "album_title", "") or "", _estado_num(sessao),
        getattr(tl, "position", None), getattr(tl, "start_time", None),
        getattr(tl, "end_time", None), getattr(tl, "last_updated_time", None), agora)


def comandar_sessao(sessao, acao: str) -> bool:
    """O botão certo da sessão. Pausar e tocar são EXPLÍCITOS (não o
    interruptor): "pausa" com a música já parada não a põe a tocar."""
    if sessao is None or acao not in ACOES:
        return False
    metodo = {"tocar": "try_play_async", "pausar": "try_pause_async",
              "alternar": "try_toggle_play_pause_async",
              "seguinte": "try_skip_next_async",
              "anterior": "try_skip_previous_async"}[acao]
    return bool(getattr(sessao, metodo)().get())


def ler_capa(props) -> Optional[bytes]:
    """Os bytes da miniatura (JPEG ou PNG), ou None. Com teto: uma "capa" de
    20 MB é um engano de alguma app, não uma imagem para a pílula."""
    ref = getattr(props, "thumbnail", None)
    if ref is None:
        return None
    from winrt.windows.storage.streams import Buffer, InputStreamOptions

    fluxo = ref.open_read_async().get()
    tamanho = int(getattr(fluxo, "size", 0) or 0)
    if not 0 < tamanho <= MAX_CAPA_BYTES:
        return None
    lido = fluxo.read_async(Buffer(tamanho), tamanho, InputStreamOptions.READ_AHEAD).get()
    dados = bytes(lido)
    return dados or None


# ------------------------------------------------------------ a thread do WinRT
class _Trabalhador:
    """Uma thread daemon, em MTA, que corre os pedidos ao WinRT um de cada
    vez. Daemon e não ThreadPoolExecutor: o executor junta as threads à
    saída do Python, e uma chamada encravada seguraria o fecho do processo."""

    ENCRAVADO_S = 6.0

    def __init__(self):
        self._fila: list = []
        self._tem = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._ocupado_desde: Optional[float] = None

    def correr(self, fn: Callable, prazo: float):
        with self._tem:
            # Um pedido encravado há muito: não se empilham mais atrás dele
            # (a pílula pergunta a cada segundo; a fila cresceria sem fim).
            if (self._ocupado_desde is not None
                    and time.monotonic() - self._ocupado_desde > self.ENCRAVADO_S):
                raise TimeoutError("o WinRT não responde")
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._laco, name="media-winrt",
                                                daemon=True)
                self._thread.start()
            caixa = {"feito": threading.Event()}
            self._fila.append((fn, caixa))
            self._tem.notify()
        if not caixa["feito"].wait(prazo):
            raise TimeoutError("o WinRT demorou demais")
        if "erro" in caixa:
            raise caixa["erro"]
        return caixa.get("valor")

    def _laco(self) -> None:
        try:
            import ctypes

            ctypes.windll.ole32.CoInitializeEx(None, 0)        # COINIT_MULTITHREADED
        except Exception:
            pass
        while True:
            with self._tem:
                while not self._fila:
                    self._tem.wait()
                fn, caixa = self._fila.pop(0)
                self._ocupado_desde = time.monotonic()
            try:
                caixa["valor"] = fn()
            except BaseException as exc:          # noqa: BLE001 — vai para quem pediu
                caixa["erro"] = exc
            finally:
                with self._tem:
                    self._ocupado_desde = None
                caixa["feito"].set()


_TRABALHADOR = _Trabalhador()
_gestor = None


def _winrt_disponivel() -> bool:
    """O pacote está instalado E carrega (o Smart App Control pode recusar
    a DLL — WinError 4551 — mesmo com o pacote lá)."""
    if not EH_WINDOWS:
        return False
    try:
        import winrt.windows.media.control  # noqa: F401
        return True
    except Exception:
        return False


def _gestor_winrt():
    """O gestor das sessões pede-se uma vez e serve para sempre."""
    global _gestor
    if _gestor is None:
        from winrt.windows.media.control import \
            GlobalSystemMediaTransportControlsSessionManager as Gestor

        _gestor = Gestor.request_async().get()
    return _gestor


def _sessao_winrt():
    g = _gestor_winrt()
    try:
        sessoes = list(g.get_sessions())
    except Exception:
        sessoes = []                 # sem o pacote das coleções: só a atual
    return escolher_sessao(sessoes, g.get_current_session())


def _ler_winrt() -> Optional[EstadoMedia]:
    return _TRABALHADOR.correr(lambda: estado_da_sessao(_sessao_winrt()), PRAZO_WINRT_S)


def _capa_winrt(chave: tuple) -> Optional[bytes]:
    def ler():
        s = _sessao_winrt()
        estado = estado_da_sessao(s)
        # A faixa mudou entre a leitura e a capa: não se cola a capa errada.
        if estado is None or estado.chave != chave:
            return None
        return ler_capa(s.try_get_media_properties_async().get())
    return _TRABALHADOR.correr(ler, PRAZO_WINRT_S)


def _controlar_winrt(acao: str) -> bool:
    return bool(_TRABALHADOR.correr(lambda: comandar_sessao(_sessao_winrt(), acao),
                                    PRAZO_WINRT_S))


# ------------------------------------------------------------ recuo: PowerShell
# Windows PowerShell 5.1 (o que vem com o Windows) sabe falar WinRT; o pwsh 7
# não. O AsTask genérico é a forma de esperar uma IAsyncOperation no .NET.
# A saída vai em UTF-8 explícito: redirecionada, a consola usaria a página de
# código OEM e "Canção" chegaria como "Can��o".
_GUIAO_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Esperar($op, [Type]$t) {
  $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op))
  if (-not $task.Wait(3000)) { throw 'tempo' }
  $task.Result }
$G = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$gestor = Esperar ($G::RequestAsync()) $G
$s = $gestor.GetCurrentSession()
if ($null -eq $s -or [int]$s.GetPlaybackInfo().PlaybackStatus -ne 4) {
  $tocando = @($gestor.GetSessions()) | Where-Object { [int]$_.GetPlaybackInfo().PlaybackStatus -eq 4 } | Select-Object -First 1
  if ($null -ne $tocando) { $s = $tocando } }
if ($null -eq $s) { 'null'; exit }
if ($acao -ne 'ler') {
  $op = switch ($acao) {
    'tocar' { $s.TryPlayAsync() } 'pausar' { $s.TryPauseAsync() }
    'alternar' { $s.TryTogglePlayPauseAsync() } 'seguinte' { $s.TrySkipNextAsync() }
    'anterior' { $s.TrySkipPreviousAsync() } }
  if (Esperar $op ([bool])) { 'true' } else { 'false' }
  exit }
$P = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType = WindowsRuntime]
$p = Esperar ($s.TryGetMediaPropertiesAsync()) $P
$t = $s.GetTimelineProperties()
[pscustomobject]@{ app = $s.SourceAppUserModelId; titulo = $p.Title; artista = $p.Artist;
  album = $p.AlbumTitle; estado = [int]$s.GetPlaybackInfo().PlaybackStatus;
  posicao = $t.Position.TotalSeconds; inicio = $t.StartTime.TotalSeconds;
  fim = $t.EndTime.TotalSeconds; atualizado = $t.LastUpdatedTime.ToUnixTimeMilliseconds() } | ConvertTo-Json -Compress
"""


def comando_powershell(acao: str = "ler") -> list:
    """A linha de comando. -EncodedCommand (UTF-16LE em base64): o guião vai
    inteiro, sem aspas nem $ a serem comidos pelo caminho."""
    if acao != "ler" and acao not in ACOES:
        raise ValueError(f"ação multimédia desconhecida: {acao!r}")
    guiao = f"$acao = '{acao}'\n" + _GUIAO_PS
    codificado = base64.b64encode(guiao.encode("utf-16-le")).decode("ascii")
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", codificado]


def _correr_powershell(acao: str, correr=subprocess.run) -> str:
    r = correr(comando_powershell(acao), capture_output=True, timeout=PRAZO_POWERSHELL_S,
               creationflags=SEM_JANELA, stdin=subprocess.DEVNULL)
    return (r.stdout or b"").decode("utf-8", errors="replace").strip()


def _ler_powershell() -> Optional[EstadoMedia]:
    return estado_de_json(_correr_powershell("ler"))


def _controlar_powershell(acao: str) -> bool:
    return _correr_powershell(acao).lower() == "true"


# ------------------------------------------------------------ o leitor
# ------------------------------------------------------------ Linux: MPRIS
# O equivalente Linux da sessão multimédia do Windows: cada leitor (Spotify,
# Chrome/YouTube, VLC, Firefox…) publica-se no D-Bus da sessão como
# org.mpris.MediaPlayer2.<nome>. Lido pelo gdbus (vem com a GLib): sem
# python-dbus nem playerctl, que esta máquina não tem.
_MPRIS = "org.mpris.MediaPlayer2"
_NAVEGADORES_MPRIS = ("chrom", "firefox", "brave", "vivaldi", "opera", "edge")
_ESTADO_MPRIS = {"Playing": A_TOCAR, "Paused": 5, "Stopped": 0}
_METODO_MPRIS = {"tocar": "Play", "pausar": "Pause", "alternar": "PlayPause",
                 "seguinte": "Next", "anterior": "Previous"}


def _gdbus(*args: str, prazo: float = 2.0) -> str:
    r = subprocess.run(["gdbus", "call", "--session", *args],
                       capture_output=True, text=True, timeout=prazo)
    if r.returncode != 0:
        raise OSError(r.stderr.strip() or "gdbus falhou")
    return r.stdout


def _leitores_mpris() -> list:
    import re

    nomes = _gdbus("--dest", "org.freedesktop.DBus", "--object-path",
                   "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.ListNames")
    return re.findall(r"'(" + re.escape(_MPRIS) + r"\.[^']+)'", nomes)


def _texto_gvariant(saida: str, chave: str) -> str:
    """O primeiro texto de 'chave': <'x'>, <"x"> ou <['x', …]>."""
    import re

    m = re.search(re.escape(f"'{chave}'") + r":\s*<\[?\s*(?:'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\")",
                  saida)
    if not m:
        return ""
    bruto = m.group(1) if m.group(1) is not None else m.group(2)
    return bruto.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")


def _numero_gvariant(saida: str, chave: str) -> Optional[int]:
    import re

    m = re.search(re.escape(f"'{chave}'") + r":\s*<(?:u?int64|int32|uint32)?\s*(-?\d+)>", saida)
    return int(m.group(1)) if m else None


def estado_mpris(nome: str, saida: str, agora: Optional[float] = None) -> Optional[EstadoMedia]:
    """O texto do GetAll do org.mpris.MediaPlayer2.Player -> EstadoMedia."""
    status = _texto_gvariant(saida, "PlaybackStatus")
    duracao_us = _numero_gvariant(saida, "mpris:length")
    pos_us = _numero_gvariant(saida, "Position")
    agora = time.time() if agora is None else agora
    return montar_estado(
        nome[len(_MPRIS) + 1:], _texto_gvariant(saida, "xesam:title"),
        artista=_texto_gvariant(saida, "xesam:artist"),
        album=_texto_gvariant(saida, "xesam:album"),
        estado_num=_ESTADO_MPRIS.get(status, 0),
        posicao=None if pos_us is None else pos_us / 1e6,
        inicio=0, fim=None if not duracao_us else duracao_us / 1e6,
        atualizado=None, agora=agora)


def _prioridade_mpris(nome: str, estado: Optional[EstadoMedia]) -> tuple:
    """A música primeiro: um leitor de música (Spotify, VLC) a tocar ganha a
    um navegador a tocar — "pausar" com o Spotify e um vídeo abertos pausa a
    música (teste M2). Depois, o que toca ganha ao que está em pausa."""
    navegador = any(n in nome.lower() for n in _NAVEGADORES_MPRIS)
    a_tocar = bool(estado and estado.a_tocar)
    return (0 if a_tocar else 1, 1 if navegador else 0)


def _ler_todos_mpris() -> list:
    saida = []
    for nome in _leitores_mpris():
        try:
            bruto = _gdbus("--dest", nome, "--object-path", "/org/mpris/MediaPlayer2",
                           "--method", "org.freedesktop.DBus.Properties.GetAll",
                           _MPRIS + ".Player")
        except Exception:
            continue
        saida.append((nome, estado_mpris(nome, bruto), bruto))
    saida.sort(key=lambda t: _prioridade_mpris(t[0], t[1]))
    return saida


def _ler_mpris() -> Optional[EstadoMedia]:
    for _nome, estado, _bruto in _ler_todos_mpris():
        if estado is not None:
            return estado
    return None


def _controlar_mpris(acao: str) -> bool:
    metodo = _METODO_MPRIS.get(acao)
    if metodo is None:
        return False
    leitores = [t for t in _ler_todos_mpris() if t[1] is not None]
    if not leitores:
        return False
    if acao in ("tocar",):
        # Retomar: o que está em pausa, com a música à frente do navegador.
        leitores.sort(key=lambda t: (0 if t[1].pausado else 1,
                                     1 if any(n in t[0].lower() for n in _NAVEGADORES_MPRIS) else 0))
    nome = leitores[0][0]
    _gdbus("--dest", nome, "--object-path", "/org/mpris/MediaPlayer2",
           "--method", f"{_MPRIS}.Player.{metodo}")
    return True


def _capa_mpris(chave: tuple) -> Optional[bytes]:
    from urllib.parse import unquote, urlparse

    for nome, estado, bruto in _ler_todos_mpris():
        if estado is None or estado.chave != chave:
            continue
        url = _texto_gvariant(bruto, "mpris:artUrl")
        if not url:
            return None
        if url.startswith("file://"):
            caminho = unquote(urlparse(url).path)
            try:
                with open(caminho, "rb") as f:
                    dados = f.read(MAX_CAPA_BYTES + 1)
                return dados if len(dados) <= MAX_CAPA_BYTES else None
            except OSError:
                return None
        if url.startswith("https://"):
            import urllib.request

            try:
                with urllib.request.urlopen(url, timeout=3) as r:
                    dados = r.read(MAX_CAPA_BYTES + 1)
                return dados if len(dados) <= MAX_CAPA_BYTES else None
            except Exception:
                return None
    return None


def _mpris_disponivel() -> bool:
    import shutil

    return sys.platform.startswith("linux") and shutil.which("gdbus") is not None


class LeitorMedia:
    """Lê (com cache) e comanda a sessão multimédia. Os motores são
    injetáveis: `ler() -> EstadoMedia|None`, `controlar(acao) -> bool`,
    `capa(chave) -> bytes|None`. Sem eles, escolhe sozinho: winrt, senão
    PowerShell, senão nenhum (fora do Windows)."""

    def __init__(self, ler: Optional[Callable] = None, controlar: Optional[Callable] = None,
                 capa: Optional[Callable] = None, relogio: Callable[[], float] = time.monotonic,
                 cache_s: Optional[float] = None, motor: Optional[str] = None):
        self._relogio = relogio
        self._ler_fn, self._controlar_fn, self._capa_fn = ler, controlar, capa
        self._cache_s = cache_s
        self.motor = motor or ("injetado" if ler is not None else "")
        self._cache: Optional[tuple] = None      # (instante, estado)
        self._capa: tuple = ((), None)            # (chave, bytes)
        self._trava = threading.Lock()
        self.ultimo_erro = ""

    def _resolver(self) -> None:
        """Escolhe o motor à primeira utilização, não no import: o servidor
        importa o controlo do PC no arranque, e o import do winrt (0,3 s)
        só se paga quando alguém pergunta pela música."""
        if self._ler_fn is not None or self.motor == "nenhum":
            return
        modulo = sys.modules[__name__]
        if modulo._winrt_disponivel():
            self.motor = "winrt"
            self._ler_fn = lambda: modulo._ler_winrt()
            self._controlar_fn = lambda a: modulo._controlar_winrt(a)
            self._capa_fn = lambda c: modulo._capa_winrt(c)
        elif EH_WINDOWS:
            self.motor = "powershell"
            self._ler_fn = lambda: modulo._ler_powershell()
            self._controlar_fn = lambda a: modulo._controlar_powershell(a)
        elif modulo._mpris_disponivel():
            self.motor = "mpris"
            self._ler_fn = lambda: modulo._ler_mpris()
            self._controlar_fn = lambda a: modulo._controlar_mpris(a)
            self._capa_fn = lambda c: modulo._capa_mpris(c)
        else:
            self.motor = "nenhum"

    @property
    def disponivel(self) -> bool:
        self._resolver()
        return self._ler_fn is not None

    def _validade(self) -> float:
        if self._cache_s is not None:
            return self._cache_s
        return CACHE_POWERSHELL_S if self.motor == "powershell" else CACHE_WINRT_S

    def ler(self, com_capa: bool = False) -> Optional[EstadoMedia]:
        """O estado da sessão (None = nada a tocar, ou não se sabe). Nunca
        levanta: quem pergunta "o que está a tocar?" tem o recuo do título."""
        self._resolver()
        if self._ler_fn is None:
            return None
        agora = self._relogio()
        with self._trava:
            cache = self._cache
        if cache is not None and agora - cache[0] < self._validade():
            estado = cache[1]
        else:
            try:
                estado = self._ler_fn()
                self.ultimo_erro = ""
            except Exception as exc:
                self.ultimo_erro = f"{type(exc).__name__}: {exc}"
                estado = None
            with self._trava:
                self._cache = (agora, estado)
        if estado is None or not com_capa:
            return estado
        return replace(estado, miniatura=self._capa_de(estado))

    def _capa_de(self, estado: EstadoMedia) -> Optional[bytes]:
        """A capa só se lê quando a faixa muda: são dezenas de KB que não
        mudam enquanto a mesma música toca."""
        chave, dados = self._capa
        if chave == estado.chave:
            return dados
        dados = None
        if self._capa_fn is not None:
            try:
                dados = self._capa_fn(estado.chave)
            except Exception:
                dados = None
        self._capa = (estado.chave, dados)
        return dados

    def controlar(self, acao: str) -> bool:
        """True se a sessão aceitou. False = não há sessão, a app recusou ou
        não se conseguiu — quem chama recua para as teclas multimédia."""
        if acao not in ACOES:
            return False
        self._resolver()
        if self._controlar_fn is None:
            return False
        try:
            feito = bool(self._controlar_fn(acao))
        except Exception as exc:
            self.ultimo_erro = f"{type(exc).__name__}: {exc}"
            feito = False
        with self._trava:
            self._cache = None          # a próxima leitura já vê a faixa nova
        return feito


_VK_DA_ACAO = {"tocar": 0xB3, "pausar": 0xB3, "alternar": 0xB3,
               "seguinte": 0xB0, "anterior": 0xB1}


def controlar_ou_teclar(acao: str, leitor: Optional[LeitorMedia] = None,
                        teclar: Optional[Callable[[int], object]] = None) -> str:
    """Os botões da pílula: pela sessão; sem ela, a tecla multimédia (que vai
    a quem o Windows escolher, mas é melhor que nada). Devolve "sessao",
    "tecla" ou "" (nada feito)."""
    leitor = leitor or leitor_padrao()
    if leitor.controlar(acao):
        return "sessao"
    vk = _VK_DA_ACAO.get(acao)
    if vk is None:
        return ""
    try:
        if teclar is None:
            from adapters.sistema import Sistema

            teclar = Sistema().teclar
        teclar(vk)
        return "tecla"
    except Exception:
        return ""


_LEITOR: Optional[LeitorMedia] = None
_LEITOR_TRAVA = threading.Lock()


def leitor_padrao() -> LeitorMedia:
    """Um leitor por processo: a cache e a capa são partilhadas entre quem
    pergunta (o controlo do PC e, no processo da pílula, a pílula)."""
    global _LEITOR
    with _LEITOR_TRAVA:
        if _LEITOR is None:
            _LEITOR = LeitorMedia()
        return _LEITOR
