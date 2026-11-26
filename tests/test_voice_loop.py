"""Testes do VoiceLoop com toda a camada de áudio substituída por dublês.

Não dá para testar barge-in falando no microfone dentro de um CI. Então
trocamos microfone, VAD, STT, TTS e player por dublês e exercitamos a lógica
que realmente importa: transições de estado, corte do áudio, fechamento do
stream do LLM e higiene da memória.

Chamamos `_processar_turno` diretamente em vez de subir a thread do microfone:
testes que dependem de sincronização entre threads ficam intermitentes, e o que
queremos verificar aqui é a lógica, não o agendador do sistema operacional.
"""
from __future__ import annotations

import threading
import time
from typing import List

import pytest

from core.assistant import AssistantEvent
from core.config import (AudioCfg, Config, EmbeddingsCfg, LLMCfg, MemoryCfg,
                         PathsCfg, RerankerCfg, RetrievalCfg)


# ------------------------------------------------------------------- dublês
class PlayerFalso:
    def __init__(self, sample_rate=22050, device=None):
        self.sample_rate = sample_rate
        self.device = device
        self.tocados: List[bytes] = []
        self.paradas = 0
        self.preparos = 0
        self._tocando = False

    def preparar(self):
        # O player real abre o dispositivo aqui, antes de o turno gerar áudio.
        self.preparos += 1

    def play(self, pcm):
        self.tocados.append(pcm)
        self._tocando = True

    def stop(self):
        self.paradas += 1
        self._tocando = False

    @property
    def tocando(self):
        return self._tocando

    def aguardar_fim(self, timeout=60.0, cancelar=None):
        self._tocando = False
        return True

    def close(self):
        pass


class MicFalso:
    def __init__(self, cfg, device=None):
        self.cfg = cfg
        self.device = device
        self.retomadas = 0
        self.pausas = 0

    def resume(self):
        self.retomadas += 1

    def pause(self):
        self.pausas += 1

    def read(self, timeout=0.5):
        return None

    def close(self):
        pass


class DetectorFalso:
    def __init__(self, cfg):
        self.cfg = cfg
        self.resets = 0
        self.falando = False

    def reset(self):
        self.resets += 1

    def process(self, frame):
        return None

    def _vad(self, frame):
        return 0.0


class SttFalso:
    def __init__(self, texto="Qual a multa por rescisão?"):
        self.texto = texto

    def transcribe(self, audio):
        return self.texto

    def warmup(self):
        pass


class TtsFalso:
    def __init__(self):
        self.sample_rate = 22050
        self.sintetizados: List[str] = []

    def synthesize(self, texto):
        self.sintetizados.append(texto)
        return b"\x01\x02" * 100

    def warmup(self):
        pass


class AssistenteFalso:
    def __init__(self, eventos: List[AssistantEvent]):
        self.eventos = eventos
        self.memory = type("M", (), {"clear": lambda s: None, "recent": lambda s: []})()

    def ask(self, pergunta, stop_flag=None):
        for ev in self.eventos:
            if stop_flag is not None and stop_flag():
                return
            yield ev

    def warmup(self):
        pass


def montar_loop(tmp_path, eventos, monkeypatch, texto_stt="Qual a multa?"):
    import interfaces.voice_loop as vl

    monkeypatch.setattr(vl, "SpeechToText", lambda cfg, d: SttFalso(texto_stt))
    monkeypatch.setattr(vl, "TextToSpeech", lambda cfg, d: TtsFalso())
    monkeypatch.setattr(vl, "AudioPlayer", lambda sr, device=None: PlayerFalso(sr, device))
    monkeypatch.setattr(vl, "MicrophoneStream", MicFalso)
    monkeypatch.setattr(vl, "TurnDetector", DetectorFalso)

    cfg = Config(
        paths=PathsCfg(documents=tmp_path / "d", vectordb=tmp_path / "v",
                       models=tmp_path / "m", database=tmp_path / "j.db"),
        llm=LLMCfg(model="x"), embeddings=EmbeddingsCfg(model="x", dim=8),
        reranker=RerankerCfg(model="x"), retrieval=RetrievalCfg(),
        audio=AudioCfg(), memory=MemoryCfg(),
    )
    emitidos: List[dict] = []
    loop = vl.VoiceLoop(cfg, AssistenteFalso(eventos), on_event=emitidos.append)
    return loop, emitidos


EVENTOS_PADRAO = [
    AssistantEvent(kind="sources", sources=[{"citation": "contrato.md, p. 3", "text": "..."}],
                   timings={"retrieval_ms": 250.0, "confident": 1.0}),
    AssistantEvent(kind="token", text="A multa "),
    AssistantEvent(kind="sentence", text="A multa é de três aluguéis."),
    AssistantEvent(kind="token", text="Fim."),
    AssistantEvent(kind="sentence", text="O aviso prévio é de trinta dias."),
    AssistantEvent(kind="done", text="A multa é de três aluguéis. O aviso prévio é de trinta dias.",
                   timings={"ttft_ms": 420.0, "total_ms": 1300.0, "retrieval_ms": 250.0}),
]


