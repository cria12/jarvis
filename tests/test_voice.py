"""Testes da lógica de voz, com VAD e LLM substituídos por dublês.

O VAD real é uma rede neural: alimentá-lo com áudio sintético tornaria os
testes lentos e, pior, instáveis — um ajuste de limiar quebraria tudo. Aqui
substituímos a probabilidade por um roteiro fixo, então testamos a MÁQUINA DE
ESTADOS (preroll, fim de turno, descarte de ruído curto, teto de duração), que
é onde os erros de verdade acontecem.
"""
from __future__ import annotations

import sys
from typing import List, Optional

import pytest

from core.config import AudioCfg


def montar_detector(cfg: AudioCfg, probs: List[float]):
    """TurnDetector com o VAD trocado por uma sequência fixa de probabilidades."""
    from adapters.audio import TurnDetector

    td = TurnDetector(cfg)
    sequencia = iter(probs)

    def vad_falso(_frame: bytes) -> float:
        try:
            return next(sequencia)
        except StopIteration:
            return 0.0

    td._vad = vad_falso  # type: ignore[assignment]
    td._vad.reset = lambda: None  # type: ignore[attr-defined]
    return td


def rodar(td, n_quadros: int, cfg: AudioCfg) -> Optional[bytes]:
    quadro = b"\x00\x00" * cfg.frame_samples
    for _ in range(n_quadros):
        saida = td.process(quadro)
        if saida is not None:
            return saida
    return None


@pytest.fixture
def cfg() -> AudioCfg:
    # 32 ms por quadro: fala mínima 5 quadros, silêncio 16, preroll 10.
    return AudioCfg(vad_speech_ms=160, vad_silence_ms=500, vad_preroll_ms=320,
                    min_utterance_ms=350, max_utterance_s=2)


def test_turno_fecha_apos_silencio(cfg):
    # 5 quadros de fala abrem o turno, 30 continuam, 16 de silêncio fecham.
    probs = [0.9] * 35 + [0.0] * 16
    td = montar_detector(cfg, probs)
    audio = rodar(td, len(probs), cfg)
    assert audio is not None, "o turno deveria ter sido encerrado pelo silêncio"


def test_preroll_entra_no_audio_do_turno(cfg):
    """Sem preroll, a primeira sílaba se perde. Verificamos que ele é incluído."""
    probs = [0.9] * 40 + [0.0] * 16
    td = montar_detector(cfg, probs)
    audio = rodar(td, len(probs), cfg)
    quadros = len(audio) // (cfg.frame_samples * 2)
    # 5 quadros para abrir + 35 de fala + 16 de silêncio = 56;
    # com preroll o buffer começa antes disso.
    assert quadros > 40, f"preroll ausente: só {quadros} quadros no turno"


def test_ruido_curto_e_descartado(cfg):
    """Um clique ou tosse não pode virar uma pergunta."""
    probs = [0.9] * 6 + [0.0] * 16   # abre o turno, mas dura pouquíssimo
    td = montar_detector(cfg, probs)
    audio = rodar(td, len(probs), cfg)
    assert audio is None, "ruído abaixo de min_utterance_ms deveria ser descartado"


def test_fala_continua_e_cortada_pelo_teto(cfg):
    """Ruído contínuo (TV ligada) não pode gravar para sempre."""
    probs = [0.9] * 500
    td = montar_detector(cfg, probs)
    audio = rodar(td, 500, cfg)
    assert audio is not None
    duracao = len(audio) / 2 / cfg.sample_rate
    assert duracao <= cfg.max_utterance_s + 0.5


def test_fala_intermitente_nao_abre_turno(cfg):
    """Picos isolados de VAD não podem abrir um turno."""
    probs = ([0.9] * 3 + [0.0] * 3) * 20   # nunca atinge 5 quadros seguidos
    td = montar_detector(cfg, probs)
    assert rodar(td, len(probs), cfg) is None
    assert not td.falando


def test_reset_limpa_o_estado(cfg):
    probs = [0.9] * 20
    td = montar_detector(cfg, probs)
    rodar(td, 20, cfg)
    assert td.falando
    td.reset()
    assert not td.falando and td.quadros_fala_seguidos == 0


