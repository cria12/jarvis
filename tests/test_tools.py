"""Testes das ferramentas: fronteira de segurança e resolução de alvos.

O foco aqui não é "a busca funciona" (depende da rede), e sim a FRONTEIRA: o
modelo só consegue abrir o que está na lista de permitidos, e conteúdo de
terceiros nunca vira instrução.
"""
from __future__ import annotations

import pytest

from adapters.tools import (ResultadoBusca, ResultadoWeb, abrir_url,
                            formatar_para_prompt, resolver_alvo)

APPS = {"bloco de notas": "notepad.exe", "calculadora": "calc.exe",
        "navegador": ""}
SITES = {"youtube": "https://www.youtube.com", "gmail": "https://mail.google.com"}


def test_resolve_nome_exato_e_com_ruido_de_transcricao():
    assert resolver_alvo("calculadora", APPS, SITES) == ("app", "calculadora")
    assert resolver_alvo("Bloco De Notas", APPS, SITES) == ("app", "bloco de notas")
    # o STT erra nomes com frequência; exigir grafia exata quebraria na prática
    assert resolver_alvo("calculdora", APPS, SITES) == ("app", "calculadora")
    assert resolver_alvo("abre o bloco de notas ai", APPS, SITES)[1] == "bloco de notas"


def test_resolve_sites():
    assert resolver_alvo("youtube", APPS, SITES) == ("site", "youtube")


def test_alvo_fora_da_lista_e_recusado():
    """A defesa central: o modelo diz um NOME, não um comando."""
    for perigoso in ["formatar disco", "cmd /c del *", "powershell", "shutdown -s"]:
        tipo, chave = resolver_alvo(perigoso, APPS, SITES)
        assert tipo is None and chave is None, f"{perigoso!r} não pode resolver"


def test_url_com_esquema_perigoso_e_bloqueada():
    for url in ["file:///C:/Windows/System32", "javascript:alert(1)",
                "vbscript:x", "data:text/html,<script>"]:
        ok, msg = abrir_url(url)
        assert not ok, f"{url!r} deveria ser bloqueada"
        assert "não permitido" in msg


def test_resultados_da_web_entram_como_citacao_limitada():
    r = ResultadoBusca(consulta="teste", itens=[
        ResultadoWeb(titulo=f"Título {i}", url=f"https://exemplo{i}.com/p",
                     trecho="conteúdo " * 60)
        for i in range(6)
    ])
    texto = formatar_para_prompt(r, max_chars=400)
    assert len(texto) <= 500, "o contexto web precisa ser limitado; cada token custa TTFT"
    assert "exemplo0.com" in texto,         "um resultado longo demais deve ser TRUNCADO, nunca descartado por inteiro"
    assert texto.rstrip().endswith("…"), "o corte precisa ser visível ao modelo"


def test_busca_sem_resultados_nao_estoura():
    vazio = ResultadoBusca(consulta="x", erro="timeout")
    assert not vazio.ok
    assert "não retornou" in formatar_para_prompt(vazio)


def test_dominio_extraido_para_citacao_falada():
    item = ResultadoWeb(titulo="t", url="https://pt.wikipedia.org/wiki/X", trecho="")
    assert item.dominio == "pt.wikipedia.org"


# --------------------------------------------------- navegador e busca visivel
def test_montar_url_busca_escapa_acentos_e_espacos():
    from adapters.tools import montar_url_busca

    url = montar_url_busca("cotação do dólar hoje",
                           "https://www.google.com/search?q={consulta}")
    assert url.startswith("https://www.google.com/search?q=")
    assert " " not in url, "espaço cru quebraria a URL"
    assert "%C3%A7" in url, "acentos precisam ser percent-encoded"


