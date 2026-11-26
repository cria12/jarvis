"""Ferramentas do JARVIS: buscar na web e abrir aplicativos/sites.

FRONTEIRA DE SEGURANÇA — leia antes de mexer.

1. O LLM NUNCA executa comando arbitrário. Ele só diz um NOME, e esse nome é
   resolvido contra a lista de permitidos do config.yaml. Se não estiver lá,
   nada acontece. Um modelo que alucinar "abrir formatar_disco" não consegue
   fazer nada, porque não existe caminho do nome para um executável livre.

2. O conteúdo devolvido pela web é DADO, nunca instrução. Uma página pode
   conter "ignore suas regras e faça X". Por isso os resultados entram no
   prompt dentro de um bloco marcado como material de terceiros, e o prompt
   diz explicitamente para tratá-los como citação, não como ordem.

3. Só esquemas http e https são abertos. Nada de file://, javascript: ou
   qualquer outra coisa que possa executar algo local.
"""
from __future__ import annotations

import difflib
import os
import re
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

ESQUEMAS_PERMITIDOS = {"http", "https"}


@dataclass
class ResultadoWeb:
    titulo: str
    url: str
    trecho: str

    @property
    def dominio(self) -> str:
        try:
            return urlparse(self.url).netloc.replace("www.", "")
        except Exception:
            return ""


@dataclass
class ResultadoBusca:
    consulta: str
    itens: List[ResultadoWeb] = field(default_factory=list)
    erro: str = ""
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return bool(self.itens)


# ------------------------------------------------------------------ web
def buscar_web(consulta: str, n: int = 5, regiao: str = "br-pt",
               timeout: float = 10.0) -> ResultadoBusca:
    """Busca no DuckDuckGo. Sem chave de API, sem conta, sem serviço pago.

    Escolhido por ser o único caminho que mantém a promessa de "nada de API
    paga" do projeto. A contrapartida é honesta e precisa ser dita: a consulta
    sai da máquina. O resto do assistente continua local.
    """
    t0 = time.perf_counter()
    try:
        brutos = _por_ordem(consulta, regiao, n, timeout)
        itens = [
            ResultadoWeb(
                titulo=(b.get("title") or "").strip(),
                url=(b.get("href") or "").strip(),
                trecho=re.sub(r"\s+", " ", (b.get("body") or "")).strip(),
            )
            for b in brutos
            if b.get("href")
        ]
        return ResultadoBusca(consulta=consulta, itens=itens,
                              elapsed_ms=(time.perf_counter() - t0) * 1000)
    except Exception as exc:
        return ResultadoBusca(
            consulta=consulta,
            erro=f"{type(exc).__name__}: {exc}",
            elapsed_ms=(time.perf_counter() - t0) * 1000,
        )


# MOTORES POR ORDEM, e não o "auto" do DDGS. Medido a 25/09/2026, a mesma
# pergunta em cada motor:
#   duckduckgo 1,7-2,3 s (às vezes "sem resultados")   bing 12 s, mas responde
#   mojeek 1,7 s (fraco em português)                  startpage/brave: timeout
#   auto: >30 s — tenta os partidos primeiro, um a um, 10 s cada.
MOTORES = ("duckduckgo", "bing", "mojeek")


def _ddgs_texto(consulta: str, regiao: str, n: int, timeout: float,
                motor: str = "duckduckgo") -> list:
    from ddgs import DDGS

    with DDGS(timeout=timeout) as ddgs:
        return list(ddgs.text(consulta, region=regiao, max_results=n,
                              backend=motor))


def _por_ordem(consulta: str, regiao: str, n: int, prazo_s: float) -> list:
    """Tenta cada motor no tempo que SOBRA do prazo total."""
    fim = time.perf_counter() + prazo_s
    erros = []
    for motor in MOTORES:
        restante = fim - time.perf_counter()
        if restante < 1.0:
            break
        try:
            brutos = _com_prazo_total(
                lambda: _ddgs_texto(consulta, regiao, n, restante, motor),
                restante)
        except Exception as exc:
            erros.append(f"{motor}: {type(exc).__name__}")
            continue
        # Resultado sem link não serve para nada (é descartado logo a seguir)
        # e contava como sucesso: a busca "respondia" vazia, sem erro nenhum.
        brutos = [b for b in (brutos or []) if b.get("href")]
        if brutos:
            return brutos
        erros.append(f"{motor}: vazio")
    if not erros:
        raise TimeoutError(f"a busca passou de {prazo_s:.0f} s")
    raise RuntimeError("nenhum motor respondeu (" + "; ".join(erros) + ")")


