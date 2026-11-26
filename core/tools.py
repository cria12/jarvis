"""Definição e despacho das ferramentas expostas ao LLM.

POR QUE O PROMPT É TÃO INSISTENTE
Medido com o qwen3:8b: com uma instrução branda ("use as ferramentas quando
fizer sentido"), o modelo respondeu "Quem ganhou a Copa do Mundo de 2026?" de
memória, sem buscar. Com a regra dura abaixo, acertou 7 de 7 decisões — busca
para fatos, resposta direta para saudação, conta e piada. A diferença inteira
está em dizer ao modelo, com todas as letras, que o conhecimento interno dele
não é confiável.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from core.config import FerramentasCfg

NOME_BUSCA = "buscar_na_web"
NOME_ABRIR = "abrir_no_computador"
NOME_JANELAS = "organizar_janelas"
NOME_FOCO = "focar_janela"
NOME_ARQUIVOS = "buscar_arquivo"
NOME_ABRIR_ARQ = "abrir_arquivo"
NOME_TELA = "ler_tela"
NOME_COMANDO = "executar_comando_nomeado"

# Cada ferramenta declara a CAPACIDADE que exige. O SecurityManager decide se
# passa; nenhuma ferramenta decide sozinha. Uma entrada ausente aqui é negada
# por padrão — ver core/seguranca.py.
CAPACIDADE_DA_FERRAMENTA = {
    NOME_BUSCA: "buscar_web",
    NOME_ABRIR: "abrir_app",
    NOME_JANELAS: "organizar_janelas",
    NOME_FOCO: "organizar_janelas",
    NOME_ARQUIVOS: "buscar_arquivos",
    NOME_ABRIR_ARQ: "abrir_app",
    NOME_TELA: "ler_tela",
    NOME_COMANDO: "executar_comando",
}

INSTRUCAO_FERRAMENTAS = """
REGRA ABSOLUTA SOBRE FATOS: seu conhecimento interno é desatualizado e não confiável. Para QUALQUER pergunta que envolva um fato verificável — pessoas, empresas, datas, eventos, esportes, notícias, preços, produtos, lugares, definições técnicas, "quem", "quando", "onde", "quanto custa" — você DEVE chamar a ferramenta de busca. Nunca responda esse tipo de pergunta de memória, mesmo que ache que sabe.

Responda sem ferramenta apenas para: saudações, bate-papo, opinião, contas simples e pedidos para reformular algo que já foi dito.

