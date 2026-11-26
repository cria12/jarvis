# -*- coding: utf-8 -*-
"""Ditado por voz: gatilhos, máquina de estados e o que NUNCA é digitado.

O risco central desta ferramenta é digitar a coisa errada na janela errada.
Os testes aqui existem para travar as três regras que evitam isso: o comando
não vira texto, o gatilho não dispara em conversa normal, e nada é digitado
antes de você mandar.
"""
from __future__ import annotations

import sys

import pytest

from jarvis_ditado import INICIAR, PARAR, Ditado


class TecladoFalso:
    def __init__(self):
        self.digitado = ""
        self.falhar = False

    def digitar(self, texto):
        if self.falhar:
            raise OSError("janela elevada")
        self.digitado += texto
        return len(texto)

    def janela_em_foco(self):
        return "Bloco de Notas"


@pytest.fixture
def d():
    return Ditado(cfg=None, teclado=TecladoFalso())


# ----------------------------------------------------------------- gatilhos
@pytest.mark.parametrize("fala", [
    "Jarvis, transcreva",
    "jarvis transcreva isso aqui",
    "JARVIS TRANSCREVA",
    "ei jarvis, transcrição",
    "jarves, transcreva",        # o Whisper erra o nome o tempo todo
    "jarvez transcreva",
    "Aviso e transcreva.",       # o que o Whisper devolveu de VERDADE
    "transcreva",                # imperativo sozinho: é uma ordem
    "jarvis, transcrever",       # infinitivo vale com o nome
    "começar a transcrição",
])
def test_o_gatilho_aceita_como_a_pessoa_realmente_fala(fala):
    assert INICIAR.search(fala)


@pytest.mark.parametrize("fala", [
    "parar transcrição", "para a transcrição", "encerrar transcrição",
    "Jarvis, pare", "parar de digitar", "jarvis chega",
])
def test_as_formas_de_parar(fala):
    assert PARAR.search(fala)


@pytest.mark.parametrize("fala", [
    "bom dia pessoal",
    "vou falar sobre o contrato",
    "vou transcrever essa entrevista depois",   # INFINITIVO: fala normal
    "a transcrição ficou boa",                  # substantivo solto
    "o Jarvis é legal",             # o NOME sozinho também não
    "parei o carro",
])
def test_conversa_normal_nao_liga_nem_desliga_nada(fala):
    """Testado pelo COMPORTAMENTO, não pela regex isolada.

    `PARAR` é permissiva de propósito — a palavra "transcrição" sozinha basta —
    mas ela só é consultada quando o ditado JÁ ESTÁ ATIVO. É essa ordem que
    torna a permissividade segura, e é ela que precisa ser testada.
    """
    d = Ditado(cfg=None, teclado=TecladoFalso())
    d.processar(fala)
    assert d.ativo is False, f"{fala!r} ligou o ditado sozinho"
    assert d.teclado.digitado == ""


# ------------------------------------------------------- máquina de estados
def test_nada_e_digitado_antes_do_gatilho(d):
    d.processar("bom dia, isso aqui é uma conversa qualquer")
    assert d.teclado.digitado == "" and d.ativo is False


def test_depois_do_gatilho_a_fala_vira_texto(d):
    d.processar("Jarvis, transcreva")
    d.processar("bom dia a todos")
    assert d.teclado.digitado == "bom dia a todos" and d.ativo is True


def test_o_proprio_comando_nunca_e_digitado(d):
    """Se "Jarvis, transcreva" fosse digitado, apareceria no texto do usuário."""
    d.processar("Jarvis, transcreva")
    assert d.teclado.digitado == ""


def test_o_que_vem_depois_do_gatilho_ja_conta(d):
    """Quem diz "Jarvis, transcreva: bom dia" não quer perder o "bom dia"."""
    d.processar("Jarvis, transcreva: bom dia a todos")
    assert d.teclado.digitado == "bom dia a todos"


def test_a_frase_de_parada_nao_vira_texto(d):
    """A ordem de checagem é o que garante isto."""
    d.processar("Jarvis, transcreva")
    d.processar("primeira frase")
    d.processar("parar transcrição")
    assert "parar" not in d.teclado.digitado.lower()
    assert d.ativo is False


def test_o_que_vem_antes_da_parada_ainda_e_ditado(d):
    d.processar("Jarvis, transcreva")
    d.processar("e é isso. Parar transcrição.")
    # O ponto FICA: é a pontuação da frase ditada, não o separador do comando.
    assert d.teclado.digitado.strip() == "e é isso."
    assert d.ativo is False


