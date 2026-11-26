"""Palmas = chegada: o detector com sinais sintéticos, a rotina e o loop.

O que se decide aqui é sobretudo o que NÃO dispara. Uma dupla palma que
falha custa bater palmas de novo; um disparo falso abre três programas e
fala no meio de uma chamada. Por isso há mais testes de "não" do que de "sim".

Nenhum microfone real: os sinais são numpy com semente fixa, e o loop de voz
usa os dublês de tests/test_voice_loop.py.
"""
from __future__ import annotations

import time
from datetime import datetime

import numpy as np
import pytest

from core.palmas import (DetectorPalmas, RotinaChegada, frase_hora, frase_tempo,
                         limiares, nome_do_dono, saudacao)

TAXA = 16000


# ------------------------------------------------------------ sinais
class Sinais:
    """Gerador de sons sintéticos com semente própria (testes reprodutíveis)."""

    def __init__(self, semente: int = 1):
        self.rng = np.random.default_rng(semente)

    def fundo(self, s: float, rms: float = 0.003) -> np.ndarray:
        return self.rng.normal(0, rms, int(s * TAXA)).astype(np.float32)

    def palma(self, amp: float = 0.5) -> np.ndarray:
        """Ruído agudo com ataque de 1 ms, queda de 4 ms e cauda de sala."""
        n = int(0.2 * TAXA)
        t = np.arange(n) / TAXA
        w = np.convolve(np.diff(self.rng.normal(0, 1, n + 1)), np.ones(3) / 3, "same")
        w /= np.max(np.abs(w))
        env = np.minimum(t / 0.001, 1) * (np.exp(-t / 0.004) + 0.12 * np.exp(-t / 0.035))
        return (amp * w * env).astype(np.float32)

    def porta(self, amp: float = 0.8) -> np.ndarray:
        """Batida grave: 70-230 Hz, forte, a morrer em ~60 ms."""
        n = int(0.4 * TAXA)
        t = np.arange(n) / TAXA
        x = (np.sin(2 * np.pi * 70 * t) + 0.6 * np.sin(2 * np.pi * 140 * t + 1)
             + 0.3 * np.sin(2 * np.pi * 230 * t))
        env = np.minimum(t / 0.002, 1) * np.exp(-t / 0.06)
        return (amp * x / 1.9 * env).astype(np.float32)

    def vogal(self, dur: float, amp: float, f0: float) -> np.ndarray:
        n = int(dur * TAXA)
        t = np.arange(n) / TAXA
        x = sum((1 / k) * np.sin(2 * np.pi * f0 * k * t + k)
                * (1.5 if 300 < f0 * k < 900 else 1) for k in range(1, 25))
        x /= np.max(np.abs(x))
        env = np.minimum(t / 0.012, 1) * np.clip((dur - t) / 0.02, 0, 1)
        return (amp * x * env).astype(np.float32)

    def silaba(self, dur: float = 0.18, plosiva: bool = True, amp: float = 0.3) -> np.ndarray:
        """"tá": estalo agudo de 8 ms, 20 ms de pausa e a vogal."""
        partes = []
        if plosiva:
            b = np.diff(np.r_[0, self.rng.normal(0, 1, int(0.008 * TAXA))]) * 0.25 * amp
            partes += [b.astype(np.float32), self.fundo(0.02, 0.002)]
        partes.append(self.vogal(dur, amp, float(self.rng.uniform(100, 150))))
        return np.concatenate(partes)

    def fala(self, s: float) -> np.ndarray:
        """Palavras de 2-4 sílabas, com e sem plosivas, e pausas entre elas."""
        partes, total = [], 0.0
        while total < s:
            for _ in range(int(self.rng.integers(2, 5))):
                partes.append(self.silaba(float(self.rng.uniform(0.08, 0.25)),
                                          bool(self.rng.random() < 0.6),
                                          float(self.rng.uniform(0.15, 0.35))))
                partes.append(self.fundo(float(self.rng.uniform(0.02, 0.07))))
            partes.append(self.fundo(float(self.rng.uniform(0.12, 0.35))))
            total = sum(len(p) for p in partes) / TAXA
        return np.concatenate(partes)

    def cola(self, *partes, ruido: float = 0.003) -> np.ndarray:
        """Números são segundos de fundo; arrays entram com o fundo por baixo."""
        out = []
        for p in partes:
            if isinstance(p, (int, float)):
                out.append(self.fundo(p, ruido))
            else:
                out.append(p + self.rng.normal(0, ruido, len(p)).astype(np.float32))
        return np.concatenate(out)

    def dupla(self, intervalo: float = 0.35, amp: float = 0.5, ruido: float = 0.003):
        p1 = self.palma(amp)
        return self.cola(1.5, p1, intervalo - len(p1) / TAXA, self.palma(amp * 0.9), 2.0,
                         ruido=ruido)


