"""Rotinas com nome (core/rotinas.py) — cada passo pelo caminho da voz."""
import re
import sys
from pathlib import Path

import pytest

import core.assistant as assistant_mod
from core.memoria_permanente import MemoriaPermanente
from core.organizador import Organizador
from core.plano import dividir_em_passos
from core.rotinas import Rotinas, e_destrutivo
from core.tools import NOME_ABRIR

sys.path.insert(0, str(Path(__file__).parent))
from test_voice import montar_assistente  # noqa: E402

CRIAR = "cria uma rotina chamada começar o dia: abre o Spotify e abre o Gmail"


class FerramentasFalsas:
    """Abre "programas" sem tocar no Windows; `falha` lista os que não abrem."""

    def __init__(self, falha=()):
        self.abertos = []
        self.falha = set(falha)

    def executar(self, nome, args):
        alvo = args["alvo"]
        if alvo in self.falha:
            return {"ok": False, "texto": f"não achei {alvo}", "tipo": "abrir"}
        self.abertos.append(alvo)
        return {"ok": True, "texto": f"Abri o {alvo}.", "tipo": "abrir"}


def _atalho_falso(texto, cfg):
    m = re.match(r"^\s*abre\s+(?:o\s+|a\s+)?(.+?)\s*[.!?]*$", texto or "", re.IGNORECASE)
    return (NOME_ABRIR, {"alvo": m.group(1)}) if m else None


@pytest.fixture
def assistente(tmp_path, monkeypatch):
    monkeypatch.setattr(assistant_mod, "detectar_atalho", _atalho_falso)
    a = montar_assistente(tmp_path, "Resposta do modelo.", ferramentas=FerramentasFalsas())
    a.memoria = MemoriaPermanente(a.cfg.paths.database)
    a.organizador = Organizador(tmp_path, a.cfg.paths.database, memoria=a.memoria)
    return a


def _final(eventos):
    return [e for e in eventos if e.kind == "done"][-1]


def _turno(a, fala):
    return _final(list(a.ask(fala)))


# ============================================================== dividir
@pytest.mark.parametrize("fala, passos", [
    ("abre o Spotify e abre o Gmail", ["abre o Spotify", "abre o Gmail"]),
    ("abre o Spotify, põe lo-fi e baixa o volume",
     ["abre o Spotify", "põe lo-fi", "baixa o volume"]),
    ("abre o Spotify e o Gmail", ["abre o Spotify e o Gmail"]),
    ("foco de 25 minutos; depois diz as horas", ["foco de 25 minutos", "diz as horas"]),
])
def test_dividir_em_passos(fala, passos):
    assert dividir_em_passos(fala) == passos


@pytest.mark.parametrize("frase, perigosa", [
    ("apaga as minhas notas", True), ("manda mensagem ao pai", True),
    ("compra pilhas na Amazon", True), ("paga a conta da luz", True),
    ("desliga o computador", True), ("esquece que eu gosto de café", True),
    ("abre a página do banco", False), ("abre o Spotify", False),
    ("adiciona leite à lista de compras", False),
    ("que horas são", False), ("foco de 25 minutos", False),
])
def test_passos_destrutivos(frase, perigosa):
    assert e_destrutivo(frase) is perigosa


# ======================================================= criar e correr
def test_cria_lista_mostra_e_corre_pelo_nome(assistente):
    final = _turno(assistente, "Jarvis, " + CRIAR)
    assert final.timings["modo"] == "rotina"
    assert final.text.startswith("Rotina começar o dia criada com 2 passos.")
    assert _turno(assistente, "quais são as minhas rotinas?").text == \
        "Tens 1 rotina: começar o dia."
    assert _turno(assistente, "o que faz a rotina começar o dia?").text == \
        "A rotina começar o dia faz: abre o Spotify; abre o Gmail."

    eventos = list(assistente.ask("Jarvis, começar o dia."))
    assert assistente.ferramentas.abertos == ["Spotify", "Gmail"]
    falado = [e.text for e in eventos if e.kind == "sentence"]
    assert falado == ["Abri o Spotify.", "Abri o Gmail.",
                      "Rotina começar o dia concluída: 2 de 2 passos."]
    final = _final(eventos)
    assert final.timings["modo"] == "rotina"
    assert "1. abre o Spotify: Abri o Spotify." in final.text      # relato p/ a Siri
    assert assistente.llm.completou is False


def test_corre_por_ordem_explicita_e_sem_acento(assistente):
    _turno(assistente, CRIAR)
    list(assistente.ask("corre a rotina comecar o dia"))
    assert assistente.ferramentas.abertos == ["Spotify", "Gmail"]


def test_nome_no_meio_de_uma_frase_nao_dispara(assistente):
    _turno(assistente, CRIAR)
    list(assistente.ask("vamos começar o dia com calma"))
    assert assistente.ferramentas.abertos == []