def test_a_virgula_separadora_some_mas_o_ponto_fica(d):
    d.processar("Jarvis, transcreva")
    d.processar("acabei, parar transcrição")
    assert d.teclado.digitado.strip() == "acabei"
    assert d.ativo is False


def test_depois_de_parar_ele_volta_a_ignorar_tudo(d):
    d.processar("Jarvis, transcreva")
    d.processar("parar transcrição")
    d.processar("isso aqui não deve ser digitado")
    assert "não deve" not in d.teclado.digitado


def test_as_frases_ganham_espaco_entre_elas(d):
    d.processar("Jarvis, transcreva")
    d.processar("primeira frase")
    d.processar("segunda frase")
    assert d.teclado.digitado == "primeira frase segunda frase"


def test_o_texto_nao_comeca_com_espaco_solto(d):
    d.processar("Jarvis, transcreva")
    d.processar("começo")
    assert not d.teclado.digitado.startswith(" ")


def test_falha_ao_digitar_nao_derruba_o_laco(d):
    """Janela elevada recusa entrada sintética; o ditado segue esperando."""
    d.processar("Jarvis, transcreva")
    d.teclado.falhar = True
    d.processar("texto que não vai entrar")
    assert d.ativo is True and d.digitados == 0


def test_fala_vazia_e_ignorada(d):
    d.processar("Jarvis, transcreva")
    d.processar("")
    d.processar("   ")
    assert d.teclado.digitado == ""


# ------------------------------------------------------- digitação unicode
def test_acento_e_emoji_viram_unidades_utf16():
    """SendInput manda CARACTERE, não tecla — é o que faz "ção" funcionar."""
    from adapters.teclado import _unidades

    assert list(_unidades("ção")) == [231, 227, 111]
    assert len(list(_unidades("😊"))) == 2      # par de substitutos


# ------------------- o modo verbal separa a ordem da conversa
@pytest.mark.parametrize("fala,liga", [
    ("transcreva", True),                          # imperativo = ordem
    ("Jarvis, transcreva agora", True),
    ("jarvis, transcrever", True),                 # infinitivo + nome
    ("começar a transcrição", True),
    ("vou transcrever essa entrevista", False),    # infinitivo solto = conversa
    ("preciso transcrever o áudio da reunião", False),
    ("a transcrição ficou boa", False),
])
def test_imperativo_liga_infinitivo_sozinho_nao(fala, liga):
    """"Transcreva" é ordem; "transcrever" aparece em frase comum.

    Sem essa distinção, "vou transcrever essa entrevista depois" começava a
    digitar no meio da conversa da pessoa.
    """
    assert bool(INICIAR.search(fala)) is liga


def test_o_desligamento_tolera_o_que_o_whisper_erra(d):
    """Medido: "parar transcrição" voltou do Whisper como "Ará Transcrição."."""
    d.processar("transcreva")
    d.processar("Ará Transcrição.")
    assert d.ativo is False


@pytest.mark.parametrize("ruim", ["inscrição", "transmissão", "transporte",
                                  "descrição", "trânsito"])
def test_palavras_parecidas_nao_ligam_nada(ruim):
    """Por que não uso comparação aproximada no comando.

    Medindo a similaridade com "transcreva": o erro REAL do Whisper
    ("transqueiva") deu 0,76 e "inscrição" deu 0,80. Não existe corte que
    aceite um e recuse o outro — então o casamento é exato, e quem falha
    repete a frase ou usa Ctrl+Alt+D.
    """
    assert not INICIAR.search(f"a {ruim} está pronta")


def test_o_atalho_existe_para_quando_a_voz_falhar():
    """O desligamento não pode depender do reconhecimento de fala."""
    from adapters.teclado import Teclado

    assert hasattr(Teclado, "atalho_pressionado")


def test_o_verbo_do_comando_nao_vaza_para_o_texto(d):
    """O casamento começa em "transcrição"; "parar" vinha antes e sobrava."""
    d.processar("transcreva")
    d.processar("primeira frase parar transcrição")
    assert d.teclado.digitado.strip() == "primeira frase"
    assert d.ativo is False


