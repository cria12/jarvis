"""Informação de agora (core/info_agora.py): tempo, câmbio, bitcoin, notícias.

NENHUM teste vai à rede: `_obter_json` (o único ponto de rede do módulo) e
o urlopen do RSS são trocados por dublês — e um teste que esqueça de os
trocar falha, em vez de ir à internet a sério.
"""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from core import info_agora, resumo_dia
from core.config import FeedCfg, ResumoCfg
from core.info_agora import detectar
from core.tools import pedido_do_pc
from tests.test_remoto import cliente  # noqa: F401  (fixture)

OPEN_METEO = {
    "current": {"temperature_2m": 17.4, "weather_code": 2},
    "daily": {"weather_code": [2, 63], "temperature_2m_min": [11.6, 10.2],
              "temperature_2m_max": [19.2, 15.8],
              "precipitation_probability_max": [10, 85]},
}
FRANKFURTER = {"amount": 1.0, "base": "EUR", "date": "2026-10-16",
               "rates": {"USD": 1.0842, "BRL": 6.1234}}
COINGECKO = {"bitcoin": {"eur": 58432.7, "usd": 63110.2, "brl": 357000.0,
                         "eur_24h_change": -2.14}}
RSS = (b'<?xml version="1.0"?><rss><channel><title>Canal</title>'
       b'<item><title>Manchete um</title></item><item><title>Manchete dois</title></item>'
       b'<item><title>Manchete tres</title></item></channel></rss>')


def _cfg(**kw):
    r = ResumoCfg(cidade="Aveiro", latitude=40.6405, longitude=-8.6538,
                  feeds=[FeedCfg(nome="G1", url="http://g1/rss")], **kw)
    return SimpleNamespace(resumo=r)


@pytest.fixture(autouse=True)
def _sem_rede(monkeypatch):
    def proibido(*_a, **_k):
        raise AssertionError("teste a ir à rede a sério")

    monkeypatch.setattr(info_agora, "_obter_json", proibido)
    monkeypatch.setattr(resumo_dia.urllib.request, "urlopen", proibido)


@pytest.fixture
def rede(monkeypatch):
    """Dublê das APIs; `pedidos` guarda os URLs, `falhar` derruba uma fonte."""
    pedidos, falhar = [], set()

    def obter(url, timeout=0):
        pedidos.append(url)
        for nome in falhar:
            if nome in url:
                raise OSError(f"{nome} fora do ar")
        if "geocoding" in url:
            if "Atlantida" in url:
                return {}
            return {"results": [{"name": "Lisboa", "latitude": 38.72, "longitude": -9.14}]}
        if "open-meteo" in url:
            return OPEN_METEO
        if "frankfurter" in url:
            return FRANKFURTER
        if "coingecko" in url:
            return COINGECKO
        raise AssertionError(f"URL inesperado: {url}")

    class Resp:
        def read(self):
            return RSS

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=0):
        url = getattr(req, "full_url", req)
        pedidos.append(url)
        if "rss" in falhar:
            raise OSError("rss fora do ar")
        return Resp()

    monkeypatch.setattr(info_agora, "_obter_json", obter)
    monkeypatch.setattr(resumo_dia.urllib.request, "urlopen", urlopen)
    return SimpleNamespace(pedidos=pedidos, falhar=falhar)


# ------------------------------------------------------------- detetar
@pytest.mark.parametrize("frase,tipo", [
    ("como está o tempo?", "tempo"),
    ("Jarvis, como está o tempo hoje?", "tempo"),
    ("previsão do tempo para amanhã", "tempo"),
    ("vai chover amanhã?", "tempo"),
    ("qual a temperatura agora?", "tempo"),
    ("faz frio lá fora?", "tempo"),
    ("quantos graus estão?", "tempo"),
    ("cotação do dólar", "cambio"),
    ("dólar hoje", "cambio"),
    ("quanto está o euro?", "cambio"),
    ("100 euros em reais", "cambio"),
    ("quantos reais vale um euro?", "cambio"),
    ("preço do bitcoin", "bitcoin"),
    ("cotação do bitcoin", "bitcoin"),      # específico antes do genérico
    ("bitcoin?", "bitcoin"),
    ("quais são as notícias de hoje?", "noticias"),
    ("últimas notícias", "noticias"),
    ("resumo do dia", "resumo"),
    ("faça o resumo do dia", "resumo"),
])
def test_reconhece_o_que_e_de_agora(frase, tipo):
    r = detectar(frase)
    assert r is not None and r[0] == tipo, r


@pytest.mark.parametrize("frase", [
    "não tenho tempo para isso",
    "quanto tempo falta para o Natal?",
    "tempo de cozedura do arroz",
    "há quanto tempo não falamos",
    "qual a temperatura do forno para assar frango?",
    "isso é de verdade, na vida real?",
    "o que é o bitcoin?",
    "como funciona o bitcoin?",
    "cotação das ações da Apple",
    "notícias do Benfica",
    "quem pintou a Mona Lisa?",
    # agendar e mandar recados têm donos próprios
    "todo dia às 8 diz como está o tempo",
    "manda mensagem para o Papai dizendo que vai chover",
])
def test_nao_confunde_com_outras_coisas(frase):
    assert detectar(frase) is None