def disparos(sinal: np.ndarray, sensibilidade: float = 0.5, bloco: int = 512,
             detector: DetectorPalmas = None) -> int:
    """Alimenta como o loop: quadros de 512 amostras (32 ms)."""
    d = detector or DetectorPalmas(TAXA, sensibilidade, bloqueio_s=0,
                                   relogio=lambda: 0.0)
    return sum(1 for i in range(0, len(sinal), bloco) if d.alimentar(sinal[i:i + bloco]))


SEMENTES = [1, 2, 3, 4, 5]


# ------------------------------------------------- o que DEVE disparar
@pytest.mark.parametrize("semente", SEMENTES)
def test_dupla_palma_limpa_dispara(semente):
    assert disparos(Sinais(semente).dupla()) == 1


@pytest.mark.parametrize("intervalo", [0.2, 0.35, 0.6])
def test_dupla_palma_rapida_ou_mais_espacada_dispara(intervalo):
    assert disparos(Sinais(3).dupla(intervalo)) == 1


@pytest.mark.parametrize("semente", SEMENTES)
def test_dupla_palma_com_ruido_de_fundo_moderado_ainda_dispara(semente):
    # -40 dBFS de fundo (ventoinha, rua ao longe): a palma tem de ser forte,
    # mas passa — o piso é adaptativo.
    assert disparos(Sinais(semente).dupla(amp=0.8, ruido=0.01)) == 1


def test_detector_aceita_os_quadros_int16_do_microfone():
    sinal = Sinais(1).dupla()
    pcm = (np.clip(sinal, -1, 1) * 32767).astype(np.int16)
    d = DetectorPalmas(TAXA, 0.5, bloqueio_s=0, relogio=lambda: 0.0)
    n = sum(1 for i in range(0, len(pcm), 512) if d.alimentar_pcm16(pcm[i:i + 512].tobytes()))
    assert n == 1


def test_blocos_de_tamanho_qualquer_dao_o_mesmo_resultado():
    sinal = Sinais(2).dupla()
    assert disparos(sinal, bloco=100) == disparos(sinal, bloco=512) == 1


# --------------------------------------------- o que NÃO pode disparar
@pytest.mark.parametrize("semente", SEMENTES)
def test_palma_unica_nao_dispara(semente):
    s = Sinais(semente)
    assert disparos(s.cola(1.5, s.palma(), 2.0), sensibilidade=1.0) == 0


@pytest.mark.parametrize("semente", SEMENTES)
def test_tres_palmas_nao_disparam(semente):
    s = Sinais(semente)
    sinal = s.cola(1.5, s.palma(), 0.25, s.palma(), 0.25, s.palma(), 2.0)
    assert disparos(sinal, sensibilidade=1.0) == 0


def test_aplauso_nao_dispara():
    s = Sinais(4)
    partes = []
    for _ in range(30):
        partes += [s.palma(float(s.rng.uniform(0.3, 0.6))), float(s.rng.uniform(0.0, 0.12))]
    assert disparos(s.cola(1.0, *partes, 2.0), sensibilidade=1.0) == 0


@pytest.mark.parametrize("semente", SEMENTES)
def test_fala_sintetica_nao_dispara(semente):
    s = Sinais(semente)
    assert disparos(s.cola(1.0, s.fala(30.0), 1.0), sensibilidade=1.0) == 0


def test_fala_alta_com_pausas_nao_dispara():
    s = Sinais(7)
    partes = []
    for _ in range(30):
        partes += [s.fala(float(s.rng.uniform(0.3, 1.5))) * 2.5,
                   float(s.rng.uniform(0.8, 2.0))]
    assert disparos(s.cola(*partes), sensibilidade=1.0) == 0


def test_ta_ta_falado_nao_dispara():
    # O caso mais parecido com palmas: duas sílabas com estalo agudo no
    # começo, no ritmo de uma dupla e com silêncio à volta. A vogal que volta
    # a subir depois do "t" é o que as separa.
    s = Sinais(1)
    sinal = s.cola(1.5, s.silaba(0.09, True, 0.6), 0.3, s.silaba(0.09, True, 0.6), 2.0)
    assert disparos(sinal, sensibilidade=1.0) == 0