# -------------------------------------------------------------------- testes
def test_turno_completo_percorre_os_estados(tmp_path, monkeypatch):
    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    loop._processar_turno(b"\x00" * 3200)

    estados = [e["estado"] for e in emitidos if e["tipo"] == "estado"]
    assert "ouvindo" in estados
    assert "falando" in estados
    assert estados[-1] == "ouvindo", "deve voltar a ouvir ao terminar de falar"


def test_cada_frase_vira_audio_separado(tmp_path, monkeypatch):
    """É o encavalamento frase-a-frase que derruba a latência percebida."""
    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    loop._processar_turno(b"\x00" * 3200)

    assert loop.tts.sintetizados == [
        "A multa é de três aluguéis.",
        "O aviso prévio é de trinta dias.",
    ]
    assert len(loop.player.tocados) == 2, "cada frase deveria ir ao player assim que pronta"


def test_ui_recebe_transcricao_fontes_e_medicoes(tmp_path, monkeypatch):
    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch, texto_stt="Qual a multa?")
    loop.desmutar()
    loop._processar_turno(b"\x00" * 3200)

    tipos = [e["tipo"] for e in emitidos]
    assert "transcricao" in tipos and "fontes" in tipos and "resposta" in tipos

    transcricao = next(e for e in emitidos if e["tipo"] == "transcricao")
    assert transcricao["texto"] == "Qual a multa?"
    assert "stt_ms" in transcricao

    resposta = next(e for e in emitidos if e["tipo"] == "resposta")
    assert "primeira_fala_ms" in resposta["medicoes"], "a UI precisa medir a 1ª fala"
    assert resposta["medicoes"]["stt_ms"] >= 0


def test_barge_in_por_clique_corta_o_audio(tmp_path, monkeypatch):
    from interfaces.voice_loop import Estado

    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    loop._definir_estado(Estado.FALANDO)
    paradas_antes = loop.player.paradas

    loop.interromper_por_clique()

    assert loop.player.paradas > paradas_antes, "o áudio precisa ser cortado na hora"
    assert loop.estado == Estado.OUVINDO
    assert any(e["tipo"] == "interrompido" and e["origem"] == "clique" for e in emitidos)


def test_interrupcao_impede_frases_seguintes(tmp_path, monkeypatch):
    """Depois do barge-in, nenhuma frase pendente pode ser sintetizada."""
    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    loop._interrompido.set()          # simula usuário interrompendo antes do turno
    loop._processar_turno(b"\x00" * 3200)

    assert loop.tts.sintetizados == [], "não pode falar nada após interrupção"


def test_mutar_corta_audio_e_pausa_microfone(tmp_path, monkeypatch):
    from interfaces.voice_loop import Estado

    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    pausas_antes = loop.mic.pausas

    loop.mutar()

    assert loop.estado == Estado.MUDO
    assert loop.mic.pausas > pausas_antes
    assert loop.player.paradas >= 1, "mutar também precisa calar a resposta em curso"


def test_alternar_mudo_vai_e_volta(tmp_path, monkeypatch):
    from interfaces.voice_loop import Estado

    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    assert loop.estado == Estado.MUDO
    assert loop.alternar_mudo() is True
    assert loop.estado == Estado.OUVINDO
    assert loop.alternar_mudo() is False
    assert loop.estado == Estado.MUDO


def test_transcricao_vazia_nao_vira_pergunta(tmp_path, monkeypatch):
    """Ruído que o Whisper transcreve como nada não pode acionar o LLM."""
    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch, texto_stt="")
    loop.desmutar()
    loop._processar_turno(b"\x00" * 3200)

    assert any(e["tipo"] == "descartado" for e in emitidos)
    assert loop.tts.sintetizados == []


def test_erro_no_turno_nao_derruba_o_loop(tmp_path, monkeypatch):
    from interfaces.voice_loop import Estado

    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()

    def explodir(_audio):
        raise RuntimeError("falha simulada no STT")

    loop.stt.transcribe = explodir
    loop._processar_turno(b"\x00" * 3200)

    assert any(e["tipo"] == "erro" for e in emitidos)
    assert loop.estado == Estado.OUVINDO, "o loop precisa voltar a ouvir mesmo após erro"


