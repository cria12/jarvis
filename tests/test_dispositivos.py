# -*- coding: utf-8 -*-
"""Aparelhos da casa: vocabulário falado, protocolo da TV e fronteira de segurança.

A TV de verdade não participa dos testes — sobe aqui uma TV FALSA que fala o
mesmo protocolo JointSPACE (mesmas rotas, mesmos corpos JSON). É o mesmo
padrão do teste do Voicebox, e pela mesma razão: um adaptador que só foi
testado contra `unittest.mock` prova que o código chama o que eu escrevi, não
que ele fala o que o aparelho entende.
"""
from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from adapters.tv_philips import (Credencial, ErroTV, TVPhilips, TECLAS,
                                 _assinar, acordar, sondar)
from core.dispositivos import Acao, GerenciadorDispositivos, detectar
from core.seguranca import CAPACIDADES, Nivel


# --------------------------------------------------------------- TV de mentira
class _TVFalsa(BaseHTTPRequestHandler):
    estado = {"powerstate": "Standby", "volume": 10, "mudo": False,
              "ambilight": "Off", "teclas": [], "lancados": []}

    def _responder(self, corpo: dict, codigo: int = 200):
        dados = json.dumps(corpo).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def do_GET(self):                                     # noqa: N802
        rota = self.path.split("/", 2)[-1]
        if rota == "system":
            self._responder({"name": "TV da sala", "model": "65PUG7906",
                             "api_version": {"Major": 6, "Minor": 2}})
        elif rota == "powerstate":
            self._responder({"powerstate": self.estado["powerstate"]})
        elif rota == "audio/volume":
            self._responder({"muted": self.estado["mudo"], "min": 0, "max": 60,
                             "current": self.estado["volume"]})
        elif rota == "applications":
            self._responder({"applications": [
                {"label": "Netflix", "intent": {"pkg": "com.netflix"}},
                {"label": "YouTube", "intent": {"pkg": "com.google.yt"}}]})
        elif rota == "network/devices":
            self._responder([{"mac": "AA:BB:CC:DD:EE:FF", "ip": "127.0.0.1"}])
        else:
            self._responder({"erro": "rota desconhecida"}, 404)

    def do_POST(self):                                    # noqa: N802
        rota = self.path.split("/", 2)[-1]
        tamanho = int(self.headers.get("Content-Length", 0))
        corpo = json.loads(self.rfile.read(tamanho) or b"{}")
        if rota == "powerstate":
            self.estado["powerstate"] = corpo.get("powerstate", "Standby")
            self._responder({})
        elif rota == "input/key":
            self.estado["teclas"].append(corpo.get("key"))
            self._responder({})
        elif rota == "audio/volume":
            self.estado["volume"] = int(corpo.get("current", 10))
            self.estado["mudo"] = bool(corpo.get("muted", False))
            self._responder({})
        elif rota == "ambilight/power":
            self.estado["ambilight"] = corpo.get("power", "Off")
            self._responder({})
        elif rota == "activities/launch":
            self.estado["lancados"].append(corpo.get("intent", {}))
            self._responder({})
        elif rota == "pair/request":
            self._responder({"error_id": "SUCCESS", "auth_key": "chave-secreta",
                             "timestamp": 1234, "timeout": 60})
        elif rota == "pair/grant":
            esperado = _assinar(1234, "4321")
            ok = corpo.get("auth", {}).get("auth_signature") == esperado
            self._responder({"error_id": "SUCCESS" if ok else "INVALID_PIN"})
        else:
            self._responder({"erro": "rota desconhecida"}, 404)

    def log_message(self, *a):                            # silêncio nos testes
        pass


@pytest.fixture
def tv_falsa():
    _TVFalsa.estado = {"powerstate": "Standby", "volume": 10, "mudo": False,
                       "ambilight": "Off", "teclas": [], "lancados": []}
    servidor = HTTPServer(("127.0.0.1", 0), _TVFalsa)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    porta = servidor.server_address[1]
    yield Credencial(host="127.0.0.1", porta=porta, versao=6, segura=False,
                     nome="TV da sala")
    servidor.shutdown()