def test_quando_e_cidade():
    assert detectar("vai chover amanhã?")[1] == {"quando": "amanha", "chuva": True, "cidade": ""}
    assert detectar("como está o tempo em Lisboa?")[1]["cidade"] == "Lisboa"
    # "para amanhã" e "na praia" não são cidades
    assert detectar("previsão do tempo para amanhã")[1]["cidade"] == ""
    assert detectar("vai chover na praia?")[1]["cidade"] == ""


def test_moedas():
    assert detectar("cotação do dólar")[1] == {"de": "USD", "para": ["EUR", "BRL"], "valor": 1.0}
    assert detectar("cotação?")[1] == {"de": "EUR", "para": ["USD", "BRL"], "valor": 1.0}
    assert detectar("100 euros em reais")[1] == {"de": "EUR", "para": ["BRL"], "valor": 100.0}
    assert detectar("quantos reais vale um euro?")[1]["de"] == "EUR"


# ------------------------------------------------------------ responder
def test_tempo_de_hoje_na_aveiro(rede):
    texto = info_agora.responder(detectar("como está o tempo?"), _cfg())
    assert texto == ("Em Aveiro estão 17 graus, parcialmente nublado. "
                     "Hoje vai de 12 a 19 graus.")
    assert "latitude=40.6405" in rede.pedidos[0], "as coordenadas do config, sem geocodificar"


def test_tempo_de_amanha_e_chuva(rede):
    assert info_agora.responder(detectar("e amanhã, como vai estar o tempo?"), _cfg()) == (
        "Amanhã em Aveiro: chuva, de 10 a 16 graus, "
        "com 85 por cento de chance de chuva.")
    assert info_agora.responder(detectar("vai chover amanhã?"), _cfg()).startswith(
        "Sim, deve chover amanhã em Aveiro: 85 por cento")
    assert info_agora.responder(detectar("vai chover hoje?"), _cfg()).startswith(
        "Não deve chover hoje em Aveiro")


def test_tempo_noutra_cidade_geocodifica(rede):
    texto = info_agora.responder(detectar("como está o tempo em Lisboa?"), _cfg())
    assert texto.startswith("Em Lisboa estão 17 graus")
    assert "geocoding" in rede.pedidos[0]
    assert info_agora.responder(detectar("como está o tempo em Atlantida?"), _cfg()) == \
        "Não achei a cidade Atlantida para ver o tempo."


def test_tempo_fora_do_ar_e_uma_frase_honesta(rede):
    rede.falhar.add("open-meteo")
    assert info_agora.responder(detectar("como está o tempo?"), _cfg()) == \
        "Não consegui ver o tempo em Aveiro agora: o serviço não respondeu."


def test_sem_cidade_no_config():
    assert info_agora.responder(detectar("como está o tempo?"), SimpleNamespace()) == \
        "Não sei de que cidade ver o tempo: falta a cidade no config."


def test_cambio(rede):
    assert info_agora.responder(detectar("cotação do euro")) == \
        "Um euro está a 1,08 dólares e 6,12 reais (cotação de 16/10)."
    assert "from=EUR" in rede.pedidos[-1] and "frankfurter" in rede.pedidos[-1]
    rede.falhar.add("frankfurter")
    assert info_agora.responder(detectar("cotação do euro")) == \
        "Não consegui ver o câmbio agora: o serviço não respondeu."


def test_converter_um_valor(monkeypatch):
    monkeypatch.setattr(info_agora, "_obter_json", lambda url, timeout=0: {
        "date": "2026-10-16", "rates": {"BRL": 6.1234}})
    assert info_agora.responder(detectar("100 euros em reais")) == \
        "100 euros dão 612,34 reais (cotação de 16/10)."


def test_bitcoin(rede):
    assert info_agora.responder(detectar("quanto está o bitcoin?")) == (
        "O bitcoin está a 58.433 euros (63.110 dólares); "
        "caiu 2,1 por cento nas últimas 24 horas.")
    assert "reais" in info_agora.responder(detectar("cotação do bitcoin em reais"))
    rede.falhar.add("coingecko")
    assert info_agora.responder(detectar("bitcoin?")) == \
        "Não consegui ver o preço do bitcoin agora: o serviço não respondeu."


def test_noticias(rede):
    texto = info_agora.responder(detectar("quais são as notícias?"), _cfg())
    assert texto == "Nas notícias. G1: Manchete um; Manchete dois."
    rede.falhar.add("rss")
    assert info_agora.responder(detectar("notícias"), _cfg()) == \
        "Não consegui ler as notícias agora."
    assert info_agora.responder(detectar("notícias"), SimpleNamespace()) == \
        "Não tenho fontes de notícias no config."


