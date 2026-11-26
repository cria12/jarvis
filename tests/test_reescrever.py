# -*- coding: utf-8 -*-
"""Reescrever a seleção: detetor, validação da saída do modelo, Ctrl+C/Ctrl+V.

Teclado, área de transferência, janela da frente e LLM são sempre dublês.
"""
import pytest

from adapters import uia as U
from core import reescrever as R
from core.seguranca import CAPACIDADES, Nivel, SecurityManager


# --------------------------------------------------------------- dublês
class TecladoFalso:
    def __init__(self, selecao="Olá, queria saber se pode enviar-me o relatório até sexta."):
        self.selecao = selecao
        self.colado = []
        self.copias = 0

    def copiar_selecao(self):
        self.copias += 1
        if isinstance(self.selecao, Exception):
            raise self.selecao
        return self.selecao

    def substituir_selecao(self, texto):
        self.colado.append(texto)
        return True


class Janelas:
    def __init__(self, *janelas):
        self.fila = list(janelas)

    def __call__(self):
        return self.fila.pop(0) if len(self.fila) > 1 else self.fila[0]


WORD = U.JanelaFrente(hwnd=7, titulo="Documento1 - Word", pid=1)


def reescritor(selecao="Olá, queria saber se pode enviar-me o relatório até sexta.",
               resposta="Pode enviar-me o relatório até sexta?", janelas=None,
               seguranca=None):
    tec = TecladoFalso(selecao)
    pedidos = []

    def gerar(msgs):
        pedidos.append(msgs)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta

    r = R.Reescritor(tec, gerar, seguranca=seguranca or SecurityManager(),
                     janela_da_frente=janelas or Janelas(WORD))
    return r, tec, pedidos


# --------------------------------------------------------------- detetor
@pytest.mark.parametrize("frase,chave", [
    ("torna isto mais curto", "curto"),
    ("Jarvis, torna isto mais curto, por favor", None),   # o vocativo sai antes, no assistente
    ("deixa isto mais formal", "formal"),
    ("mais formal", "formal"),
    ("deixa mais informal", "informal"),
    ("escreve isto de forma mais simples", "simples"),
    ("corrige os erros disto", "corrigir"),
    ("corrige o texto", "corrigir"),
    ("corrige a ortografia", "corrigir"),
    ("corrige os erros ortográficos", "corrigir"),
    ("traduz para inglês", "ingles"),
    ("traduz isto para português", "portugues"),
    ("põe em espanhol", "espanhol"),
    ("põe isto em tópicos", "topicos"),
    ("transforma o texto numa lista", "topicos"),
    ("reescreve isto", "melhorar"),
    ("resume isto", "curto"),
    ("encurta o texto", "curto"),
])
def test_detetor(frase, chave):
    if chave is None:
        assert R.detectar(frase) is None
    else:
        assert R.detectar(frase) == chave


@pytest.mark.parametrize("frase", [
    "corrige os erros",            # sozinho é do agente de código (o ficheiro no editor)
    "corrige o bug",
    "resume o dia",
    "traduz para inglês bom dia",  # texto dito: pergunta normal ao modelo
    "o que é mais curto?",
    "como se diz obrigado em inglês?",
    "",
])
def test_detetor_nao_rouba(frase):
    assert R.detectar(frase) is None


def test_corrige_os_erros_sozinho_continua_do_agente():
    from core.agente_codigo import detectar_correcao

    assert detectar_correcao("corrige os erros")
    assert not detectar_correcao("corrige os erros disto")


# --------------------------------------------------------------- validação
@pytest.mark.parametrize("bruto", [
    "Claro! Aqui está o texto reescrito:\n\nPode enviar-me o relatório?",
    "Aqui está:\nPode enviar-me o relatório?",
    "\"Pode enviar-me o relatório?\"",
    "```\nPode enviar-me o relatório?\n```",
    "Pode enviar-me o relatório?\n\nNota: mantive o tom.",
    "Sure! Here's the rewritten text:\nPode enviar-me o relatório?",
])
def test_limpa_o_que_o_modelo_poe_a_volta(bruto):
    assert R.limpar_saida(bruto) == "Pode enviar-me o relatório?"


def test_validacao_recusa_vazio_e_recusa_do_modelo():
    assert R.validar("um texto", "  ", "formal")[0] is False
    ok, motivo = R.validar("um texto qualquer", "Como modelo de linguagem, não posso.", "formal")
    assert not ok and "recusou" in motivo


def test_mais_curto_que_nao_encurta_e_recusado():
    ok, motivo = R.validar("abc def", "abc def ghi jkl", "curto")
    assert not ok and "mais curta" in motivo


