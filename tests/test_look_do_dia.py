"""Look do dia (core/look_do_dia.py) no bom dia do WhatsApp — sem rede: o
`_obter_json` é um dublê que guarda o URL pedido e devolve o JSON dado."""
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from core import look_do_dia as lk
from core.bom_dia import montar_mensagem
from tests.test_bom_dia import DOMINGO_8H, _cfg
from tests.test_info_agora import _sem_rede, rede  # noqa: F401  (fixtures)

TOKEN = "tok-de-teste"
LOOK = ("👔 Calça jeans escura (gaveta 2) + camisa azul (cabide 4).\n"
        "🌦️ 14–19 °C, chuva à tarde. Dica: leva o casaco impermeável.")


@pytest.fixture
def servico(monkeypatch):
    pedidos, resposta = [], {"ok": True, "message": LOOK}

    def obter(url, timeout=0):
        pedidos.append(url)
        if isinstance(resposta.get("_erro"), Exception):
            raise resposta["_erro"]
        return dict(resposta)

    monkeypatch.setenv("JARVIS_LOOK_TOKEN", TOKEN)
    monkeypatch.setattr(lk, "_obter_json", obter)
    return SimpleNamespace(pedidos=pedidos, resposta=resposta)


def _q(url):
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


# ------------------------------------------------------------- o pedido
def test_pede_com_token_e_agenda_codificada(servico):
    assert lk.secao("aulas das 08:30 às 13:00; 15:00 ligar pro João") == f"👔 Look do dia\n{LOOK}"
    url = servico.pedidos[0]
    assert url.startswith("https://guarda-roupa-ia.vercel.app/api/look?")
    assert _q(url) == {"token": TOKEN, "agenda": "aulas das 08:30 às 13:00; 15:00 ligar pro João"}
    assert " " not in url, "a agenda vai codificada para URL"


def test_outra_cidade_e_outra_opcao(servico):
    lk.secao("dia comum", lat=38.7223, lon=-9.1393, force=True)
    q = _q(servico.pedidos[0])
    assert (q["lat"], q["lon"], q["force"]) == ("38.7223", "-9.1393", "1")


def test_sem_token_nao_ha_secao(servico, monkeypatch):
    monkeypatch.delenv("JARVIS_LOOK_TOKEN")
    assert lk.secao("dia comum") == ""
    assert servico.pedidos == []


# ------------------------------------------------------------ a resposta
def test_ok_false_vai_numa_linha(servico):
    servico.resposta.clear()
    servico.resposta.update(ok=False, message="👔 Ainda não há roupas cadastradas no app\n"
                                              "Guarda-Roupa — abra o app.")
    assert lk.secao("dia comum") == ("👔 Ainda não há roupas cadastradas no app "
                                     "Guarda-Roupa — abra o app.")


def test_ok_false_com_error(servico):
    servico.resposta.clear()
    servico.resposta.update(ok=False, error="token inválido")
    assert lk.secao("dia comum") == "👔 Look do dia: token inválido"


def test_servico_fora_do_ar_nao_mostra_o_token(servico):
    servico.resposta["_erro"] = OSError(f"falhou https://x/api/look?token={TOKEN}")
    texto = lk.secao("dia comum")
    assert texto.startswith("👔 Look do dia: não consegui falar com o Guarda-Roupa")
    assert TOKEN not in texto


def test_nunca_inventa_um_look(servico):
    servico.resposta.clear()
    servico.resposta.update(ok=True, message="")
    assert lk.secao("dia comum") == "👔 Look do dia: o Guarda-Roupa não mandou look hoje."


# -------------------------------------------------------------- a agenda
def test_agenda_vazia_e_dia_comum(monkeypatch):
    from core import horario

    monkeypatch.setattr(horario, "carregar", lambda: None)
    assert lk.resumo_da_agenda(datetime(2026, 11, 7, 7, 30)) == "dia comum"


