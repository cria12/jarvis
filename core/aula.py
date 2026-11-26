"""Modo Aula: o JARVIS ouve a gravação e sugere o que abrir.

COMO FUNCIONA NA PRÁTICA
Você diz "...vou mostrar como conectar o Claude com o 9router". O assistente:
  1. confirma que há um VERBO-GATILHO ("vou mostrar")
  2. confirma que NÃO há negação ("não vamos usar...")
  3. acha "Claude" no catálogo  -> sugere ABRIR
  4. não acha "9router"         -> sugere BUSCAR no Google
  5. respeita o cooldown de 30 min por ferramenta
  6. enfileira as sugestões; você aprova com um clique entre um slide e outro

REGRA NÚMERO UM: ELE NÃO FALA.
A voz dele entraria na sua gravação. Em Modo Aula toda resposta é texto no
painel, inclusive quando você o chama pelo nome.

POR QUE FILA E NÃO ABERTURA AUTOMÁTICA
Escolha do usuário (Opção B). Numa aula ao vivo, uma janela abrindo errado por
cima da tela custa caro; um cartão ignorado na fila não custa nada. O modo
automático existe como chave de config para quem quiser trocar depois.

POR QUE A EXTRAÇÃO DE TERMOS DESCONHECIDOS NÃO USA LLM
Uma chamada ao modelo por frase custaria ~1 s e ainda erraria. O padrão de um
nome de produto é reconhecível: mistura de letras e dígitos ("9router", "gpt4"),
CamelCase ("LangChain"), ou maiúscula no meio da frase. Determinístico, testável
e instantâneo. E como o resultado vai para uma FILA e não para uma ação, um
falso positivo custa um cartão ignorado.
"""
from __future__ import annotations

import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# Verbos que indicam INTENÇÃO de mostrar/usar algo. Sem um destes, a menção
# vira só registro na linha do tempo — não sugestão.
VERBOS_GATILHO = re.compile(
    r"\b(?:vou|vamos|irei|iremos)\s+(?:\w+\s+){0,2}?"
    r"(?:mostrar|ver|usar|abrir|testar|rodar|demonstrar|conectar|instalar|criar|configurar)\b"
    # `abr(e|a|am|ir|indo)` tem de bater com GATILHO_ABERTURA: aquele decide o
    # que abre sozinho e só é consultado se ESTE deixar passar primeiro. Uma
    # forma verbal presente lá e ausente aqui viraria um pedido de abertura
    # ignorado em silêncio — foi o que aconteceu com "abra" e "abrindo".
    r"|\b(?:mostrar?|mostro|vejam?|veja|olha|olhem|abr(?:e|a|am|ir|indo)|usa|usar|usando|"
    r"conecta|conectar|conectando|instala|instalar|instalando|testa|testar|testando|"
    r"roda|rodar|rodando|configura|configurar|demonstra|demonstrar)\b",
    re.IGNORECASE,
)

# GATILHO DE ABERTURA — a fala que vale como AUTORIZAÇÃO.
#
# Muito mais estreito que VERBOS_GATILHO de propósito. Aquele decide o que
# vira SUGESTÃO (um cartão que você aprova); este decide o que abre SOZINHO,
# sem perguntar. "Vou mostrar o Chrome" propõe; "vamos abrir o Chrome" abre.
#
# Por que só o verbo abrir: numa aula você fala o tempo todo sobre ferramentas
# — "vou usar", "dá pra conectar", "roda no" — e nenhuma dessas frases é um
# pedido para a janela pular na sua frente no meio da gravação. Dizer "abrir"
# é inequívoco, e é justamente por ser inequívoco que ele pode dispensar a
# confirmação.
GATILHO_ABERTURA = re.compile(
    r"\babr(?:e|a|am|ir|indo)\b",
    re.IGNORECASE,
)