def test_saida_desproporcionada_e_recusada():
    assert R.validar("curto", "x" * 2000, "formal")[0] is False


def test_saida_que_perde_o_texto_e_recusada():
    original = "Uma frase bastante longa que tem muita coisa para dizer ao leitor atento."
    assert R.validar(original, "Ok.", "formal")[0] is False


def test_preserva_o_espaco_a_volta_da_selecao():
    ok, texto = R.validar("  ola mundo\n", "Olá, mundo.", "corrigir")
    assert ok and texto == "  Olá, mundo.\n"


# --------------------------------------------------------------- execução
def test_reescreve_e_cola_por_cima():
    r, tec, pedidos = reescritor()
    assert r.tratar("torna isto mais formal") == "Pus o texto mais formal. Ctrl+Z desfaz."
    assert tec.colado == ["Pode enviar-me o relatório até sexta?"]
    sistema, usuario = pedidos[0]
    assert sistema["role"] == "system" and "APENAS" in sistema["content"]
    assert "mais formal" in usuario["content"] and "relatório até sexta" in usuario["content"]


def test_sem_selecao():
    r, tec, pedidos = reescritor(selecao="")
    assert r.tratar("torna isto mais curto") == "Seleciona primeiro o texto."
    assert pedidos == [] and tec.colado == []


def test_linha_copiada_sem_selecao_no_vscode_conta_como_sem_selecao():
    vscode = U.JanelaFrente(hwnd=3, titulo="notas.md - jarvis - Visual Studio Code")
    r, tec, pedidos = reescritor(selecao="uma linha inteira\n", janelas=Janelas(vscode))
    assert r.tratar("corrige o texto") == "Seleciona primeiro o texto."
    assert tec.colado == []


def test_area_com_imagem_nao_e_tocada():
    r, tec, _ = reescritor(selecao=None)
    assert "imagem ou ficheiros" in r.tratar("torna isto mais curto")
    assert tec.colado == []


def test_selecao_grande_demais():
    r, tec, pedidos = reescritor(selecao="x " * 4000)
    assert "Selecione um pedaço menor" in r.tratar("corrige o texto") and pedidos == []


def test_saida_invalida_nao_cola():
    r, tec, _ = reescritor(resposta="Claro!")
    resposta = r.tratar("deixa isto mais formal")
    assert "não mudei nada" in resposta and tec.colado == []


def test_modelo_em_baixo_nao_cola():
    r, tec, _ = reescritor(resposta=RuntimeError("ollama parado"))
    assert "não respondeu" in r.tratar("torna isto mais curto") and tec.colado == []


def test_corrigir_sem_erros_nao_cola():
    r, tec, _ = reescritor(selecao="Tudo certo aqui.", resposta="Tudo certo aqui.")
    assert r.tratar("corrige o texto") == "Não encontrei erros." and tec.colado == []


def test_mudou_de_janela_enquanto_o_modelo_pensava():
    outra = U.JanelaFrente(hwnd=99, titulo="Outra")
    r, tec, _ = reescritor(janelas=Janelas(WORD, outra))
    assert "não colei nada" in r.tratar("deixa isto mais formal") and tec.colado == []


def test_nao_reescreve_no_painel_do_jarvis():
    painel = U.JanelaFrente(hwnd=4, titulo="J.A.R.V.I.S - Google Chrome")
    r, tec, _ = reescritor(janelas=Janelas(painel))
    assert "painel do JARVIS" in r.tratar("torna isto mais curto") and tec.copias == 0


def test_terminal_recusado_pelo_teclado():
    r, tec, _ = reescritor(selecao=RuntimeError("não copio de janelas de terminal"))
    assert "terminal" in r.tratar("traduz para inglês") and tec.colado == []


def test_pela_siri_nao():
    r, tec, _ = reescritor()
    assert "ao pé do PC" in r.tratar("traduz para inglês", pelo_pc=False)
    assert tec.copias == 0


def test_capacidade_registada_e_portao_consultado():
    assert CAPACIDADES["reescrever_selecao"].nivel is Nivel.LEITURA

    class Negado:
        def permite(self, nome):
            assert nome == "reescrever_selecao"
            return False, "isso está bloqueado"

    r, tec, _ = reescritor(seguranca=Negado())
    assert r.tratar("torna isto mais curto") == "Isso está bloqueado." and tec.copias == 0


def test_sem_teclado():
    r = R.Reescritor(None, lambda m: "", janela_da_frente=Janelas(WORD))
    assert "Não consigo copiar" in r.tratar("torna isto mais curto")