# ------------------------------------------- fila de perguntas digitadas
class AssistenteLento:
    """Segura o turno até o teste mandar soltar."""

    def __init__(self):
        self.comecou = threading.Event()
        self.libere = threading.Event()
        self.perguntas: List[str] = []
        self.memory = type("M", (), {"clear": lambda s: None, "recent": lambda s: []})()

    def ask(self, pergunta, stop_flag=None):
        self.perguntas.append(pergunta)
        self.comecou.set()
        self.libere.wait(timeout=5)
        yield AssistantEvent(kind="done", text=f"resposta de {pergunta}")

    def warmup(self):
        pass


def montar_loop_lento(tmp_path, monkeypatch):
    loop, emitidos = montar_loop(tmp_path, [], monkeypatch)
    lento = AssistenteLento()
    loop.assistant = lento
    return loop, emitidos, lento


def test_pergunta_digitada_durante_um_turno_espera_a_vez(tmp_path, monkeypatch):
    """O bug: a segunda pergunta sumia, sem uma linha sequer no log."""
    loop, emitidos, lento = montar_loop_lento(tmp_path, monkeypatch)

    loop.processar_texto("primeira", falar=False)
    assert lento.comecou.wait(timeout=5)

    loop.processar_texto("segunda", falar=False)
    assert [e for e in emitidos if e.get("tipo") == "enfileirado"], \
        "a pergunta precisa ser anunciada como enfileirada"

    lento.libere.set()
    for _ in range(100):                      # espera as duas rodarem
        if len(lento.perguntas) == 2:
            break
        time.sleep(0.05)
    assert lento.perguntas == ["primeira", "segunda"], "a fila perdeu a segunda"


def test_a_fila_respeita_a_ordem_de_chegada(tmp_path, monkeypatch):
    loop, _, lento = montar_loop_lento(tmp_path, monkeypatch)
    loop.processar_texto("um", falar=False)
    assert lento.comecou.wait(timeout=5)
    loop.processar_texto("dois", falar=False)
    loop.processar_texto("tres", falar=False)
    lento.libere.set()
    for _ in range(120):
        if len(lento.perguntas) == 3:
            break
        time.sleep(0.05)
    assert lento.perguntas == ["um", "dois", "tres"]


def test_fila_cheia_recusa_avisando(tmp_path, monkeypatch):
    """Cheia é sintoma de turno preso: recusar visível > acumular em silêncio."""
    import interfaces.voice_loop as vl

    loop, emitidos, lento = montar_loop_lento(tmp_path, monkeypatch)
    loop.processar_texto("em curso", falar=False)
    assert lento.comecou.wait(timeout=5)

    for i in range(vl.MAX_FILA_TEXTO + 1):
        loop.processar_texto(f"pergunta {i}", falar=False)

    assert len(loop._fila_texto) == vl.MAX_FILA_TEXTO
    avisos = [e for e in emitidos
              if e.get("nivel") == "aviso" and "fila cheia" in e.get("texto", "")]
    assert avisos, "recusar sem avisar é o bug de novo, só que mais tarde"
    # E quem chamou fica a saber: um lembrete recusado não é "enfileirado".
    assert loop.processar_texto("mais uma", falar=False) is False
    with pytest.raises(RuntimeError, match="fila cheia"):
        loop._executar_agendada("Lembrete: ligar pro João", True)
    lento.libere.set()


def test_pergunta_digitada_e_atendida_mesmo_com_o_microfone_mudo(tmp_path, monkeypatch):
    """Quem digita não depende do mic; a fila também não pode depender."""
    loop, _, lento = montar_loop_lento(tmp_path, monkeypatch)
    loop.mutar()
    loop.processar_texto("primeira", falar=False)
    assert lento.comecou.wait(timeout=5)
    loop.processar_texto("segunda", falar=False)
    lento.libere.set()
    for _ in range(100):
        if len(lento.perguntas) == 2:
            break
        time.sleep(0.05)
    assert lento.perguntas == ["primeira", "segunda"]


def test_o_posto_e_liberado_quando_a_fila_esvazia(tmp_path, monkeypatch):
    """Sem isso a thread morta ainda parece viva e a fila trava para sempre."""
    loop, _, lento = montar_loop_lento(tmp_path, monkeypatch)
    lento.libere.set()
    loop.processar_texto("única", falar=False)
    for _ in range(100):
        if loop._turno is None:
            break
        time.sleep(0.05)
    assert loop._turno is None, "o posto ficou ocupado por uma thread já morta"


def test_fala_descartada_durante_um_turno_aparece_no_log(tmp_path, monkeypatch):
    """Descartar áudio é correto; descartar em silêncio parece mic quebrado."""
    loop, emitidos, lento = montar_loop_lento(tmp_path, monkeypatch)
    loop.processar_texto("em curso", falar=False)
    assert lento.comecou.wait(timeout=5)

    loop._despachar_turno(b"\x00" * 3200)
    assert [e for e in emitidos
            if e.get("nivel") == "aviso" and "fala ignorada" in e.get("texto", "")]
    assert lento.perguntas == ["em curso"], "áudio não deve entrar na fila"
    lento.libere.set()


