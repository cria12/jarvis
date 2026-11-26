"""Modo ESCREVER (core/escrever.py): rascunho pelo LLM, colado, nunca enviado.

O LLM e o teclado são sempre dublês: nenhum teste tecla, cola ou mexe na
área de transferência de verdade (tests/conftest.py também o garante).
"""
from __future__ import annotations

import sys

import pytest

from core import escrever as esc
from core.escrever import (PedidoEscrita, detectar, escolher_destino, escrever,
                           limpar_rascunho)
from core.generator import remover_vocativo
from core.tools import pedido_do_pc


class LLMDuble:
    def __init__(self, texto: str):
        self.texto = texto
        self.limite_tokens = 160         # como no modo rápido
        self.vistos = []
        self.limite_durante = None

    def stream(self, mensagens, stop_flag=None):  # noqa: ARG002
        self.vistos.append(mensagens)
        self.limite_durante = self.limite_tokens
        for i in range(0, len(self.texto), 5):
            yield self.texto[i:i + 5]


class TecladoDuble:
    def __init__(self, titulo="Gmail - Escrever - Google Chrome", terminal=False):
        self.titulo = titulo
        self.terminal = terminal
        self.colados = []

    def janela_em_foco(self):
        return self.titulo

    def foco_e_terminal(self):
        return self.terminal

    def colar_texto(self, texto):
        self.colados.append(texto)
        return len(texto)


RESPOSTA_DO_MODELO = (
    "Claro! Aqui está o rascunho do email:\n\n"
    "Assunto: Falta amanhã\n\n"
    "Olá, professor,\n\nAmanhã não vou poder ir à aula. Peço desculpa.\n\n"
    "Obrigado,\nTiago\n\n"
    "Espero que ajude! Se quiser, posso ajustar o tom.")
RASCUNHO_LIMPO = ("Olá, professor,\n\nAmanhã não vou poder ir à aula. Peço desculpa.\n\n"
                  "Obrigado,\nTiago")


# ------------------------------------------------------------------ deteção
@pytest.mark.parametrize("fala,tipo", [
    ("escreve um email para o professor a dizer que amanhã vou faltar", "email"),
    ("Jarvis, escreve uma resposta a dizer que sim", "resposta"),
    ("escreve um post para o Instagram sobre o meu novo vídeo", "post"),
    ("escreve uma nota com as ideias do vídeo de amanhã", "nota"),
    ("podes escrever um e-mail para a minha mãe a dizer que chego às 8", "email"),
    ("faz um rascunho de email para o senhorio sobre a renda", "email"),
    ("escreve-me uma legenda para o TikTok sobre gatos", "legenda"),
    ("escreve uma mensagem de aniversário para a minha avó", "mensagem"),
])
def test_pedidos_de_escrita(fala, tipo):
    p = detectar(remover_vocativo(fala))
    assert p is not None and p.tipo == tipo


def test_rede_social_e_o_assunto():
    p = detectar("escreve um post para o Instagram sobre o meu novo vídeo")
    assert p.rede == "Instagram" and p.sobre == "para o Instagram sobre o meu novo vídeo"


@pytest.mark.parametrize("fala", [
    "escrevi um post ontem",                 # relato, não ordem
    "como escrever um email formal?",        # pergunta
    "escreve um script em Python",           # é do agente de código
    "o que escreveste?",
    "manda um email",
])
def test_nao_e_pedido_de_escrita(fala):
    assert detectar(fala) is None


def test_na_vps_sem_o_pc_diz_que_e_do_pc():
    assert pedido_do_pc("escreve um email para o professor a dizer que vou faltar") == \
        "escrever rascunhos no PC"


# ------------------------------------------------------------------ limpeza
def test_limpeza_tira_preambulo_assunto_e_fecho():
    assert limpar_rascunho(RESPOSTA_DO_MODELO) == RASCUNHO_LIMPO


@pytest.mark.parametrize("bruto,limpo", [
    ("<think>hmm</think>Sim, pode contar comigo!", "Sim, pode contar comigo!"),
    ('"Sim, pode contar comigo!"', "Sim, pode contar comigo!"),
    ("**Novo vídeo!** Vem ver #ia #tecnologia", "Novo vídeo! Vem ver #ia #tecnologia"),
    ("## Ideias\n- gravar\n- editar", "Ideias\n- gravar\n- editar"),
    # Começa por "Claro" mas é TEXTO (comprido, sem dois-pontos): fica.
    ("Claro que vou, professor, amanhã estarei lá sem falta às oito.",
     "Claro que vou, professor, amanhã estarei lá sem falta às oito."),
])
def test_limpeza_casos(bruto, limpo):
    assert limpar_rascunho(bruto) == limpo


# ------------------------------------------------------------------ destino
@pytest.mark.parametrize("rapido,titulo,caret,terminal,destino", [
    (False, "Documento1 - Word", False, False, "foco"),
    (False, "Página qualquer - Google Chrome", True, False, "foco"),     # caixa em foco
    # 23/10: sem caret visível também vai à janela da frente (Chrome,
    # Discord, Spotify, WhatsApp quase nunca o mostram) — antes ia ao Bloco.
    (False, "Página qualquer - Google Chrome", False, False, "foco"),
    (False, "Discord", False, False, "foco"),
    (False, "Program Manager", False, False, "bloco"),                    # ambiente de trabalho
    (False, "J.A.R.V.I.S - Google Chrome", True, False, "bloco"),        # o próprio painel
    (False, "Windows PowerShell", True, True, "bloco"),                  # terminal: nunca
    (False, "", False, False, "bloco"),
    (True, "Documento1 - Word", True, False, "bloco"),                   # pela Siri
])
def test_onde_colar(rapido, titulo, caret, terminal, destino):
    assert escolher_destino(rapido, titulo, caret, terminal) == destino


