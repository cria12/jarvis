"""O que a suite de QA de 25/11 encontrou partido no Linux, agora coberto.

Temporizadores (R1/R2), pesquisa na web e documentos novos (A5/A6), apps do
Windows traduzidas para .desktop (A1/A4), infinitivos no controlo do PC
(A7/A8/M2/M3), tema do Xfce, e o ditado (D2/D3).
"""
import sys
from pathlib import Path

import pytest

from adapters import apps_linux, sistema
from core import controlo_pc, ditado_polido, temporizador, web_rapida


# ------------------------------------------------------------ temporizadores
@pytest.mark.parametrize("frase,segundos", [
    ("defina um temporizador de 1 minuto", 60),
    ("Hey JARVIS, defina um temporizador de 1 hora e meia.", 5400),
    ("timer de 90 segundos", 90),
    ("põe um temporizador de dois minutos e trinta segundos", 150),
    ("temporizador de meia hora", 1800),
    ("temporizador de 1 hora e 30 minutos", 5400),
])
def test_temporizador_entende_a_duracao(frase, segundos):
    assert temporizador.detectar(frase) == ("criar", segundos)


def test_foco_nao_e_temporizador():
    assert temporizador.detectar("foco de 25 minutos") is None


class _TimerFalso:
    def __init__(self, s, f):
        self.s, self.f, self.cancelado = s, f, False

    def start(self):
        pass

    def cancel(self):
        self.cancelado = True


def test_varios_temporizadores_e_o_fim_avisa():
    criados, avisos, agora = [], [], [100.0]
    t = temporizador.Temporizadores(
        notificar=avisos.append, relogio=lambda: agora[0],
        criar_timer=lambda s, f: criados.append(_TimerFalso(s, f)) or criados[-1])
    assert t.criar(60) == "Temporizador de 1 minuto a contar."
    assert "Tens mais 1 a correr" in t.criar(5400)
    agora[0] += 30
    assert t.quanto_falta().startswith("Faltam 30 segundos no de 1 minuto")
    criados[0].f()
    assert avisos == ["Acabou o temporizador de 1 minuto."]
    assert t.cancelar() == "Cancelei o temporizador de 1 hora e 30 minutos."
    assert criados[1].cancelado and not t.ativo


# ------------------------------------------------------------ web
@pytest.mark.parametrize("frase,url", [
    ("Hey JARVIS, pesquisar lo-fi no YouTube.", "https://www.youtube.com/results?search_query=lo-fi"),
    ("abrir um novo Google Doc", "https://docs.new"),
    ("cria uma nova planilha", "https://sheets.new"),
    ("pesquisa receitas de bacalhau no google", "https://www.google.com/search?q=receitas+de+bacalhau"),
])
def test_web_rapida(frase, url):
    assert web_rapida.detectar(frase)[0] == url


@pytest.mark.parametrize("frase", ["abrir o youtube", "toque Billie Jean no Spotify",
                                   "abrir Bloco de Notas", "abrir um novo separador"])
def test_web_rapida_deixa_o_resto(frase):
    assert web_rapida.detectar(frase) is None


def test_web_rapida_abre_e_responde():
    abertos = []
    assert web_rapida.tratar("abrir um novo Google Doc", abrir=abertos.append) == \
        "Abri um documento novo em branco."
    assert abertos == ["https://docs.new"]


# ------------------------------------------------------------ apps no Linux
def _desktop(pasta: Path, ident: str, nome: str, exe: str = "/bin/true") -> None:
    (pasta / f"{ident}.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName={nome}\nExec={exe} %U\n", encoding="utf-8")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="ficheiros .desktop são do Linux")