class MicLento(MicFalso):
    """Microfone que demora para reabrir, como o desta máquina no Windows."""

    demora = 0.6

    def resume(self):
        time.sleep(self.demora)
        super().resume()


def test_a_fila_nao_espera_o_microfone_reabrir(tmp_path, monkeypatch):
    """Regressão: drenar DEPOIS de reabrir o mic atrasava tudo em ~60 s.

    Uma pergunta digitada não depende do microfone. Quando ela estava na fila,
    esperar o dispositivo reabrir fazia a resposta chegar tarde demais, a fila
    encher e o assistente recusar por "fila cheia" — o bug original de volta,
    só que mais tarde.
    """
    import interfaces.voice_loop as vl

    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.mic = MicLento(loop.cfg)          # montar_loop já instalou o rápido
    lento = AssistenteLento()
    loop.assistant = lento
    loop.desmutar()

    loop.processar_texto("primeira", falar=False)
    assert lento.comecou.wait(timeout=5)
    loop.processar_texto("segunda", falar=False)
    lento.libere.set()

    inicio = time.perf_counter()
    for _ in range(200):
        if len(lento.perguntas) == 2:
            break
        time.sleep(0.02)
    decorrido = time.perf_counter() - inicio

    assert lento.perguntas == ["primeira", "segunda"]
    assert decorrido < loop.mic.demora, (
        f"a segunda pergunta esperou o microfone ({decorrido:.2f}s)")


def test_o_microfone_volta_quando_a_fila_esvazia(tmp_path, monkeypatch):
    """Emendar turnos não pode deixar o assistente surdo no fim."""
    import interfaces.voice_loop as vl

    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.mic = MicLento(loop.cfg)
    lento = AssistenteLento()
    loop.assistant = lento
    loop.desmutar()
    lento.libere.set()

    loop.processar_texto("única", falar=False)
    for _ in range(200):
        if loop._turno is None and loop.estado == vl.Estado.OUVINDO:
            break
        time.sleep(0.02)
    assert loop.estado == vl.Estado.OUVINDO
    assert loop.mic.retomadas > 0, "o microfone não foi reaberto no fim"


# ------------------------------------ o alto-falante volta para o sistema
def test_o_turno_abre_a_saida_antes_de_precisar_dela(tmp_path, monkeypatch):
    """Reabrir o dispositivo não pode pesar na primeira palavra."""
    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.processar_texto("Qual a multa?", falar=True)
    for _ in range(200):
        if loop._turno is None:
            break
        time.sleep(0.02)
    assert loop.player.preparos >= 1, "o player não foi preparado no início do turno"


def test_turno_mudo_nao_toca_no_alto_falante(tmp_path, monkeypatch):
    """Em Modo Aula (ou com falar=False) nem abrir o dispositivo faz sentido."""
    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.processar_texto("Qual a multa?", falar=False)
    for _ in range(200):
        if loop._turno is None:
            break
        time.sleep(0.02)
    assert loop.player.preparos == 0
    assert loop.player.tocados == []


# ---------------------------------------------- áudio que nunca volta (arranque)
def test_dispositivo_que_pendura_nao_prende_o_arranque(tmp_path, monkeypatch):
    """Caso medido nesta máquina: fone Bluetooth desligado como saída padrão
    do Windows. Abrir o dispositivo não falha nem demora — não VOLTA. O
    servidor inteiro ficava preso, e com ele o celular e a TV, que não
    precisam de alto-falante nenhum.

    O construtor tem de voltar dentro do prazo, e o modo texto tem de
    funcionar mesmo sem saída de áudio.
    """
    import threading
    import time

    import interfaces.voice_loop as vl

    solta = threading.Event()

    class PlayerQueNuncaAbre:
        def __init__(self, sr, device=None):
            solta.wait(30)            # simula a chamada que não retorna

    monkeypatch.setattr(vl, "ESPERA_AUDIO_S", 0.5)
    monkeypatch.setattr(vl, "SpeechToText", lambda cfg, d: SttFalso("x"))
    monkeypatch.setattr(vl, "TextToSpeech", lambda cfg, d: TtsFalso())
    monkeypatch.setattr(vl, "AudioPlayer", PlayerQueNuncaAbre)
    monkeypatch.setattr(vl, "MicrophoneStream", MicFalso)
    monkeypatch.setattr(vl, "TurnDetector", DetectorFalso)

    cfg = Config(
        paths=PathsCfg(documents=tmp_path / "d", vectordb=tmp_path / "v",
                       models=tmp_path / "m", database=tmp_path / "j.db"),
        llm=LLMCfg(model="x"), embeddings=EmbeddingsCfg(model="x", dim=8),
        reranker=RerankerCfg(model="x"), retrieval=RetrievalCfg(),
        audio=AudioCfg(), memory=MemoryCfg(),
    )
    emitidos: List[dict] = []
    t0 = time.perf_counter()
    try:
        loop = vl.VoiceLoop(cfg, AssistenteFalso(EVENTOS_PADRAO),
                            on_event=emitidos.append)
        decorrido = time.perf_counter() - t0
        assert decorrido < 3.0, f"o arranque ficou preso {decorrido:.1f}s no áudio"
        assert loop.player is None, "sem saída ainda, e isso tem de ser tolerado"
        assert any("demorar a abrir" in str(e.get("texto", "")) for e in emitidos), \
            "a demora tem de ser dita, não escondida"
    finally:
        solta.set()


