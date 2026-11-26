"""Notas, hábitos e foco (core/produtividade.py, core/foco.py) — tudo em tmp_path."""
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from core import foco as foco_mod
from core import produtividade as prod
from core.foco import Foco, numero_falado
from core.memoria_permanente import MemoriaPermanente
from core.organizador import Organizador
from core.tools import detectar_memoria, detectar_modo

sys.path.insert(0, str(Path(__file__).parent))
from test_voice import montar_assistente  # noqa: E402


@pytest.fixture
def memoria(tmp_path):
    return MemoriaPermanente(tmp_path / "j.db")


def _final(eventos):
    return [e for e in eventos if e.kind == "done"][-1]


def _assistente(tmp_path, foco=None):
    a = montar_assistente(tmp_path, "o modelo não devia ser chamado")
    a.memoria = MemoriaPermanente(a.cfg.paths.database)
    a.organizador = Organizador(tmp_path, a.cfg.paths.database, memoria=a.memoria,
                                foco=foco)
    return a


# ================================================================ detetores
@pytest.mark.parametrize("fala, esperado", [
    ("nota: comprar pilhas", ("nota", "comprar pilhas")),
    ("Nota: ligar ao Rui.", ("nota", "ligar ao Rui")),
    ("anota que o Rui faz anos a 3", ("nota", "o Rui faz anos a 3")),
    ("toma nota: a reunião passou para quinta", ("nota", "a reunião passou para quinta")),
    ("o que anotei sobre o Rui?", ("procurar_notas", "o Rui")),
    ("o que é que eu anotei sobre a reunião?", ("procurar_notas", "a reunião")),
    ("lê as minhas notas", ("ler_notas", None)),
    ("quais são as minhas notas?", ("ler_notas", None)),
    ("apaga a nota sobre pilhas", ("apagar_nota", "pilhas")),
    ("marca o hábito ler como feito", ("marcar_habito", "ler")),
    ("anota o hábito exercício", ("marcar_habito", "exercício")),
    ("hábito ler feito", ("marcar_habito", "ler")),
    ("como vai a sequência de exercício?", ("sequencia", "exercício")),
    ("quantos dias seguidos de leitura?", ("sequencia", "leitura")),
    ("quais são os meus hábitos?", ("listar_habitos", None)),
    ("desmarca o hábito ler", ("desmarcar_habito", "ler")),
])
def test_detecta_notas_e_habitos(fala, esperado):
    assert prod.detectar(fala) == esperado


@pytest.mark.parametrize("fala", ["anota", "que horas são?", "lembra que eu gosto de café",
                                  "notas fiscais do mês", "o hábito faz o monge"])
def test_nao_rouba_outras_falas(fala):
    assert prod.detectar(fala) is None


@pytest.mark.parametrize("fala, esperado", [
    ("foco de 25 minutos", ("iniciar", (25, ""))),
    ("pomodoro", ("iniciar", (25, ""))),
    ("modo foco", ("iniciar", (25, ""))),
    ("começa um foco de vinte e cinco minutos para estudar", ("iniciar", (25, "estudar"))),
    ("foco de meia hora", ("iniciar", (30, ""))),
    ("foco de 1 hora", ("iniciar", (60, ""))),
    ("pausa o foco", ("pausar", None)),
    ("retoma o foco", ("retomar", None)),
    ("cancela o foco", ("cancelar", None)),
    ("quanto falta no foco?", ("quanto_falta", None)),
])
def test_detecta_foco(fala, esperado):
    assert foco_mod.detectar(fala) == esperado


def test_foco_no_chrome_continua_a_ser_janela():
    """"foco <janela>" é do gestor de janelas; só com duração é temporizador."""
    assert foco_mod.detectar("foco no Chrome") is None
    assert detectar_modo("foco no Chrome") == ("focar_janela", "Chrome")


def test_quanto_falta_solto_so_com_foco_ativo():
    assert foco_mod.detectar("quanto falta?") is None
    assert foco_mod.detectar("quanto falta?", ativo=True) == ("quanto_falta", None)