def test_passo_que_falha_nao_para_a_rotina(assistente):
    _turno(assistente, CRIAR)
    assistente.ferramentas.falha = {"Spotify"}
    final = _turno(assistente, "começar o dia")
    assert assistente.ferramentas.abertos == ["Gmail"]
    assert "1 de 2 passos feitos. Falhou: abre o Spotify." in final.text


def test_guardada_como_fato_privado_e_sincroniza(assistente, tmp_path):
    _turno(assistente, CRIAR)
    mem = assistente.memoria
    assert mem.listar() == []                                   # não é "sobre ti"
    [fato] = mem.listar(prefixo="rotina-")
    assert fato.categoria == "rotina-comecar-o-dia"
    assert fato.texto == "Rotina começar o dia: abre o Spotify | abre o Gmail"
    vps = MemoriaPermanente(tmp_path / "vps.db")
    vps.aplicar_sync(mem.exportar_sync())
    assert Rotinas(vps).obter("começar o dia") == ("começar o dia",
                                                   ["abre o Spotify", "abre o Gmail"])


def test_recriar_substitui_e_apagar_remove(assistente):
    _turno(assistente, CRIAR)
    _turno(assistente, "cria uma rotina chamada começar o dia: abre o Gmail")
    assert assistente.organizador.rotinas.listar() == {"começar o dia": ["abre o Gmail"]}
    assistente.memoria.lembrar("eu gosto de café")
    assert _turno(assistente, "apaga a rotina começar o dia").text == "Rotina começar o dia apagada."
    assert assistente.organizador.rotinas.listar() == {}
    # "apaga a rotina…" não passou pelo "esquece…" da memória.
    assert [f.texto for f in assistente.memoria.listar()] == ["eu gosto de café"]


def test_rotina_nao_chama_rotina(assistente):
    _turno(assistente, CRIAR)
    texto = _turno(assistente, "cria uma rotina chamada tudo: começar o dia, abre o Gmail").text
    assert texto == "Uma rotina não pode chamar outra rotina nem o modo agente."
    texto = _turno(assistente, "cria uma rotina chamada tudo: trata disto: abre o Gmail").text
    assert "não pode chamar" in texto


def test_rotina_com_notas_e_foco(assistente):
    _turno(assistente, "cria uma rotina chamada estudar: nota: começar capítulo 3, "
                       "foco de 25 minutos")
    final = _turno(assistente, "estudar")
    assert "concluída: 2 de 2" in final.text
    assert [n.texto for n in assistente.organizador.notas.listar()] == ["começar capítulo 3"]
    assert assistente.organizador.foco.ativo
    assistente.organizador.foco.cancelar()


# ================================================ passos destrutivos
def test_passo_destrutivo_pede_confirmacao(assistente):
    _turno(assistente, "nota: comprar pilhas")
    _turno(assistente, "cria uma rotina chamada limpeza: abre o Gmail, "
                       "apaga a nota sobre pilhas, abre o Spotify")
    final = _turno(assistente, "limpeza")
    assert final.text.endswith("Confirma?") and "passo 2" in final.text
    assert assistente.ferramentas.abertos == ["Gmail"]
    assert len(assistente.organizador.notas.listar()) == 1      # ainda não apagou
    final = _turno(assistente, "sim")
    assert "concluída: 3 de 3" in final.text
    assert assistente.ferramentas.abertos == ["Gmail", "Spotify"]
    assert assistente.organizador.notas.listar() == []


def test_nao_para_a_rotina(assistente):
    _turno(assistente, "cria uma rotina chamada limpeza: apaga a nota sobre pilhas, "
                       "abre o Spotify")
    assert _turno(assistente, "limpeza").text.endswith("Confirma?")
    assert _turno(assistente, "não").text == "Parei a rotina limpeza."
    assert assistente.ferramentas.abertos == []


def test_outra_fala_cancela_e_segue_o_caminho_normal(assistente):
    _turno(assistente, "cria uma rotina chamada limpeza: apaga a nota sobre pilhas")
    _turno(assistente, "limpeza")
    final = _turno(assistente, "abre o Gmail")
    assert final.text == "Abri o Gmail."
    assert not assistente.organizador.rotinas.aguardando


def test_passo_que_fica_a_espera_para_a_rotina(assistente):
    """"liberar edição" pergunta "Confirma?": o passo seguinte não pode ser
    tomado como a resposta."""
    _turno(assistente, "cria uma rotina chamada trabalho: liberar edição, abre o Gmail")
    final = _turno(assistente, "trabalho")
    assert "parei" in final.text and "à espera" in final.text
    assert assistente.ferramentas.abertos == []
    assert assistente.seguranca.nivel.value == "leitura"


def test_criacao_avisa_dos_passos_perigosos(assistente):
    texto = _turno(assistente, "cria uma rotina chamada fim: abre o Gmail, "
                               "manda mensagem ao pai a dizer olá").text
    assert "O passo 2 vai pedir confirmação" in texto