# ------------------------------------------------------------------ protocolo
def test_sondar_descobre_nome_e_versao(tv_falsa):
    cred = sondar_em(tv_falsa)
    assert cred is not None
    assert cred.nome == "TV da sala"
    assert cred.versao == 6


def sondar_em(cred: Credencial):
    """`sondar` varre portas conhecidas; aqui a porta é sorteada, então o teste
    monta a credencial e confirma que /system responde."""
    tv = TVPhilips(cred)
    info = tv.sistema()
    if not info:
        return None
    cred.nome = info["name"]
    cred.versao = int(info["api_version"]["Major"])
    return cred


def test_estado_le_o_powerstate(tv_falsa):
    tv = TVPhilips(tv_falsa)
    assert tv.estado() == "desligada"
    _TVFalsa.estado["powerstate"] = "On"
    assert tv.estado() == "ligada"


def test_ligar_confirma_pelo_estado_e_nao_pelo_comando(tv_falsa):
    tv = TVPhilips(tv_falsa)
    assert tv.ligar(espera_s=5) is True
    assert _TVFalsa.estado["powerstate"] == "On"


def test_volume_respeita_o_maximo_da_tv(tv_falsa):
    tv = TVPhilips(tv_falsa)
    assert tv.definir_volume(999) == 60          # a TV diz que o máximo é 60
    assert tv.definir_volume(-5) == 0


def test_abrir_aplicativo_casa_sem_acento_e_sem_caixa(tv_falsa):
    tv = TVPhilips(tv_falsa)
    assert tv.abrir_aplicativo("netflix") == "Netflix"
    assert _TVFalsa.estado["lancados"] == [{"pkg": "com.netflix"}]
    with pytest.raises(ErroTV):
        tv.abrir_aplicativo("disney plus")


def test_mac_vem_da_propria_tv(tv_falsa):
    assert TVPhilips(tv_falsa).mac_pela_rede() == "AA:BB:CC:DD:EE:FF"


def test_tv_fora_do_ar_vira_erro_falavel():
    cred = Credencial(host="127.0.0.1", porta=9, versao=6, segura=False)
    tv = TVPhilips(cred, timeout_s=0.5)
    assert tv.estado() == "inacessível"
    with pytest.raises(ErroTV) as exc:
        tv.sistema()
    assert "desligada" in str(exc.value) or "não respondeu" in str(exc.value)


def test_pareamento_assina_o_pin(tv_falsa):
    from adapters.tv_philips import confirmar_pareamento, pedir_pareamento

    device_id, auth_key, ts = pedir_pareamento(tv_falsa)
    assert auth_key == "chave-secreta"
    cred = confirmar_pareamento(tv_falsa, device_id, auth_key, ts, "4321")
    assert cred.usuario == device_id and cred.senha == "chave-secreta"
    assert cred.mac == "AA:BB:CC:DD:EE:FF"      # gravado para o Wake-on-LAN


def test_pin_errado_e_recusado(tv_falsa):
    from adapters.tv_philips import confirmar_pareamento, pedir_pareamento

    device_id, auth_key, ts = pedir_pareamento(tv_falsa)
    with pytest.raises(ErroTV):
        confirmar_pareamento(tv_falsa, device_id, auth_key, ts, "0000")


def test_wake_on_lan_recusa_mac_invalido(monkeypatch):
    """Sem rede de verdade: o macOS do CI não deixa mandar para 255.255.255.255."""
    from adapters import tv_philips

    enviados = []

    class Sock:
        def __init__(self, *a): pass
        def setsockopt(self, *a): pass
        def bind(self, *a): pass
        def sendto(self, pacote, destino): enviados.append((len(pacote), destino))
        def close(self): pass

    monkeypatch.setattr(tv_philips, "_interface_para", lambda b: None)
    monkeypatch.setattr(tv_philips.socket, "socket", Sock)
    assert acordar("nao-e-um-mac") is False and not enviados
    assert acordar("AA:BB:CC:DD:EE:FF") is True
    assert (102, ("255.255.255.255", 9)) in enviados


# ---------------------------------------------------------------- vocabulário
NOMES = ["TV da sala"]