# --------------------------------------------------------- orquestrador
class LLMFalso:
    """Emite tokens em pedaços, como o Ollama faria.

    Espelha o contrato do adapter real: o `finally` marca que o stream foi
    encerrado. É isso que garante, no código de produção, que a geração para de
    consumir GPU quando o usuário interrompe — sem depender do coletor de lixo.
    """

    def __init__(self, texto: str):
        self.texto = texto
        self.completou = False
        self.fechado = False

    def stream(self, messages, stop_flag=None):  # noqa: ARG002
        try:
            for i in range(0, len(self.texto), 4):
                if stop_flag is not None and stop_flag():
                    return
                yield self.texto[i:i + 4]
            self.completou = True
        finally:
            self.fechado = True

    def warmup(self):
        pass


def montar_assistente(tmp_path, texto_resposta: str, com_contexto: bool = True,
                      modo_estrito: bool = False, ferramentas=None):
    from core.assistant import Assistant
    from core.config import (AudioCfg, Config, EmbeddingsCfg, LLMCfg,
                             MemoryCfg, PathsCfg, RerankerCfg, RetrievalCfg)
    from core.retriever import RetrievalResult, RetrievedChunk

    cfg = Config(
        paths=PathsCfg(documents=tmp_path / "d", vectordb=tmp_path / "v",
                       models=tmp_path / "m", database=tmp_path / "j.db"),
        llm=LLMCfg(model="x"), embeddings=EmbeddingsCfg(model="x", dim=8),
        reranker=RerankerCfg(model="x", enabled=False),
        retrieval=RetrievalCfg(responder_sem_contexto=not modo_estrito),
        audio=AudioCfg(), memory=MemoryCfg(),
    )
    assistente = Assistant.__new__(Assistant)   # evita carregar modelos reais
    assistente.cfg = cfg
    assistente.llm = LLMFalso(texto_resposta)
    assistente.ferramentas = ferramentas   # None = sem web nem abertura de apps

    # Onda 1: o orquestrador consulta segurança antes de agir. O dublê usa um
    # SecurityManager REAL (é código puro, sem I/O) para que os testes exerçam
    # a mesma barreira que roda em produção.
    from core.seguranca import SecurityManager
    assistente.seguranca = SecurityManager()
    assistente.catalogo = None
    assistente.janelas = None

    from core.aula import ModoAula
    from core.cooldown import CooldownManager
    assistente.cooldown = CooldownManager()
    assistente.aula = ModoAula(catalogo=None, cooldown=assistente.cooldown)

    from core.memory import ConversationMemory
    assistente.memory = ConversationMemory(cfg.paths.database, "teste", 6)

    class RetrieverFalso:
        def retrieve(self, q):
            chunks = [RetrievedChunk(text="A multa é de três aluguéis.",
                                     file_name="contrato.md", source_path="contrato.md",
                                     page=3, section="Cláusula 5",
                                     fusion_score=0.9, rerank_score=-0.4)]
            return RetrievalResult(query=q, chunks=chunks if com_contexto else [],
                                   confident=com_contexto, best_score=-0.4 if com_contexto else -3.9)

    assistente.retriever = RetrieverFalso()
    return assistente


def test_assistente_emite_eventos_na_ordem_certa(tmp_path):
    a = montar_assistente(tmp_path, "Sim. A multa é de três aluguéis, segundo o contrato.")
    tipos = [e.kind for e in a.ask("Qual a multa?")]
    assert tipos[0] == "sources", "a UI precisa das fontes antes do texto"
    assert tipos[-1] == "done"
    assert "sentence" in tipos and "token" in tipos
    assert tipos.index("sentence") < tipos.index("done")


def test_frases_saem_completas_para_o_tts(tmp_path):
    a = montar_assistente(tmp_path, "Sim. A multa é de três aluguéis, segundo o contrato.")
    frases = [e.text for e in a.ask("Qual a multa?") if e.kind == "sentence"]
    assert len(frases) == 2
    assert frases[0] == "Sim."
    assert frases[1].endswith(".")


def test_sem_contexto_o_portao_bloqueia_as_fontes(tmp_path):
    a = montar_assistente(tmp_path, "Não encontrei isso nos seus documentos.",
                          com_contexto=False)
    eventos = list(a.ask("Qual a capital da Mongólia?"))
    fontes = [e for e in eventos if e.kind == "sources"][0]
    assert fontes.sources == [], "sem confiança, nenhuma citação pode ser exibida"
    assert fontes.timings["confident"] == 0.0