def test_audio_saudavel_continua_sincrono(tmp_path, monkeypatch):
    """No caso bom nada muda: ao sair do construtor, saída e microfone já
    existem. É o que mantém todos os outros testes deste arquivo determinísticos."""
    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    assert loop.player is not None
    assert loop.mic is not None


def test_turno_que_fala_marca_se_como_interrompivel(tmp_path, monkeypatch):
    """Só se interrompe por voz um turno que fala. Caso real: microfone aberto
    numa reunião, e cada pedido do celular (falar=False) era cancelado 300 ms
    depois de começar pela voz de quem falava na sala."""
    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop._processar_turno(texto="oi", falar=False)
    assert loop._turno_interrompivel is False
    loop._processar_turno(texto="oi", falar=True)
    assert loop._turno_interrompivel is True


# ------------------------------------------------ mudo é vontade, não estado
def _esperar_turno(loop, limite=5.0):
    fim = time.time() + limite
    while loop._turno is not None and loop._turno.is_alive() and time.time() < fim:
        time.sleep(0.02)


def test_pedido_de_fora_nao_religa_o_microfone_mudo(tmp_path, monkeypatch):
    """Um lembrete ou um pedido do celular punha o estado em PROCESSANDO,
    apagando o MUDO; no fim do turno o microfone reabria sozinho."""
    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.mutar()
    retomadas = loop.mic.retomadas
    loop.processar_texto("que horas são", falar=False)
    _esperar_turno(loop)
    assert loop.mic.retomadas == retomadas, "o microfone não pode reabrir sozinho"
    assert loop.estado.value == "mudo"


class MicQueNaoVolta(MicFalso):
    def resume(self):
        raise OSError("dispositivo de entrada sumiu")


def test_microfone_que_nao_reabre_nao_mata_o_laco(tmp_path, monkeypatch):
    """Onze tracebacks no log: `mic.resume()` levantava no `finally` do
    turno, a thread morria, e o JARVIS parava de ouvir para sempre."""
    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.mic = MicQueNaoVolta(None)
    loop._mudo = False
    loop._processar_turno(texto="oi", falar=False)       # não levanta
    assert loop.estado.value == "mudo"
    assert any("não reabriu" in e.get("texto", "") for e in emitidos)
    # E o posto ficou livre: a pergunta seguinte é atendida, não enfileirada.
    loop.processar_texto("outra", falar=False)
    _esperar_turno(loop)
    assert not any(e.get("tipo") == "enfileirado" for e in emitidos)


# ------------------------------------------------ em aula, a fala não se perde
def test_em_aula_fala_durante_turno_espera_na_fila(tmp_path, monkeypatch):
    """Fora da aula, fala durante um turno é descartada (ruído da sala). Em
    aula é o professor falando sem parar: cada trecho descartado era um
    buraco na transcrição e, às vezes, um "vamos abrir o X" perdido."""
    loop, emitidos, lento = montar_loop_lento(tmp_path, monkeypatch)
    loop.processar_texto("em curso", falar=False)
    assert lento.comecou.wait(timeout=5)

    class _Aula:
        ativa = True
    loop.assistant.aula = _Aula()
    loop._despachar_turno(b"\x00" * 3200)
    loop._despachar_turno(b"\x01" * 3200)
    assert len(loop._fila_audio) == 2
    assert not any("fala ignorada" in e.get("texto", "") for e in emitidos)
    lento.libere.set()
    # E a fila ANDA: os dois trechos viram turnos depois do que estava em curso.
    for _ in range(100):
        if not loop._fila_audio and (loop._turno is None or not loop._turno.is_alive()):
            break
        time.sleep(0.05)
    assert not loop._fila_audio
    assert sum(1 for e in emitidos if e.get("tipo") == "transcricao"
               and e.get("origem") == "voz") == 2


