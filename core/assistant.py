"""Orquestrador do assistente: a única classe que conhece o fluxo inteiro.

Recebe uma pergunta em texto e emite EVENTOS em streaming. Não sabe nada sobre
microfone, alto-falante ou interface — quem consome os eventos decide se vira
áudio, HTML ou linha de comando. É essa fronteira que permite usar o mesmo
núcleo na CLI, na web e no loop de voz.

O contrato de eventos:
    sources  -> trechos recuperados (a UI já pode mostrar as citações)
    token    -> pedaço de texto cru (para a transcrição aparecer em tempo real)
    sentence -> frase COMPLETA (é isto que vai para o TTS)
    done     -> resposta final + medições
    error    -> falha recuperável
"""
from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

from adapters.embeddings import EmbeddingModel
from adapters.llm import criar_llm
from adapters.reranker import Reranker
from adapters.vectorstore import VectorStore
from core.config import Config
from core.generator import (PROMPT_DECISAO, SentenceStreamer, build_messages,
                            build_messages_tela, build_messages_web,
                            build_search_query, limpar_para_fala,
                            remover_vocativo)
from core.memory import ConversationMemory
from core.retriever import RetrievalResult, Retriever
from core.aula import ModoAula
from core.cooldown import CooldownManager
from core.ditado_polido import escrever, polir_conforme
from core.seguranca import Nivel, SecurityManager
from core.memoria_permanente import MemoriaPermanente
from core.mensagens import Mensageiro
from core.mensagens import detectar as detectar_mensagem
from core.para_o_telemovel import ParaOTelemovel
from core.para_o_telemovel import detectar as detectar_telemovel
from core.agente_codigo import PREFIXO_AVISO as PREFIXO_AVISO_AGENTE
from core import calculo, relogio
from core import escrever as modo_escrever, listas as listas_voz, teleponto
from core.dispositivos import ARQUIVO_PADRAO as ARQUIVO_DISPOSITIVOS
from core.dispositivos import GerenciadorDispositivos
from core.dispositivos import detectar as detectar_dispositivo
from core.perfis import GerenciadorPerfis, detectar_perfil
from core.plugins import GerenciadorPlugins
from core.agendador import Agendador
from core.skills import GerenciadorSkills
from core.tools import (CAPACIDADE_DA_FERRAMENTA, INSTRUCAO_FERRAMENTAS,
                        NOME_ABRIR, NOME_ARQUIVOS,
                        NOME_BUSCA, NOME_TELA, Ferramentas, definicoes,
                        detectar_arquivo_ou_tela, detectar_atalho,
                        detectar_agendamento, detectar_comando, detectar_debug,
                        detectar_memoria, detectar_modo, detectar_modo_na_fala,
                        PEDE_CONTINUACAO, PEDIDO_PARA_CONTINUAR,
                        e_bate_papo, parece_continuacao, sem_cortesia,
                        separar_parada_no_fim,
                        texto_antes_da_ultima_oracao, ultima_oracao)

StopFlag = Optional[Callable[[], bool]]

# Resposta fixa quando nada relevante é recuperado. Texto curto e natural,
# porque será falado em voz alta.
RECUSA_SEM_CONTEXTO = "Não encontrei isso nos seus documentos."

# Até este tamanho, texto dito ANTES de uma chamada de ferramenta é preâmbulo
# ("Vou pesquisar isso.") e a ferramenta corre. Acima, é uma resposta inteira
# e uma segunda por cima seria pior — a chamada tardia é ignorada.
LIMITE_PREAMBULO = 120
# Tokens máximos de uma resposta no modo rápido (Siri). Duas frases curtas
# são ~50; 160 deixa folga sem deixar o modelo alongar-se no CPU da VPS.
LIMITE_TOKENS_RAPIDO = 160

# "vou buscar informações", "deixa eu pesquisar", "vou procurar na internet".
PROMESSA_DE_BUSCA = re.compile(
    r"\b(?:vou|irei|deixa\s+eu|deixe-me|preciso|vamos)\s+(?:\w+\s+){0,2}?"
    r"(?:buscar|pesquisar|procurar|consultar|verificar)\b", re.IGNORECASE)


AVISO_BUSCA_FALHOU = (
    "[A pesquisa na internet falhou agora. Se a resposta depende de informação "
    "atual — resultados de jogos, preços, cotações, tempo, notícias, horários — "
    "diz numa frase que não conseguiste pesquisar agora e não inventes nada. Se "
    "for conhecimento geral, responde normalmente.]")


def _marcas_adiantada(adiantada, t_inicio: float) -> Dict[str, float]:
    """Quando saiu o pedido adiantado e quando chegou o 1º pedaço (ms do turno)."""
    if adiantada is None:
        return {}
    marcas = {"adiantada_criada_ms": adiantada.t_criada, "adiantada_pedido_ms": adiantada.t_pedido,
              "adiantada_1o_pedaco_ms": adiantada.t_primeiro}
    return {k: round((v - t_inicio) * 1000, 1) for k, v in marcas.items() if v}


def _com_aviso_busca_falhou(mensagens: List[dict]) -> List[dict]:
    """A última mensagem do utilizador ganha o aviso (cópia; o resto igual)."""
    novas = [dict(m) for m in mensagens]
    for m in reversed(novas):
        if m.get("role") == "user":
            m["content"] = f"{m.get('content', '')}\n\n{AVISO_BUSCA_FALHOU}"
            break
    return novas


class RetrieverVazio:
    """Pesquisa desligada: nunca há contexto, a pergunta segue como conversa."""

    def retrieve(self, query: str) -> RetrievalResult:
        return RetrievalResult(query=query, chunks=[], confident=False)


@dataclass
class AssistantEvent:
    kind: str
    text: str = ""
    sources: List[dict] = field(default_factory=list)
    timings: Dict[str, float] = field(default_factory=dict)


