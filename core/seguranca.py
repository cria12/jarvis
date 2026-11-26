"""Gerenciador de segurança: níveis de permissão e o que cada um libera.

PRINCÍPIO — negar por padrão.

Toda capacidade precisa estar DECLARADA no mapa abaixo com o nível que exige.
Uma capacidade não declarada é negada, não liberada. É o oposto do que o
projeto fazia antes, onde qualquer ferramenta nova que eu adicionasse ganhava
acesso automático a tudo.

OS TRÊS NÍVEIS

    leitura (padrão)  o assistente lê, busca, explica, abre programas e
                      organiza janelas. Não altera nem apaga nada.
    edicao            libera criar e alterar arquivos e rodar comandos do
                      catálogo. Expira sozinho.
    admin             reservado para o que é destrutivo. Exige confirmação
                      explícita e nunca é concedido por voz automaticamente.

POR QUE `abrir_app` E `organizar_janelas` FICAM EM LEITURA
Abrir um programa e mover uma janela não alteram nem destroem dado nenhum, e
são totalmente reversíveis — a mesma categoria de "ler a tela", não a de
"editar arquivo". Mantê-los em leitura é o que permite o Modo Aula funcionar
sem sair do modo seguro.

A ELEVAÇÃO EXPIRA
"Liberar edição" não é um interruptor permanente. Passa a valer por um tempo e
volta sozinho para leitura. Um assistente que fica em modo de escrita para
sempre porque você pediu uma vez é um acidente esperando acontecer.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Optional, Tuple


class Nivel(str, Enum):
    LEITURA = "leitura"
    EDICAO = "edicao"
    ADMIN = "admin"


ORDEM = {Nivel.LEITURA: 0, Nivel.EDICAO: 1, Nivel.ADMIN: 2}

# Os valores do enum são sem acento porque viram chave de config e JSON. Mas
# tudo que é FALADO precisa da grafia correta — o Piper lê "edicao" como
# "edicáo", que soa errado em português.
FALADO = {
    Nivel.LEITURA: "somente leitura",
    Nivel.EDICAO: "edição",
    Nivel.ADMIN: "administrador",
}


@dataclass(frozen=True)
class Capacidade:
    nome: str
    nivel: Nivel
    descricao: str


# ---------------------------------------------------------------------------
# REGISTRO DE CAPACIDADES — a única fonte de verdade sobre o que exige o quê.
# Acrescentar uma ferramenta nova sem registrá-la aqui faz ela nascer BARRADA.
# ---------------------------------------------------------------------------
CAPACIDADES: Dict[str, Capacidade] = {
    c.nome: c
    for c in [
        # --- leitura: observa e informa, nunca altera ---------------------
        Capacidade("ler_documentos", Nivel.LEITURA,
                   "consultar o acervo indexado"),
        Capacidade("buscar_web", Nivel.LEITURA,
                   "pesquisar na internet"),
        Capacidade("buscar_arquivos", Nivel.LEITURA,
                   "procurar arquivos no computador"),
        Capacidade("ler_arquivo", Nivel.LEITURA,
                   "ler o conteúdo de um arquivo"),
        # Modo debug: LÊ o ficheiro aberto no editor e grava o relatório em
        # data/debug — pasta do próprio JARVIS, não do utilizador. Não toca no
        # código nem o executa (ver core/debug_codigo.py); por isso é leitura.
        Capacidade("debugar_codigo", Nivel.LEITURA,
                   "ler e analisar o código aberto no editor, sem o alterar"),
        Capacidade("ler_tela", Nivel.LEITURA,
                   "capturar a tela e fazer OCR"),
        Capacidade("abrir_app", Nivel.LEITURA,
                   "abrir um programa ou site do catálogo"),
        Capacidade("organizar_janelas", Nivel.LEITURA,
                   "mover e redimensionar janelas abertas"),
        # Age no mundo físico, mas no mesmo peso de abrir um programa: visível,
        # imediato, reversível por outra ordem, sem risco para dado nenhum.
        # Fosse EDIÇÃO, "liga a TV" exigiria "liberar edição" antes de cada
        # pedido — fricção que mataria o uso sem comprar segurança. O que
        # segura o risco aqui não é o nível: é o detector, que só reconhece a
        # ordem quando o aparelho é nomeado, e o registro, que só conhece
        # aparelhos que você pareou pessoalmente com o PIN da tela.
        Capacidade("controlar_dispositivo", Nivel.LEITURA,
                   "controlar um aparelho pareado, como a TV"),
        # Mandar mensagem é irreversível e sai para outra pessoa — e mesmo
        # assim fica em leitura, pelo mesmo motivo da TV: exigir "liberar
        # edição" antes de cada recado mataria o uso. O que segura o risco é a
        # CONFIRMAÇÃO falada de cada mensagem (mensagens.confirmar) e a lista
        # de contactos, que só tem quem você pôs lá.
        Capacidade("enviar_mensagem", Nivel.LEITURA,
                   "mandar uma mensagem pelo WhatsApp, sempre depois de a ler "
                   "em voz alta"),
        # Projeto novo pelo agente de código: o Claude Code só escreve numa
        # pasta NOVA dentro de data/projetos — do próprio JARVIS, como os
        # relatórios do debug — e não tem terminal nem internet (ver
        # core/agente_codigo.py). Nada do utilizador muda; o custo é tempo e
        # quota do Claude, e isso é o que a confirmação falada ("Confirma?")
        # segura. Exigir "liberar edição" antes mataria o caso de uso: pedir
        # um site pela Siri, longe do PC.
        # As "pequenas coisas" do PC (core/controlo_pc.py): volume, teclas de
        # música, separadores, zoom, scroll, bloquear o ecrã, estado do PC.
        # Tudo visível e desfeito por outra ordem ("tira o mudo", "volta
        # atrás") — o peso de abrir um programa, não o de editar um arquivo.
        # O que segura o risco são as guardas da janela em foco (Ctrl+W só
        # num navegador, nada no painel do JARVIS nem num terminal) e a
        # confirmação das ordens destrutivas dentro de uma cadeia.
        Capacidade("controlar_pc", Nivel.LEITURA,
                   "controlar volume, música, separadores e zoom do PC"),
        # Modo escuro/claro: escreve no registo, mas só duas preferências
        # HKCU de aparência, que a ordem contrária repõe tal e qual.
        Capacidade("mudar_tema", Nivel.LEITURA,
                   "mudar o Windows entre o modo claro e o escuro"),
        Capacidade("construir_projeto", Nivel.LEITURA,
                   "pôr o agente de código a construir um projeto novo numa "
                   "pasta só dele"),
        # "Onde está o botão exportar?" só DESENHA um anel por cima do ecrã,
        # que atravessa os cliques e some em 3 s: é ler o ecrã, não mexer nele.
        Capacidade("apontar_no_ecra", Nivel.LEITURA,
                   "mostrar onde está um controlo na janela da frente"),
        # Reescrever a seleção ("torna isto mais curto") troca só o texto que o
        # próprio dono selecionou, à frente dele, e o Ctrl+Z do programa
        # desfaz — o mesmo peso do ditado, que também escreve na janela da
        # frente sem pedir edição. Nada é enviado: não se tecla Enter.
        Capacidade("reescrever_selecao", Nivel.LEITURA,
                   "reescrever o texto selecionado na janela da frente"),

        # --- edição: cria e altera, mas nada irreversível ------------------
        # Corrigir o ficheiro aberto no editor ALTERA código do utilizador: é
        # escrever arquivo, com o mesmo peso de correr um comando. A cópia de
        # segurança e o "desfaz" tornam-no reversível, não inofensivo.
        Capacidade("corrigir_codigo", Nivel.EDICAO,
                   "pôr o agente de código a corrigir o ficheiro aberto no editor"),

        # --- edição: cria e altera, mas nada irreversível ------------------
        Capacidade("escrever_arquivo", Nivel.EDICAO,
                   "criar ou alterar um arquivo"),
        Capacidade("mover_arquivo", Nivel.EDICAO,
                   "mover ou renomear um arquivo"),
        Capacidade("executar_comando", Nivel.EDICAO,
                   "rodar um comando do catálogo"),
        Capacidade("alterar_config", Nivel.EDICAO,
                   "mudar a configuração do assistente"),
        # Clicar, marcar e preencher numa janela de OUTRO programa por voz: um
        # nome mal ouvido carrega no botão errado. Fica em edição (expira em
        # 15 min), e mesmo liberado nunca carrega em comprar/pagar/enviar/
        # apagar — essa lista negra está em adapters/uia.py e não depende do nível.
        Capacidade("agir_no_ecra", Nivel.EDICAO,
                   "clicar, marcar e preencher controlos na janela da frente"),

        # --- admin: destrutivo, exige intenção explícita -------------------
        Capacidade("excluir_arquivo", Nivel.ADMIN,
                   "apagar um arquivo"),
        Capacidade("comando_livre", Nivel.ADMIN,
                   "executar um comando arbitrário"),
    ]
}

# Palavras que contam como "sim" na confirmação falada. Curta de propósito:
# um "acho que sim" hesitante não deveria liberar escrita no disco.
CONFIRMACOES = {
    "sim", "confirmo", "confirmado", "pode", "pode sim", "libera", "liberar",
    "autorizo", "isso", "isso mesmo", "ok", "beleza", "claro",
}
NEGACOES = {"não", "nao", "cancela", "cancelar", "deixa", "esquece", "para"}


@dataclass
class SecurityManager:
    """Guarda o nível atual e decide o que passa.

    Vive fora do orquestrador de propósito: quem pergunta "posso?" é a
    ferramenta, e a resposta não depende de nenhum prompt nem do humor do
    modelo. É uma decisão de código, determinística e testável.
    """

    duracao_elevacao_s: int = 900          # 15 minutos
    _nivel: Nivel = Nivel.LEITURA
    _expira_em: float = 0.0
    _pendente: Optional[Nivel] = None      # elevação aguardando confirmação
    _pedido_em: float = 0.0
    janela_confirmacao_s: int = 60
    historico: list = field(default_factory=list)

    # ------------------------------------------------------------- estado
    @property
    def nivel(self) -> Nivel:
        """Nível efetivo AGORA — já considerando expiração."""
        if self._nivel != Nivel.LEITURA and time.time() > self._expira_em:
            self._registrar("expirou", f"voltou para {Nivel.LEITURA.value}")
            self._nivel = Nivel.LEITURA
            self._expira_em = 0.0
        return self._nivel

    @property
    def segundos_restantes(self) -> int:
        if self.nivel == Nivel.LEITURA:
            return 0
        return max(0, int(self._expira_em - time.time()))

    @property
    def aguardando_confirmacao(self) -> bool:
        if self._pendente is None:
            return False
        if time.time() - self._pedido_em > self.janela_confirmacao_s:
            self._pendente = None      # pedido esquecido, não fica pendurado
            return False
        return True

    # -------------------------------------------------------- autorização
    def permite(self, capacidade: str) -> Tuple[bool, str]:
        """Devolve (pode, motivo). Capacidade desconhecida é NEGADA."""
        cap = CAPACIDADES.get(capacidade)
        if cap is None:
            return False, (
                f"a capacidade '{capacidade}' não está registrada no "
                f"gerenciador de segurança, então está bloqueada"
            )
        if ORDEM[self.nivel] >= ORDEM[cap.nivel]:
            return True, ""
        return False, (
            f"{cap.descricao} exige o modo {FALADO[cap.nivel]}, "
            f"e estou em modo {FALADO[self.nivel]}. "
            f"Diga 'liberar edição' se quiser autorizar."
        )

    # ---------------------------------------------------------- elevação
    def solicitar(self, alvo: Nivel) -> str:
        """Pede elevação. Devolve a pergunta de confirmação a ser falada."""
        if ORDEM[alvo] <= ORDEM[self.nivel]:
            return f"Já estou em modo {FALADO[self.nivel]}."
        self._pendente = alvo
        self._pedido_em = time.time()
        self._registrar("solicitou", alvo.value)
        minutos = self.duracao_elevacao_s // 60
        return (f"Isso libera o modo {FALADO[alvo]} por {minutos} minutos, "
                f"permitindo alterar arquivos. Confirma?")

    def confirmar(self, resposta: str) -> Tuple[bool, str]:
        """Processa a resposta falada à pergunta de confirmação."""
        if not self.aguardando_confirmacao:
            return False, "Não havia nada aguardando confirmação."
        limpa = (resposta or "").strip().lower().strip(".!?,")
        alvo = self._pendente
        self._pendente = None

        if limpa in NEGACOES or limpa.startswith(("não", "nao")):
            self._registrar("negou", alvo.value if alvo else "?")
            return False, "Certo, continuo em modo somente leitura."
        if limpa in CONFIRMACOES or any(limpa.startswith(c + " ") for c in CONFIRMACOES):
            self._nivel = alvo or Nivel.EDICAO
            self._expira_em = time.time() + self.duracao_elevacao_s
            self._registrar("elevou", self._nivel.value)
            minutos = self.duracao_elevacao_s // 60
            return True, f"Modo {FALADO[self._nivel]} liberado por {minutos} minutos."
        # Resposta ambígua NÃO libera. Silêncio ou "talvez" não é autorização.
        self._registrar("ambiguo", limpa[:40])
        return False, "Não entendi como confirmação, então continuo em modo seguro."

    def rebaixar(self) -> str:
        anterior = self._nivel
        self._nivel = Nivel.LEITURA
        self._expira_em = 0.0
        self._pendente = None
        self._registrar("rebaixou", f"de {anterior.value}")
        return "Voltei para o modo somente leitura."

    # ------------------------------------------------------------ auditoria
    def _registrar(self, acao: str, detalhe: str) -> None:
        self.historico.append({"acao": acao, "detalhe": detalhe, "em": time.time()})
        del self.historico[:-100]

    def para_json(self) -> dict:
        return {
            "nivel": self.nivel.value,
            "segundos_restantes": self.segundos_restantes,
            "aguardando_confirmacao": self.aguardando_confirmacao,
            "capacidades": {
                nome: {"nivel": c.nivel.value,
                       "liberada": self.permite(nome)[0],
                       "descricao": c.descricao}
                for nome, c in CAPACIDADES.items()
            },
        }
