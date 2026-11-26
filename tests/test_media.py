"""A sessão multimédia do Windows (adapters/media.py) e quem a usa.

Nada aqui toca no Windows: as sessões são dublês com a forma das do winrt
(métodos `..._async().get()`), o PowerShell é um `subprocess.run` dublê, e o
tests/conftest.py desliga os motores reais. O que se decide aqui: qual das
sessões é "a música", que a posição anda sozinha entre atualizações, que
"pausa" é pausar (nunca o interruptor às cegas) e que sem sessão tudo recua
para o que já havia (título do Spotify, teclas multimédia).
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from adapters import media as me
from adapters.media import (EstadoMedia, LeitorMedia, comandar_sessao, comando_powershell,
                            controlar_ou_teclar, escolher_sessao, estado_da_sessao,
                            estado_de_json, montar_estado, nome_da_app)


# ------------------------------------------------------------ dublês do winrt
class Pronto:
    """Uma IAsyncOperation já concluída."""

    def __init__(self, valor):
        self.valor = valor

    def get(self):
        return self.valor


class SessaoFalsa:
    def __init__(self, app="Spotify.exe", titulo="Get Lucky", artista="Daft Punk",
                 estado=4, posicao=timedelta(seconds=30), fim=timedelta(seconds=248),
                 atualizado=None, aceita=True):
        self.source_app_user_model_id = app
        self._props = SimpleNamespace(title=titulo, artist=artista, album_title="RAM",
                                      thumbnail=None)
        self._estado = estado
        self._tl = SimpleNamespace(position=posicao, start_time=timedelta(0), end_time=fim,
                                   last_updated_time=atualizado)
        self.aceita = aceita
        self.comandos = []

    def try_get_media_properties_async(self):
        return Pronto(self._props)

    def get_playback_info(self):
        return SimpleNamespace(playback_status=self._estado)

    def get_timeline_properties(self):
        return self._tl

    def __getattr__(self, nome):
        if nome.startswith("try_") and nome.endswith("_async"):
            def comando():
                self.comandos.append(nome)
                return Pronto(self.aceita)
            return comando
        raise AttributeError(nome)


AGORA = datetime(2026, 10, 23, 16, 0, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------ peças puras
@pytest.mark.parametrize("app_id,nome", [
    ("Spotify.exe", "Spotify"),
    ("SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify", "Spotify"),
    ("Chrome", "Chrome"),
    ("MSEdge", "Edge"),
    ("308046B0AF4A39CB", "Firefox"),
    ("Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic", "Reprodutor Multimédia"),
    ("Chrome._crx_agimnkijcamfeangaknmldooml", "YouTube"),
    ("vlc.exe", "VLC"),
    ("Contoso.Leitor_abc!App", "Leitor"),
    ("", ""),
])
def test_nome_da_app(app_id, nome):
    assert nome_da_app(app_id) == nome


def test_a_tocar_ganha_a_atual_em_pausa():
    """O Windows chama "atual" à última que mexeu: o Spotify em pausa,
    enquanto o YouTube toca. "O que está a tocar?" é o YouTube."""
    spotify = SessaoFalsa(estado=5)
    youtube = SessaoFalsa(app="Chrome", titulo="Lo-fi", estado=4)
    assert escolher_sessao([spotify, youtube], atual=spotify) is youtube
    # A atual a tocar ganha às outras a tocar.
    assert escolher_sessao([youtube, spotify], atual=SessaoFalsa(estado=4)) is not youtube
    # Nenhuma a tocar: a atual (para "continua" retomar a certa), senão a primeira.
    youtube_parado = SessaoFalsa(app="Chrome", titulo="Lo-fi", estado=5)
    assert escolher_sessao([youtube_parado], atual=spotify) is spotify
    pausado = SessaoFalsa(estado=5)
    assert escolher_sessao([pausado], atual=None) is pausado
    assert escolher_sessao([], atual=None) is None


def test_estado_da_sessao_le_os_campos_e_corrige_a_posicao():
    """O Spotify só atualiza a posição quando algo muda: dez segundos depois
    da última atualização, a música vai em 30 + 10."""
    atualizado = AGORA - timedelta(seconds=10)
    s = SessaoFalsa(atualizado=atualizado)
    e = estado_da_sessao(s, agora=AGORA.timestamp())
    assert (e.titulo, e.artista, e.album, e.app) == ("Get Lucky", "Daft Punk", "RAM", "Spotify")
    assert e.a_tocar and not e.pausado
    assert e.posicao_s == pytest.approx(40.0)
    assert e.duracao_s == pytest.approx(248.0)


def test_em_pausa_a_posicao_nao_anda():
    s = SessaoFalsa(estado=5, atualizado=AGORA - timedelta(seconds=100))
    e = estado_da_sessao(s, agora=AGORA.timestamp())
    assert e.estado == "pausa" and e.posicao_s == pytest.approx(30.0)


def test_posicao_com_teto_e_datas_vazias():
    # Atualizada há uma hora, a tocar: não passa da duração.
    e = montar_estado("Chrome", "Vídeo", estado_num=4, posicao=10, fim=60,
                      atualizado=(AGORA.timestamp() - 3600) * 1000, agora=AGORA.timestamp())
    assert e.posicao_s == 60
    # Data "vazia" do WinRT (1601) e sem duração (um direto): nada inventado.
    e = montar_estado("Chrome", "Direto", estado_num=4, posicao=timedelta(0),
                      fim=timedelta(0), atualizado=datetime(1601, 1, 1, tzinfo=timezone.utc))
    assert e.duracao_s is None and e.posicao_s == 0
    # Datetime sem fuso conta como UTC (o pywinrt às vezes dá-o assim).
    e = montar_estado("x", "y", estado_num=4, posicao=0, fim=100,
                      atualizado=(AGORA - timedelta(seconds=5)).replace(tzinfo=None),
                      agora=AGORA.timestamp())
    assert e.posicao_s == pytest.approx(5.0)


def test_sem_titulo_nao_ha_nada():
    assert montar_estado("Chrome", "   ", estado_num=4) is None
    assert estado_da_sessao(None) is None


def test_comandos_vao_ao_botao_certo():
    s = SessaoFalsa()
    for acao in ("tocar", "pausar", "alternar", "seguinte", "anterior"):
        assert comandar_sessao(s, acao)
    assert s.comandos == ["try_play_async", "try_pause_async", "try_toggle_play_pause_async",
                          "try_skip_next_async", "try_skip_previous_async"]
    assert not comandar_sessao(s, "apagar")
    assert not comandar_sessao(None, "tocar")
    assert not comandar_sessao(SessaoFalsa(aceita=False), "seguinte")


# ------------------------------------------------------------ PowerShell
def test_powershell_vai_codificado_e_o_json_vira_estado():
    cmd = comando_powershell("seguinte")
    assert cmd[0] == "powershell.exe" and "-EncodedCommand" in cmd
    guiao = base64.b64decode(cmd[-1]).decode("utf-16-le")
    assert guiao.startswith("$acao = 'seguinte'") and "TrySkipNextAsync" in guiao
    with pytest.raises(ValueError):
        comando_powershell("'; Remove-Item -Recurse C:\\ ; '")
    saida = json.dumps({"app": "Spotify.exe", "titulo": "Canção", "artista": "Ana",
                        "album": "", "estado": 5, "posicao": 12.5, "inicio": 0,
                        "fim": 200, "atualizado": 1792773803449})
    e = estado_de_json(saida)
    assert (e.titulo, e.artista, e.estado, e.posicao_s, e.duracao_s) == (
        "Canção", "Ana", "pausa", 12.5, 200)
    assert estado_de_json("null") is None
    assert estado_de_json("lixo {") is None
    assert estado_de_json("") is None


def test_powershell_sem_janela_com_prazo_e_utf8():
    chamadas = []

    def correr(cmd, **kw):
        chamadas.append(kw)
        return SimpleNamespace(stdout='{"titulo": "Canção"}'.encode("utf-8"))

    assert me._correr_powershell("ler", correr=correr) == '{"titulo": "Canção"}'
    kw = chamadas[0]
    assert kw["timeout"] == me.PRAZO_POWERSHELL_S and kw["creationflags"] == me.SEM_JANELA


# ------------------------------------------------------------ o leitor
class Relogio:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _estado(titulo="Get Lucky", estado="a_tocar", miniatura=None):
    return EstadoMedia(titulo=titulo, artista="Daft Punk", estado=estado, app="Spotify",
                       app_id="Spotify.exe", miniatura=miniatura)


def test_cache_nao_martela_o_windows():
    rel, leituras = Relogio(), []
    leitor = LeitorMedia(ler=lambda: leituras.append(1) or _estado(), relogio=rel, cache_s=1.0)
    assert leitor.ler().titulo == "Get Lucky"
    rel.t += 0.5
    leitor.ler()
    assert len(leituras) == 1
    rel.t += 0.6
    leitor.ler()
    assert len(leituras) == 2


def test_comando_invalida_a_cache():
    rel, leituras, comandos = Relogio(), [], []
    leitor = LeitorMedia(ler=lambda: leituras.append(1) or _estado(),
                         controlar=lambda a: comandos.append(a) or True, relogio=rel, cache_s=5)
    leitor.ler()
    assert leitor.controlar("seguinte")
    leitor.ler()
    assert comandos == ["seguinte"] and len(leituras) == 2
    assert not leitor.controlar("formatar")          # ação desconhecida nem chega ao motor
    assert comandos == ["seguinte"]


def test_leitor_nunca_levanta():
    def rebenta():
        raise TimeoutError("o WinRT demorou demais")

    leitor = LeitorMedia(ler=rebenta, controlar=lambda a: 1 / 0)
    assert leitor.ler() is None and "TimeoutError" in leitor.ultimo_erro
    assert leitor.controlar("tocar") is False and "ZeroDivisionError" in leitor.ultimo_erro


def test_capa_so_se_le_quando_a_faixa_muda():
    rel, capas = Relogio(), []
    faixa = {"t": "Get Lucky"}
    leitor = LeitorMedia(ler=lambda: _estado(faixa["t"]), relogio=rel, cache_s=0,
                         capa=lambda chave: capas.append(chave) or b"\x89PNG")
    assert leitor.ler(com_capa=True).miniatura == b"\x89PNG"
    leitor.ler(com_capa=True)
    assert len(capas) == 1
    assert leitor.ler().miniatura is None              # sem pedir, não vem
    faixa["t"] = "Instant Crush"
    leitor.ler(com_capa=True)
    assert len(capas) == 2 and capas[-1][2] == "Instant Crush"


def test_motor_escolhido_sozinho(monkeypatch):
    """winrt se carrega; senão o PowerShell (no Windows); senão nenhum. O
    conftest já trocou os motores reais por "nada a tocar"."""
    monkeypatch.setattr(me, "_winrt_disponivel", lambda: True)
    monkeypatch.setattr(me, "_ler_winrt", lambda: _estado("pelo winrt"))
    leitor = LeitorMedia()
    assert leitor.ler().titulo == "pelo winrt" and leitor.motor == "winrt"
    monkeypatch.setattr(me, "_winrt_disponivel", lambda: False)
    monkeypatch.setattr(me, "EH_WINDOWS", True)
    monkeypatch.setattr(me, "_ler_powershell", lambda: _estado("pelo powershell"))
    leitor = LeitorMedia()
    assert leitor.ler().titulo == "pelo powershell" and leitor.motor == "powershell"
    assert leitor._validade() == me.CACHE_POWERSHELL_S
    monkeypatch.setattr(me, "EH_WINDOWS", False)
    monkeypatch.setattr(me, "_mpris_disponivel", lambda: True)
    monkeypatch.setattr(me, "_ler_mpris", lambda: _estado("pelo mpris"))
    leitor = LeitorMedia()
    assert leitor.ler().titulo == "pelo mpris" and leitor.motor == "mpris"
    monkeypatch.setattr(me, "_mpris_disponivel", lambda: False)
    leitor = LeitorMedia()
    assert leitor.ler() is None and leitor.motor == "nenhum" and not leitor.disponivel


def test_mpris_le_o_getall_e_prefere_a_musica_ao_navegador():
    """Linux (25/11): o GetAll do gdbus vira EstadoMedia; com Spotify e um
    vídeo do Chrome a tocar, "pausar" é da música (QA M2)."""
    bruto = ("({'Metadata': <{'xesam:title': <\"Don't Stop\">, 'xesam:artist': "
             "<['Michael Jackson']>, 'mpris:length': <int64 294000000>}>, "
             "'PlaybackStatus': <'Playing'>, 'Position': <int64 12000000>},)")
    e = me.estado_mpris("org.mpris.MediaPlayer2.spotify", bruto, agora=0)
    assert (e.titulo, e.artista, e.app, e.a_tocar) == ("Don't Stop", "Michael Jackson",
                                                       "Spotify", True)
    assert e.duracao_s == 294.0 and e.posicao_s == 12.0
    chrome = "org.mpris.MediaPlayer2.chromium.instance42"
    assert me._prioridade_mpris("org.mpris.MediaPlayer2.spotify", e) < \
        me._prioridade_mpris(chrome, e)


def test_nos_testes_o_leitor_padrao_nao_ve_o_pc_real():
    """A guarda do conftest: nem a música de quem corre os testes, nem os
    botões dela."""
    leitor = me.leitor_padrao()
    assert leitor.ler() is None
    assert leitor.controlar("pausar") is False


def test_botoes_recuam_para_a_tecla():
    teclas = []
    sem_sessao = LeitorMedia(ler=lambda: None, controlar=lambda a: False)
    assert controlar_ou_teclar("seguinte", sem_sessao, teclar=teclas.append) == "tecla"
    assert controlar_ou_teclar("alternar", sem_sessao, teclar=teclas.append) == "tecla"
    assert teclas == [0xB0, 0xB3]
    com_sessao = LeitorMedia(ler=lambda: None, controlar=lambda a: True)
    assert controlar_ou_teclar("anterior", com_sessao, teclar=teclas.append) == "sessao"
    assert teclas == [0xB0, 0xB3]

    def tecla_falha(vk):
        raise RuntimeError("o PC está bloqueado")

    assert controlar_ou_teclar("seguinte", sem_sessao, teclar=tecla_falha) == ""


def test_trabalhador_devolve_erros_e_respeita_o_prazo():
    import threading

    t = me._Trabalhador()
    assert t.correr(lambda: 41 + 1, prazo=2) == 42
    with pytest.raises(ValueError):
        t.correr(lambda: (_ for _ in ()).throw(ValueError("x")), prazo=2)
    solta = threading.Event()
    with pytest.raises(TimeoutError):
        t.correr(lambda: solta.wait(5), prazo=0.05)
    solta.set()


# ------------------------------------------------------------ "o que está a tocar?"
class SistemaFalso:
    def __init__(self, janelas=None):
        self.janelas = janelas or []
        self.teclas = []

    def titulos_de_janelas(self):
        return self.janelas

    def teclar(self, *vks):
        self.teclas.append(vks)


def _ctl(estado=None, aceita=True, janelas=None):
    from core.controlo_pc import ControloPC
    from core.seguranca import SecurityManager

    comandos = []
    leitor = LeitorMedia(ler=lambda: estado, controlar=lambda a: comandos.append(a) or aceita,
                         cache_s=0)
    c = ControloPC(seguranca=SecurityManager(), sistema=SistemaFalso(janelas),
                   dormir=lambda s: None, media=leitor)
    return c, comandos


def test_o_que_toca_em_qualquer_leitor():
    yt = EstadoMedia(titulo="Lo-fi para estudar", artista="Lofi Girl", estado="a_tocar",
                     app="YouTube")
    c, _ = _ctl(yt)
    assert c.tratar("o que está a tocar?") == "Está a tocar Lo-fi para estudar, de Lofi Girl."
    sem_artista = EstadoMedia(titulo="aula 3", estado="a_tocar", app="Reprodutor Multimédia")
    c, _ = _ctl(sem_artista)
    assert c.tratar("que música é esta?") == "Está a tocar aula 3, no Reprodutor Multimédia."
    pausa = EstadoMedia(titulo="Get Lucky", artista="Daft Punk", estado="pausa", app="Spotify")
    c, _ = _ctl(pausa)
    assert c.tratar("o que está a tocar?") == "Em pausa no Spotify: Get Lucky, de Daft Punk."


def test_sem_sessao_recua_para_o_titulo_do_spotify():
    c, _ = _ctl(None, janelas=[("Spotify.exe", "NATTAN - Ao Vivo")])
    assert c.tratar("o que está a tocar?") == "Está a tocar Ao Vivo, de NATTAN."


def test_pausa_e_continua_pela_sessao_nunca_alternam():
    c, comandos = _ctl(_estado())
    assert c.tratar("pausa a música") == "Pausei."
    assert c.tratar("continua a música") == "Já está a tocar Get Lucky."
    assert comandos == ["pausar"] and c.sistema.teclas == []
    c, comandos = _ctl(_estado(estado="pausa"))
    assert c.tratar("pausa a música") == "A música já está em pausa."
    assert c.tratar("continua a música") == "A continuar."
    assert c.tratar("próxima música") == "Próxima."
    assert c.tratar("música anterior") == "Música anterior."
    assert comandos == ["tocar", "seguinte", "anterior"] and c.sistema.teclas == []


def test_app_que_recusa_o_comando_recua_para_a_tecla():
    from adapters import sistema as si

    c, comandos = _ctl(_estado(), aceita=False)
    assert c.tratar("próxima música") == "Próxima."
    assert comandos == ["seguinte"] and c.sistema.teclas == [(si.VK_MEDIA_NEXT,)]
