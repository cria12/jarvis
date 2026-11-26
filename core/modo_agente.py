"""Modo agente: "trata disto: abre o Spotify, põe lo-fi e baixa o volume".

O pedido vira um PLANO de no máximo MAX_PASSOS passos, dito em voz alta, e
cada passo corre pelo caminho da voz (core/plano.py), um de cada vez. Para no
primeiro passo que falhar — num plano, o passo 3 costuma depender do 2.

O MODELO ESCOLHE DE UMA LISTA, NÃO ESCREVE COMANDOS
O LLM local não devolve frases livres: devolve JSON com ações de uma LISTA
BRANCA (COMANDOS) e os argumentos delas. O texto que corre é montado AQUI, a
partir do modelo de frase de cada ação. Um modelo pequeno que alucine
"apaga a pasta Documentos" não tem ação para isso; um argumento com "e paga
a fatura" é barrado pela mesma regra das rotinas (rotinas.DESTRUTIVO). Nunca
compras, pagamentos, envios nem apagar — nem que o pedido o diga.

PRIMEIRO SEM MODELO
Se cada pedaço do pedido já é um comando que a lista reconhece ("abre o
Spotify", "foco de 25 minutos"), o plano sai das regex, sem gastar um segundo
de LLM nem correr o risco de o modelo reescrever o que foi dito. O modelo só
entra quando o pedido é mais solto ("prepara-me para estudar").

PC BLOQUEADO = NÃO
Com o ecrã bloqueado (adapters.teclado.pc_bloqueado) não há quem veja o que
se abre, e as ações no ecrã falham no meio. Recusa logo, antes de planear.

AÇÕES DE OUTROS MÓDULOS
Volume, música e listas são de módulos que podem ainda não existir neste
ramo (core/controlo_pc.py, core/listas.py). Cada ação diz de que módulo
precisa (`requer`) e só é oferecida quando ele existe — e, como o passo
corre pela voz, basta que o detetor deles reconheça a frase.
"""
from __future__ import annotations

import importlib.util
import json
import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from core.plano import (Execucao, correr_passo, dividir_em_passos, evento,
                        resposta_final)
from core.rotinas import e_destrutivo

MAX_PASSOS = 5
MAX_ARG = 80
_FIM = r"\s*[.!?]*\s*$"

# Com dois-pontos ou vírgula a seguir ao gatilho, ou com "por mim": "trata
# disso depois" e "faz isso de novo" são conversa, não um pedido de plano.
PADRAO_PEDIDO = re.compile(
    r"^\s*(?:(?:trata(?:-me)?\s+d(?:isto|isso)|trata\s+de\s+tudo"
    r"|faz(?:-me)?\s+(?:isto|isso)|modo\s+agente)\s*[:,]\s*"
    r"|faz(?:-me)?\s+(?:(?:isto|isso)\s+)?por\s+mim\s*[:,]?\s*)"
    r"(?P<pedido>\S.*?)" + _FIM,
    re.IGNORECASE,
)


def _modulo_existe(nome: str) -> bool:
    try:
        return importlib.util.find_spec(nome) is not None
    except (ImportError, ValueError):
        return False


@dataclass(frozen=True)
class Comando:
    id: str
    descricao: str
    modelo: str                       # frase montada a partir dos argumentos
    args: Tuple[str, ...] = ()
    reconhece: Optional[re.Pattern] = None   # a fala do utilizador já é isto?
    requer: str = ""                  # módulo que tem de existir

    def disponivel(self) -> bool:
        return not self.requer or _modulo_existe(self.requer)


def _re(padrao: str) -> re.Pattern:
    return re.compile(r"^\s*(?:" + padrao + r")" + _FIM, re.IGNORECASE)