def test_a_palavra_transcricao_so_desliga_quando_ja_esta_ligado(d):
    """A permissividade do desligamento é segura pela ORDEM, não pela regex."""
    d.processar("a transcrição ficou boa")          # inativo: ignora
    assert d.ativo is False and d.teclado.digitado == ""
    d.processar("começar a transcrição")            # liga
    assert d.ativo is True
    d.processar("essa transcrição")                 # ativo: desliga
    assert d.ativo is False


# ============================ ditado DENTRO do JARVIS ========================
# Um script separado disputaria o microfone com o assistente. Aqui o ditado é
# só um destino diferente para o texto que o loop de voz já transcreve.
def _assistente_ditando(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent))
    from test_voice import montar_assistente

    a = montar_assistente(tmp_path, "resposta que nao deve sair")
    a.teclado = TecladoFalso()
    return a


def test_o_comando_de_voz_liga_o_ditado(tmp_path):
    a = _assistente_ditando(tmp_path)
    eventos = list(a.ask("Jarvis, transcreva"))
    assert a.ditando is True
    assert any(e.kind == "ditado" for e in eventos)


def test_falando_ele_digita_em_vez_de_responder(tmp_path):
    a = _assistente_ditando(tmp_path)
    list(a.ask("Jarvis, transcreva"))
    eventos = list(a.ask("A informação está na seção de manutenção."))
    assert a.teclado.digitado.strip() == "A informação está na seção de manutenção."
    # `done` VAZIO: ditando ele não fala, senão a própria voz viraria texto.
    final = [e for e in eventos if e.kind == "done"][-1]
    assert final.text == "" and final.timings.get("modo") == "ditado"


def test_ditando_nenhum_outro_comando_e_obedecido(tmp_path):
    """A regra central: ditando, "abre o Chrome" é TEXTO, não ordem.

    Sem isto, ditar um texto que menciona o Chrome abriria o navegador no meio
    da frase.
    """
    a = _assistente_ditando(tmp_path)
    list(a.ask("Jarvis, transcreva"))
    for frase in ("abre o Chrome", "modo aula", "liberar edição",
                  "o que tem na tela?", "lembre que eu gosto de café"):
        list(a.ask(frase))
    assert a.aula.ativa is False, "modo aula foi ligado no meio do ditado"
    # Polido ("Abre o Chrome."), mas é o texto que chega, não a ordem.
    assert "abre o chrome" in a.teclado.digitado.lower()
    assert "modo aula" in a.teclado.digitado.lower()


def test_so_a_ordem_de_parar_atravessa_o_ditado(tmp_path):
    a = _assistente_ditando(tmp_path)
    list(a.ask("Jarvis, transcreva"))
    list(a.ask("primeira frase"))
    list(a.ask("parar transcrição"))
    assert a.ditando is False
    assert "parar" not in a.teclado.digitado.lower()


def test_depois_de_parar_os_comandos_voltam_a_valer(tmp_path):
    a = _assistente_ditando(tmp_path)
    list(a.ask("Jarvis, transcreva"))
    list(a.ask("parar transcrição"))
    list(a.ask("modo aula"))
    assert a.aula.ativa is True


def test_o_comando_de_ligar_nao_e_digitado(tmp_path):
    a = _assistente_ditando(tmp_path)
    list(a.ask("Jarvis, transcreva"))
    assert a.teclado.digitado == ""


def test_janela_elevada_avisa_mas_o_ditado_continua(tmp_path):
    """Desligar por causa de uma janela obrigaria a religar por voz."""
    a = _assistente_ditando(tmp_path)
    list(a.ask("Jarvis, transcreva"))
    a.teclado.falhar = True
    eventos = list(a.ask("texto que não entra"))
    assert any(e.kind == "erro" for e in eventos)
    assert a.ditando is True


def test_sem_teclado_ele_diz_que_nao_da(tmp_path):
    """Fora do Windows não há SendInput; ele avisa em vez de fingir."""
    a = _assistente_ditando(tmp_path)
    a.teclado = None
    list(a.ask("Jarvis, transcreva"))
    assert a.ditando is False


# ------------------------------------------------ o teclado de verdade: travas
# O Teclado real, com o SendInput trocado por um gravador. O que se prova aqui
# é o que NUNCA chega ao SendInput, qualquer que seja a origem do texto.
@pytest.mark.skipif(sys.platform != "win32", reason="SendInput só existe no Windows")
def test_quebra_de_linha_nunca_vira_enter(monkeypatch):
    """Com KEYEVENTF_UNICODE, um CR no texto chega ao terminal como Enter."""
    from adapters.teclado import Teclado

    t = Teclado()
    colado = []
    monkeypatch.setattr(t, "_colar", lambda texto: colado.append(texto) or True)
    monkeypatch.setattr(t, "foco_e_terminal", lambda: False)
    t.digitar("dir\r\nshutdown /s\t\x1b")
    assert colado == ["dir  shutdown /s  "]


