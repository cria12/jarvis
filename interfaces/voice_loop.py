"""Loop de conversa por voz: a máquina de estados do JARVIS.

ARQUITETURA DE THREADS — é aqui que o barge-in vive ou morre.

    Thread do microfone (esta classe, _run)
        Lê quadros de 32 ms SEM PARAR, inclusive enquanto o assistente fala.
        É a única thread que toca o VAD.

    Thread do turno (_processar_turno)
        Faz STT, consulta o assistente e sintetiza a fala. Demora segundos.

Se o turno rodasse na thread do microfone, nenhum quadro seria lido enquanto o
assistente fala — e barge-in seria impossível por construção. Separar as duas
é o que permite ouvir "para" no meio da resposta.

Estados:
    MUDO        -> microfone desligado; nada entra nem sai
    OUVINDO     -> captando, VAD procurando início de fala
    PROCESSANDO -> transcrevendo, buscando nos documentos e gerando
    FALANDO     -> reproduzindo a resposta (aceita interrupção)
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from enum import Enum
from typing import Callable, Deque, Optional, Tuple

from adapters.audio import (AudioPlayer, MicrophoneStream, SpeechToText,
                            TextToSpeech, TurnDetector)
from core.assistant import Assistant
from core.config import Config
from core.palmas import RotinaChegada, criar_detector
from interfaces.metrics import Saude, checar_ollama


class Estado(str, Enum):
    MUDO = "mudo"
    OUVINDO = "ouvindo"
    PROCESSANDO = "processando"
    FALANDO = "falando"


Emissor = Callable[[dict], None]

# Quantas perguntas digitadas podem esperar. Baixo de propósito: uma fila que
# cresce sem limite transforma um turno preso numa enxurrada de respostas
# atrasadas e fora de contexto. Cheia, o assistente RECUSA e avisa.
MAX_FILA_TEXTO = 3
# Em aula, trechos de fala que chegam durante um turno esperam aqui (ver
# `_despachar_turno`). Quatro trechos ~ meio minuto de fala contínua.
MAX_FILA_AUDIO_AULA = 4

# Quanto o arranque espera pelo áudio antes de seguir sem ele. Medido: num
# arranque saudável saída e microfone abrem em 1-3 s. Dez segundos é folga de
# sobra para o caso bom e um teto aceitável para o caso em que um dispositivo
# nunca responde — que, antes deste prazo, prendia o servidor para sempre.
ESPERA_AUDIO_S = 10.0

# Na janela de seguimento, o que é só ruído transcrito: muletas e sílabas
# soltas. "hum" não é a conversa a continuar; "e amanhã?" é.
_SO_RUIDO = re.compile(r"^(?:hu*m+|h+m+|ã+h*|ah+n*|eh+|uh+|oh+|é+h*|[aeiouãé])$")


def _tem_conteudo(texto: str) -> bool:
    """Há ao menos uma palavra que não é muleta nem sílaba solta?"""
    palavras = re.findall(r"\w+", (texto or "").lower())
    return any(not _SO_RUIDO.match(p) for p in palavras)


class VoiceLoop:
    def __init__(self, cfg: Config, assistant: Assistant, on_event: Optional[Emissor] = None):
        self.cfg = cfg
        self.assistant = assistant
        self._emitir_cb = on_event or (lambda evento: None)

        self.saude = Saude()

        # MODO SERVIDOR (audio.habilitado = false, ou JARVIS_AUDIO=0): numa VPS
        # não há microfone nem alto-falante, e o celular manda TEXTO. Carregar
        # o Whisper e a voz custaria ~2 GB de RAM para nada — e procurar uma
        # placa de som num contentor é pedir para pendurar o arranque.
        if not cfg.audio.habilitado:
            self.stt = self.tts = self.player = self.mic = self.detector = None
            self._audio_pronto = threading.Event()
            self._audio_pronto.set()
            for nome in ("stt", "tts", "saida_audio", "microfone", "vad"):
                self.saude.marcar(nome, True, "desligado (modo servidor)")
            self._iniciar_estado()
            return

        # Construção TOLERANTE A FALHAS. Antes, um erro ao abrir o microfone ou
        # ao carregar o Whisper estourava aqui, o servidor nem subia e o painel
        # ficava preso em "INITIALIZING" para sempre, sem dizer o motivo.
        # Agora cada componente falha isoladamente, registra o erro na saúde e
        # o painel mostra OFFLINE/DEGRADADO com a causa.
        self.stt = self._construir("stt", lambda: SpeechToText(cfg.audio, cfg.paths.models))
        self.tts = self._construir("tts", lambda: self._montar_tts(cfg))
        taxa_saida = getattr(self.tts, "sample_rate", 22050)

        # ÁUDIO EM SEGUNDO PLANO, COM PRAZO.
        #
        # A construção acima já era tolerante a ERROS, mas não a BLOQUEIOS: um
        # fone Bluetooth desligado como saída padrão do Windows faz a abertura
        # do dispositivo simplesmente não voltar. O servidor inteiro ficava
        # preso aqui — e com ele o celular, a TV e o painel, nenhum dos quais
        # precisa de alto-falante para funcionar.
        #
        # Então o áudio monta numa thread e o construtor espera por ele até
        # ESPERA_AUDIO_S. No caso saudável (e sempre nos testes, com
        # dispositivos falsos) ele chega bem antes do prazo e nada muda. Se um
        # dispositivo pendurar, o servidor sobe sem ele, o modo texto e o
        # celular funcionam, e o áudio entra quando — e se — chegar.
        self.player = None
        self.mic = None
        self._audio_pronto = threading.Event()
        threading.Thread(target=self._montar_audio, args=(taxa_saida,),
                         name="montar-audio", daemon=True).start()
        if not self._audio_pronto.wait(ESPERA_AUDIO_S):
            self.saude.carregando("saida_audio", "dispositivo de áudio lento a abrir")
            self._emitir({"tipo": "log", "nivel": "aviso",
                          "texto": "o áudio está a demorar a abrir; o assistente "
                                   "segue sem esperar (celular e texto funcionam)"})
        self.detector = self._construir("vad", lambda: TurnDetector(cfg.audio))
        # "Hey JARVIS" (adapters/ativacao.py, 25/11). Sem modelos, ou
        # desligado no config, fica None e valem o nome falado e os atalhos.
        try:
            from adapters.ativacao import criar_detetor

            self.ativacao = criar_detetor(cfg)
        except Exception:
            self.ativacao = None
        if self.ativacao is not None:
            # Só quando carregou: sem modelos (a VPS) não é avaria, é ausência.
            self.saude.marcar("ativacao", True, "Hey JARVIS")
        self._iniciar_estado()

    def _iniciar_estado(self) -> None:
        """Estado dos turnos e filas — igual com ou sem áudio."""
        cfg = self.cfg
        try:
            self.assistant.avisar_dono = self._avisar_dono
        except Exception:
            pass        # um assistente de teste sem atributos livres
        self._estado = Estado.MUDO
        # A VONTADE do usuário, separada do estado. O estado é sobrescrito a
        # cada turno (PROCESSANDO, FALANDO); se o mudo morasse só nele, um
        # lembrete, um pedido do celular ou uma pergunta digitada apagavam o
        # MUDO — e o fim do turno, sem saber que estava mudo, reabria o
        # microfone sozinho. Com a pessoa a achar que ele estava desligado.
        self._mudo = True
        self._rodando = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._turno: Optional[threading.Thread] = None
        self._turno_desde = 0.0
        self._interrompido = threading.Event()
        self._lock = threading.Lock()
        # Fila de perguntas DIGITADAS que chegaram com o assistente ocupado.
        # `_trava_turno` protege a dupla (fila, turno em curso): sem ela, um
        # texto podia entrar na fila no exato instante em que o último turno
        # decidia que ela estava vazia.
        self._fila_texto: Deque[Tuple[str, bool, bool]] = deque()
        self._fila_audio: Deque[bytes] = deque()
        self._trava_turno = threading.Lock()
        # Texto do turno DIGITADO em curso (None num turno de voz). Serve a
        # `abandonar`: só se interrompe a pergunta que se pediu para largar.
        self._turno_texto: Optional[str] = None

        # JANELA DE SEGUIMENTO (ver `_abrir_seguimento`): até quando (relógio
        # monótono) a fala que COMEÇAR é para o JARVIS sem o nome; 0 = fechada.
        # `_fala_desde` é quando começou a fala que o VAD está a ouvir.
        self._seguimento_ate = 0.0
        self._fala_desde: Optional[float] = None
        self._falando_antes = False

        # Contador independente do TurnDetector: durante a fala do assistente
        # o detector de turnos está parado, mas precisamos saber se o usuário
        # começou a falar por cima.
        self._quadros_barge = 0
        self._n_barge = cfg.audio.ms_to_frames(cfg.audio.barge_in_speech_ms)
        # Níveis (dBFS) do que o micro ouve enquanto o JARVIS fala: ~1,5 s.
        self._eco_niveis: Deque[float] = deque(maxlen=max(10, cfg.audio.ms_to_frames(1500)))
        self._n_eco_min = max(5, cfg.audio.ms_to_frames(320))

        from core.verificacao import MedidorNivel

        self.nivel_entrada = MedidorNivel()
        # Duas palmas = chegada (core/palmas.py). Sem áudio não há palmas.
        self.palmas =criar_detector(cfg) if cfg.audio.habilitado else None
        # Carregar-para-falar (adapters/atalhos.py): Ctrl Direito = comando,
        # Alt Direito = ditado. Lê os MESMOS quadros deste laço — nunca um
        # segundo microfone.
        self.atalhos = None
        if cfg.audio.habilitado:
            from adapters.atalhos import criar_atalhos

            try:
                self.atalhos = criar_atalhos(cfg, emitir=self._emitir,
                                             ao_comecar=self._atalho_comecou)
            except Exception as exc:
                self._emitir({"tipo": "log", "nivel": "aviso",
                              "texto": f"teclas de falar indisponíveis: {exc}"})

    # ------------------------------------------------------------- estado
    @property
    def estado(self) -> Estado:
        return self._estado

    @property
    def em_aula(self) -> bool:
        aula = getattr(self.assistant, "aula", None)
        return bool(aula is not None and aula.ativa)

    def _definir_estado(self, novo: Estado) -> None:
        with self._lock:
            if self._estado == novo:
                return
            self._estado = novo
        self._emitir({"tipo": "estado", "estado": novo.value})
        if novo != Estado.OUVINDO:
            # Um turno começou (ou o microfone fechou): a janela já serviu.
            self._fechar_seguimento()

    # ------------------------------------------------- janela de seguimento
    # O PEDIDO (23/10): depois de uma resposta, continuar a conversa sem
    # repetir "Jarvis" — "Jarvis, que horas são?" … "e amanhã, chove?" —, como
    # o "follow-up" de outros assistentes. A fala que COMEÇAR nos N segundos a
    # seguir à resposta (audio.janela_seguimento_s; 0 desliga) é tratada como
    # dirigida a ele: passa o `exigir_nome`, e o assistente sabe-o
    # (`turno_dirigido`, que o "bom dia" usa). Não abre em aula nem a ditar
    # (lá a fala não é conversa), nem com o microfone mudo; ruído ou uma
    # muleta sozinha ("hum") dentro da janela não contam como seguimento.
    def _janela_s(self) -> float:
        try:
            return max(0.0, float(getattr(self.cfg.audio, "janela_seguimento_s", 0) or 0))
        except (TypeError, ValueError):
            return 0.0

    def em_seguimento(self, quando: Optional[float] = None) -> bool:
        """A fala que começa em `quando` (agora, por omissão) está na janela?"""
        quando = time.monotonic() if quando is None else quando
        return quando < getattr(self, "_seguimento_ate", 0.0)

    def _abrir_seguimento(self) -> bool:
        janela = self._janela_s()
        if (janela <= 0 or self._mudo or self.em_aula
                or getattr(self.assistant, "ditando", False)):
            return False
        self._seguimento_ate = time.monotonic() + janela
        # A pílula e o painel mostram "a ouvir" enquanto a janela está aberta.
        self._emitir({"tipo": "seguimento", "ativo": True, "segundos": janela})
        return True

    def _ao_ativar(self, pontuacao: float) -> None:
        """"Hey JARVIS": a fala que se segue é para o JARVIS, sem o nome.

        A janela de seguimento é a escuta aberta: dura `silencio_s` (6 s) e
        cada fala a prolonga; sem fala, o laço fecha-a e volta ao repouso.
        O pré-roll de 320 ms é o do VAD (`audio.vad_preroll_ms`), que já está
        a guardar os quadros — a primeira sílaba não se perde.
        """
        ww = getattr(getattr(self.cfg, "ativacao", None), "wake_word", None)
        silencio = float(getattr(ww, "silencio_s", 6.0) or 6.0)
        if self._mudo or self.em_aula or getattr(self.assistant, "ditando", False):
            return
        self._seguimento_ate = time.monotonic() + silencio
        self._por_ativacao = True
        self._emitir({"tipo": "WAKE_WORD_DETECTED", "pontuacao": round(float(pontuacao), 3)})
        self._emitir({"tipo": "seguimento", "ativo": True, "segundos": silencio})

    def _fechar_seguimento(self) -> None:
        if getattr(self, "_seguimento_ate", 0.0):
            self._seguimento_ate = 0.0
            self._emitir({"tipo": "seguimento", "ativo": False})

    def _passa_pelo_nome(self, texto: str, dirigida: str) -> bool:
        """Com `audio.exigir_nome`, a fala do microfone aberto só vale se
        chamar o JARVIS pelo nome — o mesmo nome (e os erros do Whisper com
        ele) que o assistente tira com `remover_vocativo`. Passam sempre: a
        tecla de falar, a janela de seguimento, a aula e o ditado (que têm
        regras próprias) e a resposta a uma pergunta no ar ("Confirma?")."""
        if not getattr(self.cfg.audio, "exigir_nome", False) or dirigida:
            return True
        if self.em_aula or getattr(self.assistant, "ditando", False):
            return True
        # Teleponto aberto: quem lê o guião não diz "Jarvis" — e a faixa
        # precisa dessas falas para acompanhar a leitura (23/10).
        faixa = getattr(self.assistant, "teleponto_faixa", None)
        if faixa is not None and getattr(faixa, "ativa", False):
            return True
        # Modo jogo ligado: "drift à esquerda" a meio de uma curva não pode
        # esperar por um "Jarvis, …" (24/10). Só os atalhos e o "para".
        mj = getattr(self.assistant, "modo_jogo", None)
        if mj is not None and getattr(mj, "ligado", False):
            from core import jogo as _jogo

            from piloto.voice_control import DESLIGAR_PILOTO, LIGAR_PILOTO

            limpo = _jogo._limpo(texto)
            if (_jogo.atalho_de(texto) is not None or _jogo.PARAR.match(_jogo._norm(texto))
                    or DESLIGAR_PILOTO.match(limpo) or LIGAR_PILOTO.match(limpo)):
                return True
        try:
            if getattr(self.assistant, "espera_resposta", False):
                return True
        except Exception:
            pass
        from core.generator import remover_vocativo

        return remover_vocativo(texto) != (texto or "").strip()

    def _emitir(self, evento: dict) -> None:
        try:
            self._emitir_cb(evento)
        except Exception:
            pass  # a UI nunca pode derrubar o loop de áudio

    # ------------------------------------------------------------ controle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._rodando.set()
        self._thread = threading.Thread(target=self._run, name="voice-loop", daemon=True)
        self._thread.start()
        # O relógio fala pela mesma boca. Uma tarefa agendada entra como se
        # tivesse sido dita agora: mesma fila, mesmo portão de segurança,
        # mesma voz. Não existe um segundo caminho de execução.
        ag = getattr(self.assistant, "agendador", None)
        if ag is not None:
            ag.executor = self._executar_agendada
            ag.iniciar()
        # O agente de código (core/agente_codigo.py) avisa no fim de um
        # trabalho: no WhatsApp, por `avisar` (lido na hora do aviso — a ponte
        # liga-o depois deste start), e falado como um turno com prefixo, na
        # mesma fila e na mesma boca de tudo o resto.
        if getattr(self.assistant, "agente_codigo", None) is not None:
            from core.agente_codigo import PREFIXO_AVISO

            self.assistant.avisar_fora = lambda t: self.avisar(t) if self.avisar else False
            self.assistant.falar_depois = (
                lambda t: self.processar_texto(f"{PREFIXO_AVISO} {t}", falar=True))
        # O fim de um foco (core/foco.py) chega fora de qualquer turno, como
        # o aviso do agente: dito pela mesma fila e mandado ao WhatsApp.
        org = getattr(self.assistant, "organizador", None)
        if org is not None:
            from core.agente_codigo import PREFIXO_AVISO as _AVISO

            org.ligar_avisos(
                falar=lambda t: self.processar_texto(f"{_AVISO} {t}", falar=True),
                avisar=lambda t: self.avisar(t) if self.avisar else False)

    # Quem mais avisar quando um lembrete toca (o app liga-o ao WhatsApp do
    # dono). Sem isto, um lembrete na VPS tocava para ninguém: não há
    # alto-falante, e o dono está longe do PC.
    avisar: Optional[Callable[[str], object]] = None
    # Quem entrega uma tarefa agendada por outro caminho, sem a fala. Na VPS,
    # "todo dia às 8 faz o resumo do dia" era FALADO numa máquina sem
    # alto-falante; o app liga isto ao WhatsApp (app._agendada_na_vps).
    # True = entregue, e a tarefa não passa pela fila da voz.
    entregar_agendada: Optional[Callable[[str], bool]] = None

    def _avisar_dono(self, texto: str) -> bool:
        """"Manda a rota para o meu telemóvel": o mesmo caminho dos lembretes.

        Lido a cada chamada, e não copiado ao arrancar, porque o app liga
        `avisar` DEPOIS de construir o loop (quando a ponte sobe)."""
        if self.avisar is None:
            return False
        return bool(self.avisar(texto))

    def _executar_agendada(self, pergunta: str, falar: bool) -> str:
        if self.entregar_agendada is not None:
            try:
                if self.entregar_agendada(pergunta):
                    return "entregue"
            except Exception as exc:
                self._emitir({"tipo": "log", "nivel": "aviso",
                              "texto": f"tarefa agendada não chegou ao WhatsApp: {exc}"})
        if self.avisar is not None and pergunta.strip().lower().startswith("lembrete"):
            texto = pergunta.split(":", 1)[-1].strip() or pergunta
            try:
                self.avisar(f"⏰ Lembrete: {texto}")
            except Exception as exc:
                self._emitir({"tipo": "log", "nivel": "aviso",
                              "texto": f"lembrete não chegou ao WhatsApp: {exc}"})
        if not self.processar_texto(pergunta, falar=falar):
            # Levantar é o que faz o agendador registar FALHA e tentar de
            # novo; devolver texto contava o lembrete descartado como feito.
            raise RuntimeError("fila cheia: a tarefa não foi entregue")
        return "enfileirada"

    def stop(self) -> None:
        self._rodando.clear()
        self.mutar()
        if self._thread:
            self._thread.join(timeout=2.0)
        if self.player:
            self.player.close()
        if self.mic:
            self.mic.close()

    def desmutar(self) -> None:
        """Liga o microfone e entra em modo de escuta."""
        if not self.mic or not self.detector:
            pronto = getattr(self, "_audio_pronto", None)
            ainda_abrindo = pronto is not None and not pronto.is_set()
            self._emitir({"tipo": "log", "nivel": "aviso" if ainda_abrindo else "erro",
                          "texto": ("o microfone ainda está a abrir — tente daqui a "
                                    "pouco, ou use a entrada de TEXTO")
                                   if ainda_abrindo else
                                   "microfone indisponível — use a entrada de TEXTO"})
            return
        self._mudo = False
        if self._turno_em_curso():
            # O turno em curso devolve a escuta quando acabar; abrir o
            # microfone agora poria o laço a ouvir a própria resposta.
            return
        self._abrir_escuta()

    def turno_ha_s(self) -> float:
        """Há quanto tempo o turno atual está vivo (0 se não houver turno).

        É a medida de travamento: um turno legítimo termina em segundos, ou
        no máximo no prazo do Ollama. Um que dura dez minutos está preso.
        """
        turno = self._turno
        if turno is None or not turno.is_alive():
            return 0.0
        return time.monotonic() - self._turno_desde

    def _turno_em_curso(self) -> bool:
        with self._trava_turno:
            return (self._turno is not None and self._turno.is_alive()
                    and self._turno is not threading.current_thread())

    def _abrir_escuta(self) -> bool:
        """Reabre o microfone e passa a OUVINDO. Nunca levanta exceção.

        Chamado no `finally` de cada turno. Quando `mic.resume()` levantava
        ali (dispositivo sumido, headset Bluetooth a dormir), a exceção matava
        a thread do turno a meio do `finally`: o estado ficava PROCESSANDO
        para sempre e o JARVIS parava de ouvir sem dizer nada. O log desta
        máquina tinha onze tracebacks exatamente assim.
        """
        if self.detector:
            self.detector.reset()
        self._quadros_barge = 0
        try:
            if self.mic:
                self.mic.resume()
        except Exception as exc:
            self._mudo = True
            self._definir_estado(Estado.MUDO)
            self._emitir({"tipo": "log", "nivel": "erro",
                          "texto": f"o microfone não reabriu ({exc}); fiquei "
                                   f"mudo. Clique no microfone para tentar de "
                                   f"novo, ou use a entrada de texto."})
            return False
        self._definir_estado(Estado.OUVINDO)
        return True

    def mutar(self) -> None:
        """Mudo imediato: corta a captação E o áudio que estiver tocando."""
        self._mudo = True
        self._interromper()
        if self.mic:
            try:
                self.mic.pause()
            except Exception as exc:
                self._emitir({"tipo": "log", "nivel": "aviso",
                              "texto": f"erro ao fechar o microfone: {exc}"})
        if self.detector:
            self.detector.reset()
        self._definir_estado(Estado.MUDO)

    def alternar_mudo(self) -> bool:
        """Botão principal. Devolve True se ficou ativo (ouvindo)."""
        if self._mudo:
            self.desmutar()
            return True
        self.mutar()
        return False

    def _interromper(self) -> None:
        """Aborta o turno em andamento: para o áudio e sinaliza o LLM."""
        self._interrompido.set()
        if self.player:
            self.player.stop()

    def interromper_por_clique(self) -> None:
        """Barge-in manual: usuário clicou no microfone enquanto o JARVIS falava."""
        if self._estado in (Estado.FALANDO, Estado.PROCESSANDO):
            self._interromper()
            self._emitir({"tipo": "interrompido", "origem": "clique"})
            if self.detector:
                self.detector.reset()
            self._definir_estado(Estado.MUDO if self._mudo else Estado.OUVINDO)

    @staticmethod
    def _montar_tts(cfg: Config):
        """Piper, ou o Voicebox com o Piper de reserva.

        O Voicebox recebe o Piper JÁ CONSTRUÍDO como reserva: se a API não
        responder, a fala continua — só muda a voz. Um assistente de voz que
        emudece porque um aplicativo não está aberto é a pior falha possível.
        """
        piper = TextToSpeech(cfg.audio, cfg.paths.models)
        if (cfg.audio.tts_engine or "piper").strip().lower() != "voicebox":
            return piper
        from adapters.tts_voicebox import VoiceboxTTS

        return VoiceboxTTS(cfg.audio, reserva=piper)

    def _montar_audio(self, taxa_saida: int) -> None:
        """Abre saída e microfone. Roda fora do construtor — ver ESPERA_AUDIO_S."""
        try:
            self.player = self._construir(
                "saida_audio",
                lambda: AudioPlayer(taxa_saida, device=self.cfg.audio.output_device))
            self.mic = self._construir("microfone",
                                       lambda: MicrophoneStream(self.cfg.audio))
        finally:
            self._audio_pronto.set()
            self._emitir({"tipo": "saude", "saude": self.saude.para_json()})

    def _construir(self, nome: str, fabrica):
        """Instancia um componente registrando sucesso ou falha na saúde."""
        try:
            objeto = fabrica()
            self.saude.marcar(nome, True)
            return objeto
        except Exception as exc:
            detalhe = f"{type(exc).__name__}: {exc}"
            self.saude.marcar(nome, False, detalhe)
            self._emitir({"tipo": "log", "nivel": "erro",
                          "texto": f"falha em {nome} — {detalhe}"})
            return None

    def warmup(self) -> None:
        """Aquece os modelos reportando progresso a cada passo.

        Emitir progresso não é enfeite: o aquecimento leva ~10 s e, sem esses
        eventos, o painel não tem como distinguir "ainda carregando" de
        "travou". Cada etapa também grava seu resultado na saúde.
        """
        etapas = [
            ("stt", "Reconhecimento de fala", lambda: self.stt and self.stt.warmup()),
            ("tts", "Síntese de voz", lambda: self.tts and self.tts.warmup()),
            ("embeddings", "Modelo de embeddings",
             lambda: self.assistant.embedder
             and self.assistant.embedder.embed_query("aquecimento")),
            ("reranker", "Reranker",
             lambda: self.assistant.reranker
             and self.assistant.reranker.scores("aquecimento", ["texto"])),
            ("llm", "Modelo de linguagem", self._aquecer_llm),
        ]
        for nome, rotulo, acao in etapas:
            if nome in ("stt", "tts") and not self.cfg.audio.habilitado:
                continue        # modo servidor: fica "desligado", não "ok"
            if nome in ("embeddings", "reranker") and not self.cfg.retrieval.habilitado:
                self.saude.marcar(nome, True, "desligado (sem documentos)")
                continue
            self.saude.carregando(nome, rotulo)
            self._emitir({"tipo": "saude", "saude": self.saude.para_json(),
                          "texto": f"carregando {rotulo}..."})
            try:
                acao()
                self.saude.marcar(nome, True, rotulo)
            except Exception as exc:
                self.saude.marcar(nome, False, f"{type(exc).__name__}: {exc}")
                self._emitir({"tipo": "log", "nivel": "erro",
                              "texto": f"{rotulo}: {type(exc).__name__}: {exc}"})
                if nome == "llm" and getattr(self.assistant.llm, "recusado", False) is not True:
                    threading.Thread(target=self._reaquecer_llm, name="reaquecer-llm",
                                     daemon=True).start()

        self._emitir({"tipo": "saude", "saude": self.saude.para_json(),
                      "texto": "inicialização concluída"})

    def _reaquecer_llm(self, intervalo_s: float = 15.0, limite_s: float = 3600.0) -> None:
        """O Ollama não estava de pé no arranque: tenta de novo até subir.

        Visto a 09/10: o JARVIS subiu antes do Ollama, o aquecimento falhou e
        o modelo ficou fora da GPU — cada pergunta pela Siri pagava ~10 s de
        carga e passava do prazo. Assim que o Ollama responde, o modelo é
        carregado aqui, e não na primeira pergunta.
        """
        fim = time.monotonic() + limite_s
        while time.monotonic() < fim:
            time.sleep(intervalo_s)
            if not self._rodando.is_set() and self._thread is not None:
                return                       # o JARVIS está a desligar
            try:
                self._aquecer_llm()
            except Exception:
                continue
            self.saude.marcar("llm", True, "Modelo de linguagem")
            self._emitir({"tipo": "log", "nivel": "info",
                          "texto": "o Ollama subiu: modelo carregado e pronto"})
            self._emitir({"tipo": "saude", "saude": self.saude.para_json()})
            return

    def _aquecer_llm(self) -> None:
        """Confere que o Ollama responde E que o modelo existe antes de aquecer.

        Sem esta checagem, um Ollama fora do ar só apareceria como um turno de
        voz que nunca responde — exatamente o sintoma de "backend perdeu a
        conexão" com a interface parada esperando.
        """
        # Checa o modelo EM USO, não o pedido no config. Quando o pedido não
        # está baixado, o adapter já caiu para a reserva e o assistente
        # funciona — marcar o LLM como quebrado aqui seria mentir sobre um
        # sistema que está de pé.
        llm = self.assistant.llm
        modelo = getattr(llm, "model", self.cfg.llm.model)
        ok, detalhe = checar_ollama(self.cfg.llm.host, modelo)
        if not ok:
            raise RuntimeError(detalhe)
        # Modelo RECUSADO pelo host remoto (plano ou chave do Ollama Cloud): a
        # lista o mostra, mas nenhuma pergunta passaria. Falha à vista, com o
        # aviso do adapter, em vez de "ok" seguido de turnos que só dão erro.
        if getattr(llm, "recusado", False) is True:
            raise RuntimeError(getattr(llm, "aviso", "") or "modelo recusado pelo host")
        aviso = getattr(llm, "aviso", "")
        if aviso:
            self._emitir({"tipo": "log", "nivel": "aviso", "texto": aviso})
        llm.warmup()
        if getattr(llm, "recusado", False) is True:
            raise RuntimeError(getattr(llm, "aviso", "") or "modelo recusado pelo host")
        self._pre_ler_prompt_fixo()

    def _pre_ler_prompt_fixo(self) -> None:
        """Deixa o início FIXO do prompt de conversa já lido pelo Ollama.

        Sem ferramentas (VPS), toda pergunta usa o mesmo início — instruções,
        regras dos modos, perfil — e o Ollama reaproveita-o. Mas a PRIMEIRA
        pergunta depois de um reinício pagava-o inteiro: ~700 tokens a 62
        tokens/s no CPU da VPS, mais de 10 s, e a Siri desistia. Aqui ele é
        lido no arranque, quando ninguém está à espera.
        """
        a = self.assistant
        from core.generator import build_messages
        from core.retriever import RetrievalResult

        if getattr(a, "ferramentas", None) is not None:
            # PC (27/10): mesmo com GPU, a 1ª pergunta depois de arrancar
            # levava 5,7 s contra 1,1-1,6 s das seguintes — a 1ª busca no
            # LanceDB (3,6 s a frio), o reranker em trechos reais e a 1ª
            # leitura do prompt de decisão com as ferramentas. Tudo pago aqui.
            try:
                if getattr(a, "retriever", None) is not None:
                    a.retriever.retrieve("aquecimento do assistente")
                if hasattr(a, "_montar_decisao") and getattr(a.llm, "decidir_stream", None):
                    vazio = RetrievalResult(query="olá", chunks=[], confident=False)
                    msgs, defs = a._montar_decisao("olá", a._montar_mensagens("olá", vazio, []))
                    if msgs is not None:
                        for _ in a.llm.decidir_stream(msgs, defs):
                            pass
            except Exception:
                pass        # aquecimento: falhar aqui não pode travar nada
            return
        if not hasattr(a, "_fatos_fixos"):
            return

        try:
            msgs = build_messages("olá", RetrievalResult(query="olá", chunks=[],
                                                        confident=False),
                                  [], fatos=a._fatos_fixos(),
                                  # O MESMO prompt da conversa, senão a cache
                                  # aquece o prefixo errado.
                                  sem_documentos=getattr(a, "_sem_documentos",
                                                         lambda: False)())
            for _ in a.llm.stream(msgs):
                pass
        except Exception:
            pass            # aquecimento: falhar aqui não pode travar nada

    def revalidar(self) -> dict:
        """Recheca os serviços externos sob demanda (botão de status do painel)."""
        llm = getattr(self.assistant, "llm", None)
        modelo = getattr(llm, "model", self.cfg.llm.model)
        ok, detalhe = checar_ollama(self.cfg.llm.host, modelo)
        # A lista responder não desfaz uma recusa de plano/chave já vista.
        ok = ok and getattr(llm, "recusado", False) is not True
        self.saude.marcar("llm", ok, getattr(llm, "aviso", "") or detalhe)
        estado = self.saude.para_json()
        self._emitir({"tipo": "saude", "saude": estado})
        return estado

    # ----------------------------------------------------- entrada por texto
    def processar_texto(self, texto: str, falar: bool = True,
                        rapido: bool = False) -> bool:
        """Turno iniciado por teclado, sem passar pelo STT.

        Útil quando o ambiente está barulhento, quando a pergunta tem termos que
        o STT erra (códigos, nomes próprios) ou para testar o RAG sem falar.

        PERGUNTA DIGITADA ENTRA NA FILA, NUNCA SOME. Antes, se um turno já
        estivesse em curso, esta chamada simplesmente retornava — a pergunta
        desaparecia sem uma linha no log, e da interface era indistinguível de
        um travamento. Quem digitou e apertou Enter se comprometeu com a
        pergunta; o assistente estar ocupado é motivo para esperar, não para
        jogar fora.
        """
        texto = (texto or "").strip()
        if not texto:
            return False
        with self._trava_turno:
            if self._turno is not None and self._turno.is_alive():
                if len(self._fila_texto) >= MAX_FILA_TEXTO:
                    # Fila cheia é sintoma de turno preso. Recusar de forma
                    # VISÍVEL é melhor que acumular respostas que chegariam
                    # minutos depois, fora de contexto.
                    self._emitir({
                        "tipo": "log", "nivel": "aviso",
                        "texto": f"fila cheia ({MAX_FILA_TEXTO}); "
                                 f"descartei: {texto[:60]}"})
                    return False
                self._fila_texto.append((texto, falar, rapido))
                self._emitir({"tipo": "enfileirado", "texto": texto,
                              "na_fila": len(self._fila_texto)})
                self._emitir({
                    "tipo": "log", "nivel": "info",
                    "texto": f"ocupado; {len(self._fila_texto)} na fila: {texto[:60]}"})
                return True
            self._iniciar_turno_texto(texto, falar, rapido)
            return True

    def _iniciar_turno_texto(self, texto: str, falar: bool,
                             rapido: bool = False) -> None:
        """Dispara o turno. Só chame com `_trava_turno` na mão."""
        self._interrompido.clear()
        self._definir_estado(Estado.PROCESSANDO)
        self._turno_texto = texto
        self._turno = threading.Thread(
            target=self._processar_turno,
            kwargs={"audio": None, "texto": texto, "falar": falar, "rapido": rapido},
            name="turno-texto", daemon=True,
        )
        self._turno_desde = time.monotonic()
        self._turno.start()

    def _registrar_medidas_do_modelo(self, total_s: float) -> None:
        """Uma linha no registo com o que o modelo leu e gerou neste turno.

        É o que diz ONDE o tempo vai: ler o prompt novo (o que não veio da
        cache) ou escrever a resposta. Sem isto, "a Siri está lenta" não tinha
        por onde começar.
        """
        llm = getattr(self.assistant, "llm", None)
        m = getattr(llm, "medidas", None)
        if not isinstance(m, dict):
            return
        llm.medidas = None
        self._emitir({"tipo": "log", "nivel": "info", "texto": (
            f"modelo: leu {m['lidos']} tokens em {m['ler_s']} s, gerou "
            f"{m['gerados']} em {m['gerar_s']} s"
            + (f", carregou em {m['carregar_s']} s" if m["carregar_s"] > 0.5 else "")
            + f" (turno {total_s:.1f} s)")})

    def abandonar(self, texto: str) -> str:
        """Desiste de uma pergunta digitada cuja resposta já ninguém espera.

        O caso é a Siri no CPU da VPS: a resposta passa do prazo, a Siri
        desiste, e o turno continuava. A pergunta seguinte ficava na fila
        atrás dele, passava também do prazo, e ao fim de três a fila enchia e
        TUDO era recusado — "a Siri deixou de funcionar". Quem pergunta outra
        coisa já desistiu da anterior: tira-se da fila, ou interrompe-se se
        já estiver a correr. Só a pergunta com este texto; uma fala do
        microfone nunca é tocada. Devolve "fila", "turno" ou "".
        """
        texto = (texto or "").strip()
        with self._trava_turno:
            for item in list(self._fila_texto):
                if item[0] == texto:
                    self._fila_texto.remove(item)
                    return "fila"
            if (self._turno is not None and self._turno.is_alive()
                    and self._turno_texto == texto):
                self._interromper()
                self._emitir({"tipo": "log", "nivel": "info",
                              "texto": f"abandonei (pergunta nova): {texto[:60]}"})
                return "turno"
        return ""

    def _puxar_da_fila(self) -> bool:
        """Atende a próxima pergunta digitada. Devolve True se disparou uma.

        Chamado no fim de cada turno, ANTES de reabrir o microfone. A ordem
        importa e custou caro: reabrir o microfone nesta máquina leva dezenas
        de segundos (a mesma armadilha de host API do áudio no Windows), e
        drenar depois disso fazia uma pergunta DIGITADA esperar por hardware
        que ela nem usa. Na prática as respostas chegavam com ~60 s de atraso,
        a fila enchia e o assistente passava a recusar por "fila cheia" —
        parecendo, de novo, que a pergunta tinha sumido.

        Atende mesmo com o microfone mudo: quem digitou não depende do mic.

        Ao encontrar a fila vazia, LIBERA O POSTO (`_turno = None`). Sem isso
        haveria uma corrida: a thread que morre ainda aparece como viva no
        `is_alive()` por alguns instantes, então um texto que chegasse nesse
        intervalo entraria na fila que ninguém mais iria drenar. Como as duas
        pontas seguram `_trava_turno`, zerar aqui fecha a janela.
        """
        with self._trava_turno:
            if self._fila_texto:
                texto, falar, rapido = self._fila_texto.popleft()
                self._iniciar_turno_texto(texto, falar, rapido)
                return True
            if self._fila_audio:
                # Fala da aula que chegou durante o turno anterior.
                self._iniciar_turno_audio(self._fila_audio.popleft())
                return True
            self._turno = None
            return False

    # -------------------------------------------------------- dispositivos
    def trocar_dispositivo(self, entrada: Optional[int] = None,
                           saida: Optional[int] = None) -> dict:
        """Troca microfone ou alto-falante em tempo de execução."""
        estava_ativo = not self._mudo
        self.mutar()

        if entrada is not None:
            self.cfg.audio.input_device = entrada
            if self.mic:
                self.mic.close()
            self.mic = self._construir("microfone", lambda: MicrophoneStream(self.cfg.audio))
        if saida is not None:
            self.cfg.audio.output_device = saida
            if self.player:
                self.player.close()
            taxa = getattr(self.tts, "sample_rate", 22050)
            self.player = self._construir(
                "saida_audio", lambda: AudioPlayer(taxa, device=saida)
            )

        if estava_ativo:
            self.desmutar()
        return self.saude.para_json()

    # ---------------------------------------------------------- loop principal
    def _run(self) -> None:
        # Espera o áudio que monta em segundo plano. Sem esta espera o laço
        # via mic=None no arranque lento, saía para sempre, e o microfone que
        # chegava dez segundos depois nunca era escutado.
        pronto = getattr(self, "_audio_pronto", None)
        while pronto is not None and self._rodando.is_set() and not pronto.wait(0.5):
            pass
        if not self.mic or not self.detector:
            return  # sem áudio de entrada; o modo TEXTO continua funcionando
        # 23/10, "as palmas não funcionam": depois de cada reinício o
        # microfone ficava em MUDO até alguém carregar no botão — e sem
        # quadros não há palmas nem "Jarvis". Com `exigir_nome` ligado, o
        # microfone aberto só responde ao nome, por isso arrancar a ouvir é
        # seguro. `audio.microfone_ao_arrancar: false` volta ao mudo.
        if getattr(self.cfg.audio, "microfone_ao_arrancar", True):
            try:
                self.desmutar()
                self._emitir({"tipo": "log", "nivel": "info",
                              "texto": "microfone ligado no arranque"})
            except Exception:
                pass
        while self._rodando.is_set():
            frame = self.mic.read(timeout=0.2)
            # Antes do mudo e do VAD: a tecla é lida mesmo sem quadro (mudo),
            # para avisar que o microfone está desligado.
            if self.atalhos is not None and self._passo_atalhos(frame):
                continue
            if frame is None:
                continue
            # O nível de entrada para a verificação do sistema: medido AQUI,
            # no quadro que já chegou, e não abrindo um segundo stream de
            # outra thread (o PortAudio não aguenta — ver adapters/audio.py).
            medidor = getattr(self, "nivel_entrada", None)
            if medidor is not None:
                medidor.medir(frame)
            estado = self._estado
            self._ouvir_palmas(frame, estado)

            if estado == Estado.MUDO:
                continue

            # --- Barge-in: usuário fala por cima da resposta -------------
            if estado in (Estado.FALANDO, Estado.PROCESSANDO):
                if not self.cfg.audio.barge_in:
                    continue
                if not getattr(self, "_turno_interrompivel", True):
                    self._quadros_barge = 0
                    continue      # turno mudo (celular, aula, ditado): voz da sala não o mata
                prob = self.detector._vad(frame)  # leitura direta: não abre turno
                voz = prob >= self.cfg.audio.vad_threshold
                if estado == Estado.FALANDO:
                    voz = self._acima_do_eco(frame) and voz
                else:
                    self._eco_niveis.clear()
                if voz:
                    self._quadros_barge += 1
                    if self._quadros_barge >= self._n_barge:
                        self._quadros_barge = 0
                        self._interromper()
                        self._emitir({"tipo": "interrompido", "origem": "voz"})
                        self.detector.reset()
                        self._definir_estado(Estado.OUVINDO)
                        # Quem fala por cima está a falar COM ele: o resto da
                        # fala é seguimento, mesmo sem o nome.
                        self._abrir_seguimento()
                else:
                    self._quadros_barge = 0
                continue

            # --- Escuta normal -------------------------------------------
            ativacao = getattr(self, "ativacao", None)
            if ativacao is not None and estado == Estado.OUVINDO:
                try:
                    pontuacao = ativacao.processar(frame)
                    if ativacao.disparou(pontuacao):
                        self._ao_ativar(pontuacao)
                except Exception as exc:
                    self.ativacao = None          # avaria: segue sem ela, e diz porquê
                    self._emitir({"tipo": "log", "nivel": "aviso",
                                  "texto": f"palavra de ativação desligada: {exc}"})
            audio = self.detector.process(frame)
            falando = self.detector.falando
            if falando and not self._falando_antes:
                self._fala_desde = time.monotonic()      # a fala começou agora
                self._por_ativacao = False               # houve fala: não expirou
            self._falando_antes = falando
            if falando and estado == Estado.OUVINDO:
                self._emitir({"tipo": "voz_detectada"})
            if audio is not None:
                inicio, self._fala_desde = self._fala_desde, None
                self._despachar_turno(audio, inicio=inicio)
            elif (not falando and self._seguimento_ate
                  and time.monotonic() >= self._seguimento_ate):
                if getattr(self, "_por_ativacao", False):
                    # "Hey JARVIS" e depois nada (teste T5): volta ao repouso.
                    self._emitir({"tipo": "ativacao_expirou"})
                self._por_ativacao = False
                self._fechar_seguimento()                # passou sem ninguém falar

    def _acima_do_eco(self, frame: bytes) -> bool:
        """Este quadro está acima do eco da própria voz do JARVIS?

        28/10: com colunas em vez de auscultadores, o SoloCast ouvia a resposta
        e o VAD tomava-a por fala do Tiago — 320 ms depois, o JARVIS calava-se.
        O eco é o nível típico (percentil 80) do último 1,5 s enquanto fala; só
        uma voz `barge_in_margem_db` acima dele (alguém perto do micro) conta.
        Nos primeiros ~320 ms ainda está a aprender o eco: aí não interrompe.
        Com auscultadores o eco é o silêncio da sala, e qualquer voz passa.
        """
        margem = float(getattr(self.cfg.audio, "barge_in_margem_db", 0.0) or 0.0)
        if margem <= 0:
            return True
        import numpy as np

        amostras = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(amostras * amostras))) if amostras.size else 0.0
        nivel = 20.0 * np.log10(max(rms, 1.0) / 32768.0)
        historico = self._eco_niveis
        acima = (len(historico) >= self._n_eco_min
                 and nivel >= float(np.percentile(list(historico), 80)) + margem)
        historico.append(nivel)
        return acima

    # ------------------------------------------------------------ palmas
    def _ouvir_palmas(self, frame: bytes, estado: Estado) -> None:
        """Passa ao detector de palmas o MESMO quadro que o VAD vai ler.

        Só à escuta e ocioso: falando, a própria voz do JARVIS (ou a resposta
        a vazar pelo alto-falante) teria estalos; ditando ou em aula, uma
        palma não pode abrir programas por cima do que se está a fazer.
        Fora disso o detector é reiniciado — duas palmas separadas por um
        turno inteiro não são uma dupla.
        """
        det = self.palmas
        if det is None:
            return
        turno = self._turno
        ocupado = turno is not None and turno.is_alive()
        # 23/10, "as palmas não funcionam": o VAD fecha o trecho das duas
        # palmas aos 500 ms de silêncio e abre um turno (o Whisper a tentar
        # transcrever o estalo) — e o detector, que só decide aos 700 ms de
        # sossego, era reiniciado mesmo antes de disparar. Esse turno acabado
        # de nascer não conta: o detector continua a ouvir e, se disparar,
        # cancela-o.
        recem_nascido = (ocupado and estado == Estado.PROCESSANDO and
                         time.monotonic() - getattr(self, "_turno_desde", 0.0) < 1.2)
        if (self._mudo or self.em_aula or getattr(self.assistant, "ditando", False)
                or (estado != Estado.OUVINDO and not recem_nascido)
                or (ocupado and not recem_nascido)):
            det.reiniciar()
            return
        try:
            disparou = det.alimentar_pcm16(frame)
        except Exception:
            return          # um quadro estranho não pode derrubar o laço do microfone
        if not disparou:
            return
        self._emitir({"tipo": "log", "nivel": "info",
                      "texto": "palmas: rotina de chegada"})
        # As palmas podem ter aberto um trecho de "fala" no VAD; descartá-lo
        # evita que o Whisper transcreva o estalo e invente uma pergunta.
        if self.detector:
            self.detector.reset()
        if turno is not None and turno.is_alive():
            self._interrompido.set()      # o turno do "estalo" transcrito não responde
        threading.Thread(target=self._chegada_por_palmas, name="palmas-chegada",
                         daemon=True).start()

    def _chegada_por_palmas(self, espera_s: float = 8.0) -> None:
        """Fala a rotina de chegada assim que o posto de turno estiver livre."""
        rotina = RotinaChegada(self.cfg, self.assistant)
        fim = time.monotonic() + espera_s
        while not self.falar_eventos(rotina.eventos()):
            if time.monotonic() > fim or not self._rodando.is_set():
                self._emitir({"tipo": "log", "nivel": "aviso",
                              "texto": "palmas: o assistente estava ocupado; "
                                       "a rotina de chegada não correu"})
                return
            time.sleep(0.25)

    def falar_eventos(self, eventos) -> bool:
        """Turno com eventos JÁ PRONTOS (sem STT nem modelo): a rotina das palmas.

        Passa pelo mesmo `_processar_turno` que a voz e o texto — estados,
        barge-in, painel e a fila a seguir são os mesmos. Devolve False se
        já houver um turno em curso: uma rotina não entra na fila de
        perguntas digitadas nem atropela uma resposta.
        """
        with self._trava_turno:
            if self._turno is not None and self._turno.is_alive():
                return False
            self._interrompido.clear()
            self._definir_estado(Estado.PROCESSANDO)
            self._turno_texto = None
            self._turno = threading.Thread(
                target=self._processar_turno,
                kwargs={"texto": "palmas", "eventos": eventos},
                name="turno-palmas", daemon=True)
            self._turno_desde = time.monotonic()
            self._turno.start()
        return True

    def _despachar_turno(self, audio: bytes, inicio: Optional[float] = None,
                         dirigida: str = "") -> None:
        """Despacha um turno de VOZ.

        `inicio`: quando a fala começou (relógio monótono), para saber se
        começou dentro da janela de seguimento. `dirigida`: "atalho" (tecla
        de falar) ou "seguimento" — a fala é para o JARVIS sem o nome.

        Fala captada durante um turno em curso é DESCARTADA, e isso é
        deliberado: enfileirar áudio ambiente criaria uma fila de respostas a
        coisas que ninguém perguntou, chegando minutos atrasadas. Quem quer
        interromper de verdade fala por cima — é o barge-in que trata disso.
        A diferença para antes é que o descarte agora aparece no log, em vez
        de o microfone parecer morto.
        """
        with self._trava_turno:
            if self._turno is not None and self._turno.is_alive():
                if self.em_aula:
                    # EM AULA, A FALA ENTRA NA FILA. Fora da aula, fala durante
                    # um turno é ruído da sala; numa aula é o professor, que
                    # fala sem parar — e cada trecho descartado era um buraco
                    # na transcrição e, às vezes, um "vamos abrir o X" perdido.
                    # Os turnos de aula são rápidos (sem modelo), a fila anda.
                    if len(self._fila_audio) >= MAX_FILA_AUDIO_AULA:
                        self._fila_audio.popleft()
                        self._emitir({"tipo": "log", "nivel": "aviso",
                                      "texto": "aula: fila de fala cheia; o "
                                               "trecho mais antigo saiu"})
                    self._fila_audio.append(audio)
                    return
                # UMA PERGUNTA NO AR ("Confirma?"): a resposta costuma chegar
                # enquanto ela ainda está a ser lida. 23/10: "cria uma landing
                # page… sim" — o "sim" era deitado fora e nada começava. Só a
                # última fala fica (uma vaga, não uma fila) e entra logo que o
                # turno acabe.
                try:
                    espera = bool(getattr(self.assistant, "espera_resposta", False))
                except Exception:
                    espera = False
                if espera:
                    self._fila_audio.clear()
                    self._fila_audio.append(audio)
                    self._emitir({"tipo": "log", "nivel": "info",
                                  "texto": "resposta guardada para depois da pergunta"})
                    return
                self._emitir({"tipo": "log", "nivel": "aviso",
                              "texto": "fala ignorada: já havia um turno em "
                                       "curso (fale por cima para interromper)"})
                return
            # Só a fala que COMEÇOU dentro da janela: uma que começa um
            # segundo depois de ela fechar já não é seguimento.
            if not dirigida and inicio is not None and self.em_seguimento(inicio) \
                    and not self.em_aula and not getattr(self.assistant, "ditando", False):
                dirigida = "seguimento"
            self._iniciar_turno_audio(audio, dirigida=dirigida)

    def _iniciar_turno_audio(self, audio: bytes, dirigida: str = "") -> None:
        """Dispara o turno de voz. Só chame com `_trava_turno` na mão."""
        self._interrompido.clear()
        self._definir_estado(Estado.PROCESSANDO)
        self._turno_texto = None
        self._turno = threading.Thread(
            target=self._processar_turno, args=(audio,),
            kwargs={"dirigida": dirigida}, name="turno", daemon=True
        )
        self._turno_desde = time.monotonic()
        self._turno.start()

    # ------------------------------------------------ carregar-para-falar
    def _passo_atalhos(self, frame: Optional[bytes]) -> bool:
        """Dá o quadro às teclas de falar. True = o quadro é delas (não vai
        ao VAD, às palmas nem ao barge-in)."""
        # Lido UMA vez: as definições do painel trocam-no a quente (ou põem-no
        # a None), e um segundo `self.atalhos` a meio já podia ser outro.
        atalhos = self.atalhos
        if atalhos is None:
            return False
        try:
            trecho = atalhos.passo(frame, mudo=self._mudo)
        except Exception as exc:
            # Uma falha aqui não pode calar o microfone: desliga só as teclas.
            self.atalhos = None
            self._emitir({"tipo": "log", "nivel": "erro",
                          "texto": f"teclas de falar desligadas: {exc}"})
            return False
        if trecho is None:
            return atalhos.ocupado
        if self.detector:
            self.detector.reset()
        if trecho.modo == "ditado":
            self._despachar_ditado_atalho(trecho.audio)
        else:
            self._despachar_turno(trecho.audio, dirigida="atalho")
        return True

    def _atalho_comecou(self, modo: str) -> bool:
        """A tecla passou do mínimo: começa a ouvir. False recusa.

        Premir a tecla com o JARVIS a falar é querer falar POR CIMA: corta a
        resposta, como o clique no microfone. Um turno mudo (o celular, a
        aula) não é cortado — esse não fala por cima de ninguém."""
        if self._turno_em_curso():
            if self._estado == Estado.FALANDO or getattr(self, "_turno_interrompivel", True):
                self._interromper()
                self._emitir({"tipo": "interrompido", "origem": "atalho"})
            else:
                self._emitir({"tipo": "log", "nivel": "aviso",
                              "texto": "ocupado com um pedido de fora; a tecla "
                                       "de falar fica para daqui a pouco"})
                return False
        if self.detector:
            self.detector.reset()
        self._emitir({"tipo": "estado", "estado": Estado.OUVINDO.value, "atalho": modo})
        self._emitir({"tipo": "voz_detectada", "atalho": modo})
        return True

    def _despachar_ditado_atalho(self, audio: bytes) -> None:
        """O ditado ocupa o posto de turno, como uma pergunta: o Whisper não
        corre em dois turnos ao mesmo tempo e o painel vê PROCESSANDO."""
        with self._trava_turno:
            if self._turno is not None and self._turno.is_alive():
                self._emitir({"tipo": "log", "nivel": "aviso",
                              "texto": "ditado ignorado: o turno anterior ainda "
                                       "não tinha acabado"})
                return
            self._interrompido.clear()
            self._definir_estado(Estado.PROCESSANDO)
            self._turno_texto = None
            self._turno = threading.Thread(target=self._ditar_por_atalho,
                                           args=(audio,), name="turno-ditado",
                                           daemon=True)
            self._turno_desde = time.monotonic()
            self._turno.start()

    def _ditar_por_atalho(self, audio: bytes) -> None:
        from adapters.atalhos import ditar

        # A voz da sala não mata um ditado: ele não fala nada.
        self._turno_interrompivel = False
        try:
            cfg_at = getattr(self.cfg, "atalhos", None)
            llm = getattr(self.assistant, "llm", None)
            gerar = None
            if llm is not None and getattr(cfg_at, "nivel", "") == "polido":
                gerar = lambda msgs: "".join(llm.stream(msgs))   # noqa: E731
            r = ditar(self.stt, audio, getattr(self.assistant, "teclado", None),
                      cfg_at, gerar, pasta_dados=self.cfg.paths.database.parent)
            if r.erro:
                self._emitir({"tipo": "erro", "texto": f"ditado: {r.erro}"})
            elif r.texto:
                self._emitir({"tipo": "ditado", "texto": r.texto,
                              "medicoes": {"stt_ms": r.stt_ms, "chars": float(r.chars)},
                              "dados": {"janela": r.janela, "origem": "atalho",
                                        "ouvido": r.bruto}})
            else:
                self._emitir({"tipo": "descartado", "motivo": "ditado vazio"})
        except Exception as exc:
            self._emitir({"tipo": "erro", "texto": f"ditado: {type(exc).__name__}: {exc}"})
        finally:
            try:
                emendou = self._puxar_da_fila()
            except Exception as exc:
                emendou = False
                self._emitir({"tipo": "erro", "texto": f"fila: {exc}"})
            if not emendou:
                self._voltar_a_ouvir()

    # ------------------------------------------------------------ um turno
    def _processar_turno(self, audio: Optional[bytes] = None,
                         texto: Optional[str] = None, falar: bool = True,
                         rapido: bool = False, eventos=None, dirigida: str = "") -> None:
        """Executa um turno. Recebe ÁUDIO (modo voz) ou TEXTO (modo teclado).

        Os dois caminhos convergem logo após a transcrição, então tudo que vem
        depois — RAG, streaming, citações, barge-in — é idêntico nos dois modos.
        `eventos` (ver `falar_eventos`) substitui o assistente por eventos já
        prontos; `texto` é então só um rótulo e não aparece como pergunta.
        """
        t0 = time.perf_counter()
        # REGRA INEGOCIÁVEL DO MODO AULA: nada de voz. O usuário está gravando
        # e a fala do assistente entraria no áudio da aula. Forçamos aqui, no
        # ponto mais baixo do caminho, em vez de confiar em quem chamou.
        if getattr(self.assistant, "aula", None) is not None and self.assistant.aula.ativa:
            falar = False
        # DITANDO ele também não fala. Se falasse, o microfone captaria a
        # própria voz e ela viraria texto digitado no meio da sua frase.
        if getattr(self.assistant, "ditando", False):
            falar = False
        # SÓ SE INTERROMPE POR VOZ QUEM ESTÁ FALANDO. O barge-in existe para o
        # usuário cortar o assistente falando por cima dele. Um turno que não
        # vai falar nada não tem por cima de quê.
        #
        # Caso real: o microfone ficou aberto numa reunião, e cada pedido do
        # celular ("a tv está ligada?", falar=False) era cancelado 300 ms
        # depois de começar, pela voz de quem falava na sala. O celular
        # esperava a resposta até o tempo esgotar e recebia vazio — o turno
        # tinha sido morto por alguém que nem estava a falar com o JARVIS.
        self._turno_interrompivel = bool(falar)
        # Abre o alto-falante AGORA, em paralelo com o STT e a geração. O
        # player devolve o dispositivo ao sistema quando fica ocioso, e reabrir
        # custa alguns milissegundos — que não podem cair em cima da primeira
        # palavra, a métrica que define a latência percebida.
        if falar and self.player is not None:
            self.player.preparar()
        falou = False
        try:
            if texto is None:
                if self.stt is None:
                    self._emitir({"tipo": "erro", "texto": "STT indisponível"})
                    self._voltar_a_ouvir()
                    return
                texto = self.stt.transcribe(audio or b"")
                stt_ms = (time.perf_counter() - t0) * 1000
                origem = "voz"
            else:
                stt_ms = 0.0
                origem = "texto"

            if not texto or len(texto.strip()) < 2:
                self._emitir({"tipo": "descartado", "motivo": "transcrição vazia"})
                self._voltar_a_ouvir()
                return

            # Na janela de seguimento, um "hum" ou um "ah" sozinhos são a sala,
            # não a conversa a continuar: não ganham o passe sem o nome.
            if dirigida == "seguimento" and not _tem_conteudo(texto):
                dirigida = ""
            if origem == "voz" and eventos is None and not self._passa_pelo_nome(texto, dirigida):
                self._emitir({"tipo": "descartado", "motivo": "sem o nome",
                              "texto": texto})
                self._voltar_a_ouvir()
                return

            if eventos is None:
                self._emitir({
                    "tipo": "transcricao", "texto": texto, "origem": origem,
                    "stt_ms": round(stt_ms, 1),
                    "audio_s": round(len(audio) / 2 / self.cfg.audio.sample_rate, 2) if audio else 0.0,
                })

            if self._interrompido.is_set():
                self._voltar_a_ouvir()
                return

            primeira_fala_ms: Optional[float] = None

            # Modo rápido só vale para ESTE turno. Liga-se aqui e desliga-se
            # no `finally` do turno: se ficasse ligado, a próxima pergunta feita
            # ao microfone do PC herdaria a resposta curta e sem web.
            self.assistant.modo_rapido = bool(rapido)
            # Voz ou texto (WhatsApp, painel): os comandos de terminal só
            # correm por texto (core/ordens_pc.py). Volta a "voz" no finally.
            try:
                self.assistant.origem_turno = origem
            except Exception:
                pass
            # Tecla de falar ou seguimento: é para ele, mesmo sem o nome (o
            # "bom dia" do assistente usa isto). Desliga no `finally`.
            try:
                self.assistant.turno_dirigido = bool(dirigida)
            except Exception:
                pass
            fonte = (eventos if eventos is not None
                     else self.assistant.ask(texto, stop_flag=self._interrompido.is_set))
            for evento in fonte:
                if self._interrompido.is_set():
                    break

                if evento.kind == "sources":
                    self._emitir({"tipo": "fontes", "fontes": evento.sources,
                                  "medicoes": evento.timings})
                elif evento.kind == "token":
                    self._emitir({"tipo": "token", "texto": evento.text})
                elif evento.kind == "sentence" and falar and self.tts:
                    # Sintetiza e enfileira. O player já pode estar tocando a
                    # frase anterior: é exatamente esse encavalamento que faz
                    # a resposta soar contínua.
                    self._emitir({"tipo": "frase_pronta", "texto": evento.text})
                    pcm = self.tts.synthesize(evento.text)
                    if self._interrompido.is_set():
                        break
                    if not falou:
                        falou = True
                        primeira_fala_ms = (time.perf_counter() - t0) * 1000
                        self._definir_estado(Estado.FALANDO)
                    if self.player:
                        self.player.play(pcm)
                    self._emitir({"tipo": "frase", "texto": evento.text})
                elif evento.kind == "done":
                    medicoes = dict(evento.timings)
                    medicoes["stt_ms"] = round(stt_ms, 1)
                    if primeira_fala_ms is not None:
                        medicoes["primeira_fala_ms"] = round(primeira_fala_ms, 1)
                    self._emitir({"tipo": "resposta", "texto": evento.text,
                                  "medicoes": medicoes})
                    self._registrar_medidas_do_modelo(time.perf_counter() - t0)
                elif evento.kind == "aula_sugestoes":
                    self._emitir({"tipo": "aula_sugestoes",
                                  "sugestoes": evento.sources})
                elif evento.kind == "aula":
                    self._emitir({"tipo": "aula", "texto": evento.text,
                                  "estado": (evento.sources or [{}])[0]})
                elif evento.kind in ("resumo", "pesquisa"):
                    self._emitir({"tipo": evento.kind, "texto": evento.text,
                                  "medicoes": evento.timings,
                                  "dados": (evento.sources or [{}])[0]})
                elif evento.kind == "agenda":
                    self._emitir({"tipo": "agenda", "texto": evento.text,
                                  "medicoes": evento.timings,
                                  "dados": (evento.sources or [{}])[0]})
                elif evento.kind == "ditado":
                    self._emitir({"tipo": "ditado", "texto": evento.text,
                                  "medicoes": evento.timings,
                                  "dados": (evento.sources or [{}])[0]})
                elif evento.kind == "memoria":
                    self._emitir({"tipo": "memoria", "texto": evento.text,
                                  "fatos": evento.sources})
                elif evento.kind == "perfil":
                    self._emitir({"tipo": "perfil", "texto": evento.text,
                                  "dados": (evento.sources or [{}])[0]})
                elif evento.kind == "seguranca":
                    self._emitir({"tipo": "seguranca", "texto": evento.text,
                                  "dados": (evento.sources or [{}])[0]})
                elif evento.kind == "mensagem":
                    # Para o painel e o registo: cada passo de uma mensagem
                    # por voz fica visível, inclusive a versão corrigida.
                    self._emitir({"tipo": "log", "nivel": "info",
                                  "texto": f"mensagem: {evento.text}"})
                elif evento.kind in ("dispositivo", "dispositivo_ok"):
                    self._emitir({"tipo": evento.kind, "texto": evento.text,
                                  "medicoes": evento.timings,
                                  "dados": (evento.sources or [{}])[0]})
                elif evento.kind == "acao":
                    self._emitir({"tipo": "acao", "ferramenta": evento.text,
                                  "argumentos": (evento.sources or [{}])[0]})
                elif evento.kind == "acao_ok":
                    self._emitir({"tipo": "acao_ok", "texto": evento.text,
                                  "medicoes": evento.timings})
                elif evento.kind == "log":
                    self._emitir({"tipo": "log", "nivel": "info", "texto": evento.text})
                elif evento.kind == "error":
                    self._emitir({"tipo": "erro", "texto": evento.text})

            # Espera o áudio terminar, mas sai na hora se for interrompido.
            if self.player:
                self.player.aguardar_fim(timeout=120.0, cancelar=self._interrompido.is_set)

        except Exception as exc:
            self._emitir({"tipo": "erro", "texto": f"{type(exc).__name__}: {exc}"})
        finally:
            # Desliga ANTES de puxar a fila: o próximo turno liga de novo se
            # também for rápido, mas nunca herda o estado deste.
            self.assistant.modo_rapido = False
            try:
                self.assistant.turno_dirigido = False
                self.assistant.origem_turno = "voz"
            except Exception:
                pass
            # A fila primeiro. Se ela emendar outro turno, quem manda no
            # estado é o turno novo — voltar a ouvir aqui atropelaria o
            # PROCESSANDO que ele acabou de definir e reabriria o microfone
            # no meio dele. O último da fila é que devolve a escuta.
            try:
                emendou = self._puxar_da_fila()
            except Exception as exc:
                emendou = False
                self._emitir({"tipo": "erro", "texto": f"fila: {exc}"})
            if not emendou:
                self._voltar_a_ouvir()
                # Acabou de FALAR e voltou a ouvir: abre a janela de
                # seguimento. Um turno calado (celular, aula, ditado) não a
                # abre — ninguém ouviu resposta nenhuma a que dar seguimento.
                if falou and self._estado == Estado.OUVINDO:
                    self._abrir_seguimento()

    def _voltar_a_ouvir(self) -> None:
        # Pela VONTADE do usuário, não pelo estado — ver `_mudo` no __init__.
        if self._mudo:
            self._definir_estado(Estado.MUDO)
            return
        # Reabrir descarta o áudio que entrou enquanto o assistente falava,
        # senão a própria resposta (vazando pelo alto-falante) viraria a
        # próxima pergunta. Com fones isso não acontece, mas não custa proteger.
        self._abrir_escuta()