def test_ruido_continuo_nao_dispara():
    s = Sinais(1)
    assert disparos(s.cola(s.fundo(15.0, 0.05)), sensibilidade=1.0) == 0


@pytest.mark.parametrize("semente", SEMENTES)
def test_porta_a_bater_nao_dispara(semente):
    s = Sinais(semente)
    assert disparos(s.cola(1.5, s.porta(), 2.0), sensibilidade=1.0) == 0
    # Nem duas batidas graves no ritmo de palmas: são graves demais.
    assert disparos(s.cola(1.5, s.porta(), 0.2, s.porta(), 2.0), sensibilidade=1.0) == 0


def test_teclado_nao_dispara():
    s = Sinais(2)
    partes = []
    for _ in range(20):
        partes += [s.palma(0.06), float(s.rng.uniform(0.1, 0.4))]
    assert disparos(s.cola(1.0, *partes, 2.0)) == 0


def test_palmas_lentas_demais_nao_disparam():
    assert disparos(Sinais(1).dupla(0.9)) == 0


def test_fala_logo_antes_das_palmas_impede_o_disparo():
    # A primeira palma exige a sala calma no segundo anterior: palmas no
    # meio de uma conversa (ou da TV) não são uma chegada.
    s = Sinais(5)
    sinal = s.cola(0.5, s.fala(3.0), 0.3, s.palma(), 0.25, s.palma(), 2.0)
    assert disparos(sinal) == 0


def test_dupla_fraca_so_dispara_com_sensibilidade_alta():
    sinal = Sinais(1).dupla(amp=0.15)
    assert disparos(sinal, sensibilidade=0.5) == 0
    assert disparos(sinal, sensibilidade=1.0) == 1


def test_sensibilidade_so_afrouxa_a_forca():
    baixa, alta = limiares(0.0), limiares(1.0)
    assert alta["acima_do_piso_db"] < baixa["acima_do_piso_db"]
    assert alta["pico_min_dbfs"] < baixa["pico_min_dbfs"]
    assert limiares(7) == limiares(1.0)          # fora da escala: satura


# ------------------------------------------------------- bloqueio e reinício
def test_bloqueio_impede_segundo_disparo_ate_passar_o_tempo():
    agora = [100.0]
    d = DetectorPalmas(TAXA, 0.5, bloqueio_s=30.0, relogio=lambda: agora[0])
    assert disparos(Sinais(1).dupla(), detector=d) == 1
    agora[0] += 10
    assert disparos(Sinais(2).dupla(), detector=d) == 0
    agora[0] += 25
    assert disparos(Sinais(3).dupla(), detector=d) == 1


def test_reiniciar_entre_as_palmas_desfaz_a_dupla():
    # Uma palma, um turno inteiro (o loop deixa de alimentar), outra palma:
    # o relógio do áudio não andou, mas isto não é uma dupla.
    s = Sinais(1)
    d = DetectorPalmas(TAXA, 0.5, bloqueio_s=0, relogio=lambda: 0.0)
    assert disparos(s.cola(1.5, s.palma(), 0.15), detector=d) == 0
    d.reiniciar()
    assert disparos(s.cola(0.1, s.palma(), 2.0), detector=d) == 0


def test_diagnostico_guarda_os_estalos_e_o_motivo():
    d = DetectorPalmas(TAXA, 0.5, bloqueio_s=0, relogio=lambda: 0.0)
    s = Sinais(1)
    disparos(s.cola(1.5, s.porta(), 2.0), detector=d)
    assert d.estalos and d.estalos[-1]["palma"] is False
    assert d.estalos[-1]["recusa"] in ("grave", "longo", "voltou a subir")


# ------------------------------------------------------------- a rotina
def test_saudacao_consoante_a_hora():
    assert saudacao("Tiago", 9) == "Bem-vindo, Tiago."
    assert saudacao("Tiago", 15) == "Boa tarde, Tiago. Bem-vindo."
    assert saudacao("Tiago", 22) == "Boa noite, Tiago. Bem-vindo."
    assert saudacao("", 9) == "Bem-vindo."