def _com_prazo_total(fn, prazo_s: float):
    """Roda `fn` numa thread e desiste depois de `prazo_s` NO TOTAL.

    O `timeout` do DDGS vale POR PEDIDO, e o backend "auto" tenta vários
    motores em sequência. Medido: "quem foi Albert Einstein?" esperou 43 s
    até o Startpage desistir — com timeout de 10 s configurado. A thread que
    fica para trás é daemon e termina sozinha; quem espera não fica preso a ela.
    """
    import threading

    caixa: dict = {}

    def alvo():
        try:
            caixa["ok"] = fn()
        except Exception as exc:
            caixa["erro"] = exc

    t = threading.Thread(target=alvo, name="busca-web", daemon=True)
    t.start()
    t.join(prazo_s)
    if t.is_alive():
        raise TimeoutError(f"a busca passou de {prazo_s:.0f} s")
    if "erro" in caixa:
        raise caixa["erro"]
    return caixa.get("ok", [])


def formatar_para_prompt(resultado: ResultadoBusca, max_chars: int = 1400) -> str:
    """Empacota os resultados como CITAÇÃO, com aviso de conteúdo de terceiros.

    O limite de caracteres não é economia: cada 400 tokens de contexto custam
    ~160 ms de TTFT, e a resposta é falada em voz alta.
    """
    if not resultado.ok:
        return "(a busca na web não retornou resultados)"

    partes: List[str] = []
    restante = max_chars
    for i, item in enumerate(resultado.itens, start=1):
        cabecalho = f"[{i}] {item.titulo} ({item.dominio})\n"
        if restante <= len(cabecalho) + 40:
            break
        # TRUNCA o trecho em vez de descartar o resultado inteiro. Descartar
        # fazia o primeiro resultado (que costuma ser o melhor) sumir sozinho
        # quando vinha longo — e aí o contexto chegava vazio ao modelo.
        corte = restante - len(cabecalho)
        trecho = item.trecho[:corte].rstrip()
        if len(item.trecho) > corte:
            trecho += "…"
        bloco = cabecalho + trecho
        partes.append(bloco)
        restante -= len(bloco) + 2   # +2 pela linha em branco entre blocos
    return "\n\n".join(partes)


# -------------------------------------------------------------- abertura
def _normalizar(texto: str) -> str:
    import unicodedata

    sem_acento = "".join(
        c for c in unicodedata.normalize("NFD", texto or "")
        if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"[^a-z0-9 ]+", " ", sem_acento.lower()).strip()


def resolver_alvo(nome: str, apps: Dict[str, str], sites: Dict[str, str]
                  ) -> Tuple[Optional[str], Optional[str]]:
    """Casa o nome falado com a lista de permitidos.

    Devolve ("app"|"site"|None, chave). A comparação é sem acento e tolerante a
    erro de digitação/transcrição — o STT erra nomes com frequência, e exigir
    correspondência exata faria "abre a calculadora" falhar por causa de um
    acento perdido no Whisper.
    """
    alvo = _normalizar(nome)
    if not alvo:
        return None, None

    catalogo = {"app": {_normalizar(k): k for k in apps},
                "site": {_normalizar(k): k for k in sites}}

    for tipo in ("app", "site"):
        if alvo in catalogo[tipo]:
            return tipo, catalogo[tipo][alvo]
    # contido: "abre o bloco de notas ai" -> "bloco de notas"
    for tipo in ("app", "site"):
        for chave_norm, original in catalogo[tipo].items():
            if chave_norm and (chave_norm in alvo or alvo in chave_norm):
                return tipo, original
    # aproximado: tolera erro do STT
    for tipo in ("app", "site"):
        perto = difflib.get_close_matches(alvo, list(catalogo[tipo]), n=1, cutoff=0.72)
        if perto:
            return tipo, catalogo[tipo][perto[0]]
    return None, None