def test_apps_do_windows_viram_desktop(tmp_path):
    _desktop(tmp_path, "code", "Visual Studio Code")
    _desktop(tmp_path, "thunar", "Thunar")
    _desktop(tmp_path, "gvim", "GVim")
    inst = apps_linux.apps_instaladas([tmp_path])
    notepad = r"shell:AppsFolder\Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"
    # nunca o vim: "digite hello world" em modo normal seriam comandos
    assert apps_linux.comando_linux("Bloco de notas", notepad, inst) == ["gtk-launch", "code"]
    assert apps_linux.comando_linux("explorador de arquivos", "explorer.exe", inst) == \
        ["gtk-launch", "thunar"]
    assert apps_linux.comando_linux("Visual Studio Code", r"C:\x\Code.lnk", inst) == \
        ["gtk-launch", "code"]
    assert apps_linux.comando_linux("calculadora", "calc.exe", inst) is None


def test_desktop_escondido_ou_sem_binario_nao_conta(tmp_path):
    (tmp_path / "x.desktop").write_text("[Desktop Entry]\nType=Application\nName=X\n"
                                        "Exec=/bin/true\nNoDisplay=true\n", encoding="utf-8")
    _desktop(tmp_path, "y", "Y", exe="/nao/existe")
    assert apps_linux.apps_instaladas([tmp_path]) == []


# ------------------------------------------------------------ controlo do PC
@pytest.mark.parametrize("frase,tipo", [
    ("ajustar o volume para 30", "volume_definir"),
    ("ativar modo escuro", "tema_escuro"),
    ("ativar o modo claro", "tema_claro"),
    ("pausar", "musica_pausar"),
    ("reproduzir", "musica_continuar"),
])
def test_infinitivos(frase, tipo):
    assert controlo_pc.detectar(frase).tipo == tipo


def test_tema_par_do_xfce():
    inst = ["WhiteSur-Dark", "WhiteSur-Dark-solid", "WhiteSur-Light", "WhiteSur-Light-solid",
            "Adwaita", "Adwaita-dark"]
    assert sistema.tema_par("WhiteSur-Dark-solid", True, inst) == "WhiteSur-Light-solid"
    assert sistema.tema_par("WhiteSur-Light-solid", False, inst) == "WhiteSur-Dark-solid"
    assert sistema.tema_par("Adwaita-dark", True, inst) == "Adwaita"
    assert sistema.tema_par("Adwaita", False, inst) == "Adwaita-dark"


# ------------------------------------------------------------ ditado
@pytest.mark.parametrize("dito,limpo", [
    ("Hum... então eu acho que... é... nós deveríamos ir.", "Então eu acho que nós deveríamos ir."),
    ("Ele disse que... é... complicado.", "Ele disse que... é... complicado."),
    ("Lista de compras item um leite item dois ovos", "Lista de compras:\n1. Leite\n2. Ovos"),
    ("lista de compras ponto um leite ponto dois ovos ponto três pão",
     "Lista de compras:\n1. Leite\n2. Ovos\n3. Pão"),
    ("o item dois da pauta é urgente", "O item dois da pauta é urgente."),
])
def test_ditado_qa(dito, limpo):
    assert ditado_polido.polir(dito) == limpo


# ================================================================ FASE 1
# ---------------------------------------------------- 4. correções faladas
@pytest.mark.parametrize("dito,limpo", [
    ("vou na sexta, aliás, no sábado", "Vou no sábado."),
    ("vamos pelo parque, aliás, pela praia", "Vamos pela praia."),
    ("encontro com o Pedro, ou melhor, com o João", "Encontro com o João."),
    ("a reunião é amanhã às 5. Na verdade, mude amanhã para sexta.", "A reunião é sexta às 5."),
    # o que NÃO é correção fica
    ("vi o João, aliás, o João mandou beijos", "Vi o João, aliás, o João mandou beijos."),
    ("gosto de café, aliás, de chá também", "Gosto de café, aliás, de chá também."),
    ("troca o pneu por um novo", "Troca o pneu por um novo."),
    ("mas na verdade não veio", "Mas na verdade não veio."),
])
def test_correcoes_faladas(dito, limpo):
    assert ditado_polido.polir(dito) == limpo


# ---------------------------------------------------- 5. camada 1 / regra de ouro
from core.router import classificador as cls  # noqa: E402