@pytest.mark.parametrize("frase,verbo", [
    ("liga a tv", "ligar"),
    ("ligue a televisão", "ligar"),
    ("acende a tv", "ligar"),
    ("desliga a tv", "desligar"),
    ("desligue a televisão por favor", "desligar"),
    ("apaga a tv", "desligar"),
    ("aumenta o volume da tv", "volume_mais"),
    ("abaixa o volume da tv", "volume_menos"),
    ("muta a tv", "mudo"),
    ("liga o ambilight da tv", "ambilight_ligar"),
    ("desliga o ambilight da tv", "ambilight_desligar"),
    ("próximo canal na tv", "canal_mais"),
    ("a tv tá ligada?", "estado"),
])
def test_entende_a_ordem_falada(frase, verbo):
    acao = detectar(frase, NOMES)
    assert acao is not None, frase
    assert acao.verbo == verbo
    assert acao.aparelho == "TV da sala"


def test_desliga_ganha_de_liga():
    """'desliga' contém 'liga'. Se a ordem dos padrões inverter, mandar
    desligar ligaria a TV — falha silenciosa e irritante."""
    assert detectar("desliga a tv", NOMES).verbo == "desligar"


def test_valores_numericos():
    assert detectar("põe o volume da tv em 25", NOMES).valor == "25"
    assert detectar("coloca no canal 7 na tv", NOMES).valor == "7"


def test_abrir_app_exige_o_aparelho_na_frase():
    """'abre a netflix' é o computador; 'na tv' é que muda o destino."""
    assert detectar("abre a netflix", NOMES) is None
    acao = detectar("abre a netflix na tv", NOMES)
    assert acao.verbo == "abrir_app" and acao.valor == "netflix"


@pytest.mark.parametrize("frase", [
    "liga pra minha mãe",
    "desliga o computador",
    "aumenta o volume",              # sem aparelho: é o volume do PC
    "abre o chrome",
    "que horas são",
    "modo aula",
])
def test_nao_sequestra_frases_de_outros_subsistemas(frase):
    assert detectar(frase, NOMES) is None


def test_sem_aparelho_pareado_nada_e_detectado():
    """Antes de parear, o detector é inerte — nem o vocabulário genérico vale."""
    assert detectar("liga a tv", []) is None


def test_nome_proprio_mais_longo_ganha():
    nomes = ["TV", "TV do quarto"]
    assert detectar("liga a TV do quarto", nomes).aparelho == "TV do quarto"


# -------------------------------------------------------------------- registro
def test_registro_sobrevive_ao_reinicio(tmp_path, tv_falsa):
    arquivo = tmp_path / "dispositivos.json"
    reg = GerenciadorDispositivos(arquivo)
    tv_falsa.senha = "chave"
    tv_falsa.usuario = "id"
    reg.adicionar(tv_falsa)

    outro = GerenciadorDispositivos(arquivo)
    assert outro.nomes == ["TV da sala"]
    assert outro.aparelhos["TV da sala"].senha == "chave"


def test_registro_ilegivel_nao_derruba_nada(tmp_path):
    arquivo = tmp_path / "dispositivos.json"
    arquivo.write_text("{isso não é json", encoding="utf-8")
    reg = GerenciadorDispositivos(arquivo)
    assert reg.nomes == []
    assert reg.problemas


def test_executar_traduz_falha_de_rede_para_fala(tmp_path):
    reg = GerenciadorDispositivos(tmp_path / "d.json")
    reg.adicionar(Credencial(host="127.0.0.1", porta=9, versao=6, segura=False,
                             nome="TV da sala"))
    r = reg.executar(Acao(verbo="desligar", aparelho="TV da sala"))
    assert r["ok"] is False
    # A frase tem de explicar o que houve, porque ela é FALADA tal como está.
    assert "não responde" in r["texto"]
    assert "não consegui falar" not in r["texto"], (
        "embrulhar a mensagem do adaptador cria contradição quando a TV "
        "respondeu, mas recusou o comando")


