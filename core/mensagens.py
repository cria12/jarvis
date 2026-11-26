# -*- coding: utf-8 -*-
"""Mensagens por voz: "Jarvis, mensagem para o Tiago" -> o que você disser a
seguir vai, corrigido, para o WhatsApp dele.

A CONVERSA TEM TRÊS PASSOS
    1. "Jarvis, mensagem para o Tiago."        -> "Qual é a mensagem para o Tiago?"
    2. "como vai você e que dia você volta para escola"
                                              -> "Vou mandar para o Tiago: Como vai
                                                  você? E que dia você volta para a
                                                  escola? Confirma?"
    3. "sim"                                  -> enviada.
    Também num só fôlego: "mensagem para o Tiago: como vai você".

POR QUE HÁ CONFIRMAÇÃO
    Uma mensagem enviada não volta. E o caminho até ela tem dois tradutores
    que erram: o Whisper (que já ouviu "Heija a Vis" em vez de "Ei Jarvis") e
    a correção do texto. Ouvir a mensagem final antes de ela sair é a única
    hora em que o erro ainda é de graça. Desligável no config
    (mensagens.confirmar), por quem aceitar o risco.

POR QUE A CORREÇÃO É VIGIADA
    O modelo corrige ortografia e pontuação — mas um modelo "corrigindo" pode
    também responder à mensagem, traduzi-la ou enfeitá-la. A saída só é
    aceite se continuar a ser, palavra a palavra, a mesma mensagem; senão fica
    o texto ditado, só com maiúscula e ponto. Mandar o que a pessoa disse com
    uma vírgula a menos é melhor do que mandar o que ela não disse.

DE ONDE VÊM OS NOMES
    O WhatsApp do PC não tem API local para contactos. A lista mora em
    data/contatos.json: importada do iPhone (.vcf), criada por voz ("guarda o
    contacto Tiago, 912 345 678") ou pela linha de comando. Número ditado
    direto também serve.
"""
from __future__ import annotations

import difflib
import os
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

ARQUIVO_CONTATOS = "contatos.json"
PRAZO_PENDENTE_S = 180          # depois disto, a mensagem a meio é esquecida

# --------------------------------------------------------------- detecção
# "vou mandar", "quero enviar", "podes mandar": a intenção antes do verbo.
_INTENCAO = (r"(?:(?:eu\s+)?(?:vou|quero|queria|preciso|pode|podes|consegue|"
             r"consegues|poderia|podia)\s+(?:de\s+)?"
             # 23/10, ao vivo: "Preciso que você mande uma mensagem para…"
             r"(?:que\s+(?:voc[êe]\s+|tu\s+)?)?)?")
_VERBO = _INTENCAO + r"(?:mand[ae]r?|mandes|envi[ae]r?|envies|escrev[ae]r?|escrevas|mandar?)"
_CANAL = r"(?:mensage(?:m|ns)|msg|recado|zap|whats(?:app)?)"
# Onde acaba o nome e começa o recado. "falando" (10/10: "mensagem para o
# papai falando 67" procurava um contacto "papai falando 67").
_DIZENDO = (r"(?:dizendo|a\s+dizer|falando|com\s+a\s+mensagem|"
            r"perguntando|a\s+perguntar|pedindo|a\s+pedir)")
