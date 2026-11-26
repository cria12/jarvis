# -*- coding: utf-8 -*-
"""Separação de raciocínio e resposta em modelos que pensam em voz alta.

O DeepSeek-R1 emite `<think>...</think>` antes de responder. Aqui a resposta
vira ÁUDIO: sem este filtro o assistente passaria meio minuto falando o
próprio rascunho antes de dizer algo útil.
"""
from __future__ import annotations

import pytest

from core.pensamento import FiltroPensamento, limpar, separar


def _passar(tokens):
    """Roda uma lista de pedaços pelo filtro e devolve (resposta, raciocínio)."""
    f = FiltroPensamento()
    saida = "".join(p for t in tokens for p in f.push(t))
    saida += f.flush()
    return saida, f.pensamento


# ------------------------------------------------------------- texto pronto
def test_limpar_remove_o_bloco():
    assert limpar("<think>rascunho</think>Resposta.") == "Resposta."


def test_limpar_aguenta_varios_blocos():
    """Non-greedy: dois blocos não podem virar um só engolindo a resposta."""
    texto = "<think>a</think>Primeira. <think>b</think>Segunda."
    assert limpar(texto) == "Primeira. Segunda."


def test_bloco_aberto_e_nunca_fechado_nao_vira_fala():
    """Acontece quando a geração é interrompida no meio do raciocínio."""
    assert limpar("Oi. <think>estava pensando quando cortaram") == "Oi."


def test_separar_devolve_os_dois_lados():
    resposta, raciocinio = separar("<think>penso logo</think>Existo.")
    assert resposta == "Existo." and raciocinio == "penso logo"


def test_texto_sem_tag_passa_intacto():
    assert limpar("Resposta normal, sem raciocínio.") == "Resposta normal, sem raciocínio."


# --------------------------------------------------------------- streaming
def test_a_tag_chega_partida_entre_tokens():
    """O caso que um re.sub no final não resolveria.

    O modelo entrega "<", "th", "ink", ">" em pedaços separados; quem só olha
    o pedaço atual nunca vê a tag inteira.
    """
    resposta, raciocinio = _passar(
        ["<", "th", "ink", ">", "deixa eu ver", "</", "think", ">",
         "São ", "quinze ", "horas."])
    assert resposta == "São quinze horas."
    assert raciocinio == "deixa eu ver"


def test_o_menor_que_nao_vaza_para_o_tts():
    """Um "<" solto viraria "menor que" falado em voz alta."""
    resposta, _ = _passar(["Custa ", "<", "think", ">nada<", "/think", ">", " reais."])
    assert "<" not in resposta and "think" not in resposta


def test_texto_antes_do_raciocinio_e_preservado():
    resposta, _ = _passar(["Certo. ", "<think>", "hmm", "</think>", "Pronto."])
    assert resposta == "Certo. Pronto."


def test_interrupcao_dentro_do_raciocinio_nao_solta_nada():
    """Barge-in no meio do pensamento: nada disso é resposta."""
    f = FiltroPensamento()
    saida = "".join(p for p in f.push("<think>estava no meio"))
    assert saida == "" and f.flush() == ""
    assert "estava no meio" in f.pensamento


def test_streaming_sem_tag_nenhuma_passa_token_a_token():
    """Modelo que não raciocina não pode ser atrasado pelo filtro."""
    f = FiltroPensamento()
    assert list(f.push("Olá")) == ["Olá"]
    assert list(f.push(" mundo.")) == [" mundo."]


def test_o_filtro_nao_segura_texto_util_esperando_tag():
    """Ele só retém um rabo do tamanho de "<think>", nunca a resposta toda."""
    f = FiltroPensamento()
    saida = "".join(f.push("uma resposta bem longa que precisa fluir agora"))
    assert saida.startswith("uma resposta bem longa")
    assert len(saida) >= len("uma resposta bem longa que precisa fluir agora") - len("<think>")


@pytest.mark.parametrize("modelo,esperado", [
    ("deepseek-r1:7b", True),
    ("deepseek-r1:8b-llama-distill-q4_K_M", True),
    ("qwq:32b", True),
    ("qwen3:8b", False),
    ("deepseek-coder:7b", False),   # coder NÃO é modelo de raciocínio
    ("", False),
])
def test_quem_e_modelo_de_raciocinio(modelo, esperado):
    from adapters.llm_ollama import _raciocina

    assert _raciocina(modelo) is esperado


# ------------------------------------- adapter: fallback e streaming filtrado
class ClienteFalso:
    """Ollama de mentira: entrega os pedaços que mandarmos."""

    def __init__(self, pedacos, instalados=("qwen3:8b",), thinking=""):
        self.pedacos = pedacos
        # None = Ollama fora do ar (list() estoura, como o cliente real).
        self.instalados = None if instalados is None else list(instalados)
        self.thinking = thinking
        self.modelo_usado = None
        self.fechado = False

    def list(self):
        if self.instalados is None:
            raise ConnectionError("ollama fora do ar")
        return {"models": [{"model": n} for n in self.instalados]}

    def chat(self, model, messages, stream=False, **kw):
        self.modelo_usado = model
        if not stream:
            return {"message": {"content": "".join(self.pedacos),
                                "thinking": self.thinking, "tool_calls": []}}
        cliente = self

        class _S:
            def __iter__(self):
                for p in cliente.pedacos:
                    yield {"message": {"content": p}}

            def close(self):
                cliente.fechado = True
        return _S()