def test_executar_liga_desliga_e_volume(tmp_path, tv_falsa):
    reg = GerenciadorDispositivos(tmp_path / "d.json")
    reg.adicionar(tv_falsa)
    assert reg.executar(Acao("ligar", "TV da sala"))["ok"] is True
    assert reg.executar(Acao("volume_definir", "TV da sala", "30"))["texto"].endswith("30")
    assert reg.executar(Acao("mudo", "TV da sala"))["ok"] is True
    assert _TVFalsa.estado["mudo"] is True
    assert reg.executar(Acao("canal_definir", "TV da sala", "12"))["ok"] is True
    assert _TVFalsa.estado["teclas"][-3:] == ["Digit1", "Digit2", "Confirm"]


def test_aparelho_inexistente_nao_estoura(tmp_path):
    reg = GerenciadorDispositivos(tmp_path / "d.json")
    r = reg.executar(Acao("ligar", "TV que não existe"))
    assert r["ok"] is False


# -------------------------------------------------------------------- segurança
def test_capacidade_registrada_e_no_nivel_declarado():
    """Se a capacidade sumir do registro, o deny-by-default barra tudo — e é
    melhor o teste avisar aqui do que a TV parar de responder sem explicação."""
    assert "controlar_dispositivo" in CAPACIDADES
    assert CAPACIDADES["controlar_dispositivo"].nivel is Nivel.LEITURA


def test_teclas_conhecidas_cobrem_o_vocabulario():
    for chave in ("mudo", "volume mais", "ambilight", "ok"):
        assert chave in TECLAS


# ---------------------------------------------- lugar na fila do orquestrador
def _assistente_com_tv(tmp_path, cred):
    """Assistente de teste com a TV pareada — o que importa aqui é a ORDEM em
    que `ask` consulta os detectores, não o que a TV faz."""
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "resposta qualquer do modelo")
    reg = GerenciadorDispositivos(tmp_path / "dispositivos.json")
    reg.adicionar(cred)
    a.dispositivos = reg
    return a


def test_ordem_da_tv_nao_vira_pergunta_ao_modelo(tmp_path, tv_falsa):
    """'liga a tv' é ORDEM. Se cair no RAG, o JARVIS procura 'liga a tv' nos
    documentos e responde uma frase educada enquanto a TV segue apagada."""
    a = _assistente_com_tv(tmp_path, tv_falsa)
    eventos = list(a.ask("Jarvis, liga a tv"))
    tipos = [e.kind for e in eventos]
    assert "dispositivo" in tipos
    # O LLM falso registra se foi consumido. Ele não pode ter sido: a ordem
    # nem chega ao modelo. (Há eventos "token" mesmo assim — todo texto pronto
    # passa pelo mesmo fatiador, para o loop de voz não saber a diferença.)
    assert a.llm.completou is False, "o modelo não devia ter sido chamado"
    assert _TVFalsa.estado["powerstate"] == "On"
    assert eventos[-1].timings.get("modo") == "dispositivo"
    assert "ligada" in eventos[-1].text


def test_vocativo_nao_atrapalha(tmp_path, tv_falsa):
    a = _assistente_com_tv(tmp_path, tv_falsa)
    tipos = [e.kind for e in a.ask("Jarvis, desliga a televisão")]
    assert "dispositivo" in tipos
    assert _TVFalsa.estado["powerstate"] == "Standby"


def test_pergunta_normal_continua_indo_ao_modelo(tmp_path, tv_falsa):
    """A barreira tem de valer nos dois sentidos: ter uma TV pareada não pode
    fazer o assistente confundir conversa com comando."""
    a = _assistente_com_tv(tmp_path, tv_falsa)
    tipos = [e.kind for e in a.ask("o que você acha da tv a cabo hoje em dia?")]
    assert "dispositivo" not in tipos
    assert "token" in tipos


