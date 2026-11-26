"""Configuração comum dos testes."""
import pytest


@pytest.fixture(autouse=True)
def _sem_roblox_real(monkeypatch):
    """O treinador de jogos lê os processos, os registos do Roblox e a API
    dele. Nos testes: nada aberto, a não ser que o teste diga o contrário."""
    import core.treinador_jogos as tj

    monkeypatch.setattr(tj, "roblox_aberto", lambda: False)
    # Os registos REAIS do Roblox não entram (uma pasta de teste entra).
    real_registos = tj._registos
    monkeypatch.setattr(tj, "_registos", lambda pastas, maximo: [] if pastas is tj.PASTAS_LOGS
                        else real_registos(pastas, maximo))
    # Modo jogo: nenhuma tecla real, nenhum Roblox à frente.
    import adapters.teclas_jogo as tecj
    import core.jogo as jg

    def proibido(*_a, **_k):
        raise AssertionError("teste a carregar em teclas reais (adapters/teclas_jogo.py)")

    monkeypatch.setattr(tecj, "_enviar", proibido)
    monkeypatch.setattr(jg, "roblox_em_foco", lambda: False)
    monkeypatch.setattr(jg, "_largar_real", lambda: None)
    # Piloto automático (piloto/): nenhum processo real.
    import piloto.voice_control as pvc

    def sem_processo(*_a, **_k):
        raise AssertionError("teste a lançar o piloto automático real (piloto/voice_control.py)")

    monkeypatch.setattr(pvc.PilotoAutomatico, "_lancar_real", staticmethod(sem_processo))


@pytest.fixture(autouse=True)
def _sem_guarda_roupa_real(monkeypatch):
    """O look do dia (core/look_do_dia.py) chama o app Guarda-Roupa com o
    token do Tiago. Nos testes: sem token (a secção não existe) e sem rede."""
    import core.look_do_dia as lk

    def proibido(*_a, **_k):
        raise AssertionError("teste a chamar o Guarda-Roupa real")

    monkeypatch.delenv("JARVIS_LOOK_TOKEN", raising=False)
    monkeypatch.delenv("JARVIS_LOOK_URL", raising=False)
    monkeypatch.setattr(lk, "_obter_json", proibido)


@pytest.fixture(autouse=True)
def _sem_focar_janelas(monkeypatch):
    """abrir_app põe a janela nova à frente numa thread que olha para o
    Windows REAL; num teste ela focaria o que nascesse no PC nesse momento."""
    from adapters import tools

    monkeypatch.setattr(tools, "FOCAR_JANELA_NOVA", False)


@pytest.fixture(autouse=True)
def _sem_teclado_nem_area_reais(monkeypatch):
    """Nenhum teste tecla de verdade nem mexe na área de transferência real.

    Aconteceu a 01/10: um teste antigo, que só trocava `_enviar`, passou a
    colar "dir  shutdown /s" (Ctrl+V a sério) na janela que estava em foco.
    Quem precisar destas peças troca-as por dublês — o monkeypatch do teste
    corre depois deste e prevalece.
    """
    import adapters.teclado as tk

    def proibido(*_a, **_k):
        raise AssertionError("teste a usar o teclado/área de transferência reais")

    for nome in ("_ler_texto_da_area", "_escrever_na_area"):
        monkeypatch.setattr(tk, nome, proibido)
    for nome in ("_enviar", "_ctrl_v", "_ctrl_c", "_atalho_ctrl"):
        monkeypatch.setattr(tk.Teclado, nome, proibido)
    # O ecrã de quem corre os testes pode estar bloqueado; o teste não.
    monkeypatch.setattr(tk, "pc_bloqueado", lambda: False)
    # Linux: o XTest escreveria na janela em foco de quem corre os testes.
    # Por omissão não há X; um teste que queira o caminho X11 troca isto.
    import adapters.x11 as x11

    monkeypatch.setattr(x11, "disponivel", lambda: False)
    monkeypatch.setattr(x11, "_carregar", lambda: False)
    for nome in ("digitar", "teclar_vks", "clicar"):
        monkeypatch.setattr(x11, nome, proibido)