def test_numero_falado():
    assert numero_falado("vinte e cinco") == 25
    assert numero_falado("quarenta") == 40
    assert numero_falado("90") == 90
    assert numero_falado("muitos") is None


# =================================================================== notas
def test_notas_anotar_listar_procurar_apagar(memoria):
    notas = prod.Notas(memoria)
    notas.anotar("comprar pilhas AA")
    notas.anotar("o Rui faz anos a 3 de novembro")
    assert [n.texto for n in notas.listar()] == ["o Rui faz anos a 3 de novembro",
                                                 "comprar pilhas AA"]
    assert [n.texto for n in notas.procurar("rui")] == ["o Rui faz anos a 3 de novembro"]
    assert notas.procurar("xyz") == []
    assert notas.apagar("pilhas") == 1
    assert [n.texto for n in notas.listar()] == ["o Rui faz anos a 3 de novembro"]


def test_procurar_ignora_acentos(memoria):
    notas = prod.Notas(memoria)
    notas.anotar("reunião com a Inês na quinta")
    assert notas.procurar("reuniao")[0].texto.startswith("reunião")


def test_notas_nao_entram_na_memoria_normal(memoria):
    """Privadas: nem na listagem, nem no prompt, nem no "esquece…"."""
    prod.Notas(memoria).anotar("comprar café")
    memoria.lembrar("eu gosto de café")
    assert [f.texto for f in memoria.listar()] == ["eu gosto de café"]
    assert "comprar" not in memoria.bloco_para_prompt("quero um café")
    assert memoria.esquecer_por_texto("café") == 1
    assert [n.texto for n in prod.Notas(memoria).listar()] == ["comprar café"]


# ================================================================= hábitos
class Dia:
    def __init__(self, d):
        self.d = d

    def __call__(self):
        return self.d


def test_sequencia_de_dias(memoria):
    hoje = Dia(date(2026, 10, 22))
    h = prod.Habitos(memoria, hoje=hoje)
    for delta in (3, 2, 1):            # 19, 20, 21
        h.marcar("exercício", dia=hoje.d - timedelta(days=delta))
    # Feito até ontem e ainda não hoje: a sequência continua viva.
    assert h.sequencia("exercicio") == (3, False)
    novo, seq = h.marcar("Exercício")
    assert novo and seq == 4
    assert h.marcar("exercício") == (False, 4)            # hoje outra vez: igual
    hoje.d += timedelta(days=2)                            # falhou um dia
    assert h.sequencia("exercício") == (0, False)


def test_buraco_corta_a_sequencia(memoria):
    hoje = Dia(date(2026, 10, 22))
    h = prod.Habitos(memoria, hoje=hoje)
    h.marcar("ler", dia=date(2026, 10, 19))
    h.marcar("ler", dia=date(2026, 10, 21))
    h.marcar("ler")
    assert h.sequencia("ler") == (2, True)
    assert h.nomes() == ["ler"]
    assert h.desmarcar("ler") and h.sequencia("ler") == (1, False)


def test_habitos_e_notas_viajam_pela_sincronizacao(tmp_path):
    """As categorias privadas sobrevivem à ponte, e o mesmo dia marcado
    dos dois lados funde-se num fato só (não conta em dobro)."""
    pc = MemoriaPermanente(tmp_path / "pc.db")
    vps = MemoriaPermanente(tmp_path / "vps.db")
    dia = Dia(date(2026, 10, 22))
    prod.Habitos(pc, hoje=dia).marcar("ler")
    prod.Habitos(vps, hoje=dia).marcar("ler")
    prod.Notas(pc).anotar("comprar pilhas")
    vps.aplicar_sync(pc.exportar_sync())
    assert prod.Habitos(vps, hoje=dia).sequencia("ler") == (1, True)
    assert len(vps.listar(prefixo="habito-")) == 1
    assert vps.listar(prefixo="habito-")[0].categoria == "habito-ler"
    assert [n.texto for n in prod.Notas(vps).listar()] == ["comprar pilhas"]
    assert vps.listar() == []                   # nada disto é "sobre ti"


