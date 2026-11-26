"""Bom dia no WhatsApp (core/bom_dia.py) e o resumo agendado que lá chega.

Sem rede (os dublês de tests/test_info_agora) e sem WhatsApp a sério: o
`enviar` é uma lista, e a Evolution é a do fixture `canal`.
"""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from core import bom_dia
from core.bom_dia import RotinaBomDia, hora_marcada, montar_mensagem, nome_do_dono
from core.config import FeedCfg, ResumoCfg
from tests.test_info_agora import _sem_rede, rede  # noqa: F401  (fixtures)
from tests.test_whatsapp import _vps_com_canal, canal  # noqa: F401  (fixtures)
from tests.test_remoto import cliente  # noqa: F401  (fixture)

DOMINGO_8H = datetime(2026, 10, 18, 8, 0)


def _cfg():
    return SimpleNamespace(resumo=ResumoCfg(
        cidade="Aveiro", latitude=40.6405, longitude=-8.6538,
        feeds=[FeedCfg(nome="G1", url="http://g1/rss"),
               FeedCfg(nome="Tecnoblog", url="http://tecnoblog/rss")]))


# --------------------------------------------------------------- a hora
@pytest.mark.parametrize("valor,esperado", [
    ("08:00", (8, 0)), ("7h30", (7, 30)), ("9", (9, 0)), (" 06:45 ", (6, 45)),
    ("", None), ("0", None), ("off", None), ("25:00", None), ("8:75", None),
    ("amanhã", None),
])
def test_hora_marcada(valor, esperado):
    assert hora_marcada(valor) == esperado


def test_hora_por_omissao_e_desligar_pelo_env(monkeypatch):
    monkeypatch.delenv("JARVIS_BOM_DIA", raising=False)
    assert hora_marcada() == (7, 30)              # 22/10: pedido do Tiago
    monkeypatch.setenv("JARVIS_BOM_DIA", "")
    assert hora_marcada() is None
    monkeypatch.setenv("JARVIS_BOM_DIA", "07:15")
    assert hora_marcada() == (7, 15)


# --------------------------------------------------------------- o nome
def test_nome_vem_da_memoria(tmp_path, monkeypatch):
    from core.memoria_permanente import MemoriaPermanente

    monkeypatch.setenv("JARVIS_NOME_DONO", "Outro")
    mem = MemoriaPermanente(tmp_path / "m.db")
    mem.lembrar("O usuário se chama Tiago", categoria="identidade")
    assert nome_do_dono(mem) == "Tiago"


def test_o_fato_mais_recente_ganha():
    """O nome já foi corrigido uma vez (Rui -> Tiago); listar() vem do mais novo."""
    class _Mem:
        def listar(self, limite=100):
            return [SimpleNamespace(texto="Gosta de café"),
                    SimpleNamespace(texto="O usuário se chama Tiago"),
                    SimpleNamespace(texto="O usuário se chama Rui")]

    assert nome_do_dono(_Mem()) == "Tiago"


def test_nome_pelo_env_ou_nenhum(monkeypatch):
    monkeypatch.setenv("JARVIS_NOME_DONO", "Tiago")
    assert nome_do_dono(None) == "Tiago"
    monkeypatch.delenv("JARVIS_NOME_DONO")
    assert nome_do_dono(SimpleNamespace(listar=lambda limite=100: [])) == ""


# ------------------------------------------------------------ a mensagem
def test_mensagem_completa(rede):
    agora = DOMINGO_8H.astimezone()

    class _Agendador:
        def listar(self, estado=None):
            return [SimpleNamespace(pergunta="lembrete: ligar pro João",
                                    proxima=agora.replace(hour=15).timestamp())]

    texto = montar_mensagem(_cfg(), SimpleNamespace(agendador=_Agendador()), agora, "Tiago")
    linhas = texto.split("\n\n")
    assert linhas[0] == "☀️ Bom dia, Tiago! Hoje é domingo, 18 de outubro."
    assert linhas[1].startswith("🌤️ Em Aveiro estão 17 graus")
    assert linhas[2] == "⏰ Para hoje:\n• 15:00 ligar pro João"
    assert linhas[3] == ("📰 Manchetes:\n• Manchete um (G1)\n• Manchete dois (G1)\n"
                         "• Manchete um (Tecnoblog)"), "só três manchetes"


def test_mensagem_sem_nome_sem_lembretes_e_sem_internet(rede):
    rede.falhar.update({"open-meteo", "rss"})
    texto = montar_mensagem(_cfg(), None, DOMINGO_8H, nome="")
    assert texto.startswith("☀️ Bom dia! Hoje é domingo, 18 de outubro.")
    assert "Não consegui ver o tempo" in texto
    assert "Manchetes" not in texto and "Para hoje" not in texto