def test_um_nao_da_seguranca_para_a_ordem_antes_da_tv(tmp_path, tv_falsa):
    """O detector RECONHECE a ordem; quem AUTORIZA é a segurança.

    Hoje `controlar_dispositivo` é nível de leitura, então na prática o portão
    diz sim. O que este teste garante é que ele é de fato consultado e
    obedecido — se alguém amanhã subir a capacidade para edição, o caminho já
    está provado, e o usuário ouve o motivo em vez de um silêncio.
    """
    a = _assistente_com_tv(tmp_path, tv_falsa)

    class _Negando:
        aguardando_confirmacao = False      # o orquestrador consulta antes

        def permite(self, capacidade):
            assert capacidade == "controlar_dispositivo"
            return False, "isso exige o modo edição, e estou em modo seguro"

    a.seguranca = _Negando()
    eventos = list(a.ask("liga a tv"))
    assert "dispositivo" not in [e.kind for e in eventos]
    assert _TVFalsa.estado["powerstate"] == "Standby"
    assert "modo seguro" in eventos[-1].text


# ------------------------------------------------- a assinatura do pareamento
def test_chave_de_pareamento_e_a_publicada():
    """Trava o valor da chave contra corrupção.

    Esta constante foi escrita errada uma vez — parecida o bastante para
    passar no olho, diferente o bastante para a TV recusar. E o erro não
    aparecia aqui: a TV respondia "Invalid authentication parameters", que
    soa a PIN errado. Congelar o valor é o único jeito de o teste falhar no
    lugar certo.

    Fonte: github.com/danielperna84/ha-philipsjs e
           github.com/suborb/philips_android_tv, independentes e idênticas.
    """
    from adapters.tv_philips import CHAVE_HA

    assert CHAVE_HA == ("ZmVay1EQVFOaZhwQ4Kv81ypLAZNczV9sG4KkseXWn1NEk6cXmPKO/"
                        "MCa9sryslvLCFMnNe4Z4CPXzToowvhHvA==")
    assert len(base64.b64decode(CHAVE_HA)) == 64


def test_assinatura_e_base64_do_digest_cru():
    """A forma do Home Assistant: base64 de 20 bytes crus, não do hexdigest.

    28 caracteres com '=' no fim é a assinatura de um SHA-1 cru em base64;
    56 caracteres seria o hexdigest codificado, que é a outra escola.
    """
    import base64 as b64
    import hashlib
    import hmac as _hmac

    from adapters.tv_philips import CHAVE_HA, _assinar

    esperado = b64.b64encode(_hmac.new(b64.b64decode(CHAVE_HA), b"12344321",
                                       hashlib.sha1).digest()).decode()
    assert _assinar(1234, "4321") == esperado
    assert len(_assinar(1234, "4321")) == 28


def test_variantes_cobrem_as_duas_chaves_e_as_tres_formas():
    from adapters.tv_philips import _assinar, _variantes_de_assinatura

    variantes = _variantes_de_assinatura(1234, "4321")
    nomes = [n for n, _ in variantes]
    assert nomes[0] == "ha/digest", "a mais confiável tem de ser tentada primeiro"
    assert len(nomes) == 6 and len(set(v for _, v in variantes)) == 6
    assert dict(variantes)["ha/digest"] == _assinar(1234, "4321")


# ------------------------------------------- lições da TV real (55PUS8009/12)
class _TVTeimosa(_TVFalsa):
    """Uma TV que responde 'Ok' ao powerstate e ignora — como a de verdade.

    Não é hipótese: é o comportamento medido na 55PUS8009/12. O POST devolve
    200 com um HTML dizendo "Ok" e a TV continua acesa; quem desliga é a
    tecla Standby. Um `desligar` que confiasse na resposta HTTP diria "TV
    desligada" com a TV ligada à frente do usuário.
    """

    def do_POST(self):                                    # noqa: N802
        rota = self.path.split("/", 2)[-1]
        tamanho = int(self.headers.get("Content-Length", 0))
        corpo = json.loads(self.rfile.read(tamanho) or b"{}")
        if rota == "powerstate":
            self.enviar_html_ok()                 # aceita e NÃO faz nada
        elif rota == "input/key" and corpo.get("key") == "Standby":
            self.estado["powerstate"] = "Standby"
            self.enviar_html_ok()
        else:
            self._responder({})

    def enviar_html_ok(self):
        dados = b"<html><head><title>Ok</title></head><body>Ok</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)


