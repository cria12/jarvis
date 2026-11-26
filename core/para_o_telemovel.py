"""MANDAR PARA O TELEMÓVEL: a rota, um link, a última resposta — para o dono.

Visto no vídeo: "Pinging the quickest route to your phone now". Pede-se ao
PC e a coisa aparece no iPhone. Aqui o caminho até ao iPhone já existia — é
o dos lembretes: o PC pede à VPS pela ponte, a VPS manda pela Evolution para
a conversa "Tu" do WhatsApp. Este módulo só decide O QUE mandar.

Diferente de core/mensagens.py de propósito: lá a mensagem sai para OUTRA
pessoa, e por isso há contacto, texto e "Confirma?". Aqui o destinatário é o
próprio dono e não há nada a confirmar — o pior que pode acontecer é ele
receber no telemóvel uma coisa que não queria, que é o que acontece quando
se carrega no botão errado de "partilhar".

A fronteira entre os dois é a parte delicada: "manda uma mensagem para o
Papai" tem o mesmo verbo. Por isso este detector exige o PRÓPRIO aparelho
como destino ("para o meu telemóvel", "no meu WhatsApp") e recusa tudo o
que tenha um terceiro ("o celular do Papai", "para o Papai no WhatsApp"); e
core/mensagens.py, por sua vez, recusa o "meu telemóvel" como contacto.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional, Tuple
from urllib.parse import quote

# O mesmo teto da ponte (interfaces/ponte.py corta em 1000): cortar AQUI faz
# o PC e a VPS mandarem exatamente o mesmo texto, e o corte fica visível
# ("…") em vez de a mensagem acabar a meio de uma palavra sem aviso.
LIMITE_MENSAGEM = 1000

SEM_LIGACAO = ("Não consegui chegar ao teu telemóvel: a ligação à VPS "
               "está em baixo.")

# ------------------------------------------------------------------ detecção
_APARELHO = r"(?:telem[óo]vel|celular|iphone|telefone|smartphone)"
_ZAP = r"(?:whats\s*app|whats|zap(?:\s*zap)?)"
# O destino que torna o pedido "para mim": o aparelho ou o WhatsApp do dono.
# "para mim" sozinho não chega — "manda isso para mim" dito ao PC é ambíguo
# demais; "para mim no WhatsApp" já não é.
ALVO = re.compile(
    r"(?:(?:para|pra)\s+mim\s+)?"
    r"(?:para|pra|pro|ao|no|na|pelo|por|via)\s+"
    r"(?:o\s+|a\s+)?(?:meu\s+|minha\s+)?"
    r"(?:" + _APARELHO + r"|" + _ZAP + r")\b",
    re.IGNORECASE)
_INTENCAO = (r"(?:(?:eu\s+)?(?:quero\s+que\s+|preciso\s+que\s+)?"
             r"(?:podes|pode|consegues|consegue|queria\s+que|v[êe]\s+se)\s+)?")
# "manda", "me manda", "manda-me", "envia-me", "podes enviar-me".
VERBO = re.compile(
    r"^\s*" + _INTENCAO + r"(?:me\s+)?"
    r"(?:mand[ae]r?|envi[ae]r?|pass[ae]r?|reenvi[ae]r?|partilh[ae]r?|compartilh[ae]r?)"
    r"(?:-me)?\s*",
    re.IGNORECASE)
# Depois do aparelho, "do Papai" é o telemóvel de OUTRA pessoa.
_DE_OUTRO = re.compile(r"^\s+d[oae]s?\s+(?!meu\b|minha\b)\w", re.IGNORECASE)
# "manda para o Papai no WhatsApp: olá" — um terceiro antes do canal. Sem o
# "a" solto: em "a rota para…" ele é o artigo, não a preposição.
_PARA_TERCEIRO = re.compile(r"^(?:para|pra|pro|ao|à)\s+", re.IGNORECASE)
# O destino achado é só o canal ("no WhatsApp", "pelo telemóvel")?
_PELO_CANAL = re.compile(r"^(?:no|na|pelo|por|via)\s", re.IGNORECASE)
_PARA = re.compile(r"\b(?:para|pra|pro|ao|à)\s", re.IGNORECASE)
_TERCEIRO_NO_FIM = re.compile(
    r"\b(?:para|pra|pro|ao|à)\s+(?:o\s+|a\s+)?[\w-]+(?:\s+[\w-]+)?\s*$", re.IGNORECASE)
_DIZENDO = re.compile(r"^(?:a\s+dizer|dizendo|com\s+o\s+texto|escrito)\s*:?\s*",
                      re.IGNORECASE)

ISTO = re.compile(
    r"^(?:isto|isso|aquilo|isso\s+a[íi]|isto\s+aqui|isso\s+que\s+disseste"
    r"|(?:a\s+)?(?:tua\s+|sua\s+)?(?:[úu]ltima\s+)?resposta"
    r"|o\s+que\s+(?:(?:tu|voc[êe])\s+)?(?:acabaste\s+de\s+dizer|acabou\s+de\s+dizer"
    r"|disseste|disse|falaste|falou))$", re.IGNORECASE)
LINK = re.compile(
    r"^(?:o|este|esse|esta|essa|aquele|aquela)\s+"
    r"(?:link|site|url|p[áa]gina|endere[çc]o\s+(?:do\s+site|web))"
    r"(?:\s+(?:aberto|que\s+(?:abriste|abriu|est[áa]\s+aberto)))?$", re.IGNORECASE)
RESUMO = re.compile(
    r"^(?:o\s+)?(?:meu\s+)?(?:resumo|briefing)(?:\s+d[eo]\s+dia|\s+de\s+hoje|\s+di[áa]rio)?$",
    re.IGNORECASE)
ROTA = re.compile(
    r"^(?:a\s+)?(?:rota|caminho|trajeto|trajecto|percurso|navega[çc][ãa]o"
    r"|dire[çc][ãa]o|dire[çc][õo]es)"
    r"(?:\s+(?:mais\s+)?(?:r[áa]pid[oa]|curt[oa]))?"
    r"(?:\s+(?P<prep>para|pra|pro|at[ée]|ao|aos|à|às|a)"
    r"(?:\s+(?P<art>ao|à|o|a|os|as)\b)?\s+(?P<destino>.+))?$",
    re.IGNORECASE)
ENDERECO = re.compile(
    r"^(?:o\s+)?(?:endere[çc]o|morada|localiza[çc][ãa]o|local)"
    r"\s+(?P<prep>d[oae]s?|de)\s+(?P<destino>.+)$", re.IGNORECASE)

# A contração diz o artigo: "pro Continente" é "o Continente", "à praia" é
# "a praia". Para a FRASE falada; o link leva só o nome.
_ARTIGO_DA_PREP = {"pro": "o", "ao": "o", "aos": "os", "à": "a", "às": "as",
                   "do": "o", "da": "a", "dos": "os", "das": "as"}


@dataclass
class Pedido:
    tipo: str              # "rota" | "endereco" | "isto" | "link" | "resumo" | "texto"
    destino: str = ""      # o nome que vai no link ("Continente")
    falado: str = ""       # como dizê-lo ("o Continente")
    texto: str = ""        # o texto livre, em "texto"


def e_o_proprio_telemovel(destino: str) -> bool:
    """"meu telemóvel", "o meu celular", "mim": o destino é o próprio dono.

    Usado por core/mensagens.py para NÃO procurar um contacto chamado
    "meu telemóvel" quando se diz "manda uma mensagem para o meu telemóvel".
    """
    d = re.sub(r"\s+", " ", (destino or "").strip().lower()).strip(" .,!?")
    d = re.sub(r"^(?:o|a)\s+", "", d)
    return bool(re.fullmatch(
        r"mim|(?:mim\s+)?(?:(?:no|pelo)\s+)?(?:o\s+)?(?:meu\s+|minha\s+)"
        r"(?:" + _APARELHO + r"|" + _ZAP + r")"
        r"|(?:" + _APARELHO + r")", d))


def _limpar(t: str) -> str:
    t = re.sub(r"\s*,?\s*por\s+favor\s*$", "", t.strip(), flags=re.IGNORECASE)
    return t.strip(" \t,;.!?")


def _destino(prep: str, art: Optional[str], bruto: str) -> Tuple[str, str]:
    """(nome para o link, como dizer) de "para" + "o" + "Continente"."""
    nome = _limpar(bruto)
    artigo = (art or "").lower()
    if artigo in ("ao", "à"):
        artigo = _ARTIGO_DA_PREP[artigo]
    if not artigo:
        m = re.match(r"^(o|a|os|as)\s+(.+)$", nome, re.IGNORECASE)
        if m:
            artigo, nome = m.group(1).lower(), m.group(2)
    if not artigo:
        artigo = _ARTIGO_DA_PREP.get((prep or "").lower(), "")
    return nome, (f"{artigo} {nome}" if artigo else nome)


def classificar(conteudo: str) -> Pedido:
    """O que mandar, a partir do que sobrou do pedido sem verbo nem destino."""
    c = _limpar(conteudo)
    if not c or ISTO.match(c):
        return Pedido("isto")
    if LINK.match(c):
        return Pedido("link")
    if RESUMO.match(c):
        return Pedido("resumo")
    m = ROTA.match(c)
    if m:
        if not m.group("destino"):
            return Pedido("rota")            # "manda a rota": para onde? (abaixo)
        nome, falado = _destino(m.group("prep"), m.group("art"), m.group("destino"))
        return Pedido("rota", destino=nome, falado=falado)
    m = ENDERECO.match(c)
    if m:
        nome, falado = _destino(m.group("prep"), None, m.group("destino"))
        return Pedido("endereco", destino=nome, falado=falado)
    return Pedido("texto", texto=c)


def detectar(texto: str) -> Optional[Pedido]:
    """O pedido de mandar algo para o telemóvel do PRÓPRIO dono, ou None.

    Recebe o texto já sem o "Jarvis," (core.generator.remover_vocativo).
    """
    t = (texto or "").strip()
    v = VERBO.match(t)
    if not v:
        return None
    # Mensagem para outra pessoa: é de core/mensagens.py. Import tardio
    # porque mensagens.py importa este módulo para a guarda do outro lado.
    from core.mensagens import PADRAO_MENSAGEM

    m = PADRAO_MENSAGEM.match(t)
    if m:
        if not e_o_proprio_telemovel(m.group("destino")):
            return None
        # "manda um WhatsApp para mim: compra pão" — a forma das mensagens,
        # com o próprio dono como contacto. O texto vai como foi dito.
        corpo = (m.group("texto") or "").strip()
        return Pedido("texto", texto=_limpar(corpo)) if corpo else Pedido("isto")
    resto = t[v.end():]
    a = ALVO.search(resto)
    if not a:
        return None
    depois = resto[a.end():]
    if _DE_OUTRO.match(depois):
        return None                          # "o celular do Papai"
    antes = resto[:a.start()].strip(" ,")
    depois = depois.strip()
    if _PARA_TERCEIRO.match(antes):
        return None                          # "para o Papai no WhatsApp"
    if _PELO_CANAL.match(a.group(0)) and _TERCEIRO_NO_FIM.search(antes):
        # "o endereço do Continente para o Papai no WhatsApp": o WhatsApp é o
        # CANAL e o destinatário é o Papai. Só a rota tem direito a um "para"
        # seu ("a rota para o Continente no meu WhatsApp") — e um só.
        if not ROTA.match(antes) or len(_PARA.findall(antes)) > 1:
            return None
    # "uma mensagem para o meu telemóvel: X" — a palavra "mensagem" não é
    # o conteúdo, é só o embrulho.
    antes = re.sub(r"^(?:uma?\s+)?(?:mensagem|msg|recado|nota|lembrete)\b\s*", "",
                   antes, flags=re.IGNORECASE)
    if depois.startswith(":") or _DIZENDO.match(depois):
        # Texto livre: vai como foi dito, sem procurar "isto" ou "rota" nele
        # ("manda para o meu telemóvel: isto é um teste" é um teste).
        livre = _DIZENDO.sub("", depois.lstrip(":").strip(), count=1).strip()
        livre = (f"{antes}: {livre}" if antes else livre).strip()
        return Pedido("texto", texto=livre) if livre else Pedido("isto")
    if _DIZENDO.match(antes):
        return Pedido("texto", texto=_DIZENDO.sub("", antes, count=1).strip())
    conteudo = " ".join(p for p in (antes, depois) if p)
    return classificar(conteudo)


# -------------------------------------------------------------------- links
def link_rota(destino: str) -> str:
    """Mapas da Apple: no iPhone abre a app Mapas já com o caminho."""
    return "https://maps.apple.com/?daddr=" + quote(destino, safe="")


def link_rota_google(destino: str) -> str:
    return "https://www.google.com/maps/dir/?api=1&destination=" + quote(destino, safe="")


def link_lugar(destino: str) -> str:
    return "https://maps.apple.com/?q=" + quote(destino, safe="")


def link_lugar_google(destino: str) -> str:
    return "https://www.google.com/maps/search/?api=1&query=" + quote(destino, safe="")


def _cortar(texto: str) -> str:
    texto = (texto or "").strip()
    if len(texto) <= LIMITE_MENSAGEM:
        return texto
    return texto[:LIMITE_MENSAGEM - 1].rstrip() + "…"


# ------------------------------------------------------------------- estado
class ParaOTelemovel:
    """O que "isto" quer dizer: a última resposta, ou o site que ela abriu.

    Vive no assistente (um por JARVIS): no PC, as respostas do PC; na VPS,
    as que a VPS deu nesse canal. O próprio pedido "manda isto" não conta
    como resposta — senão o segundo "manda isto" mandava "Mandei…".
    """

    def __init__(self) -> None:
        self.ultima_resposta = ""
        self.url_do_ultimo_turno = ""     # o turno anterior abriu um site?
        self.ultima_url = ""              # o último site que o JARVIS abriu

    def anotar_turno(self, resposta: str, url_aberta: str = "") -> None:
        resposta = (resposta or "").strip()
        if not resposta and not url_aberta:
            return
        self.ultima_resposta = resposta or self.ultima_resposta
        self.url_do_ultimo_turno = url_aberta or ""
        if url_aberta:
            self.ultima_url = url_aberta

    def montar(self, pedido: Pedido,
               obter_resumo: Optional[Callable[[], str]] = None
               ) -> Tuple[Optional[str], str]:
        """(mensagem a mandar | None, frase a dizer).

        Sem mensagem, a frase explica porquê ("mandar o quê?") e nada sai.
        """
        if pedido.tipo == "rota":
            if not pedido.destino:
                return None, ("Rota para onde? Diz, por exemplo: manda a rota "
                              "para o Continente para o meu telemóvel.")
            msg = (f"📍 Rota para {pedido.falado}: {link_rota(pedido.destino)}\n"
                   f"Google Maps: {link_rota_google(pedido.destino)}")
            return msg, f"Mandei a rota para {pedido.falado} para o teu telemóvel."
        if pedido.tipo == "endereco":
            msg = (f"📍 {pedido.destino}: {link_lugar(pedido.destino)}\n"
                   f"Google Maps: {link_lugar_google(pedido.destino)}")
            prep = {"o": "do", "a": "da", "os": "dos", "as": "das"}.get(
                pedido.falado.split(" ", 1)[0].lower(), "de")
            return msg, (f"Mandei o endereço {prep} {pedido.destino} para o teu "
                         f"telemóvel.")
        if pedido.tipo == "link":
            if not self.ultima_url:
                return None, ("Não abri nenhum site ainda, por isso não tenho "
                              "link para mandar.")
            return f"🔗 {self.ultima_url}", "Mandei o link para o teu telemóvel."
        if pedido.tipo == "resumo":
            try:
                resumo = (obter_resumo() if obter_resumo else "") or ""
            except Exception:
                resumo = ""
            if not resumo.strip():
                return None, "Não consegui montar o resumo para te mandar."
            return _cortar(resumo), "Mandei o resumo para o teu telemóvel."
        if pedido.tipo == "texto":
            return _cortar(pedido.texto), "Mandei para o teu telemóvel."
        # "isto": o site do pedido anterior, se ele abriu um; senão a resposta.
        if self.url_do_ultimo_turno:
            return f"🔗 {self.url_do_ultimo_turno}", "Mandei o link para o teu telemóvel."
        if self.ultima_resposta:
            return _cortar(self.ultima_resposta), "Mandei para o teu telemóvel."
        return None, "Ainda não disse nada que possa mandar para o teu telemóvel."

    def executar(self, pedido: Pedido, avisar: Optional[Callable[[str], object]],
                 obter_resumo: Optional[Callable[[], str]] = None) -> Tuple[bool, str]:
        """Manda e devolve (enviado?, frase a dizer). Nunca levanta."""
        msg, frase = self.montar(pedido, obter_resumo)
        if msg is None:
            return False, frase
        if avisar is None:
            return False, SEM_LIGACAO
        try:
            ok = avisar(msg)
        except Exception:
            ok = False
        return (True, frase) if ok else (False, SEM_LIGACAO)