# Negação. Se aparecer perto do termo, não sugere nada.
NEGACAO = re.compile(
    r"\b(?:n[ãa]o|nunca|jamais|sem|nada\s+a\s+ver|ao\s+inv[ée]s\s+de|"
    r"em\s+vez\s+de|diferente\s+d[oae]|ao\s+contr[áa]rio\s+d[oae]|"
    r"esque[çc]am?|deixa\s+pra\s+l[áa])\b",
    re.IGNORECASE,
)

# Nome de produto/ferramenta desconhecido: mistura letra e dígito, CamelCase,
# ou termo com maiúscula no meio da frase.
CANDIDATO_PRODUTO = re.compile(
    r"\b(?:"
    r"[a-zA-Z]+\d+[a-zA-Z\d]*"          # gpt4, s3, n8n
    r"|\d+[a-zA-Z]{2,}[a-zA-Z\d]*"      # 9router, 11labs
    r"|[a-z]+[A-Z][a-zA-Z]+"            # langChain
    r"|[A-Z][a-z]+[A-Z][a-zA-Z]+"       # LangChain, OpenAI
    r")\b"
)

# Palavras que passariam pelo regex mas não são ferramentas.
RUIDO = {
    "covid19", "covid", "mp3", "mp4", "pdf", "html5", "css3", "web3",
    "windows11", "windows10", "python3", "ipv4", "ipv6", "wifi", "usb3",
}

# ORAÇÕES. O verbo-gatilho vale para a oração dele, não para a frase inteira.
# Falha vista na simulação de 28/09: "o gemini é bom mas vou mostrar o
# perplexity" sugeria os DOIS — o Gemini só foi comentado. Vírgula não separa
# (é como se listam as ferramentas: "o claude, o gemini e o perplexity").
# "Pesquisem sobre o ciclo de Calvin no Google": o pedido é o TEMA, não o
# Google. Pelo caminho das menções isto virava "abrir Google Chrome".
PEDIDO_PESQUISA = re.compile(
    r"\b(?:pesquis(?:a|e|em|am|ar|ando|amos)|procur(?:a|e|em|am|ar|ando|amos)"
    r"|busc(?:a|am|ar|ando|amos)|busqu(?:e|em))\b\s+"
    r"(?:(?:sobre|por|acerca\s+d[eoa]s?)\s+)?"
    r"(?P<tema>.+?)"
    r"(?:\s+(?:no|na|pelo|pela)\s+(?:google|internet|web|youtube|chatgpt))?"
    r"\s*$",
    re.IGNORECASE,
)

# Maiúsculas que não são produto: o próprio assistente e o que o Whisper
# capitaliza por hábito.
NAO_SAO_PRODUTO = {"jarvis", "eu", "deus", "brasil", "portugal"}

SEPARA_ORACAO = re.compile(
    r"[.;!?]+|,?\s+\b(?:mas|por[ée]m|s[óo]\s+que|entretanto|contudo)\b\s+",
    re.IGNORECASE,
)

# NOMES EM MINÚSCULAS. O Whisper escreve "vou usar o langchain e o llama
# index" — sem a maiúscula no meio que CANDIDATO_PRODUTO procura, e a aula
# não sugeria nada. Depois de um verbo-gatilho, uma palavra com ortografia
# que o português não tem (k, w, y, "ll", "th", "sh", terminação em n/t/k…)
# é quase sempre um nome de produto.
PARECE_ESTRANGEIRA = re.compile(
    r"[kwy]|ll|th|ph|sh|ck|[bcdfghjkpqtvn]$", re.IGNORECASE)
