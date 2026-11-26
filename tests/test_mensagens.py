# -*- coding: utf-8 -*-
"""Mensagens por voz. Nada aqui envia de verdade: o envio é um dublê que
anota, e o modelo é um dublê que devolve o que o teste manda."""
from __future__ import annotations

import pytest

from core.mensagens import (Contatos, Mensageiro, acabamento, correcao_aceitavel,
                            corrigir, detectar, normalizar_numero, numero_falado)


class Envio:
    def __init__(self, ok=True, detalhe=""):
        self.feitos = []
        self.ok, self.detalhe = ok, detalhe

    def __call__(self, numero, texto):
        self.feitos.append((numero, texto))
        return self.ok, self.detalhe


@pytest.fixture
def mensageiro(tmp_path):
    envio = Envio()
    m = Mensageiro(tmp_path, enviar=envio, codigo_pais="351",
                   gerar=lambda msgs: "Como vai você? E que dia você volta para a escola?")
    m.contatos.adicionar("Tiago", "351912345678")
    m.envio = envio
    return m


# ------------------------------------------------------------- detecção
@pytest.mark.parametrize("fala,destino,texto", [
    ("mensagem para Tiago.", "Tiago", None),
    ("manda uma mensagem pro Tiago", "Tiago", None),
    ("envia mensagem para a Maria: chego às oito", "Maria", "chego às oito"),
    ("mensagem no whatsapp para o Tiago dizendo que chego tarde", "Tiago", "chego tarde"),
    ("manda um zap pro Tiago", "Tiago", None),
    ("mensagem para 912 345 678", "912 345 678", None),
])
def test_pedidos_de_mensagem(fala, destino, texto):
    assert detectar(fala) == ("iniciar", destino, texto)


@pytest.mark.parametrize("fala", ["abre o chrome", "que mensagem bonita",
                                  "lembre que o Tiago gosta de futebol"])
def test_frases_que_nao_sao_pedido(fala):
    assert detectar(fala) is None


def test_guardar_contacto_por_voz():
    assert detectar("guarda o contacto Tiago, 912 345 678") == ("guardar", "Tiago", "912345678")


def test_numero_ditado_por_extenso():
    assert numero_falado("nove um dois três quatro cinco seis sete oito") == "912345678"
    assert numero_falado("o Tiago") == ""


@pytest.mark.parametrize("dito,esperado", [
    ("912 345 678", "351912345678"), ("+55 11 91234-5678", "5511912345678"),
    ("00351912345678", "351912345678"), ("351912345678", "351912345678"),
])
def test_numero_internacional(dito, esperado):
    assert normalizar_numero(dito, "351") == esperado


# ------------------------------------------------------------- correção
def test_modelo_que_responde_em_vez_de_corrigir_e_descartado():
    """O perigo de um "corretor" LLM: responder à mensagem. Fica o ditado."""
    r = corrigir("como vai você", lambda m: "Estou bem, obrigado! E você, como vai?")
    assert r == "Como vai você?"


def test_modelo_que_acrescenta_ideias_e_descartado():
    r = corrigir("chego às oito",
                 lambda m: "Chego às oito, mas antes passo no mercado para comprar pão e leite.")
    assert r == "Chego às oito."


def test_correcao_boa_e_aceite():
    original = "oi mae chego as oito hoje nao esquece de comprar pao"
    bom = "Oi, mãe, chego às oito hoje. Não esquece de comprar pão."
    assert correcao_aceitavel(original, bom)
    assert corrigir(original, lambda m: bom) == bom


def test_sem_modelo_fica_o_acabamento():
    assert corrigir("tudo bem contigo", None) == "Tudo bem contigo."
    assert acabamento("como vai você") == "Como vai você?"


def test_modelo_que_falha_nao_impede_a_mensagem():
    def explode(m):
        raise TimeoutError("ollama")
    assert corrigir("chego já", explode) == "Chego já."


# ----------------------------------------------------------- a conversa
def test_o_exemplo_do_usuario_em_tres_passos(mensageiro):
    assert mensageiro.iniciar("Tiago", None) == "Qual é a mensagem para Tiago?"
    r = mensageiro.continuar("como vai você e que dia você volta para escola")
    assert r == ("Vou mandar para Tiago: Como vai você? E que dia você volta "
                 "para a escola? Confirma?")
    assert mensageiro.envio.feitos == [], "nada sai antes do sim"
    assert mensageiro.continuar("sim") == "Mensagem enviada para Tiago."
    assert mensageiro.envio.feitos == [
        ("351912345678", "Como vai você? E que dia você volta para a escola?")]
    assert not mensageiro.aguardando