# ----------------------------------------------------------------- execução
def _pedido():
    return detectar("escreve um email para o professor a dizer que amanhã vou faltar")


def test_escreve_e_cola_na_caixa_em_foco_sem_enviar():
    llm, tec = LLMDuble(RESPOSTA_DO_MODELO), TecladoDuble()
    r = escrever(_pedido(), llm, tec, nome="Tiago", fatos="O usuário se chama Tiago",
                 caret=lambda: True, abrir_bloco=lambda: pytest.fail("não devia abrir"))
    assert r.ok and r.onde == "foco"
    assert r.frase == "Escrevi o rascunho; revê antes de enviar."
    assert tec.colados == [RASCUNHO_LIMPO]
    # Sem o teto de tokens do modo rápido durante o rascunho, reposto depois.
    assert llm.limite_durante == 0 and llm.limite_tokens == 160
    sistema = llm.vistos[0][0]["content"]
    assert "Português do Brasil" in sistema and "Tiago" in sistema
    assert "Sem linha de assunto" in sistema


def test_sem_caixa_em_foco_abre_um_bloco_de_notas():
    llm, tec = LLMDuble("Sim, combinado!"), TecladoDuble(titulo="Explorador de Arquivos")
    abertos = []
    r = escrever(detectar("escreve uma resposta a dizer que sim"), llm, tec,
                 caret=lambda: False, abrir_bloco=lambda: abertos.append(1) or 1234)
    assert r.ok and r.onde == "bloco" and abertos == [1]
    assert tec.colados == ["Sim, combinado!"]
    assert "Bloco de notas" in r.frase and "revê antes de enviar" in r.frase


def test_bloco_que_nao_abre_nao_cola_noutro_sitio():
    tec = TecladoDuble(titulo="")
    r = escrever(_pedido(), LLMDuble("Olá, professor, amanhã falto."), tec,
                 caret=lambda: False, abrir_bloco=lambda: None)
    assert not r.ok and tec.colados == [] and r.rascunho


def test_sem_assunto_pergunta_e_nao_chama_o_modelo():
    llm = LLMDuble("x")
    r = escrever(detectar("escreve um email"), llm, TecladoDuble())
    assert not r.ok and "sobre o quê" in r.frase and llm.vistos == []


def test_sem_teclado_nao_escreve():
    r = escrever(_pedido(), LLMDuble("x"), None)
    assert not r.ok and "PC" in r.frase


def test_erro_ao_colar_e_dito():
    class Bloqueado(TecladoDuble):
        def colar_texto(self, texto):
            raise RuntimeError("o PC está bloqueado")

    r = escrever(_pedido(), LLMDuble("Olá, professor."), Bloqueado(), caret=lambda: True)
    assert not r.ok and "bloqueado" in r.frase


# ------------------------------------------------------------ no assistente
def test_no_assistente(tmp_path, monkeypatch):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, RESPOSTA_DO_MODELO)
    a.teclado = TecladoDuble(titulo="Documento1 - Word")
    monkeypatch.setattr(esc, "ha_caret_no_foco", lambda: True)
    eventos = list(a.ask("Jarvis, escreve um email para o professor a dizer que "
                         "amanhã vou faltar"))
    final = [e for e in eventos if e.kind == "done"][-1]
    assert final.text == "Escrevi o rascunho; revê antes de enviar."
    assert final.timings["modo"] == "escrever"
    assert a.teclado.colados == [RASCUNHO_LIMPO]
    assert [e.text for e in eventos if e.kind == "escrever"] == [RASCUNHO_LIMPO]


def test_no_assistente_pela_siri_vai_para_o_bloco(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "Sim, combinado!")
    a.teclado = TecladoDuble(titulo="Documento1 - Word")
    a.modo_rapido = True
    abertos = []
    a._abrir_bloco_do_ditado = lambda: abertos.append(1) or 99
    final = [e for e in a.ask("escreve uma resposta a dizer que sim") if e.kind == "done"][-1]
    assert abertos == [1] and "Bloco de notas" in final.text


# ------------------------------------------------- Teclado.colar_texto (real)
@pytest.mark.skipif(sys.platform != "win32", reason="o teclado é só Windows")
def test_colar_texto_mantem_paragrafos_e_recusa_terminal(monkeypatch):
    from adapters.teclado import Teclado

    t = Teclado()
    colados = []
    monkeypatch.setattr(Teclado, "_colar", lambda self, x: colados.append(x) or True)
    monkeypatch.setattr(Teclado, "foco_e_terminal", lambda self: False)
    assert t.colar_texto("Olá,\n\nAté\tamanhã.") == len("Olá,\n\nAté amanhã.")
    assert colados == ["Olá,\r\n\r\nAté amanhã."]           # Tab fora, linhas ficam
    monkeypatch.setattr(Teclado, "foco_e_terminal", lambda self: True)
    with pytest.raises(RuntimeError, match="terminal"):
        t.colar_texto("dir\nshutdown /s")
    assert len(colados) == 1