COMANDOS: Dict[str, Comando] = {c.id: c for c in [
    Comando("abrir", "abrir um programa ou site", "abre {alvo}", ("alvo",),
            _re(r"(?:abre|abra|abrir|inicia|lan[çc]a)\s+.+")),
    Comando("pesquisar", "pesquisar um tema na internet",
            "pesquisa na internet sobre {tema}", ("tema",),
            _re(r"(?:pesquis\w+|googl\w+|procura\s+na\s+internet)\s+.+")),
    Comando("resumo_dia", "dizer o resumo do dia", "faz o resumo do dia", (),
            _re(r"(?:faz\s+o\s+|d[áa]-me\s+o\s+|diz\s+o\s+)?resumo\s+do\s+dia")),
    Comando("hora", "dizer as horas", "que horas são", (),
            _re(r"(?:diz(?:-me)?\s+)?(?:que\s+horas\s+s[ãa]o|as\s+horas)")),
    Comando("nota", "guardar uma nota curta", "nota: {texto}", ("texto",),
            _re(r"(?:nota\s*:|anot[ae]|toma\s+nota)\s*.+")),
    Comando("lembrete", "lembrar daqui a N minutos",
            "me lembra daqui a {minutos} minutos de {texto}", ("minutos", "texto"),
            _re(r"(?:me\s+)?(?:lembr[ae]|avis[ae])(?:-me)?\s+.+")),
    Comando("foco", "começar um foco de N minutos", "foco de {minutos} minutos",
            ("minutos",),
            _re(r"(?:come[çc]a\s+(?:um\s+)?)?(?:foco|pomodoro)(?:\s+de\s+\S+\s+minutos?)?")),
    Comando("habito", "marcar um hábito como feito hoje",
            "marca o hábito {nome} como feito", ("nome",),
            _re(r"marc[ae]\s+o\s+h[áa]bito\s+.+")),
    Comando("organizar_janelas", "organizar as janelas abertas", "organiza as janelas",
            (), _re(r"(?:organiz|arrum)\w*\s+as\s+janelas.*")),
    Comando("volume", "aumentar, baixar ou silenciar o volume ({direcao}: aumenta, "
            "baixa ou silencia)", "{direcao} o volume", ("direcao",),
            _re(r"(?:baixa|abaixa|diminui|aumenta|sobe|silencia|muta)\s+(?:o\s+)?"
                r"(?:volume|som)(?:\s+.*)?|(?:silencia|muta)(?:\s+o\s+pc)?"),
            requer="core.controlo_pc"),
    # PONTO DE EXTENSÃO: tocar uma música PELO NOME ainda não existe no PC
    # (core/controlo_pc.py faz pausa, próxima e volume — teclas de mídia). Só
    # é oferecida quando um módulo core/musica.py existir e a reconhecer.
    Comando("musica", "pôr música ou uma playlist a tocar", "põe {musica} a tocar",
            ("musica",),
            _re(r"(?:p[õo]e|toca|coloca|mete)\s+(?:a\s+tocar\s+)?.+"),
            requer="core.musica"),
    Comando("pausar_musica", "pausar ou retomar a música", "pausa a música", (),
            _re(r"(?:pausa|para|retoma|continua)\s+a\s+m[úu]sica"),
            requer="core.controlo_pc"),
    Comando("lista", "acrescentar um item a uma lista (compras, tarefas…)",
            "adiciona {item} à lista de {lista}", ("item", "lista"),
            _re(r"(?:adiciona|acrescenta|p[õo]e|mete|anota)\s+.+\s+(?:[àa]|na|no)\s+"
                r"(?:minha\s+)?lista\b.*"),
            requer="core.listas"),
]}
# Valores aceites para argumentos fechados.
DIRECOES = {"aumenta", "baixa", "silencia"}


def comandos_disponiveis() -> Dict[str, Comando]:
    return {k: c for k, c in COMANDOS.items() if c.disponivel()}


class PlanoInvalido(ValueError):
    pass


# ------------------------------------------------------------- planear
def pedacos_desconhecidos(pedido: str, comandos: Dict[str, Comando]) -> List[str]:
    """Os pedaços do pedido que nenhuma ação da lista reconhece."""
    return [p for p in dividir_em_passos(pedido, maximo=MAX_PASSOS + 1)
            if not any(c.reconhece is not None and c.reconhece.match(p)
                       for c in comandos.values())]


def planear_sem_llm(pedido: str, comandos: Dict[str, Comando]) -> Optional[List[str]]:
    """As frases do plano se TODOS os pedaços forem comandos conhecidos."""
    partes = dividir_em_passos(pedido, maximo=MAX_PASSOS + 1)
    if not partes or len(partes) > MAX_PASSOS or pedacos_desconhecidos(pedido, comandos):
        return None
    return partes