def test_resolver_navegador_aceita_nome_caminho_e_padrao(tmp_path):
    from adapters.tools import resolver_navegador

    # "sistema" significa explicitamente: use o padrão do Windows
    assert resolver_navegador("sistema") is None
    assert resolver_navegador("") is None
    # caminho completo existente é aceito como está
    falso = tmp_path / "navegador.exe"
    falso.write_text("x", encoding="utf-8")
    assert resolver_navegador(str(falso)) == str(falso)
    # nome desconhecido não inventa um caminho
    assert resolver_navegador("navegador-que-nao-existe") is None


def test_navegador_vazio_na_lista_usa_o_resolvido(monkeypatch):
    """'abrir o navegador' tem que abrir o Chrome, não o padrão do sistema.

    Este era o bug: a entrada `navegador: ""` caía em webbrowser.open, que
    respeita o navegador padrão do Windows — e o usuário pedia o Chrome.
    """
    import adapters.tools as t

    chamadas = []
    monkeypatch.setattr(t.subprocess, "Popen",
                        lambda args, **kw: chamadas.append(args))
    monkeypatch.setattr(t.os.path, "isfile", lambda p: p.endswith("chrome.exe"))

    ok, tipo, msg = t.abrir("navegador", {"navegador": ""}, {},
                            navegador=r"C:\x\chrome.exe")
    assert ok and tipo == "app"
    assert chamadas and chamadas[0][0].endswith("chrome.exe"), \
        "deveria ter executado o Chrome resolvido"


def test_abrir_url_usa_o_navegador_indicado(monkeypatch):
    import adapters.tools as t

    chamadas = []
    monkeypatch.setattr(t.subprocess, "Popen",
                        lambda args, **kw: chamadas.append(args))
    monkeypatch.setattr(t.os.path, "isfile", lambda p: p.endswith("chrome.exe"))

    ok, msg = t.abrir_url("https://www.google.com/search?q=teste",
                          navegador=r"C:\x\chrome.exe")
    assert ok
    assert chamadas[0][0].endswith("chrome.exe")
    assert chamadas[0][1].startswith("https://www.google.com/search")


def test_esquema_perigoso_continua_bloqueado_mesmo_com_navegador(monkeypatch):
    import adapters.tools as t

    monkeypatch.setattr(t.subprocess, "Popen",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("não pode executar")))
    ok, msg = t.abrir_url("file:///C:/Windows", navegador=r"C:\x\chrome.exe")
    assert not ok and "não permitido" in msg


# ------------------------------------------------- atalhos de comando (ordens)
def _cfg_ferramentas():
    from core.config import AppsCfg, FerramentasCfg, WebCfg

    return FerramentasCfg(
        habilitadas=True,
        web=WebCfg(habilitada=True),
        apps=AppsCfg(habilitada=True, permitidos={
            "navegador": "", "chrome": "", "calculadora": "calc.exe",
            "bloco de notas": "notepad.exe"}),
        sites={"youtube": "https://www.youtube.com"},
    )


def test_ordem_de_abrir_e_reconhecida_sem_llm():
    """Uma ordem não pode depender do modelo nem passar pela busca vetorial."""
    from core.tools import NOME_ABRIR, detectar_atalho

    cfg = _cfg_ferramentas()
    for frase in ["Abre o navegador", "abra o chrome", "Abre a calculadora pra mim",
                  "inicia o bloco de notas", "abre o youtube", "ligue a calculadora"]:
        atalho = detectar_atalho(frase, cfg)
        assert atalho is not None, f"{frase!r} deveria virar comando"
        assert atalho[0] == NOME_ABRIR


def test_ordem_de_buscar_e_reconhecida():
    from core.tools import NOME_BUSCA, detectar_atalho

    cfg = _cfg_ferramentas()
    atalho = detectar_atalho("pesquise na internet sobre carros elétricos", cfg)
    assert atalho and atalho[0] == NOME_BUSCA
    assert "carros" in atalho[1]["consulta"]