def test_respostas_faladas(memoria):
    notas, habitos = prod.Notas(memoria), prod.Habitos(memoria)
    assert prod.responder("ler_notas", None, notas, habitos).startswith("Ainda não tens notas")
    assert prod.responder("nota", "comprar pilhas", notas, habitos) == "Anotado: comprar pilhas."
    assert "comprar pilhas" in prod.responder("procurar_notas", "pilhas", notas, habitos)
    assert "1 dia seguido." in prod.responder("marcar_habito", "ler", notas, habitos)
    assert "já estava marcado" in prod.responder("marcar_habito", "ler", notas, habitos)
    assert prod.responder("sequencia", "ler", notas, habitos) == "Estás com 1 dia seguido de ler."
    assert "Ainda não marcaste" in prod.responder("sequencia", "nadar", notas, habitos)


# =================================================================== foco
class RelogioFalso:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class TimerFalso:
    criados = []

    def __init__(self, segundos, funcao):
        self.segundos, self.funcao, self.cancelado = segundos, funcao, False
        TimerFalso.criados.append(self)

    def start(self):
        pass

    def cancel(self):
        self.cancelado = True

    def disparar(self):
        self.funcao()


@pytest.fixture
def foco():
    TimerFalso.criados = []
    avisos = []
    f = Foco(notificar=avisos.append, relogio=RelogioFalso(), criar_timer=TimerFalso)
    f.avisos = avisos
    return f


def test_foco_inicia_conta_e_avisa(foco):
    assert foco.iniciar(25).startswith("Foco de 25 minutos")
    assert TimerFalso.criados[-1].segundos == 25 * 60
    foco._relogio.t += 10 * 60
    assert foco.quanto_falta() == "Faltam 15 minutos de foco."
    TimerFalso.criados[-1].disparar()
    assert foco.avisos == ["Acabou o foco de 25 minutos. Hora de uma pausa."]
    assert not foco.ativo


def test_foco_pausa_congela_e_retoma(foco):
    foco.iniciar(25, "matemática")
    foco._relogio.t += 5 * 60
    assert foco.pausar() == "Foco em pausa. Faltam 20 minutos."
    assert TimerFalso.criados[0].cancelado
    foco._relogio.t += 60 * 60                    # uma hora em pausa não conta
    assert "20 minutos" in foco.quanto_falta()
    assert foco.retomar() == "Foco retomado. Faltam 20 minutos."
    assert TimerFalso.criados[-1].segundos == 20 * 60
    # O timer antigo (cancelado) a disparar atrasado não avisa nada.
    TimerFalso.criados[0].disparar()
    assert foco.avisos == []
    TimerFalso.criados[-1].disparar()
    assert foco.avisos == ["Acabou o foco de 25 minutos em matemática. Hora de uma pausa."]


def test_foco_cancelado_nao_avisa(foco):
    foco.iniciar(10)
    assert foco.cancelar() == "Foco cancelado."
    TimerFalso.criados[-1].disparar()
    assert foco.avisos == [] and foco.cancelar() == "Não há nenhum foco a correr."


def test_foco_limites(foco):
    assert "entre 1 e" in foco.iniciar(0)
    assert "entre 1 e" in foco.iniciar(500)
    assert not foco.ativo


def test_foco_avisa_cada_mudanca_para_a_pilula(foco):
    """A pílula mostra o tempo a descer: cada mudança sai com o estado
    inteiro (para_json) e o que aconteceu."""
    vistos = []
    foco.ao_mudar = vistos.append
    foco.iniciar(25, "relatório")
    foco._relogio.t += 60
    foco.pausar()
    foco.retomar()
    TimerFalso.criados[-1].disparar()
    foco.iniciar(5)
    foco.cancelar()
    assert [v["evento"] for v in vistos] == ["iniciar", "pausar", "retomar", "fim",
                                             "iniciar", "cancelar"]
    assert vistos[0]["ativo"] and vistos[0]["restante_s"] == 1500.0
    assert vistos[0]["tema"] == "relatório"
    assert vistos[1]["pausado"] and vistos[1]["restante_s"] == 1440.0
    assert not vistos[3]["ativo"] and not vistos[5]["ativo"]


