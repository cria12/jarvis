"""Camada 1 do router: o pedido com forma de AÇÃO que a camada 0 não apanhou.

POR QUE ISTO EXISTE (suite de QA, 25/11/2026)
Quando uma ordem escapava às regras ("ajustar o volume para 30" antes de os
infinitivos entrarem), ia parar ao LLM de conversa — e o qwen3 respondia
"O volume foi ajustado para 30", "Modo escuro ativado", "Pronto, o
temporizador começou!" sem que NADA tivesse sido feito. Pior do que não
fazer é dizer que se fez.

A REGRA DE OURO
O JARVIS só diz que fez uma coisa quando uma ferramenta determinística a
fez e devolveu sucesso. Daí duas peças:

  1. `classificar()` transforma o pedido em {intencao, argumentos,
     confianca}. Primeiro por regras (rápido, sem modelo); se as regras não
     chegam a 0,8, pelo modelo pequeno (qwen3:1.7b, na CPU, JSON). Com
     confiança >= limiar, quem chama executa a ferramenta da camada 0 pela
     `frase_canonica()`. Ação que não existe -> `recusa_honesta()`.
  2. `afirma_acao()` é a rede de segurança à saída do LLM: uma primeira frase
     a afirmar uma ação ("volume ajustado", "ativei o modo escuro") num
     turno em que nenhuma ferramenta correu é trocada por uma frase honesta
     antes de chegar à voz.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

LIMIAR_PADRAO = 0.8

# intenção -> o que se diz se não existe ferramenta para ela
NAO_SUPORTADAS: Dict[str, str] = {
    "brilho": "mudar o brilho do ecrã",
    "wifi": "ligar ou desligar o Wi-Fi",
    "bluetooth": "ligar ou desligar o Bluetooth",
    "luz_noturna": "ligar a luz noturna",
    "manter_acordado": "impedir o PC de suspender",
    "desligar_pc": "desligar ou reiniciar o PC",
    "modo_aviao": "pôr o PC em modo avião",
}
SUPORTADAS = ("volume_definir", "volume_mais", "volume_menos", "mudo", "tirar_mudo",
              "tema_escuro", "tema_claro", "musica_pausar", "musica_continuar",
              "musica_proxima", "musica_anterior", "temporizador", "abrir_app",
              "pesquisar_web", "bloquear")
INTENCOES = SUPORTADAS + tuple(NAO_SUPORTADAS) + ("nenhuma",)


@dataclass(frozen=True)
class Intencao:
    intencao: str
    argumentos: Dict[str, object] = field(default_factory=dict)
    confianca: float = 0.0
    origem: str = "regras"           # regras | modelo

    def para_json(self) -> dict:
        return {"intencao": self.intencao, "argumentos": dict(self.argumentos),
                "confianca": round(float(self.confianca), 2)}


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower().strip()
    t = re.sub(r"^\s*(?:(?:ei|hey|ok|o)\s+)?jarvis\b[\s,;:!.-]*", "", t)
    t = re.sub(r"^(?:por\s+favor|se\s+faz\s+favor)[\s,]+", "", t)
    return re.sub(r"[\s.!?]+$", "", t).strip()


# --------------------------------------------------------------- forma de ordem
_VERBOS_ORDEM = (
    r"ajust\w*|defin\w*|coloc\w*|p[oõ]e|por|poe|ponha|mete|meta|bota|deixa|deixe"
    r"|liga|ligar|ligue|deslig\w*|ativ\w*|desativ\w*|abr[ea]|abrir|fech\w*"
    r"|aument\w*|sob[ea]|subir|baix\w*|abaix\w*|diminu\w*|reduz\w*|paus\w*|par[ae]|parar"
    r"|toc[ae]|tocar|retom\w*|continu\w*|pul[ae]|avanc\w*|inici\w*|comec\w*"
    r"|cri[ae]|criar|marc[ae]|marcar|program\w*|configur\w*|mud[ae]|mudar|troc\w*"
    r"|bloque\w*|reinici\w*|suspend\w*|silenci\w*|mut[ae]|mutar|pesquis\w*"
    r"|procur\w*|busc\w*|impede|impedir|mant[eé]m|manter")
_FORMA_ORDEM = re.compile(
    r"^(?:(?:voce\s+|tu\s+)?(?:pode|podes|consegue|consegues|poderia)\s+(?:me\s+)?"
    r"|(?:eu\s+)?(?:quero|queria|preciso)\s+(?:que\s+(?:voce\s+|tu\s+)?)?)?"
    r"(?:" + _VERBOS_ORDEM + r")\b")


def parece_ordem(texto: str) -> bool:
    """Uma ordem ao PC (verbo de comando à cabeça), e não uma pergunta."""
    t = _norm(texto)
    return bool(t) and bool(_FORMA_ORDEM.match(t))


# --------------------------------------------------------------- por regras
_N = r"(?P<n>\d{1,3})"


def _numero(t: str) -> Optional[int]:
    m = re.search(r"\b(\d{1,3})\s*(?:%|por\s*cento)?\b", t)
    return int(m.group(1)) if m else None


def classificar_regras(texto: str) -> Optional[Intencao]:
    """O que as palavras-chave dizem com certeza. None = não se sabe."""
    t = _norm(texto)
    if not t:
        return None
    ordem = parece_ordem(texto)
    tem = lambda *ps: any(re.search(p, t) for p in ps)  # noqa: E731

    # domínios sem ferramenta: dizer que não, com honestidade
    if tem(r"\bbrilho\b", r"\bluminosidade\b"):
        return Intencao("brilho", {"nivel": _numero(t)}, 0.95 if ordem else 0.6)
    if tem(r"\bwi-?\s?fi\b", r"\bwireless\b"):
        return Intencao("wifi", {}, 0.95 if ordem else 0.6)
    if tem(r"\bbluetooth\b"):
        return Intencao("bluetooth", {}, 0.95 if ordem else 0.6)
    if tem(r"\bluz\s+noturna\b", r"\bfiltro\s+de\s+luz\s+azul\b", r"\bnight\s+light\b"):
        return Intencao("luz_noturna", {}, 0.95 if ordem else 0.6)
    if tem(r"\b(?:nao\s+deix\w+|impede|impedir)\b.*\b(?:dormir|suspender|hibernar)\b",
           r"\bkeep\s+awake\b", r"\bmant\w+\s+(?:o\s+)?pc\s+acordado\b"):
        return Intencao("manter_acordado", {}, 0.95)
    if tem(r"\bmodo\s+(?:aviao|voo)\b", r"\bairplane\s+mode\b"):
        return Intencao("modo_aviao", {}, 0.95 if ordem else 0.6)
    if ordem and tem(r"\b(?:deslig\w*|reinici\w*)\s+(?:o\s+)?(?:pc|computador)\b"):
        return Intencao("desligar_pc", {}, 0.95)

    if not ordem:
        return None
    # com ferramenta
    if tem(r"\b(?:volume|som)\b"):
        n = _numero(t)
        if n is not None and n <= 100:
            return Intencao("volume_definir", {"nivel": n}, 0.9)
        if tem(r"\b(?:aument\w*|sob\w*|subir|mais\s+alto)\b"):
            return Intencao("volume_mais", {}, 0.9)
        if tem(r"\b(?:baix\w*|abaix\w*|diminu\w*|reduz\w*|mais\s+baixo)\b"):
            return Intencao("volume_menos", {}, 0.9)
        if tem(r"\bmut\w*|\bmudo\b|\bsilenci\w*"):
            return Intencao("mudo", {}, 0.85)
    if tem(r"\b(?:modo|tema)\s+(?:escuro|dark|noturno)\b"):
        des = tem(r"\b(?:desativ\w*|deslig\w*|tira\w*|sai\w*)\b")
        return Intencao("tema_claro" if des else "tema_escuro", {}, 0.9)
    if tem(r"\b(?:modo|tema)\s+(?:claro|light)\b"):
        des = tem(r"\b(?:desativ\w*|deslig\w*|tira\w*|sai\w*)\b")
        return Intencao("tema_escuro" if des else "tema_claro", {}, 0.9)
    if tem(r"\b(?:temporizador|timer|alarme|cronometro)\b"):
        from core.temporizador import duracao_falada

        s = duracao_falada(t)
        if s:
            return Intencao("temporizador", {"segundos": s}, 0.9)
        return Intencao("temporizador", {}, 0.5)
    if tem(r"\b(?:musica|cancao|faixa|spotify)\b"):
        if tem(r"\bpaus\w*|\bpar[ae]\b"):
            return Intencao("musica_pausar", {}, 0.85)
        if tem(r"\b(?:proxim\w*|seguinte|pul\w*|avanc\w*)\b"):
            return Intencao("musica_proxima", {}, 0.85)
        if tem(r"\banterior\b"):
            return Intencao("musica_anterior", {}, 0.85)
        if tem(r"\b(?:retom\w*|continu\w*)\b"):
            return Intencao("musica_continuar", {}, 0.85)
    if tem(r"\bbloque\w*\s+(?:o\s+)?(?:pc|computador|ecra|tela)\b"):
        return Intencao("bloquear", {}, 0.9)
    return None


# --------------------------------------------------------------- pelo modelo
PROMPT_CLASSIFICADOR = (
    "Classifica o pedido do utilizador a um assistente de PC. Responde SÓ com JSON "
    '{"intencao": string, "argumentos": object, "confianca": número de 0 a 1}. '
    "intencao é uma destas: " + ", ".join(INTENCOES) + ". "
    'argumentos: volume_definir -> {"nivel": 0-100}; temporizador -> {"segundos": int}; '
    'abrir_app -> {"nome": string}; pesquisar_web -> {"consulta": string, "site": string}; '
    "nas outras, {}. Se é uma pergunta, conversa ou algo que não está na lista, "
    'intencao = "nenhuma". Não inventes argumentos.')


def classificar_modelo(texto: str, gerar: Callable[[List[dict]], str]) -> Optional[Intencao]:
    """`gerar(mensagens) -> str` devolve o JSON do modelo. None se falhar."""
    try:
        bruto = gerar([{"role": "system", "content": PROMPT_CLASSIFICADOR},
                       {"role": "user", "content": str(texto or "")[:400]}])
    except Exception:
        return None
    return intencao_de_json(bruto)


def intencao_de_json(bruto: str) -> Optional[Intencao]:
    """O JSON do modelo, validado: intenção da lista, confiança em [0, 1],
    argumentos com o tipo certo. Qualquer coisa fora disto -> None."""
    m = re.search(r"\{.*\}", str(bruto or ""), re.DOTALL)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except Exception:
        return None
    nome = str(d.get("intencao", "")).strip()
    if nome not in INTENCOES:
        return None
    try:
        conf = max(0.0, min(1.0, float(d.get("confianca", 0))))
    except (TypeError, ValueError):
        return None
    args = d.get("argumentos") or {}
    if not isinstance(args, dict):
        return None
    limpos: Dict[str, object] = {}
    if nome == "volume_definir":
        try:
            n = int(args.get("nivel"))
        except (TypeError, ValueError):
            return None
        if not 0 <= n <= 100:
            return None
        limpos["nivel"] = n
    elif nome == "temporizador":
        try:
            s = int(args.get("segundos"))
        except (TypeError, ValueError):
            return None
        if not 1 <= s <= 24 * 3600:
            return None
        limpos["segundos"] = s
    elif nome == "abrir_app":
        nome_app = str(args.get("nome", "")).strip()
        if not nome_app:
            return None
        limpos["nome"] = nome_app[:60]
    elif nome == "pesquisar_web":
        q = str(args.get("consulta", "")).strip()
        if not q:
            return None
        limpos["consulta"] = q[:120]
        limpos["site"] = str(args.get("site", "google")).strip()[:30] or "google"
    return Intencao(nome, limpos, conf, origem="modelo")


# O que TEM de estar no texto para o modelo poder escolher cada intenção.
# Ao vivo (25/11): "coloca o modo avião" -> o qwen3:1.7b disse "mudo" com 0,9
# e o PC ficou mesmo em mudo. Um modelo pequeno escolhe a ação "mais
# parecida" da lista; a evidência das palavras impede-o de inventar.
EVIDENCIA: Dict[str, str] = {
    "volume_definir": r"\b(?:volume|som|audio)\b",
    "volume_mais": r"\b(?:volume|som|audio)\b",
    "volume_menos": r"\b(?:volume|som|audio)\b",
    "mudo": r"\b(?:mudo|mute|mut\w*|silenci\w*)\b",
    "tirar_mudo": r"\b(?:mudo|mute|desmut\w*|som|audio)\b",
    "tema_escuro": r"\b(?:modo|tema)\s+(?:escuro|dark|noturno|claro|light)\b",
    "tema_claro": r"\b(?:modo|tema)\s+(?:escuro|dark|noturno|claro|light)\b",
    # O VERBO da ação, não só "música": "põe a música do Queen" não é pausar.
    "musica_pausar": r"\b(?:paus\w*|par[ae]r?|stop)\b",
    "musica_continuar": r"\b(?:play|retom\w*|continu\w*|reproduz\w*|despaus\w*)\b",
    "musica_proxima": r"\b(?:proxim\w*|seguinte|pul[ae]r?|avanc\w*|skip)\b",
    "musica_anterior": r"\b(?:anterior|volt[ae]r?)\b",
    "temporizador": r"\b(?:temporizador|timer|alarme|cronometro)\b",
    "abrir_app": r"\b(?:abr\w*|inici\w*|lanc\w*|execut\w*)\b",
    "pesquisar_web": r"\b(?:pesquis\w*|procur\w*|busc\w*)\b",
    "bloquear": r"\bbloque\w*",
    "brilho": r"\b(?:brilho|luminosidade)\b",
    "wifi": r"\bwi-?\s?fi\b",
    "bluetooth": r"\bbluetooth\b",
    "luz_noturna": r"\bluz\s+noturna\b",
    "manter_acordado": r"\b(?:dormir|suspender|hibernar|acordado)\b",
    "desligar_pc": r"\b(?:pc|computador)\b",
    "modo_aviao": r"\bmodo\s+(?:aviao|voo)\b",
}


def tem_evidencia(texto: str, it: Intencao) -> bool:
    t = _norm(texto)
    padrao = EVIDENCIA.get(it.intencao)
    if padrao is not None and re.search(padrao, t) is None:
        return False
    # Os números também têm de ter sido ditos: o volume a 30 só se "30" está lá.
    if it.intencao == "volume_definir":
        return re.search(rf"\b{int(it.argumentos.get('nivel', -1))}\b", t) is not None
    return True


def classificar(texto: str, gerar: Optional[Callable[[List[dict]], str]] = None,
                limiar: float = LIMIAR_PADRAO) -> Optional[Intencao]:
    """Regras primeiro; o modelo só quando as regras não chegam ao limiar."""
    por_regras = classificar_regras(texto)
    if por_regras is not None and por_regras.confianca >= limiar:
        return por_regras
    if gerar is not None and parece_ordem(texto):
        pelo_modelo = classificar_modelo(texto, gerar)
        if pelo_modelo is not None:
            if not tem_evidencia(texto, pelo_modelo):
                return Intencao("nenhuma", {}, pelo_modelo.confianca, origem="modelo")
            return pelo_modelo
    return por_regras


# --------------------------------------------------------------- execução
def frase_canonica(it: Intencao) -> Optional[str]:
    """A frase que a camada 0 entende para esta intenção."""
    a = it.argumentos
    return {
        "volume_definir": f"volume em {a.get('nivel')}" if a.get("nivel") is not None else None,
        "volume_mais": "aumenta o volume", "volume_menos": "baixa o volume",
        "mudo": "mudo", "tirar_mudo": "tira o mudo",
        "tema_escuro": "ativa o modo escuro", "tema_claro": "ativa o modo claro",
        "musica_pausar": "pausa", "musica_continuar": "play",
        "musica_proxima": "próxima", "musica_anterior": "música anterior",
        "bloquear": "bloquear o pc",
        "temporizador": (f"temporizador de {a.get('segundos')} segundos"
                         if a.get("segundos") else None),
        "abrir_app": f"abre {a.get('nome')}" if a.get("nome") else None,
        "pesquisar_web": (f"pesquisar {a.get('consulta')} no {a.get('site', 'google')}"
                          if a.get("consulta") else None),
    }.get(it.intencao)


def recusa_honesta(it: Intencao) -> str:
    """Para uma ação que não existe, ou que falhou."""
    if it.intencao in NAO_SUPORTADAS:
        return f"Ainda não consigo {NAO_SUPORTADAS[it.intencao]} neste PC. Não mudei nada."
    if it.intencao == "temporizador":
        return "Não percebi a duração. Diga, por exemplo: temporizador de 5 minutos."
    return "Não consegui fazer isso, e não mudei nada."


# --------------------------------------------------------------- guarda do LLM
_NOMES_ACAO = (r"(?:volume|som|brilho|temporizador|timer|alarme|cronometro|modo\s+\w+"
               r"|tema|wi-?fi|bluetooth|musica|luz\s+noturna)")
_PARTICIPIO = (r"(?:ajustad|definid|ativad|desativad|ligad|desligad|iniciad|configurad|"
               r"programad|alterad|pausad|aumentad|reduzid|criad)[oa]s?\b")
_AFIRMA = re.compile(
    # 1.ª pessoa no pretérito: "ativei o modo escuro"
    r"\b(?:ajustei|defini|ativei|desativei|liguei|desliguei|abri|fechei|pausei|"
    r"retomei|iniciei|comecei|configurei|coloquei|mudei|alterei|programei|criei|"
    r"aumentei|baixei|diminui|silenciei|bloqueei|marquei|acionei|executei)\b"
    # "o volume foi ajustado", "o temporizador está configurado"
    r"|\b" + _NOMES_ACAO + r"\b[^.!?]{0,40}?\b(?:foi|esta|ficou)\s+" + _PARTICIPIO
    # a frase-relato curta: "Modo escuro ativado.", "Volume ajustado para 30."
    + r"|^\s*(?:(?:ok|okay|pronto|feito)[,!.]?\s+)?(?:o\s+|a\s+)?" + _NOMES_ACAO
    + r"(?:\s+\w+)?\s+" + _PARTICIPIO
    + r"|\b(?:estou|vou)\s+(?:a\s+)?(?:definir|definindo|ajustar|ajustando|ativar|ativando|"
    r"iniciar|iniciando|configurar|configurando|programar|programando)\b"
    r"|\b(?:pronto|feito)[,!.]?\s+(?:o\s+|a\s+)?(?:volume|temporizador|timer|alarme|modo|tema"
    r"|brilho|wi-?fi|bluetooth)\b",
    re.IGNORECASE)


def afirma_acao(frase: str) -> bool:
    """A frase diz que uma ação no PC foi (ou está a ser) feita?"""
    t = unicodedata.normalize("NFKD", str(frase or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).strip()
    if t.endswith("?"):
        return False                  # pergunta, não relato
    return bool(_AFIRMA.search(t))


FRASE_HONESTA = ("Não fiz isso: não tenho uma ação para esse pedido neste PC, "
                 "e não mudei nada.")