# -------------------------------------------------------------- a rotina
def _rotina(tmp_path, enviados, canal_ok=True, aceita=True):
    def enviar(texto):
        enviados.append(texto)
        return aceita

    return RotinaBomDia(tmp_path, enviar=enviar, montar=lambda: "☀️ Bom dia!",
                        tem_canal=lambda: canal_ok, hora=(8, 0))


def test_manda_uma_vez_por_dia(tmp_path):
    enviados = []
    r = _rotina(tmp_path, enviados)
    assert r.verificar(DOMINGO_8H - timedelta(minutes=1)) is False   # 07:59
    assert r.verificar(DOMINGO_8H) is True
    assert r.verificar(DOMINGO_8H + timedelta(minutes=30)) is False
    assert enviados == ["☀️ Bom dia!"]
    assert json.loads((tmp_path / bom_dia.ARQUIVO).read_text()) == {"ultimo": "2026-10-18"}
    assert r.verificar(DOMINGO_8H + timedelta(days=1)) is True        # segunda
    assert len(enviados) == 2


def test_reiniciar_o_contentor_nao_repete(tmp_path):
    enviados = []
    assert _rotina(tmp_path, enviados).verificar(DOMINGO_8H)
    assert _rotina(tmp_path, enviados).verificar(DOMINGO_8H + timedelta(minutes=5)) is False
    assert len(enviados) == 1


def test_fora_da_janela_nao_manda(tmp_path):
    """A VPS voltou às 15h: um bom dia à tarde é pior do que nenhum."""
    enviados = []
    r = _rotina(tmp_path, enviados)
    assert r.verificar(DOMINGO_8H.replace(hour=10, minute=59)) is True
    r2 = _rotina(tmp_path / "outra", enviados)
    (tmp_path / "outra").mkdir()
    assert r2.verificar(DOMINGO_8H.replace(hour=11)) is False
    assert r2.verificar(DOMINGO_8H.replace(hour=15)) is False
    assert len(enviados) == 1


def test_sem_canal_nao_manda(tmp_path):
    enviados = []
    assert _rotina(tmp_path, enviados, canal_ok=False).verificar(DOMINGO_8H) is False
    assert enviados == []


def test_falha_no_envio_tenta_de_novo_mais_tarde(tmp_path, monkeypatch):
    enviados = []
    r = _rotina(tmp_path, enviados, aceita=False)
    assert r.verificar(DOMINGO_8H) is False
    assert r.verificar(DOMINGO_8H + timedelta(minutes=1)) is False
    assert len(enviados) == 1, "não insiste a cada 30 s"
    assert r.ultimo_envio() == "", "não marca o dia como feito"
    r._proxima_tentativa = 0.0                                       # passaram 5 min
    r.enviar = lambda t: enviados.append(t) or True
    assert r.verificar(DOMINGO_8H + timedelta(minutes=6)) is True


def test_erro_ao_montar_nao_mata_a_rotina(tmp_path):
    def rebenta():
        raise RuntimeError("bum")

    r = RotinaBomDia(tmp_path, enviar=lambda t: True, montar=rebenta,
                     tem_canal=lambda: True, hora=(8, 0))
    assert r.verificar(DOMINGO_8H) is False


# ------------------------------------------------------ ligado ao app (VPS)
def test_o_app_liga_o_bom_dia_na_vps(canal, rede, monkeypatch):  # noqa: F811
    http, app_mod, enviados, rota = canal
    _vps_com_canal(app_mod, monkeypatch, [])
    monkeypatch.setattr(bom_dia.info_agora, "agora_local", lambda: DOMINGO_8H)
    monkeypatch.setattr(app_mod, "_cfg", SimpleNamespace(paths=app_mod._cfg.paths,
                                                         resumo=_cfg().resumo))
    monkeypatch.setattr(app_mod, "_bom_dia", None)
    monkeypatch.setattr(RotinaBomDia, "iniciar", lambda self: None)   # sem thread
    monkeypatch.setenv("JARVIS_BOM_DIA", "08:00")
    monkeypatch.setenv("JARVIS_NOME_DONO", "Tiago")

    app_mod._iniciar_bom_dia()
    assert app_mod._bom_dia.verificar(DOMINGO_8H.astimezone()) is True
    assert len(enviados) == 1
    tipo, numero, texto = enviados[0]
    assert (tipo, numero) == ("texto", "351912345678")
    assert texto.startswith("☀️ Bom dia, Tiago! Hoje é domingo, 18 de outubro.")
    assert "Aveiro" in texto