def test_interrupcao_aborta_e_nao_polui_a_memoria(tmp_path):
    """Barge-in: a resposta cortada não pode virar histórico da próxima pergunta."""
    a = montar_assistente(tmp_path, "Uma resposta bem longa que será interrompida no meio.")
    parar = False
    eventos = []
    for ev in a.ask("Qual a multa?", stop_flag=lambda: parar):
        eventos.append(ev)
        if ev.kind == "token" and len(eventos) > 6:
            parar = True
    assert not a.llm.completou, "a geração não deveria ter chegado ao fim"
    assert a.llm.fechado, "o stream do LLM precisa ser FECHADO, não abandonado"
    assert a.memory.recent() == [], "turno interrompido não pode entrar na memória"


def test_turno_completo_entra_na_memoria(tmp_path):
    a = montar_assistente(tmp_path, "A multa é de três aluguéis.")
    list(a.ask("Qual a multa?"))
    historico = a.memory.recent()
    assert [papel for papel, _ in historico] == ["user", "assistant"]


def test_modo_estrito_nao_chama_o_llm(tmp_path):
    """Com `responder_sem_contexto: false`, a inferência é CORTADA.

    Este é o modo para quem quer um assistente que só fale sobre o próprio
    acervo. A garantia não é textual (pedir ao modelo que recuse), é
    estrutural: o LLM não chega a ser chamado.
    """
    a = montar_assistente(tmp_path, "Santos Dumont foi um aviador brasileiro.",
                          com_contexto=False, modo_estrito=True)
    eventos = list(a.ask("Quem foi Santos Dumont?"))

    assert not a.llm.completou and not a.llm.fechado, "o LLM não pode nem ter sido iniciado"
    frases = [e.text for e in eventos if e.kind == "sentence"]
    assert frases == ["Não encontrei isso nos seus documentos."]
    final = [e for e in eventos if e.kind == "done"][0]
    assert final.timings.get("sem_contexto") == 1.0


def test_com_contexto_o_llm_e_chamado_normalmente(tmp_path):
    a = montar_assistente(tmp_path, "A multa é de três aluguéis.", com_contexto=True)
    list(a.ask("Qual a multa?"))
    assert a.llm.completou, "com contexto válido, a geração deve ocorrer"


def test_sem_contexto_o_padrao_e_conversar(tmp_path):
    """Padrão do projeto: sem contexto, o JARVIS CONVERSA em vez de recusar.

    O usuário pediu explicitamente isto — um assistente que só sabe dizer "não
    encontrei" é inútil para bate-papo e para perguntas gerais.
    """
    a = montar_assistente(tmp_path, "Estou bem, obrigado por perguntar.",
                          com_contexto=False)
    eventos = list(a.ask("Tudo bem com você?"))

    assert a.llm.completou, "o LLM deve ser chamado no modo conversa"
    frases = [e.text for e in eventos if e.kind == "sentence"]
    assert frases and "não encontrei" not in " ".join(frases).lower()


def test_modo_e_declarado_nos_eventos(tmp_path):
    """A UI precisa saber a procedência para não confundir o usuário."""
    com = montar_assistente(tmp_path, "A multa é de três aluguéis.", com_contexto=True)
    sem = montar_assistente(tmp_path, "Claro, posso conversar.", com_contexto=False)

    fontes_com = [e for e in com.ask("Qual a multa?") if e.kind == "sources"][0]
    fontes_sem = [e for e in sem.ask("Bom dia!") if e.kind == "sources"][0]

    assert fontes_com.timings["modo"] == "documentos"
    assert fontes_sem.timings["modo"] == "conversa"


def test_prompt_de_conversa_proibe_citar_documentos(tmp_path):
    """Sem contexto, o prompt não pode deixar o modelo fingir que leu arquivos."""
    from core.generator import build_messages
    from core.retriever import RetrievalResult

    vazio = RetrievalResult(query="x", chunks=[], confident=False)
    msgs = build_messages("Quem foi Santos Dumont?", vazio, [])
    sistema = msgs[0]["content"]

    assert "NUNCA diga nem sugira que a informação veio dos documentos" in sistema
    assert "CONTEXTO" not in msgs[-1]["content"], \
        "no modo conversa a pergunta vai sozinha, sem bloco de contexto vazio"