@pytest.mark.parametrize("frase,intencao", [
    ("ajusta o brilho para 50", "brilho"),
    ("liga o bluetooth", "bluetooth"),
    ("desliga o wi-fi", "wifi"),
    ("não deixes o PC dormir", "manter_acordado"),
    ("aumenta o som", "volume_mais"),
    ("defina um timer de 2 minutos", "temporizador"),
])
def test_classificador_por_regras(frase, intencao):
    it = cls.classificar(frase)
    assert it.intencao == intencao and it.confianca >= cls.LIMIAR_PADRAO


@pytest.mark.parametrize("frase", ["quem foi Pelé?", "qual é o volume ideal para ouvir música?",
                                   "como ligo o bluetooth no linux?"])
def test_perguntas_nao_sao_ordens(frase):
    it = cls.classificar(frase)
    assert it is None or it.confianca < cls.LIMIAR_PADRAO


def test_json_do_modelo_e_validado():
    ok = cls.intencao_de_json('{"intencao":"volume_definir","argumentos":{"nivel":30},"confianca":0.93}')
    assert ok.intencao == "volume_definir" and ok.argumentos == {"nivel": 30}
    assert cls.frase_canonica(ok) == "volume em 30"
    for mau in ['{"intencao":"formatar_disco","argumentos":{},"confianca":1}',
                '{"intencao":"volume_definir","argumentos":{"nivel":300},"confianca":1}',
                '{"intencao":"temporizador","argumentos":{},"confianca":0.9}',
                "não é json"]:
        assert cls.intencao_de_json(mau) is None


def test_modelo_so_quando_as_regras_nao_chegam():
    chamadas = []

    def gerar(msgs):
        chamadas.append(msgs[-1]["content"])
        return '{"intencao":"abrir_app","argumentos":{"nome":"calendário"},"confianca":0.9}'

    assert cls.classificar("aumenta o som", gerar=gerar).origem == "regras"
    assert chamadas == []
    it = cls.classificar("abre o calendário", gerar=gerar)
    assert it.intencao == "abrir_app" and chamadas == ["abre o calendário"]


@pytest.mark.parametrize("frase,afirma", [
    ("O volume foi ajustado para 30.", True), ("Modo escuro ativado.", True),
    ("Okay, estou definindo um temporizador de 1 minuto.", True),
    ("Pronto, o temporizador começou!", True), ("Ativei o modo escuro para você.", True),
    ("Pedro Álvares Cabral descobriu o Brasil em 1500.", False),
    ("O modo escuro reduz o cansaço visual.", False),
    ("Para ajustar o brilho, use as teclas do monitor.", False),
    ("Abri a janela ontem?", False),
    ("O modo escuro, quando ativado, reduz o cansaço visual.", False),
    ("Volume ajustado para 30.", True), ("O temporizador está configurado.", True),
    ("O modo avião foi ativado.", True),
])
def test_guarda_de_acoes_fingidas(frase, afirma):
    assert cls.afirma_acao(frase) is afirma


def test_assistente_recusa_com_honestidade_o_que_nao_sabe_fazer(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "O brilho foi ajustado para 50.")
    final = [e for e in a.ask("ajusta o brilho para 50") if e.kind == "done"][-1]
    assert "Ainda não consigo mudar o brilho" in final.text and "Não mudei nada" in final.text


def test_llm_que_finge_uma_acao_e_corrigido_antes_da_voz(tmp_path):
    from tests.test_voice import LLMDecideFalando, _FerrQueGrava, montar_assistente

    a = montar_assistente(tmp_path, "", com_contexto=False, ferramentas=_FerrQueGrava())
    a.llm = LLMDecideFalando(["O modo avião ", "foi ativado. ", "Mais alguma coisa?"])
    eventos = list(a.ask("o que achas do modo avião"))
    frases = [e.text for e in eventos if e.kind == "sentence"]
    assert frases == [cls.FRASE_HONESTA]
    assert [e for e in eventos if e.kind == "done"][-1].text == cls.FRASE_HONESTA