class Assistant:
    # Colaboradores OPCIONAIS, declarados na classe.
    #
    # Cada onda nova acrescentou um subsistema aqui, e toda vez os testes
    # quebraram em bloco — eles constroem o assistente com __new__ para não
    # carregar modelos reais, então um atributo criado só no __init__ não
    # existe para eles. Declarar o padrão na classe resolve de uma vez: o
    # __init__ sobrescreve com o objeto de verdade, e quem não tem o
    # subsistema (teste, ou máquina onde ele falhou ao subir) enxerga None,
    # que é exatamente o que todo `if self.X is not None` já espera.
    memoria = None
    agendador = None
    ultimo_resumo = None
    ultima_pesquisa = None
    skills = None
    ditando = False
    # Janela do ditado pedido pela Siri (um Bloco de notas aberto por ele).
    _janela_ditado: Optional[int] = None
    teclado = None
    # A faixa do teleponto (core/teleponto.py). Nasce no primeiro pedido.
    teleponto_faixa = None
    perfis = None
    plugins = None
    catalogo = None
    janelas = None
    ferramentas = None
    reranker = None
    dispositivos = None
    mensageiro = None
    # Mandar coisas para o telemóvel do dono (core/para_o_telemovel.py). O
    # loop de voz liga `avisar_dono` ao mesmo caminho dos lembretes (PC ->
    # ponte -> VPS -> WhatsApp; na VPS, direto). None = sem caminho.
    avisar_dono: Optional[Callable[[str], object]] = None
    telemovel: Optional[ParaOTelemovel] = None
    # Agente de código (core/agente_codigo.py) e quem leva os avisos dele: o
    # fim de um projeto chega minutos depois do pedido, fora de qualquer
    # turno. O loop de voz liga os dois ao subir (WhatsApp e fala no PC).
    agente_codigo = None
    # Volume, música, tema, separadores... (core/controlo_pc.py). Nasce na
    # primeira ordem, por `_controlo()`; os testes põem um com dublês.
    controlo_pc = None
    # Modo jogo e abrir jogos do Roblox (core/jogo.py). Nasce no 1.º pedido.
    modo_jogo = None
    # Ações na janela da frente e reescrita da seleção (core/acoes_ecra.py,
    # core/reescrever.py). Nascem no primeiro pedido, não no arranque: a UIA
    # carrega COM e o wrapper do UIAutomationCore, que a maioria dos turnos
    # nunca usa.
    acoes_ecra = None
    reescritor = None
    # Ordens ao PC por escrito (core/ordens_pc.py): comandos, projetos e
    # ficheiros pelo WhatsApp. Só nasce no PC (Linux, ferramentas ligadas).
    ordens_pc = None
    # De onde veio o turno: "voz" (microfone) ou "texto" (WhatsApp, painel,
    # Siri). Marcado pelo ciclo de voz; os comandos de terminal só por texto.
    origem_turno = "voz"
    avisar_fora: Optional[Callable[[str], object]] = None
    falar_depois: Optional[Callable[[str], object]] = None
    # Rotinas, modo agente, foco, notas, hábitos e privacidade
    # (core/organizador.py). None nos testes que montam o assistente à mão.
    organizador = None
    # Ligado pelo loop de voz durante um turno vindo do celular com
    # "rapido": true. Atributo e não parâmetro de `ask` porque os turnos são
    # estritamente sequenciais (um de cada vez, com trava) e isto é lido em
    # dois pontos distantes do método.
    modo_rapido = False

    def __init__(self, cfg: Config, session_id: str = "voz"):
        self.cfg = cfg
        if cfg.retrieval.habilitado:
            self.store = VectorStore(cfg.paths.vectordb, cfg.embeddings.dim)
            self.embedder = EmbeddingModel(cfg.embeddings, cache_dir=cfg.paths.models)
            self.reranker = (
                Reranker(cfg.reranker, cache_dir=cfg.paths.models)
                if cfg.reranker.enabled else None
            )
            self.retriever = Retriever(cfg, self.store, self.embedder, self.reranker)
        else:
            # SEM DOCUMENTOS (VPS): nada de e5 nem reranker — medido na VPS,
            # eram 3,2 GB num servidor de 8 GB partilhado com o n8n. Toda
            # pergunta segue como conversa; o resto do JARVIS não muda.
            self.store = self.embedder = self.reranker = None
            self.retriever = RetrieverVazio()
        self.llm = criar_llm(cfg)
        # --- Onda 1: segurança, catálogo e janelas ------------------------
        self.seguranca = SecurityManager(
            duracao_elevacao_s=cfg.seguranca.duracao_elevacao_min * 60,
            janela_confirmacao_s=cfg.seguranca.janela_confirmacao_s,
        )
        self.catalogo = self._montar_catalogo(cfg)
        self.janelas = self._montar_janelas(cfg)
        # --- Onda 4: perfil ativo ------------------------------------------
        # Antes do modo aula porque a aula PRECISA dele: é o perfil que decide
        # quais categorias do catálogo viram sugestão durante a gravação.
        self.perfis = GerenciadorPerfis(
            arquivo=cfg.paths.database.parent / "perfil.json")
        # --- Aparelhos da casa (TV) ----------------------------------------
        # Nasce vazio e inofensivo: sem nada pareado, o detector nem roda.
        self.dispositivos = GerenciadorDispositivos(
            arquivo=cfg.paths.database.parent / ARQUIVO_DISPOSITIVOS)
        # --- Mensagens pelo WhatsApp ----------------------------------------
        if cfg.mensagens.habilitadas:
            from adapters import whatsapp

            self.mensageiro = Mensageiro(
                cfg.paths.database.parent, enviar=whatsapp.enviar,
                codigo_pais=cfg.mensagens.codigo_pais,
                confirmar=cfg.mensagens.confirmar,
                gerar=lambda msgs: "".join(self.llm.stream(msgs)))
        # --- Agente de código: projetos e auto-debug pelo Claude Code ------
        self.agente_codigo = self._montar_agente_codigo(cfg)
        self.ordens_pc = self._montar_ordens_pc(cfg)
        # --- Onda 2: modo aula e cooldown ---------------------------------
        self.cooldown = CooldownManager(duracao_s=cfg.aula.cooldown_min * 60)
        self.aula = ModoAula(catalogo=self.catalogo, cooldown=self.cooldown,
                             perfis=self.perfis,
                             automatico=cfg.aula.automatico,
                             max_sugestoes=cfg.aula.max_sugestoes)
        # --- Onda 4: plugins ----------------------------------------------
        # Carregados ANTES das ferramentas porque elas recebem o gerenciador
        # e passam a despachar para ele o que não reconhecem.
        # --- Ditado: digitar o que for falado na janela em foco --------------
        # Vive DENTRO do JARVIS, e não num script à parte, por um motivo
        # prático: os dois disputariam o microfone. O loop de voz já tem o
        # microfone aberto e já transcreve; o ditado é só um destino diferente
        # para o mesmo texto.
        self.teclado = self._montar_teclado()
        self.plugins = self._montar_plugins(cfg)
        # Skills: instruções em Markdown que entram no prompt quando a pergunta
        # casa. Zero código, zero execução — só ensinam o modelo a responder.
        self.skills = self._montar_skills()
        self.ferramentas = (
            Ferramentas(cfg.ferramentas, catalogo=self.catalogo,
                        seguranca=self.seguranca, janelas=self.janelas,
                        plugins=self.plugins)
            if cfg.ferramentas.habilitadas else None
        )
        self.memory = ConversationMemory(
            cfg.paths.database, session_id=session_id, max_turns=cfg.memory.max_turns
        )
        # Fatos permanentes e histórico pesquisável, no mesmo banco da conversa.
        # Tolerante a falha de propósito: se o SQLite desta máquina recusar o
        # esquema, o assistente perde a memória de longo prazo mas continua
        # atendendo — nunca deixa de subir por causa disso.
        try:
            self.memoria = MemoriaPermanente(cfg.paths.database)
        except Exception:
            self.memoria = None
        # Agendador: tarefas com hora marcada, no mesmo banco. Quem EXECUTA é
        # o loop de voz (ele injeta o executor ao subir) — o assistente só
        # guarda e detecta. Uma tarefa agendada é uma fala com atraso.
        try:
            self.agendador = Agendador(cfg.paths.database.parent / "agenda.db")
        except Exception:
            self.agendador = None
        self.organizador = self._montar_organizador(cfg)
        # Já ao subir: itens vindos da VPS antes do primeiro turno ganham os
        # lembretes de estudo logo (core/avaliacoes.py).
        try:
            self._avaliacoes()
        except Exception:
            pass

    def _avaliacoes(self):
        """A lista de testes e trabalhos (uma por pasta de dados, partilhada
        com a ponte). Os lembretes de estudo só os marca o PC: na VPS (sem
        áudio) o agendador não se liga, senão o aviso chegava duas vezes."""
        from core import avaliacoes

        lj = avaliacoes.loja(self.cfg.paths.database.parent)
        if (lj.agendador is None and self.agendador is not None
                and getattr(self.cfg.audio, "habilitado", True)):
            lj.ligar_agendador(self.agendador)
        return lj

    def _montar_organizador(self, cfg: Config):
        """Rotinas, agente, foco, notas, hábitos e privacidade. Notas, hábitos
        e rotinas vivem na memória permanente; sem ela, só foco e agente."""
        try:
            from core.organizador import Organizador

            return Organizador(cfg.paths.database.parent, cfg.paths.database,
                               memoria=self.memoria, agendador=self.agendador,
                               gerar=lambda msgs: "".join(self.llm.stream(msgs)),
                               historico_cfg=getattr(cfg, "historico", None))
        except Exception:
            return None

    @staticmethod
    def _montar_catalogo(cfg: Config):
        """Catálogo de ferramentas. Falhar aqui não pode derrubar o assistente."""
        try:
            from adapters.catalogo import Catalogo

            cat = Catalogo(cfg.paths.database.parent / "catalogo.db")
            if cfg.ferramentas.catalogo.descobrir_no_boot:
                cat.descobrir_apps()
            return cat
        except Exception:
            return None

    @staticmethod
    def _montar_plugins(cfg: Config):
        """Carrega a pasta plugins/. Falhar aqui não pode derrubar nada."""
        try:
            from pathlib import Path

            pasta = Path(__file__).resolve().parent.parent / "plugins"
            return GerenciadorPlugins(
                pasta, nomes_reservados=set(CAPACIDADE_DA_FERRAMENTA))
        except Exception:
            return None

    def _montar_agente_codigo(self, cfg: Config):
        """Nasce também na VPS: lá não constrói nada, mas reconhece o pedido
        para dizer que é do PC. Falhar aqui não derruba o assistente."""
        if not cfg.agente_codigo.habilitado:
            return None
        try:
            from core.agente_codigo import AgenteCodigo

            return AgenteCodigo.de_config(cfg, seguranca=self.seguranca,
                                          notificar=self._avisar_do_agente)
        except Exception:
            return None

    def _montar_ordens_pc(self, cfg: Config):
        """Comandos/projetos por escrito. NUNCA na VPS: lá as ferramentas
        estão desligadas, e um "corre: …" correria no servidor."""
        import sys

        if not (cfg.ferramentas.habilitadas and sys.platform.startswith("linux")):
            return None
        try:
            from core.ordens_pc import OrdensPC

            agente = self.agente_codigo
            projeto_do_agente = None
            if agente is None or not getattr(agente, "disponivel", False):
                from core.agente_codigo import detectar_projeto as projeto_do_agente
            return OrdensPC(notificar=lambda t: self._avisar_do_agente(t, None),
                            projeto_do_agente=projeto_do_agente)
        except Exception:
            return None

    def _avisar_do_agente(self, texto: str, falado: Optional[str]) -> None:
        """O fim de um trabalho do agente: WhatsApp sempre, voz se foi no PC."""
        if self.avisar_fora is not None:
            try:
                self.avisar_fora(texto)
            except Exception:
                pass
        if falado and self.falar_depois is not None:
            try:
                self.falar_depois(falado)
            except Exception:
                pass

    @staticmethod
    def _montar_skills():
        try:
            from pathlib import Path

            return GerenciadorSkills(Path(__file__).resolve().parent.parent / "skills")
        except Exception:
            return None

    @staticmethod
    def _abrir_web(url: str) -> None:
        """Abre no navegador (os testes trocam-no)."""
        import webbrowser

        webbrowser.open(url, new=2)

    @staticmethod
    def _montar_teclado():
        """Digitação sintética. Só Windows; falhar aqui não derruba nada."""
        try:
            from adapters.teclado import Teclado

            return Teclado()
        except Exception:
            return None

    @staticmethod
    def _montar_janelas(cfg: Config):
        if not cfg.ferramentas.janelas.habilitada:
            return None
        try:
            from adapters.janelas import GerenciadorJanelas

            return GerenciadorJanelas()
        except Exception:
            return None

    def warmup(self) -> None:
        """Paga TODOS os custos de primeira execução antes do primeiro turno.

        Sem isto o usuário espera ~67 s no primeiro "oi": carga do modelo na
        VRAM, otimização do grafo ONNX do reranker e do embedder. Com isto,
        o primeiro turno já responde no tempo normal.
        """
        if self.embedder is not None:
            self.embedder.embed_query("aquecimento")
        if self.reranker is not None:
            self.reranker.scores("aquecimento", ["texto de aquecimento do modelo"])
        self.llm.warmup()

    def _montar_mensagens(self, question: str, resultado, historico) -> List[dict]:
        """O prompt de resposta (com documentos, ou de conversa sem eles)."""
        return build_messages(question, resultado, historico, fatos=self._fatos_fixos(),
                              agora=self._fatos_agora(question),
                              sem_documentos=self._sem_documentos())

    def _montar_decisao(self, question: str, mensagens: List[dict]):
        """(mensagens da decisão, ferramentas) — ou (None, []) sem ferramentas."""
        defs = definicoes(self.cfg.ferramentas)
        if self.plugins is not None:
            # Plugins entram no MESMO catálogo que o modelo vê. Para ele
            # não há diferença entre nativa e plugin — e não deve haver:
            # a diferença que importa (a capacidade exigida) já foi
            # resolvida no carregamento e é cobrada no portão.
            defs += self.plugins.definicoes()
        if self.modo_rapido:
            # Sem web no modo rápido. Medido: "quem foi Albert Einstein?"
            # levava 11 s SÓ na pesquisa (16 s no total, 41 s pelo
            # servidor) — a Siri desistia muito antes. O modelo sabe quem
            # foi Einstein; ir à web era zelo, e zelo que custa a resposta
            # inteira. Pesquisa pedida explicitamente ("pesquisa sobre X")
            # continua a funcionar: é detectada antes, sem passar por aqui.
            defs = [d for d in defs
                    if d.get("function", {}).get("name") != NOME_BUSCA]
        if not defs:
            return None, []
        # PROMPT PRÓPRIO para a decisão — nunca o de conversa.
        #
        # Anexar a instrução de ferramenta ao PROMPT_CONVERSA criava uma
        # CONTRADIÇÃO direta: aquele manda "responda usando seu próprio
        # conhecimento", esta manda "nunca responda de memória".
        # Verificado ao vivo: o modelo obedecia ao primeiro e não
        # buscava nada. Prompts contraditórios não se somam — um vence,
        # e não é necessariamente o que você escreveu por último.
        # ORDEM IMPORTA: instrução de ferramenta PRIMEIRO, identidade
        # depois. Medido — com as regras de fala na frente, o modelo
        # respondeu de memória em vez de buscar (0 de 3 fatos); com a
        # regra dura na frente, 7 de 7 decisões corretas.
        # Sem a mensagem de "agora" junto à pergunta: na decisão ela
        # vai no INÍCIO, como abaixo. Medido (30/09): perto da pergunta
        # ela desviava a decisão — "quem foi Einstein?" deixou de ir à
        # web e o modelo INVENTOU "a busca na internet mostra que…".
        # O ganho de cache da ordem nova é para a VPS, que nem decide.
        msgs_decisao = [mensagens[0]] + [m for m in mensagens[1:]
                                         if m["role"] != "system"]
        fatos = self._fatos(question)
        msgs_decisao[0] = {
            "role": "system",
            # Os FATOS vão junto. Sem eles, a resposta de conversa —
            # que sai DESTA chamada — não sabia a hora, a memória, o
            # perfil, nem que o ditado estava desligado: perguntado
            # "o ditado está ligado?", disse que sim.
            #
            # No INÍCIO, e não no fim como em com_fatos. Medido
            # (28/09): no fim, eles diluíam a regra de ferramentas e
            # "quem foi Einstein?" deixava de ir à web; no início, as
            # decisões de busca ficam como sem fatos (cotação, jogo,
            # Einstein -> web; capital, "oi" -> direto).
            "content": (fatos + "\n\n" if fatos else "")
                       + INSTRUCAO_FERRAMENTAS + "\n\n" + PROMPT_DECISAO,
        }
        return msgs_decisao, defs

    def _adiantar_decisao(self, question: str, historico, stop_flag: StopFlag):
        """Manda a decisão ao modelo JÁ, em paralelo com a busca (ver
        core/decisao_adiantada.py). None quando não há o que adiantar."""
        if (self.ferramentas is None or self.modo_rapido or getattr(self, "reranker", None) is None
                or not self.cfg.retrieval.responder_sem_contexto
                or getattr(self.llm, "decidir_stream", None) is None):
            return None
        try:
            vazio = RetrievalResult(query=question, chunks=[], confident=False)
            mensagens = self._montar_mensagens(question, vazio, historico)
            msgs_decisao, defs = self._montar_decisao(question, mensagens)
            if msgs_decisao is None:
                return None
            from core.decisao_adiantada import DecisaoAdiantada

            return DecisaoAdiantada(self.llm, mensagens, msgs_decisao, defs, stop_flag)
        except Exception:
            return None             # adiantar é otimização: falhar = caminho normal

    def _decidir_falando(self, mensagens: List[dict], defs: List[dict],
                         question: str, t_inicio: float, t_retrieval: float,
                         stop_flag: StopFlag, gerador=None, adiantada=None):
        """Decide entre ferramenta e resposta direta SEM esperar o fim.

        Antes, a decisão era uma chamada inteira: quando o modelo respondia
        direto, a voz só começava depois da última palavra gerada. Agora as
        frases vão para a voz à medida que ficam completas.

        A regra de quem vence:
          - chamada de ferramenta ANTES da primeira frase completa: vence a
            ferramenta, e o texto solto até ali é descartado (como antes);
          - DEPOIS de começar a falar: a resposta é o que já está a ser dito.
            Não dá para "desdizer" uma frase já tocada, e uma segunda resposta
            por cima da primeira seria pior que ignorar a ferramenta.

        Devolve (via `yield from`) {"texto", "chamadas", "respondeu"}. Com
        `respondeu`, o turno inteiro já foi emitido, `done` incluído.
        """
        fatiador = SentenceStreamer()
        pendentes: List[str] = []        # tokens retidos até a 1ª frase
        resposta = ""
        falou = False
        ignoradas = 0
        ttft: Optional[float] = None
        if gerador is None:
            gerador = self.llm.decidir_stream(mensagens, defs, stop_flag=stop_flag)
        try:
            for ev in gerador:
                if "chamada" in ev:
                    if not falou:
                        return {"texto": "", "chamadas": [ev["chamada"]],
                                "respondeu": False}
                    if len(resposta.strip()) <= LIMITE_PREAMBULO:
                        # "Vou pesquisar sobre ele." e só depois a chamada: o
                        # que foi dito era um PREÂMBULO, não a resposta. A
                        # ferramenta corre; ignorá-la deixava "quem foi Pelé?"
                        # respondido só com "vou pesquisar" (visto ao vivo).
                        return {"texto": "", "chamadas": [ev["chamada"]],
                                "respondeu": False}
                    ignoradas += 1
                    continue
                pedaco = ev.get("texto", "")
                if not pedaco:
                    continue
                resposta += pedaco
                frases = list(fatiador.push(pedaco))
                if not falou:
                    pendentes.append(pedaco)
                    if not frases:
                        continue
                    # REGRA DE OURO (25/11): nenhuma ferramenta correu neste
                    # caminho. Se a primeira frase diz que se fez uma ação,
                    # é mentira — troca-se antes de chegar à voz.
                    from core.router.classificador import FRASE_HONESTA, afirma_acao

                    if afirma_acao(frases[0]):
                        falou = True
                        ttft = (time.perf_counter() - t_inicio) * 1000
                        resposta = FRASE_HONESTA
                        fatiador = SentenceStreamer()
                        yield AssistantEvent(kind="token", text=FRASE_HONESTA)
                        yield AssistantEvent(kind="sentence", text=FRASE_HONESTA)
                        yield AssistantEvent(kind="log", text="guarda: o LLM afirmou uma "
                                             f"ação que não correu: {frases[0][:80]!r}")
                        break
                    # Primeira frase completa: agora é resposta, não rascunho.
                    falou = True
                    ttft = (time.perf_counter() - t_inicio) * 1000
                    for t in pendentes:
                        yield AssistantEvent(kind="token", text=t)
                    pendentes.clear()
                else:
                    yield AssistantEvent(kind="token", text=pedaco)
                for frase in frases:
                    limpa = limpar_para_fala(frase)
                    if limpa:
                        yield AssistantEvent(kind="sentence", text=limpa)
                if stop_flag is not None and stop_flag():
                    break
        except Exception as exc:
            if not falou:
                raise           # nada dito: quem chamou cai para a conversa normal
            # Já a meio da fala: fica o que foi dito, e o erro aparece no painel.
            # Relançar faria quem chamou gerar uma SEGUNDA resposta por cima.
            yield AssistantEvent(kind="error", text=f"{type(exc).__name__}: {exc}")
        finally:
            gerador.close()

        if not resposta.strip():
            return {"texto": "", "chamadas": [], "respondeu": False}
        # PROMESSA SEM PEDIDO. O modelo às vezes ESCREVE "vou buscar isso na
        # internet" e não chama a ferramenta — a resposta inteira era a
        # promessa (visto: "quem foi Pelé?"). Se a busca está oferecida e foi
        # só isso que ele disse, o JARVIS cumpre o que o modelo anunciou.
        nomes = {d.get("function", {}).get("name") for d in defs}
        if (NOME_BUSCA in nomes and len(resposta.strip()) <= LIMITE_PREAMBULO
                and PROMESSA_DE_BUSCA.search(resposta)):
            return {"texto": "", "respondeu": False,
                    "chamadas": [{"nome": NOME_BUSCA,
                                  "argumentos": {"consulta": question}}]}
        if not falou:
            # Resposta curta, sem pontuação final: nunca fechou uma frase.
            ttft = (time.perf_counter() - t_inicio) * 1000
            for t in pendentes:
                yield AssistantEvent(kind="token", text=t)
        resto = fatiador.flush()
        if resto:
            limpa = limpar_para_fala(resto)
            if limpa:
                yield AssistantEvent(kind="sentence", text=limpa)

        interrompido = bool(stop_flag is not None and stop_flag())
        if not interrompido:
            self.memory.add("user", question)
            self.memory.add("assistant", resposta.strip())
        yield AssistantEvent(
            kind="done", text=resposta.strip(),
            timings={"retrieval_ms": round(t_retrieval, 1),
                     "ttft_ms": round(ttft or 0.0, 1),
                     "total_ms": round((time.perf_counter() - t_inicio) * 1000, 1),
                     "interrompido": float(interrompido),
                     "ferramenta_ignorada": float(ignoradas),
                     "modo": "conversa",
                     **_marcas_adiantada(adiantada, t_inicio)})
        return {"texto": resposta.strip(), "chamadas": [], "respondeu": True}

    def _responder_pronto(self, texto: str, t_inicio: float, t_retrieval: float,
                          modo: str, gravar_memoria=None) -> Iterator[AssistantEvent]:
        """Emite um texto JÁ COMPLETO como se tivesse chegado em streaming.

        Usado quando a resposta não veio de um stream: confirmação de ação
        ("abri o YouTube") ou resposta direta da chamada de decisão. Passar
        pelo mesmo fatiador mantém o contrato de eventos idêntico para o loop
        de voz — ele não precisa saber de onde o texto veio.
        """
        fatiador = SentenceStreamer()
        yield AssistantEvent(kind="token", text=texto)
        for frase in fatiador.push(texto):
            limpa = limpar_para_fala(frase)
            if limpa:
                yield AssistantEvent(kind="sentence", text=limpa)
        resto = fatiador.flush()
        if resto:
            limpa = limpar_para_fala(resto)
            if limpa:
                yield AssistantEvent(kind="sentence", text=limpa)

        if gravar_memoria:
            pergunta, resposta = gravar_memoria
            self.memory.add("user", pergunta)
            self.memory.add("assistant", resposta)

        agora = (time.perf_counter() - t_inicio) * 1000
        yield AssistantEvent(
            kind="done", text=texto,
            timings={"retrieval_ms": round(t_retrieval, 1),
                     "ttft_ms": round(agora, 1),
                     "total_ms": round(agora, 1),
                     "modo": modo},
        )

    def _executar_modo(self, comando, t_inicio: float) -> Iterator[AssistantEvent]:
        """Executa uma ordem de modo e responde curto, sem chamar o LLM."""
        acao, arg = comando

        if acao == "liberar_edicao":
            pergunta = self.seguranca.solicitar(Nivel.EDICAO)
            yield AssistantEvent(kind="seguranca", text=pergunta,
                                 sources=[self.seguranca.para_json()])
            yield from self._responder_pronto(pergunta, t_inicio, 0.0, modo="acao")
            return

        if acao == "modo_aula":
            texto = self.aula.ativar()
            yield AssistantEvent(kind="aula", text=texto,
                                 sources=[self.aula.para_json()])
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return

        if acao == "sair_aula":
            texto = self.aula.desativar()
            yield AssistantEvent(kind="aula", text=texto,
                                 sources=[self.aula.para_json()])
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return

        if acao == "resumo_dia":
            yield from self._resumo_do_dia(t_inicio)
            return

        if acao == "pesquisa_profunda":
            yield from self._pesquisa_profunda(arg, t_inicio)
            return

        if acao == "modo_ditado":
            texto = self._ligar_ditado()
            yield AssistantEvent(kind="ditado", text=texto,
                                 timings={"ativo": float(self.ditando)},
                                 sources=[{"janela": self._janela_alvo()}])
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return

        if acao == "parar_ditado":
            texto = self._desligar_ditado()
            yield AssistantEvent(kind="ditado", text=texto,
                                 timings={"ativo": 0.0})
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return

        if acao == "modo_seguro":
            texto = self.seguranca.rebaixar()
            yield AssistantEvent(kind="seguranca", text=texto,
                                 sources=[self.seguranca.para_json()])
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return

        if self.janelas is None:
            texto = "O gerenciador de janelas está desligado."
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return

        pode, motivo = self.seguranca.permite("organizar_janelas")
        if not pode:
            yield from self._responder_pronto(motivo, t_inicio, 0.0, modo="acao")
            return

        yield AssistantEvent(kind="acao", text=acao,
                             sources=[{"argumentos": {"alvo": arg}}],
                             timings={"iniciando": 1.0, "atalho": 1.0})
        if acao == "organizar_janelas":
            r = self.janelas.organizar(arg or "auto",
                                       limite=self.cfg.ferramentas.janelas.limite)
        elif acao == "focar_janela":
            r = self.janelas.focar_em(arg or "")
        else:
            r = self.janelas.desfazer()

        texto = r.get("texto", "pronto")
        yield AssistantEvent(kind="acao_ok", text=texto,
                             timings={"ok": float(r.get("ok", False))})
        yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")

    def _sem_documentos(self) -> bool:
        """Modo servidor sem acervo (JARVIS_DOCUMENTOS=0): a conversa usa o
        PROMPT_GERAL, sem a moldura "não achei nos seus arquivos"."""
        return isinstance(self.retriever, RetrieverVazio)

    def _fatos(self, pergunta: str) -> str:
        """Tudo junto (fixo + de agora), para os prompts que não se repetem."""
        # Os fatos sobre o utilizador ficam onde sempre estiveram neste
        # prompt (com os de agora): mudar a ordem do prompt de decisão já
        # desviou decisões (ver jarvis-ferramentas-web-e-apps).
        return "\n\n".join(p for p in (self._fatos_agora(pergunta, identidade=True),
                                       self._fatos_fixos(identidade=False)) if p)

    def _fatos_agora(self, pergunta: str, identidade: bool = False) -> str:
        """O que MUDA a cada pergunta: hora, fatos relevantes, skills.

        Vai para o FIM do prompt (ver build_messages): o Ollama só reaproveita
        o início que não mudou, e a hora muda a cada minuto.
        """
        # A data de AGORA, sempre. Sem ela o modelo repetiu uma hora de ontem
        # que estava no histórico — ver core/relogio.py.
        partes = [relogio.ancora()]
        if self.modo_rapido:
            # Resposta curta = resposta rápida: o tempo de geração cresce com
            # o tamanho. E quem ouve pela Siri não quer um parágrafo.
            partes.append("Esta pergunta veio do celular e a resposta será lida "
                          "em voz alta. Responda em no máximo duas frases curtas, "
                          "sem listas, sem emojis e sem markdown. Pergunta de "
                          "conhecimento geral (história, arte, ciência, geografia, "
                          "cultura): responda DIRETO com o que você sabe — por "
                          "exemplo, quem pintou a Mona Lisa foi Leonardo da Vinci.")
        if self.memoria is not None:
            try:
                # Quem é o utilizador não muda de pergunta para pergunta: vai
                # na parte FIXA (cacheada). Aqui só os fatos desta pergunta.
                partes.append(self.memoria.bloco_para_prompt(
                    pergunta, identidade=identidade))
            except Exception:
                pass
        if self.skills is not None:
            try:
                partes.append(self.skills.bloco_para_prompt(pergunta))
            except Exception:
                pass
        return "\n\n".join(p for p in partes if p)

    def _fatos_fixos(self, identidade: bool = True) -> str:
        """O que muda RARAMENTE: regras dos modos, perfil e quem é o
        utilizador. Vai no início, que o Ollama reaproveita de cache."""
        partes = []
        if identidade and self.memoria is not None:
            try:
                partes.append(self.memoria.bloco_identidade())
            except Exception:
                pass
        # O modelo NÃO liga modos. Ditado, aula e edição são ligados pelo
        # sistema, antes de a pergunta chegar aqui; se chegou, é porque nada
        # foi ligado. Caso real (28/09): "modo de transcrição" caiu no modelo,
        # e ele respondeu "o modo de transcrição está ativo" — o usuário falou
        # a frase seguinte achando que estava a ser digitada.
        estado = "LIGADO" if self.ditando else "DESLIGADO"
        partes.append(
            f"O ditado (transcrição) está {estado} agora; se perguntarem, diga "
            "isso, mesmo que mensagens antigas digam outra coisa. Você não "
            "consegue ligar nem desligar ditado, modo aula ou modo edição: isso "
            "só acontece por comando reconhecido pelo sistema. Nunca diga que "
            "ligou ou iniciou um desses modos. O ditado digita o que o usuário "
            "falar na janela que estiver em foco (Word, Bloco de Notas, e-mail). "
            "Se pedirem para ligar o ditado, explique numa frase que não "
            "reconheceu o pedido e que basta dizer 'Jarvis, transcrever'. "
            "Você também não manda mensagens nem abre o WhatsApp: se pedirem, "
            "diga que a frase é 'Jarvis, mensagem para' e o nome da pessoa.")
        if self.perfis is not None:
            partes.append(self.perfis.bloco_para_prompt())
        return "\n\n".join(p for p in partes if p)

    # ------------------------------------------------------------- ditado
    def _janela_alvo(self) -> str:
        # strip: o Bloco de notas do Windows 11 põe um espaço antes do título,
        # e a frase saía "Vou digitar em  Sem título".
        return self.teclado.janela_em_foco().strip() if self.teclado is not None else ""

    def _ligar_ditado(self) -> str:
        if self.teclado is None:
            return "Não consigo digitar nesta máquina; o ditado só funciona no Windows."
        self.ditando = True
        # PELA SIRI NÃO SE VÊ O ECRÃ DO PC. Visto a 01/10: o ditado ligado
        # pelo telemóvel escrevia "na janela em foco" — o painel do JARVIS no
        # Chrome, e num teste a própria janela do Claude. Quem dita de longe
        # ganha um Bloco de notas SEU, e é sempre nele que se escreve.
        self._janela_ditado = None
        if self.modo_rapido:
            hwnd = self._abrir_bloco_do_ditado()
            if hwnd:
                return ("Ditado ligado num Bloco de notas novo no PC. O que disser "
                        "a seguir é escrito lá. Para acabar, diga: parar ditado.")
        alvo = self._janela_alvo() or "a janela em foco"
        return (f"Ditado ligado. Vou digitar em {alvo[:60]}. "
                f"Diga: parar transcrição.")

    # ----------------------------------------------------------- camada 1
    _classificador_gerar = None       # None = ainda não decidido; False = sem modelo

    def _gerar_classificador(self):
        """O qwen3:1.7b na CPU, em JSON; None se não está instalado."""
        if self._classificador_gerar is not None:
            return self._classificador_gerar or None
        modelo = getattr(getattr(self.cfg, "roteamento", None), "classificador_modelo", "")
        self._classificador_gerar = False
        if not modelo:
            return None
        try:
            instalados = set(self.llm.modelos())
        except Exception:
            instalados = set()
        if modelo not in instalados and f"{modelo}:latest" not in instalados:
            return None
        try:
            import ollama

            cliente = ollama.Client(host=self.cfg.llm.host,
                                    timeout=self.cfg.roteamento.prazo_s)
        except Exception:
            return None

        def gerar(mensagens):
            r = cliente.chat(model=modelo, messages=mensagens, format="json", think=False,
                             keep_alive="30m",
                             options={"temperature": 0, "num_gpu": 0, "num_ctx": 1024,
                                      "num_predict": 96})
            return r["message"]["content"]

        self._classificador_gerar = gerar
        return gerar

    def _camada1(self, ordem: str) -> Optional[str]:
        """A frase a dizer se a ordem é nossa; None = segue para o LLM."""
        from core.router import classificador as cls

        regras = cls.classificar_regras(ordem)
        limiar = getattr(getattr(self.cfg, "roteamento", None), "limiar", cls.LIMIAR_PADRAO)
        if not cls.parece_ordem(ordem) and (regras is None or regras.confianca < limiar):
            return None
        it = cls.classificar(ordem, gerar=self._gerar_classificador(), limiar=limiar)
        if it is None or it.intencao == "nenhuma" or it.confianca < limiar:
            return None
        if it.intencao in cls.NAO_SUPORTADAS:
            return cls.recusa_honesta(it)
        frase = cls.frase_canonica(it)
        if frase is None:
            return cls.recusa_honesta(it)
        pode, motivo = self.seguranca.permite("controlar_pc")
        if not pode:
            return motivo
        # A ferramenta da camada 0 que entende a frase canónica.
        if it.intencao == "temporizador" and self.organizador is not None:
            return self.organizador.temporizadores.criar(int(it.argumentos["segundos"]))
        if it.intencao == "pesquisar_web":
            from core import web_rapida

            return web_rapida.tratar(frase, abrir=self._abrir_web) or cls.recusa_honesta(it)
        if it.intencao == "abrir_app" and self.ferramentas is not None:
            r = self.ferramentas.executar(NOME_ABRIR, {"alvo": it.argumentos["nome"]})
            return r["texto"] if r.get("ok") else f"Não consegui abrir. {r.get('texto', '')}"
        resposta = self._controlo().tratar(frase)
        return resposta if resposta is not None else cls.recusa_honesta(it)

    # Linux: sem caixa em foco, o rascunho vai num ficheiro aberto no editor
    # (os testes desligam-no no conftest).
    RASCUNHO_EM_FICHEIRO = sys.platform.startswith("linux")

    @staticmethod
    def _abrir_rascunho_no_editor(texto: str) -> bool:
        """Linux: grava o rascunho em ~/Documentos/JARVIS/rascunhos e abre-o
        no editor de texto instalado (o "Bloco de notas" de lá)."""
        import shutil
        import subprocess
        from datetime import datetime
        from pathlib import Path

        from adapters import apps_linux

        pasta = Path.home() / "Documentos" / "JARVIS" / "rascunhos"
        pasta.mkdir(parents=True, exist_ok=True)
        ficheiro = pasta / f"rascunho-{datetime.now():%Y%m%d-%H%M%S}.txt"
        ficheiro.write_text(texto + "\n", encoding="utf-8")
        app_id = apps_linux.equivalente("bloco de notas")
        exe = None
        if app_id:
            for a in apps_linux.apps_instaladas():
                if a.id == app_id:
                    exe = a.exec_.split()[0].strip('"')
                    break
        argv = ([exe, "--new-window", str(ficheiro)] if exe and Path(exe).name == "code"
                else [exe, str(ficheiro)] if exe and shutil.which(exe)
                else ["xdg-open", str(ficheiro)])
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True

    def _abrir_bloco_do_ditado(self) -> Optional[int]:
        """Abre um Bloco de notas e devolve a janela dele (ou None)."""
        try:
            from adapters import janelas
            from adapters.tools import _lancar

            antes = {j.hwnd for j in janelas.listar(incluir_minimizadas=True)}
            ok, _ = _lancar("bloco de notas", "notepad.exe")
            if not ok:
                return None
            hwnd = janelas.focar_quando_abrir(antes, "bloco de notas", prazo_s=8.0)
            self._janela_ditado = hwnd
            return hwnd
        except Exception:
            return None

    def _focar_janela_do_ditado(self) -> None:
        """Antes de cada frase ditada de longe: a janela do ditado à frente.
        Se foi fechada, abre outra — o texto nunca cai noutro sítio."""
        hwnd = getattr(self, "_janela_ditado", None)
        if not hwnd:
            return
        try:
            from adapters import janelas

            vivas = {j.hwnd for j in janelas.listar(incluir_minimizadas=True)}
            if hwnd not in vivas:
                hwnd = self._abrir_bloco_do_ditado()
            if hwnd:
                janelas.trazer_para_frente(hwnd)
                time.sleep(0.25)
        except Exception:
            pass

    def _desligar_ditado(self) -> str:
        if not self.ditando:
            return "O ditado já estava desligado."
        self.ditando = False
        self._janela_ditado = None
        return "Ditado desligado."

    def _polir_ditado(self, texto: str) -> str:
        """A fala como texto escrito, conforme `atalhos.nivel` e a janela."""
        cfg_at = getattr(self.cfg, "atalhos", None)
        gerar = None
        if getattr(cfg_at, "nivel", "") == "polido" and getattr(self, "llm", None) is not None:
            gerar = lambda msgs: "".join(self.llm.stream(msgs))   # noqa: E731
        try:
            from adapters.atalhos import janela_em_foco

            titulo, processo = janela_em_foco()
        except Exception:
            titulo, processo = "", ""
        return polir_conforme(texto, cfg_at, gerar, titulo=titulo, processo=processo,
                              pasta_dados=self.cfg.paths.database.parent)

    def _digitar_fala(self, question: str, ordem: str,
                      t_inicio: float) -> Iterator[AssistantEvent]:
        """Digita a fala na janela em foco. Só a ordem de parar é obedecida."""
        cmd = detectar_modo(ordem)
        if cmd is None or cmd[0] != "parar_ditado":
            # "…e é tudo por hoje. Jarvis, parar transcrição." — o pedido de
            # parar veio no FIM da fala. O que vem antes dele é ditado e é
            # digitado; o pedido de parar não.
            fim = ultima_oracao(ordem)
            if fim and detectar_modo(fim) == ("parar_ditado", None):
                antes = texto_antes_da_ultima_oracao(question)
            else:
                antes = separar_parada_no_fim(question)
            if antes is not None:
                if antes and self.teclado is not None:
                    try:
                        self._focar_janela_do_ditado()
                        escrever(self.teclado, self._polir_ditado(antes))
                    except Exception as exc:
                        yield AssistantEvent(kind="erro", text=str(exc))
                cmd = ("parar_ditado", None)
        if cmd is not None and cmd[0] == "parar_ditado":
            texto = self._desligar_ditado()
            yield AssistantEvent(kind="ditado", text=texto, timings={"ativo": 0.0})
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return

        try:
            self._focar_janela_do_ditado()
            # O ditado POLIDO (core/ditado_polido.py): sem muletas, com a
            # pontuação dita, as correções feitas e o estilo da janela.
            polido = self._polir_ditado(question)
            n = escrever(self.teclado, polido)
        except Exception as exc:
            # Janela elevada, por exemplo. Avisa e SEGUE ditando: desligar por
            # causa de uma janela errada obrigaria a religar por voz depois.
            yield AssistantEvent(kind="erro", text=str(exc))
            yield AssistantEvent(kind="done", text="",
                                 timings={"modo": "ditado", "erro": 1.0})
            return

        yield AssistantEvent(kind="ditado", text=polido,
                             timings={"ativo": 1.0, "chars": float(n)},
                             sources=[{"janela": self._janela_alvo()}])
        # `done` VAZIO: ditando ele não fala nada, senão a própria voz dele
        # entraria no texto que você está ditando. PELA SIRI é o contrário:
        # o PC não fala (falar=False) e, sem resposta, a Siri ficava muda —
        # parecia que o ditado não funcionava.
        confirmacao = (f"Escrevi: {polido[:120]}"
                       if self.modo_rapido else "")
        yield AssistantEvent(kind="done", text=confirmacao,
                             timings={"modo": "ditado", "silencioso": 1.0})

    def _escrever(self, pedido, t_inicio: float) -> Iterator[AssistantEvent]:
        """Modo escrever (core/escrever.py): rascunho pelo LLM local, colado
        na caixa em foco ou num Bloco de notas. Nada é enviado."""
        if not self.modo_rapido:
            # O modelo leva uns segundos; calado, parecia que não ouviu.
            yield AssistantEvent(kind="sentence", text="Um momento, vou escrever o rascunho.")
        fatos, nome = "", ""
        if self.memoria is not None:
            try:
                fatos = self.memoria.bloco_para_prompt(pedido.pedido, identidade=True)
            except Exception:
                fatos = ""
        try:
            from core.bom_dia import nome_do_dono

            nome = nome_do_dono(self.memoria) or self.cfg.agente_codigo.nome_dono
        except Exception:
            nome = ""
        r = modo_escrever.escrever(pedido, self.llm, self.teclado,
                                   modo_rapido=self.modo_rapido, fatos=fatos, nome=nome,
                                   abrir_bloco=self._abrir_bloco_do_ditado,
                                   abrir_com_texto=(self._abrir_rascunho_no_editor
                                                    if self.RASCUNHO_EM_FICHEIRO else None),
                                   ler_contexto=self._contexto_da_conversa)
        # O rascunho vai ao painel também: se não deu para colar, está lá.
        yield AssistantEvent(kind="escrever", text=r.rascunho,
                             sources=[{"tipo": pedido.tipo, "onde": r.onde}],
                             timings={"ok": float(r.ok), "chars": float(len(r.rascunho))})
        yield from self._responder_pronto(
            r.frase, t_inicio, 0.0, modo="escrever",
            gravar_memoria=(pedido.pedido, r.rascunho or r.frase))

    @property
    def espera_resposta(self) -> bool:
        """Há uma pergunta no ar ("Confirma?", "Qual deles?") à espera da
        próxima fala? O loop de voz usa isto para NÃO deitar fora o "sim"
        dito enquanto a pergunta ainda está a ser lida (23/10: "cria uma
        landing page… sim" não funcionou — o "sim" chegou a meio da fala)."""
        org = getattr(self, "organizador", None)
        candidatos = [getattr(self, n, None) for n in ("mensageiro", "agente_codigo", "acoes_ecra",
                                                        "modo_jogo")]
        candidatos += [getattr(org, n, None) for n in ("privacidade", "rotinas")]
        for obj in candidatos:
            try:
                if obj is not None and bool(getattr(obj, "aguardando", False)):
                    return True
            except Exception:
                continue
        try:
            return bool(self.seguranca.aguardando_confirmacao)
        except Exception:
            return False

    @staticmethod
    def _contexto_da_conversa():
        """A conversa aberta no ecrã (core/contexto_conversa.py), com o OCR
        do Windows como plano B quando a app não expõe os textos."""
        from core import contexto_conversa

        def ocr() -> str:
            from adapters.tela import ler_tela

            r = ler_tela(timeout=20.0)
            return r.texto if r.ok else ""

        return contexto_conversa.ler(ocr=ocr)

    def _abrir_da_aula(self, sugestao) -> Iterator[AssistantEvent]:
        """Abre agora uma ferramenta que a aula marcou como autorizada.

        Sem cartão e sem confirmação — o "abrir" que a pessoa falou É a
        autorização. Mas o PORTÃO DE SEGURANÇA continua no caminho: quem
        executa é `Ferramentas.executar`, que cobra a capacidade antes de
        qualquer efeito. Dispensar a aprovação do cartão não pode virar
        dispensar o Modo PC Seguro.

        E o assistente segue mudo: estamos no meio de uma gravação. O que
        aconteceu aparece no painel e na linha do tempo da aula.
        """
        if self.ferramentas is None:
            return
        yield AssistantEvent(kind="acao", text=NOME_ABRIR,
                             sources=[{"argumentos": {"alvo": sugestao.alvo}}],
                             timings={"iniciando": 1.0, "aula": 1.0})
        r = self.ferramentas.executar(NOME_ABRIR, {"alvo": sugestao.alvo})
        # `aceitar` é o que registra o cooldown de 30 min e escreve na linha do
        # tempo. Sem isso o mesmo nome abriria de novo a cada menção.
        self.aula.aceitar(sugestao.id)
        if not r.get("ok"):
            self.aula._anotar("nota", f"{sugestao.alvo} não abriu",
                              r.get("texto", "")[:80])
        yield AssistantEvent(kind="acao_ok", text=r.get("texto", ""),
                             timings={"ok": float(r.get("ok", False)),
                                      "aula": 1.0})

    def _executar_perfil(self, comando, t_inicio: float) -> Iterator[AssistantEvent]:
        """Troca de perfil e consulta do perfil ativo."""
        acao, nome = comando
        if acao == "qual":
            p = self.perfis.ativo
            texto = f"Estamos no perfil {p.rotulo}."
        else:
            p = self.perfis.trocar(nome)
            if p is None:
                texto = "Não conheço esse perfil."
            else:
                # O perfil NÃO eleva o nível de segurança. Se elevasse, dizer
                # "modo trabalho" contornaria o Modo PC Seguro inteiro.
                texto = f"Perfil {p.rotulo} ativado."
                if self.aula is not None and self.aula.ativa and not p.aula_permitida:
                    texto += " " + self.aula.desativar()
        yield AssistantEvent(kind="perfil", text=texto,
                             sources=[self.perfis.para_json()],
                             timings={"acao": 1.0})
        yield from self._responder_pronto(texto, t_inicio, 0.0, modo="perfil")

    def _mensagem(self, texto: str, t_inicio: float) -> Iterator[AssistantEvent]:
        """Um passo da conversa de mensagem: evento para o painel e fala."""
        yield AssistantEvent(kind="mensagem", text=texto,
                             timings={"aguardando": float(
                                 bool(self.mensageiro and self.mensageiro.aguardando))})
        yield from self._responder_pronto(texto, t_inicio, 0.0, modo="mensagem")

    def _mandar_para_o_telemovel(self, pedido, t_inicio: float) -> Iterator[AssistantEvent]:
        """Manda ao WhatsApp do dono, sem confirmação: não sai para ninguém."""
        from adapters.tools import ultima_url_aberta

        if self.telemovel is None:
            self.telemovel = ParaOTelemovel()
        # "este link": o último site aberto, mesmo fora de um turno (uma
        # sugestão da aula clicada no painel também passa por abrir_url).
        self.telemovel.ultima_url = ultima_url_aberta()[0] or self.telemovel.ultima_url

        def resumo() -> str:
            if self.ultimo_resumo is None:
                from core.resumo_dia import montar

                self.ultimo_resumo = montar(self.cfg, assistente=self)
            return self.ultimo_resumo.texto()

        # "manda o tempo para o meu celular": vai a previsão, não as palavras
        # "o tempo" (18/10, revisão do merge). O mesmo para câmbio e bitcoin.
        if pedido.tipo == "texto" and pedido.texto:
            from core import info_agora

            info = info_agora.detectar(pedido.texto) or info_agora.detectar(
                "como está " + pedido.texto)
            # "manda bom dia para o meu telemóvel" manda as palavras: o resumo
            # do "bom dia" é para quem o diz ao JARVIS, não um recado.
            if info is not None and info[0] != "bom_dia":
                pedido.texto = info_agora.responder(info, self.cfg, self)

        enviado, frase = self.telemovel.executar(pedido, self.avisar_dono, resumo)
        yield AssistantEvent(kind="telemovel", text=frase,
                             sources=[{"tipo": pedido.tipo, "destino": pedido.destino}],
                             timings={"ok": float(enviado)})
        yield from self._responder_pronto(frase, t_inicio, 0.0, modo="telemovel")

    def _no_ecra(self, ordem: str) -> Optional[str]:
        """Ação na janela da frente ou reescrita da seleção; None se não é.

        Só os detetores correm em todos os turnos (regex, sem COM); os
        objetos nascem no primeiro pedido que casa.
        """
        from core import acoes_ecra, reescrever

        pelo_pc = not self.modo_rapido
        if acoes_ecra.detectar(ordem) is not None:
            if self.acoes_ecra is None:
                self.acoes_ecra = acoes_ecra.AcoesEcra(seguranca=self.seguranca)
            return self.acoes_ecra.tratar(ordem, pelo_pc=pelo_pc)
        if reescrever.detectar(ordem) is not None:
            if self.reescritor is None:
                self.reescritor = reescrever.Reescritor(
                    self.teclado, gerar=lambda msgs: "".join(self.llm.stream(msgs)),
                    seguranca=self.seguranca)
            return self.reescritor.tratar(ordem, pelo_pc=pelo_pc)
        return None

    def _executar_dispositivo(self, acao, t_inicio: float) -> Iterator[AssistantEvent]:
        """Controla um aparelho pareado. Passa pelo portão de segurança como
        qualquer outra ação — o detector reconhece, ele não autoriza."""
        pode, motivo = self.seguranca.permite("controlar_dispositivo")
        if not pode:
            yield from self._responder_pronto(motivo, t_inicio, 0.0, modo="negada")
            return
        yield AssistantEvent(kind="dispositivo", text=f"{acao.verbo} · {acao.aparelho}",
                             sources=[acao.para_json()],
                             timings={"iniciando": 1.0})
        r = self.dispositivos.executar(acao)
        texto = r.get("texto", "não consegui")
        yield AssistantEvent(kind="dispositivo_ok", text=texto,
                             sources=[acao.para_json()],
                             timings={"ok": float(r.get("ok", False))})
        yield from self._responder_pronto(texto, t_inicio, 0.0, modo="dispositivo")

    def _pesquisa_profunda(self, tema: str, t_inicio: float,
                           stop_flag: StopFlag = None) -> Iterator[AssistantEvent]:
        """Multi-hop com citações. Explícito e lento — e avisa que vai demorar."""
        from core.pesquisa import pesquisar

        tema = (tema or "").strip()
        if not tema:
            texto = "Pesquisa profunda sobre o quê?"
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return
        # Avisa ANTES: são dezenas de segundos de silêncio, e silêncio sem
        # aviso é indistinguível de travamento.
        yield AssistantEvent(kind="sentence",
                             text=f"Pesquisando a fundo sobre {tema}. Isso leva um minuto.")
        yield AssistantEvent(kind="acao", text="pesquisa_profunda",
                             sources=[{"argumentos": {"tema": tema}}],
                             timings={"iniciando": 1.0})
        p = pesquisar(self.llm, self.retriever, self.ferramentas, tema, stop_flag)
        self.ultima_pesquisa = p
        yield AssistantEvent(
            kind="sources",
            sources=[{"citation": f"[{f.n}] {f.titulo}", "file_name": f.titulo,
                      "source_path": f.referencia, "page": -1,
                      "section": f.origem, "score": 0.0, "text": f.trecho}
                     for f in p.citadas() or p.fontes],
            timings={"modo": "pesquisa", "confident": 1.0, **p.etapas_ms})
        yield AssistantEvent(kind="pesquisa", text=p.resposta, sources=[p.para_json()],
                             timings=p.etapas_ms)
        yield from self._responder_pronto(p.resposta_falada, t_inicio, 0.0, modo="pesquisa",
                                          gravar_memoria=(f"pesquisa profunda sobre {tema}",
                                                          p.resposta))

    def _bom_dia_pendente(self, question: str, ordem: str) -> bool:
        """"Jarvis, bom dia" de manhã, e o resumo de hoje ainda não foi dado?

        Pelo NOME, por um pedido de fora (Siri, WhatsApp pela ponte) ou num
        turno que o loop de voz sabe ser para ele (tecla de falar, janela de
        seguimento): um "bom dia" à família, com o microfone aberto, não
        pode despejar o boletim do dia na sala."""
        from core import bom_dia

        if not bom_dia.e_bom_dia(ordem):
            return False
        aula = getattr(self, "aula", None)
        if aula is not None and aula.ativa:
            return False        # em aula não se fala: o resumo seria gasto calado
        if not (ordem != question or self.modo_rapido
                or getattr(self, "turno_dirigido", False)):
            return False
        return bom_dia.BomDiaFalado(self.cfg.paths.database.parent).pendente(bom_dia.agora())

    def _resumo_do_dia(self, t_inicio: float, bom_dia: bool = False) -> Iterator[AssistantEvent]:
        """Briefing falado, sem LLM — são dados, não opinião.

        `bom_dia`: veio de "Jarvis, bom dia" — leva as aulas de hoje logo a
        seguir ao tempo e fica marcado como o resumo desta manhã."""
        from core.resumo_dia import Secao, montar

        yield AssistantEvent(kind="acao", text="resumo_dia",
                             timings={"iniciando": 1.0})
        resumo = montar(self.cfg, assistente=self)
        if bom_dia:
            from core import bom_dia as _bd

            agora = _bd.agora()
            aulas = _bd.aulas_de_hoje(agora)
            if aulas:
                nomes = [s.nome for s in resumo.secoes]
                pos = next((nomes.index(n) + 1 for n in ("tempo", "data") if n in nomes), 0)
                resumo.secoes.insert(pos, Secao("aulas", aulas))
            _bd.BomDiaFalado(self.cfg.paths.database.parent).marcar(agora)
        # Testes e trabalhos dos próximos 3 dias (core/avaliacoes.py, 11/11),
        # logo a seguir às aulas (ou ao tempo): é o que mais importa amanhã.
        try:
            from core import avaliacoes

            aval = avaliacoes.falado_proximos(self._avaliacoes(), avaliacoes.agora().date())
        except Exception:
            aval = ""
        if aval:
            nomes = [s.nome for s in resumo.secoes]
            pos = next((nomes.index(n) + 1 for n in ("aulas", "tempo", "data") if n in nomes), 0)
            resumo.secoes.insert(pos, Secao("avaliacoes", aval))
        self.ultimo_resumo = resumo
        yield AssistantEvent(kind="resumo", text=resumo.texto(),
                             sources=[resumo.para_json()],
                             timings={"secoes": float(len(resumo.secoes)),
                                      "falhas": float(sum(1 for x in resumo.secoes if not x.ok))})
        texto = resumo.texto() or "Não consegui montar o resumo de hoje."
        yield from self._responder_pronto(texto, t_inicio, 0.0, modo="resumo",
                                          gravar_memoria=("resumo do dia", texto))

    def _executar_agendamento(self, ag, t_inicio: float) -> Iterator[AssistantEvent]:
        """Cria a tarefa e confirma em voz alta, com a hora que entendeu."""
        tipo, valor, ordem = ag
        # Lembrete pontual vira FALA na hora marcada; os outros viram uma
        # pergunta/ordem normal ao assistente ("faça o resumo do dia").
        pergunta = f"lembrete: {ordem}" if tipo == "once" else ordem
        try:
            t = self.agendador.criar(pergunta, tipo, valor, falar=True)
        except ValueError as exc:
            texto = f"Não consegui agendar: {exc}."
            yield AssistantEvent(kind="agenda", text=texto, timings={"ok": 0.0})
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="agenda")
            return
        quando = time.strftime("%H:%M", time.localtime(t.proxima)) if t.proxima else "?"
        if tipo == "once":
            dia = time.strftime("%d/%m", time.localtime(t.proxima))
            texto = f"Anotado: às {quando} do dia {dia} eu te lembro de {ordem}."
        elif tipo == "cron":
            texto = f"Anotado: todo dia às {quando} eu faço: {ordem}."
        else:
            cada = int(float(valor))
            rot = f"{cada // 3600} horas" if cada >= 3600 else f"{cada // 60} minutos"
            texto = f"Anotado: a cada {rot} eu faço: {ordem}. A primeira às {quando}."
        yield AssistantEvent(kind="agenda", text=texto, timings={"ok": 1.0},
                             sources=[t.para_json()])
        yield from self._responder_pronto(texto, t_inicio, 0.0, modo="agenda")

    def _executar_memoria(self, comando, t_inicio: float) -> Iterator[AssistantEvent]:
        """Lembrar, esquecer, listar fatos e procurar no histórico."""
        acao, arg = comando

        if acao == "lembrar":
            fato = self.memoria.lembrar(arg)
            texto = (f"Guardado: {fato.texto}." if fato is not None
                     else "Isso é curto demais para eu guardar.")
        elif acao == "esquecer":
            n = self.memoria.esquecer_por_texto(arg)
            texto = (f"Esqueci {n} coisa{'s' if n != 1 else ''} sobre isso."
                     if n else "Não achei nada assim na memória.")
        elif acao == "listar_fatos":
            fatos = self.memoria.listar(limite=8)
            texto = ("Ainda não guardei nada sobre você. "
                     "É só dizer: lembre que, e o que você quiser."
                     if not fatos else
                     "Sei o seguinte: " + "; ".join(f.texto for f in fatos) + ".")
        else:   # historico
            achados = self.memoria.procurar(arg, limite=8)
            # As ocorrências vão para o painel como FONTES: falar cada trecho
            # em voz alta seria insuportável, mas ler na tela é útil.
            yield AssistantEvent(
                kind="sources",
                sources=[{"citation": f"{o.papel} · {o.para_json()['quando']}",
                          "file_name": "histórico", "source_path": o.sessao,
                          "page": -1, "section": "", "score": 0.0,
                          "text": o.conteudo} for o in achados],
                timings={"modo": "historico", "confident": 1.0},
            )
            if not achados:
                texto = f"Não achei nada sobre {arg} nas nossas conversas."
            else:
                plural = "s" if len(achados) != 1 else ""
                texto = (f"Achei {len(achados)} menção{plural or ''} a {arg}. "
                         f"A mais recente: {achados[0].conteudo[:120]}")

        yield AssistantEvent(
            kind="memoria", text=texto,
            sources=[f.para_json() for f in self.memoria.listar(limite=20)],
            timings={"acao": 1.0},
        )
        yield from self._responder_pronto(texto, t_inicio, 0.0, modo="memoria")

    def _executar_leitura(self, comando, pergunta: str,
                          t_inicio: float) -> Iterator[AssistantEvent]:
        """Busca de arquivos e leitura de tela."""
        nome, argumentos = comando
        yield AssistantEvent(kind="acao", text=nome,
                             sources=[{"argumentos": argumentos}],
                             timings={"iniciando": 1.0, "atalho": 1.0})
        r = self.ferramentas.executar(nome, argumentos)
        yield AssistantEvent(kind="acao_ok", text=r.get("texto", "")[:120],
                             timings={"ok": float(r.get("ok", False))})

        if not r.get("ok"):
            texto = r.get("texto", "não consegui fazer isso")
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="acao")
            return

        if nome == NOME_ARQUIVOS:
            yield AssistantEvent(kind="sources", sources=r.get("fontes", []),
                                 timings={"modo": "arquivos", "confident": 1.0})
            arquivos = r.get("arquivos", [])
            # Resposta FALADA: nomes, nunca caminhos. Ninguém quer ouvir
            # "C barra Users barra User barra Documents". A pasta vai só pelo
            # nome final ("em Documentos"), que é o que ajuda a achar.
            plural = "s" if len(arquivos) != 1 else ""
            # Underscore vira ESPAÇO antes de tudo. O limpador de fala trata
            # "_x_" como itálico de markdown e apaga os traços: o arquivo
            # "Guia_Atalhos_e_Teclado.pdf" chegava à Siri como
            # "GuiaAtalhoseTeclado.pdf", uma palavra só, impronunciável.
            for a in arquivos:
                a["nome"] = a["nome"].replace("_", " ")
            if self.modo_rapido:
                # Do celular não há painel para ver "os outros". Então diz-se
                # onde cada um está, e até cinco — é o que cabe numa resposta
                # falada sem virar lista de chamada.
                itens = [f"{a['nome']}, em {Path(a['pasta']).name}"
                         for a in arquivos[:5]]
                texto = f"Achei {len(arquivos)} arquivo{plural}: " + "; ".join(itens) + "."
            else:
                nomes = ", ".join(a["nome"] for a in arquivos[:3])
                texto = f"Achei {len(arquivos)} arquivo{plural}: {nomes}."
                if len(arquivos) > 3:
                    texto += " Os outros estão listados no painel."
                # "Encontra o meu currículo": abre a pasta com ele já
                # selecionado. Só ao PC — do celular ninguém o veria.
                if arquivos:
                    texto += self._controlo().selecionar_achado(arquivos[0].get("caminho", ""))
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="arquivos")
            return

        # ler_tela: o texto lido vira CONTEXTO e o modelo resume o que importa.
        yield AssistantEvent(kind="sources", sources=[],
                             timings={"modo": "tela", "confident": 1.0,
                                      "linhas": float(r.get("linhas", 0))})
        # "Resume esta página" / "o que diz este erro?": a pergunta ao modelo
        # leva a instrução do pedido; a memória guarda a fala como foi dita.
        from core.controlo_pc import pergunta_para_tela

        mensagens = build_messages_tela(pergunta_para_tela(pergunta), r.get("texto", ""),
                                        self.memory.recent(),
                                        fatos=self._fatos(pergunta))
        yield from self._gerar(mensagens, t_inicio, 0.0, modo="tela",
                               pergunta=pergunta)

    def _controlo(self):
        """O ControloPC, criado na primeira vez que é preciso."""
        if self.controlo_pc is None:
            from core.controlo_pc import ControloPC

            self.controlo_pc = ControloPC(seguranca=self.seguranca,
                                          ferramentas=self.ferramentas)
        return self.controlo_pc

    def _debugar_codigo(self, pergunta: str, t_inicio: float,
                        stop_flag: StopFlag = None) -> Iterator[AssistantEvent]:
        """Modo debug: lê o ficheiro aberto no VS Code/Cursor e EXPLICA.

        Nunca altera nem executa o código (ver core/debug_codigo.py). Fala
        só o RESUMO — que o modelo escreve primeiro, para a voz começar logo —
        e grava o relatório completo em data/debug.
        """
        import sys

        from adapters import editor
        from core import debug_codigo as dbg

        if not self.cfg.ferramentas.habilitadas or sys.platform != "win32":
            texto = ("Para analisar o código aberto no editor preciso do PC: aqui "
                     "não há VS Code nem Cursor. Peça de novo com o PC ligado.")
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="debug")
            return
        pode, motivo = self.seguranca.permite("debugar_codigo")
        if not pode:
            yield from self._responder_pronto(motivo, t_inicio, 0.0, modo="debug")
            return
        try:
            aberto = editor.localizar_arquivo_aberto()
            codigo, truncado = dbg.ler_codigo(aberto.caminho)
        except (editor.FalhaEditor, dbg.CodigoIlegivel) as exc:
            yield from self._responder_pronto(str(exc), t_inicio, 0.0, modo="debug")
            return

        yield AssistantEvent(kind="acao", text="debugar_codigo",
                             sources=[{"argumentos": {"arquivo": str(aberto.caminho),
                                                      "editor": aberto.editor}}],
                             timings={"iniciando": 1.0, "atalho": 1.0})
        verificacoes = dbg.verificar(aberto.caminho)
        trecho, primeira, ultima = dbg.trecho_numerado(
            codigo, [l for v in verificacoes for l in v.linhas])
        total = len(codigo.splitlines()) or 1
        mensagens = dbg.montar_mensagens(aberto.caminho, trecho, primeira, ultima,
                                         total, verificacoes, pergunta)
        yield AssistantEvent(kind="sources", sources=[],
                             timings={"modo": "debug", "confident": 1.0})

        separador = dbg.SeparadorResumo()
        fatiador = SentenceStreamer()
        falado: List[str] = []
        ttft = None
        interrompido = False

        def falar(frases) -> Iterator[AssistantEvent]:
            for frase in frases:
                limpa = limpar_para_fala(frase)
                if limpa and len(falado) < dbg.MAX_FRASES_FALADAS:
                    falado.append(limpa)
                    yield AssistantEvent(kind="sentence", text=limpa)

        limite_antes = getattr(self.llm, "limite_tokens", 0)
        self.llm.limite_tokens = dbg.LIMITE_TOKENS_RELATORIO
        gerador = self.llm.stream(mensagens, stop_flag=stop_flag)
        try:
            for token in gerador:
                if ttft is None:
                    ttft = (time.perf_counter() - t_inicio) * 1000
                novo = separador.push(token)
                if novo and len(falado) < dbg.MAX_FRASES_FALADAS:
                    yield AssistantEvent(kind="token", text=novo)
                    yield from falar(fatiador.push(novo))
                if stop_flag is not None and stop_flag():
                    interrompido = True
                    break
        except Exception as exc:
            yield AssistantEvent(kind="error", text=f"{type(exc).__name__}: {exc}")
            return
        finally:
            gerador.close()
            self.llm.limite_tokens = limite_antes

        resto = separador.fechar()
        if resto and len(falado) < dbg.MAX_FRASES_FALADAS:
            yield AssistantEvent(kind="token", text=resto)
            yield from falar(fatiador.push(resto))
        final = fatiador.flush()
        if final:
            yield from falar([final])

        notas = []
        if truncado:
            notas.append("o arquivo passa de 1 MB; só o início foi lido.")
        if (primeira, ultima) != (1, total):
            notas.append(f"o modelo viu só as linhas {primeira} a {ultima} de {total}.")
        try:
            destino = dbg.gravar_relatorio(
                dbg.pasta_relatorios(self.cfg.paths.database.parent), aberto.caminho,
                separador.resumo or " ".join(falado), separador.relatorio,
                verificacoes, pergunta, editor=aberto.editor,
                trecho_parcial=" ".join(notas), interrompido=interrompido)
        except OSError:
            destino = None

        if not falado:
            aviso = "Não consegui analisar o código agora."
        elif destino is None:
            aviso = "Não consegui gravar o relatório completo."
        elif not self.modo_rapido and dbg.abrir_no_bloco(destino):
            aviso = "Abri o relatório completo, com a correção sugerida, no Bloco de notas."
        else:
            # Pela Siri a pessoa não está ao PC: abrir uma janela lá não serve.
            aviso = "O relatório completo, com a correção sugerida, ficou na pasta debug do JARVIS."
        if destino is not None:
            yield AssistantEvent(kind="acao_ok", text=str(destino),
                                 timings={"ok": 1.0},
                                 sources=[{"relatorio": str(destino)}])
        if not interrompido:
            yield AssistantEvent(kind="token", text=" " + aviso)
            yield AssistantEvent(kind="sentence", text=aviso)
        resposta = " ".join(falado + ([aviso] if not interrompido else []))
        self.memory.add("user", pergunta)
        self.memory.add("assistant", resposta)
        yield AssistantEvent(
            kind="done", text=resposta,
            timings={"retrieval_ms": 0.0,
                     "ttft_ms": round(ttft or 0.0, 1),
                     "total_ms": round((time.perf_counter() - t_inicio) * 1000, 1),
                     "interrompido": float(interrompido),
                     "modo": "debug"})

    def _gerar(self, mensagens, t_inicio: float, t_retrieval: float,
               modo: str, pergunta: str, stop_flag: StopFlag = None
               ) -> Iterator[AssistantEvent]:
        """Streaming do LLM com o contexto ja montado.

        Compartilhado por tela, arquivos e web: depois que as mensagens estao
        prontas, o fluxo de geracao e sempre o mesmo, e ter tres copias dele
        seria tres lugares para esquecer de fechar o gerador no barge-in.
        """
        fatiador = SentenceStreamer()
        resposta = ""
        ttft = None
        gerador = self.llm.stream(mensagens, stop_flag=stop_flag)
        try:
            for token in gerador:
                if ttft is None:
                    ttft = (time.perf_counter() - t_inicio) * 1000
                resposta += token
                yield AssistantEvent(kind="token", text=token)
                for frase in fatiador.push(token):
                    limpa = limpar_para_fala(frase)
                    if limpa:
                        yield AssistantEvent(kind="sentence", text=limpa)
                if stop_flag is not None and stop_flag():
                    break
        except Exception as exc:
            yield AssistantEvent(kind="error", text=f"{type(exc).__name__}: {exc}")
            return
        finally:
            gerador.close()

        resto = fatiador.flush()
        if resto:
            limpa = limpar_para_fala(resto)
            if limpa:
                yield AssistantEvent(kind="sentence", text=limpa)

        if resposta.strip():
            self.memory.add("user", pergunta)
            self.memory.add("assistant", resposta.strip())
        yield AssistantEvent(
            kind="done", text=resposta.strip(),
            timings={"retrieval_ms": round(t_retrieval, 1),
                     "ttft_ms": round(ttft or 0.0, 1),
                     "total_ms": round((time.perf_counter() - t_inicio) * 1000, 1),
                     "modo": modo},
        )

    def ask(self, question: str, stop_flag: StopFlag = None) -> Iterator[AssistantEvent]:
        """O turno inteiro (ver `_ask`), anotando o que "isto" passa a ser.

        Embrulho e não uma linha em cada `return` de `_ask`: são dezenas de
        saídas, e "manda isto para o telemóvel" tem de valer depois de
        QUALQUER uma delas — a hora, uma conta, uma resposta do modelo.
        """
        from adapters.tools import ultima_url_aberta

        if self.telemovel is None:
            self.telemovel = ParaOTelemovel()
        _, n_antes = ultima_url_aberta()
        for ev in self._ask(question, stop_flag):
            if ev.kind == "done" and ev.timings.get("modo") != "telemovel":
                url, n = ultima_url_aberta()
                self.telemovel.anotar_turno(ev.text, url if n != n_antes else "")
            yield ev

    def _ask(self, question: str, stop_flag: StopFlag = None) -> Iterator[AssistantEvent]:
        t_inicio = time.perf_counter()
        historico = self.memory.recent()
        if self.modo_rapido:
            # Pelo celular, só a ÚLTIMA troca, e curta. A janela de histórico
            # DESLIZA — ao entrar uma troca nova, a mais velha sai —, e isso
            # muda o início do histórico a cada pergunta: o Ollama tem de o
            # reler. Medido no CPU da VPS: 62 tokens/s para texto novo, e a
            # Siri dá ~8 s — cabem ~300 tokens novos por pergunta, e 12
            # mensagens de histórico eram ~10 s sozinhas. Cada Siri costuma
            # ser uma pergunta isolada; a última troca basta para "e a de
            # Portugal?".
            historico = [(papel, texto[:300]) for papel, texto in historico[-2:]]
            # E nem essa, se a pergunta não depende dela. A troca anterior fica
            # ANTES da parte nova do prompt e muda a cada pergunta: são ~180
            # tokens relidos (~3 s no CPU da VPS) para "quem pintou a Mona
            # Lisa?", que não tem nada a ver com a pergunta de antes.
            if not parece_continuacao(question):
                historico = []
        # Teto de resposta no modo rápido: duas frases cabem com folga; mais
        # do que isto é o modelo a alongar-se e a segurar a VPS.
        self.llm.limite_tokens = LIMITE_TOKENS_RAPIDO if self.modo_rapido else 0

        # CHAMAR O JARVIS PELO NOME NÃO PODE ANULAR A ORDEM.
        #
        # Falha relatada em uso: "Jarvis, modo aula" não ativava nada. Todos os
        # detectores ancoram no início da frase (`^`), então o vocativo empurra
        # o comando para fora do casamento — "modo aula" funcionava, "Jarvis,
        # modo aula" não. E chamar pelo nome é justamente o mais natural de
        # fazer em voz alta.
        #
        # A correção é UMA, aqui, e não um `(?:jarvis)?` colado em cada regex:
        # os detectores continuam simples e qualquer um novo já nasce imune.
        # `question` segue intacta para o LLM, a memória e o RAG; só o texto
        # que alimenta os detectores perde o vocativo.
        ordem = remover_vocativo(question)

        # --- 0. ATALHO DE COMANDO, ANTES DE QUALQUER BUSCA ------------------
        # Uma ORDEM não é uma pergunta e não deve ser procurada nos documentos.
        # Falha real que motivou isto: "Abre o navegador" foi casado pela busca
        # vetorial com o documento institucional do usuário, o portão aprovou, o
        # fluxo entrou no modo DOCUMENTOS — onde ferramentas nem são oferecidas
        # — e o assistente respondeu "abro o navegador, segundo o contrato de
        # locação", citando um arquivo inexistente. O navegador nunca abriu.
        # --- 0a. ORDENS DE MODO (segurança e janelas) ----------------------
        # Vêm antes de tudo e NÃO passam pelo LLM. "Liberar edição" é decisão
        # de segurança; depender do modelo interpretar seria o oposto do que
        # o gerenciador de segurança existe para garantir.
        if self.seguranca.aguardando_confirmacao:
            liberou, resposta = self.seguranca.confirmar(ordem)
            yield AssistantEvent(kind="seguranca", text=resposta,
                                 timings={"nivel_ok": float(liberou)},
                                 sources=[self.seguranca.para_json()])
            yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="acao")
            return

        # --- 0-zero. LEMBRETE VINDO DO RELÓGIO ------------------------------
        # O agendador dispara "lembrete: ligar pro João" na hora marcada. Isso
        # não é pergunta: é para ser DITO, e passar por RAG ou LLM só poderia
        # estragar ("não encontrei 'ligar pro João' nos seus documentos").
        if question.lower().startswith("lembrete:"):
            texto = "Lembrete: " + question.split(":", 1)[1].strip()
            yield AssistantEvent(kind="agenda", text=texto, timings={"disparo": 1.0})
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="agenda")
            return
        # O aviso do fim de um trabalho do agente de código, pela mesma fila e
        # pela mesma voz dos outros turnos: é para ser DITO tal e qual.
        if question.startswith(PREFIXO_AVISO_AGENTE):
            texto = question[len(PREFIXO_AVISO_AGENTE):].strip()
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="agente")
            return

        # --- 0a-ante. DITADO: a fala vira TECLADO, não pergunta ------------
        # Vem antes de todo o resto porque, ditando, nada mais é comando: se
        # "abre o Chrome" fosse interpretado aqui, ditar um texto que menciona
        # o Chrome abriria o navegador no meio da frase. A ÚNICA coisa que o
        # ditado escuta é a ordem de parar.
        if self.ditando:
            yield from self._digitar_fala(question, ordem, t_inicio)
            return

        # --- 0a-ante¹. FAIXA DO TELEPONTO ABERTA: a fala é a leitura -------
        # Como no ditado: quem lê o guião não está a falar com o JARVIS, e
        # só "para o teleponto" é ordem. Pela Siri (modo rápido) não: o
        # pedido vem do telemóvel, não da leitura.
        faixa = self.teleponto_faixa
        if faixa is not None and faixa.ativa and not self.modo_rapido:
            if teleponto.detectar(ordem) != "parar":
                faixa.ouvir(question)
                yield AssistantEvent(kind="done", text="",
                                     timings={"modo": "teleponto", "silencioso": 1.0})
                return

        # --- 0a-ante². MENSAGEM A MEIO: a fala é o texto, ou o "sim" --------
        # Logo depois do ditado e antes de todo o resto, pelo mesmo motivo:
        # "que horas você chega?" ditado como mensagem não pode ser respondido
        # pelo relógio — é o texto do recado.
        if self.mensageiro is not None and self.mensageiro.aguardando:
            yield from self._mensagem(self.mensageiro.continuar(ordem), t_inicio)
            return
        # "Há 2 parecidos: … Qual deles?" — o "o segundo" é a resposta, e não
        # pode ir parar a nenhum outro detetor pelo caminho.
        if self.acoes_ecra is not None and self.acoes_ecra.aguardando:
            resposta = self.acoes_ecra.responder(ordem)
            if resposta is not None:
                yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="ecra")
                return
        # "Vou correr no PC: rm … Confirma?" — o "sim" é dele.
        if self.ordens_pc is not None and self.ordens_pc.aguardando:
            resposta = self.ordens_pc.responder(ordem)
            if resposta is not None:
                yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="ordens_pc")
                return

        # --- 0a-ante²-bom. "JARVIS, BOM DIA" DE MANHÃ: o resumo do dia -----
        # Depois do ditado e das mensagens a meio (lá o "bom dia" é texto) e
        # antes de tudo o resto. Só a primeira vez da manhã (core/bom_dia.py);
        # depois, segue como cumprimento para o modelo, como sempre.
        if self._bom_dia_pendente(question, ordem):
            yield from self._resumo_do_dia(t_inicio, bom_dia=True)
            return

        # --- 0a-ante²-bis. ROTINAS, MODO AGENTE, FOCO, NOTAS, HÁBITOS ------
        # Antes das mensagens, do agente de código e da memória: "trata
        # disto: …" é um plano, não um recado; "anota que…" é nota e "apaga o
        # meu histórico" é privacidade, não "esquece…". A ordem entre eles
        # mora em core/organizador.py. Em aula, só dirigido pelo nome.
        if self.organizador is not None and not (
                self.aula is not None and self.aula.ativa and ordem == question):
            eventos = self.organizador.tratar(self, ordem, stop_flag)
            if eventos is not None:
                yield from eventos
                return

        if self.mensageiro is not None:
            # Em aula, só se for dirigido pelo nome: "vou mandar mensagem para
            # o Tiago" dito à turma não é um pedido.
            em_aula_sem_nome = (self.aula is not None and self.aula.ativa
                                and ordem == question)
            cmd_msg = None if em_aula_sem_nome else detectar_mensagem(ordem)
            if cmd_msg is not None:
                pode, motivo = self.seguranca.permite("enviar_mensagem")
                if not pode:
                    yield from self._mensagem(motivo, t_inicio)
                elif cmd_msg[0] == "guardar":
                    yield from self._mensagem(
                        self.mensageiro.guardar(cmd_msg[1], cmd_msg[2]), t_inicio)
                else:
                    yield from self._mensagem(
                        self.mensageiro.iniciar(cmd_msg[1], cmd_msg[2]), t_inicio)
                return

        # --- 0a-ante³⁻. ORDENS AO PC POR ESCRITO (core/ordens_pc.py) --------
        # "corre: git status", "cria um projeto: …", "cria o ficheiro ~/x.sh
        # que …". Antes do agente de código: neste Linux ele está desligado
        # (era só Windows) e os pedidos de site/app dele vêm parar aqui.
        if self.ordens_pc is not None and not (
                self.aula is not None and self.aula.ativa and ordem == question):
            resposta = self.ordens_pc.tratar(ordem, origem=self.origem_turno)
            if resposta is not None:
                yield AssistantEvent(kind="acao", text="ordens_pc",
                                     sources=[{"argumentos": {"pedido": ordem[:200]}}])
                yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="ordens_pc")
                return

        # --- 0a-ante³. AGENTE DE CÓDIGO: "cria um site…", "corrige o bug" ---
        # Antes da memória, do debug e da leitura de arquivos: o "sim" de um
        # "Confirma?" pendente é dele, e "corrige o erro deste código" não é
        # para analisar, é para corrigir. Toda a lógica mora no módulo.
        if self.agente_codigo is not None and not (
                self.aula is not None and self.aula.ativa and ordem == question):
            resposta = self.agente_codigo.tratar(ordem, pelo_pc=not self.modo_rapido)
            if resposta is not None:
                yield AssistantEvent(kind="acao", text="agente_codigo",
                                     sources=[{"argumentos": {"pedido": ordem}}])
                yield from self._responder_pronto(
                    resposta, t_inicio, 0.0, modo="agente",
                    gravar_memoria=(question, resposta))
                return

        # --- 0a-bis⁻¹. TESTES E TRABALHOS (core/avaliacoes.py, 11/11) -------
        # Antes das listas ("marca o teste de Matemática como feito" casava o
        # "marca X como feito" delas), da memória ("esquece o teste de…",
        # "lembra-me que tenho teste…") e do relógio ("que dia é o teste?").
        # Depois das mensagens: "manda ao pai que tenho teste" é um recado.
        # O detetor já cede aos lembretes com hora. Em aula, só pelo nome.
        aula = getattr(self, "aula", None)
        if not (aula is not None and aula.ativa and ordem == question):
            from core import avaliacoes

            pedido_aval = avaliacoes.detectar(ordem)
            if pedido_aval is not None:
                texto = avaliacoes.responder(pedido_aval, self._avaliacoes())
                yield AssistantEvent(kind="acao", text="avaliacoes",
                                     sources=[{"argumentos": {"acao": pedido_aval["acao"],
                                                              "tipo": pedido_aval["tipo"]}}])
                yield from self._responder_pronto(texto, t_inicio, 0.0, modo="avaliacoes")
                return

        # --- 0a-bis⁰. LISTAS, ESCREVER E TELEPONTO ------------------------
        # Antes da memória: "anota leite na lista" casaria o "anota" de
        # lembrar. Em aula, só dirigido pelo nome, como as mensagens.
        aula = getattr(self, "aula", None)
        if not (aula is not None and aula.ativa and ordem == question):
            pedido_lista = listas_voz.detectar(ordem)
            if pedido_lista is not None:
                texto = listas_voz.executar(pedido_lista, self.memoria)
                yield AssistantEvent(kind="acao", text="lista",
                                     sources=[{"argumentos": {"acao": pedido_lista.acao,
                                                              "lista": pedido_lista.lista}}])
                yield from self._responder_pronto(texto, t_inicio, 0.0, modo="lista")
                return
            pedido_escrita = modo_escrever.detectar(ordem)
            if pedido_escrita is not None:
                yield from self._escrever(pedido_escrita, t_inicio)
                return
            literal = modo_escrever.detectar_digitar(ordem)
            if literal is not None:
                pode, motivo = self.seguranca.permite("controlar_pc")
                texto = modo_escrever.digitar(self.teclado, literal) if pode else motivo
                yield AssistantEvent(kind="acao", text="digitar",
                                     sources=[{"argumentos": {"texto": literal}}])
                yield from self._responder_pronto(texto, t_inicio, 0.0, modo="digitar")
                return
            ordem_tp = teleponto.detectar(ordem)
            if ordem_tp is not None:
                if self.teleponto_faixa is None:
                    self.teleponto_faixa = teleponto.Faixa()
                texto = teleponto.executar(ordem_tp, self.teleponto_faixa,
                                           microfone=not self.modo_rapido)
                yield AssistantEvent(kind="acao", text="teleponto",
                                     sources=[{"argumentos": {"ordem": ordem_tp}}])
                yield from self._responder_pronto(texto, t_inicio, 0.0, modo="teleponto")
                return

        # --- 0a-bis. MEMÓRIA: lembrar, esquecer, procurar no histórico -----
        # Também não passa pelo LLM. "Lembre que X" é uma escrita no banco,
        # não uma pergunta; deixar o modelo decidir se guarda seria abrir a
        # porta exata que a memória permanente foi feita para manter fechada.
        if self.memoria is not None:
            cmd_mem = detectar_memoria(ordem)
            if cmd_mem is not None:
                yield from self._executar_memoria(cmd_mem, t_inicio)
                return

        # --- 0a-bis². AGENDAR: "me lembre às 15 de…", "todo dia às 8…" -------
        if self.agendador is not None:
            ag = detectar_agendamento(ordem)
            if ag is not None:
                yield from self._executar_agendamento(ag, t_inicio)
                return

        # --- 0a-bis³. PARA O TELEMÓVEL DO DONO ("manda a rota para…") ------
        # Depois das mensagens (que já recusam o "meu telemóvel" como
        # contacto) e da agenda ("às 8 manda-me o resumo" tem hora, logo tem
        # dono). Em aula, só dirigido pelo nome, como as mensagens.
        aula = getattr(self, "aula", None)
        if not (aula is not None and aula.ativa and ordem == question):
            pedido_tel = detectar_telemovel(ordem)
            if pedido_tel is not None:
                yield from self._mandar_para_o_telemovel(pedido_tel, t_inicio)
                return

        # --- 0a-ter. HORA E DATA: do relógio, nunca do modelo -------------
        # Antes de tudo que possa envolver o modelo. Uma hora errada é o erro
        # mais visível que um assistente de voz pode cometer, e o modelo já o
        # cometeu aqui, copiando do histórico uma hora de ontem.
        tipo_relogio = relogio.detectar(ordem)
        if tipo_relogio is not None:
            texto = relogio.responder(tipo_relogio)
            yield from self._responder_pronto(texto, t_inicio, 0.0, modo="relogio")
            return
        # --- 0a-ter². HORÁRIO DAS AULAS: da tabela (horario.yaml), sem modelo
        from core import horario

        # --- 0a-ter³. A ROUPA: do Guarda-Roupa do dono, nunca do modelo ----
        # Antes do horário: "o que visto para as aulas?" é o look, não a lista.
        from core import look_do_dia

        pedido_look = look_do_dia.detectar(ordem)
        if pedido_look is not None:
            if pedido_look.get("evento") or pedido_look.get("outra"):
                # Um look novo leva uns 5 s a escolher: não ficar mudo.
                yield AssistantEvent(kind="sentence", text="Deixa eu ver o seu guarda-roupa.")
            yield from self._responder_pronto(look_do_dia.responder(pedido_look, self),
                                              t_inicio, 0.0, modo="look")
            return

        pedido_aulas = horario.detectar(ordem)
        if pedido_aulas is not None:
            yield from self._responder_pronto(horario.responder(pedido_aulas), t_inicio,
                                              0.0, modo="horario")
            return

        # --- 0a-ter-bis. CONTAS: do cálculo, nunca do modelo ---------------
        # "37 vezes 12" saiu "quatro百 quarenta e quatro" (ver core/calculo.py).
        conta = calculo.responder(ordem)
        if conta is not None:
            yield from self._responder_pronto(conta, t_inicio, 0.0, modo="calculo")
            return

        # --- 0a-quater. APARELHOS DA CASA ("liga a TV") --------------------
        # Antes de modo, aula e catálogo de apps: "abre a Netflix NA TV" tem
        # de ganhar de "abre a Netflix", que abriria no computador. Depois de
        # memória e agenda porque "lembre de desligar a TV às 23" é lembrete,
        # não ordem — quem tem hora tem dono, e o dono é o agendador.
        if self.dispositivos is not None and self.dispositivos.nomes:
            acao = detectar_dispositivo(ordem, self.dispositivos.nomes)
            if acao is not None:
                yield from self._executar_dispositivo(acao, t_inicio)
                return

        modo_cmd = detectar_modo_na_fala(ordem)
        if modo_cmd is not None:
            yield from self._executar_modo(modo_cmd, t_inicio)
            return

        # --- 0a-quater². CONTROLO DO PC ("um pouco mais alto", "próxima") --
        # Depois da TV (que é dona do "volume da TV") e das ordens de modo
        # ("bloqueia" sozinho é o modo seguro); antes do perfil, do debug e
        # do RAG. Só com ferramentas: na VPS, pedido_do_pc já recusou.
        # Em aula, só dirigido pelo nome, como as mensagens.
        if self.ferramentas is not None and not (
                self.aula is not None and self.aula.ativa and ordem == question):
            # MODO JOGO e abrir um jogo do Roblox (core/jogo.py, 24/10). Antes
            # do controlo do PC: com o jogo à frente, "para" e "acelera" são
            # do carro, não da música.
            from core import jogo as modo_jogo

            if self.modo_jogo is None:
                self.modo_jogo = modo_jogo.ModoJogo()
            resposta = self.modo_jogo.tratar(ordem)
            if resposta is None:
                resposta = modo_jogo.tratar_abrir(ordem)
            if resposta is not None:
                pode, motivo = self.seguranca.permite("controlar_pc")
                if not pode:
                    self.modo_jogo.ligado = False
                    resposta = motivo
                yield AssistantEvent(kind="acao", text="jogo",
                                     sources=[{"argumentos": {"pedido": ordem}}],
                                     timings={"iniciando": 1.0, "atalho": 1.0})
                # No registo: o que se pediu e o que se fez (24/10: "o carro
                # não anda" — sem isto não se sabia se a tecla chegou a sair).
                yield AssistantEvent(kind="log", text=f"modo jogo: \"{ordem[:40]}\" → {resposta[:60]}")
                yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="jogo")
                return
            resposta = self._controlo().tratar(ordem)
            if resposta is not None:
                yield AssistantEvent(kind="acao", text="controlo_pc",
                                     sources=[{"argumentos": {"pedido": ordem}}],
                                     timings={"iniciando": 1.0, "atalho": 1.0})
                yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="controlo_pc")
                return
            # "pesquisar lo-fi no YouTube", "abrir um novo Google Doc"
            # (core/web_rapida.py, 25/11): um URL de lista fechada, sem LLM.
            from core import web_rapida

            resposta = web_rapida.tratar(ordem, abrir=self._abrir_web)
            if resposta is not None:
                yield AssistantEvent(kind="acao", text="web",
                                     sources=[{"argumentos": {"pedido": ordem}}],
                                     timings={"iniciando": 1.0, "atalho": 1.0})
                yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="web")
                return
            # "põe lo-fi no Spotify", "toca Calema" (core/musica.py, 23/10):
            # depois do controlo do PC, que é dono de "toca a próxima".
            from core import musica

            pedido_musica = musica.detectar(ordem)
            if pedido_musica is not None:
                pode, motivo = self.seguranca.permite("controlar_pc")
                if not pode:
                    yield from self._responder_pronto(motivo, t_inicio, 0.0, modo="negada")
                    return
                yield AssistantEvent(kind="acao", text="musica",
                                     sources=[{"argumentos": {"pedido": pedido_musica[0]}}],
                                     timings={"iniciando": 1.0, "atalho": 1.0})
                resposta = musica.tocar(pedido_musica[0], so_procurar=not pedido_musica[1])
                yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="musica")
                return
            # Treinador de jogos (core/treinador_jogos.py, 24/10): "como faço
            # drift?" com o Roblox aberto → as teclas DESTE jogo, da internet.
            # Explica, não joga: carregar nas teclas por ele foi recusado.
            from core import treinador_jogos

            pergunta_jogo = treinador_jogos.detectar(ordem, treinador_jogos.roblox_aberto())
            if pergunta_jogo is not None:
                jogo = treinador_jogos.jogo_atual(pergunta=pergunta_jogo)
                if not self.modo_rapido:
                    yield AssistantEvent(kind="sentence", text="Deixa-me ver as dicas desse jogo.")
                try:
                    from core.bom_dia import nome_do_dono

                    dono = nome_do_dono(self.memoria)
                except Exception:
                    dono = ""
                resposta = treinador_jogos.responder(pergunta_jogo, self.llm, jogo, dono)
                yield AssistantEvent(kind="acao", text="treinador_jogos",
                                     sources=[{"jogo": getattr(jogo, "nome", "") or "Roblox"}],
                                     timings={"iniciando": 1.0})
                yield from self._responder_pronto(resposta, t_inicio, 0.0, modo="treinador")
                return

        # --- 0a-ter. PERFIL (Trabalho / Casa / Estudos) --------------------
        # Depois das ordens de modo de propósito: "modo aula" e "modo seguro"
        # já têm dono, e quem chega primeiro ganha.
        if self.perfis is not None:
            cmd_perfil = detectar_perfil(ordem)
            if cmd_perfil is not None:
                yield from self._executar_perfil(cmd_perfil, t_inicio)
                return

        # --- 0b. MODO AULA: a fala vira análise, não pergunta --------------
        # Só o que for dirigido ao assistente pelo nome vira pergunta; o resto
        # da aula alimenta o detector de menções e a fila de sugestões.
        if self.aula.ativa:
            dirigida = ordem != question
            novas = self.aula.processar(question)
            # As que nasceram de um pedido explícito ("vamos abrir o X") abrem
            # agora, sem cartão. A aula DECIDE, o orquestrador AGE: manter a
            # execução aqui é o que deixa `core/aula.py` sem depender de
            # ferramentas, catálogo ou segurança.
            for s in novas:
                if s.automatica:
                    yield from self._abrir_da_aula(s)
            if novas:
                yield AssistantEvent(
                    kind="aula_sugestoes",
                    sources=[s.para_json() for s in novas],
                    timings={"total": float(len(novas))},
                )
            if not dirigida:
                yield AssistantEvent(kind="done", text="",
                                     timings={"modo": "aula", "silencioso": 1.0})
                return
            # Dirigida a ele: responde, mas o loop de voz não vai falar.

        # --- 0c-ante⁰. NO ECRÃ: clicar, apontar, reescrever a seleção -------
        # Antes do debug e da leitura de arquivos: "onde está o botão
        # exportar?" casaria lá como busca de ficheiro. Lógica nos módulos.
        resposta_ecra = self._no_ecra(ordem)
        if resposta_ecra is not None:
            yield from self._responder_pronto(resposta_ecra, t_inicio, 0.0, modo="ecra")
            return

        # --- 0c-ante. MODO DEBUG: "debuga este código" ---------------------
        # Antes da leitura de arquivos: "onde está o bug?" também casa na
        # busca ("onde está <termo>"), e procurar um ficheiro chamado "bug"
        # não é o que se pediu. Fora do `if self.ferramentas`: no modo
        # servidor o pedido tem de ser reconhecido para dizer que é do PC.
        if detectar_debug(ordem):
            yield from self._debugar_codigo(question, t_inicio, stop_flag)
            return

        # --- 0c. LEITURA DO PC: arquivos e tela ----------------------------
        # "acha o PDF de ontem" e "o que tem na tela" sao ordens diretas, nao
        # perguntas sobre o acervo. Mesmo motivo dos outros atalhos: procurar
        # essas frases dentro dos documentos nao faz sentido nenhum.
        if self.ferramentas is not None:
            leitura = detectar_arquivo_ou_tela(ordem, self.cfg.ferramentas)
            if leitura is not None:
                yield from self._executar_leitura(leitura, question, t_inicio)
                return

        # --- 0d. COMANDO NOMEADO ("roda o backup") -------------------------
        # Só dispara se o nome existir no catálogo do config, e o portão de
        # segurança ainda cobra nível de EDIÇÃO antes de qualquer execução.
        if self.ferramentas is not None:
            cmd = detectar_comando(ordem, self.cfg.ferramentas)
            if cmd is not None:
                nome, argumentos = cmd
                yield AssistantEvent(kind="acao", text=nome,
                                     sources=[{"argumentos": argumentos}],
                                     timings={"iniciando": 1.0, "atalho": 1.0})
                r = self.ferramentas.executar(nome, argumentos)
                yield AssistantEvent(kind="acao_ok", text=r.get("texto", ""),
                                     timings={"ok": float(r.get("ok", False))},
                                     sources=[{"saida": r.get("saida", "")}])
                yield from self._responder_pronto(
                    r.get("texto", "não consegui rodar isso"),
                    t_inicio, 0.0, modo="comando")
                return

        atalho = (detectar_atalho(ordem, self.cfg.ferramentas)
                  if self.ferramentas is not None else None)

        if atalho and atalho[0] == NOME_ABRIR:
            nome, argumentos = atalho
            yield AssistantEvent(kind="acao", text=nome,
                                 sources=[{"argumentos": argumentos}],
                                 timings={"iniciando": 1.0, "atalho": 1.0})
            r = self.ferramentas.executar(nome, argumentos)
            frase = r["texto"] if r["ok"] else f"Não consegui abrir. {r['texto']}"
            yield AssistantEvent(kind="acao_ok", text=frase,
                                 timings={"ok": float(r["ok"])})
            yield from self._responder_pronto(frase, t_inicio, 0.0, modo="acao")
            return

        # --- 0z. CAMADA 1: ordem que a camada 0 não apanhou -----------------
        # (core/router/classificador.py, 25/11). Uma ordem nunca chega ao LLM
        # de conversa, que respondia "volume ajustado" sem ajustar nada.
        if atalho is None:
            resposta_c1 = self._camada1(ordem)
            if resposta_c1 is not None:
                yield from self._responder_pronto(resposta_c1, t_inicio, 0.0, modo="camada1")
                return

        # --- 1. Recuperação ------------------------------------------------
        adiantada = None
        if atalho and atalho[0] == NOME_BUSCA:
            # "pesquise na internet sobre X" é explícito: não faz sentido
            # gastar 300 ms procurando nos documentos antes de obedecer.
            resultado = RetrievalResult(query=question, chunks=[], confident=False)
            t_retrieval = (time.perf_counter() - t_inicio) * 1000
        elif e_bate_papo(question):
            # Cortesia pura: o portão diria "sem contexto" de qualquer jeito,
            # só que ~0,7 s mais tarde. Ver PADRAO_BATE_PAPO em core/tools.py.
            resultado = RetrievalResult(query=question, chunks=[], confident=False)
            t_retrieval = (time.perf_counter() - t_inicio) * 1000
        else:
            consulta = build_search_query(question, historico)
            # 27/10: a decisão do modelo já vai a caminho da GPU enquanto o
            # CPU procura nos documentos (~0,7 s que se sobrepõem).
            adiantada = self._adiantar_decisao(question, historico, stop_flag)
            try:
                resultado = self.retriever.retrieve(consulta)
            except BaseException:
                if adiantada is not None:
                    adiantada.cancelar()
                raise
            t_retrieval = (time.perf_counter() - t_inicio) * 1000
            if adiantada is not None and resultado.has_context:
                adiantada.cancelar()        # há documentos: a resposta é outra
                adiantada = None

        yield AssistantEvent(
            kind="sources",
            sources=[
                {
                    "citation": c.citation,
                    "file_name": c.file_name,
                    "source_path": c.source_path,
                    "page": c.page,
                    "section": c.section,
                    "score": round(c.rerank_score, 3),
                    "text": c.text,
                }
                for c in resultado.chunks
            ],
            timings={
                "retrieval_ms": round(t_retrieval, 1),
                "confident": float(resultado.confident),
                "best_score": round(resultado.best_score or 0.0, 3),
                # Onde foi o tempo da busca, e se a decisão foi adiantada
                # (27/10: sem isto não se via porque uma pergunta demorava 3 s).
                "adiantada": float(adiantada is not None),
                **{f"busca_{k}_ms": v for k, v in getattr(resultado, "partes", {}).items()},
                # "documentos" = ancorado no acervo; "conversa" = conhecimento
                # próprio do modelo. A UI usa isso para deixar a procedência
                # visível, em vez de o usuário ter de adivinhar.
                "modo": "documentos" if resultado.has_context else "conversa",
            },
        )

        if stop_flag is not None and stop_flag():
            if adiantada is not None:
                adiantada.cancelar()
            return

        # --- 1b. MODO DE RESPOSTA ------------------------------------------
        # Com contexto -> resposta ancorada nos arquivos, com citação.
        # Sem contexto -> conversa normal, usando conhecimento próprio, mas com
        # prompt que PROÍBE atribuir a informação aos documentos do usuário. A
        # separação dos prompts é o que impede o modelo de dizer "segundo seus
        # arquivos" sobre algo que ele inventou.
        #
        # `responder_sem_contexto: false` volta ao modo estrito (recusa fixa,
        # sem sequer chamar o LLM) para quem quiser um assistente que só fale
        # sobre o próprio acervo.
        if not resultado.has_context and not self.cfg.retrieval.responder_sem_contexto:
            recusa = RECUSA_SEM_CONTEXTO
            yield AssistantEvent(kind="token", text=recusa)
            yield AssistantEvent(kind="sentence", text=recusa)
            yield AssistantEvent(
                kind="done", text=recusa,
                timings={
                    "retrieval_ms": round(t_retrieval, 1),
                    "ttft_ms": round(t_retrieval, 1),
                    "total_ms": round((time.perf_counter() - t_inicio) * 1000, 1),
                    "sem_contexto": 1.0,
                },
            )
            return

        # O ditado da Siri traz cortesia antes da pergunta, e o modelo pequeno
        # da VPS perde-se nela (ver tools.sem_cortesia). SÓ AQUI, à porta do
        # modelo: ditado e mensagens já passaram e escrevem a fala tal e qual.
        if self.modo_rapido:
            question = sem_cortesia(question)
            if historico and PEDE_CONTINUACAO.match(question):
                question = PEDIDO_PARA_CONTINUAR
        if adiantada is not None:
            mensagens = adiantada.mensagens     # o mesmo prompt, já montado
        else:
            mensagens = self._montar_mensagens(question, resultado, historico)
        modo = "documentos" if resultado.has_context else "conversa"

        # --- 1c. FERRAMENTAS: internet e abertura de programas --------------
        # Só entra aqui quando os documentos do usuário não responderam. Uma
        # pergunta sobre o acervo dele nunca paga o pedágio da decisão de
        # ferramenta (~1 s), o que preserva a latência do caso mais comum.
        if not resultado.has_context and self.ferramentas is not None:
            if adiantada is not None:
                msgs_decisao, defs = adiantada.msgs_decisao, adiantada.defs
            else:
                msgs_decisao, defs = self._montar_decisao(question, mensagens)
            if msgs_decisao is not None:
                try:
                    if atalho and atalho[0] == NOME_BUSCA:
                        if adiantada is not None:
                            adiantada.cancelar()
                        # Ordem explícita: pula a inferência de decisão (~1 s).
                        decisao = {"texto": "",
                                   "chamadas": [{"nome": atalho[0],
                                                 "argumentos": atalho[1]}]}
                    elif getattr(self.llm, "decidir_stream", None) is not None:
                        decisao = yield from self._decidir_falando(
                            msgs_decisao, defs, question, t_inicio,
                            t_retrieval, stop_flag,
                            gerador=adiantada.eventos() if adiantada is not None else None,
                            adiantada=adiantada)
                        adiantada = None
                        if decisao.get("respondeu"):
                            return
                    else:
                        decisao = self.llm.decidir(msgs_decisao, defs)
                except Exception as exc:
                    # Ferramenta indisponível não pode calar o assistente:
                    # cai para conversa normal e segue o fluxo.
                    yield AssistantEvent(
                        kind="error",
                        text=f"decisão de ferramenta falhou: {type(exc).__name__}: {exc}",
                    )
                    decisao = {"texto": "", "chamadas": []}

                if decisao["chamadas"]:
                    chamada = decisao["chamadas"][0]   # uma ação por turno
                    yield AssistantEvent(
                        kind="acao",
                        text=chamada["nome"],
                        timings={"iniciando": 1.0},
                        sources=[{"argumentos": chamada["argumentos"]}],
                    )
                    r = self.ferramentas.executar(chamada["nome"], chamada["argumentos"])

                    if r.get("tipo") == "abrir":
                        # Confirmação curta e determinística. Uma segunda
                        # inferência aqui só acrescentaria latência e risco de
                        # o modelo inventar que abriu outra coisa.
                        frase = r["texto"] if r["ok"] else f"Não consegui abrir. {r['texto']}"
                        yield AssistantEvent(kind="acao_ok", text=frase,
                                             timings={"ok": float(r["ok"])})
                        yield from self._responder_pronto(
                            frase, t_inicio, t_retrieval, modo="acao")
                        return

                    if (self.plugins is not None
                            and chamada["nome"] in self.plugins.plugins):
                        # PLUGIN: o texto que ele devolveu É a resposta.
                        #
                        # Sem este ramo o resultado caía no vazio e o modelo
                        # gerava do zero. Verificado ao vivo: "que horas são?"
                        # chamou o plugin certo e ainda assim respondeu
                        # "Entendi! Se precisar de ajuda para organizar algo...".
                        # Quem escreveu o plugin já escolheu as palavras —
                        # pedir ao modelo para reescrevê-las só acrescenta
                        # latência e uma chance de ele inventar outro horário.
                        frase = r.get("texto") or "o plugin não devolveu nada"
                        yield AssistantEvent(kind="acao_ok", text=frase,
                                             timings={"ok": float(r.get("ok", False))})
                        yield from self._responder_pronto(
                            frase, t_inicio, t_retrieval, modo="plugin",
                            gravar_memoria=(question, frase))
                        return

                    if r.get("tipo") == "comando":
                        frase = r.get("texto") or "não consegui rodar isso"
                        yield AssistantEvent(kind="acao_ok", text=frase,
                                             timings={"ok": float(r.get("ok", False))},
                                             sources=[{"saida": r.get("saida", "")}])
                        yield from self._responder_pronto(
                            frase, t_inicio, t_retrieval, modo="comando")
                        return

                    if r.get("tipo") == "negada":
                        # O portão recusou. A explicação dele é a resposta —
                        # deixar o modelo parafrasear uma negativa de segurança
                        # seria a última coisa que se quer aqui.
                        yield AssistantEvent(kind="acao_ok", text=r["texto"],
                                             timings={"ok": 0.0})
                        yield from self._responder_pronto(
                            r["texto"], t_inicio, t_retrieval, modo="acao")
                        return

                    if r.get("tipo") == "web":
                        if r["ok"]:
                            yield AssistantEvent(
                                kind="sources", sources=r["fontes"],
                                timings={"modo": "web", "confident": 1.0,
                                         "busca_ms": r.get("elapsed_ms", 0.0),
                                         "retrieval_ms": round(t_retrieval, 1)},
                            )
                            yield AssistantEvent(
                                kind="acao_ok",
                                text=f"busquei na internet: {r['consulta']}",
                                timings={"ok": 1.0, "busca_ms": r.get("elapsed_ms", 0.0)},
                            )
                            mensagens = build_messages_web(
                                question, r["texto"], historico,
                                fatos=self._fatos(question))
                            modo = "web"
                        else:
                            yield AssistantEvent(
                                kind="acao_ok", text=f"busca falhou: {r['texto']}",
                                timings={"ok": 0.0},
                            )
                            # Segue em conversa normal, MAS sabendo que a busca
                            # falhou. Visto a 27/10: sem isto, "quem ganhou o
                            # último jogo do Benfica?" com o DuckDuckGo em baixo
                            # virou "o Benfica venceu o Sporting na Luz" —
                            # inventado. Conhecimento geral continua a ter
                            # resposta; o que é de agora, não se inventa.
                            mensagens = _com_aviso_busca_falhou(mensagens)

                elif decisao["texto"]:
                    # O modelo respondeu direto (bate-papo, conta, opinião). O
                    # texto já está pronto — refazer a inferência só para
                    # "streamar" seria puro desperdício.
                    yield from self._responder_pronto(
                        decisao["texto"], t_inicio, t_retrieval, modo="conversa",
                        gravar_memoria=(question, decisao["texto"]))
                    return

        # --- 2. Geração com fatiamento em frases ----------------------------
        fatiador = SentenceStreamer()
        resposta = ""
        ttft: Optional[float] = None

        gerador = self.llm.stream(mensagens, stop_flag=stop_flag)
        try:
            for token in gerador:
                if ttft is None:
                    ttft = (time.perf_counter() - t_inicio) * 1000
                resposta += token
                yield AssistantEvent(kind="token", text=token)
                for frase in fatiador.push(token):
                    limpa = limpar_para_fala(frase)
                    if limpa:
                        yield AssistantEvent(kind="sentence", text=limpa)
                if stop_flag is not None and stop_flag():
                    break
        except Exception as exc:
            yield AssistantEvent(kind="error", text=f"{type(exc).__name__}: {exc}")
            return
        finally:
            # Fechamento EXPLÍCITO. Ao sair por `break` (barge-in), abandonar o
            # gerador deixaria o Ollama gerando tokens na GPU até o coletor de
            # lixo passar — que pode demorar. `close()` levanta GeneratorExit
            # dentro do adapter, que encerra o stream HTTP na hora.
            gerador.close()

        resto = fatiador.flush()
        if resto:
            limpa = limpar_para_fala(resto)
            if limpa:
                yield AssistantEvent(kind="sentence", text=limpa)

        # --- 3. Memória ------------------------------------------------------
        # Só grava turnos completos: uma resposta interrompida por barge-in
        # não deve poluir o histórico das próximas perguntas.
        interrompido = bool(stop_flag is not None and stop_flag())
        if resposta.strip() and not interrompido:
            self.memory.add("user", question)
            self.memory.add("assistant", resposta.strip())

        yield AssistantEvent(
            kind="done",
            text=resposta.strip(),
            timings={
                "retrieval_ms": round(t_retrieval, 1),
                "ttft_ms": round(ttft or 0.0, 1),
                "total_ms": round((time.perf_counter() - t_inicio) * 1000, 1),
                "interrompido": float(interrompido),
                "modo": modo,
            },
        )