def test_resumo_sem_pc(rede):
    class _Tarefa:
        def __init__(self, pergunta, quando):
            self.pergunta, self.proxima = pergunta, quando

    agora = info_agora.agora_local().replace(hour=8, minute=0)

    class _Agendador:
        def listar(self, estado=None):
            return [_Tarefa("lembrete: ligar pro João", agora.replace(hour=15).timestamp()),
                    _Tarefa("faz o resumo do dia", agora.replace(hour=8, minute=1).timestamp()),
                    _Tarefa("lembrete: amanhã", agora.timestamp() + 2 * 86400)]

    texto = info_agora.resumo_sem_pc(_cfg(), SimpleNamespace(agendador=_Agendador()), agora)
    assert texto.startswith("Bom dia. Hoje é")
    assert "Em Aveiro estão 17 graus" in texto
    assert "Para hoje, 1 lembrete: às 15:00 ligar pro João." in texto
    assert "resumo do dia" not in texto, "a própria tarefa do resumo é ruído"
    assert "G1: Manchete um" in texto


def test_resumo_com_tudo_fora_do_ar_ainda_diz_a_data(rede):
    rede.falhar.update({"open-meteo", "rss"})
    texto = info_agora.resumo_sem_pc(_cfg(), None, datetime(2026, 10, 18, 9, 0))
    assert texto.startswith("Bom dia. Hoje é domingo, 18 de outubro")
    assert "Não consegui ver o tempo" in texto


# ------------------------------------------------- a VPS deixa de recusar
@pytest.mark.parametrize("frase", ["como está o tempo?", "vai chover amanhã?",
                                   "cotação do dólar", "dólar hoje", "quais são as notícias?"])
def test_pedido_do_pc_ja_nao_recusa(frase):
    assert pedido_do_pc(frase) is None


@pytest.mark.parametrize("frase,rotulo", [
    ("pesquisa sobre gatos", "pesquisar na internet"),
    ("notícias do Benfica", "pesquisar na internet"),
    ("quanto ficou o jogo?", "pesquisar na internet"),
    ("liga a TV", "a TV"),
    ("procura pdf desta semana", "procurar arquivos"),
    # agendar o tempo é lembrete: a VPS com WhatsApp aceita-o
    ("todo dia às 8 diz como está o tempo", "lembretes"),
])
def test_pedido_do_pc_continua_a_recusar_o_resto(frase, rotulo):
    assert pedido_do_pc(frase) == rotulo


def _na_vps(app_mod, monkeypatch, cfg=None):
    monkeypatch.setattr(app_mod, "_sou_a_vps", lambda: True)
    monkeypatch.setattr(app_mod, "_cfg", cfg or SimpleNamespace(
        paths=app_mod._cfg.paths, resumo=_cfg().resumo))


def test_a_vps_responde_o_tempo_sem_o_modelo(cliente, rede, monkeypatch):  # noqa: F811
    http, app_mod = cliente
    _na_vps(app_mod, monkeypatch)
    r = asyncio.run(app_mod._atender("Jarvis, como está o tempo?", False, True, 10.0))
    assert r == {"texto": "Em Aveiro estão 17 graus, parcialmente nublado. "
                          "Hoje vai de 12 a 19 graus.", "ok": True, "abrir": "",
                 "respondeu": "vps"}
    assert app_mod._loop_voz.recebidos == [], "nem chegou ao modelo"


def test_com_o_pc_ligado_a_vps_responde_antes_da_ponte(cliente, rede, monkeypatch):  # noqa: F811
    http, app_mod = cliente
    _na_vps(app_mod, monkeypatch)
    pedidos_ao_pc = []

    async def pedir(*a, **k):
        pedidos_ao_pc.append(a)
        return {"texto": "do PC", "ok": True}

    monkeypatch.setattr(app_mod, "_ponte", object())
    monkeypatch.setattr(app_mod, "_pedir_ao_pc", pedir)
    r = asyncio.run(app_mod._atender("cotação do euro", False, True, 10.0))
    assert r["texto"].startswith("Um euro está a 1,08 dólares")
    assert pedidos_ao_pc == []
    # o resto continua a ir ao PC
    assert asyncio.run(app_mod._atender("abre a calculadora", False, True, 10.0))["texto"] \
        == "do PC"


def test_no_pc_o_info_agora_nao_se_mete(cliente, monkeypatch):  # noqa: F811
    http, app_mod = cliente
    monkeypatch.setattr(app_mod, "_sou_a_vps", lambda: False)
    assert app_mod._info_na_vps("como está o tempo?") is None


@pytest.mark.parametrize("frase", ["não tenho tempo hoje", "hoje estou sem tempo agora",
                                    "não vou ter tempo hoje", "chego a tempo hoje?"])
def test_tempo_do_relogio_nao_e_clima(frase):
    """18/10, revisão do merge: "não tenho tempo hoje" respondia com a meteorologia."""
    assert info_agora.detectar(frase) is None


@pytest.mark.parametrize("frase", ["tempo hoje", "como está o tempo hoje?",
                                    "temperatura agora", "vai chover hoje?"])
def test_clima_continua_a_ser_clima(frase):
    assert info_agora.detectar(frase)[0] == "tempo"