# ---------------------------------------------------- 1. palavra de ativação
import numpy as np  # noqa: E402

from adapters import ativacao as at  # noqa: E402


class _Sessao:
    def __init__(self, nome, saida):
        self._nome, self._saida = nome, saida

    def get_inputs(self):
        from types import SimpleNamespace

        return [SimpleNamespace(name=self._nome)]

    def run(self, _out, feed):
        return [self._saida(next(iter(feed.values())))]


def _detetor(pontuacoes, relogio=lambda: 0.0, **kw):
    seq = iter(pontuacoes)
    mel = _Sessao("input", lambda x: np.ones((1, 1, 8, 32), np.float32))
    emb = _Sessao("input_1", lambda x: np.ones((1, 1, 1, 96), np.float32))
    ww = _Sessao("x.1", lambda x: np.array([[next(seq)]], np.float32))
    return at.DetetorAtivacao(None, sessoes=(mel, emb, ww), relogio=relogio, **kw)


def test_ativacao_junta_quadros_de_512_em_blocos_de_80_ms():
    d = _detetor([0.0] * 20)
    quadro = np.zeros(512, np.int16).tobytes()
    saidas = [d.processar(quadro) for _ in range(5)]          # 2560 amostras = 2 blocos
    assert [s is not None for s in saidas] == [False, False, True, False, True]


def test_ativacao_ignora_o_aquecimento_e_respeita_o_limiar_e_a_espera():
    agora = [0.0]
    d = _detetor([0.9] * 5 + [0.2, 0.9, 0.95, 0.9], relogio=lambda: agora[0],
                 limiar=0.5, espera_s=2.0)
    bloco = np.zeros(1280, np.int16).tobytes()
    pts = [d.processar(bloco) for _ in range(9)]
    assert pts[:5] == [0.0] * 5                                # aquecimento
    assert not d.disparou(pts[5])                              # 0,2 < limiar
    assert d.disparou(pts[6])                                  # 0,9: dispara
    agora[0] = 1.0
    assert not d.disparou(pts[7])                              # dentro da espera
    agora[0] = 3.5
    assert d.disparou(pts[8])


def test_turno_ativado_fecha_depois_de_6_s_sem_fala():
    agora = [0.0]
    t = at.TurnoAtivado(silencio_s=6.0, relogio=lambda: agora[0])
    t.abrir()
    agora[0] = 5.9
    assert not t.passo(falando=False)
    assert not t.passo(falando=True)                           # fala adia o fim
    agora[0] = 11.0
    assert not t.passo(falando=False)
    agora[0] = 12.0
    assert t.passo(falando=False)


def test_voice_loop_ao_ativar_emite_e_abre_a_escuta():
    from types import SimpleNamespace

    from core.config import AtivacaoCfg
    from interfaces.voice_loop import VoiceLoop

    eventos = []
    eu = SimpleNamespace(cfg=SimpleNamespace(ativacao=AtivacaoCfg()), _mudo=False, em_aula=False,
                         assistant=SimpleNamespace(ditando=False),
                         _emitir=eventos.append, _seguimento_ate=0.0)
    VoiceLoop._ao_ativar(eu, 0.93)
    assert eventos[0] == {"tipo": "WAKE_WORD_DETECTED", "pontuacao": 0.93}
    assert eventos[1]["tipo"] == "seguimento" and eventos[1]["segundos"] == 6.0
    assert eu._seguimento_ate > 0 and eu._por_ativacao


def test_hey_jarvis_sai_do_texto_do_comando():
    from core.generator import remover_vocativo

    assert remover_vocativo("Hey Jarvis, que horas são?") == "que horas são?"
    assert remover_vocativo("Hei, Djarvis. Que horas são?") == "Que horas são?"
    assert remover_vocativo("Rei do pop morreu") == "Rei do pop morreu"


# ---------------------------------------------------- 2. AT-SPI
from adapters import atspi  # noqa: E402
from adapters import uia as U  # noqa: E402