# ...exceto os empréstimos que qualquer aula de tecnologia usa como palavra
# comum: um cartão "buscar prompt" seria só ruído.
EMPRESTIMOS_COMUNS = {
    "prompt", "prompts", "chat", "chatbot", "online", "offline", "download",
    "upload", "link", "links", "app", "apps", "site", "sites", "script",
    "scripts", "token", "tokens", "deploy", "backend", "frontend", "login",
    "email", "notebook", "print", "workflow", "workflows", "agent", "agents",
    "dashboard", "template", "templates", "input", "output", "feedback",
    "software", "hardware", "startup", "post", "posts", "chip", "bit",
    "byte", "bytes", "web", "internet", "click", "check", "slide", "slides",
    "show", "hack", "bug", "bugs", "fake", "ok", "okay", "hoje", "that",
    "the", "with", "and", "for", "you", "key", "keys", "api", "apis",
}
PALAVRAS_VAZIAS = {
    "o", "a", "os", "as", "um", "uma", "uns", "umas", "e", "ou", "de", "do",
    "da", "dos", "das", "no", "na", "nos", "nas", "em", "com", "para", "pra",
    "pro", "por", "pelo", "pela", "que", "como", "esse", "essa", "este",
    "esta", "isso", "isto", "aqui", "agora", "depois", "tambem", "também",
    "nesse", "nessa", "neste", "nesta", "meu", "minha", "seu", "sua", "vez",
    "mais", "muito", "bem", "gente", "voces", "vocês", "ai", "aí", "la", "lá",
    "sobre", "entre", "ate", "até", "so", "só", "ja", "já", "tudo", "todo",
}


def _zonas_de_intencao(texto: str) -> List[tuple]:
    """[(oração inteira, trecho depois do verbo)] para cada oração com verbo.

    A ORAÇÃO inteira serve à negação ("não vamos usar o X" nega antes do
    verbo); o TRECHO DEPOIS DO VERBO serve às menções: o que vem antes do
    "vou mostrar" é comentário, não intenção.
    """
    zonas = []
    for oracao in SEPARA_ORACAO.split(texto or ""):
        m = VERBOS_GATILHO.search(oracao)
        if m:
            zonas.append((oracao, oracao[m.start():]))
    return zonas


def _nomes_minusculos(trecho: str) -> List[str]:
    """"vou usar o langchain e o llama index" -> ["langchain", "llama index"]."""
    palavras = re.findall(r"[a-zA-Z0-9À-ÿ]+", trecho)[1:]     # [0] é o verbo
    nomes, atual, estranho = [], [], False

    def fechar():
        if atual and estranho:
            nomes.append(" ".join(atual))

    for p in palavras:
        chave = _sem_acento(p)
        if chave in PALAVRAS_VAZIAS or chave in EMPRESTIMOS_COMUNS or len(p) < 3:
            fechar()
            atual, estranho = [], False
            continue
        atual.append(p)
        if PARECE_ESTRANGEIRA.search(chave):
            estranho = True
    fechar()
    return nomes


def _nomes_proprios(trecho: str) -> List[str]:
    """"abram o Canva para o esquema" -> ["Canva"]; "vou usar o Visual Studio
    Code" -> ["Visual Studio Code"].

    A maiúscula NO MEIO da frase é o sinal mais forte de nome de produto que
    o Whisper dá — e o único quando o nome é português de forma ("Canva" não
    tem nada de estrangeiro). Visto a 01/10: "Abram o Canva" não sugeria nada.
    """
    palavras = re.findall(r"[A-Za-z0-9À-ÿ]+", trecho)[1:]     # [0] é o verbo
    nomes, atual = [], []
    for p in palavras:
        if p[:1].isupper() and _sem_acento(p) not in NAO_SAO_PRODUTO:
            atual.append(p)
            continue
        if atual:
            nomes.append(" ".join(atual))
        atual = []
    if atual:
        nomes.append(" ".join(atual))
    return nomes


def _temas_de_pesquisa(texto: str) -> List[tuple]:
    """[(oração, tema)] para "pesquisem sobre o ciclo de Calvin no Google"."""
    temas = []
    for oracao in SEPARA_ORACAO.split(texto or ""):
        m = PEDIDO_PESQUISA.search(oracao)
        if m:
            tema = m.group("tema").strip(" ,")
            tema = re.sub(r"^(?:o|a|os|as|um|uma)\s+", "", tema, flags=re.IGNORECASE)
            if len(tema) >= 3:
                temas.append((oracao, tema[:80]))
    return temas