def test_pergunta_sobre_documento_nao_vira_comando():
    """Este é o bug que motivou os atalhos, na direção contrária.

    "Abra o contrato de aluguel" NÃO pode virar comando de abrir programa: o
    alvo não está na lista de permitidos, então deve seguir para a busca nos
    documentos, que é onde a resposta realmente está.
    """
    from core.tools import detectar_atalho

    cfg = _cfg_ferramentas()
    for frase in ["Quem desenvolveu o Jarvis AI?", "Abra o contrato de aluguel",
                  "oi tudo bem", "qual a multa por rescisão?"]:
        assert detectar_atalho(frase, cfg) is None, f"{frase!r} não é comando"


def test_atalho_respeita_ferramentas_desligadas():
    from core.config import AppsCfg, FerramentasCfg, WebCfg
    from core.tools import detectar_atalho

    desligado = FerramentasCfg(habilitadas=False)
    assert detectar_atalho("Abre o navegador", desligado) is None

    so_web = _cfg_ferramentas()
    so_web.apps.habilitada = False
    assert detectar_atalho("Abre o navegador", so_web) is None
    assert detectar_atalho("pesquise sobre python", so_web) is not None


# ------------------- atalho do Menu Iniciar (.lnk) precisa do shell
def test_lnk_vai_pelo_shell_e_nao_pelo_popen(tmp_path, monkeypatch):
    """Regressão vinda do uso real: nenhum programa instalado abria.

    O catálogo é montado do Menu Iniciar, onde 68 dos 84 itens são atalhos
    .lnk. Um .lnk não é executável: o Popen falha com
    "[WinError 193] %1 não é um aplicativo Win32 válido". O usuário aprovava
    "abrir: Buzz" no Modo Aula e não acontecia nada.
    """
    from adapters import tools as t

    atalho = tmp_path / "Buzz.lnk"
    atalho.write_bytes(b"nao importa o conteudo")
    chamadas = {"startfile": [], "popen": []}
    monkeypatch.setattr(t.os, "startfile", lambda c: chamadas["startfile"].append(c),
                        raising=False)
    monkeypatch.setattr(t.subprocess, "Popen",
                        lambda *a, **k: chamadas["popen"].append(a))
    monkeypatch.setattr(t.sys, "platform", "win32")

    ok, _ = t.abrir_app("Buzz", str(atalho))
    assert ok
    assert chamadas["startfile"] == [str(atalho)], "o .lnk tem de ir pelo shell"
    assert chamadas["popen"] == [], "Popen num .lnk é o erro 193"


def test_exe_continua_indo_pelo_popen(tmp_path, monkeypatch):
    """O shell só entra onde é preciso: .exe segue solto da árvore de processos."""
    from adapters import tools as t

    exe = tmp_path / "app.exe"
    exe.write_bytes(b"MZ")
    chamadas = {"startfile": [], "popen": []}
    monkeypatch.setattr(t.os, "startfile", lambda c: chamadas["startfile"].append(c),
                        raising=False)
    monkeypatch.setattr(t.subprocess, "Popen",
                        lambda *a, **k: chamadas["popen"].append(a))
    monkeypatch.setattr(t.sys, "platform", "win32")

    ok, _ = t.abrir_app("app", str(exe))
    assert ok and chamadas["popen"] and not chamadas["startfile"]


def test_erro_193_inesperado_cai_para_o_shell(tmp_path, monkeypatch):
    """Rede de segurança para extensões que não previmos."""
    from adapters import tools as t

    alvo = tmp_path / "coisa.exe"
    alvo.write_bytes(b"MZ")
    tentou = []

    def popen_ruim(*a, **k):
        erro = OSError("nao e Win32")
        erro.winerror = 193
        raise erro

    monkeypatch.setattr(t.subprocess, "Popen", popen_ruim)
    monkeypatch.setattr(t.os, "startfile", lambda c: tentou.append(c), raising=False)
    monkeypatch.setattr(t.sys, "platform", "win32")

    ok, _ = t.abrir_app("coisa", str(alvo))
    assert ok and tentou == [str(alvo)]