def _llm(pedacos, modelo="deepseek-r1:7b", instalados=("deepseek-r1:7b",),
         reserva="qwen3:8b", **kw):
    from adapters.llm_ollama import OllamaLLM
    from core.config import LLMCfg

    cfg = LLMCfg(model=modelo, modelo_reserva=reserva)
    llm = OllamaLLM.__new__(OllamaLLM)
    llm.cfg = cfg
    llm.client = ClienteFalso(pedacos, instalados=instalados, **kw)
    llm.model = modelo
    llm.pensamento = ""
    llm.aviso = ""
    llm.disponivel = True
    llm._escolher_modelo()
    return llm


def test_o_stream_do_deepseek_sai_sem_raciocinio():
    llm = _llm(["<think>", "vou calcular", "</think>", "São ", "quinze horas."])
    assert "".join(llm.stream([])) == "São quinze horas."
    assert "vou calcular" in llm.pensamento


def test_modelo_que_nao_raciocina_nao_paga_o_filtro():
    """Um qwen3 que escrevesse "<think>" por acaso não deve ser censurado."""
    llm = _llm(["texto <think> literal"], modelo="qwen3:8b",
               instalados=("qwen3:8b",))
    assert "".join(llm.stream([])) == "texto <think> literal"


def test_campo_thinking_separado_tambem_e_capturado():
    """Ollama recente devolve o raciocínio fora do texto."""
    from adapters.llm_ollama import OllamaLLM
    from core.config import LLMCfg

    llm = OllamaLLM.__new__(OllamaLLM)
    llm.cfg = LLMCfg(model="deepseek-r1:7b")
    llm.model = "deepseek-r1:7b"
    llm.pensamento = ""
    llm.client = ClienteFalso(["Resposta."], thinking="pensei nisso")
    d = llm.decidir([], [])
    assert d["texto"] == "Resposta." and llm.pensamento == "pensei nisso"


def test_modelo_nao_baixado_cai_para_a_reserva_avisando():
    """Trocar o modelo e esquecer o pull deixava o assistente mudo."""
    llm = _llm(["oi"], modelo="deepseek-r1:7b", instalados=("qwen3:8b",))
    assert llm.model == "qwen3:8b"
    assert "ollama pull deepseek-r1:7b" in llm.aviso
    assert llm.disponivel is True


def test_sem_reserva_disponivel_ele_diz_o_que_falta():
    llm = _llm(["oi"], modelo="deepseek-r1:7b", instalados=("gemma2:2b",),
               reserva="qwen3:8b")
    assert llm.disponivel is False and "ollama pull" in llm.aviso


def test_ollama_fora_do_ar_nao_derruba_a_construcao():
    """Ele pode subir depois; derrubar o assistente por isso seria pior."""
    llm = _llm(["oi"], instalados=None)
    assert llm.disponivel is False and "não respondeu" in llm.aviso


def test_barge_in_fecha_o_stream_sem_estourar():
    """Regressão: um `yield` no `finally` quebraria o close() do barge-in."""
    llm = _llm(["<think>a</think>", "uma ", "resposta ", "longa"])
    g = llm.stream([])
    assert next(g) == "uma "
    g.close()                       # é isto que o barge-in faz
    assert llm.client.fechado is True


def test_a_fabrica_recusa_provedor_desconhecido():
    """Escrever `provider: openai` e receber um Ollama seria pior que o erro."""
    import pytest as _p

    from adapters.llm import criar_llm
    from core.config import LLMCfg

    with _p.raises(ValueError, match="desconhecido"):
        criar_llm(LLMCfg(model="x", provider="openai"))


# ----------------------------------------- LaTeX não pode virar áudio
@pytest.mark.parametrize("bruto,esperado", [
    (r"\[ 3 \text{caixas} \times 7 = 21 \]", "3 caixas vezes 7 = 21"),
    (r"A resposta é \boxed{16}", "A resposta é 16"),
    (r"\( \frac{21}{3} = 7 \)", "21 sobre 3 = 7"),
    (r"desconto de \(10\%\)", "desconto de 10 por cento"),
    (r"$$x \div y$$", "x dividido por y"),
    (r"\(a \leq b\)", "a menor ou igual a b"),
])
def test_latex_vira_palavra_falada(bruto, esperado):
    """O DeepSeek-R1 responde matemática em notação, e o TTS lê literalmente.

    Verificado ao vivo: "3 caixas vezes 7 maçãs" saía do sintetizador como
    "barra colchete 3 barra text chaves caixas barra times".
    """
    from core.generator import limpar_para_fala

    assert limpar_para_fala(bruto) == esperado


def test_texto_sem_latex_nao_e_maltratado():
    """A limpeza não pode estragar quem já estava certo."""
    from core.generator import limpar_para_fala

    for frase in ("São 21 maçãs.", "Custa R$ 100 reais.",
                  "O contrato prevê multa de 3 aluguéis."):
        assert limpar_para_fala(frase).replace("  ", " ") == frase.replace("$ ", " ")


def test_barra_invertida_nunca_sobra_para_o_tts():
    from core.generator import limpar_para_fala

    sujo = r"\[\alpha + \beta \times \gamma\] e \unknowncmd{coisa}"
    assert "\\" not in limpar_para_fala(sujo)


def test_emoji_nao_chega_ao_sintetizador():
    """Visto ao vivo: o fatiador mandou "😊" sozinho como frase, e o TTS falou."""
    from core.generator import limpar_para_fala

    assert limpar_para_fala("Oi! Estou bem 😊") == "Oi! Estou bem"
    assert limpar_para_fala("😊") == ""
    assert limpar_para_fala("Pronto ✅ e 🎉 acabou") == "Pronto e acabou"


def test_a_limpeza_de_emoji_nao_come_pontuacao_nem_conta():
    from core.generator import limpar_para_fala

    assert limpar_para_fala("A + B = C") == "A + B = C"
    assert limpar_para_fala("São 21 maçãs; sobram 16.") == "São 21 maçãs; sobram 16."