PADRAO_MENSAGEM = re.compile(
    r"^\s*(?:" + _VERBO + r"\s+)?(?:uma?\s+)?" + _CANAL +
    r"(?:\s+(?:no|pelo)\s+whats(?:app)?)?"
    r"\s+(?:para|pra|pro|ao|à|a)\s+(?:o\s+|a\s+)?"
    r"(?P<destino>[^:,.!?]+?)"
    r"(?:(?:\s*[:,.]\s*|\s+(?=" + _DIZENDO + r"\b))"
    r"(?:" + _DIZENDO + r"\s+(?:que\s+)?)?(?P<texto>.+?))?"
    r"\s*[.!?]*\s*$",
    re.IGNORECASE,
)
PADRAO_GUARDAR = re.compile(
    r"^\s*(?:guard[ae]r?|salv[ae]r?|adicion[ae]r?|grav[ae]r?|anot[ae]r?)\s+"
    r"(?:o\s+)?(?:contacto|contato|n[úu]mero|telefone)\s+(?:d[oae]\s+)?"
    r"(?P<nome>[^\d,:+]+?)\s*[,:]?\s*(?:com\s+o\s+n[úu]mero\s+|n[úu]mero\s+|[ée]\s+)?"
    r"(?P<numero>\+?[\d\s().-]{6,})\s*[.!?]*\s*$",
    re.IGNORECASE,
)
SIM = re.compile(r"^\s*(?:sim|pode|pode\s+mandar|manda|envia|confirmo|confirma|"
                 r"isso|isso\s+mesmo|certo|ok|okay|claro|pode\s+enviar|"
                 r"manda\s+a[íi]|envia\s+a[íi])\s*[.!]*\s*$", re.IGNORECASE)
# Resposta à pergunta "Confirma?": "não" basta.
NAO = re.compile(r"^\s*(?:n[ãa]o|cancela\w*|esquece|deixa)\b", re.IGNORECASE)
# Enquanto se espera o TEXTO, só uma ordem explícita cancela: "Não vou." e
# "Para com isso." são mensagens perfeitamente possíveis.
CANCELAR = re.compile(
    r"^\s*(?:cancela\w*|esquece(?:\s+isso)?|deixa(?:\s+pra\s+l[áa])?|"
    r"n[ãa]o\s+(?:manda|envia)(?:\s+nada)?)\s*[.!]*\s*$", re.IGNORECASE)

_NUMEROS_FALADOS = {"zero": "0", "um": "1", "uma": "1", "dois": "2", "duas": "2",
                    "tres": "3", "três": "3", "quatro": "4", "cinco": "5",
                    "seis": "6", "meia": "6", "sete": "7", "oito": "8", "nove": "9"}


def _norm(t: str) -> str:
    sem = unicodedata.normalize("NFKD", t or "")
    return re.sub(r"\s+", " ", "".join(c for c in sem if not unicodedata.combining(c))
                  ).lower().strip(" .,!?")


def numero_falado(texto: str) -> str:
    """Só dígitos (e o + inicial), aceitando "nove um dois" do STT."""
    partes = []
    for p in re.findall(r"\+|\d+|[a-zçãõáéíóúê]+", (texto or "").lower()):
        if p == "+" or p.isdigit():
            partes.append(p)
        elif p in _NUMEROS_FALADOS:
            partes.append(_NUMEROS_FALADOS[p])
        elif p not in ("e", "o", "numero", "número", "mais"):
            return ""                           # palavra que não é número
    num = "".join(partes)
    return num if len(re.sub(r"\D", "", num)) >= 6 else ""


def normalizar_numero(num: str, codigo_pais: str) -> str:
    """Formato internacional sem '+', que é o que o link do WhatsApp quer."""
    so = re.sub(r"[^\d+]", "", num or "")
    if so.startswith("+"):
        return so[1:]
    if so.startswith("00"):
        return so[2:]
    if so.startswith(codigo_pais) and len(so) > 9:
        return so
    return codigo_pais + so.lstrip("0") if len(so) <= 9 else so


def numero_internacional(bruto: str, codigo_pais: str) -> str:
    """Como `normalizar_numero`, mas SEM adivinhar: um número sem indicativo
    só recebe o do país por omissão se tiver a forma de um número de lá.
    Hoje só sabe a forma portuguesa (9 dígitos, começando por 2 ou 9[1-36]);
    noutro país por omissão, sem indicativo, não importa."""
    so = re.sub(r"[^\d+]", "", bruto or "")
    if so.startswith("+") or so.startswith("00"):
        return normalizar_numero(so, codigo_pais)
    if codigo_pais == "351" and re.fullmatch(r"(?:2\d|9[1236])\d{7}", so):
        return "351" + so
    return ""


