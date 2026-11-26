"""Carregamento e validação do config.yaml.

Este é o ÚNICO módulo que sabe ler o arquivo de configuração. Todo o resto
recebe um objeto `Config` já validado — assim um erro de digitação no YAML
falha na inicialização, com mensagem clara, e não no meio de uma indexação
de 40 minutos.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Union

import yaml
from pydantic import BaseModel, Field, field_validator

# Raiz do projeto = pasta que contém este pacote.
ROOT = Path(__file__).resolve().parent.parent


class PathsCfg(BaseModel):
    documents: Path
    vectordb: Path
    models: Path
    database: Path


class LLMCfg(BaseModel):
    provider: str = "ollama"
    host: str = "http://127.0.0.1:11434"
    model: str
    num_ctx: int = 8192
    temperature: float = 0.3
    think: bool = False
    keep_alive: int = -1
    # Modelo usado quando o principal não está baixado nesta máquina. Ficar
    # mudo porque alguém esqueceu de rodar `ollama pull` é a pior resposta
    # possível para um assistente de voz.
    modelo_reserva: str = ""
    # Modelos de raciocínio (DeepSeek-R1 e afins) escrevem o pensamento em
    # <think>...</think>. Ligado, o raciocínio vai para o painel; desligado,
    # é descartado antes de virar áudio.
    debug_pensamento: bool = False
    # Prazo de LEITURA do Ollama, em segundos: o maior silêncio tolerado entre
    # dois pedaços da resposta (no streaming, entre dois tokens). Sem prazo, um
    # Ollama encravado pendurava o turno para sempre, e a fila de pedidos
    # enchia atrás dele. Folgado de propósito: carregar o modelo do zero já
    # levou 67 s nesta máquina, e isso não é travamento.
    timeout_s: float = 90.0


class EmbeddingsCfg(BaseModel):
    model: str
    dim: int
    device: str = "cpu"
    batch_size: int = 32
    # O e5 exige estes prefixos e o fastembed NÃO os injeta sozinho —
    # verificado na prática. Sem eles a qualidade de recuperação despenca.
    query_prefix: str = "query: "
    passage_prefix: str = "passage: "


class RerankerCfg(BaseModel):
    model: str
    device: str = "cpu"
    enabled: bool = True


class RetrievalCfg(BaseModel):
    # False = sem pesquisa nos documentos: não carrega o e5 nem o reranker
    # (~3 GB de RAM). Para a VPS, onde não há documentos e a memória é
    # partilhada com outros serviços. JARVIS_DOCUMENTOS=0.
    habilitado: bool = True
    chunk_tokens: int = 400
    chunk_overlap_ratio: float = 0.15
    top_k_vector: int = 20
    top_k_fts: int = 20
    top_n_rerank: int = 3
    # Limiar aplicado ao score do RERANKER, não à similaridade de cosseno.
    min_rerank_score: float = -0.5
    # True  = sem contexto relevante, o JARVIS conversa normalmente usando
    #         conhecimento próprio (com prompt que o proíbe de atribuir a
    #         resposta aos documentos do usuário).
    # False = modo estrito: recusa fixa, sem sequer chamar o LLM.
    responder_sem_contexto: bool = True

    @property
    def chunk_overlap_tokens(self) -> int:
        return int(self.chunk_tokens * self.chunk_overlap_ratio)


class AudioCfg(BaseModel):
    # False = modo servidor (VPS): sem microfone, alto-falante, Whisper e voz.
    # O celular e o painel continuam a funcionar por texto. JARVIS_AUDIO=0.
    habilitado: bool = True
    sample_rate: int = 16000
    # Índices de dispositivo do sounddevice. None = padrão do sistema.
    # O painel permite trocar em tempo de execução.
    # Aceita índice (int), NOME parcial do dispositivo (str) ou vazio/None
    # para o padrão do sistema. O nome é o mais robusto: os índices mudam
    # entre reinicializações e o padrão do Windows muda sozinho.
    input_device: Union[int, str, None] = None
    output_device: Union[int, str, None] = None

    @field_validator("input_device", "output_device", mode="before")
    @classmethod
    def _vazio_vira_padrao(cls, v):
        """String vazia significa "padrão do sistema", não "nome vazio".

        Sem isto, o sounddevice trata "" como um NOME a casar e falha com
        "Multiple output devices found for ''" — porque a string vazia casa
        com todos os dispositivos de uma vez.
        """
        if isinstance(v, str) and not v.strip():
            return None
        return v
    # STT
    stt_model: str = "medium"      # usado na GPU
    stt_model_cpu: str = "small"   # fallback: medium na CPU levaria ~4 s
    stt_device: str = "auto"        # auto | cuda | cpu (auto cai para cpu se falhar)
    stt_compute_type: str = "int8"  # usado apenas na CPU; na GPU é float16
    stt_cpu_threads: int = 8
    stt_language: str = "pt"
    stt_beam_size: int = 1
    stt_no_speech_threshold: float = 0.6   # acima disto, o próprio modelo diz que não há fala
    stt_min_logprob: float = -1.0          # confiança mínima do segmento
    # Dica para o Whisper (initial_prompt). Sem ela, "Jarvis, transcrever"
    # saía "A visita é a inscrever" e "Jarvis, modo aula" "Te aviso modo
    # aula" — medido a 01/10 com o medium: 0 de 5 ordens com o nome certo;
    # com ela, 5 de 5, e as frases sem o nome não mudaram. Vazio desliga.
    stt_dica: str = "Jarvis, transcrever. Jarvis, parar transcrição."
    # TTS
    # "piper"    -> voz local em ONNX, ~100 ms por frase (o padrão do projeto)
    # "voicebox" -> a API do Voicebox (voicebox.sh): a voz que você criar lá.
    #               Se o Voicebox não estiver aberto, cai para o Piper sozinho.
    tts_engine: str = "piper"
    tts_voice: str = "pt_BR-faber-medium"
    tts_length_scale: float = 1.0
    voicebox_url: str = "http://127.0.0.1:17493"
    voicebox_profile: str = ""        # nome ou id do perfil; vazio = o primeiro
    voicebox_language: str = "pt"
    voicebox_engine: str = ""         # vazio = o motor padrão do perfil
    voicebox_timeout_s: float = 30.0
    # VAD / turnos
    vad_threshold: float = 0.5
    vad_speech_ms: int = 160
    vad_silence_ms: int = 500
    vad_preroll_ms: int = 320
    max_utterance_s: int = 30
    min_utterance_ms: int = 350
    # Barge-in
    barge_in: bool = True
    barge_in_speech_ms: int = 320
    # Enquanto fala, só uma voz este tanto ACIMA do eco dele o interrompe
    # (28/10: com as colunas do monitor ao pé do SoloCast, o JARVIS ouvia-se
    # a si próprio e calava-se a meio de cada resposta). 0 = sem esta guarda.
    barge_in_margem_db: float = 8.0
    # Janela de seguimento (interfaces/voice_loop.py): durante estes segundos
    # depois de o JARVIS acabar de falar, a fala seguinte é para ele, sem
    # dizer "Jarvis". 0 desliga.
    janela_seguimento_s: float = 8.0
    # Microfone aberto só responde ao que for dito com o nome ("Jarvis, …"),
    # salvo a tecla de falar, a janela de seguimento, a aula e o ditado.
    # Desligado = responde a tudo o que ouve (o de sempre).
    exigir_nome: bool = False
    # Microfone a ouvir logo no arranque (senão fica em MUDO até ao botão).
    microfone_ao_arrancar: bool = True

    @property
    def frame_samples(self) -> int:
        """O Silero VAD exige exatamente 512 amostras por quadro a 16 kHz (32 ms)."""
        return 512

    def ms_to_frames(self, ms: int) -> int:
        frame_ms = self.frame_samples * 1000 / self.sample_rate
        return max(1, round(ms / frame_ms))


class WebCfg(BaseModel):
    habilitada: bool = True
    resultados: int = 5
    regiao: str = "br-pt"
    timeout_s: float = 12.0
    max_chars_contexto: int = 1400
    # Abre a página de resultados no navegador além de responder falando.
    abrir_no_navegador: bool = True
    url_busca: str = "https://www.google.com/search?q={consulta}"


class AppsCfg(BaseModel):
    habilitada: bool = True
    permitidos: Dict[str, str] = Field(default_factory=dict)


class JanelasCfg(BaseModel):
    habilitada: bool = True
    limite: int = 6          # janelas por arranjo; mais que isso vira confete
    layout_padrao: str = "auto"


class ComandoCfg(BaseModel):
    """Um comando NOMEADO, escrito por você no config.

    `comando` é uma LISTA de argumentos, nunca uma string de shell. Não é
    preciosismo: com string o shell interpreta &, |, > e variáveis, e um
    nome de arquivo com "&" no meio já vira dois comandos. Lista = exatamente
    o que está escrito, e nada mais.
    """
    nome: str
    descricao: str = ""
    comando: List[str] = Field(default_factory=list)
    diretorio: str = ""
    timeout_s: float = 60.0


class ComandosCfg(BaseModel):
    """Catálogo fechado de comandos. Nada fora desta lista roda.

    Exige nível de EDIÇÃO ("Jarvis, liberar edição"), porque rodar comando
    é a fronteira entre ler o computador e agir sobre ele.
    """
    habilitados: bool = True
    lista: List[ComandoCfg] = Field(default_factory=list)


class CatalogoCfg(BaseModel):
    descobrir_no_boot: bool = True
    confirmar_por_padrao: bool = True


class AulaCfg(BaseModel):
    """Modo Aula. O padrão é FILA (Opção B): você aprova cada sugestão."""
    automatico: bool = False
    cooldown_min: int = 30
    max_sugestoes: int = 20


class MensagensCfg(BaseModel):
    """Mensagens por voz pelo WhatsApp do PC. Ver core/mensagens.py."""
    habilitadas: bool = True
    # Para números ditos sem indicativo ("912 345 678"). 351 = Portugal.
    codigo_pais: str = "351"
    # Lê a mensagem corrigida e espera "sim" antes de enviar. Desligar é
    # aceitar que um erro do reconhecimento de voz vá direto para alguém.
    confirmar: bool = True


class AgenteCodigoCfg(BaseModel):
    """Agente de código: o Claude Code CLI a construir projetos e a corrigir
    ficheiros em segundo plano. Ver core/agente_codigo.py."""
    habilitado: bool = True
    executavel: str = ""             # vazio = procura o claude.exe instalado
    modelo: str = ""                 # vazio = o modelo padrão da conta
    prazo_min: float = 20.0          # depois disto o agente é parado
    max_turnos: int = 60             # projeto novo
    max_turnos_correcao: int = 25    # corrigir um ficheiro
    nome_dono: str = ""              # "A começar a tua landing page, Tiago."


class SegurancaCfg(BaseModel):
    """Modo PC Seguro. O padrão é somente leitura, e a elevação expira."""
    nivel_inicial: str = "leitura"
    duracao_elevacao_min: int = 15
    janela_confirmacao_s: int = 60


class ArquivosCfg(BaseModel):
    """Busca de arquivos. As raízes são a fronteira de privacidade."""
    habilitada: bool = True
    raizes: List[str] = Field(default_factory=list)   # vazio = pastas do perfil
    limite: int = 8


class TelaCfg(BaseModel):
    habilitada: bool = True
    timeout_s: float = 45.0
    max_chars_contexto: int = 1200


class FerramentasCfg(BaseModel):
    habilitadas: bool = True
    # "auto" descobre o navegador instalado (Chrome primeiro). Aceita também
    # um nome ("chrome", "firefox") ou o caminho completo do executável.
    navegador: str = "auto"
    janelas: JanelasCfg = Field(default_factory=JanelasCfg)
    arquivos: ArquivosCfg = Field(default_factory=ArquivosCfg)
    tela: TelaCfg = Field(default_factory=TelaCfg)
    catalogo: CatalogoCfg = Field(default_factory=CatalogoCfg)
    web: WebCfg = Field(default_factory=WebCfg)
    apps: AppsCfg = Field(default_factory=AppsCfg)
    comandos: ComandosCfg = Field(default_factory=ComandosCfg)
    sites: Dict[str, str] = Field(default_factory=dict)


class FeedCfg(BaseModel):
    nome: str
    url: str


class ResumoCfg(BaseModel):
    """Resumo do dia. Nenhuma fonte exige conta: Open-Meteo, RSS, arquivo local."""
    secoes: List[str] = Field(default_factory=lambda: ["data", "tempo", "agenda", "jarvis", "noticias"])
    cidade: str = ""                 # para o tempo; vazio = seção pulada
    latitude: float = 0.0            # opcional: evita a geocodificação
    longitude: float = 0.0
    agenda: str = ""                 # caminho de um .ics ou .txt; vazio = pulada
    feeds: List[FeedCfg] = Field(default_factory=list)
    manchetes_por_feed: int = 2


class RotinaChegadaCfg(BaseModel):
    """O que as duas palmas fazem (ver core/palmas.py, RotinaChegada)."""
    perfil: str = "trabalho"         # perfil a ativar; vazio = não troca
    apps: List[str] = Field(default_factory=list)   # vazio = as apps do perfil
    resumo: bool = True              # hora + tempo + lembretes de hoje
    nome: str = ""                   # vazio = memória, depois JARVIS_NOME


class PalmasCfg(BaseModel):
    """Duas palmas rápidas = chegada. Ligado por padrão, mas conservador:
    disparar sem querer abre programas no meio de uma chamada."""
    habilitado: bool = True
    # 0 = quase surdo, 1 = ouve palmas fracas. Mexe só na FORÇA exigida; o
    # ritmo (duas, 150-700 ms, sozinhas) é fixo — é ele que trava a fala.
    sensibilidade: float = 0.5
    bloqueio_s: float = 30.0         # depois de disparar, ignora palmas
    rotina: RotinaChegadaCfg = Field(default_factory=RotinaChegadaCfg)


class AtalhosCfg(BaseModel):
    """Carregar-para-falar (adapters/atalhos.py) e o ditado polido
    (core/ditado_polido.py). Nomes de teclas: ver adapters.atalhos.TECLAS;
    vazio desliga aquele modo."""
    habilitados: bool = True
    comando: str = "ctrl_direito"
    ditado: str = "alt_direito"
    minimo_ms: int = 250             # toque mais curto que isto não faz nada
    max_s: float = 120.0             # tecla esquecida premida não grava para sempre
    som: bool = True                 # bipe curto ao começar a ouvir
    # exato = como o Whisper deu; limpo = as regras; polido = regras + modelo
    # local vigiado (recua para o limpo se falhar, demorar ou mexer em dados).
    nivel: str = "limpo"
    prazo_modelo_s: float = 4.0
    dicionario: Dict[str, str] = Field(default_factory=dict)   # ouvido -> escrito
    snippets: Dict[str, str] = Field(default_factory=dict)     # nome -> texto
    estilos: Optional[Dict[str, List[str]]] = None             # None = os de fábrica


class WakeWordCfg(BaseModel):
    """"Hey JARVIS" (adapters/ativacao.py, openWakeWord)."""
    habilitado: bool = True
    modelo: str = "hey_jarvis"       # nome do modelo pré-treinado do openWakeWord
    limiar: float = 0.5              # pontuação a partir da qual dispara
    espera_s: float = 2.0            # depois de disparar, ignora novos disparos
    silencio_s: float = 6.0          # sem fala depois da ativação: volta ao repouso
    preroll_ms: int = 320            # áudio guardado antes do início da fala


class AtivacaoCfg(BaseModel):
    wake_word: WakeWordCfg = Field(default_factory=WakeWordCfg)


class RoteamentoCfg(BaseModel):
    """Camada 1 do router (core/router/classificador.py)."""
    classificador_modelo: str = "qwen3:1.7b"   # "" = só regras
    limiar: float = 0.8
    prazo_s: float = 4.0


class PilulaCfg(BaseModel):
    """A pílula no topo do ecrã do PC (interfaces/pilula.py): dois olhos que
    mostram o que o JARVIS ouviu e está a fazer. Processo à parte, lançado
    pelo servidor; sem áudio (VPS) não nasce."""
    habilitada: bool = True
    cor_pilula: str = "#000000"
    cor_olhos: str = "#FFFFFF"
    posicao: str = "topo"           # topo | topo_esquerda | topo_direita | baixo
    opacidade: float = 0.96         # 0.3 a 1.0
    # Em repouso, um clique de passagem atravessa a pílula (é por cima da
    # barra de título das janelas maximizadas); pousar o rato meio segundo
    # torna-a clicável. False = sempre clicável.
    atravessar_cliques: bool = True
    # Jogo, vídeo ou apresentação em ecrã inteiro no monitor dela: esconde-se
    # e volta quando acaba (um lembrete que toca aparece na mesma).
    esconder_em_ecra_inteiro: bool = True
    # "A tocar agora": espreita com a música nova de qualquer leitor (sessão
    # multimédia do Windows; recuo: o título do Spotify), os olhos balançam
    # enquanto toca e, com o rato pousado, aparecem ⏮ ⏯ ⏭.
    musica: bool = True
    # Enfeite desenhado à volta dos olhos: "" | oculos | oculos_sol |
    # auscultadores | laco
    acessorio: str = ""
    # Com música a tocar (qualquer leitor): o enfeite que a pílula põe sozinha.
    acessorio_musica: str = "auscultadores"
    # Gorro em dezembro, abóbora no Halloween, confettis na passagem de ano e
    # no aniversário (se `aniversario` tiver "MM-DD"). False desliga tudo.
    visuais_da_epoca: bool = True
    aniversario: str = ""
    # Enfeite fixo, por cima do calendário: "" (segue o calendário) | gorro |
    # abobora | confettis. O Tiago quis o gorro de Natal já em novembro.
    enfeite: str = ""
    # Reafirma o "sempre por cima" a cada meio segundo: um vídeo ou jogo que
    # se põe também por cima (topmost) depois dela tapava-a até ela reabrir.
    sempre_na_frente: bool = True

    @field_validator("aniversario")
    @classmethod
    def _aniversario(cls, v: str) -> str:
        import re

        v = str(v or "").strip()
        m = re.match(r"^(\d{2})-(\d{2})$", v)
        if v and not (m and 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31):
            raise ValueError(f"pilula.aniversario tem de ser \"MM-DD\" (recebi {v!r})")
        return v

    @field_validator("enfeite")
    @classmethod
    def _enfeite(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v not in ("", "gorro", "abobora", "confettis"):
            raise ValueError("pilula.enfeite: vazio, gorro, abobora ou confettis "
                             f"(recebi {v!r})")
        return v

    @field_validator("acessorio", "acessorio_musica")
    @classmethod
    def _acessorio(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v not in ("", "oculos", "oculos_sol", "auscultadores", "laco"):
            raise ValueError("pilula.acessorio: vazio, oculos, oculos_sol, "
                             f"auscultadores ou laco (recebi {v!r})")
        return v

    @field_validator("cor_pilula", "cor_olhos")
    @classmethod
    def _cor_hex(cls, v: str) -> str:
        import re

        if not re.match(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$", str(v or "")):
            raise ValueError(f"cor da pílula tem de ser #RRGGBB, recebi {v!r}")
        return v

    @field_validator("posicao")
    @classmethod
    def _posicao(cls, v: str) -> str:
        if v not in ("topo", "topo_esquerda", "topo_direita", "baixo"):
            raise ValueError("pilula.posicao: topo, topo_esquerda, "
                             f"topo_direita ou baixo (recebi {v!r})")
        return v

    @field_validator("opacidade")
    @classmethod
    def _opacidade(cls, v: float) -> float:
        # Abaixo de 0.3 a pílula some e parece que o JARVIS morreu.
        return max(0.3, min(1.0, float(v)))


class MemoryCfg(BaseModel):
    max_turns: int = 6


class HistoricoCfg(BaseModel):
    """Histórico de conversa (core/historico.py): quanto tempo se guarda e o
    resumo de cada sessão. Os FATOS da memória permanente não entram aqui."""
    retencao_dias: int = 0          # 0 = para sempre
    resumos: bool = True            # resumo curto de cada sessão terminada
    resumo_apos_min: float = 30.0   # sem falar há isto = a sessão acabou
    resumo_com_modelo: bool = True  # False = só "N turnos sobre: tópicos"
    prazo_resumo_s: float = 45.0    # o modelo local, vigiado; depois, o recuo

    @field_validator("retencao_dias")
    @classmethod
    def _retencao(cls, v: int) -> int:
        if int(v) < 0:
            raise ValueError("historico.retencao_dias: 0 (para sempre) ou mais")
        return int(v)

    @field_validator("resumo_apos_min")
    @classmethod
    def _apos(cls, v: float) -> float:
        # Menos de 5 min partia uma conversa com uma pausa para café em duas.
        return max(5.0, min(24 * 60.0, float(v)))


class Config(BaseModel):
    paths: PathsCfg
    llm: LLMCfg
    embeddings: EmbeddingsCfg
    reranker: RerankerCfg
    retrieval: RetrievalCfg
    audio: AudioCfg = Field(default_factory=AudioCfg)
    ferramentas: FerramentasCfg = Field(default_factory=FerramentasCfg)
    seguranca: SegurancaCfg = Field(default_factory=SegurancaCfg)
    aula: AulaCfg = Field(default_factory=AulaCfg)
    mensagens: MensagensCfg = Field(default_factory=MensagensCfg)
    agente_codigo: AgenteCodigoCfg = Field(default_factory=AgenteCodigoCfg)
    memory: MemoryCfg = Field(default_factory=MemoryCfg)
    resumo: ResumoCfg = Field(default_factory=ResumoCfg)
    palmas: PalmasCfg = Field(default_factory=PalmasCfg)
    atalhos: AtalhosCfg = Field(default_factory=AtalhosCfg)
    pilula: PilulaCfg = Field(default_factory=PilulaCfg)
    historico: HistoricoCfg = Field(default_factory=HistoricoCfg)
    ativacao: AtivacaoCfg = Field(default_factory=AtivacaoCfg)
    roteamento: RoteamentoCfg = Field(default_factory=RoteamentoCfg)
    # Quais variáveis de ambiente sobrepuseram o YAML nesta execução. Serve
    # para o painel dizer de onde veio o modelo que está rodando.
    env_aplicado: List[str] = Field(default_factory=list)
    # O que veio das DEFINIÇÕES do painel (data/definicoes.yaml, ver
    # core/definicoes.py) e o ficheiro de onde o config foi lido: o painel
    # grava ao lado dele, e diz o que está a sobrepor o config.yaml.
    definicoes_aplicadas: List[str] = Field(default_factory=list)
    arquivo: str = ""

    def resolved(self) -> "Config":
        """Converte caminhos relativos do YAML em absolutos a partir da raiz."""
        p = self.paths
        self.paths = PathsCfg(
            documents=(ROOT / p.documents).resolve(),
            vectordb=(ROOT / p.vectordb).resolve(),
            models=(ROOT / p.models).resolve(),
            database=(ROOT / p.database).resolve(),
        )
        return self


def carregar_env(caminho: Path | None = None) -> dict:
    """Lê um .env simples para dentro de os.environ. Sem dependência nova.

    Só preenche o que AINDA NÃO está no ambiente — é a regra de todo dotenv, e
    é o que permite `set OLLAMA_MODEL=... && python jarvis.py` sobrepor o
    arquivo numa execução avulsa sem editar nada.

    Formato aceito: `CHAVE=valor`, `#` comenta a linha, aspas ao redor do valor
    são removidas. Não interpreta `export`, expansão de variáveis nem
    continuação de linha: um .env que precise disso é um script disfarçado.
    """
    caminho = caminho or (ROOT / ".env")
    lidas: dict = {}
    if not caminho.is_file():
        return lidas
    try:
        for linha in caminho.read_text(encoding="utf-8").splitlines():
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            chave, _, valor = linha.partition("=")
            chave = chave.strip()
            valor = valor.strip().strip('"').strip("'")
            if chave:
                lidas[chave] = valor
                os.environ.setdefault(chave, valor)
    except Exception:
        pass   # um .env quebrado não pode impedir o assistente de subir
    return lidas


# Variáveis de ambiente que sobrepõem o config.yaml.
#
# O config.yaml continua sendo a fonte de verdade: o ambiente existe para
# TROCAR sem editar arquivo — apontar para outro host de Ollama, testar outro
# modelo. Duas fontes de verdade com o mesmo peso seriam uma armadilha ("por
# que meu config.yaml está sendo ignorado?"); com precedência declarada, não é.
SOBREPOSICOES_ENV = {
    "OLLAMA_BASE_URL": ("llm", "host"),
    "OLLAMA_MODEL": ("llm", "model"),
    "OLLAMA_KEEP_ALIVE": ("llm", "keep_alive"),
    "JARVIS_DEBUG_PENSAMENTO": ("llm", "debug_pensamento"),
    # Para o contentor da VPS (ver Dockerfile): sem áudio, e mensagens só se
    # houver WhatsApp do PC por perto — num servidor Linux não há.
    "JARVIS_AUDIO": ("audio", "habilitado"),
    # Contexto menor = menos RAM no Ollama (a KV cache cresce com ele). Na VPS
    # de 8 GB partilhada com o n8n, 4096 poupa ~0,4 GB.
    "JARVIS_NUM_CTX": ("llm", "num_ctx"),
    "JARVIS_DOCUMENTOS": ("retrieval", "habilitado"),
    # Sem a chamada de "decidir ferramenta": na VPS as ferramentas (abrir
    # programas, ecrã, arquivos) são do PC, e a lista delas custava ~775
    # tokens por pergunta — medido: "oi" levava 7,7 s no CPU da VPS.
    "JARVIS_FERRAMENTAS": ("ferramentas", "habilitadas"),
    "JARVIS_MENSAGENS": ("mensagens", "habilitadas"),
}


def aplicar_env(data: dict) -> List[str]:
    """Sobrepõe o dicionário do YAML com o que veio do ambiente."""
    aplicadas: List[str] = []
    for var, (secao, campo) in SOBREPOSICOES_ENV.items():
        bruto = os.environ.get(var)
        if bruto is None or not bruto.strip():
            continue
        valor: object = bruto.strip()
        # O YAML tipa; o ambiente é sempre texto. Converte pelo tipo declarado
        # no modelo, senão `keep_alive=-1` viraria a string "-1" e o pydantic
        # reclamaria — ou pior, aceitaria.
        modelo = {"llm": LLMCfg, "audio": AudioCfg, "mensagens": MensagensCfg,
                  "retrieval": RetrievalCfg,
                  "ferramentas": FerramentasCfg}.get(secao)
        campo_modelo = modelo.model_fields.get(campo) if modelo else None
        anotacao = getattr(campo_modelo, "annotation", None)
        if anotacao is bool:
            valor = str(valor).strip().lower() in ("1", "true", "sim", "yes", "on")
        elif anotacao is int:
            try:
                valor = int(str(valor))
            except ValueError:
                continue
        data.setdefault(secao, {})[campo] = valor
        aplicadas.append(f"{var} -> {secao}.{campo}")
    return aplicadas


def sem_localhost(url: str) -> str:
    """`localhost` → `127.0.0.1` num URL.

    Medido a 27/10 no PC: ligar a "localhost" custava 2036 ms e a
    "127.0.0.1" 4 ms. O Windows tenta primeiro o IPv6 (::1), onde o Ollama
    não escuta, e só depois de desistir usa o IPv4. O cliente HTTP fecha as
    ligações paradas ao fim de 5 s, por isso cada pergunta depois de uma
    pausa pagava esses 2 s (o .env tinha OLLAMA_BASE_URL=http://localhost).
    """
    # Só http: em https o certificado é emitido para "localhost", não para o IP.
    return re.sub(r"^(http://)localhost(?=[:/]|$)", r"\g<1>127.0.0.1", url.strip(),
                  flags=re.IGNORECASE)


def load_config(path: Path | str | None = None) -> Config:
    path = Path(path) if path else ROOT / "config.yaml"
    # Instalação nova (cópia pública): sem config.yaml pessoal, vale o exemplo
    # que vem no repositório. O instalador cria o config.yaml a partir dele.
    if not path.exists() and path.name == "config.yaml" and (path.parent / "config.exemplo.yaml").exists():
        path = path.parent / "config.exemplo.yaml"
    # encoding explícito: no Windows o padrão é cp1252 e quebraria acentos.
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    # ORDEM: .env preenche o ambiente, o ambiente sobrepõe o YAML, e só então
    # o modelo valida. Sobrepor DEPOIS de construir faria o pydantic validar
    # uma configuração que não é a que vai rodar.
    # As definições do painel (data/definicoes.yaml) entram por cima do YAML
    # e por baixo do ambiente: o ambiente continua a ser o "só desta vez".
    from core.definicoes import aplicar_sobreposicao, caminho_sobreposicao

    definicoes = aplicar_sobreposicao(data, caminho_sobreposicao(path))
    carregar_env()
    aplicadas = aplicar_env(data)
    llm = data.get("llm") or {}
    if isinstance(llm.get("host"), str):
        llm["host"] = sem_localhost(llm["host"])
    cfg = Config(**data)
    cfg.env_aplicado = aplicadas
    cfg.definicoes_aplicadas = definicoes
    cfg.arquivo = str(Path(path).resolve())
    return cfg.resolved()