def test_microfone_e_liberado_ao_mutar(tmp_path, monkeypatch):
    """Mutar tem que SOLTAR o dispositivo, não só parar de ler quadros.

    Enquanto o stream existe, o Windows marca o microfone como "em uso" e
    outros programas podem não conseguir capturar — o usuário relatou que o
    assistente "desativou o microfone dele". Um assistente mudo não tem motivo
    para segurar o dispositivo.
    """
    import adapters.audio as audio

    class StreamFalso:
        def __init__(self, **kw):
            self.parado = False

        def start(self):
            pass

        def stop(self):
            self.parado = True

        def close(self):
            self.parado = True

    criados = []

    class SdFalso:
        @staticmethod
        def InputStream(**kw):
            s = StreamFalso(**kw)
            criados.append(s)
            return s

    monkeypatch.setattr(audio, "candidatos_de_entrada", lambda p: [(3, "teste")])
    monkeypatch.setattr(audio, "nome_do_dispositivo", lambda d, t="input": "mic de teste")
    monkeypatch.setitem(sys.modules, "sounddevice", SdFalso)

    mic = audio.MicrophoneStream(AudioCfg())
    assert not mic.aberto, "recém-construído deve deixar o microfone LIVRE"

    mic.resume()
    assert mic.aberto, "resume precisa assumir o dispositivo"

    mic.pause()
    assert not mic.aberto, "pause precisa LIBERAR o dispositivo"
    assert criados[-1].parado, "o stream precisa ser efetivamente fechado"

    mic.resume()
    assert mic.aberto, "precisa conseguir reassumir depois de liberar"
    mic.close()
    assert not mic.aberto


def test_vocativo_nao_envenena_a_busca():
    """Chamar o assistente pelo nome não pode virar termo de busca.

    Caso real: o acervo do usuário tem um documento sobre o "Jarvis AI".
    Perguntar "Jarvis, quem foi o campeão da Copa de 2026?" fazia o reranker
    casar pela palavra "Jarvis" e a pergunta entrava no modo DOCUMENTOS, onde
    a busca na web nem é oferecida. Medido: -0,665 com o vocativo (passava no
    portão) contra -1,857 sem ele (bloqueado).
    """
    from core.generator import remover_vocativo

    assert remover_vocativo("Jarvis, quem foi o campeão da Copa de 2026?") == \
        "quem foi o campeão da Copa de 2026?"
    assert remover_vocativo("Ei Jarvis, abre o navegador") == "abre o navegador"
    assert remover_vocativo("qual a cotação do dólar, Jarvis?") == "qual a cotação do dólar"
    # erros comuns do STT com o nome
    assert "quem" in remover_vocativo("Jarvís, quem descobriu o Brasil?").lower()


def test_vocativo_preservado_quando_e_o_assunto():
    """"Quem desenvolveu o Jarvis AI?" é sobre o Jarvis — não pode ser limpo."""
    from core.generator import remover_vocativo

    assert remover_vocativo("Quem desenvolveu o Jarvis AI?") == "Quem desenvolveu o Jarvis AI?"
    assert remover_vocativo("O Jarvis AI foi feito por quem?") == "O Jarvis AI foi feito por quem?"
    # Falha real, apanhada no teste ao vivo de 28/09: sem "AI" no fim, o nome
    # era tratado como vocativo e a busca virava "quem desenvolveu o".
    assert remover_vocativo("quem desenvolveu o jarvis?") == "quem desenvolveu o jarvis?"
    assert remover_vocativo("me fala sobre o jarvis") == "me fala sobre o jarvis"
    # Mas chamar pelo nome no fim continua a ser vocativo.
    assert remover_vocativo("obrigado jarvis") == "obrigado"
    assert remover_vocativo("que horas são, Jarvis?") == "que horas são"


def test_build_search_query_limpa_o_vocativo(tmp_path):
    from core.generator import build_search_query

    assert build_search_query("Jarvis, vai chover amanhã?", []) == "vai chover amanhã?"


# ------------------------------------------- AudioPlayer devolve o aparelho
class StreamFalso:
    """Conta aberturas e fechamentos, no lugar do PortAudio."""

    abertos = 0
    fechados = 0

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.ativo = False

    def start(self):
        self.ativo = True
        StreamFalso.abertos += 1

    def stop(self):
        self.ativo = False

    def close(self):
        StreamFalso.fechados += 1