def test_frases_curtas_de_hora_e_tempo():
    assert frase_hora(datetime(2026, 10, 18, 14, 5)) == "São 14 horas e 5."
    assert frase_hora(datetime(2026, 10, 18, 1, 0)) == "É 1 hora."
    assert frase_tempo({"temp": 18, "ceu": "nublado", "chuva_pct": 10}) == \
        "Lá fora estão 18 graus, nublado."
    assert "chance de chuva" in frase_tempo({"temp": 15, "ceu": "chuva", "chuva_pct": 80})
    assert frase_tempo(None) == ""


class _MemoriaFalsa:
    def __init__(self, texto):
        self.texto = texto

    def bloco_identidade(self):
        return self.texto


class _Assistente:
    pass


def test_nome_vem_da_memoria_depois_do_config(monkeypatch):
    monkeypatch.delenv("JARVIS_NOME", raising=False)
    a = _Assistente()
    a.memoria = _MemoriaFalsa("O QUE VOCÊ SABE SOBRE O USUÁRIO:\n- O usuário se chama Tiago")
    assert nome_do_dono(a, "Outro") == "Tiago"
    a.memoria = _MemoriaFalsa("")
    assert nome_do_dono(a, "Outro") == "Outro"
    monkeypatch.setenv("JARVIS_NOME", "Ana")
    assert nome_do_dono(a, "") == "Ana"
    monkeypatch.delenv("JARVIS_NOME")
    assert nome_do_dono(None, "") == ""


class _FerramentasFalsas:
    """Regista o que se pediu para abrir. "Cursor" não está instalado."""

    def __init__(self):
        self.pedidos = []

    def executar(self, nome, argumentos):
        self.pedidos.append((nome, argumentos["alvo"]))
        if argumentos["alvo"] == "Cursor":
            return {"ok": False, "texto": "não encontrei"}
        return {"ok": True, "alvo": argumentos["alvo"]}


class _Tarefa:
    def __init__(self, pergunta, proxima):
        self.pergunta, self.proxima = pergunta, proxima


class _Agendador:
    def __init__(self, tarefas):
        self.tarefas = tarefas

    def listar(self, estado):
        return self.tarefas


def _cfg(tmp_path):
    from core.config import (Config, EmbeddingsCfg, LLMCfg, PathsCfg, RerankerCfg,
                             RetrievalCfg)

    return Config(paths=PathsCfg(documents=tmp_path / "d", vectordb=tmp_path / "v",
                                 models=tmp_path / "m", database=tmp_path / "j.db"),
                  llm=LLMCfg(model="x"), embeddings=EmbeddingsCfg(model="x", dim=8),
                  reranker=RerankerCfg(model="x"), retrieval=RetrievalCfg())


def test_rotina_fala_saudacao_resumo_e_abre_as_apps_do_perfil(tmp_path):
    from core.perfis import GerenciadorPerfis
    from core.tools import NOME_ABRIR

    agora = datetime(2026, 10, 18, 9, 30)
    a = _Assistente()
    a.memoria = _MemoriaFalsa("- O usuário se chama Tiago")
    a.perfis = GerenciadorPerfis(arquivo=tmp_path / "perfil.json", inicial="casa")
    a.ferramentas = _FerramentasFalsas()
    a.agendador = _Agendador([
        _Tarefa("lembrete: ligar ao pai", datetime(2026, 10, 18, 15, 0).timestamp()),
        _Tarefa("faça o resumo do dia", datetime(2026, 10, 18, 11, 0).timestamp()),
        _Tarefa("lembrete: ontem", datetime(2026, 10, 17, 15, 0).timestamp()),
    ])
    rotina = RotinaChegada(_cfg(tmp_path), a, agora=agora,
                           obter_tempo=lambda: {"temp": 17, "ceu": "nublado",
                                                "chuva_pct": 0})
    eventos = list(rotina.eventos())
    frases = [e.text for e in eventos if e.kind == "sentence"]

    assert frases[0] == "Bem-vindo, Tiago."
    assert "São 9 horas e 30." in frases
    assert "Lá fora estão 17 graus, nublado." in frases
    lembretes = [f for f in frases if "lembrete" in f]
    assert len(lembretes) == 1 and "ligar ao pai" in lembretes[0]
    assert "resumo do dia" not in " ".join(frases)        # tarefa, não lembrete
    assert eventos[-1].kind == "done" and eventos[-1].timings["modo"] == "palmas"

    # O perfil de trabalho foi ativado e as apps abertas pelas ferramentas,
    # com o VS Code como reserva do Cursor.
    assert a.perfis.ativo.nome == "trabalho"
    assert a.ferramentas.pedidos == [(NOME_ABRIR, "Spotify"), (NOME_ABRIR, "Chrome"),
                                     (NOME_ABRIR, "Cursor"),
                                     (NOME_ABRIR, "Visual Studio Code")]
    # As apps abrem ANTES da saudação: uma interrupção a meio da fala não
    # deixa a chegada a meias.
    tipos = [e.kind for e in eventos]
    assert tipos.index("perfil") < tipos.index("sentence")
    assert max(i for i, k in enumerate(tipos) if k == "log") < tipos.index("sentence")