def test_app_que_nao_abre_cai_para_o_site(tmp_path, monkeypatch):
    """O aplicativo pode não estar instalado NESTA máquina.

    Abrir a versão web é infinitamente melhor que dizer "não consegui" para
    quem só queria usar a ferramenta.
    """
    from adapters.catalogo import Catalogo
    from core.config import FerramentasCfg
    from core.tools import NOME_ABRIR, Ferramentas

    cat = Catalogo(tmp_path / "c.db")
    cat.upsert(nome="Fantasma", categoria="IA", url="https://exemplo.com",
               executavel=r"shell:AppsFolder\NaoInstalado!App", forma="app")

    import adapters.tools as at
    monkeypatch.setattr(at, "abrir_app", lambda n, c: (False, "não instalado"))
    abertas = []
    monkeypatch.setattr(at, "abrir_url",
                        lambda u, navegador=None: (abertas.append(u), (True, u))[1])

    f = Ferramentas(FerramentasCfg(), catalogo=cat)
    r = f.executar(NOME_ABRIR, {"alvo": "Fantasma"})
    assert r["ok"] is True
    assert abertas == ["https://exemplo.com"]
    assert "versão web" in r["texto"]


def test_falhando_os_dois_o_erro_conta_as_duas_tentativas(tmp_path, monkeypatch):
    from adapters.catalogo import Catalogo
    from core.config import FerramentasCfg
    from core.tools import NOME_ABRIR, Ferramentas

    cat = Catalogo(tmp_path / "c.db")
    cat.upsert(nome="Fantasma", categoria="IA", url="https://exemplo.com",
               executavel="fantasma.exe", forma="app")

    import adapters.tools as at
    monkeypatch.setattr(at, "abrir_app", lambda n, c: (False, "não instalado"))
    monkeypatch.setattr(at, "abrir_url", lambda u, navegador=None: (False, "sem rede"))

    r = Ferramentas(FerramentasCfg(), catalogo=cat).executar(
        NOME_ABRIR, {"alvo": "Fantasma"})
    assert r["ok"] is False
    assert "não instalado" in r["texto"] and "sem rede" in r["texto"]


@pytest.mark.parametrize("nome,pelo_shell", [
    ("Buzz.lnk", True),          # atalho do Menu Iniciar
    ("abrir.cmd", True),         # lote: o CreateProcess não roda
    ("script.bat", True),
    ("app.exe", False),
    ("legado.com", False),
    ("site.url", True),
])
def test_quem_precisa_do_shell(nome, pelo_shell):
    """.bat e .cmd PARECEM executáveis e não são.

    Estavam na lista de executáveis diretos, e o lançador do Claude Code CLI
    "abria" com sucesso sem nada aparecer na tela: o Popen com
    DETACHED_PROCESS deixava o arquivo de lote sem console nenhum — o oposto
    do que um script de terminal precisa.
    """
    from adapters.tools import _precisa_do_shell

    assert _precisa_do_shell(nome) is pelo_shell


def test_o_lancador_do_cli_existe_e_e_lote():
    """Se o lançador sumir, "abre o Claude Code CLI" falha em silêncio."""
    from adapters.catalogo import LANCADOR_CLAUDE_CLI
    from adapters.tools import _precisa_do_shell

    assert LANCADOR_CLAUDE_CLI.is_file(), f"não achei {LANCADOR_CLAUDE_CLI}"
    assert _precisa_do_shell(str(LANCADOR_CLAUDE_CLI)), \
        "o lançador precisa ir pelo shell, senão abre sem janela"
    texto = LANCADOR_CLAUDE_CLI.read_text(encoding="utf-8", errors="replace")
    assert r".local\bin\claude.exe" in texto, "perdeu o caminho estável do CLI"


def test_as_tres_entradas_do_claude_nao_se_confundem(tmp_path):
    """Site, aplicativo e terminal são três coisas, e cada nome tem a sua."""
    from adapters.catalogo import Catalogo

    cat = Catalogo(tmp_path / "c.db")
    assert cat.resolver("claude").nome == "Claude"
    assert cat.resolver("claude code").nome == "Claude Code"
    assert cat.resolver("claude cli").nome == "Claude Code CLI"
    assert cat.resolver("claude no terminal").nome == "Claude Code CLI"