Quando o usuário pedir para abrir, iniciar, executar ou mostrar um programa ou site, chame a ferramenta de abertura.
""".strip()


def definicoes(cfg: FerramentasCfg) -> List[dict]:
    """Só declara as ferramentas que estão realmente habilitadas.

    Declarar uma ferramenta desligada seria pior que não ter nenhuma: o modelo
    a chamaria, receberia erro e responderia confuso.
    """
    ferramentas: List[dict] = []
    if not cfg.habilitadas:
        return ferramentas

    if cfg.comandos.habilitados and cfg.comandos.lista:
        nomes = ", ".join(f'"{c.nome}"' for c in cfg.comandos.lista)
        ferramentas.append({
            "type": "function",
            "function": {
                "name": NOME_COMANDO,
                "description": (
                    "Executa um comando do catálogo do usuário. Só existem "
                    f"estes: {nomes}. Nunca invente um nome que não esteja "
                    "nesta lista."),
                "parameters": {
                    "type": "object",
                    "properties": {"nome": {
                        "type": "string",
                        "description": "nome exato do comando no catálogo"}},
                    "required": ["nome"],
                },
            },
        })

    if cfg.web.habilitada:
        ferramentas.append({
            "type": "function",
            "function": {
                "name": NOME_BUSCA,
                "description": (
                    "Busca informação atual na internet e devolve trechos de "
                    "páginas reais. Use para qualquer fato verificável."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "consulta": {
                            "type": "string",
                            "description": "Termos de busca, em português, curtos e específicos.",
                        }
                    },
                    "required": ["consulta"],
                },
            },
        })

    if cfg.apps.habilitada and (cfg.apps.permitidos or cfg.sites):
        disponiveis = ", ".join(sorted(list(cfg.apps.permitidos) + list(cfg.sites)))
        ferramentas.append({
            "type": "function",
            "function": {
                "name": NOME_ABRIR,
                "description": (
                    "Abre um programa ou site no computador do usuário. "
                    f"Opções disponíveis: {disponiveis}."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "alvo": {
                            "type": "string",
                            "description": "Nome do programa ou site a abrir.",
                        }
                    },
                    "required": ["alvo"],
                },
            },
        })

    if cfg.janelas.habilitada:
        ferramentas.append({
            "type": "function",
            "function": {
                "name": NOME_JANELAS,
                "description": (
                    "Organiza as janelas abertas dentro do monitor, dividindo "
                    "o espaço entre elas."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "layout": {
                            "type": "string",
                            "enum": ["auto", "lado_a_lado", "tres_colunas",
                                     "grade", "principal_lateral", "foco"],
                            "description": "Como dividir a tela. 'auto' escolhe pelo número de janelas.",
                        }
                    },
                },
            },
        })
        ferramentas.append({
            "type": "function",
            "function": {
                "name": NOME_FOCO,
                "description": (
                    "Deixa uma janela em destaque ocupando a tela e minimiza "
                    "as outras."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "alvo": {"type": "string",
                                 "description": "Nome ou parte do título da janela."}
                    },
                    "required": ["alvo"],
                },
            },
        })

    if cfg.arquivos.habilitada:
        ferramentas.append({
            "type": "function",
            "function": {
                "name": NOME_ARQUIVOS,
                "description": (
                    "Procura arquivos no computador do usuário por nome ou "
                    "conteúdo, nas pastas pessoais dele."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "termo": {"type": "string",
                                  "description": "O que procurar."},
                        "dias": {"type": "integer",
                                 "description": "Só arquivos alterados nos últimos N dias."},
                        "extensoes": {"type": "array", "items": {"type": "string"},
                                      "description": "Filtrar por extensão, ex: ['.pdf']."},
                    },
                    "required": ["termo"],
                },
            },
        })

    if cfg.tela.habilitada:
        ferramentas.append({
            "type": "function",
            "function": {
                "name": NOME_TELA,
                "description": (
                    "Lê o que está escrito na tela do usuário agora, por OCR. "
                    "Use quando ele perguntar sobre o que está vendo."
                ),
                "parameters": {"type": "object", "properties": {}},
            },
        })
    return ferramentas


def _nada_encontrado(termo: str, dias, exts) -> str:
    """A frase de "não achei" diz O QUE se procurou — com filtros, sem termo."""
    tipo = ""
    if exts:
        tipo = {".pdf": "PDF", ".xlsx": "planilha", ".docx": "documento Word",
                ".pptx": "apresentação", ".png": "imagem", ".jpg": "imagem",
                ".mp4": "vídeo", ".txt": "texto"}.get(str(exts[0]).lower(), "arquivo")
    quando = {1: " de hoje", 2: " de ontem", 7: " desta semana",
              31: " deste mês"}.get(int(dias) if dias else 0, "")
    tipo = tipo or "arquivo"
    nenhum = "nenhuma" if tipo in ("planilha", "apresentação", "imagem") else "nenhum"
    alvo = f"{tipo} com '{termo}'{quando}" if termo else f"{tipo}{quando}"
    return f"não achei {nenhum} {alvo} nas suas pastas"


class Ferramentas:
    """Executa o que o modelo pediu, dentro dos limites do config."""

    def __init__(self, cfg: FerramentasCfg, catalogo=None, seguranca=None,
                 janelas=None, plugins=None):
        self.cfg = cfg
        self.catalogo = catalogo      # adapters.catalogo.Catalogo
        self.seguranca = seguranca    # core.seguranca.SecurityManager
        self.janelas = janelas        # adapters.janelas.GerenciadorJanelas
        self.plugins = plugins        # core.plugins.GerenciadorPlugins
        # Resolvido uma vez, na construção: procurar o executável a cada
        # chamada faria uma varredura de disco no meio de um turno de voz.
        from adapters.tools import resolver_navegador

        self.navegador = resolver_navegador(cfg.navegador)
        # Caminhos da última busca de arquivos, para "mostra na pasta"
        # (core/controlo_pc.py) saber de que arquivo se fala.
        self.ultimos_arquivos: List[str] = []

    def executar(self, nome: str, argumentos: Dict) -> dict:
        """Despacha uma chamada. Sempre devolve dict, nunca levanta.

        Uma ferramenta que estoura no meio de um turno de voz deixaria o
        assistente mudo; melhor devolver o erro como texto e deixá-lo explicar
        o que houve.
        """
        # PORTÃO DE SEGURANÇA — antes de qualquer efeito colateral.
        if self.seguranca is not None:
            capacidade = CAPACIDADE_DA_FERRAMENTA.get(nome)
            if capacidade is None and self.plugins is not None:
                # Plugin: a capacidade vem do que ELE declarou, e o carregador
                # já recusou quem declarou uma que não existe. O portão aqui
                # continua sendo o mesmo — nada entra sem capacidade válida.
                capacidade = self.plugins.capacidade_de(nome)
            if capacidade is None:
                return {"ok": False, "tipo": "negada",
                        "texto": f"a ferramenta '{nome}' não declara capacidade "
                                 f"e por isso está bloqueada"}
            pode, motivo = self.seguranca.permite(capacidade)
            if not pode:
                return {"ok": False, "tipo": "negada", "texto": motivo}

        try:
            if nome == NOME_BUSCA:
                return self._buscar(str(argumentos.get("consulta", "")).strip())
            if nome == NOME_ABRIR:
                return self._abrir(str(argumentos.get("alvo", "")).strip())
            if nome == NOME_JANELAS:
                return self._organizar(str(argumentos.get("layout", "auto")).strip())
            if nome == NOME_FOCO:
                return self._focar(str(argumentos.get("alvo", "")).strip())
            if nome == NOME_ARQUIVOS:
                return self._buscar_arquivo(argumentos)
            if nome == NOME_ABRIR_ARQ:
                return self._abrir_arquivo(str(argumentos.get("caminho", "")).strip())
            if nome == NOME_TELA:
                return self._ler_tela()
            if nome == NOME_COMANDO:
                return self._comando(str(argumentos.get("nome", "")).strip())
            if self.plugins is not None and nome in self.plugins.plugins:
                return self.plugins.executar(nome, argumentos)
            return {"ok": False, "tipo": "desconhecida",
                    "texto": f"ferramenta desconhecida: {nome}"}
        except Exception as exc:
            return {"ok": False, "tipo": nome,
                    "texto": f"falha na ferramenta: {type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------ web
    def _buscar(self, consulta: str) -> dict:
        from adapters.tools import buscar_web, formatar_para_prompt

        if not consulta:
            return {"ok": False, "tipo": "web", "texto": "consulta vazia"}
        if not self.cfg.web.habilitada:
            return {"ok": False, "tipo": "web",
                    "texto": "a busca na web está desligada no config.yaml"}

        # Abre a página de resultados ANTES de esperar a busca terminar: o
        # navegador leva um tempo para pintar, e assim ele já está carregando
        # enquanto o ddgs devolve os trechos que serão falados.
        url_aberta = ""
        if self.cfg.web.abrir_no_navegador:
            from adapters.tools import abrir_url, montar_url_busca

            url_aberta = montar_url_busca(consulta, self.cfg.web.url_busca)
            abrir_url(url_aberta, navegador=self.navegador)

        r = buscar_web(consulta, n=self.cfg.web.resultados,
                       regiao=self.cfg.web.regiao, timeout=self.cfg.web.timeout_s)
        if not r.ok:
            return {"ok": False, "tipo": "web", "consulta": consulta,
                    "texto": r.erro or "a busca não retornou resultados",
                    "elapsed_ms": round(r.elapsed_ms, 1)}
        return {
            "ok": True,
            "tipo": "web",
            "consulta": consulta,
            "texto": formatar_para_prompt(r, self.cfg.web.max_chars_contexto),
            "elapsed_ms": round(r.elapsed_ms, 1),
            "url_aberta": url_aberta,
            "fontes": [
                {"citation": f"{i.titulo} — {i.dominio}", "file_name": i.dominio,
                 "source_path": i.url, "page": -1, "section": "web",
                 "score": 0.0, "text": i.trecho}
                for i in r.itens
            ],
        }

    # --------------------------------------------------------- janelas
    def _organizar(self, layout: str) -> dict:
        if self.janelas is None:
            return {"ok": False, "tipo": "janelas",
                    "texto": "o gerenciador de janelas não está disponível"}
        r = self.janelas.organizar(layout or "auto")
        return {"ok": r.get("ok", False), "tipo": "janelas", **r}

    def _focar(self, alvo: str) -> dict:
        if self.janelas is None:
            return {"ok": False, "tipo": "janelas",
                    "texto": "o gerenciador de janelas não está disponível"}
        r = self.janelas.focar_em(alvo)
        return {"ok": r.get("ok", False), "tipo": "janelas", **r}

    # -------------------------------------------------- arquivos e tela
    def _raizes(self):
        cfg = self.cfg.arquivos
        if cfg.raizes:
            return cfg.raizes
        from adapters.arquivos import raizes_padrao

        return raizes_padrao()

    def _buscar_arquivo(self, argumentos: Dict) -> dict:
        from adapters.arquivos import buscar

        termo = str(argumentos.get("termo", "")).strip()
        dias = argumentos.get("dias")
        exts = argumentos.get("extensoes")
        if not termo and not (dias or exts):
            return {"ok": False, "tipo": "arquivos", "texto": "termo vazio"}
        achados = buscar(termo, raizes=self._raizes(),
                         limite=self.cfg.arquivos.limite,
                         dias=int(dias) if dias else None,
                         extensoes=exts if isinstance(exts, list) else None)
        if not achados:
            return {"ok": False, "tipo": "arquivos", "termo": termo,
                    "texto": _nada_encontrado(termo, dias, exts)}
        self.ultimos_arquivos = [a.caminho for a in achados]
        return {
            "ok": True, "tipo": "arquivos", "termo": termo,
            "arquivos": [a.para_json() for a in achados],
            "texto": "\n".join(f"[{i}] {a.nome} — {a.pasta}"
                               for i, a in enumerate(achados, 1)),
            "fontes": [{"citation": a.nome, "file_name": a.nome,
                        "source_path": a.caminho, "page": -1,
                        "section": a.para_json()["modificado_txt"],
                        "score": 0.0, "text": a.pasta}
                       for a in achados],
        }

    def _abrir_arquivo(self, caminho: str) -> dict:
        from adapters.arquivos import abrir_arquivo

        ok, msg = abrir_arquivo(caminho, raizes=self._raizes())
        nome = caminho.rsplit("\\", 1)[-1] if caminho else ""
        return {"ok": ok, "tipo": "abrir",
                "texto": f"Abri o {nome} pra você." if ok else f"Não consegui: {msg}"}

    def _ler_tela(self) -> dict:
        from adapters.tela import ler_tela

        r = ler_tela(timeout=self.cfg.tela.timeout_s)
        if not r.ok:
            return {"ok": False, "tipo": "tela", "texto": r.erro}
        return {
            "ok": True, "tipo": "tela",
            "texto": r.resumo_para_prompt(self.cfg.tela.max_chars_contexto),
            "linhas": len(r.linhas), "elapsed_ms": r.elapsed_ms,
        }

    # -------------------------------------------------------- comandos
    def _achar_comando(self, nome: str):
        """Casa por nome, ignorando caixa e acento — a fala erra os dois."""
        from core.aula import _sem_acento

        alvo = _sem_acento(nome)
        if not alvo:
            return None
        for c in self.cfg.comandos.lista:
            if _sem_acento(c.nome) == alvo:
                return c
        # Só depois tenta parcial: exato primeiro evita que "backup" rode
        # "backup completo do disco" quando os dois existem.
        for c in self.cfg.comandos.lista:
            if alvo in _sem_acento(c.nome):
                return c
        return None

    def _comando(self, nome: str) -> dict:
        """Roda um comando NOMEADO. Nada fora do catálogo do config roda aqui.

        O nome vindo do modelo (ou da fala) nunca vira linha de comando: ele
        só serve para ACHAR uma entrada que você escreveu. Se não achar, não
        executa nada — o pior resultado possível é "não conheço esse comando",
        e não um comando inventado rodando na sua máquina.
        """
        import subprocess

        if not self.cfg.comandos.habilitados:
            return {"ok": False, "tipo": "comando",
                    "texto": "os comandos nomeados estão desligados no config.yaml"}
        if not self.cfg.comandos.lista:
            return {"ok": False, "tipo": "comando",
                    "texto": "não há nenhum comando cadastrado no config.yaml"}

        c = self._achar_comando(nome)
        if c is None:
            disponiveis = ", ".join(x.nome for x in self.cfg.comandos.lista[:6])
            return {"ok": False, "tipo": "comando",
                    "texto": f"não conheço o comando {nome}. "
                             f"Tenho estes: {disponiveis}."}
        if not c.comando:
            return {"ok": False, "tipo": "comando",
                    "texto": f"o comando {c.nome} está cadastrado sem nada para rodar"}

        try:
            from interfaces.metrics import SEM_JANELA
        except Exception:
            SEM_JANELA = 0
        try:
            r = subprocess.run(
                list(c.comando), capture_output=True, text=True,
                timeout=c.timeout_s, cwd=(c.diretorio or None),
                creationflags=SEM_JANELA)
        except FileNotFoundError:
            return {"ok": False, "tipo": "comando",
                    "texto": f"não achei o programa de {c.nome}: {c.comando[0]}"}
        except subprocess.TimeoutExpired:
            return {"ok": False, "tipo": "comando",
                    "texto": f"{c.nome} passou de {int(c.timeout_s)} segundos "
                             f"e foi interrompido"}

        saida = (r.stdout or r.stderr or "").strip()
        ok = r.returncode == 0
        # A resposta será FALADA: só as primeiras linhas. O resto vai para o
        # painel, onde ler quinhentas linhas de log realmente funciona.
        primeiras = " ".join(saida.splitlines()[:3])[:240]
        texto = (f"{c.nome} rodou." if ok else
                 f"{c.nome} terminou com erro (código {r.returncode}).")
        if primeiras:
            texto += f" {primeiras}"
        return {"ok": ok, "tipo": "comando", "texto": texto,
                "nome": c.nome, "codigo": r.returncode, "saida": saida[:4000]}

    # -------------------------------------------------------- abertura
    def _abrir(self, alvo: str) -> dict:
        from adapters.tools import abrir, abrir_url

        if not self.cfg.apps.habilitada:
            return {"ok": False, "tipo": "abrir",
                    "texto": "a abertura de aplicativos está desligada no config.yaml"}

        # O CATÁLOGO tem prioridade sobre a lista do config: ele conhece 84
        # ferramentas com apelidos e tolerância a erro de transcrição, contra
        # as 8 escritas à mão. A lista do config vira o plano B.
        if self.catalogo is not None:
            f = self.catalogo.resolver(alvo)
            if f is not None:
                if f.forma == "site" and f.url:
                    ok, msg = abrir_url(f.url, navegador=self.navegador)
                    return {"ok": ok, "tipo": "abrir", "alvo": f.nome,
                            "categoria": f.categoria, "icone": f.icone,
                            "texto": (f"Pronto, abri o {f.nome} pra você."
                                      if ok else f"Não consegui abrir: {msg}")}
                caminho = f.executavel or f.url
                if caminho:
                    from adapters.tools import abrir_app

                    ok, msg = abrir_app(f.nome, caminho)
                    # PLANO B: o programa não abriu, mas a ferramenta tem site.
                    # Vale para tudo que existe nas duas formas — o app pode não
                    # estar instalado NESTA máquina, ou ter mudado de caminho, e
                    # abrir a versão web é infinitamente melhor que dizer "não
                    # consegui" para quem só queria usar a ferramenta.
                    if not ok and f.url and f.executavel:
                        ok_web, msg_web = abrir_url(f.url, navegador=self.navegador)
                        if ok_web:
                            return {"ok": True, "tipo": "abrir", "alvo": f.nome,
                                    "categoria": f.categoria, "icone": f.icone,
                                    "texto": f"O aplicativo do {f.nome} não abriu, "
                                             f"então abri a versão web."}
                        msg = f"{msg}; e o site também não: {msg_web}"
                    return {"ok": ok, "tipo": "abrir", "alvo": f.nome,
                            "categoria": f.categoria, "icone": f.icone,
                            "texto": (f"Pronto, abri o {f.nome} pra você."
                                      if ok else f"Não consegui abrir: {msg}")}

        ok, tipo, msg = abrir(alvo, self.cfg.apps.permitidos, self.cfg.sites,
                              navegador=self.navegador)
        if ok:
            rotulo = "site" if tipo == "site" else "programa"
            # Frase escrita para ser FALADA de volta ao usuário: "na tela do
            # usuário" soa como relatório de sistema, não como assistente.
            artigo = "a" if rotulo == "site" else "o"
            return {"ok": True, "tipo": "abrir", "alvo": msg,
                    "texto": f"Pronto, abri {artigo} {msg} pra você."}
        return {"ok": False, "tipo": "abrir", "alvo": alvo, "texto": msg}


# ============================================================================
#  ATALHOS DE COMANDO — detectados ANTES da busca nos documentos
#
#  POR QUE EXISTEM (falha observada em produção):
#  O usuário digitou "Abre o navegador". A busca vetorial casou essa frase com
#  o documento institucional dele (que fala de um assistente que "executa
#  tarefas"), o portão de confiança aprovou, e o fluxo entrou no modo
#  DOCUMENTOS — onde as ferramentas nem são oferecidas. Resultado: o navegador
#  não abriu e o modelo ainda inventou "segundo o contrato de locação", um
#  arquivo que não existe no acervo.
#
#  A lição: uma ORDEM é uma ordem, não uma pergunta. Não faz sentido procurar
#  "abre o navegador" dentro dos documentos. Reconhecer o imperativo por regex
#  custa zero milissegundo e tira a decisão das mãos do modelo.
# ============================================================================
import re as _re

_VERBOS_ABRIR = (r"abre|abra|abrir|abri|inicia|inicie|iniciar|executa|execute|"
                 r"executar|roda|rode|rodar|liga|ligue|ligar|chama|chame|lanca|lança")
PADRAO_ABRIR = _re.compile(
    rf"^\s*(?:{_VERBOS_ABRIR})\s+(?:me\s+)?(?:o|a|os|as|um|uma)?\s*(.+?)"
    r"(?:\s+(?:pra|para)\s+mim)?\s*[.!?]*\s*$",
    _re.IGNORECASE,
)

_VERBOS_BUSCAR = (r"pesquis\w+|busque|buscar|busca|procur\w+|googla|googlar|"
                  r"da uma olhada|dá uma olhada")
PADRAO_BUSCAR = _re.compile(
    rf"^\s*(?:{_VERBOS_BUSCAR})\s+"
    r"(?:(?:na|no|em)\s+(?:internet|web|google|rede)\s+)?"
    r"(?:sobre|por|pelo|pela|o|a)?\s*(.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)


PADRAO_COMANDO = _re.compile(
    r"^\s*(?:ei\s+)?(?:jarvis[,\s]+)?"
    r"(?:rod[ae]|execut[ae]|dispar[ae]|inici[ae]|toc[ae]|faz(?:er)?)\s+"
    r"(?:o\s+|a\s+|os\s+|as\s+|meu\s+|minha\s+)?"
    r"(?:comando\s+)?(?P<nome>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)


def detectar_comando(texto: str, cfg: FerramentasCfg):
    """"Roda o backup" -> (executar_comando_nomeado, {"nome": "backup"}).

    SÓ devolve algo quando o nome existe de verdade no catálogo do config.
    É essa checagem que torna o atalho seguro: "roda o vídeo de novo" não
    encontra comando nenhum e segue para o fluxo normal, em vez de virar uma
    execução às cegas.
    """
    if not cfg.habilitadas or not texto:
        return None
    if not cfg.comandos.habilitados or not cfg.comandos.lista:
        return None
    m = PADRAO_COMANDO.match(texto)
    if not m:
        return None
    from core.aula import _sem_acento

    alvo = _sem_acento(m.group("nome").strip())
    if len(alvo) < 2:
        return None
    for c in cfg.comandos.lista:
        nome = _sem_acento(c.nome)
        if alvo == nome or alvo in nome or nome in alvo:
            return NOME_COMANDO, {"nome": c.nome}
    return None


def detectar_atalho(texto: str, cfg: FerramentasCfg):
    """Reconhece ordens diretas. Devolve (nome_da_ferramenta, argumentos) ou None.

    Conservador de propósito: só devolve ABRIR quando o alvo realmente existe
    na lista de permitidos. "Abra o contrato de aluguel" não vira comando —
    cai no fluxo normal e vai buscar nos documentos, que é o certo.
    """
    if not cfg.habilitadas or not texto:
        return None

    if cfg.apps.habilitada:
        m = PADRAO_ABRIR.match(texto)
        if m:
            from adapters.tools import resolver_alvo

            alvo = m.group(1).strip()
            tipo, _ = resolver_alvo(alvo, cfg.apps.permitidos, cfg.sites)
            if tipo is not None:
                return NOME_ABRIR, {"alvo": alvo}

    if cfg.web.habilitada:
        m = PADRAO_BUSCAR.match(texto)
        if m:
            consulta = m.group(1).strip()
            if len(consulta) >= 3:
                return NOME_BUSCA, {"consulta": consulta}

    return None


# ============================================================================
#  ATALHOS DE MODO — comandos de voz que mudam o estado do assistente
#
#  Não passam pelo LLM de propósito. "Jarvis, liberar edição" é uma ordem de
#  SEGURANÇA: deixá-la depender de o modelo interpretar corretamente seria
#  exatamente o tipo de decisão que o gerenciador de segurança existe para
#  tirar das mãos dele.
# ============================================================================
PADRAO_LIBERAR = _re.compile(
    r"^\s*(?:liberar?|libera|ativar?|ativa|habilitar?|habilita)\s+"
    r"(?:o\s+|a\s+|modo\s+)?(?:edi[cç][ãa]o|escrita)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_MODO_SEGURO = _re.compile(
    r"^\s*(?:modo\s+(?:seguro|leitura|somente\s+leitura)|"
    r"(?:voltar?|volta|bloquear?|bloqueia|travar?|trava)"
    r"(?:\s+(?:para|pro|o|a))?\s*(?:modo\s+)?(?:seguro|leitura)?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_ORGANIZAR = _re.compile(
    r"^\s*(?:organiz\w+|arrum\w+|ajeit\w+|alinh\w+)\s+"
    r"(?:as?\s+)?(?:janelas?|telas?)\s*"
    # A preposição é opcional: tanto "em grade" quanto "lado a lado" direto.
    r"(?:(?:em|no|na|com)\s+)?(?P<layout>[\w\s]+?)?\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_FOCO = _re.compile(
    r"^\s*(?:foco|focar|foca|destacar?|destaca|maximiz\w+)\s+"
    r"(?:em|no|na|o|a)?\s*(?P<alvo>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_MODO_AULA = _re.compile(
    r"^\s*(?:(?:entrar?|entra|ativar?|ativa|liga\w*|inicia\w*)\s+)?"
    r"(?:o\s+|no\s+)?modo\s+aula\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_SAIR_AULA = _re.compile(
    r"^\s*(?:sair?|sai|encerra\w*|termina\w*|para\w*|desliga\w*|desativa\w*)"
    r"(?:\s+d[eo])?\s+(?:o\s+)?modo\s+aula\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_DESFAZER_JANELAS = _re.compile(
    r"^\s*(?:desfaz\w*|desfazer|volta\w*)\s+"
    r"(?:o\s+|as\s+)?(?:arranjo|janelas?|como\s+estava)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)

LAYOUTS_FALADOS = {
    "lado a lado": "lado_a_lado", "duas colunas": "lado_a_lado",
    "tres colunas": "tres_colunas", "três colunas": "tres_colunas",
    "grade": "grade", "quadro": "grade", "mosaico": "grade",
    "principal": "principal_lateral", "foco": "foco",
}


# --------------------------------------------------- ditado (transcrição)
# Reusa os mesmos gatilhos do jarvis_ditado.py, mas SEM o nome "Jarvis": aqui
# ele já foi removido pelo orquestrador antes de chegar nos detectores.
# "transcrever" (infinitivo) é a forma mais natural de pedir — "Jarvis,
# transcrever" — e o padrão só aceitava "transcreve"/"transcreva": sobrava o
# "r", a frase ia para o modelo e ele respondia "o que quer que eu
# transcreva?". O jarvis_ditado.py antigo aceitava (`transcrev[ae]r?`); a regra
# perdeu-se na mudança para dentro do JARVIS. Apanhado no teste ao vivo.
_O_QUE_EU_FALAR = r"(?:\s+(?:o\s+)?que\s+eu\s+(?:falar|disser|digo|falo))?"
# Também "inicia A transcrição" e "modo DE transcrição" — as duas foram ditas
# pelo usuário a 28/09 e caíram no modelo, que respondeu "transcrição
# iniciada" sem ter ligado nada.
PADRAO_TRANSCREVER = _re.compile(
    r"^\s*(?:ativ[ae]r?|lig[ae]r?|entr[ae]r?\s+n?[oa]?|começ[ae]r?\s+a|inici[ae]r?)?\s*"
    r"(?:o\s+|a\s+|no\s+|na\s+)?(?:modo\s+(?:de\s+)?)?"
    r"(?:transcrev[ae]r?|transcri[çc][ãa]o|ditado|ditar|digit[ae]r?)"
    + _O_QUE_EU_FALAR +
    r"\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
# Parar é a ÚNICA ordem que o ditado obedece (o resto é digitado). Por isso
# aceita as formas naturais todas: "parar de transcrever", "desligar ditado".
PADRAO_PARAR_TRANSCREVER = _re.compile(
    r"^\s*(?:par(?:ar|e|a)|encerr[ae]r?|sa[ií]r?\s+d[oe]|deslig[ae]r?|desativ[ae]r?)\s+"
    r"(?:a\s+|o\s+|do\s+|de\s+)?(?:modo\s+)?"
    r"(?:transcri[çc][ãa]o|transcrever|ditado|ditar|digitar)"
    r"\s*[.!?]*\s*$",
    _re.IGNORECASE,
)


# A ordem de parar no FIM de uma fala SEM pontuação antes dela. O Whisper
# costuma pôr o ponto ("…por hoje. Parar transcrição."), mas nem sempre — e
# visto ao vivo: "a segunda frase tem vírgula parar de transcrever" foi
# digitada inteira e o ditado continuou ligado, a digitar a pergunta seguinte.
# Sem a vírgula não há fronteira, então aqui só valem os nomes do PRÓPRIO
# modo (transcrição, ditado): "ele mandou parar de digitar" é texto ditado.
PADRAO_PARAR_NO_FIM = _re.compile(
    r"(?:^|[\s,.;!?…]+)(?:jarvis\W+)?"
    r"(?:par(?:ar|e|a)|encerr[ae]r?|deslig[ae]r?|desativ[ae]r?)\s+"
    r"(?:a\s+|o\s+|do\s+|de\s+)?(?:modo\s+)?"
    r"(?:transcri[çc][ãa]o|transcrever|ditado)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)


def separar_parada_no_fim(texto: str):
    """O que foi ditado antes de uma ordem de parar colada ao fim, ou None.

    "a frase acaba aqui parar de transcrever" -> "a frase acaba aqui"
    """
    m = PADRAO_PARAR_NO_FIM.search(texto or "")
    if m is None:
        return None
    return texto[:m.start()].rstrip(" ,;")


PADRAO_RESUMO_DIA = _re.compile(
    # "faça": o exemplo do próprio config.yaml ("todo dia às 8 faça o resumo
    # do dia") criava a tarefa, mas às 8 a ordem não era reconhecida.
    r"^\s*(?:(?:faz(?:er)?|fa[çc]a)\s+(?:o\s+)?|me\s+d[áa]\s+(?:o\s+)?"
    r"|qual\s+(?:é\s+)?(?:o\s+)?)?"
    r"(?:resumo|briefing|relat[óo]rio)\s+d[oe]\s+(?:meu\s+)?dia"
    r"(?:\s+de\s+hoje)?\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_PESQUISA_PROFUNDA = _re.compile(
    r"^\s*(?:faz(?:er)?\s+(?:uma\s+)?)?pesquisa\s+(?:profunda|detalhada|completa)"
    r"\s+(?:sobre|de|do|da)\s+(?P<tema>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)


def detectar_modo(texto: str):
    """Reconhece ordens de MODO (segurança e janelas). Devolve (acao, arg)."""
    t = (texto or "").strip()
    if not t:
        return None
    # A saída vem ANTES da entrada: "sair do modo aula" contém "modo aula",
    # e testar a entrada primeiro faria o comando de saída ligar o modo.
    if PADRAO_SAIR_AULA.match(t):
        return ("sair_aula", None)
    if PADRAO_MODO_AULA.match(t):
        return ("modo_aula", None)
    # Antes da aula na ordem de checagem não faz diferença (os padrões não se
    # cruzam), mas parar vem antes de começar em ambos, pela mesma razão: a
    # frase de parada contém a palavra que ligaria o modo.
    if PADRAO_RESUMO_DIA.match(t):
        return ("resumo_dia", None)
    if PADRAO_PESQUISA_PROFUNDA.match(t):
        return ("pesquisa_profunda", PADRAO_PESQUISA_PROFUNDA.match(t).group("tema").strip())
    if PADRAO_PARAR_TRANSCREVER.match(t):
        return ("parar_ditado", None)
    if PADRAO_TRANSCREVER.match(t):
        return ("modo_ditado", None)
    if PADRAO_LIBERAR.match(t):
        return ("liberar_edicao", None)
    if PADRAO_MODO_SEGURO.match(t):
        return ("modo_seguro", None)
    if PADRAO_DESFAZER_JANELAS.match(t):
        return ("desfazer_janelas", None)
    m = PADRAO_ORGANIZAR.match(t)
    if m:
        bruto = (m.group("layout") or "").strip().lower()
        return ("organizar_janelas", LAYOUTS_FALADOS.get(bruto, "auto"))
    m = PADRAO_FOCO.match(t)
    if m:
        alvo = m.group("alvo").strip()
        # "foco" sozinho não diz em quê; evita disparar sem alvo.
        if len(alvo) >= 2 and alvo.lower() not in ("nisso", "aqui", "agora"):
            return ("focar_janela", alvo)
    return None


def ultima_oracao(texto: str) -> str:
    """O pedaço depois da última vírgula ou ponto, sem o nome do assistente.

    "Pai, mete o meu celular pra cá, né? Jarvis, transcrever!" -> "transcrever"
    """
    from core.generator import remover_vocativo

    partes = [p.strip() for p in _re.split(r"[.,;!?…]+", texto or "") if p.strip()]
    return remover_vocativo(partes[-1]) if partes else ""


def texto_antes_da_ultima_oracao(texto: str) -> str:
    """"…tudo por hoje. Jarvis, parar transcrição." -> "…tudo por hoje."

    O que foi ditado ANTES do pedido de parar: sem a última oração e sem o
    "Jarvis" que a chamava.
    """
    from core.generator import _tirar_vocativo_do_fim

    corpo = (texto or "").rstrip(" .!?…")
    cortes = list(_re.finditer(r"[.,;!?…]+", corpo))
    if not cortes:
        return ""
    antes = corpo[:cortes[-1].start()]
    return _tirar_vocativo_do_fim(antes).rstrip(" ,;")


def detectar_modo_na_fala(texto: str):
    """`detectar_modo` que tolera conversa ANTES do comando.

    O microfone apanha a frase inteira, não só o pedido. Casos reais de
    28/09, todos com o comando certo e todos perdidos porque o detector
    exigia que a fala fosse SÓ o comando:
        "Pai, mete o meu celular pra cá, né? Jarvis, transcrever!"
        "Eu quero salvar sua vida. Heija a Vis, inicia a transcrição."
    Primeiro a fala inteira; se não for comando, a última oração. Só a
    ÚLTIMA: é onde fica o pedido depois do "Jarvis,", e um comando no meio
    de uma conversa sobre outra coisa não deve disparar.
    """
    r = detectar_modo(texto)
    if r is not None:
        return r
    fim = ultima_oracao(texto)
    if fim and fim != (texto or "").strip():
        return detectar_modo(fim)
    return None


# --------------------------------------------------- comandos naturais novos
PADRAO_ARQUIVO = _re.compile(
    r"^\s*(?:ach[ae]|achar|procur\w+|busc\w+|encontr\w+|cad[êe]|onde\s+(?:est[áa]|fica))\s+"
    r"(?:o\s+|a\s+|os\s+|as\s+|um\s+|uma\s+|meu\s+|minha\s+)?"
    r"(?:arquivo\s+|documento\s+|pasta\s+)?"
    r"(?P<termo>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_TELA = _re.compile(
    r"^\s*(?:o\s+que\s+(?:tem|h[áa]|est[áa]|aparece|voc[êe]\s+v[êe])\s+"
    r"(?:na|aqui\s+na|nessa|nesta)\s+tela"
    r"|(?:l[êe]|ler|leia|analis\w+|descrev\w+)\s+(?:a\s+|minha\s+|essa\s+)?tela"
    r"|o\s+que\s+(?:eu\s+)?estou\s+vendo)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)

# Pistas de tempo que viram filtro de data na busca de arquivos.
JANELAS_TEMPO = [
    (_re.compile(r"\bde\s+hoje\b|\bhoje\b", _re.I), 1),
    (_re.compile(r"\bde\s+ontem\b|\bontem\b", _re.I), 2),
    # "desta"/"esta" contam: faltavam, e "o pdf desta semana" ignorava a data
    # em silêncio, devolvendo só o PDF mais recente — que PARECIA certo.
    (_re.compile(r"\b(?:dessa|desta|nesta|nessa|esta|essa|da)\s+semana\b"
                 r"|\b(?:da\s+|na\s+)?[úu]ltima\s+semana\b", _re.I), 7),
    (_re.compile(r"\b(?:desse|deste|neste|nesse|este|esse|do)\s+m[êe]s\b"
                 r"|\b(?:do\s+|no\s+)?[úu]ltimo\s+m[êe]s\b", _re.I), 31),
]
# Tipos citados na fala que viram filtro de extensão.
TIPOS_FALADOS = {
    "pdf": [".pdf"], "planilha": [".xlsx", ".xlsm", ".csv"],
    "excel": [".xlsx", ".xlsm"], "word": [".docx"], "documento word": [".docx"],
    "apresenta": [".pptx"], "slide": [".pptx"], "imagem": [".png", ".jpg", ".jpeg"],
    "foto": [".png", ".jpg", ".jpeg"], "texto": [".txt", ".md"],
    "planilhas": [".xlsx", ".csv"], "v[íi]deo": [".mp4", ".mkv", ".mov"],
}


def detectar_arquivo_ou_tela(texto: str, cfg: FerramentasCfg):
    """Comandos naturais de leitura do PC. Devolve (ferramenta, argumentos)."""
    t = (texto or "").strip()
    if not t or not cfg.habilitadas:
        return None

    if cfg.tela.habilitada:
        # "resume esta página", "o que diz este erro?" (core/controlo_pc.py):
        # o mesmo caminho, com uma instrução própria ao modelo.
        from core.controlo_pc import pedido_de_tela

        if PADRAO_TELA.match(t) or pedido_de_tela(t):
            return NOME_TELA, {}

    if not cfg.arquivos.habilitada:
        return None
    m = PADRAO_ARQUIVO.match(t)
    if not m:
        return None
    termo = m.group("termo").strip()

    # Extrai as pistas ANTES de limpar o termo, senão "de ontem" viraria
    # palavra de busca e nenhum arquivo casaria.
    dias = next((d for padrao, d in JANELAS_TEMPO if padrao.search(termo)), None)
    exts = None
    for chave, lista in TIPOS_FALADOS.items():
        if _re.search(rf"\b{chave}s?\b", termo, _re.I):
            exts = lista
            break

    limpo = termo
    for padrao, _ in JANELAS_TEMPO:
        limpo = padrao.sub(" ", limpo)
    if exts:
        for chave in TIPOS_FALADOS:
            limpo = _re.sub(rf"\b{chave}s?\b", " ", limpo, flags=_re.I)
    limpo = _re.sub(r"\s{2,}", " ", limpo).strip(" .,")

    # Sem termo sobrando (ex.: "acha o PDF de ontem"), a busca vira só o
    # filtro de tipo e data — que já é uma pergunta perfeitamente respondível.
    if not limpo and not (exts or dias):
        return None
    args = {"termo": limpo}
    if dias:
        args["dias"] = dias
    if exts:
        args["extensoes"] = exts
    return NOME_ARQUIVOS, args


# ------------------------------------------------------------- modo debug
# "Jarvis, debuga este código" com um ficheiro aberto no VS Code/Cursor: o
# JARVIS lê, analisa e EXPLICA (core/debug_codigo.py). Nunca altera.
#
# FALSOS POSITIVOS SÃO O RISCO AQUI. "Por que é que a internet não funciona?"
# e "qual é o erro mais comum em Python?" são conversa; disparar o debug
# nelas abriria um relatório sobre o ficheiro que estiver no editor. Por isso
# cada forma exige um ALVO de código ("este código", "o script", "isto") ou
# um verbo que só existe para código ("debuga", "depura"), e tudo ancora no
# início E no fim da frase — "como debugar código Python?" pergunta COMO, e
# não casa.
_ALVO_CODIGO = (
    r"(?:(?:n|d)?(?:est|ess)[ea]|n?[oa]|d[oa]|com\s+(?:(?:est|ess)[ea]|[oa]))\s+"
    r"(?:meu\s+|minha\s+)?(?:c[óo]digo|script|programa|ficheiro|arquivo|fun[çc][ãa]o|classe|m[ée]todo)"
    r"(?:\s+aqui)?"
)
_SUJEITO_CODIGO = (
    r"(?:isto|isso|(?:est|ess)[ea]\s+(?:c[óo]digo|script|programa|fun[çc][ãa]o)"
    r"|o\s+(?:meu\s+)?(?:c[óo]digo|script|programa)|(?:a\s+)?minha\s+fun[çc][ãa]o)(?:\s+aqui)?"
)
_PEDIDO_EDUCADO = (
    r"(?:(?:voc[êe]\s+|tu\s+)?(?:pode|podes|consegue|consegues|poderia|podia)\s+(?:me\s+)?"
    r"|me\s+ajud[ae]\s+a\s+|ajud[ae]-me\s+a\s+|(?:eu\s+)?quero\s+que\s+(?:voc[êe]\s+)?)?"
)
_FIM = r"(?:\s*,?\s*(?:para|pra)\s+mim|\s*,?\s*por\s+favor)?\s*[.!?]*\s*$"
PADRAO_DEBUG = _re.compile(
    r"^\s*(?:"
    # "debuga este código", "depura o script", "faz o debug disto"
    + _PEDIDO_EDUCADO +
    r"(?:debug\w*|depur(?:a|e|ar|as)|(?:faz|fa[çc]a|fazer)\s+(?:o\s+|um\s+)?(?:debug|depura[çc][ãa]o))"
    r"(?:\s+(?:d?isto|d?isso)(?:\s+aqui)?|\s+aqui|\s+" + _ALVO_CODIGO
    + r"|\s+(?:este|esse)\s+erro)?"
    # "analisa o erro", "explica este erro", "vê o que há de errado neste código"
    r"|" + _PEDIDO_EDUCADO +
    r"(?:analis\w+|revis[ae]r?|examin\w+|explic\w+|verific\w+|v[êe]r?|olh[ae]r?(?:\s+para)?)\s+"
    r"(?:(?:o|este|esse)\s+(?:erro|bug)(?:\s+" + _ALVO_CODIGO + r"|\s+aqui)?"
    r"|o\s+que\s+(?:est[áa]|t[áa]|h[áa]|tem)\s+de\s+errado\s+" + _ALVO_CODIGO + r")"
    # "analisa este código", "revisa o meu código". Sem "explica": "explica
    # este código" quer saber o que ele FAZ, não o que tem de errado.
    r"|" + _PEDIDO_EDUCADO +
    r"(?:analis\w+|revis[ae]r?|examin\w+|verific\w+|olh[ae]r?(?:\s+para)?)\s+"
    r"(?:o|este|esse)\s+(?:meu\s+)?(?:c[óo]digo|script)(?:\s+aqui)?"
    # "o que está errado neste código?", "o que é que há de errado com isto?"
    r"|o\s+que\s+(?:[ée]\s+que\s+)?(?:est[áa]|t[áa]|h[áa]|tem)\s+(?:de\s+)?errado\s+"
    r"(?:" + _ALVO_CODIGO + r"|com\s+(?:isto|isso))"
    # "qual é o erro deste código?", "onde está o bug?", "tem algum erro neste código?"
    r"|(?:qual\s+(?:[ée]\s+)?|onde\s+(?:[ée]\s+que\s+)?(?:est[áa]|t[áa]|fica)\s+)"
    r"(?:o|a)\s+(?:erro|problema|falha|bug)\s+" + _ALVO_CODIGO +
    r"|onde\s+(?:[ée]\s+que\s+)?(?:est[áa]|t[áa]|fica)\s+o\s+bug(?:\s+" + _ALVO_CODIGO + r")?"
    r"|(?:tem|h[áa])\s+(?:algum\s+)?(?:erro|problema|bug)\s+" + _ALVO_CODIGO +
    # "por que é que isto não funciona?", "porque este código dá erro?"
    r"|(?:por\s*qu[êe]|porqu[êe]|pq)\s+(?:(?:[ée]\s+)?que\s+)?" + _SUJEITO_CODIGO + r"\s+"
    r"(?:n[ãa]o\s+(?:funciona|est[áa]\s+(?:a\s+funcionar|funcionando)|t[áa]\s+funcionando"
    r"|roda|corre|compila|executa|d[áa]\s+certo|anda)"
    r"|(?:d[áa]|est[áa]\s+(?:a\s+dar|dando)|t[áa]\s+dando)\s+(?:erro|exce[çc][ãa]o|pau))"
    r")" + _FIM,
    _re.IGNORECASE,
)


def detectar_debug(texto: str) -> bool:
    """Pedido para analisar o código aberto no editor?

    Sem `cfg` de propósito, como `pedido_do_pc`: no modo servidor as
    ferramentas estão desligadas, e é preciso reconhecer o pedido para
    responder que ele precisa do PC — em vez de o modelo inventar um bug.
    """
    t = (texto or "").strip()
    return bool(t) and PADRAO_DEBUG.match(t) is not None


# ------------------------------------------------------- memoria permanente
# Fatos entram por ORDEM EXPLICITA. O modelo nao decide o que guardar: uma
# memoria permanente populada por adivinhacao vira fonte permanente de erro,
# e este projeto ja viu o modelo inventar um contrato que nao existia.
PADRAO_LEMBRAR = _re.compile(
    r"^\s*(?:ei\s+)?(?:jarvis[,\s]+)?"
    r"(?:lembr[ae]\w*|guard[ae]|anot[ae]|memoriz[ae]\w*|n[ãa]o\s+esque[çc]a)"
    r"(?:\s+(?:que|disso|isso|o\s+seguinte))?[:,]?\s+(?P<fato>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_ESQUECER = _re.compile(
    r"^\s*(?:ei\s+)?(?:jarvis[,\s]+)?"
    r"(?:esque[çc]a|esquece|apagu?e|remov[ae]|delet[ae])"
    r"(?:\s+(?:que|o\s+fato\s+de\s+que))?[:,]?\s+(?P<fato>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_HISTORICO = _re.compile(
    r"^\s*(?:ei\s+)?(?:jarvis[,\s]+)?"
    r"(?:procur[ae]|busc[ae]|ach[ae]|o\s+que\s+(?:eu\s+)?(?:falei|disse)"
    r"|quando\s+(?:foi\s+que\s+)?(?:eu\s+)?(?:falei|conversamos|dissemos?))"
    r"[^\wáéíóúâêôãõç]*(?:no|em|pelo|nas?)?\s*"
    r"(?:hist[óo]rico|conversas?)?\s*"
    r"(?:sobre\s+|de\s+|do\s+|da\s+|por\s+)?(?P<termo>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_O_QUE_SABE = _re.compile(
    r"^\s*(?:ei\s+)?(?:jarvis[,\s]+)?"
    r"(?:o\s+que\s+voc[êe]\s+(?:sabe|lembra)(?:\s+(?:sobre|de)\s+mim)?"
    r"|quais?\s+(?:s[ãa]o\s+)?(?:os\s+)?(?:seus\s+)?fatos"
    r"|mostr[ae]\s+(?:a\s+)?(?:sua\s+)?mem[óo]ria"
    r"|o\s+que\s+voc[êe]\s+guardou)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
# So e busca de historico quando a pessoa diz de QUE historico esta falando.
# Sem isto, "procura o contrato" viraria busca de CONVERSA em vez de busca de
# ARQUIVO, que e o que ela quis dizer.
MARCA_HISTORICO = _re.compile(
    r"hist[óo]rico|conversas?|falei|dissemos|disse|conversamos|a\s+gente\s+falou",
    _re.IGNORECASE,
)


# ------------------------------------------------------------ agendamento
# "me lembre às 15 de ligar pro João", "todo dia às 8 faça o resumo do dia",
# "a cada 2 horas verifique o Ollama". Devolve (tipo, valor, pergunta).
_HORA = (r"(?P<h>[01]?\d|2[0-3])(?:[:h](?P<m>[0-5]\d))?\s*(?:horas?|h)?"
         # O PERÍODO DO DIA. Sem ele, "às 8 da noite" virava 08:00 — e o
         # "da noite" ainda ia parar dentro do texto do lembrete.
         r"(?:\s*\b(?:da|de)\s+(?P<p>manh[ãa]|tarde|noite|madrugada))?")
PADRAO_LEMBRETE = _re.compile(
    r"^\s*(?:me\s+)?(?:lembr[ae]|avis[ae])(?:-me)?\s+(?:[àa]s?\s+)?" + _HORA +
    r"\s*(?:de|para|pra|que)?\s+(?P<o>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_DIARIO = _re.compile(
    r"^\s*(?:todo\s+dia|todos\s+os\s+dias|diariamente|toda\s+manh[ãa])"
    r"\s*(?:[àa]s?\s+)?" + _HORA + r"\s*[,:]?\s*(?P<o>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
PADRAO_INTERVALO = _re.compile(
    r"^\s*(?:a\s+cada|de\s+(?:hora\s+em\s+hora))\s*(?P<n>\d+)?\s*"
    r"(?P<u>minutos?|min|horas?|h)\s*[,:]?\s*(?P<o>.+?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)


# O LEMBRETE COMO SE FALA. O padrão acima só aceitava "me lembra às 15 de X".
# Visto a 01/10: "me lembra daqui a 10 minutos de beber água" não era
# lembrete — caiu num comando do catálogo, que pediu o modo edição. A hora
# pode vir antes ou depois do que lembrar, relativa ou com o dia.
PEDIDO_LEMBRETE = _re.compile(
    r"^\s*(?:(?P<pre>.*?)[\s,]+)??(?:me\s+)?(?:lembr(?:a|e|ar)|avis(?:a|e|ar))(?:-me)?(?:\s+(?:me|a\s+mim))?\b"
    r"\s*(?P<resto>.*?)\s*[.!?]*\s*$",
    _re.IGNORECASE,
)
_NUMEROS = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "três": 3,
            "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8,
            "nove": 9, "dez": 10, "quinze": 15, "vinte": 20, "trinta": 30,
            "quarenta": 40, "cinquenta": 50}
_QUANTOS = r"(?P<n>\d+|" + "|".join(_NUMEROS) + r"|meia)"
TEMPO_RELATIVO = _re.compile(
    r"\b(?:daqui\s+(?:a\s+)?|em\s+|dentro\s+de\s+)" + _QUANTOS +
    r"\s*(?P<u>minutos?|min|horas?|h)\b(?:\s+e\s+meia)?",
    _re.IGNORECASE,
)
TEMPO_ABSOLUTO = _re.compile(
    r"\b(?:(?P<dia>hoje|amanh[ãa]|depois\s+de\s+amanh[ãa])\s*(?:[àa]s?\s+)?"
    # A hora inteira, nunca metade dela: "às 21h30" lia "às 2" e sobrava "1h30".
    r"|[àa]s?\s+)" + _HORA.replace("(?P<h>[01]?\d|2[0-3])", r"(?P<h>2[0-3]|[01]?\d)(?!\d)")
    + r"(?!\s*(?:minutos?|min)\b)",
    _re.IGNORECASE,
)
_LIGACAO = _re.compile(r"^\s*(?:de|para|pra|que|do|da)\s+", _re.IGNORECASE)


def _lembrete_falado(texto: str):
    """(iso, o que lembrar) para os lembretes como se falam, ou None."""
    import datetime as _dt

    m = PEDIDO_LEMBRETE.match(texto or "")
    if m is None:
        return None
    pre = (m.group("pre") or "").strip(" ,")
    resto = m.group("resto") or ""
    # Antes do "me lembra" só cabe a própria hora ("daqui a 10 minutos me
    # lembra de…"), o nome do assistente e a cortesia ("quero que você").
    pre_sem_nome = _re.sub(
        r"\b(?:(?:ei\s+)?jarvis|(?:eu\s+)?quero\s+que(?:\s+voc[êe])?"
        r"|(?:voc[êe]\s+)?(?:pode|podes|consegue)|por\s+favor)\b[,\s]*",
        "", pre, flags=_re.IGNORECASE).strip(" ,")
    frase = f"{pre_sem_nome} {resto}".strip()
    agora = _dt.datetime.now()
    rel = TEMPO_RELATIVO.search(frase)
    if rel is not None:
        n_txt = rel.group("n").lower()
        n = 0.5 if n_txt == "meia" else int(n_txt) if n_txt.isdigit() else _NUMEROS[n_txt]
        if "e meia" in rel.group(0).lower():
            n += 0.5
        horas = rel.group("u").lower().startswith("h")
        alvo = agora + _dt.timedelta(minutes=n * (60 if horas else 1))
        tempo = rel
    else:
        ab = TEMPO_ABSOLUTO.search(frase)
        if ab is None:
            return None
        h = _hora_do_dia(int(ab.group("h")), ab.group("p"))
        alvo = agora.replace(hour=h, minute=int(ab.group("m") or 0),
                             second=0, microsecond=0)
        dia = (ab.group("dia") or "").lower()
        if dia.startswith("depois"):
            alvo += _dt.timedelta(days=2)
        elif dia.startswith("amanh"):
            alvo += _dt.timedelta(days=1)
        elif alvo <= agora:          # "às 8" dito às 9 é amanhã às 8
            alvo += _dt.timedelta(days=1)
        tempo = ab
    if pre_sem_nome and tempo.start() >= len(pre_sem_nome):
        return None                  # havia conversa antes do pedido
    objetivo = (frase[:tempo.start()] + " " + frase[tempo.end():]).strip(" ,")
    objetivo = _LIGACAO.sub("", objetivo).strip(" ,")
    if not objetivo:
        return None
    return alvo.isoformat(timespec="minutes"), objetivo


def _hora_do_dia(h: int, periodo: str | None) -> int:
    """"8 da noite" -> 20; "12 da noite" -> 0; "3 da tarde" -> 15."""
    p = (periodo or "").lower()
    if p in ("tarde", "noite"):
        if h == 12:
            return 0 if p == "noite" else 12
        return h + 12 if h < 12 else h
    if p == "madrugada" and h == 12:
        return 0
    return h


def detectar_agendamento(texto: str):
    """Ordens com hora marcada. Devolve (tipo, valor, ordem) ou None."""
    import datetime as _dt

    t = (texto or "").strip()
    if not t:
        return None
    m = PADRAO_DIARIO.match(t)
    if m:
        h, mi = _hora_do_dia(int(m.group("h")), m.group("p")), int(m.group("m") or 0)
        return ("cron", f"{mi} {h} * * *", m.group("o").strip())
    m = PADRAO_INTERVALO.match(t)
    if m:
        n = int(m.group("n") or 1)
        seg = n * (3600 if m.group("u").lower().startswith("h") else 60)
        return ("interval", str(seg), m.group("o").strip())
    m = PADRAO_LEMBRETE.match(t)
    if m:
        h, mi = _hora_do_dia(int(m.group("h")), m.group("p")), int(m.group("m") or 0)
        agora = _dt.datetime.now()
        alvo = agora.replace(hour=h, minute=mi, second=0, microsecond=0)
        if alvo <= agora:            # "às 8" dito às 9 é amanhã às 8
            alvo += _dt.timedelta(days=1)
        return ("once", alvo.isoformat(timespec="minutes"), m.group("o").strip())
    falado = _lembrete_falado(t)
    if falado is not None:
        return ("once", falado[0], falado[1])
    return None


# ----------------------------------------------------------- bate-papo puro
# "oi, tudo bem?" não é pergunta sobre documento nenhum, mas pagava a busca
# inteira: medido, ~680 ms de reranker só para o portão de confiança dizer o
# óbvio (score -2,49, muito abaixo do limiar). Frase feita SÓ de cortesia vai
# direto para a conversa. Basta uma palavra fora da lista para a busca voltar
# — "oi, o que diz o contrato?" continua a ir aos documentos.
_CORTESIA = (
    r"(?:oi+|ol[áa]|e\s*a[íi]|hey|bom\s+dia|boa\s+tarde|boa\s+noite"
    r"|tudo\s+(?:bem|bom|certo|tranquilo|joia|jóia)"
    r"|como\s+(?:(?:voc[êe]|vc|tu)\s+)?(?:est[áa]s?|vai|vais|anda|andas)"
    r"|(?:muito\s+)?obrigad[oa]|brigad[oa]|valeu|de\s+nada|tchau"
    r"|at[ée]\s+(?:logo|mais|amanh[ãa])|beleza|blz|ok|okay|certo|entendi"
    r"|legal|show|perfeito|[óo]timo|muito\s+bem|parab[ée]ns"
    r"|(?:e\s+)?(?:voc[êe]|vc|contigo|tu)|jarvis)"
)
PADRAO_BATE_PAPO = _re.compile(
    r"^\s*(?:" + _CORTESIA + r"[\s,!.?]*)+$", _re.IGNORECASE)


# ------------------------------------------------- o que só o PC sabe fazer
# Na VPS, sem a ponte (PC desligado), estes pedidos chegavam ao modelo — e o
# modelo INVENTAVA. Visto a 01/10: "abre a calculadora" -> "Vou abrir a
# calculadora."; "a TV está ligada?" -> "A TV está ligada."; uma previsão do
# tempo de cabeça. Melhor dizer a verdade: isso é do PC, e ele está fora.
_ABRIR_ALGO = _re.compile(
    r"^\s*(?:abr[ae]|abrir|abre-me|fech[ae]r?|inici[ae]r?|lan[çc][ae]r?)\s+\S", _re.IGNORECASE)
# Uma ORDEM à TV ou a pergunta pelo ESTADO dela — "me explica como funciona
# a TV de plasma" é conversa, e a VPS responde-a bem.
_APARELHOS = _re.compile(
    r"\b(?:lig|deslig|aument|baix|diminu|mut|silenci|mud|p[õo]e|coloc|abr|tir)\w*\b"
    r"[^.?!]{0,30}\b(?:tv|televis[ãa]o|televisor)\b"
    r"|\b(?:tv|televis[ãa]o|televisor)\b[^.?!]{0,15}\b(?:est[áa]|t[áa])\s+(?:ligad|deslig)"
    r"|\bna\s+(?:tv|televis[ãa]o)\b|\b(?:volume|canal)\s+d[ae]\s+(?:tv|televis)",
    _re.IGNORECASE)
_TELA = _re.compile(r"\b(?:minha|na|da)\s+(?:tela|ecr[ãa])\b", _re.IGNORECASE)
# Informação de AGORA, que o modelo não tem e inventava.
_DE_AGORA = _re.compile(
    r"\bprevis[ãa]o\s+do\s+tempo\b|\bvai\s+chover\b|\bcomo\s+(?:est[áa]|vai\s+estar)\s+o\s+tempo\b"
    r"|\b(?:tempo|temperatura|clima)\s+(?:para|pra|amanh[ãa]|hoje|em|l[áa]\s+fora)\b"
    r"|\bnot[íi]cias?\b|\bcota[çc][ãa]o\b|\b(?:d[óo]lar|euro|bitcoin)\s+(?:hoje|agora|est[áa])\b"
    r"|\b(?:resultado|placar)\s+do\s+jogo\b|\bquanto\s+(?:est[áa]|ficou)\s+o\s+jogo\b",
    _re.IGNORECASE)
_PESQUISA_WEB = _re.compile(
    r"^\s*(?:pesquis[ae]r?|googl[ae]r?|busc[ae]r?\s+na\s+(?:internet|web)"
    r"|procur[ae]r?\s+na\s+(?:internet|web)|v[êe]\s+na\s+internet)\b", _re.IGNORECASE)


def pedido_do_pc(texto: str) -> Optional[str]:
    """O que o pedido precisa do PC ("procurar arquivos", "a TV"...), ou None.

    Sem `cfg` de propósito: na VPS as ferramentas estão desligadas, e é por
    isso mesmo que é preciso reconhecer o pedido sem elas.
    """
    from core.generator import remover_vocativo
    from core import mensagens

    t = remover_vocativo(texto or "").strip()
    if not t:
        return None
    modo = detectar_modo_na_fala(texto or "")
    if modo is not None:
        rotulos = {"modo_ditado": "o ditado", "parar_ditado": "o ditado",
                   "modo_aula": "o modo aula", "sair_aula": "o modo aula",
                   "liberar_edicao": "o modo de edição", "modo_seguro": "o modo seguro"}
        if modo[0] in rotulos:
            return rotulos[modo[0]]
    # O agente de código (Claude Code) só existe no PC: construir projetos,
    # corrigir o ficheiro do editor, e o estado/cancelamento deles.
    from core.agente_codigo import pedido_do_agente

    if pedido_do_agente(t):
        return "construir projetos e corrigir código com o agente de código"
    # "corre: git status", "cria um projeto: …" (core/ordens_pc.py): no PC.
    from core.ordens_pc import detectar as ordem_ao_pc

    ordem = ordem_ao_pc(t)
    if ordem is not None and ordem.tipo != "estado":
        return ("correr comandos no terminal" if ordem.tipo == "comando"
                else "criar projetos e ficheiros com o Claude Code")
    # "trata disto: abre o Spotify…": os planos do modo agente são passos no
    # PC (core/modo_agente.py). Notas, hábitos e foco a VPS faz ela mesma.
    from core.modo_agente import ModoAgente

    if ModoAgente.detectar(t) is not None:
        return "usar o modo agente"
    # Antes de PADRAO_ARQUIVO: "onde está o bug?" casa lá também ("onde está
    # <termo>"), mas não é busca de ficheiro — e a recusa tem de nomear o que
    # realmente falta, que é o editor.
    # "manda o tempo para o meu celular": a VPS manda ela mesma ao WhatsApp
    # do dono (core/para_o_telemovel.py) — não é "pesquisar na internet".
    from core import para_o_telemovel

    if para_o_telemovel.detectar(t) is not None:
        return None
    # Listas: a VPS trata-as ela mesma, na memória que sincroniza com o PC
    # (core/listas.py). Escrever e o teleponto precisam do ecrã do PC.
    from core import escrever, listas, teleponto

    if listas.detectar(t) is not None:
        return None
    if escrever.detectar(t) is not None:
        return "escrever rascunhos no PC"
    if teleponto.detectar(t) is not None:
        return "o teleponto"
    if detectar_debug(t):
        return "analisar o código aberto no editor"
    # Clicar/apontar na janela da frente e reescrever a seleção: só no PC.
    # Antes de PADRAO_ARQUIVO, que leria "onde está o botão X?" como busca.
    from core import acoes_ecra, reescrever

    rotulo = acoes_ecra.pedido_do_pc(t) or reescrever.pedido_do_pc(t)
    if rotulo:
        return rotulo
    # Volume, música, tema, separadores, estado do PC e cadeias destas.
    # Antes de _ABRIR_ALGO: "abre um separador novo" nomeia o que falta
    # melhor do que "abrir programas".
    from core import controlo_pc

    rotulo_pc = controlo_pc.rotulo(t)
    if rotulo_pc is not None:
        return rotulo_pc
    if PADRAO_ARQUIVO.match(t):
        return "procurar arquivos"
    if PADRAO_TELA.match(t) or _TELA.search(t) or controlo_pc.pedido_de_tela(t):
        return "ver a tela"
    if mensagens.detectar(t) is not None:
        return "mandar mensagens pelo WhatsApp"
    if _APARELHOS.search(t):
        return "a TV"
    if _PESQUISA_WEB.match(t):
        return "pesquisar na internet"
    # O tempo, o câmbio, o bitcoin e as manchetes a VPS vê ela mesma
    # (core/info_agora.py); o resto do que é "de agora" (o jogo, um tema nas
    # notícias) continua a ser pesquisa, e a pesquisa é do PC. "Todo dia às
    # 8 diz como está o tempo" é agendar: segue para os lembretes, abaixo.
    if _DE_AGORA.search(t):
        from core import info_agora

        if info_agora.detectar(t) is None and detectar_agendamento(t) is None:
            return "pesquisar na internet"
    if detectar_agendamento(t) is not None:
        return "lembretes"
    if _ABRIR_ALGO.match(t) or PADRAO_COMANDO.match(t):
        return "abrir programas e correr comandos"
    return None


# "e a de Portugal?", "por quê?", "quantos anos ele tinha?" — perguntas que
# só fazem sentido com a anterior. As outras dispensam o histórico no modo
# rápido, e cada token a menos é tempo a menos no CPU da VPS.
_REFERE_ANTERIOR = _re.compile(
    r"^\s*(?:e|mas|ent[ãa]o|por\s*qu[êe]|porqu[êe]|como\s+assim|e\s+depois)\b"
    r"|\b(?:el[ea]s?|del[ea]s?|nel[ea]s?|isso|disso|nisso|isto|disto|ess[ea]s?"
    r"|dess[ea]s?|ness[ea]s?|aquel[ea]s?|daquel[ea]s?|l[áa]|o\s+mesmo|a\s+mesma"
    r"|tamb[ée]m|outr[ao]s?|anterior|antes|resposta|disseste|disse|falaste"
    r"|falou|continu\w+|mais\s+detalhes?)\b",
    _re.IGNORECASE,
)


# O que o ditado da Siri traz ANTES da pergunta. Visto a 01/10: "como vai
# você poderia me dizer quem foi que pintou a Mona Lisa" → o modelo pequeno
# da VPS respondeu "não tenho informações sobre quem pintou a Mona Lisa";
# "quem pintou a Mona Lisa?" sozinho, ele acerta.
_CORTESIA_INICIAL = _re.compile(
    r"^\s*(?:(?:oi|ol[áa]|ei|bom\s+dia|boa\s+tarde|boa\s+noite|jarvis)[\s,!.?]+"
    r"|(?:como\s+vai(?:\s+(?:voc[êe]|tu))?|tudo\s+bem)[\s,!.?]+"
    r"|(?:(?:voc[êe]\s+)?(?:poderia|pode|podes|consegue|conseguiria)\s+(?:me\s+)?"
    r"(?:dizer|falar|contar|explicar|responder)|me\s+(?:diz|diga|fala|conta|explica)"
    r"|(?:eu\s+)?(?:queria|quero|gostaria\s+de)\s+saber|por\s+favor)[\s,:]+)+",
    _re.IGNORECASE,
)


def sem_cortesia(pergunta: str) -> str:
    """"como vai você poderia me dizer quem foi que pintou a Mona Lisa" ->
    "quem pintou a Mona Lisa". Só tira o que vem ANTES da pergunta; se não
    sobrar nada (era só "oi"), devolve a frase como estava."""
    t = (pergunta or "").strip()
    resto = _CORTESIA_INICIAL.sub("", t, count=1).strip(" ,")
    resto = _re.sub(r"^(quem|o\s+que|onde|quando|qual)\s+(?:foi|é)\s+que\s+",
                    r"\1 ", resto, flags=_re.IGNORECASE)
    if len(resto.split()) < 2:
        return t
    return resto[:1].upper() + resto[1:]


# "e então?", "continua" — a pessoa quer O RESTO da resposta anterior. Na app
# vai buscar uma resposta atrasada; sem nenhuma pendente, o assistente pede
# ao modelo que continue (visto a 09/10: o modelo rápido da nuvem respondia
# "Não compreendi a sua pergunta" a um "e então?" solto).
PEDE_CONTINUACAO = _re.compile(
    r"^\s*(?:e\s+ent[ãa]o|e\s+a[íi]|e\s+agora|continua\w*|j[áa]\s+(?:tens|tem|sabe[s]?)"
    r"|e\s+a\s+resposta|termina\w*|acaba\w*|diz\s+(?:l[áa]|a[íi])|ent[ãa]o"
    r"|mais\s+detalhes|fala\s+mais|conta\s+mais|e\s+depois)"
    r"\s*[?!.]*\s*$", _re.IGNORECASE)
PEDIDO_PARA_CONTINUAR = ("Continue a sua resposta anterior com mais detalhes, "
                         "sem repetir o que já disse.")


def parece_continuacao(pergunta: str) -> bool:
    """A pergunta depende da troca anterior?"""
    t = (pergunta or "").strip()
    palavras = t.split()
    if len(palavras) <= 2:
        return True                 # "onde?", "e a Espanha?", "quando foi?"
    return len(palavras) <= 12 and bool(_REFERE_ANTERIOR.search(t))


def e_bate_papo(texto: str) -> bool:
    """A frase inteira é só cortesia? Então não há o que procurar."""
    t = (texto or "").strip()
    return bool(t) and len(t) <= 80 and bool(PADRAO_BATE_PAPO.match(t))


def detectar_memoria(texto: str):
    """Ordens sobre a memoria permanente. Devolve (acao, argumento) ou None."""
    t = (texto or "").strip()
    if not t:
        return None
    if PADRAO_O_QUE_SABE.match(t):
        return ("listar_fatos", None)
    m = PADRAO_LEMBRAR.match(t)
    if m:
        fato = m.group("fato").strip()
        if len(fato) >= 3:
            return ("lembrar", fato)
    m = PADRAO_ESQUECER.match(t)
    if m:
        alvo = m.group("fato").strip()
        if len(alvo) >= 3:
            return ("esquecer", alvo)
    if MARCA_HISTORICO.search(t):
        m = PADRAO_HISTORICO.match(t)
        if m:
            termo = m.group("termo").strip()
            if len(termo) >= 2 and not MARCA_HISTORICO.fullmatch(termo):
                return ("historico", termo)
    return None