def numero_valido(numero: str) -> bool:
    """Formas que se sabe verificar; outros países: 8 a 15 dígitos."""
    if numero.startswith("351"):
        return len(numero) == 12
    if numero.startswith("55"):
        return len(numero) in (12, 13)
    return 8 <= len(numero) <= 15


def nome_falavel(nome: str) -> str:
    """"ツ𝓔𝓻𝓲𝓬𝓪 𝓢𝓪𝓷𝓽𝓸𝓼ツ" -> "Erica Santos"; ".Pedro Henrique" -> "Pedro Henrique".

    NFKC converte as letras "matemáticas" decorativas nas letras normais; o
    resto (emojis, símbolos) sai. Fica o que se consegue DIZER.
    """
    t = unicodedata.normalize("NFKC", nome or "")

    def fica(c: str) -> bool:
        if c.isdigit() or c in "'-":
            return True
        # Só letras LATINAS: "ツ" também é letra para o Unicode (katakana),
        # mas ninguém a vai dizer ao microfone.
        return c.isalpha() and unicodedata.name(c, "").startswith("LATIN")

    t = "".join(c if fica(c) else " " for c in t)
    return re.sub(r"\s+", " ", t).strip(" -'")


def detectar(texto: str):
    """("iniciar", destino, texto|None) | ("guardar", nome, numero) | None."""
    t = (texto or "").strip()
    m = PADRAO_GUARDAR.match(t)
    if m and numero_falado(m.group("numero")):
        return ("guardar", m.group("nome").strip(), numero_falado(m.group("numero")))
    m = PADRAO_MENSAGEM.match(t)
    if m:
        destino = m.group("destino").strip()
        # "mensagem para o meu telemóvel" / "para mim": o destinatário é o
        # próprio dono — vai por core/para_o_telemovel.py, sem procurar um
        # contacto chamado "meu telemóvel" nem pedir confirmação.
        from core.para_o_telemovel import e_o_proprio_telemovel

        if e_o_proprio_telemovel(destino):
            return None
        corpo = (m.group("texto") or "").strip() or None
        # "perguntando que horas…": o "que" é da pergunta, não da ligação
        # ("dizendo que vou" → "vou"; "perguntando que horas" → "que horas").
        if corpo and re.search(r"\b(?:perguntando|a\s+perguntar)\s+que\b", t, re.IGNORECASE) \
                and not corpo.lower().startswith("que "):
            corpo = "que " + corpo
        return ("iniciar", destino, corpo)
    return None


# ------------------------------------------------------------ contactos
@dataclass
class Contato:
    nome: str
    numero: str
    apelidos: List[str] = field(default_factory=list)