def _arvore():
    return [
        {"caminho": [0, 0], "papel": "entry", "nome": "Pesquisar", "retangulo": [10, 20, 300, 28],
         "estados": ["editavel", "ativado", "mostrado"], "acoes": ["activate"]},
        {"caminho": [0, 1], "papel": "push button", "nome": "Exportar", "retangulo": [10, 60, 90, 26],
         "estados": ["ativado", "mostrado"], "acoes": ["click"]},
        {"caminho": [0, 2], "papel": "push button", "nome": "Comprar agora", "retangulo": [10, 90, 90, 26],
         "estados": ["ativado", "mostrado"], "acoes": []},
        {"caminho": [0, 3], "papel": "filler", "nome": "", "retangulo": [0, 0, 5, 5],
         "estados": [], "acoes": []},
    ]


class _AtspiFalso:
    def __init__(self, arvore=None, agir=None):
        self.pedidos, self.arvore = [], arvore if arvore is not None else _arvore()
        self.resposta_agir = agir or {"ok": True}

    def __call__(self, p):
        self.pedidos.append(p)
        if p["op"] == "ping":
            return "pong"
        if p["op"] == "frente":
            return {"id": "42:3:0", "titulo": "Teste", "app": "teste", "pid": 42}
        if p["op"] == "listar":
            return self.arvore
        if p["op"] == "agir":
            return self.resposta_agir
        if p["op"] == "textos":
            return {"linhas": [[0, 40, 10, 10, "segunda"], [0, 10, 10, 10, "primeira"]],
                    "janela": [0, 0, 800, 600]}


def test_atspi_traduz_papeis_para_o_vocabulario_do_uia():
    cs = [atspi.traduzir(i) for i in _arvore()]
    assert cs[0].tipo == U.CAMPO and "valor" in cs[0].padroes
    assert cs[1].tipo == U.BOTAO and cs[1].padroes == frozenset({"invocar"})
    assert cs[3] is None                                       # "filler" não se fala


def test_atspi_encontra_da_coordenadas_e_clica():
    falso = _AtspiFalso()
    L = atspi.LeitorATSPI(pedir=falso, clicar=lambda x, y: None)
    assert L.disponivel() == (True, "")
    c, motivo = L.encontrar_elemento("botão exportar")
    assert c.nome == "Exportar" and motivo == ""
    assert L.obter_coordenadas(c) == (10, 60, 90, 26)
    L.invocar(c)
    assert falso.pedidos[-1] == {"op": "agir", "id": "42:3:0", "caminho": [0, 1],
                                 "acao": "invocar", "texto": ""}


def test_atspi_sem_acao_cai_para_o_clique_do_rato():
    cliques = []
    L = atspi.LeitorATSPI(pedir=_AtspiFalso(agir={"ok": False, "erro": "sem_acao"}),
                          clicar=lambda x, y: cliques.append((x, y)))
    c, _ = L.encontrar_elemento("pesquisar")
    L.invocar(c)
    assert cliques == [(160, 34)]                              # o centro do campo


def test_atspi_nunca_carrega_em_comprar():
    L = atspi.LeitorATSPI(pedir=_AtspiFalso(), clicar=lambda x, y: None)
    c = [x for x in L.listar(L.janela_da_frente().hwnd) if x.nome == "Comprar agora"][0]
    with pytest.raises(PermissionError):
        L.invocar(c)


def test_atspi_elemento_ausente_ou_janela_sem_arvore():
    L = atspi.LeitorATSPI(pedir=_AtspiFalso(), clicar=lambda x, y: None)
    assert L.encontrar_elemento("caixa de mensagem") == (None, atspi.NAO_ENCONTRADO)
    vazio = atspi.LeitorATSPI(pedir=_AtspiFalso(arvore=[]), clicar=lambda x, y: None)
    c, motivo = vazio.encontrar_elemento("botão exportar")
    assert c is None and motivo.startswith(atspi.NAO_ENCONTRADO) and "reinicie" in motivo


# ---------------------------------------------------- 3. leitura do ecrã / OCR
from adapters import ocr  # noqa: E402