def test_agenda_com_aulas_e_lembretes():
    sexta = datetime(2026, 10, 23, 7, 30)                  # há aulas no horário real
    texto = lk.resumo_da_agenda(sexta, [("15:00", "ligar pro João"), ("18:00", "treino")])
    assert texto.startswith("aulas das ")
    assert texto.endswith("; 15:00 ligar pro João; 18:00 treino")


# ------------------------------------------------- dentro do bom dia
def test_bom_dia_traz_o_look_antes_das_manchetes(servico, rede):  # noqa: F811
    from core import horario

    agora = DOMINGO_8H.astimezone()

    class _Agendador:
        def listar(self, estado=None):
            return [SimpleNamespace(pergunta="lembrete: ligar pro João",
                                    proxima=agora.replace(hour=15).timestamp())]

    texto = montar_mensagem(_cfg(), SimpleNamespace(agendador=_Agendador()), agora, "Tiago")
    blocos = texto.split("\n\n")
    assert blocos[2] == "⏰ Para hoje:\n• 15:00 ligar pro João"
    assert blocos[3] == f"👔 Look do dia\n{LOOK}"
    assert blocos[4].startswith("📰 Manchetes:")
    assert _q(servico.pedidos[0])["agenda"].endswith("15:00 ligar pro João")
    assert horario  # o domingo não tem aulas: a agenda é só o lembrete


def test_bom_dia_sem_token_fica_como_era(rede):  # noqa: F811
    texto = montar_mensagem(_cfg(), None, DOMINGO_8H, nome="Tiago")
    assert "Look do dia" not in texto and "👔" not in texto


# ================================================ a PERGUNTA falada (07/11)
COMPLETO = {
    "ok": True, "cached": False, "title": "Elegância ao Ar Livre",
    "weather": {"temp": 22, "min": 14, "max": 22, "cond": "nublado (possibilidade de chuva 88%)"},
    "pieces": [{"name": "Camisa de linho bege", "where": "Cabideiro superior"},
               {"name": "Calça jeans clara", "where": "Prateleira baixa"},
               {"name": "Jaqueta corta-vento bege", "where": "Gaveta"}],
    "why": "Um parágrafo longo que não se lê em voz alta.",
    "tip": "Leve um guarda-chuva.", "missing": "Um calçado impermeável.",
    "message": "👔 Look de hoje …",
}


@pytest.mark.parametrize("fala,evento,outra", [
    ("Jarvis, que roupa eu visto hoje?", "", False),
    ("o que eu visto para o jantar com o cliente?", "para o jantar com o cliente", False),
    ("que roupa uso pro casamento da Ana?", "pro casamento da Ana", False),
    ("o que vestir hoje à noite?", "à noite", False),
    ("como me visto para a entrevista amanhã?", "para a entrevista amanhã", False),
    ("qual é a melhor roupa para o treino?", "para o treino", False),
    ("me dá um look para a festa", "para a festa", False),
    ("qual o look do dia?", "", False),
    ("Jarvis, outro look", "", True),
    ("me dá outra roupa para o jantar", "para o jantar", True),
    ("roupa para o aniversário do pai", "para o aniversário do pai", False),
])
def test_detecta_a_pergunta_da_roupa(fala, evento, outra):
    d = lk.detectar(fala)
    assert d is not None, fala
    assert (d["evento"], d["outra"]) == (evento, outra)


@pytest.mark.parametrize("fala", [
    "lava a roupa amanhã", "tenho de estender a roupa", "compra uma roupa nova",
    "a máquina da roupa acabou", "o que é um outfit?", "que horas são?",
    "o que eu uso para limpar o ecrã?", "como está o tempo?", "abre o YouTube",
])
def test_nao_e_pergunta_de_roupa(fala):
    assert lk.detectar(fala) is None