class Contatos:
    def __init__(self, arquivo: Path):
        self.arquivo = Path(arquivo)
        self.lista: List[Contato] = []
        self._carregar()

    def _carregar(self) -> None:
        try:
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
            self.lista = [Contato(**c) for c in dados.get("contatos", [])]
        except (OSError, ValueError, TypeError):
            self.lista = []

    def _salvar(self) -> None:
        self.arquivo.parent.mkdir(parents=True, exist_ok=True)
        self.arquivo.write_text(json.dumps(
            {"contatos": [c.__dict__ for c in self.lista]},
            ensure_ascii=False, indent=2), encoding="utf-8")

    def adicionar(self, nome: str, numero: str, apelidos=None) -> Contato:
        existente = self.achar_exato(nome)
        if existente is not None:
            existente.numero = numero
            if apelidos:
                existente.apelidos = sorted(set(existente.apelidos) | set(apelidos))
            self._salvar()
            return existente
        c = Contato(nome=nome.strip(), numero=numero, apelidos=list(apelidos or []))
        self.lista.append(c)
        self._salvar()
        return c

    def remover(self, nome: str) -> bool:
        c = self.achar_exato(nome)
        if c is None:
            return False
        self.lista.remove(c)
        self._salvar()
        return True

    def achar_exato(self, nome: str) -> Optional[Contato]:
        alvo = _norm(nome)
        return next((c for c in self.lista if _norm(c.nome) == alvo), None)

    def achar(self, falado: str) -> List[Contato]:
        """Candidatos para um nome FALADO. Mais de um = ambíguo, perguntar.

        Exato (nome ou apelido) > primeiro nome > aproximado. O aproximado
        existe porque o Whisper escreve "Thiago" por "Tiago" — mas com corte
        alto (0,8), porque o preço de errar aqui é mandar a outra pessoa.
        """
        alvo = _norm(re.sub(r"^(?:o|a|meu|minha)\s+", "", falado or "", flags=re.I))
        if not alvo:
            return []
        exatos = [c for c in self.lista
                  if alvo == _norm(c.nome) or alvo in (_norm(a) for a in c.apelidos)]
        if exatos:
            return exatos
        primeiro = [c for c in self.lista if _norm(c.nome).split(" ")[0] == alvo]
        if primeiro:
            return primeiro
        chaves = {_norm(c.nome): c for c in self.lista}
        perto = difflib.get_close_matches(alvo, list(chaves), n=2, cutoff=0.8)
        return [chaves[p] for p in perto]

    def importar_vcf(self, caminho: Path, codigo_pais: str,
                     min_digitos: int = 4) -> tuple:
        """Contactos exportados do iPhone (Contactos > partilhar > .vcf).

        Devolve (importados, [(nome, motivo), ...] dos que ficaram de fora).
        Nada é deixado de fora em silêncio: cada exclusão tem um motivo.

        O que o ficheiro real do usuário (28/09) mostrou que era preciso:
          - `waid=` é o número EXATO do WhatsApp; ganha do texto do TEL;
          - `item3.TEL` (formato de alguns iPhones) também é telefone;
          - códigos de serviço (190, *555, 10315) não são telemóveis;
          - número sem indicativo que não é português válido não se adivinha;
          - nomes decorados (𝓔𝓻𝓲𝓬𝓪) viram letras normais, para serem ditos;
          - DOIS contactos com o mesmo nome e números diferentes ficam os dois
            (antes o segundo "Tiago" apagava o primeiro).
        """
        texto = Path(caminho).read_text(encoding="utf-8", errors="replace")
        importados, fora = 0, []
        for bloco in re.split(r"BEGIN:VCARD", texto, flags=re.I)[1:]:
            fn = re.search(r"^FN[^:]*:(.+)$", bloco, re.M | re.I)
            nome = nome_falavel(fn.group(1)) if fn else ""
            if not nome:
                continue
            if re.fullmatch(r"[+\d\s-]+", nome):
                fora.append((nome, "o nome é só um número"))
                continue
            tels = re.findall(r"^(?:item\d+\.)?TEL([^:]*):(.+)$", bloco, re.M | re.I)
            if not tels:
                fora.append((nome, "sem telefone"))
                continue
            params, bruto = tels[0]
            waid = re.search(r"waid=(\d+)", params, re.I)
            digitos = re.sub(r"\D", "", bruto)
            if len(digitos) < min_digitos or bruto.strip().startswith("*") \
                    or (len(digitos) < 8 and not waid):
                fora.append((nome, f"número de serviço ({bruto.strip()})"))
                continue
            numero = waid.group(1) if waid else numero_internacional(bruto, codigo_pais)
            if not numero:
                fora.append((nome, f"número sem indicativo e não português "
                                   f"({bruto.strip()}) — não adivinho o país"))
                continue
            if not numero_valido(numero):
                fora.append((nome, f"número mal formado ({bruto.strip()})"))
                continue
            if any(c.numero == numero and _norm(c.nome) == _norm(nome)
                   for c in self.lista):
                continue                       # já estava, igualzinho
            self.lista.append(Contato(nome=nome, numero=numero))
            importados += 1
        self._salvar()
        return importados, fora