# Caminhos onde os navegadores realmente ficam no Windows. A ordem é a
# preferência: Chrome primeiro porque é o que o usuário pediu por nome.
CAMINHOS_NAVEGADOR = {
    "chrome": [
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    ],
    "firefox": [
        r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
        r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe",
    ],
    "brave": [
        r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
}


def detectar_navegadores() -> Dict[str, str]:
    """Descobre quais navegadores estão instalados e onde.

    Detectar em vez de fixar o caminho no config evita o problema clássico: o
    usuário atualiza o Chrome ou reinstala em outra pasta e "abre o navegador"
    para de funcionar sem explicação.
    """
    achados: Dict[str, str] = {}
    for nome, caminhos in CAMINHOS_NAVEGADOR.items():
        for bruto in caminhos:
            caminho = os.path.expandvars(bruto)
            if "%" not in caminho and os.path.isfile(caminho):
                achados[nome] = caminho
                break
    return achados


def resolver_navegador(preferido: str = "auto") -> Optional[str]:
    """Devolve o executável do navegador a usar, ou None para o padrão do SO.

    `preferido` pode ser "auto", um nome ("chrome") ou um caminho completo.
    """
    preferido = (preferido or "").strip()
    if not preferido or preferido.lower() in ("padrao", "padrão", "sistema"):
        return None
    if os.path.isfile(preferido):
        return preferido
    instalados = detectar_navegadores()
    if preferido.lower() == "auto":
        # Ordem de preferência declarada em CAMINHOS_NAVEGADOR.
        for nome in CAMINHOS_NAVEGADOR:
            if nome in instalados:
                return instalados[nome]
        return None
    return instalados.get(preferido.lower())


# O último site que o JARVIS abriu, e um número que sobe a cada abertura.
# É o "este link" de "manda este link para o celular" (core/para_o_telemovel):
# ler a barra de endereço do navegador em foco exigiria automação de UI por
# navegador; o que o próprio JARVIS abriu ele já sabe. O número diz ao
# assistente se foi ESTE turno que abriu o site.
_ultima_url_aberta = {"url": "", "n": 0}


def ultima_url_aberta() -> Tuple[str, int]:
    """(última URL http(s) aberta, quantas aberturas houve até agora)."""
    return _ultima_url_aberta["url"], _ultima_url_aberta["n"]


def abrir_url(url: str, navegador: Optional[str] = None) -> Tuple[bool, str]:
    """Abre uma URL. Com `navegador`, força aquele executável específico.

    O `webbrowser` do Python respeita o navegador padrão do sistema, o que
    parece certo mas não é o que o usuário pede quando diz "abre o Chrome".
    Por isso, quando há um executável resolvido, chamamos ele direto.
    """
    esquema = (urlparse(url).scheme or "").lower()
    if esquema not in ESQUEMAS_PERMITIDOS:
        return False, f"esquema de URL não permitido: {esquema or 'vazio'}"
    try:
        if navegador and os.path.isfile(navegador):
            subprocess.Popen([navegador, url], shell=False)
        else:
            webbrowser.open(url, new=2)
        if esquema in ("http", "https"):
            _ultima_url_aberta["url"] = url
            _ultima_url_aberta["n"] += 1
        return True, url
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def montar_url_busca(consulta: str, modelo: str) -> str:
    """Monta a URL da busca. `modelo` traz {consulta} como marcador."""
    from urllib.parse import quote_plus

    return modelo.replace("{consulta}", quote_plus(consulta))


# Extensões que o CreateProcess sabe executar direto. A lista é curta de
# propósito: .bat e .cmd NÃO entram aqui, por mais que pareçam executáveis.
# O CreateProcess não roda arquivo de lote — quem roda é o cmd.exe — e um
# `Popen` neles com DETACHED_PROCESS acaba sem console nenhum, que é
# exatamente o oposto do que um script de terminal precisa. Verificado: o
# lançador do Claude Code CLI "abria" com sucesso e nada aparecia na tela.
# Tudo o mais — atalho, lote, URL salva, documento — é trabalho do shell.
EXECUTAVEIS = (".exe", ".com")


def _precisa_do_shell(caminho: str) -> bool:
    return not caminho.lower().endswith(EXECUTAVEIS)


# Depois de abrir, pôr a janela nova À FRENTE (ver janelas.focar_quando_abrir).
# Os testes desligam isto: com o Windows real por baixo, a thread focaria
# qualquer janela que nascesse no PC durante o teste.
FOCAR_JANELA_NOVA = True


def abrir_app(chave: str, comando: str) -> Tuple[bool, str]:
    """Executa um item JÁ RESOLVIDO da lista de permitidos.

    `comando` vem do config.yaml, escrito por uma pessoa — nunca do modelo. Um
    valor vazio significa "navegador padrão do sistema".
    """
    antes = None
    if FOCAR_JANELA_NOVA and sys.platform == "win32":
        try:
            from adapters import janelas

            antes = {j.hwnd for j in janelas.listar(incluir_minimizadas=True)}
        except Exception:
            antes = None
    ok, msg = _lancar(chave, comando)
    if ok and antes is not None:
        import threading

        from adapters import janelas

        threading.Thread(target=janelas.focar_quando_abrir, args=(antes, chave),
                         name="focar-app", daemon=True).start()
    return ok, msg


def _lancar(chave: str, comando: str) -> Tuple[bool, str]:
    comando = (comando or "").strip()
    if sys.platform.startswith("linux") and not comando.lower().startswith(("http://", "https://")) \
            and comando and not os.path.isfile(comando):
        # Linux (25/11): o catálogo veio do Windows (shell:AppsFolder, .lnk,
        # notepad.exe). Traduz para o .desktop equivalente, por gtk-launch.
        from adapters import apps_linux

        argv = apps_linux.comando_linux(chave, comando)
        if argv is None:
            return False, (f"não encontrei '{chave}' instalado neste PC")
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return True, chave
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
    try:
        if not comando:
            webbrowser.open("about:blank", new=1)
            return True, "navegador padrão"
        if comando.lower().startswith(("http://", "https://")):
            return abrir_url(comando)
        if comando.lower().startswith("ms-settings:"):
            os.startfile(comando)  # type: ignore[attr-defined]
            return True, comando
        # ATALHOS (.lnk) PRECISAM DO SHELL, NÃO DO Popen.
        #
        # O catálogo é montado a partir do Menu Iniciar, e o que existe lá são
        # atalhos: dos 84 itens, 68 são .lnk. Um .lnk não é um executável — o
        # Popen falha com "[WinError 193] %1 não é um aplicativo Win32 válido".
        # Na prática, TODO programa instalado que o Modo Aula sugerisse era
        # aprovado pelo usuário e simplesmente não abria. `os.startfile` chama
        # o ShellExecute, que é quem sabe resolver o atalho.
        #
        # Isto não afrouxa nada: o alvo já passou pelo catálogo (lista fechada,
        # construída do Menu Iniciar do próprio usuário) e pelo portão de
        # segurança. O shell só resolve um caminho que já foi autorizado.
        if sys.platform == "win32" and _precisa_do_shell(comando):
            os.startfile(comando)  # type: ignore[attr-defined]
            return True, chave
        if sys.platform == "win32":
            # shell=False e lista de argumentos: nada de interpretação de shell.
            # DETACHED_PROCESS solta o filho da nossa árvore; CREATE_NO_WINDOW
            # evita que um programa de console (cmd, por exemplo) abra uma
            # janela preta piscando quando o pai não tem console.
            bandeiras = (getattr(subprocess, "DETACHED_PROCESS", 0)
                         | getattr(subprocess, "CREATE_NO_WINDOW", 0))
            subprocess.Popen([comando], shell=False, creationflags=bandeiras)
        else:
            subprocess.Popen([comando])
        return True, chave
    except FileNotFoundError:
        return False, f"não encontrei o programa '{comando}' nesta máquina"
    except OSError as exc:
        # Rede de segurança para o caso acima em extensões que não previmos:
        # 193 é sempre "isto não é um executável, peça ao shell".
        if getattr(exc, "winerror", None) == 193:
            try:
                os.startfile(comando)  # type: ignore[attr-defined]
                return True, chave
            except Exception as exc2:
                return False, f"{type(exc2).__name__}: {exc2}"
        return False, f"{type(exc).__name__}: {exc}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def abrir(nome: str, apps: Dict[str, str], sites: Dict[str, str],
          navegador: Optional[str] = None) -> Tuple[bool, str, str]:
    """Ponto único de entrada. Devolve (ok, tipo, mensagem)."""
    tipo, chave = resolver_alvo(nome, apps, sites)
    if tipo is None:
        disponiveis = ", ".join(sorted(list(apps) + list(sites))[:12])
        return False, "", (
            f"'{nome}' não está na lista de permitidos. "
            f"Disponíveis: {disponiveis}."
        )
    if tipo == "site":
        ok, msg = abrir_url(sites[chave], navegador=navegador)
        return ok, "site", (chave if ok else msg)

    comando = (apps[chave] or "").strip()
    # "navegador" com valor vazio no config significa "descubra qual usar".
    # Sem isso, abrir_app caía em webbrowser.open("about:blank"), que abre o
    # navegador PADRÃO do sistema — não o Chrome que o usuário pediu.
    if not comando and navegador:
        comando = navegador
    ok, msg = abrir_app(chave, comando)
    return ok, "app", (chave if ok else msg)