# ------------------------------------------- Ctrl+C real, com a área em dublê
class AreaFalsa:
    """A área de transferência: texto + número de sequência."""

    def __init__(self, texto):
        self.texto, self.seq = texto, 1

    def ler(self):
        return self.texto

    def escrever(self, t):
        self.texto, self.seq = t, self.seq + 1
        return True

    def GetClipboardSequenceNumber(self):
        return self.seq


def _teclado_com_area(monkeypatch, area, copia):
    import adapters.teclado as tk

    monkeypatch.setattr(tk, "_ler_texto_da_area", area.ler)
    monkeypatch.setattr(tk, "_escrever_na_area", area.escrever)
    monkeypatch.setattr(tk, "_user32", area)
    monkeypatch.setattr(tk, "ESPERA_COPIAR_S", 0.05)
    monkeypatch.setattr(tk.Teclado, "foco_e_terminal", lambda self: False)
    monkeypatch.setattr(tk.Teclado, "_ctrl_c", lambda self: copia(area))
    return tk.Teclado()


def test_copiar_selecao_devolve_o_texto_e_repoe_a_area(monkeypatch):
    area = AreaFalsa("o que o dono tinha copiado")
    tec = _teclado_com_area(monkeypatch, area, lambda a: a.escrever("texto selecionado"))
    assert tec.copiar_selecao() == "texto selecionado"
    assert area.texto == "o que o dono tinha copiado"


def test_copiar_sem_selecao_devolve_vazio_e_repoe(monkeypatch):
    area = AreaFalsa("antes")
    tec = _teclado_com_area(monkeypatch, area, lambda a: None)   # o programa não copia nada
    assert tec.copiar_selecao() == ""
    assert area.texto == "antes"


def test_copiar_com_imagem_na_area_nem_lhe_toca(monkeypatch):
    area = AreaFalsa(None)
    chamadas = []
    tec = _teclado_com_area(monkeypatch, area, lambda a: chamadas.append(1))
    assert tec.copiar_selecao() is None and chamadas == []


def test_copiar_recusa_terminal(monkeypatch):
    import adapters.teclado as tk

    monkeypatch.setattr(tk.Teclado, "foco_e_terminal", lambda self: True)
    with pytest.raises(RuntimeError, match="terminal"):
        tk.Teclado().copiar_selecao()


def test_substituir_selecao_mantem_quebras_e_o_espaco_a_volta(monkeypatch):
    import adapters.teclado as tk

    colados = []
    monkeypatch.setattr(tk.Teclado, "foco_e_terminal", lambda self: False)
    monkeypatch.setattr(tk.Teclado, "_colar", lambda self, t: colados.append(t) or True)
    assert tk.Teclado().substituir_selecao("- um\n- dois\tfim\n")
    assert colados == ["- um\r\n- dois fim\r\n"]


def test_substituir_selecao_sem_poder_colar_nao_tecla(monkeypatch):
    import adapters.teclado as tk

    monkeypatch.setattr(tk.Teclado, "foco_e_terminal", lambda self: False)
    monkeypatch.setattr(tk.Teclado, "_colar", lambda self, t: False)
    assert tk.Teclado().substituir_selecao("texto") is False   # e _enviar não é chamado


def test_substituir_selecao_recusa_terminal(monkeypatch):
    import adapters.teclado as tk

    monkeypatch.setattr(tk.Teclado, "foco_e_terminal", lambda self: True)
    with pytest.raises(RuntimeError, match="terminal"):
        tk.Teclado().substituir_selecao("x")


# ------------------------------------------------------ no assistente e na VPS
def test_no_assistente_usa_o_modelo_e_cola(tmp_path):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "Pode enviar-me o relatório até sexta?")
    tec = TecladoFalso()
    a.reescritor = R.Reescritor(tec, lambda msgs: "".join(a.llm.stream(msgs)),
                                seguranca=a.seguranca, janela_da_frente=Janelas(WORD))
    final = [e for e in a.ask("Jarvis, deixa isto mais formal") if e.kind == "done"][-1]
    assert final.text == "Pus o texto mais formal. Ctrl+Z desfaz."
    assert final.timings["modo"] == "ecra"
    assert tec.colado == ["Pode enviar-me o relatório até sexta?"]


def test_vps_recusa_por_ser_do_pc():
    from core.tools import pedido_do_pc

    assert pedido_do_pc("torna isto mais curto") == "reescrever o texto selecionado no PC"
    assert pedido_do_pc("traduz para inglês") == "reescrever o texto selecionado no PC"


def test_so_o_preambulo_e_recusado_mesmo_num_texto_curto():
    ok, motivo = R.validar("oi", "Claro! Aqui está:", "formal")
    assert not ok and "não devolveu" in motivo
