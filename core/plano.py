"""Correr uma sequência de comandos falados, um a um, pelo caminho da voz.

Usado pelas rotinas (core/rotinas.py) e pelo modo agente (core/modo_agente.py).

CADA PASSO É UMA FALA, NÃO UMA FUNÇÃO
Um passo é texto ("abre o Spotify") e corre por `assistente.ask` — o mesmo
caminho de quando é dito ao microfone, com os mesmos detetores e o mesmo
portão de segurança. Chamar `Ferramentas.executar` direto seria um segundo
jeito de agir, sem os detetores que outros módulos acrescentam (controlo do
PC, listas): o que eles reconhecerem por voz passa a funcionar dentro de uma
rotina sem tocar aqui.

QUANDO UM PASSO FALHOU
O resultado de `ask` são eventos, não um booleano. Contam como falha:
  - um evento com `timings["ok"] == 0` (abrir que não abriu, agenda recusada);
  - um evento "error";
  - um turno que acabou em resposta de segurança ("negada");
  - no modo agente, um passo que nenhum detetor reconheceu e caiu na
    conversa com o modelo: um "baixa o volume" respondido com "claro, vou
    baixar" não baixou nada (ver `exigir_reconhecido`);
  - na VPS, um passo que só o PC sabe fazer (tools.pedido_do_pc) — lá o
    modelo inventava "abri o Spotify" numa máquina sem ecrã.

E UM PASSO QUE FICOU À ESPERA DE RESPOSTA PARA A SEQUÊNCIA
"Manda mensagem ao pai…" termina com "Confirma?" e o mensageiro fica à
espera. Se a sequência seguisse, o passo seguinte ("abre o Gmail") seria
tomado como o texto da mensagem. Para, e diz porquê.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator, List, Optional

# Modos de `done` que dizem "nenhum detetor pegou nisto, foi o modelo".
MODOS_CONVERSA = {"conversa", "documentos", None, ""}
# Eventos dos passos que seguem para o painel/voz. "token" e "done" não: o
# texto final do plano é montado no fim, e tokens soltos de cada passo
# colariam no balão da resposta. "sources" trocaria as citações do painel.
_NAO_REPASSAR = {"token", "done", "sources"}

# ---------------------------------------------------------- dividir a fala
# Separadores entre passos: vírgula, ponto e vírgula, "depois", "a seguir".
# " e " só separa quando o que vem a seguir COMEÇA UMA ORDEM — "abre o
# Spotify e o Gmail" é um passo só, "abre o Spotify e baixa o volume" são
# dois.
_VERBOS_INICIO = (
    "abre|abra|abrir|fecha|feche|p[õo]e|ponha|coloca|toca|toque|liga|ligue|"
    "desliga|desligue|baixa|baixe|aumenta|aumente|sobe|diminui|silencia|muta|"
    "pesquisa|pesquise|procura|procure|mostra|mostre|l[êe]|leia|faz|fa[çc]a|diz|"
    "diga|me|marca|marque|anota|anote|nota|foco|organiza|organize|inicia|"
    "come[çc]a|cria|crie|adiciona|adicione|acrescenta|para|pausa|continua|"
    "retoma|muda|mude|troca|vai|manda|envia|apaga|qual|quais|como|que|lembra|"
    "avisa|tira|bloqueia|minimiza|maximiza|traz|passa|salta|repete"
)
_SEPARADOR = re.compile(
    r"\s*[,;]\s*(?:e\s+)?(?:(?:depois|a\s+seguir|em\s+seguida|ent[ãa]o)(?:\s+disso)?\s+)?"
    r"|\s+(?:e\s+)?(?:depois|a\s+seguir|em\s+seguida)(?:\s+disso)?\s+"
    rf"|\s+e\s+(?=(?:{_VERBOS_INICIO})\b)",
    re.IGNORECASE,
)


def dividir_em_passos(texto: str, maximo: int = 20) -> List[str]:
    """"abre o Spotify, põe lo-fi e baixa o volume" -> três passos."""
    partes = [p.strip(" .!?") for p in _SEPARADOR.split(texto or "")]
    return [p for p in partes if p and len(p) >= 2][:maximo]


# ------------------------------------------------------ correr um passo
@dataclass
class ResultadoPasso:
    frase: str
    ok: bool
    texto: str = ""
    motivo: str = ""
    modo: str = ""
    pendente: bool = False          # ficou à espera de uma resposta

    def para_json(self) -> dict:
        return {"frase": self.frase, "ok": self.ok, "texto": self.texto[:300],
                "motivo": self.motivo, "modo": self.modo, "pendente": self.pendente}


def assistente_a_espera(assistente) -> Optional[str]:
    """O que o assistente ficou a aguardar depois de um passo, ou None."""
    mensageiro = getattr(assistente, "mensageiro", None)
    if mensageiro is not None and getattr(mensageiro, "aguardando", False):
        return "a mensagem está à espera da tua confirmação"
    seguranca = getattr(assistente, "seguranca", None)
    if seguranca is not None and getattr(seguranca, "aguardando_confirmacao", False):
        return "o modo de edição está à espera da tua confirmação"
    agente = getattr(assistente, "agente_codigo", None)
    if agente is not None and getattr(agente, "aguardando", False):
        return "o agente de código está à espera da tua confirmação"
    ecra = getattr(assistente, "acoes_ecra", None)
    if ecra is not None and getattr(ecra, "aguardando", False):
        return "a ação no ecrã está à espera que escolhas qual"
    return None


def correr_passo(assistente, frase: str, stop_flag=None,
                 exigir_reconhecido: bool = False):
    """Gerador: repassa os eventos do passo e DEVOLVE (return) o resultado.

    Usar com `resultado = yield from correr_passo(...)`.
    """
    cfg = getattr(assistente, "cfg", None)
    sem_pc = cfg is not None and not cfg.ferramentas.habilitadas
    if sem_pc:
        from core.tools import pedido_do_pc

        precisa = pedido_do_pc(frase)
        if precisa:
            return ResultadoPasso(frase, False, motivo=f"{precisa} só no PC")

    falhou, motivo, texto, modo = False, "", "", ""
    try:
        for ev in assistente.ask(frase, stop_flag=stop_flag):
            if ev.kind == "error":
                falhou, motivo = True, ev.text[:160]
            elif ev.timings.get("ok") == 0.0 and ev.kind != "done":
                falhou = True
                motivo = motivo or ev.text[:160]
            if ev.kind == "done":
                texto = ev.text or ""
                modo = str(ev.timings.get("modo") or "")
                continue
            if ev.kind not in _NAO_REPASSAR:
                yield ev
    except Exception as exc:               # um passo nunca derruba o plano
        return ResultadoPasso(frase, False, motivo=f"{type(exc).__name__}: {exc}")

    if modo == "negada":
        falhou, motivo = True, motivo or texto
    if not falhou and exigir_reconhecido and modo in MODOS_CONVERSA:
        falhou, motivo = True, "não reconheci este passo como um comando"
    espera = assistente_a_espera(assistente)
    if espera is not None:
        return ResultadoPasso(frase, not falhou, texto, espera, modo, pendente=True)
    return ResultadoPasso(frase, not falhou, texto, motivo, modo)


@dataclass
class Execucao:
    """O andamento de uma sequência (para o resumo final e o painel)."""
    nome: str
    passos: List[str]
    resultados: List[ResultadoPasso] = field(default_factory=list)
    parou: str = ""

    @property
    def feitos(self) -> int:
        return sum(1 for r in self.resultados if r.ok)

    def para_json(self) -> dict:
        return {"nome": self.nome, "passos": self.passos, "parou": self.parou,
                "resultados": [r.para_json() for r in self.resultados]}


def evento(kind: str, texto: str, **extra):
    """AssistantEvent sem import circular (core.assistant importa este pacote)."""
    from core.assistant import AssistantEvent

    return AssistantEvent(kind=kind, text=texto, **extra)


def resposta_final(texto_falado: str, texto_completo: str, modo: str,
                   dados: Optional[dict] = None) -> Iterator:
    """O fim do turno: fala SÓ o resumo, mas o `done` leva tudo.

    O que cada passo disse já foi falado (as frases foram repassadas). Pela
    Siri, porém, só chega o `done` — por isso ele leva o relato completo.
    """
    from core.generator import SentenceStreamer, limpar_para_fala

    yield evento("token", texto_falado)
    fatiador = SentenceStreamer()
    for frase in list(fatiador.push(texto_falado)) + [fatiador.flush() or ""]:
        limpa = limpar_para_fala(frase) if frase else ""
        if limpa:
            yield evento("sentence", limpa)
    yield evento("done", texto_completo,
                 timings={"modo": modo, "total_ms": 0.0, "ttft_ms": 0.0,
                          "retrieval_ms": 0.0},
                 sources=[dados] if dados else [])
