"""Modo rápido (Siri): o que entra no prompt e o que fica de fora."""
from __future__ import annotations

import pytest

from core.tools import parece_continuacao


@pytest.mark.parametrize("pergunta", [
    "e a de Portugal?", "por quê?", "quantos anos ele tinha?", "onde fica isso?",
    "e depois?", "continua", "me conta mais detalhes", "e a Espanha?",
])
def test_continuacoes_levam_a_troca_anterior(pergunta):
    assert parece_continuacao(pergunta)


@pytest.mark.parametrize("pergunta", [
    "quem pintou a Mona Lisa?", "qual a capital da França?",
    "quem foi Albert Einstein?", "como funciona a fotossíntese nas plantas?",
])
def test_perguntas_soltas_dispensam_o_historico(pergunta):
    assert not parece_continuacao(pergunta)


class _LLMQueGrava:
    def __init__(self):
        self.mensagens = None
        self.limite_tokens = 0

    def stream(self, mensagens, stop_flag=None):
        self.mensagens = mensagens
        self.limite = self.limite_tokens
        yield "Leonardo da Vinci."


def _assistente(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "")
    a.llm = _LLMQueGrava()
    a.memory.add("user", "quem foi Einstein?")
    a.memory.add("assistant", "Einstein foi um físico alemão.")
    return a


def test_pergunta_solta_pela_siri_vai_sem_historico(tmp_path):
    """~180 tokens relidos (~3 s no CPU da VPS) sem servir para nada."""
    a = _assistente(tmp_path)
    a.modo_rapido = True
    list(a.ask("quem pintou a Mona Lisa?"))
    papeis = [m["role"] for m in a.llm.mensagens]
    assert "assistant" not in papeis, papeis
    assert a.llm.limite > 0, "o modo rápido tem teto de tokens"


def test_continuacao_pela_siri_leva_a_troca_anterior(tmp_path):
    a = _assistente(tmp_path)
    a.modo_rapido = True
    list(a.ask("e quantos anos ele tinha?"))
    assert any(m["role"] == "assistant" for m in a.llm.mensagens)


def test_fora_do_modo_rapido_nada_muda(tmp_path):
    a = _assistente(tmp_path)
    list(a.ask("quem pintou a Mona Lisa?"))
    assert any(m["role"] == "assistant" for m in a.llm.mensagens)
    assert a.llm.limite == 0


@pytest.mark.parametrize("dito,limpo", [
    ("como vai você poderia me dizer quem foi que pintou a Mona Lisa",
     "Quem pintou a Mona Lisa"),
    ("Oi, tudo bem? Me diz qual a capital da França", "Qual a capital da França"),
    ("eu queria saber o que é um buraco negro", "O que é um buraco negro"),
    ("Oi", "Oi"),
    ("como vai você?", "como vai você?"),
])
def test_cortesia_do_ditado_sai_antes_da_pergunta(dito, limpo):
    """Visto a 01/10: com a cortesia à frente, o modelo pequeno da VPS disse
    "não tenho informações sobre quem pintou a Mona Lisa"."""
    from core.tools import sem_cortesia

    assert sem_cortesia(dito) == limpo


def test_pela_siri_o_modelo_recebe_a_pergunta_limpa(tmp_path):
    a = _assistente(tmp_path)
    a.modo_rapido = True
    list(a.ask("como vai você poderia me dizer quem foi que pintou a Mona Lisa"))
    assert a.llm.mensagens[-1]["content"].endswith("Quem pintou a Mona Lisa")
    assert "como vai" not in a.llm.mensagens[-1]["content"]


def test_sem_documentos_a_conversa_nao_fala_de_arquivos(tmp_path):
    """Na VPS não há acervo: a moldura "não achei nos seus arquivos" e o
    "diga que não tem certeza" viravam recusa no modelo pequeno."""
    from core.assistant import RetrieverVazio
    from core.generator import PROMPT_GERAL

    a = _assistente(tmp_path)
    a.retriever = RetrieverVazio()
    a.modo_rapido = True
    list(a.ask("quem descobriu o Brasil?"))
    sistema = a.llm.mensagens[0]["content"]
    assert sistema.startswith(PROMPT_GERAL[:60])
    assert "arquivos pessoais" not in sistema


def test_com_documentos_o_prompt_do_pc_fica_igual(tmp_path):
    from core.generator import PROMPT_CONVERSA, build_messages
    from core.retriever import RetrievalResult

    msgs = build_messages("oi", RetrievalResult(query="oi", chunks=[], confident=False), [])
    assert msgs[0]["content"].startswith(PROMPT_CONVERSA[:60])


def test_e_entao_sem_resposta_pendente_pede_para_continuar(tmp_path):
    """Visto a 09/10: com o modelo rápido da nuvem a explicação já não é
    cortada, e um "e então?" solto recebia "Não compreendi a sua pergunta"."""
    from core.tools import PEDIDO_PARA_CONTINUAR

    a = _assistente(tmp_path)
    a.modo_rapido = True
    list(a.ask("e então?"))
    assert a.llm.mensagens[-1]["content"].endswith(PEDIDO_PARA_CONTINUAR)
    assert any(m["role"] == "assistant" for m in a.llm.mensagens), \
        "continuar precisa da resposta anterior"