def test_rotina_com_apps_do_config_e_sem_resumo(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.palmas.rotina.apps = ["Spotify"]
    cfg.palmas.rotina.resumo = False
    a = _Assistente()
    a.ferramentas = _FerramentasFalsas()

    def tempo():
        raise AssertionError("sem resumo não se vai à rede")

    eventos = list(RotinaChegada(cfg, a, agora=datetime(2026, 10, 18, 20, 0),
                                 obter_tempo=tempo).eventos())
    frases = [e.text for e in eventos if e.kind == "sentence"]
    assert frases == ["Boa noite. Bem-vindo."]
    assert [p[1] for p in a.ferramentas.pedidos] == ["Spotify"]


def test_rotina_sem_ferramentas_avisa_e_ainda_cumprimenta(tmp_path):
    eventos = list(RotinaChegada(_cfg(tmp_path), _Assistente(),
                                 agora=datetime(2026, 10, 18, 9, 0),
                                 obter_tempo=lambda: None).eventos())
    assert any(e.kind == "log" and "não abri" in e.text for e in eventos)
    assert [e.text for e in eventos if e.kind == "sentence"][0] == "Bem-vindo."


def test_tempo_que_falha_nao_estraga_a_rotina(tmp_path):
    def tempo():
        raise TimeoutError("rede em baixo")

    eventos = list(RotinaChegada(_cfg(tmp_path), _Assistente(),
                                 agora=datetime(2026, 10, 18, 9, 0),
                                 obter_tempo=tempo).eventos())
    frases = [e.text for e in eventos if e.kind == "sentence"]
    assert frases == ["Bem-vindo.", "São 9 horas."]


# ----------------------------------------------------------- no loop de voz
class _DetectorQueDispara:
    def __init__(self):
        self.alimentados = 0
        self.reinicios = 0

    def reiniciar(self):
        self.reinicios += 1

    def alimentar_pcm16(self, frame):
        self.alimentados += 1
        return True


def _esperar(cond, prazo=3.0):
    fim = time.monotonic() + prazo
    while time.monotonic() < fim:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_loop_constroi_o_detector_do_config(tmp_path, monkeypatch):
    from tests.test_voice_loop import montar_loop

    loop, _ = montar_loop(tmp_path, [], monkeypatch)
    assert isinstance(loop.palmas, DetectorPalmas)


def test_palmas_no_loop_disparam_a_rotina_como_um_turno(tmp_path, monkeypatch):
    from interfaces.voice_loop import Estado
    from tests.test_voice_loop import montar_loop

    loop, emitidos = montar_loop(tmp_path, [], monkeypatch)
    loop.desmutar()
    loop.palmas = _DetectorQueDispara()
    resets_vad = loop.detector.resets

    loop._ouvir_palmas(b"\x00\x00" * 512, Estado.OUVINDO)

    assert {"tipo": "log", "nivel": "info", "texto": "palmas: rotina de chegada"} in emitidos
    # O trecho de "fala" que as palmas possam ter aberto no VAD é descartado.
    assert loop.detector.resets > resets_vad
    assert _esperar(lambda: loop.tts.sintetizados)
    assert _esperar(lambda: loop._turno is None or not loop._turno.is_alive())
    assert loop.tts.sintetizados[0].startswith(("Bem-vindo", "Boa tarde", "Boa noite"))
    # Não aparece como uma pergunta do utilizador no painel.
    assert not any(e.get("tipo") == "transcricao" for e in emitidos)
    assert any(e.get("tipo") == "resposta" for e in emitidos)
    assert _esperar(lambda: loop.estado == Estado.OUVINDO)


@pytest.mark.parametrize("situacao", ["falando", "processando", "mudo", "ditando", "turno"])
def test_palmas_nao_sao_ouvidas_fora_da_escuta_ociosa(tmp_path, monkeypatch, situacao):
    import threading

    from interfaces.voice_loop import Estado
    from tests.test_voice_loop import montar_loop

    loop, emitidos = montar_loop(tmp_path, [], monkeypatch)
    loop.desmutar()
    det = loop.palmas = _DetectorQueDispara()
    estado = Estado.OUVINDO
    libera = threading.Event()
    if situacao == "falando":
        estado = Estado.FALANDO
    elif situacao == "processando":
        estado = Estado.PROCESSANDO
    elif situacao == "mudo":
        loop.mutar()
        estado = Estado.MUDO
    elif situacao == "ditando":
        loop.assistant.ditando = True
    else:
        loop._turno = threading.Thread(target=libera.wait, daemon=True)
        loop._turno.start()

    loop._ouvir_palmas(b"\x00\x00" * 512, estado)
    libera.set()

    assert det.alimentados == 0 and det.reinicios == 1
    assert not any("palmas" in str(e.get("texto", "")) for e in emitidos)


def test_rotina_espera_o_turno_em_curso_e_desiste_com_aviso(tmp_path, monkeypatch):
    import threading

    from tests.test_voice_loop import montar_loop

    loop, emitidos = montar_loop(tmp_path, [], monkeypatch)
    libera = threading.Event()
    loop._turno = threading.Thread(target=libera.wait, daemon=True)
    loop._turno.start()
    loop._rodando.set()
    try:
        loop._chegada_por_palmas(espera_s=0.3)
    finally:
        libera.set()
    assert any("não correu" in str(e.get("texto", "")) for e in emitidos)
    assert loop.tts.sintetizados == []


def test_palmas_desligadas_no_config(tmp_path, monkeypatch):
    from core.palmas import criar_detector

    cfg = _cfg(tmp_path)
    assert criar_detector(cfg) is not None
    cfg.palmas.habilitado = False
    assert criar_detector(cfg) is None


def test_o_turno_que_as_proprias_palmas_abriram_nao_as_calam(tmp_path, monkeypatch):
    """23/10, "as palmas não funcionam": o VAD fecha o trecho das palmas aos
    500 ms e abre um turno; o detector (que decide aos 700 ms) era reiniciado
    antes de disparar. Um turno acabado de nascer não conta — e é cancelado."""
    import threading
    import time as _t

    from interfaces.voice_loop import Estado
    from tests.test_voice_loop import montar_loop

    loop, emitidos = montar_loop(tmp_path, [], monkeypatch)
    loop.desmutar()
    det = loop.palmas = _DetectorQueDispara()
    libera = threading.Event()
    loop._turno = threading.Thread(target=libera.wait, daemon=True)
    loop._turno.start()
    loop._turno_desde = _t.monotonic()            # acabou de nascer (o "estalo")
    try:
        loop._ouvir_palmas(b"\x00\x00" * 512, Estado.PROCESSANDO)
        assert det.alimentados == 1
        assert loop._interrompido.is_set()
        assert {"tipo": "log", "nivel": "info", "texto": "palmas: rotina de chegada"} in emitidos
    finally:
        libera.set()


def _abafada(s: "Sinais", amp: float) -> np.ndarray:
    """Palma como o HyperX SoloCast do Tiago a dá a 16 kHz: pouca parte aguda."""
    p = s.palma(amp)
    return np.convolve(p, np.ones(10) / 10, "same").astype(np.float32) * 3.0


@pytest.mark.parametrize("semente", SEMENTES)
def test_palmas_reais_abafadas_e_com_eco_disparam(semente):
    """23/10, dados reais de /api/palmas: palmas a −3/−7 dBFS recusadas como
    "grave" (agudos 0,06–0,10) e um eco fraco 0,34 s depois a cancelar a dupla."""
    s = Sinais(semente)
    p1, p2 = _abafada(s, 0.5), _abafada(s, 0.45)
    eco = s.palma(0.004)
    sinal = s.cola(1.5, p1, 0.35 - len(p1) / TAXA, p2, 0.12, eco, 2.0)
    assert disparos(sinal) == 1


@pytest.mark.parametrize("semente", SEMENTES)
def test_porta_unica_abafada_continua_sem_disparar(semente):
    s = Sinais(semente)
    assert disparos(s.cola(1.5, s.porta(0.9), 2.0)) == 0