def test_num_so_folego(mensageiro):
    r = mensageiro.iniciar("Tiago", "como vai você e que dia você volta para escola")
    assert r.endswith("Confirma?")


def test_nao_cancela_sem_enviar(mensageiro):
    mensageiro.iniciar("Tiago", "olá")
    assert mensageiro.continuar("não") == "Cancelado, não mandei nada."
    assert mensageiro.envio.feitos == [] and not mensageiro.aguardando


def test_mensagem_curta_que_comeca_por_nao_e_texto(mensageiro):
    """"Não vou." é uma mensagem, não um cancelamento."""
    mensageiro.gerar = None
    mensageiro.iniciar("Tiago", None)
    assert mensageiro.continuar("não vou") == "Vou mandar para Tiago: Não vou. Confirma?"


def test_outra_frase_na_confirmacao_e_novo_ditado(mensageiro):
    mensageiro.gerar = None
    mensageiro.iniciar("Tiago", "chego às sete")
    r = mensageiro.continuar("chego às oito")
    assert r == "Vou mandar para Tiago: Chego às oito. Confirma?"


def test_contacto_desconhecido_explica_como_guardar(mensageiro):
    r = mensageiro.iniciar("Joaquim", None)
    assert "Não tenho o contacto Joaquim" in r and not mensageiro.aguardando


def test_nomes_ambiguos_perguntam_pelo_fim_do_numero(mensageiro):
    """Dois "Tiago" na agenda do usuário, com números diferentes."""
    from core.mensagens import Contato

    mensageiro.gerar = None
    mensageiro.contatos.lista.append(Contato("Tiago", "351920220529"))
    r = mensageiro.iniciar("Tiago", None)
    assert "acabado em 678" in r and "acabado em 529" in r
    assert mensageiro.continuar("o que acaba em 529") == "Qual é a mensagem para Tiago?"
    mensageiro.continuar("olá")
    mensageiro.continuar("sim")
    assert mensageiro.envio.feitos == [("351920220529", "Olá.")]


def test_escolher_pelo_numero_dito_por_extenso_ou_ordinal(mensageiro):
    from core.mensagens import Contato

    mensageiro.contatos.lista.append(Contato("Tiago", "351920220529"))
    mensageiro.iniciar("Tiago", None)
    assert mensageiro.continuar("acaba em cinco dois nove") == "Qual é a mensagem para Tiago?"
    assert mensageiro.pendente.contato.numero == "351920220529"
    mensageiro.pendente = None
    mensageiro.iniciar("Tiago", None)
    mensageiro.continuar("o primeiro")
    assert mensageiro.pendente.contato.numero == "351912345678"


def test_escolha_que_nao_se_percebe_pergunta_de_novo(mensageiro):
    from core.mensagens import Contato

    mensageiro.contatos.lista.append(Contato("Tiago", "351920220529"))
    mensageiro.iniciar("Tiago", "olá")
    assert mensageiro.continuar("sei lá").startswith("Não percebi qual")
    assert mensageiro.aguardando and mensageiro.envio.feitos == []


def test_nome_mal_ouvido_casa_com_corte_alto(mensageiro):
    """O Whisper escreve "Thiago" por "Tiago"."""
    assert [c.nome for c in mensageiro.contatos.achar("Thiago")] == ["Tiago"]
    assert mensageiro.contatos.achar("Daniela") == []


def test_numero_ditado_dispensa_contacto(mensageiro):
    mensageiro.gerar = None
    mensageiro.iniciar("912 000 111", "já cheguei")
    mensageiro.continuar("sim")
    assert mensageiro.envio.feitos == [("351912000111", "Já cheguei.")]


def test_falha_no_envio_e_dita(mensageiro):
    mensageiro.enviar = Envio(ok=False, detalhe="o PC está bloqueado")
    mensageiro.iniciar("Tiago", "olá")
    assert mensageiro.continuar("sim") == "Não consegui mandar para Tiago: o PC está bloqueado"


def test_sem_confirmacao_se_o_usuario_escolher(tmp_path):
    envio = Envio()
    m = Mensageiro(tmp_path, enviar=envio, confirmar=False)
    m.contatos.adicionar("Tiago", "351912345678")
    assert m.iniciar("Tiago", "olá") == "Mensagem enviada para Tiago."