def _player_com_stream_falso(monkeypatch, ocioso_s=0.15):
    """AudioPlayer real, PortAudio de mentira."""
    import sys
    import types

    from adapters import audio as ad

    sd = types.SimpleNamespace(
        OutputStream=StreamFalso,
        query_devices=lambda *a, **k: {"name": "falso", "hostapi": 0},
        query_hostapis=lambda *a, **k: {"name": "Windows WASAPI"},
    )
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    monkeypatch.setattr(ad, "candidatos_de_saida", lambda p=None: [(3, "teste")])
    monkeypatch.setattr(ad, "nome_do_dispositivo", lambda i, t="input": "falso")
    StreamFalso.abertos = StreamFalso.fechados = 0
    p = ad.AudioPlayer(22050, device=3)
    p.OCIOSO_S = ocioso_s
    return p


def test_o_player_nao_segura_o_alto_falante_ao_ser_criado(monkeypatch):
    """Regressão: ele ocupava a saída 24 h por dia, mesmo calado.

    Um processo de fundo segurando o endpoint de áudio atrapalha o resto do
    sistema — é a mesma falha que o microfone teve antes de `pause()` passar
    a fechar o stream.
    """
    p = _player_com_stream_falso(monkeypatch)
    try:
        assert p._stream is None, "o dispositivo ficou aberto sem ninguém falar"
        assert StreamFalso.fechados >= 1, "a sondagem não devolveu o aparelho"
        assert p.taxa_saida in (22050, 48000, 44100)
    finally:
        p.close()


def test_tocar_reabre_e_o_silencio_devolve(monkeypatch):
    import time as t

    p = _player_com_stream_falso(monkeypatch, ocioso_s=0.15)
    try:
        p.play(b"\x01\x02" * 50)
        assert p._stream is not None, "play precisa abrir o dispositivo"
        p.stop()                       # esvazia a fila; o vigia é que fecha
        for _ in range(100):
            if p._stream is None:
                break
            t.sleep(0.02)
        assert p._stream is None, "o aparelho não voltou para o sistema"
    finally:
        p.close()


def test_preparar_abre_sem_tocar_nada(monkeypatch):
    p = _player_com_stream_falso(monkeypatch, ocioso_s=5.0)
    try:
        p.preparar()
        assert p._stream is not None
        assert not p.tocando, "preparar não pode enfileirar áudio"
    finally:
        p.close()


def test_close_e_definitivo(monkeypatch):
    """Depois de close(), nem o vigia nem um play tardio reabrem o aparelho."""
    p = _player_com_stream_falso(monkeypatch)
    p.close()
    p.preparar()
    assert p._stream is None


# ---------------------------- chamar pelo nome não pode anular a ordem
@pytest.mark.parametrize("frase,esperado", [
    ("Jarvis, modo aula", "modo_aula"),
    ("Jarvis modo aula", "modo_aula"),
    ("ei Jarvis, modo aula", "modo_aula"),
    ("Jarvis, sair do modo aula", "sair_aula"),
    ("Jarvis, ativar modo aula", "modo_aula"),
    ("modo aula", "modo_aula"),
])
def test_vocativo_nao_engole_a_ordem_de_modo(tmp_path, frase, esperado):
    """Regressão relatada em uso: "Jarvis, modo aula" não ativava nada.

    Os detectores ancoram em `^`, então o vocativo empurrava o comando para
    fora do casamento — e chamar o assistente pelo nome é exatamente o mais
    natural de fazer em voz alta. A correção é central, no orquestrador.
    """
    from core.generator import remover_vocativo
    from core.tools import detectar_modo

    r = detectar_modo(remover_vocativo(frase))
    assert r is not None and r[0] == esperado


def test_o_orquestrador_ativa_a_aula_chamando_pelo_nome(tmp_path):
    """A correção precisa valer no fluxo de verdade, não só no detector."""
    a = montar_assistente(tmp_path, "resposta qualquer")
    eventos = [e for e in a.ask("Jarvis, modo aula")]
    assert a.aula.ativa, "dizer o nome dele desligou o comando"
    assert any(e.kind == "aula" for e in eventos)


def test_a_pergunta_com_vocativo_continua_inteira_para_o_llm(tmp_path):
    """Só os DETECTORES perdem o vocativo; a memória guarda o que foi dito."""
    a = montar_assistente(tmp_path, "Sim, a multa é de três aluguéis.")
    list(a.ask("Jarvis, qual a multa?"))
    guardado = [c for papel, c in a.memory.recent() if papel == "user"]
    assert guardado and guardado[-1] == "Jarvis, qual a multa?"