# ---------------------------------------------- bate-papo não paga a busca
@pytest.mark.parametrize("frase", [
    "oi", "oi, tudo bem?", "Olá Jarvis!", "bom dia jarvis, tudo bem?",
    "obrigado", "valeu jarvis", "e você?", "como você está?", "ok",
])
def test_cortesia_pura_pula_a_busca(frase):
    from core.tools import e_bate_papo

    assert e_bate_papo(frase)


@pytest.mark.parametrize("frase", [
    "oi, o que diz o contrato?", "quem desenvolveu o jarvis",
    "bom dia, quais são as permissões", "tudo bem com o documento?",
    "obrigado, agora procura o pdf", "olá, que horas são",
])
def test_basta_uma_palavra_de_conteudo_para_ir_aos_documentos(frase):
    from core.tools import e_bate_papo

    assert not e_bate_papo(frase)


def test_busca_web_respeita_prazo_total(monkeypatch):
    """O timeout do DDGS é por pedido e o backend "auto" encadeia vários:
    10 s configurados viraram 43 s de espera. O prazo agora é do conjunto."""
    import time as _t

    from adapters import tools as ad

    monkeypatch.setattr(ad, "_ddgs_texto", lambda *a: _t.sleep(5) or [])
    t0 = _t.perf_counter()
    r = ad.buscar_web("qualquer coisa", timeout=0.3)
    assert _t.perf_counter() - t0 < 1.5
    assert not r.ok and "Timeout" in r.erro


def test_motor_que_falha_passa_ao_seguinte(monkeypatch):
    """O DuckDuckGo às vezes devolve vazio; o Bing responde."""
    from adapters import tools as ad

    usados = []

    def falso(consulta, regiao, n, timeout, motor="duckduckgo"):
        usados.append(motor)
        return [] if motor == "duckduckgo" else [
            {"title": "Einstein", "href": "https://x.org", "body": "físico"}]

    monkeypatch.setattr(ad, "_ddgs_texto", falso)
    r = ad.buscar_web("quem foi Einstein", timeout=5)
    assert r.ok and usados == ["duckduckgo", "bing"]


# ------------------------------------------------ ditado: ligar e parar
@pytest.mark.parametrize("frase", [
    "transcrever", "transcreve", "transcreva", "começar a transcrever",
    "transcrever o que eu falar", "modo transcrição", "ativa o ditado",
    "digita o que eu falar", "ligar o ditado",
])
def test_frases_que_ligam_o_ditado(frase):
    """"Jarvis, transcrever" — o pedido literal do usuário — não ligava: o
    padrão só aceitava "transcreve"/"transcreva"."""
    from core.tools import detectar_modo

    assert detectar_modo(frase) == ("modo_ditado", None)


@pytest.mark.parametrize("frase", [
    "parar transcrição", "parar de transcrever", "para de transcrever",
    "desligar ditado", "desliga o ditado", "sair do ditado",
])
def test_frases_que_param_o_ditado(frase):
    """Parar é a única ordem que o ditado obedece: uma forma natural que
    falhasse seria DIGITADA no documento em vez de desligar."""
    from core.tools import detectar_modo

    assert detectar_modo(frase) == ("parar_ditado", None)


@pytest.mark.parametrize("frase", ["transcreve esse texto para inglês",
                                   "digita isso", "desliga a tv"])
def test_ditado_nao_sequestra_outras_frases(frase):
    from core.tools import detectar_modo

    r = detectar_modo(frase)
    assert r is None or "ditado" not in r[0]