def montar_prompt(pedido: str, comandos: Dict[str, Comando]) -> List[dict]:
    linhas = []
    for c in comandos.values():
        assinatura = f"{c.id}({', '.join(c.args)})" if c.args else c.id
        linhas.append(f"- {assinatura}: {c.descricao}")
    exemplo = '{"passos": [{"acao": "abrir", "alvo": "Spotify"}, {"acao": "foco", "minutos": 25}]}'
    sistema = (
        "És o planeador do assistente JARVIS. Transforma o pedido do utilizador "
        f"numa lista de NO MÁXIMO {MAX_PASSOS} passos, usando SÓ estas ações:\n"
        + "\n".join(linhas) + "\n\n"
        "Responde APENAS com JSON, sem texto antes nem depois, neste formato:\n"
        + exemplo + "\n"
        "Cada argumento é um texto curto. Se alguma parte do pedido não couber "
        "nestas ações, ou pedir para comprar, pagar, enviar mensagens ou apagar "
        'alguma coisa, responde {"passos": [], "impossivel": "motivo curto"}.')
    return [{"role": "system", "content": sistema},
            {"role": "user", "content": pedido}]


def _extrair_json(texto: str) -> dict:
    """O primeiro objeto JSON do texto. Modelos pequenos embrulham em ```json."""
    t = texto or ""
    ini, fim = t.find("{"), t.rfind("}")
    if ini < 0 or fim <= ini:
        raise PlanoInvalido("o modelo não devolveu um plano")
    try:
        dados = json.loads(t[ini:fim + 1])
    except json.JSONDecodeError as exc:
        raise PlanoInvalido("o plano do modelo não é JSON válido") from exc
    if not isinstance(dados, dict):
        raise PlanoInvalido("o plano do modelo não é um objeto")
    return dados


def _limpar_arg(nome: str, valor) -> str:
    if isinstance(valor, bool) or not isinstance(valor, (str, int, float)):
        raise PlanoInvalido(f"argumento {nome} inválido")
    bruto = str(valor)
    texto = " ".join(bruto.split())
    if not texto or len(texto) > MAX_ARG:
        raise PlanoInvalido(f"argumento {nome} vazio ou longo demais")
    # No texto CRU: uma quebra de linha num argumento é o modelo a tentar
    # escrever um segundo passo dentro do primeiro, e não um espaço.
    if any(not c.isprintable() for c in bruto) or re.search(r"[{}|<>`]", texto):
        raise PlanoInvalido(f"argumento {nome} com caracteres estranhos")
    if nome == "minutos":
        try:
            n = int(float(texto))
        except ValueError as exc:
            raise PlanoInvalido("minutos não é um número") from exc
        if not 1 <= n <= 240:
            raise PlanoInvalido("minutos fora de 1 a 240")
        return str(n)
    if nome == "direcao":
        d = texto.lower()
        if d not in DIRECOES:
            raise PlanoInvalido("direção do volume desconhecida")
        return d
    return texto


def validar_plano(dados: dict, comandos: Dict[str, Comando]) -> List[str]:
    """JSON do modelo -> frases a correr. Levanta PlanoInvalido."""
    passos = dados.get("passos")
    if not isinstance(passos, list):
        raise PlanoInvalido("o plano não tem passos")
    if not passos:
        motivo = dados.get("impossivel")
        motivo = " ".join(str(motivo).split())[:120] if motivo else "não há passos"
        raise PlanoInvalido(motivo)
    if len(passos) > MAX_PASSOS:
        raise PlanoInvalido(f"mais de {MAX_PASSOS} passos")
    frases = []
    for p in passos:
        if not isinstance(p, dict):
            raise PlanoInvalido("passo mal formado")
        c = comandos.get(p.get("acao"))
        if c is None:
            raise PlanoInvalido(f"ação desconhecida: {str(p.get('acao'))[:30]}")
        args = {}
        for nome in c.args:
            if nome not in p:
                raise PlanoInvalido(f"falta {nome} em {c.id}")
            args[nome] = _limpar_arg(nome, p[nome])
        frases.append(c.modelo.format(**args))
    return frases