# ------------------------------------------- decisão em streaming (conversa)
class LLMDecideFalando(LLMFalso):
    """Dublê com `decidir_stream`: entrega pedaços e, opcionalmente, uma
    chamada de ferramenta em certa posição."""

    def __init__(self, pedacos, chamada_em=None, chamada=None, explode_em=None):
        super().__init__("resposta da geração normal.")
        self.pedacos = pedacos
        self.chamada_em = chamada_em
        self.chamada = chamada
        self.explode_em = explode_em
        self.decisao_fechada = False

    def decidir_stream(self, messages, tools, stop_flag=None):
        try:
            for i, p in enumerate(self.pedacos):
                if i == self.chamada_em:
                    yield {"chamada": self.chamada}
                if i == self.explode_em:
                    raise TimeoutError("Ollama parou de responder")
                yield {"texto": p}
            if self.chamada_em == len(self.pedacos):
                yield {"chamada": self.chamada}
        finally:
            self.decisao_fechada = True


class _FerrQueGrava:
    def __init__(self):
        self.chamadas = []

    def executar(self, nome, argumentos):
        self.chamadas.append(nome)
        return {"ok": True, "tipo": "abrir", "texto": "abri o bloco de notas"}


def test_resposta_direta_fala_a_primeira_frase_antes_do_fim(tmp_path):
    """Antes, a decisão devolvia tudo de uma vez: a voz esperava a última
    palavra. A primeira frase tem de sair antes de o modelo acabar."""
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=ferr)
    a.llm = LLMDecideFalando(["Olá! ", "Estou ", "bem, ", "obrigado."])
    eventos = []
    for e in a.ask("como correu o teu dia"):
        eventos.append(e)
        if e.kind == "sentence" and len(eventos) < 4:
            # Chegou uma frase e o dublê ainda não terminou de gerar.
            assert not a.llm.decisao_fechada
    frases = [e.text for e in eventos if e.kind == "sentence"]
    assert frases[0].startswith("Olá")
    final = eventos[-1]
    assert final.kind == "done" and final.timings["modo"] == "conversa"
    assert final.text == "Olá! Estou bem, obrigado."
    assert ferr.chamadas == []


def test_ferramenta_antes_da_primeira_frase_vence(tmp_path):
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=ferr)
    a.llm = LLMDecideFalando(["Vou ", "abrir"], chamada_em=1,
                             chamada={"nome": "abrir_programa",
                                      "argumentos": {"alvo": "bloco de notas"}})
    eventos = list(a.ask("abre aquele programa de notas"))
    assert ferr.chamadas == ["abrir_programa"]
    assert not any(e.kind == "sentence" and "Vou" in e.text for e in eventos)


def test_resposta_longa_ja_falada_ignora_ferramenta_tardia(tmp_path):
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=ferr)
    longa = ["Paris é a capital da França desde a Idade Média. ",
             "Fica às margens do rio Sena e tem mais de dois milhões de habitantes. ",
             "É conhecida pela Torre Eiffel e pelo Museu do Louvre."]
    a.llm = LLMDecideFalando(longa, chamada_em=3,
                             chamada={"nome": "abrir_programa", "argumentos": {}})
    eventos = list(a.ask("qual a capital da frança"))
    assert ferr.chamadas == []
    assert [e for e in eventos if e.kind == "done"][-1].timings["ferramenta_ignorada"] == 1.0


def test_preambulo_curto_nao_impede_a_ferramenta(tmp_path):
    """Visto ao vivo: "quem foi Pelé?" -> "Vou pesquisar sobre ele." e a
    chamada de busca vinha depois — e era ignorada. Resposta: só o preâmbulo."""
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=ferr)
    a.llm = LLMDecideFalando(["Vou pesquisar sobre ele. "], chamada_em=1,
                             chamada={"nome": "abrir_programa",
                                      "argumentos": {"alvo": "x"}})
    list(a.ask("quem foi Pelé"))
    assert ferr.chamadas == ["abrir_programa"]