@pytest.fixture
def tv_teimosa():
    _TVTeimosa.estado = {"powerstate": "On", "volume": 10, "mudo": False,
                         "ambilight": "Off", "teclas": [], "lancados": []}
    servidor = HTTPServer(("127.0.0.1", 0), _TVTeimosa)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    yield Credencial(host="127.0.0.1", porta=servidor.server_address[1],
                     versao=6, segura=False, nome="TV da sala")
    servidor.shutdown()


def test_desligar_insiste_com_a_tecla_quando_o_powerstate_mente(tv_teimosa):
    tv = TVPhilips(tv_teimosa)
    assert tv.estado() == "ligada"
    assert tv.desligar(espera_s=4.0) is True
    assert _TVTeimosa.estado["powerstate"] == "Standby"


def test_resposta_html_nao_quebra_o_cliente(tv_teimosa):
    """A TV responde HTML onde se esperava JSON. Isso não pode virar exceção."""
    tv = TVPhilips(tv_teimosa)
    r = tv.pedir("powerstate", {"powerstate": "Standby"})
    assert "Ok" in r.get("cru", "")


@pytest.mark.parametrize("host,esperado", [
    ("192.168.1.228", "192.168.1.255"),
    ("10.0.0.5", "10.0.0.255"),
    ("nome-sem-ip", "255.255.255.255"),
])
def test_difusao_e_a_da_rede_do_aparelho(host, esperado):
    """Wake-on-LAN para 255.255.255.255 saía pelo LOOPBACK nesta máquina, que
    tem duas redes. O pacote nunca chegava à TV. A difusão tem de ser a da
    rede onde o aparelho vive."""
    from adapters.tv_philips import difusao_da_rede

    assert difusao_da_rede(host) == esperado


def test_rota_que_pendura_a_tv_e_recusada_antes_de_sair(tv_falsa):
    """Pedir a lista completa de canais pendurou o servidor web da TV de
    verdade: TCP aceitava, nada respondia, e só um ciclo de energia no
    aparelho repunha a API. O bloqueio é na porta de saída, não na de
    entrada — nem chega a virar pedido."""
    from adapters.tv_philips import ROTAS_PERIGOSAS

    tv = TVPhilips(tv_falsa)
    for rota in ROTAS_PERIGOSAS:
        with pytest.raises(ErroTV) as exc:
            tv.pedir(rota)
        assert "não vou pedir" in str(exc.value)


def test_pedidos_seguidos_sao_espacados(tv_falsa):
    """A pilha TLS desta geração não aguenta handshakes em rajada."""
    import time as _t

    from adapters.tv_philips import INTERVALO_MINIMO_S

    tv = TVPhilips(tv_falsa)
    t0 = _t.perf_counter()
    tv.sistema()
    tv.sistema()
    tv.sistema()
    decorrido = _t.perf_counter() - t0
    assert decorrido >= INTERVALO_MINIMO_S * 2 * 0.9, (
        "três pedidos seguidos têm de levar pelo menos dois intervalos")


# ------------------------------------------ sequências de teclas (simulação)
def test_sequencia_toca_teclas_e_respeita_esperas(tv_falsa):
    import time as _t

    tv = TVPhilips(tv_falsa)
    t0 = _t.perf_counter()
    feitos = tv.sequencia(["Online", "esperar:1", "CursorRight", "Confirm"])
    decorrido = _t.perf_counter() - t0
    assert feitos == 3, "esperar não conta como tecla"
    assert _TVFalsa.estado["teclas"] == ["Online", "CursorRight", "Confirm"]
    assert decorrido >= 1.0, "a espera precisa acontecer de verdade"


def test_atalho_gravado_ganha_da_api(tmp_path, tv_falsa):
    """Numa TV sem rota de aplicativos, o que o usuário ensinou é a verdade:
    ele gravou olhando para a própria tela."""
    tv_falsa.atalhos = {"netflix": ["Online", "esperar:0.2", "Confirm"]}
    reg = GerenciadorDispositivos(tmp_path / "d.json")
    reg.adicionar(tv_falsa)
    r = reg.executar(Acao("abrir_app", "TV da sala", "netflix"))
    assert r["ok"] is True
    assert _TVFalsa.estado["teclas"] == ["Online", "Confirm"]
    assert _TVFalsa.estado["lancados"] == [], "não devia ter usado a API"


