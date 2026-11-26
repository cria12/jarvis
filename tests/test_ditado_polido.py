# -*- coding: utf-8 -*-
"""Ditado polido: a fala do Whisper como texto escrito.

Metade destes casos são os que NÃO podem mudar. Uma muleta que fica é feia;
um "é" verbo que some, um "tópico" de conversa que vira lista ou um placar
("dois pontos") que vira pontuação estragam o texto de quem dita.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from core.ditado_polido import (CASUAL, CODIGO, FORMAL, PADRAO, escrever,
                                estilo_da_janela, intocaveis_de, limpar,
                                polir, polir_conforme, revisar_com_modelo)


# ------------------------------------------------------------------ muletas
@pytest.mark.parametrize("fala,esperado", [
    ("hum, eu acho que sim", "Eu acho que sim."),
    ("Hmm, vamos lá.", "Vamos lá."),
    ("Eu queria, hã, falar contigo", "Eu queria, falar contigo."),
    ("comprei pão, hum, leite e ovos", "Comprei pão, leite e ovos."),
    ("É... eu queria saber se vens amanhã", "Eu queria saber se vens amanhã."),
    ("Eu queria, é... falar contigo", "Eu queria falar contigo."),
    ("éé, não sei bem", "Não sei bem."),
    ("Tipo assim, eu fui lá e voltei.", "Eu fui lá e voltei."),
    ("Tipo, eu nem sabia.", "Eu nem sabia."),
    ("Vamos amanhã, né", "Vamos amanhã."),
    ("Vamos amanhã, né.", "Vamos amanhã."),
    ("Eu fui lá, né, e ele não estava", "Eu fui lá, e ele não estava."),
    ("Hum.", ""),
])
def test_tira_as_muletas(fala, esperado):
    assert polir(fala) == esperado


@pytest.mark.parametrize("fala,esperado", [
    # O "é" VERBO fica — inclusive com hesitação depois dele.
    ("Isso é... complicado.", "Isso é... complicado."),
    ("É... complicado.", "É... complicado."),
    ("e é tudo por hoje.", "E é tudo por hoje."),
    ("É, vamos lá.", "É, vamos lá."),
    ("O problema é que não chega", "O problema é que não chega."),
    # "um" é artigo; "ah" e "eh" são palavras.
    ("Comprei um livro.", "Comprei um livro."),
    ("Ah, entendi.", "Ah, entendi."),
    ("Eh pá, que frio!", "Eh pá, que frio!"),
    # "né?" é pergunta de verdade.
    ("Ele vem amanhã, né?", "Ele vem amanhã, né?"),
    # "tipo" no meio, ou sem vírgula, é palavra.
    ("Era tipo assim enorme.", "Era tipo assim enorme."),
    ("Tipo de dados inteiro.", "Tipo de dados inteiro."),
    ("Que tipo de música gostas?", "Que tipo de música gostas?"),
])
def test_palavras_reais_ficam(fala, esperado):
    assert polir(fala) == esperado


# ----------------------------------------------------------------- comandos
@pytest.mark.parametrize("fala,esperado", [
    ("Olá vírgula tudo bem ponto de interrogação", "Olá, tudo bem?"),
    ("Olá, vírgula, tudo bem, ponto de interrogação.", "Olá, tudo bem?"),
    ("Chego amanhã ponto final Beijos", "Chego amanhã. Beijos."),
    ("Que bom ponto de exclamação", "Que bom!"),
    ("Precisamos de três coisas dois pontos tempo, dinheiro e paciência",
     "Precisamos de três coisas: tempo, dinheiro e paciência."),
    ("primeiro isto ponto e vírgula depois aquilo", "Primeiro isto; depois aquilo."),
    ("Não sei reticências", "Não sei..."),
    ("chego amanhã ponto", "Chego amanhã."),
    ("o valor é 3 vírgula 5", "O valor é 3,5."),
])
def test_pontuacao_dita(fala, esperado):
    assert polir(fala) == esperado


@pytest.mark.parametrize("fala,esperado", [
    ("Olá. Nova linha. Tudo bem?", "Olá.\nTudo bem?"),
    ("Comprar pão, nova linha, comprar leite", "Comprar pão\nComprar leite."),
    ("Primeiro assunto novo parágrafo segundo assunto",
     "Primeiro assunto.\n\nSegundo assunto."),
    ("Lista de compras tópico pão tópico leite tópico ovos.",
     "Lista de compras:\n• Pão\n• Leite\n• Ovos"),
    ("Tópico pão. Tópico leite.", "• Pão\n• Leite"),
    ("Ponto de lista primeira tarefa ponto de lista segunda tarefa",
     "• Primeira tarefa\n• Segunda tarefa"),
    ("Ele disse abre aspas olá fecha aspas e saiu", 'Ele disse "olá" e saiu.'),
    ("Abre aspas bom dia fecha aspas, disse ela", '"Bom dia", disse ela.'),
    ("A reunião abre parênteses online fecha parênteses é às 5",
     "A reunião (online) é às 5."),
])
def test_linhas_listas_e_aspas(fala, esperado):
    assert polir(fala) == esperado


@pytest.mark.parametrize("fala,esperado", [
    # A palavra, não o comando.
    ("Falta uma vírgula nesta frase", "Falta uma vírgula nesta frase."),
    ("Esse tópico é importante", "Esse tópico é importante."),
    ("Falamos do tópico ontem", "Falamos do tópico ontem."),
    ("O próximo tópico de hoje é saúde", "O próximo tópico de hoje é saúde."),
    ("Ganhámos por dois pontos", "Ganhámos por dois pontos."),
    ("O Benfica está a dois pontos do Porto", "O Benfica está a dois pontos do Porto."),
    ("Ele ganhou dois pontos no jogo", "Ele ganhou dois pontos no jogo."),
    ("Pôs um ponto final na conversa", "Pôs um ponto final na conversa."),
    ("Não vais e ponto final", "Não vais e ponto final."),
    ("Às 5 em ponto", "Às 5 em ponto."),
    ("Do meu ponto de vista está bem", "Do meu ponto de vista está bem."),
    ("Lançaram uma nova linha de produtos", "Lançaram uma nova linha de produtos."),
    ("Escreve um novo parágrafo sobre isso", "Escreve um novo parágrafo sobre isso."),
    ("Apaga isso do grupo, por favor", "Apaga isso do grupo, por favor."),
])
def test_comandos_que_sao_palavras_ficam(fala, esperado):
    assert polir(fala) == esperado


@pytest.mark.parametrize("fala,esperado", [
    ("Primeira frase. Segunda frase, apaga isso.", "Primeira frase."),
    ("Primeira frase. Segunda frase. Apaga a última frase.", "Primeira frase."),
    ("Primeira frase. Segunda frase errada risca isso", "Primeira frase."),
    ("Tópico pão tópico leite apaga isso", "• Pão"),
    ("Isto não interessa, apaga isso.", ""),
])
def test_apagar_dentro_da_mesma_fala(fala, esperado):
    assert polir(fala) == esperado


# ---------------------------------------------------------------- correções
@pytest.mark.parametrize("fala,esperado", [
    ("Vamos às 5, na verdade, às 6", "Vamos às 6."),
    ("Vamos às 5 na verdade às 6", "Vamos às 6."),
    ("Marca para as 5, na verdade, 6", "Marca para as 6."),
    ("Encontro na terça, quer dizer, na quarta", "Encontro na quarta."),
    ("Encontro na terça-feira, aliás, quinta-feira", "Encontro na quinta-feira."),
    ("Compra dois quilos, aliás, três quilos", "Compra três quilos."),
    ("Compra maçãs, ou melhor, peras", "Compra peras."),
    ("Ele chega amanhã, melhor dizendo, depois de amanhã",
     "Ele chega depois de amanhã."),
    ("Fala com o Pedro, não, espera, com o João", "Fala com o João."),
    ("O carro é azul, não, quero dizer, verde", "O carro é verde."),
    ("O carro é azul, na verdade é verde", "O carro é verde."),
    ("Liga para o Pedro, quero dizer, para o João", "Liga para o João."),
    ("às 5, ou melhor, às 5 e meia", "Às 5 e meia."),
])
def test_correcoes_faladas(fala, esperado):
    assert polir(fala) == esperado


@pytest.mark.parametrize("fala", [
    "Na verdade, eu não sei.",
    "Eu, na verdade, não gosto disso.",
    "Ele disse que vinha, mas na verdade não veio.",
    "Isso quer dizer que sim.",
    "O que quer dizer isto?",
    "Eu quero dizer-te uma coisa.",
    "Aliás, ontem vi o João.",
    "Ontem vi o João, aliás, o João mandou beijos.",
    "Ele não espera ninguém.",
    "Eu não quero dizer nada.",
    "Às 5, aliás, às 5 e meia.",
])
def test_jeitos_de_falar_nao_sao_correcoes(fala):
    assert polir(fala) == fala


# ------------------------------------------------------------- acabamento
@pytest.mark.parametrize("fala,esperado", [
    ("a reunião é amanhã", "A reunião é amanhã."),
    ("Já está.", "Já está."),
    ("vens? ok. até já", "Vens? Ok. Até já."),
    ("o iPhone novo", "O iPhone novo."),
    ("são 6:00 e a casa custa 1.000 euros", "São 6:00 e a casa custa 1.000 euros."),
    ("o site é jarvis.pt", "O site é jarvis.pt."),
    ("  muitos    espaços  ", "Muitos espaços."),
    ("", ""),
    ("   ", ""),
])
def test_maiusculas_ponto_e_espacos(fala, esperado):
    assert polir(fala) == esperado


def test_sem_pontuar_nao_poe_ponto():
    assert polir("a reunião é amanhã", pontuar=False) == "A reunião é amanhã"


# ------------------------------------------------- dicionário e snippets
DIC = {"jarvis": "JARVIS", "da vi": "Tiago", "kubernetes": "Kubernetes"}
SNIP = {"o meu email": "tiago@exemplo.pt", "assinatura": "Abraço,\nTiago"}


@pytest.mark.parametrize("fala,esperado", [
    ("jarvis abre o chrome", "JARVIS abre o chrome."),
    ("o Jarvis já respondeu", "O JARVIS já respondeu."),
    ("falei com o da vi ontem", "Falei com o Tiago ontem."),
    ("instala o kubernetes", "Instala o Kubernetes."),
])
def test_dicionario_pessoal(fala, esperado):
    assert polir(fala, dicionario=DIC) == esperado


@pytest.mark.parametrize("fala,esperado", [
    ("insere o meu email", "tiago@exemplo.pt"),
    ("Escreve meu email.", "tiago@exemplo.pt"),
    ("O meu email.", "tiago@exemplo.pt"),                       # dito sozinho
    ("manda para insere o meu email por favor",
     "Manda para tiago@exemplo.pt por favor."),
    ("insere a assinatura", "Abraço,\nTiago"),
    # Sem "insere" e no meio da frase é conversa, não snippet.
    ("o meu email mudou", "O meu email mudou."),
])
def test_snippets(fala, esperado):
    assert polir(fala, snippets=SNIP) == esperado


# ------------------------------------------------------------------ estilos
@pytest.mark.parametrize("titulo,processo,estilo", [
    ("WhatsApp", "WhatsApp.exe", CASUAL),
    ("(3) Discord | #geral", "Discord.exe", CASUAL),
    ("Telegram", "Telegram.exe", CASUAL),
    ("Caixa de entrada - tiago@gmail.com - Gmail - Google Chrome", "chrome.exe", FORMAL),
    ("Documento1 - Word", "WINWORD.EXE", FORMAL),
    ("Correio - Outlook", "olk.exe", FORMAL),
    ("app.py - jarvis - Visual Studio Code", "Code.exe", CODIGO),
    ("main.py - Cursor", "Cursor.exe", CODIGO),
    ("Sem título - Bloco de notas", "Notepad.exe", PADRAO),
    # Palavras curtas só valem pelo processo: um site com "code" no título
    # ou um "Word count" no Chrome continuam no estilo normal.
    ("QR code generator - Google Chrome", "chrome.exe", PADRAO),
    ("Word count tool - Google Chrome", "chrome.exe", PADRAO),
    ("", "", PADRAO),
])
def test_estilo_pela_janela(titulo, processo, estilo):
    assert estilo_da_janela(titulo, processo) == estilo


def test_estilos_do_config_substituem_os_de_fabrica():
    estilos = {"casual": ["slack"]}
    assert estilo_da_janela("Slack | geral", "slack.exe", estilos) == CASUAL
    assert estilo_da_janela("WhatsApp", "WhatsApp.exe", estilos) == PADRAO


def test_casual_tira_o_ponto_das_mensagens_curtas():
    assert polir("chego às 6", estilo=CASUAL) == "Chego às 6"
    assert polir("tá bom. chego às 6", estilo=CASUAL) == "Tá bom. Chego às 6"
    assert polir("vens jantar?", estilo=CASUAL) == "Vens jantar?"
    # Texto com linhas não é "mensagem curta": fica pontuado.
    assert polir("olá nova linha chego às 6", estilo=CASUAL) == "Olá\nChego às 6."


def test_formal_pontua_tudo():
    assert polir("bom dia vírgula segue o relatório", estilo=FORMAL) == \
        "Bom dia, segue o relatório."


def test_codigo_sem_maiuscula_nem_ponto():
    assert polir("return valor mais um", estilo=CODIGO) == "return valor mais um"
    assert polir("hum, print olá", estilo=CODIGO) == "print olá"


# -------------------------------------------------------------------- níveis
def _cfg(**kw):
    base = dict(nivel="limpo", dicionario={}, snippets={}, estilos=None,
                prazo_modelo_s=4.0)
    base.update(kw)
    return SimpleNamespace(**base)


def test_nivel_exato_e_o_que_o_whisper_deu():
    fala = "  hum, vamos às 5, na verdade, às 6 vírgula "
    assert polir_conforme(fala, _cfg(nivel="exato")) == fala.strip()


def test_nivel_limpo_aplica_as_regras_e_nao_chama_o_modelo():
    chamadas = []
    r = polir_conforme("hum vamos às 5, na verdade, às 6", _cfg(),
                       gerar=lambda m: chamadas.append(m) or "X")
    assert r == "Vamos às 6." and chamadas == []


def test_nivel_polido_aceita_o_modelo_que_so_pontua():
    r = polir_conforme("eu acho que voce vem amanha", _cfg(nivel="polido"),
                       gerar=lambda m: "Eu acho que você vem amanhã.")
    assert r == "Eu acho que você vem amanhã."


@pytest.mark.parametrize("saida_do_modelo", [
    "Eu acho que você chega amanhã.",            # trocou uma palavra
    "Claro! Eu acho que você vem amanhã.",       # respondeu
    "Eu acho que você vem amanhã.\nObrigado.",   # acrescentou linhas
])
def test_nivel_polido_recua_para_o_limpo(saida_do_modelo):
    r = polir_conforme("eu acho que voce vem amanha", _cfg(nivel="polido"),
                       gerar=lambda m: saida_do_modelo)
    assert r == "Eu acho que voce vem amanha."


def test_modelo_que_falha_fica_o_limpo():
    def rebenta(_m):
        raise RuntimeError("ollama em baixo")
    r = polir_conforme("eu acho que voce vem amanha", _cfg(nivel="polido"), gerar=rebenta)
    assert r == "Eu acho que voce vem amanha."


def test_modelo_que_demora_fica_o_limpo():
    def lento(_m):
        time.sleep(1.0)
        return "Eu acho que você vem amanhã."
    t0 = time.monotonic()
    r = polir_conforme("eu acho que voce vem amanha",
                       _cfg(nivel="polido", prazo_modelo_s=0.2), gerar=lento)
    assert r == "Eu acho que voce vem amanha."
    assert time.monotonic() - t0 < 0.9, "o ditado não pode esperar pelo modelo"


@pytest.mark.parametrize("limpo,saida_do_modelo", [
    ("Manda para ana@exemplo.pt amanha.", "Manda para ana@exemplo. pt amanhã."),
    ("Chego as 6:30 em casa.", "Chego às 6h30 em casa."),
    ("O ficheiro esta em C:\\Users\\tiago\\notas.txt agora.",
     "O ficheiro está em C:\\Users\\Tiago\\notas.txt agora."),
    ("Ve o site www.jarvis.pt hoje.", "Vê o site www.Jarvis.pt hoje."),
])
def test_modelo_nao_mexe_em_email_numero_caminho_nem_url(limpo, saida_do_modelo):
    assert revisar_com_modelo(limpo, lambda m: saida_do_modelo) == limpo


def test_intocaveis():
    assert intocaveis_de("ana@x.pt às 6:30 em C:\\a\\b.txt e www.x.pt") == \
        ["ana@x.pt", "6:30", "C:\\a\\b.txt", "www.x.pt"]


def test_polido_sem_modelo_e_o_limpo():
    assert polir_conforme("hum, olá", _cfg(nivel="polido"), gerar=None) == "Olá."


def test_modelo_nao_estraga_os_topicos():
    r = revisar_com_modelo("Compras:\n• Pao com manteiga\n• Leite",
                           lambda m: "Pão com manteiga.")
    assert r == "Compras:\n• Pão com manteiga\n• Leite"


def test_vocabulario_em_data(tmp_path):
    (tmp_path / "ditado.yaml").write_text(
        "dicionario:\n  da vi: Tiago\nsnippets:\n  minha morada: Rua das Flores, 1\n",
        encoding="utf-8")
    cfg = _cfg(dicionario={"jarvis": "JARVIS"})
    assert polir_conforme("o jarvis e o da vi", cfg, pasta_dados=tmp_path) == \
        "O JARVIS e o Tiago."
    assert polir_conforme("insere a minha morada", cfg, pasta_dados=tmp_path) == \
        "Rua das Flores, 1"


def test_estilo_vem_da_janela_no_polir_conforme():
    assert polir_conforme("chego às 6", _cfg(), titulo="WhatsApp",
                          processo="WhatsApp.exe") == "Chego às 6"


# ----------------------------------------------------------------- escrever
class _Teclado:
    def __init__(self):
        self.chamadas = []

    def digitar(self, texto, quebras=False):
        self.chamadas.append((texto, quebras))
        return len(texto)


def test_escrever_junta_com_espaco_e_so_pede_quebras_quando_as_ha():
    t = _Teclado()
    escrever(t, "Olá.")
    escrever(t, "Lista:\n• Pão")
    escrever(t, "Fim.\n")
    escrever(t, "")
    assert t.chamadas == [("Olá. ", False), ("Lista:\n• Pão ", True), ("Fim.\n", True)]


def test_teclado_real_cola_quebras_so_quando_pedidas(monkeypatch):
    import sys
    if sys.platform != "win32":
        pytest.skip("Teclado só existe no Windows")
    from adapters.teclado import Teclado

    t = Teclado()
    colado = []
    monkeypatch.setattr(t, "_colar", lambda texto: colado.append(texto) or True)
    monkeypatch.setattr(t, "foco_e_terminal", lambda: False)
    t.digitar("a\nb\tc", quebras=True)
    t.digitar("a\nb")
    assert colado == ["a\r\nb c", "a b"]


def test_plano_b_tecla_a_tecla_nunca_manda_quebra(monkeypatch):
    import sys
    if sys.platform != "win32":
        pytest.skip("Teclado só existe no Windows")
    from adapters.teclado import Teclado

    t = Teclado()
    enviados = []
    monkeypatch.setattr(t, "_colar", lambda texto: False)
    monkeypatch.setattr(t, "foco_e_terminal", lambda: False)
    monkeypatch.setattr(t, "_enviar", lambda c: enviados.append(c))
    t.pausa_s = 0.0001
    t.digitar("a\nb", quebras=True)
    assert "".join(enviados) == "a b"


# ------------------------------------------------------ emails e endereços
@pytest.mark.parametrize("fala,esperado", [
    ("o meu email é tiago arroba gmail ponto com", "O meu email é tiago@gmail.com"),
    ("Tiago arroba gmail ponto com.", "tiago@gmail.com"),
    ("Tiago, arroba, gmail, ponto com", "tiago@gmail.com"),
    ("tiago ponto silva arroba exemplo ponto com ponto br",
     "tiago.silva@exemplo.com.br"),
    # "ponto final" dito é da pessoa: esse fica.
    ("manda para tiago arroba gmail ponto com ponto final", "Manda para tiago@gmail.com."),
    # Um site no fim da frase leva ponto, como um "jarvis.pt" já escrito.
    ("visita www ponto jarvis ponto pt", "Visita www.jarvis.pt."),
    ("o site é jarvis ponto pt barra contato", "O site é jarvis.pt/contato."),
    ("https dois pontos barra barra www ponto jarvis ponto pt barra ajuda",
     "https://www.jarvis.pt/ajuda."),
    ("entra no google ponto com e procura", "Entra no google.com e procura."),
    ("jarvis ponto pt", "jarvis.pt."),
    ("o meu site é meu traço site ponto pt", "O meu site é meu-site.pt."),
])
def test_emails_e_enderecos_ditos(fala, esperado):
    assert limpar(fala) == esperado


@pytest.mark.parametrize("fala", [
    "o ponto é que ninguém veio",
    "isso ponto com certeza vai dar",
    "o ponto com o João foi bom",
    "uma barra de chocolate e um ponto de vista",
    "comprei uma arroba de carne",
    "chego às 5 em ponto",
    "3 ponto 5 por cento",
    "a barra de ferramentas sumiu",
    "ele marcou ponto com a cabeça",
])
def test_ponto_barra_e_arroba_de_conversa_nao_viram_endereco(fala):
    saida = limpar(fala)
    assert "@" not in saida and "/" not in saida and ".com" not in saida
    assert saida.rstrip(".").lower() == fala.lower()


def test_email_dito_nunca_e_mexido_pelo_modelo():
    """O endereço junto também é intocável para o modelo do "polido"."""
    saida = polir("o meu email é tiago arroba gmail ponto com",
                  gerar=lambda m: "O meu e-mail é tiago@gmail. com")
    assert saida == "O meu email é tiago@gmail.com"


# ------------------------------------------------------- listas numeradas
@pytest.mark.parametrize("fala,esperado", [
    ("número um comprar pão número dois ligar ao João número três pagar a luz",
     "1. Comprar pão\n2. Ligar ao João\n3. Pagar a luz"),
    ("Número 1, comprar pão. Número 2, ligar ao João.",
     "1. Comprar pão\n2. Ligar ao João"),
    ("Primeiro, compra o pão. Segundo, liga ao João. Terceiro, paga a luz.",
     "1. Compra o pão\n2. Liga ao João\n3. Paga a luz"),
    ("Para hoje tenho três coisas, primeiro, compra o pão, segundo, liga ao João",
     "Para hoje tenho três coisas:\n1. Compra o pão\n2. Liga ao João"),
    ("compras lista numerada leite, pão e ovos", "Compras:\n1. Leite\n2. Pão\n3. Ovos"),
    ("lista numerada tópico leite tópico pão", "1. Leite\n2. Pão"),
    ("lista numerada. Comprar pão. Ligar ao João.", "1. Comprar pão\n2. Ligar ao João"),
    ("lista numerada primeiro, lavar a loiça, segundo, varrer",
     "1. Lavar a loiça\n2. Varrer"),
])
def test_listas_numeradas_ditas(fala, esperado):
    assert limpar(fala) == esperado


@pytest.mark.parametrize("fala", [
    "Eu cheguei primeiro, segundo o João",
    "Primeiro eu fui ao mercado, segundo ele estava fechado",
    "o número um do ranking é o Benfica",
    "liga para o número dois",
    "a primeira vez que fui, a segunda vez que voltei",
    "faz uma lista numerada de coisas",
    "o primeiro dia e o segundo dia",
    "Primeiro, vamos ao cinema.",
    "Primeiro de maio, segundo dizem, é feriado",
    "chego na segunda, e na terça volto",
])
def test_enumeracao_que_nao_e_lista_fica(fala):
    saida = limpar(fala)
    assert "\n" not in saida
    assert saida.rstrip(".").lower() == fala.rstrip(".").lower()


def test_item_numerado_passa_pelo_modelo_sem_perder_o_numero():
    saida = polir("número um comprar o pao número dois ligar ao joao",
                  gerar=lambda m: m[-1]["content"].replace("pao", "pão").replace("joao", "João"))
    assert saida == "1. Comprar o pão\n2. Ligar ao João"


# ------------------------------------------- estrutura no nível "polido"
RECEITA_DITA = ("bolo de cenoura ingredientes 3 cenouras, 4 ovos, 2 chávenas de "
                "açúcar e 1 chávena de óleo modo de preparo bata as cenouras com os "
                "ovos e o óleo, junte o açúcar e leve ao forno durante 40 minutos")
RECEITA_ARRUMADA = (
    "Bolo de cenoura\n"
    "Ingredientes:\n• 3 cenouras\n• 4 ovos\n• 2 chávenas de açúcar\n• 1 chávena de óleo\n"
    "Modo de preparo:\n1. Bata as cenouras com os ovos e o óleo.\n"
    "2. Junte o açúcar e leve ao forno durante 40 minutos.")


@pytest.mark.parametrize("texto,tipo", [
    (RECEITA_DITA, "receita"),
    ("checklist da viagem: passaporte, carregador do telemóvel, bilhetes do "
     "comboio, as chaves de casa e o casaco", "checklist"),
    ("para instalar o programa o passo a passo é abrir o site, descarregar o "
     "instalador, correr o ficheiro e reiniciar o computador", "procedimento"),
    ("primeiro abres a caixa, depois tiras o router, em seguida ligas o cabo "
     "e por fim carregas no botão de ligar", "procedimento"),
    ("ontem fiz um bolo com a minha mãe e ficou muito bom, amanhã vou fazer "
     "outro para levar para a escola", None),
    ("queria saber se podes trazer os ingredientes amanhã quando vieres cá "
     "a casa jantar connosco", None),
    ("curto demais: primeiro, depois, por fim", None),
])
def test_tipo_de_estrutura(texto, tipo):
    from core.ditado_polido import tipo_de_estrutura

    assert tipo_de_estrutura(texto) == tipo


def test_receita_ditada_sai_arrumada_pelo_modelo():
    pedidos = []

    def gerar(msgs):
        pedidos.append(msgs)
        return RECEITA_ARRUMADA

    saida = polir(RECEITA_DITA, gerar=gerar)
    assert saida.splitlines()[:3] == ["Bolo de cenoura", "Ingredientes:", "• 3 cenouras"]
    assert "1. Bata as cenouras com os ovos e o óleo" in saida
    assert "RECEITA" in pedidos[0][0]["content"]


@pytest.mark.parametrize("saida_do_modelo", [
    # trocou uma palavra
    RECEITA_ARRUMADA.replace("Bata", "Misture"),
    # mexeu num número
    RECEITA_ARRUMADA.replace("40 minutos", "45 minutos"),
    # inventou um título que ninguém ditou
    "Receita fácil\n" + RECEITA_ARRUMADA,
    # tirou um ingrediente
    RECEITA_ARRUMADA.replace("• 4 ovos\n", ""),
    # não arrumou nada
    "Bolo de cenoura, ingredientes: 3 cenouras.",
])
def test_estrutura_que_muda_o_texto_recua(saida_do_modelo):
    from core.ditado_polido import limpar as so_limpo

    chamadas = []

    def gerar(msgs):
        chamadas.append(msgs)
        # 1.º pedido: a estrutura; os seguintes: a revisão linha a linha,
        # que aqui devolve a linha tal e qual.
        return saida_do_modelo if len(chamadas) == 1 else msgs[-1]["content"]

    saida = polir(RECEITA_DITA, gerar=gerar)
    assert "\n" not in saida
    assert saida == so_limpo(RECEITA_DITA)


def test_estrutura_que_demora_recua_para_o_limpo():
    from core.ditado_polido import limpar as so_limpo

    def lento(msgs):
        time.sleep(0.5)
        return RECEITA_ARRUMADA

    t0 = time.monotonic()
    saida = polir(RECEITA_DITA, gerar=lento, prazo_s=0.2)
    assert time.monotonic() - t0 < 0.45
    assert saida == so_limpo(RECEITA_DITA)


def test_estrutura_nao_mexe_no_email_ditado():
    fala = ("checklist para amanhã: mandar o relatório para tiago arroba gmail ponto "
            "com, ligar ao contabilista, pagar a renda e comprar pão")
    arrumado = ("Checklist para amanhã:\n☐ mandar o relatório para tiago@gmail. com\n"
                "☐ ligar ao contabilista\n☐ pagar a renda\n☐ comprar pão")
    saida = polir(fala, gerar=lambda m: arrumado if "CHECKLIST" in m[0]["content"]
                  else m[-1]["content"])
    assert "tiago@gmail.com" in saida and "\n" not in saida


def test_checklist_bem_comportada_fica_com_caixas():
    fala = ("checklist para amanhã: mandar o relatório para tiago arroba gmail ponto "
            "com, ligar ao contabilista, pagar a renda e comprar pão")
    arrumado = ("Checklist para amanhã:\n- [ ] Mandar o relatório para tiago@gmail.com\n"
                "- [ ] Ligar ao contabilista\n- [ ] Pagar a renda\n- [ ] Comprar pão.")
    saida = polir(fala, gerar=lambda m: arrumado)
    assert saida.splitlines() == ["Checklist para amanhã:",
                                  "☐ Mandar o relatório para tiago@gmail.com",
                                  "☐ Ligar ao contabilista", "☐ Pagar a renda",
                                  "☐ Comprar pão"]


def test_estrutura_so_no_polido():
    """No "limpo" não há modelo: a receita fica num parágrafo."""
    assert "\n" not in polir_conforme(RECEITA_DITA, _cfg(nivel="limpo"),
                                      gerar=lambda m: RECEITA_ARRUMADA)