@pytest.mark.skipif(sys.platform != "win32", reason="SendInput só existe no Windows")
def test_nao_digita_em_terminal(monkeypatch):
    from adapters.teclado import Teclado

    t = Teclado()
    enviado = []
    monkeypatch.setattr(t, "_enviar", enviado.append)
    monkeypatch.setattr(t, "_colar", lambda texto: enviado.append(texto) or True)
    monkeypatch.setattr(t, "foco_e_terminal", lambda: True)
    with pytest.raises(RuntimeError, match="terminal"):
        t.digitar("del *.*")
    assert enviado == []


# ------------------------------------------ o ditado dentro do assistente
def test_parar_no_fim_da_fala_digita_o_resto_e_para(tmp_path):
    """"…tudo por hoje. Jarvis, parar transcrição." — o que vem antes é
    ditado e é digitado; o pedido de parar não."""
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "")
    a.teclado = TecladoFalso()
    a.ditando = True
    eventos = list(a.ask("e é tudo por hoje. Jarvis, parar transcrição."))
    assert a.ditando is False
    assert a.teclado.digitado.strip() == "E é tudo por hoje."   # polido; o "é" verbo fica
    assert any(e.kind == "ditado" and "desligado" in e.text for e in eventos)


# ------------------------------------------- colar em vez de teclar (01/10)
# Ao vivo no Bloco de notas do Windows 11: "abc def ghi olá teste" saiu
# "abc eeeeeeeeeeeeeeeee", e um ditado inteiro saiu "olá" + 108 espaços.
class _User32Falso:
    def __init__(self, marcas):
        self._marcas = iter(marcas)

    def GetClipboardSequenceNumber(self):
        return next(self._marcas)


def _teclado_com_area(monkeypatch, area_antes, marcas=(7, 7)):
    import adapters.teclado as tk

    escritas, atalhos = [], []
    monkeypatch.setattr(tk, "_ler_texto_da_area", lambda: area_antes)
    monkeypatch.setattr(tk, "_escrever_na_area",
                        lambda texto: escritas.append(texto) or True)
    monkeypatch.setattr(tk, "_user32", _User32Falso(marcas))
    monkeypatch.setattr(tk, "ESPERA_COLAR_S", 0)
    t = tk.Teclado.__new__(tk.Teclado)
    t.pausa_s, t.max_por_lote = 0.0, 200
    monkeypatch.setattr(t, "_ctrl_v", lambda: atalhos.append("ctrl+v"))
    monkeypatch.setattr(t, "foco_e_terminal", lambda: False)
    return t, escritas, atalhos


def test_cola_o_ditado_e_repoe_a_area_do_utilizador(monkeypatch):
    t, escritas, atalhos = _teclado_com_area(monkeypatch, "o que eu tinha copiado")
    assert t.digitar("Olá, ç e ã 😀 ") == len("Olá, ç e ã 😀 ")
    assert escritas == ["Olá, ç e ã 😀 ", "o que eu tinha copiado"]
    assert atalhos == ["ctrl+v"]


def test_area_vazia_fica_vazia(monkeypatch):
    t, escritas, _ = _teclado_com_area(monkeypatch, "")
    t.digitar("texto ")
    assert escritas == ["texto ", ""]


def test_se_outro_programa_mexeu_na_area_nao_se_repoe(monkeypatch):
    """Copiaram outra coisa entretanto: repor apagaria essa cópia nova."""
    t, escritas, _ = _teclado_com_area(monkeypatch, "antiga", marcas=(7, 8))
    t.digitar("texto ")
    assert escritas == ["texto "]


def test_area_com_imagem_nao_e_tocada_e_tecla_devagar(monkeypatch):
    """Uma imagem ou ficheiros copiados não se sabem repor: não se cola, e
    teclam-se os caracteres um a um, ao ritmo que o Bloco de notas aguenta."""
    import adapters.teclado as tk

    t, escritas, atalhos = _teclado_com_area(monkeypatch, None)
    enviados, pausas = [], []
    monkeypatch.setattr(t, "_enviar", enviados.append)
    monkeypatch.setattr(tk.time, "sleep", pausas.append)
    t.digitar("olá")
    assert escritas == [] and atalhos == []
    assert enviados == ["o", "l", "á"]
    assert pausas == [tk.PAUSA_LENTA_S] * 3