def test_atalho_casa_sem_acento_e_por_pedaco(tmp_path, tv_falsa):
    tv_falsa.atalhos = {"YouTube": ["Online"]}
    reg = GerenciadorDispositivos(tmp_path / "d.json")
    reg.adicionar(tv_falsa)
    assert reg.executar(Acao("abrir_app", "TV da sala", "youtube"))["ok"] is True


def test_sem_atalho_e_sem_api_a_mensagem_ensina_o_caminho(tmp_path):
    """A TV real responde 403 em /applications. A resposta falada não pode ser
    um beco sem saída: tem de dizer o que fazer."""
    class _Sem403(_TVFalsa):
        def do_GET(self):                                 # noqa: N802
            if self.path.endswith("applications"):
                self._responder({"erro": "proibido"}, 403)
            else:
                super().do_GET()

    servidor = HTTPServer(("127.0.0.1", 0), _Sem403)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        cred = Credencial(host="127.0.0.1", porta=servidor.server_address[1],
                          versao=6, segura=False, nome="TV da sala")
        reg = GerenciadorDispositivos(tmp_path / "d.json")
        reg.adicionar(cred)
        r = reg.executar(Acao("abrir_app", "TV da sala", "netflix"))
        assert r["ok"] is False
        assert "jarvis tv atalho" in r["texto"]
    finally:
        servidor.shutdown()


def test_atalhos_sobrevivem_ao_disco(tmp_path, tv_falsa):
    tv_falsa.atalhos = {"netflix": ["Online", "Confirm"]}
    arquivo = tmp_path / "d.json"
    GerenciadorDispositivos(arquivo).adicionar(tv_falsa)
    outro = GerenciadorDispositivos(arquivo)
    assert outro.aparelhos["TV da sala"].atalhos == {"netflix": ["Online", "Confirm"]}


def test_falha_ao_ligar_diz_as_causas_possiveis(tmp_path):
    """"Não respondeu" é verdade e não serve para nada. A TV real falhou
    assim, e quem ouviu ficou sem saber se era a TV, a rede ou o JARVIS."""
    reg = GerenciadorDispositivos(tmp_path / "d.json")
    reg.adicionar(Credencial(host="127.0.0.1", porta=9, versao=6, segura=False,
                             nome="TV da sala", mac="AA:BB:CC:DD:EE:FF"))
    r = reg.executar(Acao("ligar", "TV da sala"))
    assert r["ok"] is False
    assert "Wake-on-LAN" in r["texto"] and "cabo de rede" in r["texto"]


def test_falha_ao_ligar_sem_mac_manda_parear(tmp_path):
    reg = GerenciadorDispositivos(tmp_path / "d.json")
    reg.adicionar(Credencial(host="127.0.0.1", porta=9, versao=6, segura=False,
                             nome="TV da sala", mac=""))
    r = reg.executar(Acao("ligar", "TV da sala"))
    assert "Pareie de novo" in r["texto"]


def test_tv_adormecida_responde_rapido():
    """Em standby a placa de rede dorme e não devolve recusa nenhuma. O pedido
    HTTPS esperava o limite inteiro — 12 s — e isso bastava para a Siri
    desistir do atalho. A sonda TCP separa o caso em ~1,5 s.

    192.0.2.1 é um endereço reservado para documentação (RFC 5737): nunca
    responde, que é exatamente o comportamento de uma TV adormecida."""
    import time as _t

    tv = TVPhilips(Credencial(host="192.0.2.1", porta=1926, versao=6))
    t0 = _t.perf_counter()
    assert tv.estado() == "inacessível"
    assert _t.perf_counter() - t0 < 4.0


def test_estado_da_tv_desligada_nao_inventa_tomada(tmp_path):
    reg = GerenciadorDispositivos(tmp_path / "d.json")
    reg.adicionar(Credencial(host="127.0.0.1", porta=9, versao=6, segura=False,
                             nome="TV da sala"))
    r = reg.executar(Acao("estado", "TV da sala"))
    assert "tomada" not in r["texto"]
    assert "desligada" in r["texto"]