def test_foco_com_ouvinte_que_rebenta_continua(foco):
    def rebenta(_):
        raise ConnectionError("o WebSocket caiu")

    foco.ao_mudar = rebenta
    assert foco.iniciar(10).startswith("Foco de 10 minutos")
    TimerFalso.criados[-1].disparar()
    assert foco.avisos == ["Acabou o foco de 10 minutos. Hora de uma pausa."]


# ======================================================== pelo assistente
def test_assistente_nota_e_pesquisa(tmp_path):
    a = _assistente(tmp_path)
    final = _final(list(a.ask("Jarvis, anota que o Rui faz anos a 3 de novembro")))
    assert final.timings["modo"] == "nota"
    assert final.text == "Anotado: o Rui faz anos a 3 de novembro."
    # "anota que…" já não é guardar fato na memória permanente.
    assert a.memoria.listar() == []
    assert "Rui faz anos" in _final(list(a.ask("o que anotei sobre o Rui?"))).text
    assert "Rui" in _final(list(a.ask("lê as minhas notas"))).text
    assert a.llm.completou is False


def test_nota_nova_diz_que_acrescentou(tmp_path):
    """Como as listas: um evento "acao" diz à pílula que se ACRESCENTOU uma
    nota (o cartão breve). Ler as notas não o diz."""
    a = _assistente(tmp_path)
    eventos = list(a.ask("nota: comprar pilhas"))
    acoes = [e for e in eventos if e.kind == "acao"]
    assert [(e.text, e.sources[0]["argumentos"]["acao"]) for e in acoes] == [
        ("nota", "adicionar")]
    assert not [e for e in a.ask("lê as minhas notas") if e.kind == "acao"]


def test_lembra_que_continua_a_ser_memoria(tmp_path):
    a = _assistente(tmp_path)
    assert detectar_memoria("lembra que eu gosto de café") == ("lembrar", "eu gosto de café")
    final = _final(list(a.ask("lembra que eu gosto de café")))
    assert final.timings["modo"] == "memoria"
    assert [f.texto for f in a.memoria.listar()] == ["eu gosto de café"]


def test_assistente_habito(tmp_path):
    a = _assistente(tmp_path)
    assert "Sequência: 1 dia seguido." in _final(list(a.ask("marca o hábito ler como feito"))).text
    assert _final(list(a.ask("como vai a sequência de ler?"))).text == \
        "Estás com 1 dia seguido de ler."


def test_assistente_foco_avisa_por_voz_e_whatsapp(tmp_path):
    TimerFalso.criados = []
    a = _assistente(tmp_path, foco=Foco(relogio=RelogioFalso(), criar_timer=TimerFalso))
    falas, whatsapp = [], []
    a.organizador.ligar_avisos(falar=falas.append, avisar=whatsapp.append)
    final = _final(list(a.ask("foco de 25 minutos")))
    assert final.timings["modo"] == "foco" and "25 minutos" in final.text
    assert "Faltam 25 minutos" in _final(list(a.ask("quanto falta?"))).text
    TimerFalso.criados[-1].disparar()
    assert falas == ["Acabou o foco de 25 minutos. Hora de uma pausa."]
    assert whatsapp == ["⏱️ Acabou o foco de 25 minutos. Hora de uma pausa."]


def test_sem_organizador_o_assistente_segue_como_antes(tmp_path):
    a = montar_assistente(tmp_path, "Resposta normal.")
    assert a.organizador is None
    assert _final(list(a.ask("nota: isto vai para o modelo"))).text == "Resposta normal."


@pytest.mark.parametrize("fala", ["anota leite na lista de compras",
                                  "escreve uma nota com as ideias do vídeo de amanhã"])
def test_notas_cedem_a_listas_e_ao_modo_escrever(tmp_path, fala):
    a = _assistente(tmp_path)
    assert a.organizador.tratar(a, fala) is None
    assert a.organizador.notas.listar() == []


def test_habito_ganha_do_marca_como_feito_das_listas(tmp_path):
    a = _assistente(tmp_path)
    assert "Sequência" in _final(list(a.ask("marca o hábito ler como feito"))).text