# ----------------------------------------------------------- correção
PROMPT_CORRECAO = (
    "Você é um revisor de texto. Recebe uma mensagem de WhatsApp que foi "
    "DITADA por voz e transcrita automaticamente. Devolva a MESMA mensagem com "
    "ortografia, acentuação, pontuação, maiúsculas e concordância corretas em "
    "português. Regras: não responda à mensagem; não acrescente nem remova "
    "ideias; mantenha as MESMAS palavras que a pessoa usou, sem trocar por "
    "sinônimos (só corrija a escrita delas e abreviações como vc -> você); "
    "não mude o tom (se for informal, continua informal); não traduza; "
    "não use aspas nem emojis; separe perguntas com ponto de interrogação. "
    "Escreva APENAS a mensagem corrigida, sem comentários."
)


def acabamento(texto: str) -> str:
    """Correção mínima e determinística: maiúscula inicial e ponto final."""
    t = re.sub(r"\s+", " ", (texto or "")).strip().strip("\"'“”«»")
    if not t:
        return t
    t = t[0].upper() + t[1:]
    if t[-1] not in ".!?…":
        pergunta = re.match(r"^(?:como|que|qual|quais|quando|onde|quem|por\s*que|"
                            r"quanto|quantos|será|vais|vai|você|tu)\b", t, re.I)
        t += "?" if pergunta else "."
    return t