def test_desligado_pelo_env_nao_arranca(canal, monkeypatch):  # noqa: F811
    http, app_mod, enviados, rota = canal
    monkeypatch.setattr(app_mod, "_bom_dia", None)
    monkeypatch.setenv("JARVIS_BOM_DIA", "0")
    app_mod._iniciar_bom_dia()
    assert app_mod._bom_dia is None


def test_resumo_agendado_chega_ao_whatsapp(canal, rede, monkeypatch):  # noqa: F811
    """'todo dia às 8 faça o resumo do dia' na VPS: era FALADO para ninguém."""
    http, app_mod, enviados, rota = canal
    _vps_com_canal(app_mod, monkeypatch, [])
    monkeypatch.setattr(app_mod, "_cfg", SimpleNamespace(paths=app_mod._cfg.paths,
                                                         resumo=_cfg().resumo))
    assert app_mod._agendada_na_vps("faça o resumo do dia") is True
    assert "Em Aveiro estão 17 graus" in enviados[-1][2]
    assert app_mod._agendada_na_vps("me diz a cotação do euro") is True
    assert enviados[-1][2].startswith("Um euro está a")
    n = len(enviados)
    # os lembretes têm caminho próprio, e o resto vai pela fala, como antes
    assert app_mod._agendada_na_vps("lembrete: beber água") is False
    assert app_mod._agendada_na_vps("abre a calculadora") is False
    assert len(enviados) == n


def test_sem_canal_o_resumo_agendado_segue_pela_fala(canal, monkeypatch):  # noqa: F811
    http, app_mod, enviados, rota = canal
    (app_mod._pasta_dados() / app_mod.ARQUIVO_CANAL_WHATSAPP).unlink(missing_ok=True)
    assert app_mod._agendada_na_vps("faça o resumo do dia") is False
    assert enviados == []


def test_voice_loop_entrega_a_agendada_sem_a_fala(tmp_path, monkeypatch):
    from tests.test_voice_loop import montar_loop

    loop, emitidos = montar_loop(tmp_path, [], monkeypatch)
    falados = []
    monkeypatch.setattr(loop, "processar_texto", lambda t, **k: falados.append(t) or True)
    loop.entregar_agendada = lambda p: "resumo" in p
    assert loop._executar_agendada("faça o resumo do dia", True) == "entregue"
    assert falados == []
    loop._executar_agendada("abre a calculadora", True)
    assert falados == ["abre a calculadora"]

    def rebenta(_p):
        raise RuntimeError("Evolution fora")

    loop.entregar_agendada = rebenta
    loop._executar_agendada("faça o resumo do dia", True)
    assert falados[-1] == "faça o resumo do dia", "a falha não perde a tarefa"


# =========================================== "bom dia" FALADO (23/10)
SEXTA_8H = datetime(2026, 10, 23, 8, 0)


@pytest.mark.parametrize("fala", [
    "Jarvis, bom dia", "bom dia Jarvis", "Bom dia, Jarvis!", "bom dia",
    "Oi Jarvis, bom dia.", "Jarvis bom dia a todos",
])
def test_e_bom_dia(fala):
    assert bom_dia.e_bom_dia(fala)


@pytest.mark.parametrize("fala", [
    "bom dia, segue o relatório", "manda bom dia ao pai",
    "bom dia, quais são as permissões?", "bom dia jarvis, tudo bem?",
    "que bom dia está hoje", "hoje é um bom dia para correr", "boa tarde Jarvis",
    "resumo do dia",
])
def test_bom_dia_no_meio_de_frase_nao_e_o_cumprimento(fala):
    assert not bom_dia.e_bom_dia(fala)


def test_bom_dia_falado_uma_vez_por_manha(tmp_path):
    estado = bom_dia.BomDiaFalado(tmp_path)
    assert estado.pendente(SEXTA_8H)
    estado.marcar(SEXTA_8H)
    assert not estado.pendente(SEXTA_8H.replace(hour=10))          # o mesmo dia
    assert bom_dia.BomDiaFalado(tmp_path).pendente(SEXTA_8H + timedelta(days=1)), \
        "o dia fica no ficheiro, e amanhã há resumo outra vez"
    assert not bom_dia.BomDiaFalado(tmp_path / "x").pendente(SEXTA_8H.replace(hour=15)), \
        "à tarde, 'bom dia' não é a manhã"
    assert not bom_dia.BomDiaFalado(tmp_path / "x").pendente(SEXTA_8H.replace(hour=3))