@pytest.fixture(autouse=True)
def _sem_mexer_no_windows_real(monkeypatch):
    """Nenhum teste muda o volume, o tema, bloqueia o PC, tecla atalhos ou
    abre o Explorador/a câmara de quem os corre (adapters/sistema.py). Os
    testes do controlo do PC usam um Sistema dublê; isto é a rede debaixo
    dele, caso algum caminho chegue ao Sistema real."""
    import adapters.sistema as si

    def proibido(*_a, **_k):
        raise AssertionError("teste a mexer no Windows real (adapters/sistema.py)")

    for nome in ("_enviar_teclas", "_aplicar_volume", "_aplicar_mudo", "_escrever_registo",
                 "_difundir_mudanca_de_tema", "_bloquear_estacao", "_abrir_explorador",
                 "_abrir_uri"):
        monkeypatch.setattr(si, nome, proibido)


@pytest.fixture(autouse=True)
def _sem_teclas_reais(monkeypatch):
    """Nenhum teste lê o teclado real, manda a máscara do Alt nem bipa.

    Quem corre os testes pode estar a segurar o Ctrl — e a janela em foco
    dele (o VS Code, por exemplo) mudaria o ESTILO do ditado polido, e com
    ele o resultado dos testes."""
    import adapters.atalhos as at

    def proibido(*_a, **_k):
        raise AssertionError("teste a mandar teclas reais (máscara do Alt)")

    monkeypatch.setattr(at, "_estado_real", lambda vk: False)
    monkeypatch.setattr(at, "_mascarar_menu_real", proibido)
    monkeypatch.setattr(at, "_bipe", lambda modo: None)
    monkeypatch.setattr(at, "janela_em_foco", lambda: ("", ""))


@pytest.fixture(autouse=True)
def _sem_abrir_bloco_de_notas(monkeypatch):
    """O ditado pedido pela Siri abre um Bloco de notas a sério; num teste,
    isso abriria janelas no PC de quem corre os testes."""
    from core.assistant import Assistant

    monkeypatch.setattr(Assistant, "_abrir_bloco_do_ditado", lambda self: None)


@pytest.fixture(autouse=True)
def _sem_ui_automation_nem_realce_reais(monkeypatch):
    """Nenhum teste lê, clica ou desenha nas janelas reais de quem os corre.

    As ações no ecrã (core/acoes_ecra.py) agem pela UI Automation do Windows:
    um teste que esquecesse o dublê clicaria na janela que estivesse à frente.
    Trocam-se os pontos que tocam no mundo real — a janela da frente, ler a
    árvore, executar um padrão e abrir o processo do anel.
    """
    from adapters import realce, uia

    def proibido(*_a, **_k):
        raise AssertionError("teste a usar a UI Automation / o realce reais")

    monkeypatch.setattr(uia, "_executar_padrao", proibido)
    monkeypatch.setattr(uia, "janela_da_frente", proibido)
    monkeypatch.setattr(uia.LeitorUIA, "listar", proibido)
    monkeypatch.setattr(realce, "_lancar_processo", proibido)


@pytest.fixture(autouse=True)
def _sem_sessao_multimedia_real(monkeypatch):
    """Nenhum teste lê nem comanda a música de quem os corre (adapters/media.py).

    Sem isto, "pausa a música" num teste do controlo do PC pausaria o
    Spotify real, e "o que está a tocar?" responderia com a música do PC em
    vez do dublê. Os motores reais passam a dizer "nada a tocar / não deu" —
    o caminho de recuo (títulos das janelas e teclas do Sistema dublê) é o
    que os testes antigos já exercitam. O leitor partilhado recomeça vazio,
    para a cache de um teste não passar para o seguinte.
    """
    import adapters.media as me

    monkeypatch.setattr(me, "_winrt_disponivel", lambda: False)
    monkeypatch.setattr(me, "_ler_winrt", lambda: None)
    monkeypatch.setattr(me, "_capa_winrt", lambda chave: None)
    monkeypatch.setattr(me, "_controlar_winrt", lambda acao: False)
    monkeypatch.setattr(me, "_ler_powershell", lambda: None)
    monkeypatch.setattr(me, "_controlar_powershell", lambda acao: False)
    # Linux: o MPRIS pausaria o Spotify/YouTube real de quem corre os testes.
    monkeypatch.setattr(me, "_ler_mpris", lambda: None)
    monkeypatch.setattr(me, "_capa_mpris", lambda chave: None)
    monkeypatch.setattr(me, "_controlar_mpris", lambda acao: False)
    monkeypatch.setattr(me, "_LEITOR", None)