# ------------------------------------------------------------- modo servidor
def test_modo_servidor_nao_carrega_audio_e_responde_por_texto(tmp_path, monkeypatch):
    """Na VPS não há microfone nem alto-falante. O Whisper e a voz não podem
    nem ser carregados (2 GB de RAM à toa), e o texto tem de funcionar."""
    import interfaces.voice_loop as vl

    def proibido(*a, **k):
        raise AssertionError("modo servidor não carrega áudio")

    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    for nome in ("SpeechToText", "TextToSpeech", "AudioPlayer", "MicrophoneStream",
                 "TurnDetector"):
        monkeypatch.setattr(vl, nome, proibido)
    loop.cfg.audio.habilitado = False
    servidor = vl.VoiceLoop(loop.cfg, loop.assistant, on_event=emitidos.append)
    assert servidor.stt is None and servidor.mic is None and servidor.player is None
    servidor.processar_texto("qual a multa?", falar=False)
    for _ in range(100):
        if any(e.get("tipo") == "resposta" for e in emitidos):
            break
        time.sleep(0.05)
    assert any(e.get("tipo") == "resposta" for e in emitidos)


def test_variavel_de_ambiente_desliga_o_audio(monkeypatch):
    from core.config import load_config

    monkeypatch.setenv("JARVIS_AUDIO", "0")
    assert load_config().audio.habilitado is False
    monkeypatch.setenv("JARVIS_AUDIO", "1")
    assert load_config().audio.habilitado is True


def test_sem_documentos_nao_carrega_pesquisa_e_conversa(tmp_path, monkeypatch):
    """Na VPS o e5 + reranker eram 3,2 GB num servidor partilhado. Sem
    documentos, nem são carregados — e a pergunta vira conversa."""
    import core.assistant as ca
    from core.config import load_config

    monkeypatch.setenv("JARVIS_DOCUMENTOS", "0")
    cfg = load_config()
    assert cfg.retrieval.habilitado is False

    def proibido(*a, **k):
        raise AssertionError("não pode carregar modelos de pesquisa")

    for nome in ("VectorStore", "EmbeddingModel", "Reranker"):
        monkeypatch.setattr(ca, nome, proibido)
    monkeypatch.setattr(ca, "criar_llm", lambda cfg: None)
    cfg.paths.database = tmp_path / "j.db"
    a = ca.Assistant(cfg)
    assert a.embedder is None and a.reranker is None
    r = a.retriever.retrieve("quem desenvolveu o jarvis")
    assert r.chunks == [] and not r.confident


class AssistenteInterrompivel(AssistenteLento):
    """Como o real: larga a resposta quando o stop_flag acende."""

    def ask(self, pergunta, stop_flag=None):
        self.perguntas.append(pergunta)
        self.comecou.set()
        for _ in range(100):
            if self.libere.is_set() or (stop_flag and stop_flag()):
                break
            time.sleep(0.05)
        yield AssistantEvent(kind="done", text=f"resposta de {pergunta}")


def test_abandonar_tira_da_fila_ou_interrompe_so_a_pergunta_certa(tmp_path, monkeypatch):
    """A Siri no CPU da VPS: a resposta atrasada segurava a fila, as seguintes
    passavam do prazo atrás dela e ao fim de três tudo era recusado."""
    loop, _, _ = montar_loop_lento(tmp_path, monkeypatch)
    lento = AssistenteInterrompivel()
    loop.assistant = lento

    loop.processar_texto("longa", falar=False)
    assert lento.comecou.wait(timeout=5)
    loop.processar_texto("na fila", falar=False)

    assert loop.abandonar("outra coisa") == "", "não se mexe no que não se pediu"
    assert loop.abandonar("na fila") == "fila"
    assert not loop._fila_texto
    assert loop.abandonar("longa") == "turno"
    loop.processar_texto("nova", falar=False)
    for _ in range(100):
        if lento.perguntas == ["longa", "nova"] and loop._turno is None:
            break
        time.sleep(0.05)
    assert lento.perguntas == ["longa", "nova"], "a nova tem de correr logo"


def test_ollama_que_sobe_depois_do_jarvis_e_aquecido_sozinho(tmp_path, monkeypatch):
    """Visto a 09/10: o JARVIS subiu antes do Ollama, o modelo ficou fora da
    GPU e cada pergunta pela Siri pagava ~10 s de carga."""
    loop, emitidos = montar_loop(tmp_path, [], monkeypatch)
    tentativas = []

    def aquecer():
        tentativas.append(1)
        if len(tentativas) < 3:
            raise RuntimeError("Ollama não respondeu")

    monkeypatch.setattr(loop, "_aquecer_llm", aquecer)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    loop._reaquecer_llm(intervalo_s=0, limite_s=5)
    assert len(tentativas) == 3
    assert any("Ollama subiu" in str(e.get("texto")) for e in emitidos)


