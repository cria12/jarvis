"""A pílula: a máquina de estados, as peças puras e o lançamento.

Nenhuma janela Tk e nenhuma rede: a máquina recebe os eventos à mão com um
relógio falso, o lançamento usa um Popen dublê, e o cliente WebSocket lê de
um `connect` dublê. O que se decide aqui é sobretudo o que a pílula NÃO faz:
não mostra o histórico reenviado ao ligar, não anuncia a música que já
tocava, não dança enquanto fala, não se esconde de um lembrete.
"""
from __future__ import annotations

import queue
import random

import pytest

from interfaces import pilula
from interfaces.pilula_estado import (JANELA_HISTORICO_S, LEMBRETE_S,
                                      MUSICA_ESPREITAR_S, PAUSA_PARA_ATRAVESSAR_S,
                                      TEXTO_OUVIDO_S, VOZ_RECENTE_S, MaquinaPilula,
                                      Piscador, Visual, cobre_monitor, cor_chave,
                                      deslocamento_rolar, duracao_do_texto,
                                      e_agradecimento, ler_titulo_spotify, misturar,
                                      olhar_para_os_lados, resumir_para_pilula,
                                      texto_do_lembrete)


class Relogio:
    def __init__(self, t: float = 100.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def andar(self, s: float) -> None:
        self.t += s


@pytest.fixture
def rel():
    return Relogio()


@pytest.fixture
def maq(rel):
    """Máquina já ligada, com a janela do histórico vencida e à escuta."""
    m = MaquinaPilula(relogio=rel)
    m.ligou()
    rel.andar(JANELA_HISTORICO_S + 0.1)
    m.receber({"tipo": "estado", "estado": "ouvindo"})
    return m


# ------------------------------------------------------------ estados
def test_sem_servidor_dorme(rel):
    m = MaquinaPilula(relogio=rel)
    assert m.quadro().visual == Visual.DORMINDO
    m.receber({"tipo": "estado", "estado": "falando"})
    assert m.quadro().visual == Visual.DORMINDO


def test_ouvindo_do_servidor_sem_fala_e_repouso(maq):
    """O VAD está à escuta o dia todo; ondas só com fala de verdade."""
    q = maq.quadro()
    assert q.visual == Visual.REPOUSO and not q.expandida


def test_voz_detectada_mostra_barras_e_apaga_se(maq, rel):
    maq.receber({"tipo": "voz_detectada"})
    q = maq.quadro()
    assert q.visual == Visual.OUVINDO and q.nivel == pytest.approx(1.0)
    rel.andar(VOZ_RECENTE_S / 2)
    assert 0 < maq.quadro().nivel < 1
    rel.andar(VOZ_RECENTE_S)
    assert maq.quadro().visual == Visual.REPOUSO


def test_turno_completo(maq, rel):
    maq.receber({"tipo": "estado", "estado": "processando"})
    maq.receber({"tipo": "transcricao", "texto": "Que horas são?", "origem": "voz"})
    q = maq.quadro()
    assert q.visual == Visual.PENSANDO
    assert (q.texto, q.tipo_texto) == ("Que horas são?", "ouvido")

    maq.receber({"tipo": "estado", "estado": "falando"})
    maq.receber({"tipo": "frase", "texto": "São três e vinte."})
    q = maq.quadro()
    assert q.visual == Visual.FALANDO
    assert (q.texto, q.tipo_texto) == ("São três e vinte.", "resposta")

    maq.receber({"tipo": "resposta", "texto": "São três e vinte."})
    maq.receber({"tipo": "estado", "estado": "ouvindo"})
    q = maq.quadro()
    assert q.visual == Visual.REPOUSO and q.texto == "São três e vinte."
    rel.andar(duracao_do_texto("São três e vinte.") + 0.1)
    assert maq.quadro().texto == ""


def test_texto_ouvido_fica_uns_segundos(maq, rel):
    maq.receber({"tipo": "transcricao", "texto": "abre o chrome"})
    assert maq.quadro().texto == "abre o chrome"
    rel.andar(TEXTO_OUVIDO_S + 0.1)
    assert maq.quadro().texto == ""


def test_historico_reenviado_ao_ligar_e_ignorado(rel):
    """O /ws manda as últimas transcrições a quem liga; a pílula não as
    repete — mas o estado atual vale logo."""
    m = MaquinaPilula(relogio=rel)
    m.ligou()
    m.receber({"tipo": "estado", "estado": "ouvindo"})
    m.receber({"tipo": "transcricao", "texto": "pergunta de há uma hora"})
    m.receber({"tipo": "resposta", "texto": "resposta velha"})
    q = m.quadro()
    assert q.visual == Visual.REPOUSO and q.texto == ""
    rel.andar(JANELA_HISTORICO_S + 0.1)
    m.receber({"tipo": "transcricao", "texto": "pergunta nova"})
    assert m.quadro().texto == "pergunta nova"


def test_obrigado_da_olhos_de_coracao(maq, rel):
    maq.receber({"tipo": "transcricao", "texto": "Muito obrigado, Jarvis!"})
    q = maq.quadro()
    assert q.visual == Visual.FELIZ and q.olhos_coracao
    rel.andar(5)
    assert maq.quadro().visual == Visual.REPOUSO


@pytest.mark.parametrize("frase", ["obrigada", "Valeu!", "brigadão", "obg jarvis",
                                   "OBRIGADO"])
def test_agradecimentos(frase):
    assert e_agradecimento(frase)


@pytest.mark.parametrize("frase", ["é obrigatório?", "abre o valeuzinho", "que horas são"])
def test_nao_agradecimentos(frase):
    assert not e_agradecimento(frase)


def test_acao_ok_e_sorriso_curto_sem_coracao(maq, rel):
    maq.receber({"tipo": "acao_ok", "texto": "abri o Spotify"})
    q = maq.quadro()
    assert q.visual == Visual.FELIZ and not q.olhos_coracao
    rel.andar(2)
    assert maq.quadro().visual == Visual.REPOUSO


def test_acao_ok_nao_corta_o_coracao(maq):
    maq.receber({"tipo": "transcricao", "texto": "valeu"})
    maq.receber({"tipo": "acao_ok", "texto": "feito"})
    assert maq.quadro().olhos_coracao


def test_lembrete_vira_cartao_que_pulsa(maq, rel):
    maq.receber({"tipo": "transcricao", "texto": "lembrete: tomar o remédio",
                 "origem": "texto"})
    q = maq.quadro()
    assert q.visual == Visual.LEMBRETE and q.pulsar
    assert q.cartao == "Lembrete" and q.texto == "tomar o remédio"
    # Não é uma pergunta do dono: não aparece como "ouvido".
    rel.andar(LEMBRETE_S + 0.1)
    assert maq.quadro().texto == ""


def test_lembrete_ganha_a_pensar(maq):
    maq.receber({"tipo": "transcricao", "texto": "lembrete: reunião"})
    maq.receber({"tipo": "estado", "estado": "processando"})
    assert maq.quadro().visual == Visual.LEMBRETE


def test_texto_do_lembrete():
    assert texto_do_lembrete("lembrete: ligar ao pai") == "ligar ao pai"
    assert texto_do_lembrete("Lembrete:") == "lembrete"
    assert texto_do_lembrete("que lembretes tenho?") is None


def test_erro_e_breve(maq, rel):
    maq.receber({"tipo": "erro", "texto": "Ollama fora"})
    assert maq.quadro().visual == Visual.ERRO
    rel.andar(3)
    assert maq.quadro().visual == Visual.REPOUSO


def test_interrompido_apaga_a_frase(maq):
    maq.receber({"tipo": "estado", "estado": "falando"})
    maq.receber({"tipo": "frase", "texto": "uma frase longa"})
    maq.receber({"tipo": "interrompido", "origem": "voz"})
    assert maq.quadro().texto == ""


def test_queda_do_servidor_limpa_tudo(maq):
    maq.receber({"tipo": "transcricao", "texto": "olá"})
    maq.desligou()
    q = maq.quadro()
    assert q.visual == Visual.DORMINDO and q.texto == ""
    maq.ligou()
    maq.receber({"tipo": "estado", "estado": "ouvindo"})
    assert maq.quadro().texto == ""


def test_desligando_dorme(maq):
    maq.receber({"tipo": "desligando"})
    assert maq.quadro().visual == Visual.DORMINDO


def test_mudo_e_comando_do_menu(maq):
    assert maq.comando_mudo() == {"cmd": "mutar"}
    maq.receber({"tipo": "estado", "estado": "mudo"})
    assert maq.quadro().visual == Visual.MUDO
    # "alternar" num turno em curso interromperia; aqui só sai do mudo.
    assert maq.comando_mudo() == {"cmd": "alternar"}


def test_eventos_estranhos_nao_rebentam(maq):
    for ev in (None, "texto", {}, {"tipo": "metricas", "dados": {}},
               {"tipo": "transcricao", "texto": None}):
        maq.receber(ev)
    assert maq.quadro().visual == Visual.REPOUSO


# ------------------------------------------------------------ menu/cliques
def test_esconder_uma_hora(maq, rel):
    maq.esconder(3600)
    assert maq.quadro().escondida
    rel.andar(3601)
    assert not maq.quadro().escondida


def test_cliques_atravessam_em_repouso_ate_o_rato_pousar(maq, rel):
    assert maq.deve_atravessar(False)
    assert maq.deve_atravessar(True)                 # clique de passagem
    rel.andar(PAUSA_PARA_ATRAVESSAR_S + 0.05)
    assert not maq.deve_atravessar(True)             # pousou: acorda
    assert maq.deve_atravessar(False)                # saiu: volta a atravessar


def test_ocupada_e_sempre_clicavel(maq):
    maq.receber({"tipo": "estado", "estado": "falando"})
    assert not maq.deve_atravessar(False)


def test_atravessar_desligado_no_config(rel):
    m = MaquinaPilula(relogio=rel, atravessar_cliques=False)
    assert not m.deve_atravessar(False)


# ------------------------------------------------------------ ecrã inteiro
def test_ecra_inteiro_esconde_e_volta(maq):
    maq.definir_ecra_inteiro(True)
    assert maq.quadro().escondida
    maq.receber({"tipo": "estado", "estado": "falando"})
    assert maq.quadro().escondida
    maq.definir_ecra_inteiro(False)
    assert not maq.quadro().escondida


def test_lembrete_aparece_mesmo_em_ecra_inteiro(maq):
    maq.definir_ecra_inteiro(True)
    maq.receber({"tipo": "transcricao", "texto": "lembrete: tirar o bolo"})
    assert not maq.quadro().escondida


def test_ecra_inteiro_desligado_no_config(rel):
    m = MaquinaPilula(relogio=rel, esconder_em_ecra_inteiro=False)
    m.definir_ecra_inteiro(True)
    assert not m.quadro().escondida


def test_cobre_monitor():
    mon = (0, 0, 1920, 1080)
    assert cobre_monitor((0, 0, 1920, 1080), mon, tem_moldura=False)
    # Maximizada com barra de tarefas escondida também cobre — mas tem moldura.
    assert not cobre_monitor((-8, -8, 1928, 1088), mon, tem_moldura=True)
    assert not cobre_monitor((0, 0, 1920, 1040), mon, tem_moldura=False)
    # Ecrã inteiro no OUTRO monitor não conta.
    assert not cobre_monitor((1920, 0, 3840, 1080), mon, tem_moldura=False)
    assert not cobre_monitor((0, 0, 10, 10), (0, 0, 0, 0), tem_moldura=False)


# ------------------------------------------------------------ música
def test_titulo_do_spotify():
    assert ler_titulo_spotify("Daft Punk - Get Lucky") == ("Daft Punk", "Get Lucky")
    assert ler_titulo_spotify("The Beatles - Let It Be - Remastered 2009") == (
        "The Beatles", "Let It Be - Remastered 2009")
    for parado in ("Spotify", "Spotify Premium", "spotify free", "", None, "Sem traço"):
        assert ler_titulo_spotify(parado) is None


def test_primeira_leitura_nao_espreita(maq):
    """A pílula a arrancar não anuncia a música que já tocava."""
    maq.musica("Daft Punk - Get Lucky")
    q = maq.quadro()
    assert q.visual == Visual.REPOUSO and q.danca


def test_musica_nova_espreita_e_volta(maq, rel):
    maq.musica("Spotify Premium")
    maq.musica("Daft Punk - Get Lucky")
    q = maq.quadro()
    assert q.visual == Visual.MUSICA and q.tipo_texto == "musica"
    assert "Get Lucky" in q.texto and "Daft Punk" in q.texto and q.danca
    rel.andar(MUSICA_ESPREITAR_S + 0.1)
    assert maq.quadro().visual == Visual.REPOUSO


def test_pausa_e_retoma_da_mesma_faixa_nao_espreita(maq):
    maq.musica("A - B")
    maq.musica("Spotify")
    assert not maq.quadro().danca
    maq.musica("A - B")
    assert maq.quadro().visual == Visual.REPOUSO


def test_fechar_o_spotify_para_a_danca(maq):
    maq.musica("Spotify")
    maq.musica("A - B")
    maq.musica(None)
    q = maq.quadro()
    assert q.visual == Visual.REPOUSO and not q.danca


def test_nao_danca_enquanto_fala_nem_espreita_por_cima(maq):
    maq.musica("Spotify")
    maq.receber({"tipo": "estado", "estado": "falando"})
    maq.musica("A - B")
    q = maq.quadro()
    assert q.visual == Visual.FALANDO and not q.danca


def test_musica_desligada_no_config(rel):
    m = MaquinaPilula(relogio=rel, musica=False)
    m.ligou()
    m.musica("Spotify")
    m.musica("A - B")
    assert not m.quadro().danca and m.quadro().visual != Visual.MUSICA


# ------------------------------------------------------------ acessórios
def test_acessorio_vai_no_quadro(rel):
    m = MaquinaPilula(relogio=rel, acessorio="laco")
    assert m.quadro().acessorio == "laco"
    m.ligou()
    assert m.quadro().acessorio == "laco"


def test_acessorio_desconhecido_e_ignorado(rel):
    assert MaquinaPilula(relogio=rel, acessorio="chapeu").quadro().acessorio == ""


# ------------------------------------------------------------ peças puras
def test_resumir_para_pilula():
    assert resumir_para_pilula("**Olá**\n\n  mundo 😊") == "Olá mundo"
    longo = "Primeira frase curta. " + "palavra " * 40
    assert resumir_para_pilula(longo, 60) == "Primeira frase curta."
    sem_ponto = "palavra " * 40
    r = resumir_para_pilula(sem_ponto, 50)
    assert r.endswith("…") and len(r) <= 51 and "palavr…" not in r


def test_duracao_do_texto_tem_chao_e_teto():
    assert duracao_do_texto("ok") == pytest.approx(3.5)
    assert duracao_do_texto("x" * 1000) == pytest.approx(9.0)


def test_rolar():
    assert deslocamento_rolar(100, 200, 5.0) == 0.0          # cabe: parado
    assert deslocamento_rolar(300, 200, 0.5) == 0.0          # pausa inicial
    meio = deslocamento_rolar(300, 200, 0.9 + 1.0, velocidade=50)
    assert meio == pytest.approx(50)
    fim = deslocamento_rolar(300, 200, 0.9 + 2.0 + 0.1, velocidade=50)
    assert fim == pytest.approx(100)


def test_piscador_pisca_a_intervalos_aleatorios():
    p = Piscador(rng=random.Random(7), agora=0.0)
    fechos = []
    t = 0.0
    while t < 30:
        fechos.append((t, p.fechado(t)))
        t += 0.02
    assert all(0.0 <= f <= 1.0 for _, f in fechos)
    inicios = [t for (t, f), (_, ant) in zip(fechos[1:], fechos) if f > 0 and ant == 0]
    assert len(inicios) >= 5
    intervalos = {round(b - a, 1) for a, b in zip(inicios, inicios[1:])}
    assert len(intervalos) > 2                       # não é um metrónomo


def test_olhar_para_os_lados_tem_limites():
    valores = [olhar_para_os_lados(t / 10, 3.0) for t in range(100)]
    assert max(valores) == pytest.approx(3.0) and min(valores) == pytest.approx(-3.0)


def test_cores():
    assert misturar("#000000", "#ffffff", 0.5) == "#808080"
    assert misturar("#fff", "#000", 0) == "#ffffff"
    chave = cor_chave(["#010203", "#FFFFFF"])
    assert chave.lower() != "#010203"
    assert cor_chave(["#000000"]) == "#010203"


# ------------------------------------------------------------ config
def test_config_padrao_e_validacao():
    from pydantic import ValidationError

    from core.config import PilulaCfg, load_config

    c = PilulaCfg()
    assert (c.habilitada, c.cor_pilula, c.cor_olhos, c.posicao) == (
        True, "#000000", "#FFFFFF", "topo")
    assert PilulaCfg(opacidade=0.05).opacidade == 0.3
    assert PilulaCfg(acessorio="Oculos_Sol").acessorio == "oculos_sol"
    for errado in ({"cor_olhos": "branco"}, {"posicao": "meio"}, {"acessorio": "chapeu"}):
        with pytest.raises(ValidationError):
            PilulaCfg(**errado)
    assert load_config().pilula.cor_pilula == "#000000"


# ------------------------------------------------------------ lançamento
class Cfg:
    def __init__(self, habilitada=True, audio=True):
        from core.config import PilulaCfg

        self.pilula = PilulaCfg(habilitada=habilitada)
        self.audio = type("A", (), {"habilitado": audio})()


class PopenDuble:
    def __init__(self):
        self.chamadas = []

    def __call__(self, cmd, **kw):
        self.chamadas.append((cmd, kw))
        return "processo"


def test_lancar_sem_consola_com_o_pid_do_servidor():
    import os
    import subprocess

    popen = PopenDuble()
    assert pilula.lancar(Cfg(), 8765, popen=popen, plataforma="win32") == "processo"
    cmd, kw = popen.chamadas[0]
    assert cmd[1:3] == ["-m", "interfaces.pilula"]
    assert cmd[cmd.index("--porta") + 1] == "8765"
    assert cmd[cmd.index("--pai") + 1] == str(os.getpid())
    assert kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert kw["stdout"] == subprocess.DEVNULL


@pytest.mark.parametrize("cfg,plataforma", [
    (Cfg(habilitada=False), "win32"),
    (Cfg(audio=False), "win32"),            # VPS: ninguém para a ver
    (object(), "win32"),                    # config sem a secção
])
def test_lancar_nao_lanca(cfg, plataforma):
    popen = PopenDuble()
    assert pilula.lancar(cfg, 8765, popen=popen, plataforma=plataforma) is None
    assert popen.chamadas == []


def test_linux_sem_tk_nao_lanca(monkeypatch, tmp_path):
    """No Linux a pílula precisa do Tk em ~/.local/tk-8.6.16; sem ele, nada."""
    monkeypatch.setattr(pilula.Path, "home", staticmethod(lambda: tmp_path))
    popen = PopenDuble()
    assert pilula.lancar(Cfg(), 8765, popen=popen, plataforma="linux") is None
    assert popen.chamadas == []


def test_linux_com_tk_lanca_com_tk_library(monkeypatch, tmp_path):
    tk = tmp_path / ".local" / "tk-8.6.16" / "lib" / "tk8.6"
    tk.mkdir(parents=True)
    monkeypatch.setattr(pilula.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.delenv("TK_LIBRARY", raising=False)
    popen = PopenDuble()
    assert pilula.lancar(Cfg(), 8765, popen=popen, plataforma="linux") == "processo"
    _, kw = popen.chamadas[0]
    assert kw["env"]["TK_LIBRARY"] == str(tk)


def test_lancar_que_falha_nao_rebenta(monkeypatch):
    monkeypatch.setattr(pilula, "registar", lambda *_: None)

    def explode(*_a, **_k):
        raise OSError("sem python")

    assert pilula.lancar(Cfg(), popen=explode, plataforma="win32") is None


def test_parar():
    pilula.parar(None)

    class Proc:
        pid = -12345
        terminado = False

        def terminate(self):
            self.terminado = True

        def wait(self, timeout=None):
            return 0

    p = Proc()
    pilula.parar(p)
    assert p.terminado


def test_app_lanca_a_pilula_sem_rebentar(monkeypatch):
    from interfaces import app as app_mod

    monkeypatch.setattr(app_mod, "_pilula", None)
    monkeypatch.setattr(pilula, "lancar", lambda cfg, porta: (_ for _ in ()).throw(
        RuntimeError("x")))
    app_mod._lancar_pilula(8765)                  # não levanta
    assert app_mod._pilula is None
    monkeypatch.setattr(pilula, "lancar", lambda cfg, porta: "proc")
    app_mod._lancar_pilula(8765)
    assert app_mod._pilula == "proc"


# ------------------------------------------------------------ cliente
def test_cliente_entrega_eventos_e_avisa_queda(monkeypatch):
    import json

    import websockets.sync.client as wsc

    fila: queue.Queue = queue.Queue()
    cliente = pilula.ClienteEventos(8765, fila)
    monkeypatch.setattr(pilula.ClienteEventos, "ESPERAS_S", (0,))
    urls = []

    class Conexao:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            yield json.dumps({"tipo": "estado", "estado": "ouvindo"})
            yield json.dumps({"tipo": "metricas", "dados": {}})   # a pílula não quer
            yield "isto não é json"
            yield json.dumps({"tipo": "transcricao", "texto": "olá"})

    def connect(url, **kw):
        urls.append((url, kw))
        if len(urls) == 1:
            return Conexao()
        cliente._parar.set()
        raise OSError("servidor em baixo")

    monkeypatch.setattr(wsc, "connect", connect)
    cliente._correr()
    itens = []
    while not fila.empty():
        itens.append(fila.get_nowait())
    assert itens == [("ligou", None),
                     ("evento", {"tipo": "estado", "estado": "ouvindo"}),
                     ("evento", {"tipo": "transcricao", "texto": "olá"}),
                     ("desligou", None)]
    assert urls[0][0] == "ws://127.0.0.1:8765/ws"
    assert urls[0][1]["proxy"] is None
    assert cliente.enviar({"cmd": "mutar"}) is False    # sem ligação, não finge


def test_pai_vivo():
    import os

    assert pilula.pai_vivo(0)
    assert pilula.pai_vivo(os.getpid())


def test_com_musica_a_tocar_poe_os_auscultadores_e_tira_os_depois():
    """23/10: "não muda a animação para um fone" — o Tiago esperava os
    auscultadores com o Spotify a tocar."""
    from interfaces.pilula_estado import MaquinaPilula

    m = MaquinaPilula(relogio=lambda: 100.0, acessorio="oculos")
    m._a_tocar = True
    assert m.quadro(100.0).acessorio == "auscultadores"
    m._a_tocar = False
    assert m.quadro(100.0).acessorio == "oculos"
    sem = MaquinaPilula(relogio=lambda: 100.0, acessorio_musica="")
    sem._a_tocar = True
    assert sem.quadro(100.0).acessorio == ""


def test_o_servidor_relanca_a_pilula_que_cai_mas_nao_a_fechada_pelo_menu(monkeypatch):
    """23/10: a pílula sumiu a meio da tarde e não voltou."""
    import interfaces.app as app_mod
    from interfaces import pilula

    class Proc:
        def __init__(self, codigo):
            self.codigo = codigo

        def poll(self):
            return self.codigo

    lancadas = []
    monkeypatch.setattr(app_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(pilula, "lancar", lambda cfg, porta: lancadas.append(porta) or Proc(0))
    monkeypatch.setattr(app_mod, "_pilula", Proc(1))          # caiu
    app_mod._vigiar_pilula(8765)
    assert lancadas == [8765]                                   # relançada; depois saiu pelo menu
    monkeypatch.setattr(app_mod, "_pilula", Proc(0))
    lancadas.clear()
    app_mod._vigiar_pilula(8765)
    assert lancadas == []


# ------------------------------------------------- janela de seguimento
def test_janela_de_seguimento_fica_a_ouvir_e_acaba(maq, rel):
    """Depois de responder, o JARVIS ouve sem o nome: a pílula mostra-o."""
    maq.receber({"tipo": "seguimento", "ativo": True, "segundos": 8})
    assert maq.quadro().visual == Visual.OUVINDO
    rel.andar(7.5)
    assert maq.quadro().visual == Visual.OUVINDO
    rel.andar(1.0)
    assert maq.quadro().visual == Visual.REPOUSO


def test_janela_de_seguimento_fecha_com_o_aviso_ou_com_um_turno(maq, rel):
    maq.receber({"tipo": "seguimento", "ativo": True, "segundos": 8})
    maq.receber({"tipo": "seguimento", "ativo": False})
    assert maq.quadro().visual == Visual.REPOUSO
    maq.receber({"tipo": "seguimento", "ativo": True, "segundos": 8})
    maq.receber({"tipo": "estado", "estado": "processando"})
    maq.receber({"tipo": "estado", "estado": "ouvindo"})
    assert maq.quadro().visual == Visual.REPOUSO, "a janela já serviu"


# ------------------------------------------------------------ sessão multimédia
from datetime import date  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from interfaces.pilula_estado import (CARTAO_PENDENTE_S, CARTAO_S,  # noqa: E402
                                      CONFETTIS_CADA_S, CONFETTIS_S, CONTROLOS_GRACA_S,
                                      relogio_foco, visual_da_epoca)


def _faixa(titulo="Get Lucky", artista="Daft Punk", a_tocar=True, pos=60.0, dur=240.0):
    return SimpleNamespace(titulo=titulo, artista=artista, a_tocar=a_tocar,
                           posicao_s=pos, duracao_s=dur)


def test_qualquer_leitor_espreita_e_danca(maq):
    """A sessão multimédia (YouTube, Reprodutor...) faz o mesmo que o título
    do Spotify fazia: a primeira leitura não espreita, a faixa nova sim."""
    maq.media(_faixa("Lo-fi", "Lofi Girl"))
    assert maq.quadro().visual == Visual.REPOUSO and maq.quadro().danca
    maq.media(_faixa())
    q = maq.quadro()
    assert q.visual == Visual.MUSICA and q.texto == "♪ Get Lucky — Daft Punk"
    assert q.acessorio == "auscultadores"


def test_pausa_pela_sessao_tira_a_danca_e_retomar_nao_espreita(maq):
    maq.media(_faixa())
    maq.media(_faixa(a_tocar=False))
    q = maq.quadro()
    assert not q.danca and q.acessorio == "" and maq.faixa == ("Daft Punk", "Get Lucky")
    maq.media(_faixa())
    assert maq.quadro().visual == Visual.REPOUSO


def test_faixa_nova_em_pausa_espreita_quando_comeca_a_tocar(maq):
    maq.media(_faixa())
    maq.media(_faixa("Instant Crush", a_tocar=False))
    assert maq.quadro().visual == Visual.REPOUSO
    maq.media(_faixa("Instant Crush"))
    assert maq.quadro().visual == Visual.MUSICA


def test_sem_artista_espreita_so_com_o_titulo(maq):
    maq.media(None)
    maq.media(_faixa("aula 3", ""))
    assert maq.quadro().texto == "♪ aula 3"


def test_sessao_que_some_para_tudo(maq):
    maq.media(_faixa())
    maq.media(None)
    assert not maq.quadro().danca and maq.faixa is None


def test_progresso_anda_sozinho_e_para_na_pausa(maq, rel):
    maq.media(_faixa(pos=60.0, dur=240.0))
    assert maq.progresso() == pytest.approx(0.25)
    rel.andar(60)
    assert maq.progresso() == pytest.approx(0.5)
    rel.andar(1000)
    assert maq.progresso() == 1.0                      # com teto
    maq.media(_faixa(a_tocar=False, pos=120.0))
    rel.andar(30)
    assert maq.progresso() == pytest.approx(0.5)
    maq.media(_faixa(dur=None))
    assert maq.progresso() is None                     # um direto não tem fim
    maq.musica("Daft Punk - Get Lucky")
    assert maq.progresso() is None                     # o título não sabe a posição


def test_progresso_vai_no_quadro_da_espreitadela(maq):
    maq.media(None)
    maq.media(_faixa(pos=120.0, dur=240.0))
    assert maq.quadro().progresso == pytest.approx(0.5)


# ------------------------------------------------------------ ⏮ ⏯ ⏭
def test_controlos_com_o_rato_pousado(maq, rel):
    maq.media(_faixa())
    maq.deve_atravessar(True)
    assert not maq.quadro().controlos                  # de passagem: ainda não
    rel.andar(PAUSA_PARA_ATRAVESSAR_S + 0.05)
    q = maq.quadro()
    assert q.controlos and q.visual == Visual.MUSICA and q.a_tocar
    assert q.texto == "Get Lucky — Daft Punk" and q.progresso is not None
    # Com os botões à vista, o clique tem de lhes chegar.
    assert not maq.deve_atravessar(True)
    maq.deve_atravessar(False)                         # o rato saiu
    assert maq.quadro().controlos                      # ainda um instante
    rel.andar(CONTROLOS_GRACA_S + 0.05)
    assert not maq.quadro().controlos
    assert maq.deve_atravessar(False)


def test_controlos_em_pausa_mostram_o_play(maq, rel):
    maq.media(_faixa(a_tocar=False))
    maq.deve_atravessar(True)
    rel.andar(PAUSA_PARA_ATRAVESSAR_S + 0.05)
    q = maq.quadro()
    assert q.controlos and not q.a_tocar


def test_sem_musica_nao_ha_controlos(maq, rel):
    maq.deve_atravessar(True)
    rel.andar(2)
    assert not maq.quadro().controlos
    m = MaquinaPilula(relogio=rel, musica=False)
    m.ligou()
    m.media(_faixa())
    m.deve_atravessar(True)
    rel.andar(2)
    assert not m.quadro().controlos


def test_controlos_nao_tapam_a_fala(maq, rel):
    maq.media(_faixa())
    maq.deve_atravessar(True)
    rel.andar(1)
    maq.receber({"tipo": "estado", "estado": "falando"})
    assert maq.quadro().visual == Visual.FALANDO


def test_sem_atravessar_os_controlos_aparecem_logo(rel):
    m = MaquinaPilula(relogio=rel, atravessar_cliques=False)
    m.ligou()
    rel.andar(JANELA_HISTORICO_S + 0.1)
    m.media(_faixa())
    m.deve_atravessar(True)
    assert m.quadro().controlos


# ------------------------------------------------------------ foco
FOCO = {"tipo": "foco", "evento": "iniciar", "ativo": True, "pausado": False,
        "minutos": 25, "tema": "relatório", "restante_s": 1500.0}


def test_relogio_do_foco():
    assert relogio_foco(1500) == "25:00"
    assert relogio_foco(1499.2) == "25:00"             # para cima
    assert relogio_foco(0.4) == "0:01"
    assert relogio_foco(0) == "0:00"
    assert relogio_foco(3900) == "1:05:00"


def test_foco_a_comecar_mostra_o_cartao_e_depois_o_tempo_a_descer(maq, rel):
    maq.receber(dict(FOCO))
    q = maq.quadro()
    assert q.visual == Visual.CARTAO and q.cartao == "Foco" and q.destaque == "foco"
    assert q.texto == "relatório · 25:00"
    rel.andar(CARTAO_S + 0.5)
    q = maq.quadro()
    assert q.visual == Visual.REPOUSO and q.tipo_texto == "foco"
    assert q.texto == "relatório · 24:55"
    rel.andar(55)
    assert maq.quadro().texto == "relatório · 24:00"


def test_foco_em_pausa_nao_desce(maq, rel):
    maq.receber(dict(FOCO, evento="pausar", pausado=True, restante_s=600.0))
    rel.andar(120)
    assert maq.quadro().texto == "Foco em pausa · 10:00"
    assert maq.quadro().visual == Visual.REPOUSO        # pausar não faz cartão


def test_foco_cancelado_some_e_o_fim_avisa(maq, rel):
    maq.receber(dict(FOCO))
    maq.receber({"tipo": "foco", "evento": "cancelar", "ativo": False})
    assert maq.quadro().visual == Visual.REPOUSO and not maq.quadro().texto
    maq.receber(dict(FOCO))
    maq.receber({"tipo": "foco", "evento": "fim", "ativo": False})
    q = maq.quadro()
    assert q.visual == Visual.LEMBRETE and q.cartao == "Foco" and q.pulsar
    rel.andar(LEMBRETE_S + 0.1)
    assert maq.quadro().visual == Visual.REPOUSO


def test_foco_vale_na_janela_do_historico(rel):
    """Uma pílula relançada a meio de um foco: o /ws reenvia-o logo ao
    ligar, e isso é estado, não um texto velho."""
    m = MaquinaPilula(relogio=rel)
    m.ligou()
    m.receber(dict(FOCO, evento="estado", restante_s=600.0))
    rel.andar(JANELA_HISTORICO_S + 0.1)
    q = m.quadro()
    assert q.visual == Visual.REPOUSO and "9:59" in q.texto


def test_resposta_ganha_ao_relogio_do_foco_e_a_musica_espreita_por_cima(maq, rel):
    maq.receber(dict(FOCO))
    rel.andar(CARTAO_S + 0.1)
    maq.receber({"tipo": "resposta", "texto": "São três e vinte."})
    assert maq.quadro().texto == "São três e vinte."
    rel.andar(10)
    maq.media(None)
    maq.media(_faixa())
    assert maq.quadro().visual == Visual.MUSICA


def test_servidor_caido_esquece_o_foco(maq):
    maq.receber(dict(FOCO))
    maq.desligou()
    maq.ligou()
    assert maq.foco_restante() is None


# ------------------------------------------------------------ cartões de lista e nota
def _acao(ferramenta, acao="adicionar", lista="compras"):
    return {"tipo": "acao", "ferramenta": ferramenta,
            "argumentos": {"argumentos": {"acao": acao, "lista": lista}}}


def test_tarefa_acrescentada_mostra_um_cartao_breve(maq, rel):
    maq.receber(_acao("lista", lista="tarefas"))
    maq.receber({"tipo": "resposta", "texto": "Coloquei ligar ao banco na lista de tarefas."})
    q = maq.quadro()
    assert q.visual == Visual.CARTAO and q.cartao == "Tarefas" and q.destaque == "tarefa"
    assert "ligar ao banco" in q.texto
    rel.andar(CARTAO_S + 0.1)
    q = maq.quadro()
    assert q.visual == Visual.REPOUSO and not q.texto   # não se repete na pílula


def test_cartao_da_lista_e_da_nota(maq):
    maq.receber(_acao("lista"))
    maq.receber({"tipo": "resposta", "texto": "Coloquei leite na lista de compras."})
    assert maq.quadro().cartao == "Lista de compras"
    maq.receber(_acao("nota", lista="notas"))
    maq.receber({"tipo": "resposta", "texto": "Anotado: comprar pilhas."})
    assert maq.quadro().cartao == "Nota"


def test_mostrar_a_lista_nao_faz_cartao(maq):
    maq.receber(_acao("lista", acao="mostrar"))
    maq.receber({"tipo": "resposta", "texto": "Na lista de compras: leite."})
    q = maq.quadro()
    assert q.visual == Visual.REPOUSO and q.tipo_texto == "resposta"


def test_cartao_pendente_vence(maq, rel):
    maq.receber(_acao("lista"))
    rel.andar(CARTAO_PENDENTE_S + 1)
    maq.receber({"tipo": "resposta", "texto": "Outra coisa."})
    assert maq.quadro().visual == Visual.REPOUSO


def test_abrir_um_programa_nao_faz_cartao(maq):
    maq.receber({"tipo": "acao", "ferramenta": "abrir_app",
                 "argumentos": {"argumentos": {"alvo": "Spotify"}}})
    maq.receber({"tipo": "resposta", "texto": "A abrir o Spotify."})
    assert maq.quadro().visual == Visual.REPOUSO


# ------------------------------------------------------------ visuais da época
@pytest.mark.parametrize("dia,aniversario,epoca", [
    (date(2026, 12, 1), "", "gorro"),
    (date(2026, 12, 24), "", "gorro"),
    (date(2026, 12, 31), "", "confettis"),
    (date(2027, 1, 1), "", "confettis"),
    (date(2027, 1, 2), "", ""),
    (date(2026, 10, 31), "", "abobora"),
    (date(2026, 10, 30), "", ""),
    (date(2026, 10, 23), "", ""),
    (date(2026, 5, 14), "05-14", "confettis"),
    (date(2026, 10, 31), "10-31", "confettis"),     # a festa pessoal ganha
    (date(2026, 5, 15), "05-14", ""),
])
def test_visual_da_epoca(dia, aniversario, epoca):
    assert visual_da_epoca(dia, aniversario) == epoca


def test_epoca_vai_no_quadro_e_os_confettis_sao_chuvadas(rel):
    m = MaquinaPilula(relogio=rel, epoca="confettis")
    m.ligou()
    rel.andar(JANELA_HISTORICO_S + 0.1)
    q = m.quadro()
    assert q.epoca == "confettis" and q.confettis
    rel.andar(CONFETTIS_S)
    assert not m.quadro().confettis
    rel.andar(CONFETTIS_CADA_S - CONFETTIS_S)
    assert m.quadro().confettis
    m.receber({"tipo": "estado", "estado": "falando"})
    assert not m.quadro().confettis                  # não chove enquanto fala


def test_epoca_desconhecida_ou_desligada(rel):
    m = MaquinaPilula(relogio=rel, epoca="unicornio")
    assert m.epoca == "" and m.quadro().epoca == ""
    m.definir_epoca("gorro")
    assert m.quadro().epoca == "gorro" and not m.quadro().confettis
    m.definir_epoca("")
    assert m.quadro().epoca == ""


def test_config_do_aniversario():
    from core.config import PilulaCfg

    assert PilulaCfg().visuais_da_epoca is True and PilulaCfg().aniversario == ""
    assert PilulaCfg(aniversario="05-14").aniversario == "05-14"
    for mau in ("14/05", "13-01", "5-14", "maio"):
        with pytest.raises(ValueError):
            PilulaCfg(aniversario=mau)


def test_config_do_enfeite_e_da_frente():
    from core.config import PilulaCfg

    assert PilulaCfg().enfeite == "" and PilulaCfg().sempre_na_frente is True
    assert PilulaCfg(enfeite=" Gorro ").enfeite == "gorro"
    with pytest.raises(ValueError):
        PilulaCfg(enfeite="rena")


def _janela_sem_tk(**attrs):
    """Uma JanelaPilula sem abrir o Tk: só os campos que o método usa."""
    j = pilula.JanelaPilula.__new__(pilula.JanelaPilula)
    j.__dict__.update(attrs)
    return j


def test_enfeite_fixo_ganha_ao_calendario(monkeypatch, rel):
    monkeypatch.setattr(pilula, "pai_vivo", lambda pid: True)
    m = MaquinaPilula(relogio=rel)
    j = _janela_sem_tk(maquina=m, pai=1, _ultima_sonda=-10.0, enfeite="gorro",
                       visuais_da_epoca=True, aniversario="", win=None, sondar_mundo=False)
    j._sondar(0.0)                       # 19 de novembro ou outro dia qualquer
    assert m.quadro().epoca == "gorro"


def test_manter_na_frente_reafirma_de_meio_em_meio_segundo():
    chamadas = []
    win = type("W", (), {"por_cima": lambda self, h: chamadas.append(h)})()
    j = _janela_sem_tk(sempre_na_frente=True, win=win, _ultima_frente=-1.0, hwnd=42)
    j._manter_na_frente(0.0)
    j._manter_na_frente(0.2)             # cedo demais: não repete
    j._manter_na_frente(0.6)
    assert chamadas == [42, 42]
    j.sempre_na_frente = False
    j._manter_na_frente(5.0)
    assert chamadas == [42, 42]


def test_roteiro_da_demo_so_tem_eventos_conhecidos():
    tipos = {e["tipo"] for _, e in pilula.roteiro_demo()}
    assert {"_media", "foco", "acao"} <= tipos
    assert all(q < pilula.DEMO_FIM_S for q, _ in pilula.roteiro_demo())