def test_ler_janela_pela_arvore_sem_ocr():
    L = atspi.LeitorATSPI(pedir=_AtspiFalso(), clicar=lambda x, y: None)
    falso = _AtspiFalso()
    falso_textos = lambda p: ({"linhas": [[0, 40, 1, 1, "erro: No module named requests"],
                                          [0, 10, 1, 1, "Traceback (most recent call last):"]],
                               "janela": [0, 0, 800, 600]} if p["op"] == "textos" else falso(p))
    L = atspi.LeitorATSPI(pedir=falso_textos, clicar=lambda x, y: None)
    r = ocr.ler_texto_da_janela_ativa(leitor=L, ocr=lambda png: pytest.fail("não era preciso OCR"))
    assert r.ok and r.idioma == "arvore"
    assert r.linhas == ["Traceback (most recent call last):", "erro: No module named requests"]


def test_sem_arvore_e_sem_tesseract_diz_porque(monkeypatch):
    monkeypatch.setattr(ocr, "tesseract_disponivel", lambda: (False, "o OCR precisa do Tesseract"))
    L = atspi.LeitorATSPI(pedir=_AtspiFalso(arvore=[]), clicar=lambda x, y: None)
    vazio = lambda p: ({"linhas": [], "janela": [0, 0, 1, 1]} if p["op"] == "textos"
                       else _AtspiFalso()(p))
    L = atspi.LeitorATSPI(pedir=vazio, clicar=lambda x, y: None)
    r = ocr.ler_texto_da_janela_ativa(leitor=L)
    assert not r.ok and "Tesseract" in r.erro and "Teste" in r.erro


def test_sem_arvore_usa_o_ocr_da_captura():
    vazio = lambda p: ({"linhas": [], "janela": [5, 6, 300, 200]} if p["op"] == "textos"
                       else _AtspiFalso()(p))
    L = atspi.LeitorATSPI(pedir=vazio, clicar=lambda x, y: None)
    regioes = []
    r = ocr.ler_texto_da_janela_ativa(
        leitor=L, ocr=lambda png: ["Olá mundo"],
        capturar_fn=lambda reg: regioes.append(reg) or ("/x.png", 300, 200))
    assert r.ok and r.linhas == ["Olá mundo"] and regioes == [(5, 6, 300, 200)]



def test_modelo_nao_pode_escolher_acao_sem_palavras_que_a_justifiquem():
    """Ao vivo, 25/11: "coloca o modo avião" -> o modelo disse "mudo" e o PC
    ficou em mudo. Sem "mudo/som/silenciar" no pedido, não há mudo."""
    def gerar(_msgs):
        return '{"intencao":"mudo","argumentos":{},"confianca":0.9}'

    assert cls.classificar("põe o modo foco", gerar=gerar).intencao == "nenhuma"
    assert cls.classificar("silencia o pc", gerar=gerar).intencao == "mudo"
    it = cls.classificar("coloca o modo avião", gerar=gerar)
    assert it.intencao == "modo_aviao" and "modo avião" in cls.recusa_honesta(it)


def test_evidencia_exige_o_verbo_e_o_numero():
    """"põe a música do Queen": o modelo disse "pausar" (visto a 25/11)."""
    pausar = lambda _m: '{"intencao":"musica_pausar","argumentos":{},"confianca":0.8}'
    assert cls.classificar("põe a música do Queen", gerar=pausar).intencao == "nenhuma"
    assert cls.classificar("para a música", gerar=pausar).intencao == "musica_pausar"
    vol = lambda _m: '{"intencao":"volume_definir","argumentos":{"nivel":80},"confianca":0.9}'
    assert cls.classificar("coloca o som alto", gerar=vol).intencao == "nenhuma"


def test_explica_o_erro_neste_terminal_vai_ao_ecra():
    from core.controlo_pc import pedido_de_tela

    assert pedido_de_tela("explica o erro neste terminal") == "erro"
    assert pedido_de_tela("explique o erro no terminal") == "erro"