def test_pedido_que_passa_desfaz_o_indisponivel_do_arranque():
    from adapters.llm_ollama import OllamaLLM

    llm = OllamaLLM.__new__(OllamaLLM)
    llm.disponivel, llm.recusado, llm.aviso = False, False, "Ollama não respondeu"
    llm._marcar_sucesso()
    assert llm.disponivel is True and llm.aviso == ""


def test_o_sim_dito_durante_a_pergunta_fica_para_depois(tmp_path, monkeypatch):
    """23/10: o "sim" chegava enquanto o JARVIS ainda lia "…Confirma?" e era
    deitado fora ("fala ignorada"), e o projeto nunca começava."""
    import threading

    loop, _ = montar_loop(tmp_path, [], monkeypatch)
    vivo = threading.Event()
    t = threading.Thread(target=vivo.wait, daemon=True)
    t.start()
    loop._turno = t
    try:
        monkeypatch.setattr(type(loop.assistant), "espera_resposta",
                            property(lambda self: True), raising=False)
        loop._despachar_turno(b"sim-1")
        loop._despachar_turno(b"sim-2")
        assert list(loop._fila_audio) == [b"sim-2"]      # só a última fala
        monkeypatch.setattr(type(loop.assistant), "espera_resposta",
                            property(lambda self: False), raising=False)
        loop._fila_audio.clear()
        loop._despachar_turno(b"ruido")
        assert list(loop._fila_audio) == []              # sem pergunta: descartada
    finally:
        vivo.set()


# ---------------------------------------------- janela de seguimento (23/10)
def _seguimentos(emitidos):
    return [e for e in emitidos if e["tipo"] == "seguimento"]


def test_depois_de_falar_abre_a_janela_de_seguimento(tmp_path, monkeypatch):
    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    loop._processar_turno(b"\x00" * 3200)
    assert _seguimentos(emitidos)[-1] == {"tipo": "seguimento", "ativo": True, "segundos": 8.0}
    assert loop.em_seguimento()
    assert not loop.em_seguimento(time.monotonic() + 8.5), "passados 8 s fecha"


def test_janela_zero_desliga_o_seguimento(tmp_path, monkeypatch):
    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.cfg.audio.janela_seguimento_s = 0
    loop.desmutar()
    loop._processar_turno(b"\x00" * 3200)
    assert _seguimentos(emitidos) == [] and not loop.em_seguimento()


def test_turno_calado_aula_ditado_e_mudo_nao_abrem_a_janela(tmp_path, monkeypatch):
    from types import SimpleNamespace

    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    loop._processar_turno(texto="oi", falar=False)          # pedido do celular
    assert _seguimentos(emitidos) == []
    loop.assistant.ditando = True
    loop._processar_turno(b"\x00" * 3200)
    assert _seguimentos(emitidos) == []
    loop.assistant.ditando = False
    loop.assistant.aula = SimpleNamespace(ativa=True, processar=lambda q: [])
    loop._processar_turno(b"\x00" * 3200)
    assert _seguimentos(emitidos) == []
    loop.assistant.aula = SimpleNamespace(ativa=False)
    loop.mutar()
    loop._processar_turno(b"\x00" * 3200)
    assert _seguimentos(emitidos) == []


def test_so_a_fala_que_comeca_dentro_da_janela_e_seguimento(tmp_path, monkeypatch):
    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    disparos = []
    monkeypatch.setattr(loop, "_iniciar_turno_audio",
                        lambda audio, dirigida="": disparos.append(dirigida))
    assert loop._abrir_seguimento()
    loop._despachar_turno(b"fala", inicio=time.monotonic())
    loop._despachar_turno(b"fala", inicio=loop._seguimento_ate + 0.5)
    loop._despachar_turno(b"fala")                             # sem início conhecido
    loop._despachar_turno(b"fala", dirigida="atalho")
    assert disparos == ["seguimento", "", "", "atalho"]


def test_um_turno_novo_fecha_a_janela(tmp_path, monkeypatch):
    from interfaces.voice_loop import Estado

    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch)
    loop.desmutar()
    loop._abrir_seguimento()
    loop._definir_estado(Estado.PROCESSANDO)
    assert not loop.em_seguimento()
    assert _seguimentos(emitidos)[-1] == {"tipo": "seguimento", "ativo": False}


class AssistenteQueVe(AssistenteFalso):
    """Anota se o turno lhe chegou como dirigido (tecla ou seguimento)."""
    def __init__(self, eventos):
        super().__init__(eventos)
        self.vistos = []

    def ask(self, pergunta, stop_flag=None):
        self.vistos.append((pergunta, getattr(self, "turno_dirigido", None)))
        yield from super().ask(pergunta, stop_flag)