def test_erro_a_meio_da_fala_nao_gera_segunda_resposta(tmp_path):
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=ferr)
    a.llm = LLMDecideFalando(["Primeira frase. ", "segunda"], explode_em=1)
    eventos = list(a.ask("conta uma história"))
    assert any(e.kind == "error" for e in eventos)
    assert not a.llm.completou, "a geração normal não pode começar por cima"
    assert [e for e in eventos if e.kind == "done"][-1].text == "Primeira frase."


def test_resposta_de_conversa_recebe_hora_memoria_e_estado_do_ditado(tmp_path):
    """O prompt de decisão SUBSTITUÍA o de sistema e perdia os fatos. Como a
    resposta de conversa sai dessa chamada, o modelo não sabia a hora nem o
    estado do ditado — e disse "o ditado está ligado" com ele desligado."""
    ferr = _FerrQueGrava()
    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=ferr)
    a.llm = LLMDecideFalando(["Não, está desligado."])
    visto = {}
    original = a.llm.decidir_stream

    def espiao(messages, tools, stop_flag=None):
        visto["mensagens"] = messages
        return original(messages, tools, stop_flag)

    a.llm.decidir_stream = espiao
    list(a.ask("o ditado está ligado?"))
    msgs = visto["mensagens"]
    # Na DECISÃO (PC, com ferramentas) tudo vai no início — é a ordem
    # validada; perto da pergunta, ela desviava a decisão de ir à web.
    assert "ditado (transcrição) está DESLIGADO" in msgs[0]["content"]
    assert "Agora são" in msgs[0]["content"]
    assert [m["role"] for m in msgs[1:]] == ["user"]


def test_sem_ferramentas_a_hora_vai_junto_a_pergunta(tmp_path):
    """VPS (sem ferramentas): o Ollama só reaproveita o INÍCIO do prompt que
    não mudou, e a hora muda a cada minuto — no topo, relia-se tudo (10,7 s)."""
    a = montar_assistente(tmp_path, "ok.", com_contexto=False)   # ferramentas=None
    visto = {}
    original = a.llm.stream

    def espiao(messages, stop_flag=None):
        visto["mensagens"] = messages
        return original(messages, stop_flag)

    a.llm.stream = espiao
    list(a.ask("o ditado está ligado?"))
    msgs = visto["mensagens"]
    assert "ditado (transcrição) está DESLIGADO" in msgs[0]["content"]
    assert "Agora são" not in msgs[0]["content"]
    assert msgs[-1]["role"] == "user"
    assert msgs[-2]["role"] == "system" and "Agora são" in msgs[-2]["content"]


def test_pelo_celular_so_a_ultima_troca(tmp_path):
    """A janela de histórico desliza e obriga a reler tudo; pelo celular
    fica só a última troca (2 mensagens) — 62 tokens/s no CPU da VPS."""
    a = montar_assistente(tmp_path, "ok.", com_contexto=False)
    for i in range(6):
        a.memory.add("user", f"pergunta {i}")
        a.memory.add("assistant", f"resposta {i}")
    visto = {}
    original = a.llm.stream

    def espiao(messages, stop_flag=None):
        visto["mensagens"] = messages
        return original(messages, stop_flag)

    a.llm.stream = espiao
    a.modo_rapido = True
    list(a.ask("e agora?"))
    conteudos = [m["content"] for m in visto["mensagens"] if m["role"] in ("user", "assistant")]
    assert conteudos[:-1] == ["pergunta 5", "resposta 5"]


def test_promessa_de_busca_sem_pedido_vira_busca(tmp_path):
    """"quem foi Pelé?" -> o modelo escreveu "vou buscar na internet" e não
    chamou a ferramenta: a resposta inteira era a promessa. O JARVIS cumpre."""
    from core.tools import NOME_BUSCA

    class FerrWeb(_FerrQueGrava):
        def executar(self, nome, argumentos):
            self.chamadas.append((nome, argumentos))
            return {"ok": False, "tipo": "web", "texto": "sem rede no teste"}

    ferr = FerrWeb()
    a = montar_assistente(tmp_path, "Pelé foi um jogador brasileiro.", com_contexto=False,
                          ferramentas=ferr)
    a.cfg.ferramentas.web.habilitada = True
    a.llm = LLMDecideFalando(["Para responder sobre Pelé, ", "vou buscar informações na internet."])
    list(a.ask("quem foi Pelé?"))
    assert ferr.chamadas and ferr.chamadas[0][0] == NOME_BUSCA
    assert ferr.chamadas[0][1] == {"consulta": "quem foi Pelé?"}