def test_aulas_de_hoje_vem_do_horario():
    texto = bom_dia.aulas_de_hoje(SEXTA_8H)
    assert texto.startswith("Hoje, sexta-feira, há") and "aulas" in texto
    assert bom_dia.aulas_de_hoje(datetime(2026, 10, 24, 8, 0)) == "", \
        "ao sábado não há aulas e o bom dia não fala disso"


# ----------------------------------------------------------- na VPS
def test_vps_bom_dia_da_o_resumo_e_depois_so_cumprimenta(rede, tmp_path, monkeypatch):  # noqa: F811
    from core import info_agora

    monkeypatch.setattr(info_agora, "agora_local", lambda: SEXTA_8H)
    cfg = _cfg()
    cfg.paths = SimpleNamespace(database=tmp_path / "jarvis.db")
    pedido = info_agora.detectar("Jarvis, bom dia")
    assert pedido == ("bom_dia", {})
    primeiro = info_agora.responder(pedido, cfg, None)
    assert primeiro.startswith("Bom dia. Hoje é sexta-feira, 23 de outubro")
    assert "Hoje, sexta-feira, há" in primeiro, "as aulas de hoje vêm no resumo"
    assert "G1: Manchete um" in primeiro
    segundo = info_agora.responder(info_agora.detectar("bom dia Jarvis"), cfg, None)
    assert segundo.startswith("Bom dia") and "Hoje é" not in segundo


def test_vps_bom_dia_a_tarde_nao_e_resumo(monkeypatch):
    from core import info_agora

    monkeypatch.setattr(info_agora, "agora_local", lambda: SEXTA_8H.replace(hour=15))
    assert info_agora.detectar("Jarvis, bom dia") is None
    monkeypatch.setattr(info_agora, "agora_local", lambda: SEXTA_8H)
    assert info_agora.detectar("manda bom dia ao pai") is None


# ------------------------------------------------------------ no PC
def _assistente_de_manha(tmp_path, monkeypatch):
    from core import resumo_dia
    from core.resumo_dia import Resumo, Secao
    from tests.test_voice import montar_assistente

    monkeypatch.setattr(bom_dia, "agora", lambda: SEXTA_8H)
    monkeypatch.setattr(bom_dia, "aulas_de_hoje", lambda _a: "Hoje, sexta-feira, há 2 aulas.")
    monkeypatch.setattr(resumo_dia, "montar", lambda cfg, assistente=None: Resumo(secoes=[
        Secao("data", "Bom dia. Hoje é sexta-feira."), Secao("tempo", "Faz sol."),
        Secao("noticias", "Nas notícias.")]))
    return montar_assistente(tmp_path, "Bom dia! Tudo bem?", com_contexto=False)


def test_pc_jarvis_bom_dia_da_o_resumo_com_as_aulas_uma_vez(tmp_path, monkeypatch):
    a = _assistente_de_manha(tmp_path, monkeypatch)
    eventos = list(a.ask("Jarvis, bom dia"))
    resumo = [e for e in eventos if e.kind == "resumo"]
    assert resumo, "o primeiro bom dia da manhã é o resumo"
    assert resumo[0].text == ("Bom dia. Hoje é sexta-feira. Faz sol. "
                              "Hoje, sexta-feira, há 2 aulas. Nas notícias.")
    assert not a.llm.completou, "o resumo não passa pelo modelo"

    eventos = list(a.ask("Bom dia, Jarvis!"))
    assert not [e for e in eventos if e.kind == "resumo"]
    assert a.llm.completou, "o segundo bom dia é só cumprimento (o modelo responde)"


def test_pc_bom_dia_sem_o_nome_e_cumprimento(tmp_path, monkeypatch):
    """Microfone aberto: um "bom dia" à família não despeja o boletim."""
    a = _assistente_de_manha(tmp_path, monkeypatch)
    eventos = list(a.ask("Bom dia!"))
    assert not [e for e in eventos if e.kind == "resumo"]
    a.turno_dirigido = True          # a tecla de falar / a janela de seguimento
    eventos = list(a.ask("Bom dia!"))
    assert [e for e in eventos if e.kind == "resumo"]


def test_pc_bom_dia_no_ditado_e_texto(tmp_path, monkeypatch):
    a = _assistente_de_manha(tmp_path, monkeypatch)
    escrito = []
    a.ditando = True
    monkeypatch.setattr(a, "_digitar_fala",
                        lambda q, o, t: iter([escrito.append(q)]) and iter(()))
    eventos = list(a.ask("Jarvis, bom dia"))
    assert escrito == ["Jarvis, bom dia"]
    assert not [e for e in eventos if e.kind == "resumo"]
    assert bom_dia.BomDiaFalado(tmp_path).pendente(SEXTA_8H), "o resumo não foi gasto"