def _loop_que_exige_o_nome(tmp_path, monkeypatch, texto_stt):
    loop, emitidos = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch, texto_stt=texto_stt)
    loop.assistant = AssistenteQueVe(EVENTOS_PADRAO)
    loop.cfg.audio.exigir_nome = True
    loop.desmutar()
    return loop, emitidos


def test_exigir_nome_descarta_a_fala_sem_jarvis(tmp_path, monkeypatch):
    loop, emitidos = _loop_que_exige_o_nome(tmp_path, monkeypatch, "que horas são?")
    loop._processar_turno(b"\x00" * 3200)
    assert {"tipo": "descartado", "motivo": "sem o nome", "texto": "que horas são?"} in emitidos
    assert loop.assistant.vistos == [] and loop.tts.sintetizados == []


@pytest.mark.parametrize("texto_stt,dirigida", [
    ("Jarvis, que horas são?", ""),
    ("que horas são, Jarvis?", ""),
    ("e amanhã, chove?", "seguimento"),
    ("abre o Chrome", "atalho"),
])
def test_com_o_nome_na_janela_ou_pela_tecla_passa(tmp_path, monkeypatch, texto_stt, dirigida):
    loop, _ = _loop_que_exige_o_nome(tmp_path, monkeypatch, texto_stt)
    loop._processar_turno(b"\x00" * 3200, dirigida=dirigida)
    assert loop.assistant.vistos == [(texto_stt, bool(dirigida))]
    assert loop.assistant.turno_dirigido is False, "desliga no fim do turno"


def test_ruido_na_janela_nao_ganha_o_passe(tmp_path, monkeypatch):
    loop, emitidos = _loop_que_exige_o_nome(tmp_path, monkeypatch, "Hum.")
    loop._processar_turno(b"\x00" * 3200, dirigida="seguimento")
    assert loop.assistant.vistos == []
    assert any(e.get("motivo") == "sem o nome" for e in emitidos)


def test_sem_exigir_nome_tudo_segue_como_antes(tmp_path, monkeypatch):
    loop, _ = montar_loop(tmp_path, EVENTOS_PADRAO, monkeypatch, texto_stt="que horas são?")
    loop.assistant = AssistenteQueVe(EVENTOS_PADRAO)
    loop.desmutar()
    loop._processar_turno(b"\x00" * 3200)
    assert loop.assistant.vistos == [("que horas são?", False)]


def test_texto_digitado_nunca_precisa_do_nome(tmp_path, monkeypatch):
    loop, _ = _loop_que_exige_o_nome(tmp_path, monkeypatch, "x")
    loop._processar_turno(texto="que horas são?")
    assert loop.assistant.vistos == [("que horas são?", False)]


def test_ditado_e_aula_nao_precisam_do_nome(tmp_path, monkeypatch):
    loop, _ = _loop_que_exige_o_nome(tmp_path, monkeypatch, "segue o relatório")
    loop.assistant.ditando = True
    loop._processar_turno(b"\x00" * 3200)
    assert loop.assistant.vistos == [("segue o relatório", False)]


def test_com_exigir_nome_o_teleponto_aberto_continua_a_ouvir_a_leitura(tmp_path, monkeypatch):
    """23/10: com `exigir_nome` ligado, as falas do guião (sem "Jarvis")
    eram descartadas e a faixa do teleponto deixava de acompanhar."""
    loop, _ = montar_loop(tmp_path, [], monkeypatch)
    monkeypatch.setattr(loop.cfg.audio, "exigir_nome", True, raising=False)

    class Faixa:
        ativa = True

    loop.assistant.teleponto_faixa = Faixa()
    assert loop._passa_pelo_nome("e é por isso que o café arrefece", "")
    loop.assistant.teleponto_faixa = None
    assert not loop._passa_pelo_nome("e é por isso que o café arrefece", "")
    assert loop._passa_pelo_nome("Jarvis, que horas são?", "")


def test_microfone_arranca_a_ouvir(tmp_path, monkeypatch):
    """23/10, "as palmas não funcionam": depois de cada reinício o microfone
    ficava em MUDO até ao botão, e sem quadros não há palmas nem "Jarvis"."""
    loop, emitidos = montar_loop(tmp_path, [], monkeypatch)
    assert loop._mudo
    chamado = []
    monkeypatch.setattr(loop, "desmutar", lambda: chamado.append(1))
    loop._rodando.clear()                     # o laço sai logo a seguir
    if getattr(loop, "_audio_pronto", None) is not None:
        loop._audio_pronto.set()
    loop._run()
    if loop.mic and loop.detector:
        assert chamado == [1]