def _vcf(tmp_path, *cartoes):
    vcf = tmp_path / "contactos.vcf"
    vcf.write_text("".join(f"BEGIN:VCARD\nVERSION:3.0\n{c}\nEND:VCARD\n" for c in cartoes),
                   encoding="utf-8")
    return vcf


def test_importar_vcf_do_iphone(tmp_path):
    vcf = _vcf(tmp_path, "FN:Tiago Costa\nTEL;type=CELL:+351 912 345 678",
               "FN:Maria\nTEL:912000111")
    c = Contatos(tmp_path / "contatos.json")
    assert c.importar_vcf(vcf, "351") == (2, [])
    assert c.achar_exato("Tiago Costa").numero == "351912345678"
    assert c.achar_exato("Maria").numero == "351912000111"


def test_importar_tira_numeros_de_servico(tmp_path):
    """O pedido do usuário: fora os de 3 dígitos. Os códigos com * e os de
    5 dígitos também não são telemóveis e virariam números inventados."""
    vcf = _vcf(tmp_path, "FN:Policia\nTEL;type=HOME:190",
               "FN:Caixa Postal\nTEL;type=HOME:*555",
               "FN:Vivo Fixo SP\nTEL;type=HOME:10315",
               "FN:Maria\nTEL:+351 912 000 111")
    c = Contatos(tmp_path / "contatos.json")
    n, fora = c.importar_vcf(vcf, "351")
    assert n == 1 and {nome for nome, _ in fora} == {"Policia", "Caixa Postal", "Vivo Fixo SP"}


def test_importar_usa_waid_e_item_tel(tmp_path):
    vcf = _vcf(tmp_path,
               "FN:Teca\nTEL;type=CELL;waid=557991000000:+55 79 99100-0000",
               "FN:Fabio SP\nitem3.TEL;waid=5511900000000:+55 11 90000-0000")
    c = Contatos(tmp_path / "contatos.json")
    assert c.importar_vcf(vcf, "351")[0] == 2
    assert c.achar_exato("Fabio SP").numero == "5511900000000"


def test_importar_nao_adivinha_o_pais(tmp_path):
    """"991 319 668" não é português: com +351 seria um número errado."""
    vcf = _vcf(tmp_path, "FN:Pai\nTEL;type=CELL:991 319 668",
               "FN:Quiosque\nTEL;type=CELL:233 095 799")
    c = Contatos(tmp_path / "contatos.json")
    n, fora = c.importar_vcf(vcf, "351")
    assert n == 1 and c.achar_exato("Quiosque").numero == "351233095799"
    assert fora[0][0] == "Pai" and "não adivinho" in fora[0][1]


def test_importar_mantem_homonimos_e_limpa_nomes(tmp_path):
    vcf = _vcf(tmp_path, "FN:Tiago\nTEL:+351 914 000 001",
               "FN:Tiago\nTEL:+351 920 000 002",
               "FN:ツ𝓔𝓻𝓲𝓬𝓪 𝓢𝓪𝓷𝓽𝓸𝓼ツ\nTEL:+351 929 000 003",
               "FN:+351936000004\nTEL:+351 936 000 004")
    c = Contatos(tmp_path / "contatos.json")
    n, fora = c.importar_vcf(vcf, "351")
    assert n == 3
    assert [x.numero for x in c.achar("Tiago")] == ["351914000001", "351920000002"]
    assert c.achar_exato("Erica Santos") is not None
    assert fora == [("351936000004", "o nome é só um número")]


# -------------------------------------------------- dentro do assistente
@pytest.fixture
def assistente(tmp_path, mensageiro):
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "resposta do modelo")
    a.mensageiro = mensageiro
    return a


def _final(a, fala):
    return [e for e in a.ask(fala) if e.kind == "done"][-1].text


def test_texto_da_mensagem_nao_e_sequestrado_por_outros_comandos(assistente):
    """Ditado como mensagem, "que horas são?" é o recado — não uma pergunta
    ao relógio."""
    assistente.mensageiro.gerar = None
    assert _final(assistente, "Jarvis, mensagem para o Tiago.") == "Qual é a mensagem para Tiago?"
    assert _final(assistente, "que horas são?") == "Vou mandar para Tiago: Que horas são? Confirma?"
    assert _final(assistente, "sim") == "Mensagem enviada para Tiago."


