"""Definições do painel (core/definicoes.py e /api/definicoes).

Tudo em tmp_path: um config.yaml de teste, com comentários, e a sobreposição
ao lado dele (tmp_path/data/definicoes.yaml). O config.yaml do projeto nunca
é lido nem escrito, e nenhuma pílula ou tecla real nasce.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from core import definicoes
from core.config import load_config

LOCAL = {"host": "127.0.0.1:8765"}
JSON = {"host": "127.0.0.1:8765", "content-type": "application/json"}

CONFIG = """\
# config de teste — os comentários têm de sobreviver
paths:
  documents: {tmp}/docs
  vectordb: {tmp}/vectordb
  models: {tmp}/models
  database: {tmp}/jarvis.db
llm:
  model: qwen3:8b   # comentário na mesma linha
embeddings:
  model: e5
  dim: 8
reranker:
  model: jina
retrieval:
  habilitado: false
audio:
  habilitado: true
pilula:
  cor_pilula: "#000000"   # preto
  acessorio: ""
palmas:
  sensibilidade: 0.5
atalhos:
  nivel: limpo
  dicionario:
    jarvis: JARVIS
"""


@pytest.fixture
def cfg_teste(tmp_path):
    caminho = tmp_path / "config.yaml"
    caminho.write_text(CONFIG.format(tmp=tmp_path.as_posix()), encoding="utf-8")
    return caminho


@pytest.fixture
def app_teste(cfg_teste, monkeypatch):
    from interfaces import app as app_mod

    cfg = load_config(cfg_teste)
    monkeypatch.setattr(app_mod, "_cfg", cfg)
    monkeypatch.setattr(app_mod, "_loop_voz", None)
    monkeypatch.setattr(app_mod, "_pilula", None)
    monkeypatch.setattr(app_mod, "_porta_pilula", None)
    monkeypatch.setenv("JARVIS_TOKEN", "token-de-teste")
    http = TestClient(app_mod.app, client=("127.0.0.1", 50000))
    return http, app_mod, cfg


# ------------------------------------------------------------ validar
def test_valida_com_os_modelos_do_config():
    mud, erros = definicoes.validar({
        "pilula": {"cor_pilula": "#12345g", "acessorio": "Oculos", "posicao": "lado"},
        "atalhos": {"comando": "f13", "nivel": "polido",
                    "dicionario": {"chat gpt": "ChatGPT", "  ": ""}},
        "palmas": {"sensibilidade": 1.5},
        "ferramentas": {"comandos": []},
    })
    assert mud == {"pilula": {"acessorio": "oculos"},
                   "atalhos": {"comando": "f13", "nivel": "polido",
                               "dicionario": {"chat gpt": "ChatGPT"}}}
    assert "#RRGGBB" in erros["pilula.cor_pilula"]
    assert "pilula.posicao" in erros and "palmas.sensibilidade" in erros
    # Lista fechada: o painel nunca escreve comandos nem ferramentas.
    assert erros["ferramentas.comandos"].startswith("não é uma definição")


def test_tipos_errados_sao_recusados_e_nao_convertidos():
    _mud, erros = definicoes.validar({"pilula": {"habilitada": "sim"},
                                      "historico": {"retencao_dias": 2.5},
                                      "atalhos": {"snippets": ["a"]}})
    assert set(erros) == {"pilula.habilitada", "historico.retencao_dias", "atalhos.snippets"}


# ---------------------------------------------------- sobreposição
def test_sobreposicao_vale_por_cima_do_yaml_e_regista_o_que_aplicou(cfg_teste, tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "definicoes.yaml").write_text(yaml.safe_dump({
        "pilula": {"cor_olhos": "#FF0000", "posicao": "nada"},
        "historico": {"retencao_dias": 30},
        "ferramentas": {"comandos": {"lista": []}},
    }), encoding="utf-8")
    cfg = load_config(cfg_teste)
    assert cfg.pilula.cor_olhos == "#FF0000"
    assert cfg.pilula.posicao == "topo"              # o valor mau não entra…
    assert cfg.historico.retencao_dias == 30
    assert "pilula.cor_olhos" in cfg.definicoes_aplicadas
    # …mas fica escrito, em vez de cair calado para o config.yaml
    assert any(a.startswith("ignorado: pilula.posicao") for a in cfg.definicoes_aplicadas)
    assert any("ferramentas.comandos" in a for a in cfg.definicoes_aplicadas)
    assert cfg.arquivo == str(cfg_teste.resolve())


def test_sobreposicao_ilegivel_nao_impede_o_arranque(cfg_teste, tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "definicoes.yaml").write_text("pilula: [nao: fecha", encoding="utf-8")
    cfg = load_config(cfg_teste)
    assert cfg.pilula.cor_pilula == "#000000"
    assert cfg.definicoes_aplicadas[0].startswith("ignorado: definicoes.yaml ilegível")


def test_sem_sobreposicao_nada_muda(cfg_teste):
    cfg = load_config(cfg_teste)
    assert cfg.definicoes_aplicadas == []


# ------------------------------------------------------------- a API
def test_get_mostra_valores_campos_e_sobrepostos(app_teste):
    http, _app, _cfg = app_teste
    d = http.get("/api/definicoes", headers=LOCAL).json()
    assert d["ok"] and d["valores"]["pilula"]["cor_pilula"] == "#000000"
    assert d["valores"]["atalhos"]["dicionario"] == {"jarvis": "JARVIS"}
    assert "ctrl_direito" in d["campos"]["atalhos"]["comando"]["opcoes"]
    assert d["sobrepostos"] == [] and d["palavra_ativacao"] == "Jarvis"


def test_gravar_escreve_a_sobreposicao_e_nao_toca_no_config_yaml(app_teste, cfg_teste, tmp_path):
    http, _app, cfg = app_teste
    antes = cfg_teste.read_bytes()
    atalhos_vivos = cfg.atalhos
    r = http.post("/api/definicoes", headers=JSON, json={"mudar": {
        "atalhos": {"nivel": "polido", "snippets": {"meu email": "tiago@exemplo.pt"}},
        "historico": {"retencao_dias": 90}}})
    d = r.json()
    assert r.status_code == 200 and d["ok"], d
    assert cfg_teste.read_bytes() == antes                 # comentários intactos
    gravado = yaml.safe_load((tmp_path / "data" / "definicoes.yaml").read_text(encoding="utf-8"))
    assert gravado == {"atalhos": {"nivel": "polido",
                                   "snippets": {"meu email": "tiago@exemplo.pt"}},
                       "historico": {"retencao_dias": 90}}
    # A quente e NO SÍTIO: quem guardou cfg.atalhos (o ditado) vê o novo.
    assert cfg.atalhos is atalhos_vivos and atalhos_vivos.nivel == "polido"
    assert cfg.historico.retencao_dias == 90
    assert set(d["aplicado"]) == {"atalhos.nivel", "atalhos.snippets", "historico.retencao_dias"}
    assert d["reiniciar"] == []
    assert "atalhos.nivel" in d["sobrepostos"]
    # E sobrevive a um "reinício": o próximo load_config lê o mesmo.
    assert load_config(cfg_teste).atalhos.snippets == {"meu email": "tiago@exemplo.pt"}


def test_um_erro_nao_grava_nada(app_teste, tmp_path):
    http, _app, cfg = app_teste
    r = http.post("/api/definicoes", headers=JSON, json={"mudar": {
        "pilula": {"cor_olhos": "#00FF00", "cor_pilula": "vermelho"}}})
    assert r.status_code == 422
    assert "pilula.cor_pilula" in r.json()["erros"]
    assert not (tmp_path / "data" / "definicoes.yaml").exists()
    assert cfg.pilula.cor_olhos == "#FFFFFF"


def test_repor_volta_ao_config_yaml(app_teste, tmp_path):
    http, _app, cfg = app_teste
    http.post("/api/definicoes", headers=JSON,
              json={"mudar": {"palmas": {"sensibilidade": 0.8, "habilitado": False}}})
    assert cfg.palmas.sensibilidade == 0.8
    d = http.post("/api/definicoes", headers=JSON, json={"repor": ["palmas.sensibilidade"]}).json()
    assert d["ok"] and cfg.palmas.sensibilidade == 0.5
    assert d["sobrepostos"] == ["palmas.habilitado"]
    gravado = yaml.safe_load((tmp_path / "data" / "definicoes.yaml").read_text(encoding="utf-8"))
    assert gravado == {"palmas": {"habilitado": False}}


def test_de_fora_sem_token_e_recusado(app_teste, tmp_path):
    http, app_mod, _cfg = app_teste
    de_fora = TestClient(app_mod.app)                 # chega como "testclient"
    r = de_fora.post("/api/definicoes", headers={"content-type": "application/json"},
                     json={"mudar": {"pilula": {"cor_olhos": "#00FF00"}}})
    assert r.status_code == 401
    assert de_fora.get("/api/definicoes").status_code == 401
    assert not (tmp_path / "data" / "definicoes.yaml").exists()
    com_token = de_fora.post("/api/definicoes", json={"mudar": {"palmas": {"sensibilidade": 0.6}}},
                             headers={"x-jarvis-token": "token-de-teste"})
    assert com_token.status_code == 200 and com_token.json()["ok"]


def test_outro_site_no_navegador_e_recusado(app_teste, tmp_path):
    http, _app, _cfg = app_teste
    r = http.post("/api/definicoes", json={"mudar": {"palmas": {"sensibilidade": 0.6}}},
                  headers={**JSON, "origin": "http://evil.example"})
    assert r.status_code == 403
    # Um formulário (POST "simples", sem pré-verificação CORS) não é lido.
    r = http.post("/api/definicoes", content=b'{"mudar":{}}',
                  headers={**LOCAL, "content-type": "text/plain"})
    assert r.status_code == 415
    assert not (tmp_path / "data" / "definicoes.yaml").exists()


def test_pilula_reabre_com_as_cores_novas(app_teste, monkeypatch):
    http, app_mod, cfg = app_teste
    from interfaces import pilula

    velha = SimpleNamespace(pid=1, poll=lambda: None)
    parados, lancados = [], []
    monkeypatch.setattr(app_mod, "_pilula", velha)
    monkeypatch.setattr(app_mod, "_porta_pilula", 8765)
    monkeypatch.setattr(pilula, "parar", lambda p: parados.append(p))
    monkeypatch.setattr(pilula, "lancar", lambda c, porta: lancados.append(
        (c.pilula.cor_pilula, porta)) or None)
    d = http.post("/api/definicoes", headers=JSON,
                  json={"mudar": {"pilula": {"cor_pilula": "#223344"}}}).json()
    assert parados == [velha] and lancados == [("#223344", 8765)]
    assert d["aplicado"] == ["pilula.cor_pilula"] and d["reiniciar"] == []


def test_sem_pilula_lancada_por_este_servidor_diz_que_pede_reinicio(app_teste):
    http, _app, cfg = app_teste
    d = http.post("/api/definicoes", headers=JSON,
                  json={"mudar": {"pilula": {"acessorio": "laco"}}}).json()
    assert d["ok"] and d["reiniciar"] == ["pilula.acessorio"]
    assert cfg.pilula.acessorio == "laco"         # o valor vivo já é o novo


def test_teclas_e_palmas_recriadas_a_quente(app_teste, monkeypatch):
    http, app_mod, cfg = app_teste
    import adapters.atalhos as at

    criadas = []
    monkeypatch.setattr(at, "criar_atalhos", lambda c, emitir=None, ao_comecar=None:
                        criadas.append(c.atalhos.comando) or "atalhos-novos")
    loop = SimpleNamespace(atalhos="velhos", palmas="velhas", _emitir=lambda e: None,
                           _atalho_comecou=lambda m: True, turno_ha_s=lambda: 0.0)
    monkeypatch.setattr(app_mod, "_loop_voz", loop)
    d = http.post("/api/definicoes", headers=JSON, json={"mudar": {
        "atalhos": {"comando": "f13"}, "palmas": {"sensibilidade": 0.3}}}).json()
    assert d["ok"] and d["reiniciar"] == []
    assert criadas == ["f13"] and loop.atalhos == "atalhos-novos"
    assert loop.palmas is not None and loop.palmas != "velhas"


def test_teclas_trocadas_a_meio_do_quadro_nao_derrubam_o_laco():
    """O painel pode pôr loop.atalhos a None entre duas leituras: o laço lê-o
    uma vez por quadro, senão um AttributeError matava o microfone."""
    from interfaces.voice_loop import VoiceLoop

    loop = VoiceLoop.__new__(VoiceLoop)
    loop._mudo = False

    class _Atalhos:
        ocupado = True

        def passo(self, frame, mudo):
            loop.atalhos = None          # as definições desligaram as teclas
            return None

    loop.atalhos = _Atalhos()
    assert loop._passo_atalhos(b"\0\0") is True
    assert loop._passo_atalhos(b"\0\0") is False


def test_pagina_definicoes_e_link_no_painel(app_teste):
    http, _app, _cfg = app_teste
    pagina = http.get("/definicoes", headers=LOCAL)
    assert pagina.status_code == 200 and "/api/definicoes" in pagina.text
    assert "/api/verificacao" in pagina.text
    assert 'href="/definicoes"' in http.get("/", headers=LOCAL).text