@pytest.fixture(autouse=True)
def _sem_apps_da_loja_reais(monkeypatch):
    """A descoberta das apps da Loja chama o PowerShell (Get-StartApps): nos
    testes o catálogo vê só o que cada teste lhe der."""
    import adapters.catalogo as cat

    monkeypatch.setattr(cat, "_apps_da_loja", lambda *a, **k: [])


@pytest.fixture(autouse=True)
def _sem_definicoes_do_painel_reais(monkeypatch, tmp_path_factory):
    """As definições que o Tiago muda no painel (data/definicoes.yaml) não
    podem entrar nos testes: 23/10, a cor da pílula escolhida no painel
    (#340404) partiu o teste dos valores de origem. Cada teste vê uma
    sobreposição vazia, a não ser que use um config próprio em tmp_path."""
    import core.definicoes as de
    from core.config import ROOT

    real = de.caminho_sobreposicao
    vazio = tmp_path_factory.mktemp("sem_definicoes") / "definicoes.yaml"

    def isolado(caminho_config):
        p = real(caminho_config)
        return vazio if p.resolve() == (ROOT / "data" / de.ARQUIVO).resolve() else p

    monkeypatch.setattr(de, "caminho_sobreposicao", isolado)


@pytest.fixture(autouse=True)
def _sem_spotify_real(monkeypatch):
    """core/musica.py abre spotify:search: e carrega no Play pela UIA. Nos
    testes, só com os dublês que cada teste passar."""
    import core.musica as mu

    real = mu.tocar

    def guardado(consulta, so_procurar=False, **kw):
        kw.setdefault("abrir", lambda uri: None)
        kw.setdefault("janela_spotify", lambda: None)
        kw.setdefault("esperar_s", 0.0)
        kw.setdefault("dormir", lambda s: None)
        return real(consulta, so_procurar, **kw)

    monkeypatch.setattr(mu, "tocar", guardado)


@pytest.fixture(autouse=True)
def _sem_notificacoes_reais(monkeypatch):
    """O fim de um foco/temporizador abre um balão no ambiente de trabalho
    (notify-send); nos testes, não."""
    import core.organizador as org

    monkeypatch.setattr(org, "_notificacao_desktop", lambda _t: None)


@pytest.fixture(autouse=True)
def _sem_navegador_real(monkeypatch):
    """"pesquisar X no YouTube" (core/web_rapida.py) abriria o navegador."""
    from core.assistant import Assistant

    monkeypatch.setattr(Assistant, "_abrir_web", staticmethod(lambda url: None))
    # Nem ficheiros de rascunho abertos no editor real.
    monkeypatch.setattr(Assistant, "RASCUNHO_EM_FICHEIRO", False)
    # A camada 1 nos testes só por regras: nada de chamar o Ollama real.
    monkeypatch.setattr(Assistant, "_classificador_gerar", False)


@pytest.fixture(autouse=True)
def _sem_palavra_de_ativacao_real(monkeypatch):
    """Os modelos ONNX do "Hey JARVIS" não carregam nos testes do laço de voz:
    quem testa a ativação constrói o DetetorAtivacao com sessões dublês."""
    import adapters.ativacao as at

    monkeypatch.setattr(at, "criar_detetor", lambda cfg: None)


@pytest.fixture(autouse=True)
def _sem_atspi_real(monkeypatch):
    """Nenhum teste fala com a árvore de acessibilidade real (nem liga a
    acessibilidade da sessão): o leitor por omissão vira um leitor vazio."""
    import adapters.atspi as at

    monkeypatch.setattr(at, "ligar_acessibilidade", lambda: False)
    monkeypatch.setattr(at, "leitor_padrao",
                        lambda: at.LeitorATSPI(pedir=lambda p: None, clicar=lambda x, y: None))