@pytest.mark.parametrize("fala,antes", [
    ("a segunda frase tem vírgula e ponto final parar de transcrever",
     "a segunda frase tem vírgula e ponto final"),
    ("é tudo Jarvis parar a transcrição", "é tudo"),
    ("e acabou desligar o ditado.", "e acabou"),
    ("parar transcrição", ""),
])
def test_parar_colado_ao_fim_sem_pontuacao(fala, antes):
    from core.tools import separar_parada_no_fim

    assert separar_parada_no_fim(fala) == antes


@pytest.mark.parametrize("fala", [
    "ele mandou parar de digitar",          # "digitar" sem pontuação é texto
    "não consigo parar de transcrever isto para o relatório",
    "o ditado popular diz que quem espera sempre alcança",
])
def test_frases_que_nao_param_o_ditado(fala):
    from core.tools import separar_parada_no_fim

    assert separar_parada_no_fim(fala) is None


def test_parar_sem_pontuacao_digita_o_resto_e_para(tmp_path):
    """Visto ao vivo: o ditado continuou ligado e digitou a pergunta seguinte."""
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "")
    a.teclado = TecladoFalso()
    a.ditando = True
    list(a.ask("a segunda frase acaba aqui parar de transcrever"))
    assert a.ditando is False
    assert a.teclado.digitado.strip() == "A segunda frase acaba aqui."


# --------------------------------- o que o Whisper faz do nome (01/10, medido)
@pytest.mark.parametrize("ouvido,comando", [
    ("E é tudo por hoje. Avis para a transcrição.", ("parar_ditado", None)),
    ("Avis, modo aula.", ("modo_aula", None)),
])
def test_nome_mal_ouvido_ainda_e_o_nome(ouvido, comando):
    from core.tools import detectar_modo_na_fala

    assert detectar_modo_na_fala(ouvido) == comando


@pytest.mark.parametrize("frase", [
    "A visita é importante.", "Avisa o João que eu chego tarde",
    "quem desenvolveu o jarvis?",
])
def test_palavras_parecidas_com_o_nome_ficam(frase):
    from core.generator import remover_vocativo

    assert remover_vocativo(frase) == frase.strip()


def test_o_whisper_recebe_a_dica_do_nome():
    """Sem a dica: 0 de 5 ordens com o nome certo; com ela, 5 de 5."""
    from core.config import AudioCfg

    assert "Jarvis" in AudioCfg().stt_dica


# ------------------------------------------- ditado pedido pela Siri (01/10)
def test_ditado_pela_siri_abre_janela_propria_e_confirma(tmp_path, monkeypatch):
    """Visto a 01/10: ligado pela Siri, o ditado escrevia no painel do JARVIS
    (a janela em foco no PC) e cada frase devolvia resposta VAZIA à Siri."""
    from core.assistant import Assistant
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "")
    a.teclado = TecladoFalso()
    focadas = []
    monkeypatch.setattr(Assistant, "_abrir_bloco_do_ditado",
                        lambda self: setattr(self, "_janela_ditado", 4242) or 4242)
    monkeypatch.setattr(Assistant, "_focar_janela_do_ditado",
                        lambda self: focadas.append(self._janela_ditado))
    a.modo_rapido = True
    final = [e for e in a.ask("Jarvis, modo ditado") if e.kind == "done"][-1]
    assert "Bloco de notas" in final.text and a.ditando
    final = [e for e in a.ask("como vai você e que dia volta?") if e.kind == "done"][-1]
    assert final.text.startswith("Escrevi:")
    assert a.teclado.digitado.strip() == "Como vai você e que dia volta?", \
        "o ditado escreve a fala (polida, mas sem tirar a cortesia)"
    assert focadas == [4242]
    list(a.ask("parar ditado"))
    assert not a.ditando and a._janela_ditado is None


def test_ditado_pelo_microfone_continua_silencioso(tmp_path):
    """No PC a resposta seria FALADA — e a voz dele entraria no texto."""
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "")
    a.teclado = TecladoFalso()
    a.ditando = True
    final = [e for e in a.ask("uma frase ditada") if e.kind == "done"][-1]
    assert final.text == ""
