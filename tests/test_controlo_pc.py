"""Controlo do PC por voz (core/controlo_pc.py + adapters/sistema.py).

Pedido de 22/10, a partir da ideia do "Nixi": as pequenas coisas — volume,
música, modo escuro, separadores, zoom, scroll, "encontra o meu currículo"
com a pasta aberta, "resume esta página", o estado do PC e cadeias como
"abre o Spotify e baixa o volume".

NENHUM TESTE MEXE NO WINDOWS REAL: a execução usa o `SistemaFalso` abaixo, e
o tests/conftest.py proíbe as funções de efeito do adapters/sistema.py.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from adapters import sistema as si
from adapters.sistema import JanelaFoco
from core import controlo_pc as cp
from core.controlo_pc import (ControloPC, PedidoPC, detectar, dividir_cadeia,
                              frase_estado, interpretar_tocando, pedido_de_tela,
                              pergunta_para_tela)
from core.config import FerramentasCfg
from core.seguranca import CAPACIDADES, Nivel, SecurityManager
from core.tools import NOME_ABRIR, NOME_TELA, detectar_arquivo_ou_tela, pedido_do_pc


# ============================================================== deteção
@pytest.mark.parametrize("frase,tipo,valor", [
    # volume — PT-BR e PT-PT, com e sem "Jarvis"
    ("Jarvis, aumenta o volume", "volume_mais", 10),
    ("aumente o volume do PC", "volume_mais", 10),
    ("sobe o som", "volume_mais", 10),
    ("um pouco mais alto", "volume_mais", 5),
    ("põe um bocadinho mais alto", "volume_mais", 5),
    ("aumenta o volume um pouquinho", "volume_mais", 5),
    ("aumenta muito o volume", "volume_mais", 20),
    ("mais alto", "volume_mais", 10),
    ("baixa o volume", "volume_menos", 10),
    ("abaixa o volume, por favor", "volume_menos", 10),
    ("diminui o volume do computador", "volume_menos", 10),
    ("um bocadinho mais baixo", "volume_menos", 5),
    ("baixa o volume um pouco", "volume_menos", 5),
    ("volume no máximo", "volume_definir", 100),
    ("põe o volume no máximo", "volume_definir", 100),
    ("volume no mínimo", "volume_definir", 0),
    ("volume a 30%", "volume_definir", 30),
    ("volume em 45", "volume_definir", 45),
    ("põe o volume a 30 por cento", "volume_definir", 30),
    ("mete o volume em cinquenta", "volume_definir", 50),
    ("coloca o volume pra 70", "volume_definir", 70),
    ("mudo", "mudo", None),
    ("põe em mudo", "mudo", None),
    ("silencia o PC", "mudo", None),
    ("desliga o som", "mudo", None),
    ("tira o mudo", "tirar_mudo", None),
    ("tira do mudo", "tirar_mudo", None),
    ("liga o som", "tirar_mudo", None),
    ("volta o som", "tirar_mudo", None),
    # música
    ("pausa a música", "musica_pausar", None),
    ("pausa", "musica_pausar", None),
    ("para a música", "musica_pausar", None),
    ("põe a música em pausa", "musica_pausar", None),
    ("continua a música", "musica_continuar", None),
    ("volta a tocar", "musica_continuar", None),
    ("dá play", "musica_continuar", None),
    ("próxima música", "musica_proxima", None),
    ("próxima", "musica_proxima", None),
    ("passa a música", "musica_proxima", None),
    ("salta esta música", "musica_proxima", None),
    ("pula essa música", "musica_proxima", None),
    ("música anterior", "musica_anterior", None),
    ("volta a música anterior", "musica_anterior", None),
    ("que música é esta?", "o_que_toca", None),
    ("que música é essa?", "o_que_toca", None),
    ("o que está a tocar?", "o_que_toca", None),
    ("o que tá tocando?", "o_que_toca", None),
    ("que música está a tocar agora?", "o_que_toca", None),
    ("quem canta esta música?", "o_que_toca", None),
    # tema
    ("ativa o modo escuro", "tema_escuro", None),
    ("modo escuro", "tema_escuro", None),
    ("põe o tema escuro", "tema_escuro", None),
    ("desativa o modo claro", "tema_escuro", None),
    ("desativa o modo escuro", "tema_claro", None),
    ("volta para o modo claro", "tema_claro", None),
    ("modo claro", "tema_claro", None),
    # navegador / janela em foco
    ("abre um separador novo", "separador_novo", None),
    ("abre uma aba nova", "separador_novo", None),
    ("nova guia", "separador_novo", None),
    ("fecha este separador", "separador_fechar", None),
    ("fecha essa aba", "separador_fechar", None),
    ("aumenta o zoom", "zoom_mais", None),
    ("dá zoom", "zoom_mais", None),
    ("diminui o zoom", "zoom_menos", None),
    ("zoom normal", "zoom_normal", None),
    ("tira o zoom", "zoom_normal", None),
    ("desce a página", "pagina_baixo", None),
    ("desce", "pagina_baixo", None),
    ("rola para baixo", "pagina_baixo", None),
    ("sobe a página", "pagina_cima", None),
    ("sobe", "pagina_cima", None),
    ("vai para o topo", "pagina_topo", None),
    ("volta atrás", "voltar_atras", None),
    ("volta para trás", "voltar_atras", None),
    ("página anterior", "voltar_atras", None),
    ("atualiza a página", "recarregar", None),
    # sistema
    ("bloqueia o PC", "bloquear", None),
    ("bloqueia o ecrã", "bloquear", None),
    ("tranca o computador", "bloquear", None),
    ("como está o PC?", "estado", None),
    ("como é que está o computador?", "estado", None),
    ("estado do sistema", "estado", None),
    ("qual é o uso de memória?", "estado", None),
    ("abre a câmara", "camera", None),
    ("abre a câmera", "camera", None),
    ("liga a webcam", "camera", None),
    # ficheiros
    ("mostra na pasta", "mostrar_na_pasta", None),
    ("mostra-me na pasta", "mostrar_na_pasta", None),
    ("abre a pasta dele", "mostrar_na_pasta", None),
    ("mostra onde está", "mostrar_na_pasta", None),
])
def test_deteta_a_ordem(frase, tipo, valor):
    assert detectar(frase) == PedidoPC(tipo, valor), frase


@pytest.mark.parametrize("frase", [
    # A TV e o iPhone são de outros detetores — nunca roubados.
    "aumenta o volume da TV", "baixa o volume da televisão", "muta a tv",
    "volume da tv no 20", "pausa a música no iphone", "abre a câmara do telemóvel",
    # Conversa com as mesmas palavras.
    "qual é o volume do livro?", "o segundo volume da coleção", "qual o volume de um cubo?",
    "quem é mais alto, o Tiago ou o pai?", "a música anterior era melhor",
    "qual é a música do Titanic?", "me explica o modo escuro do iPhone",
    "o próximo jogo é quando?", "qual é a próxima aula?",
    # Curtas que já têm dono: "para" (interromper a fala), "volta" e
    # "bloqueia" sozinhos (modo seguro), "continua" (continuar a resposta).
    "para", "volta", "bloqueia", "continua",
    "volume a 300", "abre o contrato", "abre a pasta Downloads",
])
def test_nao_casa(frase):
    assert detectar(frase) is None, frase


def test_especifico_antes_do_generico():
    """"tira o mudo" contém "mudo"; "desativa o modo escuro" contém "modo
    escuro"; "desliga o som" contém "liga o som". Invertida a ordem, cada
    um faria o contrário do pedido."""
    assert detectar("tira o mudo").tipo == "tirar_mudo"
    assert detectar("desativa o modo escuro").tipo == "tema_claro"
    assert detectar("desliga o som").tipo == "mudo"
    assert detectar("liga o som").tipo == "tirar_mudo"
    assert detectar("sobe o volume").tipo == "volume_mais"     # não "sobe" (página)


# ------------------------------------------------------------- tela
@pytest.mark.parametrize("frase,tipo", [
    ("resume esta página", "resumo"),
    ("Jarvis, faz um resumo desta página", "resumo"),
    ("resume o que está no ecrã", "resumo"),
    ("lê esta página", "resumo"),
    ("o que diz esta página?", "resumo"),
    ("o que diz este erro?", "erro"),
    ("o que significa esta mensagem?", "erro"),
    ("o que quer dizer esse aviso?", "erro"),
    ("que erro é este?", "erro"),
    ("como resolvo este erro?", "erro"),
    ("explica o erro que está na tela", "erro"),
    ("explica o que está no ecrã", "explicar"),
    ("me explica o que tem na tela", "explicar"),
    ("o que tem no ecrã?", "ver"),
])
def test_pedidos_de_tela(frase, tipo):
    assert pedido_de_tela(frase) == tipo
    assert detectar_arquivo_ou_tela(frase, FerramentasCfg()) == (NOME_TELA, {})


def test_explica_este_erro_continua_do_debug():
    """"explica este erro" já era do modo debug (lê o editor) — não roubar."""
    from core.tools import detectar_debug

    assert pedido_de_tela("explica este erro") is None
    assert detectar_debug("explica este erro")


def test_instrucao_ao_modelo_por_tipo():
    assert "RESUMO" in pergunta_para_tela("resume esta página")
    assert "o que fazer" in pergunta_para_tela("o que diz este erro?")
    assert pergunta_para_tela("o que tem na tela?") == "o que tem na tela?"


# ------------------------------------------------------------- VPS
@pytest.mark.parametrize("frase,rotulo", [
    ("aumenta o volume", "mexer no volume do PC"),
    ("próxima música", "controlar a música do PC"),
    ("que música é esta?", "saber o que está a tocar no PC"),
    ("ativa o modo escuro", "mudar o tema do Windows"),
    ("abre um separador novo", "controlar o navegador do PC"),
    ("bloqueia o PC", "bloquear o PC"),
    ("como está o PC?", "ver o estado do PC"),
    ("abre a câmara", "abrir a câmara do PC"),
    ("mostra na pasta", "abrir pastas no PC"),
    ("abre o Spotify e baixa o volume", "controlar o PC"),
    ("resume esta página", "ver a tela"),
    ("o que diz este erro?", "ver a tela"),
    ("aumenta o volume da TV", "a TV"),
])
def test_a_vps_recusa_pelo_nome_certo(frase, rotulo):
    assert pedido_do_pc(frase) == rotulo


def test_a_vps_nao_recusa_conversa():
    assert pedido_do_pc("quem é mais alto, o Tiago ou o pai?") is None
    assert pedido_do_pc("qual é o volume de um cubo?") is None


# ============================================================== cadeias
def _abre(seg):
    return seg.lower().startswith(("abre o ", "abre a "))


@pytest.mark.parametrize("frase,passos", [
    ("abre o Spotify e baixa o volume", ["abre o Spotify", "baixa o volume"]),
    ("abre o Chrome, abre um separador novo e aumenta o zoom",
     ["abre o Chrome", "abre um separador novo", "aumenta o zoom"]),
    ("baixa o volume e depois pausa a música", ["baixa o volume", "pausa a música"]),
    ("põe o volume a vinte e cinco e pausa", ["põe o volume a vinte e cinco", "pausa"]),
    ("abre o Tom e Jerry e aumenta o zoom", ["abre o Tom e Jerry", "aumenta o zoom"]),
])
def test_divide_cadeias(frase, passos):
    assert dividir_cadeia(frase, _abre) == passos


@pytest.mark.parametrize("frase", [
    "abre o Tom e Jerry",                        # um nome com "e" não é cadeia
    "abre o Spotify e depois explica física",    # um pedaço não é ordem
    "aumenta o volume",                          # uma só ordem
    "liga a TV e baixa o volume",                # é da TV
    "eu e o Tiago fomos ao cinema",
])
def test_nao_e_cadeia(frase):
    assert dividir_cadeia(frase, _abre) is None


# ============================================================== execução
class SistemaFalso:
    """Faz de Windows: guarda o que lhe pediram, não toca em nada real."""

    def __init__(self, volume=(40, False), tema_claro=True, foco=None, janelas=None,
                 com_api=True):
        self.nivel, self.mudo = volume
        self.com_api = com_api
        self.claro = tema_claro
        self.foco = foco or JanelaFoco("YouTube - Google Chrome", "Chrome_WidgetWin_1", "chrome.exe")
        self.focos = []                    # próximos focos, um por consulta
        self.janelas = janelas or []
        self.teclas, self.uris, self.explorador = [], [], []
        self.bloqueado = False

    def volume(self):
        return (self.nivel, self.mudo) if self.com_api else None

    def definir_volume(self, n):
        self.nivel = n
        return True

    def definir_mudo(self, m):
        self.mudo = m
        return True

    def teclar(self, *vks):
        self.teclas.append(vks)

    def repetir(self, vk, vezes):
        self.teclas.extend([(vk,)] * vezes)

    def tema_claro(self):
        return self.claro

    def definir_tema(self, claro):
        self.claro = claro

    def janela_em_foco(self):
        if self.focos:
            self.foco = self.focos.pop(0)
        return self.foco

    def titulos_de_janelas(self):
        return self.janelas

    def bloquear(self):
        self.bloqueado = True
        return True

    def mostrar_no_explorador(self, caminho):
        self.explorador.append(caminho)

    def abrir_uri(self, uri):
        self.uris.append(uri)

    def estado(self):
        return {"cpu": 12.0, "ram": 63.0, "ram_total_gb": 15.8, "disco_unidade": "C:",
                "disco_livre_gb": 342.0, "disco_pct": 64.0, "gpu": None, "bateria": None}


def _ctl(**kw):
    return ControloPC(seguranca=SecurityManager(), sistema=SistemaFalso(**kw),
                      dormir=lambda s: None)


# ------------------------------------------------------------- volume
def test_volume_pela_api_de_audio():
    c = _ctl(volume=(40, False))
    assert c.tratar("um pouco mais alto") == "Volume no 45."
    assert c.tratar("baixa o volume") == "Volume no 35."
    assert c.tratar("volume a 30%") == "Volume no 30."
    assert c.tratar("volume no máximo") == "Volume no máximo."
    assert c.sistema.nivel == 100
    assert c.sistema.teclas == []          # nenhuma tecla: foi tudo pela API


def test_volume_nos_limites():
    assert _ctl(volume=(100, False)).tratar("aumenta o volume") == "O volume já está no máximo."
    c = _ctl(volume=(4, False))
    assert c.tratar("baixa o volume") == "Volume no 0."


def test_mudo_conhece_o_estado():
    c = _ctl(volume=(40, False))
    assert c.tratar("tira o mudo") == "O som já está ligado, no 40."
    assert c.tratar("mudo") == "Pus o PC em mudo."
    assert c.sistema.mudo is True
    assert c.tratar("mudo") == "O PC já está em mudo."
    assert c.tratar("tira o mudo") == "Tirei o mudo. O volume está no 40."


def test_subir_o_volume_em_mudo_tira_o_mudo():
    c = _ctl(volume=(20, True))
    c.tratar("aumenta o volume")
    assert (c.sistema.nivel, c.sistema.mudo) == (30, False)


def test_sem_api_de_audio_usa_teclas():
    c = _ctl(com_api=False)
    assert c.tratar("aumenta o volume") == "Aumentei o volume."
    assert c.sistema.teclas == [(si.VK_VOLUME_UP,)] * 5         # 10 pontos / 2
    c.sistema.teclas.clear()
    c.tratar("volume a 30%")
    assert c.sistema.teclas == [(si.VK_VOLUME_DOWN,)] * 50 + [(si.VK_VOLUME_UP,)] * 15
    c.sistema.teclas.clear()
    c.tratar("tira o mudo")
    assert c.sistema.teclas == [(si.VK_VOLUME_UP,), (si.VK_VOLUME_DOWN,)]


# ------------------------------------------------------------- música
SPOTIFY_A_TOCAR = [("Spotify.exe", "GDI+ Window (Spotify.exe)"), ("Spotify.exe", "Default IME"),
                   ("Spotify.exe", "NATTAN - Aproveita Que Eu Tô Brigado - Ao Vivo")]


def test_o_que_esta_a_tocar_no_spotify():
    t = interpretar_tocando(SPOTIFY_A_TOCAR)
    assert (t.artista, t.titulo) == ("NATTAN", "Aproveita Que Eu Tô Brigado - Ao Vivo")
    assert _ctl(janelas=SPOTIFY_A_TOCAR).tratar("que música é esta?") == \
        "Está a tocar Aproveita Que Eu Tô Brigado - Ao Vivo, de NATTAN."


@pytest.mark.parametrize("janelas,frase", [
    ([("Spotify.exe", "Spotify Premium")], "O Spotify está em pausa."),
    ([("Spotify.exe", "Spotify Free")], "O Spotify está em pausa."),
    ([("chrome.exe", "(3) Lo-fi para estudar - YouTube - Google Chrome")],
     "No YouTube está aberto: Lo-fi para estudar."),
    ([("msedge.exe", "Bohemian Rhapsody - YouTube e mais 2 páginas - Pessoal - Microsoft\u200b Edge")],
     None),
    ([("vlc.exe", "aula 3.mp4 - VLC media player")], "Está a tocar aula 3, no VLC."),
    ([("chrome.exe", "Gmail - Google Chrome")], None),
    ([], None),
])
def test_o_que_toca_noutras_apps(janelas, frase):
    t = interpretar_tocando(janelas)
    assert (t.frase() if t else None) == frase


def test_nada_a_tocar():
    assert _ctl(janelas=[]).tratar("o que está a tocar?") == "Não vejo nada a tocar no PC."


def test_teclas_multimedia():
    c = _ctl()
    assert c.tratar("próxima música") == "Próxima."
    assert c.tratar("música anterior") == "Música anterior."
    assert c.tratar("pausa") == "Pausei."
    assert c.sistema.teclas == [(si.VK_MEDIA_NEXT,), (si.VK_MEDIA_PREV,), (si.VK_MEDIA_PLAY_PAUSE,)]


def test_play_pausa_nao_alterna_as_cegas_no_spotify():
    """O play/pausa é interruptor: "pausa" com o Spotify já parado pô-lo-ia
    a tocar."""
    parado = _ctl(janelas=[("Spotify.exe", "Spotify Premium")])
    assert parado.tratar("pausa a música") == "A música já está em pausa."
    assert parado.sistema.teclas == []
    assert parado.tratar("continua a música") == "A continuar."
    assert parado.sistema.teclas == [(si.VK_MEDIA_PLAY_PAUSE,)]
    a_tocar = _ctl(janelas=SPOTIFY_A_TOCAR)
    assert a_tocar.tratar("continua a música").startswith("Já está a tocar")
    assert a_tocar.sistema.teclas == []


# ------------------------------------------------------------- tema
def test_modo_escuro_e_claro():
    c = _ctl(tema_claro=True)
    assert c.tratar("ativa o modo escuro") == "Pronto, modo escuro."
    assert c.sistema.claro is False
    assert c.tratar("modo escuro") == f"O {cp._NOME_SO} já está no modo escuro."
    assert c.tratar("desativa o modo escuro") == "Pronto, modo claro."
    assert c.sistema.claro is True


@pytest.mark.skipif(sys.platform != "win32", reason="winreg só existe no Windows")
def test_tema_escreve_as_duas_chaves_e_avisa(monkeypatch):
    """O adapter grava Apps E System (só uma deixaria a barra de tarefas no
    tema antigo) e difunde ImmersiveColorSet — com o registo dublê."""
    import winreg

    gravados, avisos = [], []

    class Chave:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(winreg, "OpenKey", lambda *a, **k: Chave())
    monkeypatch.setattr(winreg, "SetValueEx", lambda _c, nome, _r, _t, v: gravados.append((nome, v)))
    monkeypatch.setattr(si, "_escrever_registo", _ESCREVER_REAL)
    monkeypatch.setattr(si, "_difundir_mudanca_de_tema", lambda: avisos.append(1))
    si.Sistema().definir_tema(claro=False)
    assert gravados == [("AppsUseLightTheme", 0), ("SystemUsesLightTheme", 0)]
    assert avisos == [1]


# A função real, guardada na importação (antes de o conftest a proibir), para
# o teste acima a exercitar com o winreg dublê.
_ESCREVER_REAL = si._escrever_registo


# ------------------------------------------------------------- janela em foco
def test_separador_e_zoom_no_navegador():
    c = _ctl()
    assert c.tratar("abre um separador novo") == "Abri um separador novo."
    assert c.tratar("fecha este separador") == "Fechei o separador."
    assert c.tratar("aumenta o zoom") == "Aumentei o zoom."
    assert c.tratar("zoom normal") == "Zoom de volta ao normal."
    assert c.tratar("desce a página") == "Pronto."
    assert c.tratar("volta atrás") == "Voltei à página anterior."
    assert c.sistema.teclas == [(si.VK_CONTROL, si.VK_T), (si.VK_CONTROL, si.VK_W),
                                (si.VK_CONTROL, si.VK_ADD), (si.VK_CONTROL, si.VK_0),
                                (si.VK_NEXT,), (si.VK_MENU, si.VK_LEFT)]


def test_painel_do_jarvis_em_foco_nao_recebe_teclas():
    c = _ctl(foco=JanelaFoco("J.A.R.V.I.S - Google Chrome", "Chrome_WidgetWin_1", "chrome.exe"))
    assert "painel do JARVIS" in c.tratar("fecha este separador")
    assert "painel do JARVIS" in c.tratar("desce a página")
    assert c.sistema.teclas == []


def test_ctrl_w_so_num_navegador():
    c = _ctl(foco=JanelaFoco("Relatório.docx - Word", "OpusApp", "WINWORD.EXE"))
    assert "não é um navegador" in c.tratar("fecha este separador")
    assert "não é um navegador" in c.tratar("abre um separador novo")
    assert c.tratar("aumenta o zoom") == "Aumentei o zoom."      # zoom vale em qualquer janela
    assert c.sistema.teclas == [(si.VK_CONTROL, si.VK_ADD)]


def test_terminal_nao_recebe_atalhos():
    c = _ctl(foco=JanelaFoco("Windows PowerShell", "ConsoleWindowClass", "powershell.exe"))
    assert "terminal" in c.tratar("desce a página")
    assert c.sistema.teclas == []


# ------------------------------------------------------------- sistema
def test_bloquear_estado_e_camara():
    c = _ctl()
    assert c.tratar("bloqueia o PC") == "A bloquear o PC."
    assert c.sistema.bloqueado
    assert c.tratar("como está o PC?") == \
        "CPU a 12%, memória a 63% de 16 GB e disco C com 342 GB livres."
    assert c.tratar("abre a câmara") == "Abri a câmara."
    assert c.sistema.uris == ["microsoft.windows.camera:"]


def test_frase_do_estado_completa():
    e = {"cpu": 95.0, "ram": 93.7, "ram_total_gb": 15.79, "disco_unidade": "C:",
         "disco_livre_gb": 342.03, "disco_pct": 64.1,
         "gpu": {"uso": 2.0, "mem_usada_mb": 6647.0, "mem_total_mb": 8151.0, "temperatura": 56.0},
         "bateria": {"pct": 80, "na_tomada": True}}
    assert frase_estado(e) == (
        "CPU a 95%, memória a 94% de 16 GB, GPU a 2%, com 6,5 de 8 GB de vídeo e 56 graus, "
        "disco C com 342 GB livres e bateria a 80%, na tomada. Atenção: a memória está quase "
        "cheia e o processador está no limite.")


def test_portao_de_seguranca():
    """As capacidades existem, em leitura — e sem elas nada acontece."""
    assert CAPACIDADES["controlar_pc"].nivel is Nivel.LEITURA
    assert CAPACIDADES["mudar_tema"].nivel is Nivel.LEITURA

    class Fechado:
        def permite(self, cap):
            return False, f"negado: {cap}"

    c = ControloPC(seguranca=Fechado(), sistema=SistemaFalso())
    assert c.tratar("aumenta o volume") == "negado: controlar_pc"
    assert c.tratar("modo escuro") == "negado: mudar_tema"
    assert c.tratar("abre a câmara") == "negado: abrir_app"
    assert c.sistema.nivel == 40 and c.sistema.claro is True and c.sistema.uris == []


# ------------------------------------------------------------- ficheiros
def _ferramentas(raiz, ultimos=(), catalogo=None, abrir=None):
    cfg = FerramentasCfg()
    abertos = []

    def executar(nome, args):
        abertos.append(args["alvo"])
        return abrir(args["alvo"]) if abrir else {"ok": True, "texto": f"Pronto, abri o {args['alvo']}."}

    return SimpleNamespace(cfg=cfg, catalogo=catalogo, ultimos_arquivos=list(ultimos),
                           _raizes=lambda: [str(raiz)], executar=executar, abertos=abertos)


def test_mostra_o_ultimo_achado_na_pasta(tmp_path):
    cv = tmp_path / "Curriculo_Tiago.pdf"
    cv.write_text("x")
    c = ControloPC(seguranca=SecurityManager(), sistema=SistemaFalso(),
                   ferramentas=_ferramentas(tmp_path, [str(cv)]))
    assert c.tratar("mostra na pasta") == "Abri a pasta com o Curriculo Tiago.pdf selecionado."
    assert c.sistema.explorador == [str(cv)]


def test_pasta_so_dentro_das_raizes(tmp_path):
    fora = tmp_path.parent / "segredo.txt"
    c = ControloPC(seguranca=SecurityManager(), sistema=SistemaFalso(),
                   ferramentas=_ferramentas(tmp_path / "raiz", [str(fora)]))
    assert "fora das pastas permitidas" in c.tratar("mostra na pasta")
    assert c.sistema.explorador == []
    vazio = ControloPC(sistema=SistemaFalso(), ferramentas=_ferramentas(tmp_path))
    assert vazio.tratar("mostra na pasta").startswith("Ainda não procurei")


def test_selecionar_achado_depois_da_busca(tmp_path):
    cv = tmp_path / "cv.pdf"
    cv.write_text("x")
    c = ControloPC(seguranca=SecurityManager(), sistema=SistemaFalso(),
                   ferramentas=_ferramentas(tmp_path))
    assert c.selecionar_achado(str(cv)) == " Abri a pasta com o primeiro selecionado."
    assert c.selecionar_achado(str(tmp_path / "sumiu.pdf")) == ""
    assert c.sistema.explorador == [str(cv)]


def test_ferramentas_guarda_os_caminhos_da_ultima_busca(monkeypatch):
    from adapters import arquivos
    from core.tools import NOME_ARQUIVOS, Ferramentas

    monkeypatch.setattr(arquivos, "buscar", lambda *a, **k: [
        arquivos.Arquivo(caminho=r"C:\Users\x\Documents\cv.pdf", nome="cv.pdf",
                         tamanho=1, modificado=0.0)])
    f = Ferramentas(FerramentasCfg())
    f.executar(NOME_ARQUIVOS, {"termo": "currículo"})
    assert f.ultimos_arquivos == [r"C:\Users\x\Documents\cv.pdf"]


# ------------------------------------------------------------- cadeias
class _Catalogo:
    def __init__(self, nomes):
        self.nomes = {n.lower() for n in nomes}

    def resolver(self, alvo):
        return alvo if alvo.lower() in self.nomes else None


def _ctl_cadeia(tmp_path, abrir=None, **kw):
    s = SistemaFalso(**kw)
    f = _ferramentas(tmp_path, catalogo=_Catalogo(["Spotify", "Chrome", "Tom e Jerry"]), abrir=abrir)
    return ControloPC(seguranca=SecurityManager(), sistema=s, ferramentas=f,
                      dormir=lambda _s: None), s, f


def test_cadeia_executa_por_ordem(tmp_path):
    c, s, f = _ctl_cadeia(tmp_path)
    r = c.tratar("Jarvis, abre o Spotify e baixa o volume")
    assert r == "Pronto, abri o Spotify. Volume no 30."
    assert f.abertos == ["Spotify"] and s.nivel == 30


def test_cadeia_espera_a_janela_nova_antes_de_teclar(tmp_path):
    c, s, f = _ctl_cadeia(tmp_path, foco=JanelaFoco("Bloco de notas", "Notepad", "notepad.exe"))
    chrome = JanelaFoco("Nova guia - Google Chrome", "Chrome_WidgetWin_1", "chrome.exe")
    # 1ª consulta: antes de abrir; 2ª: ainda o Bloco de notas; depois, o Chrome.
    s.focos = [s.foco, s.foco, chrome]
    r = c.tratar("abre o Chrome, abre um separador novo e aumenta o zoom")
    assert r == "Pronto, abri o Chrome. Abri um separador novo. Aumentei o zoom."
    assert s.teclas == [(si.VK_CONTROL, si.VK_T), (si.VK_CONTROL, si.VK_ADD)]


def test_cadeia_para_no_primeiro_que_falha(tmp_path):
    c, s, f = _ctl_cadeia(tmp_path, abrir=lambda alvo: {"ok": False, "texto": "Não consegui abrir: sumiu"})
    r = c.tratar("abre o Chrome e aumenta o zoom")
    assert r.startswith("Não fiz nada: em 'abre o Chrome'")
    assert s.teclas == []                        # o zoom NÃO foi para outra janela
    c2, s2, _ = _ctl_cadeia(tmp_path, foco=JanelaFoco("Word", "OpusApp", "WINWORD.EXE"))
    r2 = c2.tratar("baixa o volume, abre um separador novo e pausa a música")
    assert r2.startswith("Volume no 30. Mas parei em 'abre um separador novo'")
    assert s2.teclas == []                       # a pausa (depois da falha) não correu


def test_nome_com_e_nao_se_parte(tmp_path):
    c, s, f = _ctl_cadeia(tmp_path)
    assert c.tratar("abre o Tom e Jerry") is None        # não é cadeia: segue o fluxo normal
    c.tratar("abre o Tom e Jerry e aumenta o zoom")
    assert f.abertos == ["Tom e Jerry"]


def test_destrutivo_numa_cadeia_pede_confirmacao(tmp_path):
    c, s, f = _ctl_cadeia(tmp_path)
    r = c.tratar("pausa a música e bloqueia o PC")
    assert "bloquear o PC" in r and "Confirma?" in r
    assert s.teclas == [] and not s.bloqueado
    assert c.tratar("sim") == "Pausei. A bloquear o PC."
    assert s.bloqueado


def test_confirmacao_negada_ou_esquecida(tmp_path):
    c, s, f = _ctl_cadeia(tmp_path)
    c.tratar("aumenta o zoom e fecha este separador")
    assert c.tratar("não") == "Está bem, não fiz nada."
    assert c.tratar("sim") is None                        # já não havia nada pendente
    assert s.teclas == []
    # Esquecida: depois de 60 s, o "sim" não executa nada.
    agora = [0.0]
    c2 = ControloPC(seguranca=SecurityManager(), sistema=SistemaFalso(),
                    ferramentas=f, dormir=lambda _s: None, relogio=lambda: agora[0])
    c2.tratar("aumenta o zoom e fecha este separador")
    agora[0] = 61.0
    assert c2.tratar("sim") is None
    assert c2.sistema.teclas == []
    # Outra conversa a meio: a cadeia cai, sem executar.
    c3, s3, _ = _ctl_cadeia(tmp_path)
    c3.tratar("aumenta o zoom e fecha este separador")
    assert c3.tratar("quem pintou a Mona Lisa?") is None
    assert c3.tratar("sim") is None and s3.teclas == []


# ============================================================== orquestrador
def _assistente(tmp_path, sistema, ferramentas=None):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "resposta do modelo")
    a.ferramentas = ferramentas or _ferramentas(tmp_path)
    a.controlo_pc = ControloPC(seguranca=a.seguranca, sistema=sistema,
                               ferramentas=a.ferramentas, dormir=lambda _s: None)
    return a


def test_ordem_ao_pc_nao_vai_ao_modelo(tmp_path):
    s = SistemaFalso(volume=(40, False))
    a = _assistente(tmp_path, s)
    eventos = list(a.ask("Jarvis, um pouco mais alto"))
    assert any(e.kind == "acao" and e.text == "controlo_pc" for e in eventos)
    assert a.llm.completou is False, "o modelo não devia ter sido chamado"
    assert eventos[-1].text == "Volume no 45." and s.nivel == 45


@pytest.mark.parametrize("frase", ["volume a 30%", "próxima", "modo escuro", "pausa"])
def test_outros_detetores_nao_roubam(tmp_path, frase):
    """Contas, relógio, horário e perfis correm antes — nenhum pode engolir
    estas ordens (o "30%" não é conta; "próxima" não é aula; "modo escuro"
    não é perfil)."""
    a = _assistente(tmp_path, SistemaFalso())
    eventos = list(a.ask(frase))
    assert any(e.kind == "acao" and e.text == "controlo_pc" for e in eventos), frase


def test_o_que_diz_este_erro_vai_a_tela_com_a_instrucao(tmp_path):
    class LLMQueGrava:
        limite_tokens = 0

        def stream(self, mensagens, stop_flag=None):
            self.mensagens = mensagens
            yield "Falta a internet."

    f = _ferramentas(tmp_path)
    f.executar = lambda nome, args: ({"ok": True, "texto": "ERR_INTERNET_DISCONNECTED", "linhas": 1}
                                     if nome == NOME_TELA else {"ok": False})
    a = _assistente(tmp_path, SistemaFalso(), ferramentas=f)
    a.llm = LLMQueGrava()
    list(a.ask("o que diz este erro?"))
    pergunta = a.llm.mensagens[-1]["content"]
    assert "ERR_INTERNET_DISCONNECTED" in pergunta and "o que fazer" in pergunta


def test_em_aula_so_dirigido_pelo_nome(tmp_path):
    s = SistemaFalso(volume=(40, False))
    a = _assistente(tmp_path, s)
    a.aula.ativa = True
    list(a.ask("baixa o volume"))
    assert s.nivel == 40                          # dito à turma: não é ordem
    list(a.ask("Jarvis, baixa o volume"))
    assert s.nivel == 30


# ============================================================== rede de proteção
def test_o_sistema_real_esta_proibido_nos_testes():
    """O conftest troca os efeitos reais por "proibido": volume e mudo
    falham (e o Sistema diz False), teclas e Explorador levantam."""
    real = si.Sistema()
    assert real.definir_volume(30) is False
    assert real.definir_mudo(True) is False
    with pytest.raises(AssertionError):
        real.teclar(si.VK_MEDIA_NEXT)
    with pytest.raises(AssertionError):
        real.mostrar_no_explorador(r"C:\x.pdf")
    with pytest.raises(AssertionError):
        real.abrir_uri(cp.URI_CAMERA)


def test_eventos_de_teclas_modificadores_por_fora():
    """Ctrl desce primeiro e sobe por último; Page Down vai como estendida."""
    ev = si._eventos([si.VK_CONTROL, si.VK_T])
    assert [(e.u.ki.wVk, bool(e.u.ki.dwFlags & si.KEYEVENTF_KEYUP)) for e in ev] == [
        (si.VK_CONTROL, False), (si.VK_T, False), (si.VK_T, True), (si.VK_CONTROL, True)]
    (desce, sobe) = si._eventos([si.VK_NEXT])
    assert desce.u.ki.dwFlags & si.KEYEVENTF_EXTENDEDKEY