def test_cidade_so_com_maiuscula():
    assert lk.detectar("que roupa levo para Lisboa?")["cidade"] == "Lisboa"
    assert lk.detectar("o que visto em Braga amanhã?")["cidade"] == "Braga"
    assert lk.detectar("que roupa uso em casa?")["cidade"] == ""


def test_com_evento_pede_look_novo(servico):
    servico.resposta.clear()
    servico.resposta.update(COMPLETO)
    texto = lk.responder(lk.detectar("o que eu visto para o casamento à tarde?"))
    q = _q(servico.pedidos[0])
    assert q["agenda"] == "para o casamento à tarde" and q["force"] == "1"
    assert texto == ("Sugiro camisa de linho bege, no cabideiro superior; calça jeans clara, "
                     "na prateleira baixa e jaqueta corta-vento bege, na gaveta. "
                     "Estão 22 graus, nublado, possibilidade de chuva 88%. "
                     "Leve um guarda-chuva. Faltou no guarda-roupa: um calçado impermeável.")
    assert "parágrafo" not in texto


def test_sem_evento_e_o_look_de_hoje_com_a_agenda(servico, monkeypatch):
    from core import horario

    monkeypatch.setattr(horario, "carregar", lambda: None)
    servico.resposta.clear()
    servico.resposta.update(COMPLETO)
    lk.responder(lk.detectar("que roupa eu visto hoje?"), None, datetime(2026, 11, 7, 9, 0))
    q = _q(servico.pedidos[0])
    assert q["agenda"] == "dia comum" and "force" not in q, "o look já escolhido hoje"


def test_outro_look_forca(servico):
    lk.responder(lk.detectar("Jarvis, outro look"), None, datetime(2026, 11, 7, 9, 0))
    assert _q(servico.pedidos[0])["force"] == "1"


def test_outra_cidade_vai_com_lat_lon(servico, monkeypatch):
    from core import info_agora

    monkeypatch.setattr(info_agora, "_geocodificar", lambda c: ("Lisboa", 38.72, -9.14))
    lk.responder(lk.detectar("que roupa levo para Lisboa?"))
    q = _q(servico.pedidos[0])
    assert (q["lat"], q["lon"]) == ("38.7200", "-9.1400")


def test_falhas_viram_frase(servico, monkeypatch):
    servico.resposta.clear()
    servico.resposta.update(ok=False, message="👔 Ainda não há roupas\ncadastradas.")
    assert lk.responder({"evento": "", "cidade": "", "outra": True}) == \
        "👔 Ainda não há roupas cadastradas."
    servico.resposta["_erro"] = OSError("fora")
    assert lk.responder({"evento": "", "cidade": "", "outra": True}).startswith(
        "Não consegui falar com o Guarda-Roupa")
    monkeypatch.delenv("JARVIS_LOOK_TOKEN")
    assert "JARVIS_LOOK_TOKEN" in lk.responder({"evento": "", "cidade": "", "outra": True})


def test_na_vps_pelo_info_agora(servico):
    from core import info_agora

    servico.resposta.clear()
    servico.resposta.update(COMPLETO)
    pedido = info_agora.detectar("Jarvis, o que eu visto para as aulas?")
    assert pedido[0] == "look", "a roupa ganha das aulas"
    assert info_agora.responder(pedido).startswith("Sugiro camisa de linho bege")
    assert info_agora.detectar("vai chover amanhã?")[0] == "tempo"


def test_no_pc_sem_o_modelo(servico, tmp_path):
    from tests.test_voice import montar_assistente

    servico.resposta.clear()
    servico.resposta.update(COMPLETO)
    a = montar_assistente(tmp_path, "resposta do modelo", com_contexto=False)
    eventos = list(a.ask("Jarvis, o que eu visto para o jantar?"))
    frases = [e.text for e in eventos if e.kind == "sentence"]
    assert frases[0] == "Deixa eu ver o seu guarda-roupa."
    assert any("camisa de linho bege" in f for f in frases)
    assert not a.llm.completou, "a roupa não passa pelo modelo"