def _sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t or "")
                   if unicodedata.category(c) != "Mn").lower()


@dataclass
class Sugestao:
    id: str
    tipo: str                 # "abrir" | "buscar"
    alvo: str                 # nome da ferramenta ou termo a buscar
    frase: str                # a fala que originou
    em: float
    icone: str = "🔎"
    categoria: str = ""
    estado: str = "pendente"  # pendente | aceita | recusada
    # Nasceu de um pedido explícito de abertura: abre sem esperar aprovação.
    automatica: bool = False

    def para_json(self) -> dict:
        return {**self.__dict__, "idade_s": int(time.time() - self.em)}


@dataclass
class ItemLinha:
    em: float
    tipo: str                 # fala | sugestao | acao | suprimida | nota
    texto: str
    detalhe: str = ""

    def para_json(self) -> dict:
        return {"em": self.em, "tipo": self.tipo, "texto": self.texto,
                "detalhe": self.detalhe,
                "hora": time.strftime("%H:%M:%S", time.localtime(self.em))}


@dataclass
class ModoAula:
    """Estado e lógica de uma sessão de aula."""

    catalogo: object = None
    cooldown: object = None
    perfis: object = None             # Onda 4: filtra sugestões por perfil
    automatico: bool = False          # Opção B: fila por padrão
    max_sugestoes: int = 20

    ativa: bool = False
    iniciada_em: float = 0.0
    sugestoes: Dict[str, Sugestao] = field(default_factory=dict)
    linha: List[ItemLinha] = field(default_factory=list)

    # ------------------------------------------------------------- sessão
    def ativar(self) -> str:
        self.ativa = True
        self.iniciada_em = time.time()
        self.sugestoes.clear()
        self.linha.clear()
        if self.cooldown is not None:
            self.cooldown.limpar()
        self._anotar("nota", "Modo aula iniciado")
        return ("Modo aula ligado. Não vou falar mais nada — as sugestões "
                "aparecem no painel.")

    def desativar(self) -> str:
        duracao = int(time.time() - self.iniciada_em) if self.iniciada_em else 0
        self.ativa = False
        self._anotar("nota", "Modo aula encerrado")
        pendentes = sum(1 for s in self.sugestoes.values() if s.estado == "pendente")
        return (f"Modo aula encerrado após {duracao // 60} minutos. "
                f"{len(self.linha)} eventos registrados"
                + (f", {pendentes} sugestões não usadas." if pendentes else "."))

    # ------------------------------------------------------------ processo
    def processar(self, transcricao: str) -> List[Sugestao]:
        """Analisa uma fala e devolve as sugestões NOVAS que ela gerou."""
        texto = (transcricao or "").strip()
        if not texto or not self.ativa:
            return []

        self._anotar("fala", texto)

        # Só as orações COM verbo-gatilho contam, e dentro delas só o que vem
        # depois do verbo. A negação vale para a oração inteira: é mais seguro
        # perder uma sugestão legítima do que abrir o que o usuário disse que
        # NÃO usaria — mas "o gemini não é bom, mas vou mostrar o perplexity"
        # não pode perder o Perplexity por causa do "não" da outra oração.
        zonas = []
        for oracao, trecho in _zonas_de_intencao(texto):
            if NEGACAO.search(oracao):
                self._anotar("nota", "frase com negação — nada sugerido", oracao[:60])
                continue
            zonas.append(trecho)
        temas = [(o, t) for o, t in _temas_de_pesquisa(texto) if not NEGACAO.search(o)]
        if not zonas and not temas:
            return []
        alvo_texto = " . ".join(zonas)

        # AUTORIZAÇÃO DESTA FALA. Vale só para ferramentas RECONHECIDAS do
        # catálogo — um termo que ele não conhece nunca abre sozinho, porque
        # "abrir" algo desconhecido significaria jogar uma busca na tela no
        # meio da aula. Esses continuam como sugestão.
        abre_sozinho = bool(self.automatico and GATILHO_ABERTURA.search(alvo_texto))

        novas: List[Sugestao] = []
        # Só as PENDENTES contam para deduplicar. Uma sugestão já aceita passa
        # a ser responsabilidade do cooldown — e é ele quem conta as menções
        # repetidas, que viram "Claude — mencionado mais 7 vezes" na linha do
        # tempo. Deduplicar contra as aceitas engolia essa contagem.
        vistos = {_sem_acento(s.alvo) for s in self.sugestoes.values()
                  if s.estado == "pendente"}

        # --- nível 1: ferramentas do catálogo (instantâneo) ---------------
        conhecidas = self.catalogo.mencoes(alvo_texto) if self.catalogo else []
        for f in conhecidas:
            # AS BARREIRAS VÊM PRIMEIRO, e valem também para quem pediu para
            # abrir. Dispensar o cartão de confirmação não pode virar dispensar
            # o perfil e o cooldown — "abrir sem cartão" é uma conveniência,
            # não um passe livre.
            #
            # O perfil ativo decide o que faz sentido oferecer agora. No
            # meio de uma aula ninguém quer um cartão sugerindo o Spotify.
            if (self.perfis is not None
                    and not self.perfis.permite_categoria(f.categoria)):
                self._anotar("suprimida", f.nome,
                             f"fora do perfil {self.perfis.ativo.rotulo}")
                continue
            # O cooldown ganha até do pedido explícito: se ele abriu há dois
            # minutos, o programa JÁ ESTÁ aberto, e reabrir só rouba o foco no
            # meio da gravação.
            if self.cooldown is not None and self.cooldown.em_cooldown(f.nome):
                n = self.cooldown.suprimir(f.nome)
                self._anotar("suprimida", f.nome,
                             f"mencionado mais {n}x — em cooldown")
                continue

            if _sem_acento(f.nome) in vistos:
                # PEDIR PARA ABRIR PROMOVE O CARTÃO QUE JÁ ESTAVA NA FILA.
                #
                # Falha vista ao vivo: "vou mostrar o X" cria a sugestão, e o
                # "vamos abrir o X" que vinha logo depois era descartado pela
                # deduplicação — o pedido explícito não abria nada, justamente
                # na sequência mais natural de uma aula. Aqui ele deixa de ser
                # duplicata e vira a autorização do cartão pendente.
                if abre_sozinho:
                    pendente = next(
                        (s for s in self.sugestoes.values()
                         if s.estado == "pendente"
                         and _sem_acento(s.alvo) == _sem_acento(f.nome)), None)
                    if pendente is not None:
                        pendente.automatica = True
                        self._anotar("acao", f.nome, "você pediu para abrir")
                        novas.append(pendente)
                continue

            s = self._criar("abrir", f.nome, texto,
                            icone=f.icone, categoria=f.categoria)
            s.automatica = abre_sozinho
            if abre_sozinho:
                self._anotar("acao", f"{f.nome}", "você pediu para abrir")
            novas.append(s)
            vistos.add(_sem_acento(f.nome))

        # --- nível 2: termos que parecem produto e não estão no catálogo ---
        nomes_conhecidos = {_sem_acento(f.nome) for f in conhecidas}
        termos = CANDIDATO_PRODUTO.findall(alvo_texto)
        for trecho in zonas:
            termos += _nomes_minusculos(trecho) + _nomes_proprios(trecho)
        # --- nível 3: "pesquisem sobre X" — o tema vira busca --------------
        termos += [tema for _o, tema in temas]
        for termo in termos:
            chave = _sem_acento(termo)
            # Parte de uma ferramenta já achada ("chrome" em "google chrome").
            if any(chave in c or c in chave for c in nomes_conhecidos):
                continue
            if chave in RUIDO or chave in vistos or chave in nomes_conhecidos:
                continue
            if self.catalogo and self.catalogo.resolver(termo):
                continue          # já é conhecido por outro nome
            if self.cooldown is not None and self.cooldown.em_cooldown(termo):
                self.cooldown.suprimir(termo)
                continue
            novas.append(self._criar("buscar", termo, texto))
            vistos.add(chave)

        for s in novas:
            self._anotar("sugestao", f"{s.tipo}: {s.alvo}", s.frase[:70])
        return novas

    def _criar(self, tipo: str, alvo: str, frase: str,
               icone: str = "🔎", categoria: str = "") -> Sugestao:
        s = Sugestao(id=uuid.uuid4().hex[:8], tipo=tipo, alvo=alvo,
                     frase=frase, em=time.time(), icone=icone,
                     categoria=categoria)
        self.sugestoes[s.id] = s
        # Mantém a fila curta: cartão velho e não usado só atrapalha.
        if len(self.sugestoes) > self.max_sugestoes:
            mais_velho = min(self.sugestoes.values(), key=lambda x: x.em)
            self.sugestoes.pop(mais_velho.id, None)
        return s

    # ------------------------------------------------------------ decisão
    def aceitar(self, id_sugestao: str) -> Optional[Sugestao]:
        s = self.sugestoes.get(id_sugestao)
        if s is None or s.estado != "pendente":
            return None
        s.estado = "aceita"
        if self.cooldown is not None:
            self.cooldown.registrar(s.alvo)
        self._anotar("acao", f"{s.tipo}: {s.alvo}", "aprovado por você")
        return s

    def recusar(self, id_sugestao: str) -> bool:
        s = self.sugestoes.get(id_sugestao)
        if s is None:
            return False
        s.estado = "recusada"
        self._anotar("nota", f"sugestão recusada: {s.alvo}")
        return True

    def pendentes(self) -> List[Sugestao]:
        return sorted((s for s in self.sugestoes.values() if s.estado == "pendente"),
                      key=lambda s: -s.em)

    # ------------------------------------------------------------ registro
    def _anotar(self, tipo: str, texto: str, detalhe: str = "") -> None:
        self.linha.append(ItemLinha(em=time.time(), tipo=tipo,
                                    texto=texto, detalhe=detalhe))
        del self.linha[:-500]

    def para_json(self) -> dict:
        return {
            "ativa": self.ativa,
            "automatico": self.automatico,
            "duracao_s": int(time.time() - self.iniciada_em) if self.iniciada_em else 0,
            "pendentes": [s.para_json() for s in self.pendentes()],
            "linha": [i.para_json() for i in self.linha[-60:]],
            "cooldowns": self.cooldown.ativos() if self.cooldown else [],
        }

    # ------------------------------------------------------------ exportar
    def exportar_markdown(self) -> str:
        """A linha do tempo vira roteiro/resumo da aula, de graça."""
        inicio = self.iniciada_em or time.time()
        linhas = [
            f"# Aula — {time.strftime('%d/%m/%Y %H:%M', time.localtime(inicio))}",
            "",
            f"Duração: {int((time.time() - inicio) // 60)} minutos  ",
            f"Eventos: {len(self.linha)}",
            "",
            "## Ferramentas usadas",
            "",
        ]
        usadas = [s for s in self.sugestoes.values() if s.estado == "aceita"]
        if usadas:
            for s in sorted(usadas, key=lambda x: x.em):
                hora = time.strftime("%H:%M", time.localtime(s.em))
                linhas.append(f"- `{hora}` **{s.alvo}** — {s.tipo}")
        else:
            linhas.append("_nenhuma ferramenta foi aberta_")

        linhas += ["", "## Transcrição", ""]
        for item in self.linha:
            if item.tipo != "fala":
                continue
            hora = time.strftime("%H:%M:%S", time.localtime(item.em))
            linhas.append(f"`{hora}` {item.texto}")
            linhas.append("")
        return "\n".join(linhas)
