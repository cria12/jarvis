"""A decisão do modelo corre em paralelo com a busca (27/10: "melhore a
velocidade de resposta do jarvis"). Medido: a busca custava ~0,7 s em cada
pergunta ANTES de o modelo começar a ler o prompt."""
from __future__ import annotations

import threading
import time

from core.decisao_adiantada import DecisaoAdiantada
from tests.test_voice import LLMDecideFalando, _FerrQueGrava, montar_assistente


class _LLMLento:
    """decidir_stream que espera `atraso` antes do 1º pedaço (o prompt a ser lido)."""

    def __init__(self, pedacos, atraso=0.0):
        self.pedacos, self.atraso = pedacos, atraso
        self.inicio = None
        self.fechado = threading.Event()

    def decidir_stream(self, messages, tools, stop_flag=None):
        self.inicio = time.perf_counter()
        try:
            time.sleep(self.atraso)
            for p in self.pedacos:
                if stop_flag is not None and stop_flag():
                    return
                yield {"texto": p}
                time.sleep(0.01)
        finally:
            self.fechado.set()


def test_eventos_saem_pela_ordem_e_terminam():
    d = DecisaoAdiantada(_LLMLento(["Olá. ", "Tudo ", "bem."]), [], [{"role": "system"}], [{}])
    assert [e["texto"] for e in d.eventos()] == ["Olá. ", "Tudo ", "bem."]


def test_cancelar_fecha_o_pedido_ao_modelo():
    llm = _LLMLento(["a"] * 200)
    d = DecisaoAdiantada(llm, [], [], [])
    d.cancelar()
    assert llm.fechado.wait(2.0)


def test_erro_do_modelo_chega_a_quem_consome():
    class Partido:
        def decidir_stream(self, *a, **k):
            raise TimeoutError("Ollama parou")
            yield  # pragma: no cover

    d = DecisaoAdiantada(Partido(), [], [], [])
    try:
        list(d.eventos())
    except TimeoutError:
        pass
    else:
        raise AssertionError("o erro tinha de passar")


def _com_busca_lenta(a, segundos, com_contexto=False):
    """O retriever do dublê, mas a demorar como o do PC (e5 + reranker)."""
    real = a.retriever.retrieve

    class Lento:
        def retrieve(self, q):
            time.sleep(segundos)
            return real(q)

    a.retriever = Lento()
    a.reranker = object()           # há reranker: é o PC, vale adiantar


def test_a_decisao_comeca_antes_de_a_busca_acabar(tmp_path):
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=ferr)
    a.llm = _LLMLento(["A capital da Austrália é Canberra."])
    _com_busca_lenta(a, 0.3)
    t0 = time.perf_counter()
    eventos = list(a.ask("qual é a capital da Austrália"))
    assert a.llm.inicio - t0 < 0.2                    # não esperou os 0,3 s da busca
    final = eventos[-1]
    assert final.kind == "done" and final.text == "A capital da Austrália é Canberra."
    assert final.timings["modo"] == "conversa"


def test_com_documentos_a_adiantada_e_cancelada_e_responde_dos_documentos(tmp_path):
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "Segundo o contrato, a multa é de três aluguéis.",
                          com_contexto=True, ferramentas=ferr)
    lento = _LLMLento(["resposta de conversa que não pode sair"] * 50, atraso=0.05)
    lento.stream = a.llm.stream                        # a geração com documentos
    a.llm = lento
    _com_busca_lenta(a, 0.1, com_contexto=True)
    eventos = list(a.ask("qual é a multa do contrato"))
    final = eventos[-1]
    assert final.timings["modo"] == "documentos"
    assert "três aluguéis" in final.text and "não pode sair" not in final.text
    assert lento.fechado.wait(2.0)                     # o pedido adiantado foi fechado


def test_ferramenta_pedida_na_adiantada_corre_como_antes(tmp_path):
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=ferr)
    a.llm = LLMDecideFalando(["Vou ", "abrir"], chamada_em=1,
                             chamada={"nome": "abrir_programa",
                                      "argumentos": {"alvo": "bloco de notas"}})
    _com_busca_lenta(a, 0.05)
    list(a.ask("abre aquele programa de notas"))
    assert ferr.chamadas == ["abrir_programa"]


def test_sem_reranker_nao_adianta(tmp_path):
    """VPS: a busca é vazia e instantânea — nada a sobrepor."""
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=_FerrQueGrava())
    assert a._adiantar_decisao("olá", [], None) is None


def test_primeira_frase_longa_sai_na_virgula():
    from core.generator import SentenceStreamer

    f = SentenceStreamer()
    texto = ("A fotossíntese é o processo pelo qual as plantas convertem a luz do sol, "
             "dióxido de carbono e água em energia. Fim.")
    saidas = []
    for i in range(0, len(texto), 5):
        saidas += list(f.push(texto[i:i + 5]))
    saidas.append(f.flush())
    assert saidas[0].endswith("luz do sol,")              # a voz começa aqui
    assert "".join(s for s in saidas if s).count("3,5") == 0
    curta = SentenceStreamer()
    assert list(curta.push("Tem 3,5 metros, mais ou menos")) == []   # curta: espera o ponto


def test_busca_que_falha_nao_deixa_inventar_o_que_e_de_agora(tmp_path):
    """27/10: DuckDuckGo em baixo e "quem ganhou o último jogo do Benfica?"
    virou um resultado inventado. A conversa que se segue leva o aviso."""
    from core.assistant import AVISO_BUSCA_FALHOU

    class FerrSemNet:
        def executar(self, nome, argumentos):
            return {"ok": False, "tipo": "web", "texto": "nenhum motor respondeu"}

    a = montar_assistente(tmp_path, "Não consegui pesquisar agora.", com_contexto=False,
                          ferramentas=FerrSemNet())
    lido = []
    llm = LLMDecideFalando([], chamada_em=0,
                           chamada={"nome": "buscar_na_web", "argumentos": {"consulta": "benfica"}})
    original = llm.stream

    def stream(messages, stop_flag=None):
        lido.append(messages)
        return original(messages, stop_flag)

    llm.stream = stream
    llm.texto = "Não consegui pesquisar agora."
    a.llm = llm
    eventos = list(a.ask("quem ganhou o último jogo do Benfica"))
    assert any(e.kind == "acao_ok" and "busca falhou" in e.text for e in eventos)
    assert AVISO_BUSCA_FALHOU in lido[-1][-1]["content"]


def test_localhost_do_ollama_vira_127(tmp_path, monkeypatch):
    """27/10: "localhost" no Windows custava 2 s por ligação (IPv6 primeiro)."""
    from core.config import load_config, sem_localhost

    assert sem_localhost("http://localhost:11434") == "http://127.0.0.1:11434"
    assert sem_localhost("https://localhost:8443") == "https://localhost:8443"   # certificado
    assert sem_localhost("http://localhostx.pt") == "http://localhostx.pt"
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11434")
    assert load_config().llm.host == "http://127.0.0.1:11434"