def _palavras(t: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", _norm(t))


# Palavras pequenas que uma correção pode pôr ou tirar ("volta para A escola").
FUNCIONAIS = {"a", "o", "as", "os", "e", "de", "da", "do", "das", "dos", "que",
              "em", "na", "no", "nas", "nos", "um", "uma", "e", "se", "me", "te",
              "lhe", "com", "por", "para", "pra", "ao", "aos", "pelo", "pela",
              "pelos", "pelas", "num", "numa"}
# Abreviações de conversa que a correção deve poder expandir.
ABREVIACOES = {"vc": "voce", "vcs": "voces", "tb": "tambem", "tbm": "tambem",
               "pq": "porque", "q": "que", "hj": "hoje", "td": "tudo",
               "blz": "beleza", "msg": "mensagem", "obg": "obrigado",
               "cmg": "comigo", "ctg": "contigo", "dps": "depois", "agr": "agora",
               "mt": "muito", "mto": "muito", "ta": "esta", "to": "estou",
               "n": "nao", "s": "sim", "pra": "para", "pro": "para o"}


def _parecidas(orig: List[str], novo: List[str]) -> bool:
    """Um trecho trocado é CORREÇÃO (escrita, abreviação) ou é OUTRA palavra?"""
    a = " ".join(ABREVIACOES.get(w, w) for w in orig)
    b = " ".join(novo)
    if a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.75:
        return True
    # Palavra por palavra, formas do MESMO verbo/nome também passam: é a
    # correção de concordância que se pediu ("nós vai" -> "nós vamos",
    # "eu foi" -> "eu fui", "me liga" -> "me ligue"). Sinónimo não passa:
    # "vai" -> "está" não tem início comum nem grafia parecida.
    if len(orig) != len(novo):
        return False
    for x, y in zip((ABREVIACOES.get(w, w) for w in orig), novo):
        if x == y or (x in FUNCIONAIS and y in FUNCIONAIS):
            continue            # "no mercado" -> "ao mercado"
        prefixo = len(os.path.commonprefix([x, y]))
        if prefixo < 2 and difflib.SequenceMatcher(None, x, y).ratio() < 0.6:
            return False
    return True


def correcao_aceitavel(original: str, corrigido: str) -> bool:
    """A saída do modelo ainda é a MESMA mensagem, com as MESMAS palavras?

    Compara palavra a palavra (sem acento nem pontuação). Passa: acentos,
    maiúsculas, pontuação, "vc" -> "você", "pao" -> "pão", uma preposição
    acrescentada. Não passa: responder à mensagem, acrescentar ideias, nem
    trocar palavras por sinónimos — visto ao vivo (28/09): "como vai você"
    virou "Como você está?". Pediu-se correção, não reescrita.
    """
    a, b = _palavras(original), _palavras(corrigido)
    if not a or not b:
        return False
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert" and all(w in FUNCIONAIS for w in b[j1:j2]):
            continue
        if tag == "delete" and all(w in FUNCIONAIS for w in a[i1:i2]):
            continue
        if tag == "replace" and _parecidas(a[i1:i2], b[j1:j2]):
            continue
        return False
    return True


# EXEMPLOS, porque um modelo de 8B aprende mais com três pares do que com um
# parágrafo de regras. Medido (28/09): só com as regras, "chego as oito" saía
# sem crase e duas perguntas seguidas saíam como uma, em 2 de cada 3
# tentativas. Cada exemplo ensina uma das falhas vistas: perguntas separadas,
# crase e acentos, abreviação de chat — e todos mantêm as palavras.
EXEMPLOS_CORRECAO = [
    ("como vai voce e quando voce vem", "Como vai você? E quando você vem?"),
    ("chego as sete nao esquece do pao", "Chego às sete. Não esquece do pão."),
    ("vc ja comeu hj", "Você já comeu hoje?"),
]


def limpar_saida_do_modelo(t: str) -> str:
    t = re.sub(r"<think>.*?</think>", "", t or "", flags=re.S)
    t = re.sub(r"^\s*(?:mensagem\s+corrigida|corre[çc][ãa]o|texto)\s*:\s*", "", t, flags=re.I)
    t = t.strip().strip("\"'“”«»").strip()
    return re.sub(r"\s+", " ", t)


def corrigir(texto: str, gerar: Optional[Callable[[List[dict]], str]]) -> str:
    """Texto corrigido pelo modelo, se ele se comportar; senão, o acabamento."""
    base = acabamento(texto)
    if gerar is None:
        return base
    mensagens = [{"role": "system", "content": PROMPT_CORRECAO}]
    for ditado, corrigido in EXEMPLOS_CORRECAO:
        mensagens += [{"role": "user", "content": ditado},
                      {"role": "assistant", "content": corrigido}]
    mensagens.append({"role": "user", "content": texto.strip()})
    try:
        saida = limpar_saida_do_modelo(gerar(mensagens))
    except Exception:
        return base
    if saida and correcao_aceitavel(texto, saida):
        return acabamento(saida)
    return base


# ------------------------------------------------------- a conversa
@dataclass
class Pendente:
    etapa: str                 # "escolher" | "texto" | "confirmar"
    contato: Optional[Contato]
    texto: str = ""
    desde: float = field(default_factory=time.time)
    candidatos: List[Contato] = field(default_factory=list)
    corpo: Optional[str] = None          # texto dito junto com o pedido

ORDINAIS = {"primeiro": 0, "primeira": 0, "segundo": 1, "segunda": 1,
            "terceiro": 2, "terceira": 2, "ultimo": -1, "ultima": -1}


class Mensageiro:
    """Guarda a conversa a meio e fala as frases de cada passo.

    Não envia nada sozinho: quem envia é `enviar(numero, texto) -> (ok, msg)`,
    injetado (o adaptador do WhatsApp em produção, um dublê nos testes).
    """

    def __init__(self, pasta: Path, enviar: Callable, codigo_pais: str = "351",
                 confirmar: bool = True, gerar: Optional[Callable] = None):
        self.contatos = Contatos(Path(pasta) / ARQUIVO_CONTATOS)
        self.enviar = enviar
        self.codigo_pais = codigo_pais
        self.confirmar = confirmar
        self.gerar = gerar
        self.pendente: Optional[Pendente] = None

    # -- estado
    @property
    def aguardando(self) -> bool:
        if self.pendente and time.time() - self.pendente.desde > PRAZO_PENDENTE_S:
            self.pendente = None
        return self.pendente is not None

    # -- passos
    def iniciar(self, destino: str, corpo: Optional[str]) -> str:
        numero = numero_falado(destino)
        if numero:
            contato = Contato(nome=destino.strip(),
                              numero=normalizar_numero(numero, self.codigo_pais))
        else:
            achados = self.contatos.achar(destino)
            if not achados:
                return (f"Não tenho o contacto {destino}. Diga o número, ou guarde "
                        f"assim: guarda o contacto {destino}, e o número.")
            if len(achados) > 1:
                return self._perguntar_qual(achados[:3], corpo)
            contato = achados[0]
        return self._com_contato(contato, corpo)

    def _com_contato(self, contato: Contato, corpo: Optional[str]) -> str:
        self.pendente = Pendente(etapa="texto", contato=contato)
        if corpo:
            return self.receber_texto(corpo)
        return f"Qual é a mensagem para {contato.nome}?"

    def _perguntar_qual(self, candidatos: List[Contato], corpo: Optional[str]) -> str:
        """Dois "Tiago" na agenda: o nome não decide, o FIM do número decide.

        É o que se sabe dizer sem abrir o telemóvel — e é o que distingue
        duas pessoas com o mesmo nome, ao contrário de "o primeiro"."""
        self.pendente = Pendente(etapa="escolher", contato=None,
                                 candidatos=candidatos, corpo=corpo)
        opcoes = "; ".join(f"{c.nome}, número acabado em {c.numero[-3:]}"
                           for c in candidatos)
        return (f"Tenho {len(candidatos)} com esse nome: {opcoes}. Qual deles? "
                f"Diga o final do número.")

    def escolher(self, falado: str) -> str:
        p = self.pendente
        if CANCELAR.match(falado) or NAO.match(falado):
            self.pendente = None
            return "Cancelado, não mandei nada."
        digitos = re.sub(r"\D", "", numero_falado(falado) or falado)
        if len(digitos) < 2:
            digitos = "".join(_NUMEROS_FALADOS.get(w, "")
                              for w in _norm(falado).split())
        escolhido = None
        if len(digitos) >= 2:
            quais = [c for c in p.candidatos if c.numero.endswith(digitos)]
            escolhido = quais[0] if len(quais) == 1 else None
        if escolhido is None:
            for palavra in _norm(falado).split():
                if palavra in ORDINAIS:
                    i = ORDINAIS[palavra]
                    if -len(p.candidatos) <= i < len(p.candidatos):
                        escolhido = p.candidatos[i]
                    break
        if escolhido is None:
            return ("Não percebi qual. Diga o final do número, por exemplo: o "
                    f"que acaba em {p.candidatos[0].numero[-3:]}.")
        return self._com_contato(escolhido, p.corpo)

    def receber_texto(self, falado: str) -> str:
        p = self.pendente
        if CANCELAR.match(falado):
            self.pendente = None
            return "Cancelado, não mandei nada."
        p.texto = corrigir(falado, self.gerar)
        p.etapa = "confirmar"
        p.desde = time.time()
        if not self.confirmar:
            return self._enviar_agora()
        return f"Vou mandar para {p.contato.nome}: {p.texto} Confirma?"

    def responder_confirmacao(self, falado: str) -> str:
        if SIM.match(falado):
            return self._enviar_agora()
        if NAO.match(falado):
            self.pendente = None
            return "Cancelado, não mandei nada."
        # Qualquer outra coisa: a pessoa está a DITAR DE NOVO a mensagem.
        return self.receber_texto(falado)

    def continuar(self, falado: str) -> str:
        if self.pendente.etapa == "escolher":
            return self.escolher(falado)
        if self.pendente.etapa == "texto":
            return self.receber_texto(falado)
        return self.responder_confirmacao(falado)

    def _enviar_agora(self) -> str:
        p, self.pendente = self.pendente, None
        ok, detalhe = self.enviar(p.contato.numero, p.texto)
        if ok:
            return f"Mensagem enviada para {p.contato.nome}."
        return f"Não consegui mandar para {p.contato.nome}: {detalhe}"

    def guardar(self, nome: str, numero: str) -> str:
        c = self.contatos.adicionar(nome.strip().title(),
                                    normalizar_numero(numero, self.codigo_pais))
        return f"Guardei {c.nome} com o número {c.numero}."