def test_em_aula_so_com_o_nome(assistente):
    assistente.aula.ativar()
    assistente.ask("vou mandar mensagem para o Tiago depois da aula").__next__()
    assert not assistente.mensageiro.aguardando
    _final(assistente, "Jarvis, mensagem para o Tiago")
    assert assistente.mensageiro.aguardando


# ----------------------------------------------------- o adaptador
def test_sem_foco_no_whatsapp_nao_carrega_enter(monkeypatch):
    """Enter na janela errada envia outra coisa, noutro sítio. Sem foco
    confirmado no WhatsApp, a mensagem fica escrita e ninguém carrega."""
    import sys

    from adapters import whatsapp as w

    enters = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(w, "pc_bloqueado", lambda: False)
    monkeypatch.setattr(w.os, "startfile", lambda url: None, raising=False)
    monkeypatch.setattr(w, "foco_no_whatsapp", lambda: False)
    monkeypatch.setattr(w, "_trazer_para_frente", lambda: None)
    monkeypatch.setattr(w, "_enter", lambda: enters.append(1))
    monkeypatch.setattr(w, "ESPERA_JANELA_S", 0.1)
    ok, detalhe = w.enviar("351912345678", "olá")
    assert not ok and enters == [] and "falta carregar em Enviar" in detalhe


def test_com_foco_carrega_enter(monkeypatch):
    import sys

    from adapters import whatsapp as w

    enters, abertos = [], []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(w, "pc_bloqueado", lambda: False)
    monkeypatch.setattr(w.os, "startfile", abertos.append, raising=False)
    monkeypatch.setattr(w, "foco_no_whatsapp", lambda: True)
    monkeypatch.setattr(w, "_enter", lambda: enters.append(1))
    monkeypatch.setattr(w, "ESPERA_CONVERSA_S", 0)
    assert w.enviar("351912345678", "Como vai você?") == (True, "")
    assert enters == [1]
    assert abertos == ["whatsapp://send?phone=351912345678&text=Como%20vai%20voc%C3%AA%3F"]


def test_pc_bloqueado_nao_finge_que_enviou(monkeypatch):
    import sys

    from adapters import whatsapp as w

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(w, "pc_bloqueado", lambda: True)
    ok, detalhe = w.enviar("351912345678", "olá")
    assert not ok and "bloqueado" in detalhe


# ------------------------------------------- correção é correção, não reescrita
@pytest.mark.parametrize("original,corrigido", [
    ("me liga quando puder é urgente", "Me ligue quando puder, é urgente."),
    ("nós vai chegar tarde", "Nós vamos chegar tarde."),
    ("eu foi no mercado", "Eu fui ao mercado."),
    ("vc sabe se o tiago ja jantou", "Você sabe se o Tiago já jantou?"),
])
def test_correcoes_de_escrita_e_concordancia_passam(original, corrigido):
    assert correcao_aceitavel(original, corrigido)


@pytest.mark.parametrize("original,reescrito", [
    # Visto ao vivo (28/09): "como vai você" virou "Como você está?".
    ("como vai voce e que dia voce volta para escola",
     "Como você está? E que dia você volta para a escola?"),
    ("o jogo foi bom", "O jogo foi ótimo."),
    ("estou cansado", "Estou exausto."),
])
def test_sinonimos_sao_rejeitados(original, reescrito):
    assert not correcao_aceitavel(original, reescrito)


@pytest.mark.parametrize("fala", ["vou mandar mensagem para o Tiago",
                                  "quero enviar uma mensagem pro Tiago",
                                  "podes mandar mensagem para o Tiago"])
def test_intencao_antes_do_verbo(fala):
    """"Jarvis, vou mandar mensagem para o Tiago" caía no modelo, que
    respondia "vou abrir o WhatsApp" sem fazer nada (visto ao vivo)."""
    assert detectar(fala) == ("iniciar", "Tiago", None)


def test_preciso_que_voce_mande_e_perguntando():
    """23/10, ao vivo: o modelo respondia "Jarvis, mensagem para Thiago Coelho."."""
    from core.mensagens import detectar

    assert detectar("Preciso que você mande uma mensagem para Thiago Coelho, perguntando "
                    "que horas ele pode sair amanhã") == \
        ("iniciar", "Thiago Coelho", "que horas ele pode sair amanhã")
    assert detectar("manda uma mensagem para o papai perguntando se vem jantar") == \
        ("iniciar", "papai", "se vem jantar")