# ------------------------------------------------------------- executar
def _pc_bloqueado() -> bool:
    try:
        from adapters.teclado import pc_bloqueado

        return bool(pc_bloqueado())
    except Exception:
        return False


class ModoAgente:
    """`gerar(mensagens) -> str` é o LLM local (injetado; dublê nos testes)."""

    def __init__(self, gerar: Optional[Callable[[List[dict]], str]] = None,
                 bloqueado: Callable[[], bool] = _pc_bloqueado):
        self.gerar = gerar
        self.bloqueado = bloqueado

    @staticmethod
    def detectar(texto: str) -> Optional[str]:
        m = PADRAO_PEDIDO.match(texto or "")
        return m.group("pedido").strip() if m else None

    def planear(self, pedido: str) -> List[str]:
        """Frases do plano, já validadas. Levanta PlanoInvalido."""
        if e_destrutivo(pedido):
            raise PlanoInvalido("no modo agente não compro, não pago, não envio "
                                "nada e não apago nada")
        comandos = comandos_disponiveis()
        frases = planear_sem_llm(pedido, comandos)
        if frases is None:
            try:
                if self.gerar is None:
                    raise PlanoInvalido("não há modelo para planear isso")
                frases = validar_plano(
                    _extrair_json(self.gerar(montar_prompt(pedido, comandos))), comandos)
            except PlanoInvalido as exc:
                # Diz O QUE não sabe fazer, quando dá para saber: "põe lo-fi"
                # vale mais do que o motivo genérico que o modelo escreveu.
                faltam = pedacos_desconhecidos(pedido, comandos)
                if faltam and len(faltam) < len(dividir_em_passos(pedido)):
                    raise PlanoInvalido(f"não sei fazer {'; '.join(faltam)}") from exc
                raise
        for f in frases:
            # A mesma regra no fim, sobre o texto montado: o argumento "Spotify
            # e paga a conta" passa a validação de forma, não esta.
            if e_destrutivo(f):
                raise PlanoInvalido("o plano tinha um passo que apaga, envia ou paga")
        return frases

    def tratar(self, assistente, pedido: str, stop_flag=None):
        """Gerador de eventos: planeia, diz o plano, corre, resume."""
        if self.bloqueado():
            texto = ("O PC está bloqueado, por isso não faço nada no modo agente. "
                     "Desbloqueia o ecrã e pede de novo.")
            yield from resposta_final(texto, texto, "agente_plano")
            return
        try:
            frases = self.planear(pedido)
        except PlanoInvalido as exc:
            texto = f"Não montei um plano para isso: {exc}."
            yield from resposta_final(texto, texto, "agente_plano")
            return

        exe = Execucao(nome="modo agente", passos=frases)
        lista = "; ".join(f"{i + 1}, {f}" for i, f in enumerate(frases))
        anuncio = f"Plano em {len(frases)} passo{'s' if len(frases) != 1 else ''}: {lista}."
        yield evento("plano", anuncio, sources=[exe.para_json()])
        yield evento("log", "modo agente — " + anuncio)
        yield evento("sentence", anuncio)

        for i, frase in enumerate(frases):
            if stop_flag is not None and stop_flag():
                exe.parou = "fui interrompido"
                break
            yield evento("log", f"modo agente: passo {i + 1}/{len(frases)} — {frase}")
            r = yield from correr_passo(assistente, frase, stop_flag,
                                        exigir_reconhecido=True)
            exe.resultados.append(r)
            if r.pendente:
                exe.parou = f"o passo {i + 1} ficou à espera: {r.motivo}"
                break
            if not r.ok:
                exe.parou = f"o passo {i + 1}, {frase}, falhou: {r.motivo}"
                break

        if exe.parou:
            falado = f"Parei: {exe.parou}. Fiz {exe.feitos} de {len(frases)}."
        else:
            falado = f"Feito: {len(frases)} de {len(frases)} passos."
        relato = "\n".join([anuncio] + [
            f"{i + 1}. {r.frase}: {'ok' if r.ok else 'falhou'} — {r.texto or r.motivo}"
            for i, r in enumerate(exe.resultados)] + [falado])
        yield evento("log", "modo agente — " + falado)
        yield from resposta_final(falado, relato, "agente_plano", dados=exe.para_json())