# ---------------------------------------- o comando no fim de uma fala longa
@pytest.mark.parametrize("fala", [
    # As três frases reais de 28/09, exatamente como o Whisper as ouviu.
    "Pai, mete o meu celular pra cá, né? Jarvis, transcrever!",
    "Eu quero salvar sua vida. Heija a Vis, inicia a transcrição.",
    "modo de transcrição",
])
def test_falas_reais_ligam_o_ditado(fala):
    from core.generator import remover_vocativo
    from core.tools import detectar_modo_na_fala

    assert detectar_modo_na_fala(remover_vocativo(fala)) == ("modo_ditado", None)


@pytest.mark.parametrize("fala", [
    "ontem pedi pro Gemini transcrever, e ele fez",
    "o jarvis tem modo aula?",
    "eu fui ao cinema ontem e foi bom",
])
def test_conversa_comum_nao_liga_modo(fala):
    from core.tools import detectar_modo_na_fala

    assert detectar_modo_na_fala(fala) is None


def test_texto_ditado_antes_do_parar_e_preservado():
    from core.tools import texto_antes_da_ultima_oracao

    assert texto_antes_da_ultima_oracao(
        "e é tudo por hoje. Jarvis, parar transcrição.") == "e é tudo por hoje."


def test_janela_nova_do_app_vem_para_a_frente():
    """'abre o bloco de notas' dizia "abri", mas a janela nascia atrás do
    Chrome — e o ditado a seguir escrevia no Chrome."""
    from adapters.janelas import Janela, focar_quando_abrir

    velha = Janela(1, "Pesquisa - Google Chrome", "chrome.exe", 0, 0, 800, 600)
    nova = Janela(2, "Sem título - Bloco de notas", "Notepad.exe", 0, 0, 800, 600)
    rodadas = iter([[velha], [velha], [velha, nova]])
    focadas = []
    h = focar_quando_abrir({1}, "bloco de notas", prazo_s=2, intervalo_s=0,
                           listar_fn=lambda: next(rodadas, [velha, nova]),
                           focar_fn=lambda h: focadas.append(h) or True)
    assert h == 2 and set(focadas) == {2}


def test_app_ja_aberto_e_achado_pelo_titulo():
    """O Bloco de notas do Windows 11 reaproveita a janela (abre um separador):
    não nasce janela nova, mas a que tem o nome pedido vem à frente."""
    from adapters.janelas import Janela, focar_quando_abrir

    chrome = Janela(1, "Pesquisa - Google Chrome", "chrome.exe", 0, 0, 800, 600)
    bloco = Janela(2, "Sem título - Bloco de notas", "Notepad.exe", 0, 0, 800, 600)
    focadas = []
    h = focar_quando_abrir({1, 2}, "Bloco de notas", prazo_s=0.3, intervalo_s=0.01,
                           listar_fn=lambda: [chrome, bloco],
                           focar_fn=lambda h: focadas.append(h) or True)
    assert h == 2 and set(focadas) == {2}


def test_sem_janela_nenhuma_nao_foca_nada():
    from adapters.janelas import Janela, focar_quando_abrir

    chrome = Janela(1, "Pesquisa - Google Chrome", "chrome.exe", 0, 0, 800, 600)
    focadas = []
    assert focar_quando_abrir({1}, "calculadora", prazo_s=0.1, intervalo_s=0.01,
                              listar_fn=lambda: [chrome],
                              focar_fn=focadas.append) is None
    assert focadas == []


def test_janela_que_perde_a_frente_e_focada_de_novo():
    """Focada a nascer, a janela perdeu a frente para a anterior: insiste."""
    from adapters.janelas import Janela, focar_quando_abrir

    nova = Janela(2, "Sem título - Bloco de notas", "Notepad.exe", 0, 0, 800, 600)
    respostas = iter([True, False, True, True])
    tentativas = []

    def focar(h):
        tentativas.append(h)
        return next(respostas, True)

    assert focar_quando_abrir({1}, "", prazo_s=2, intervalo_s=0,
                              listar_fn=lambda: [nova], focar_fn=focar) == 2
    assert len(tentativas) == 4, "parou antes de a janela ficar à frente"
