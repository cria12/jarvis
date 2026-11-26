"""A página do iPhone mostra o URL público no servidor e jarvis.local no PC."""
from __future__ import annotations

from core import remoto
from interfaces.pagina_celular import montar


def _limpar(monkeypatch):
    monkeypatch.delenv("JARVIS_URL_PUBLICO", raising=False)
    monkeypatch.delenv("JARVIS_AUDIO", raising=False)


def test_pc_continua_com_jarvis_local(monkeypatch):
    _limpar(monkeypatch)
    assert remoto.url_publica() == ""
    html = montar("192.168.1.5", 8765, "T", [], nome_rede="jarvis.local")
    assert "http://jarvis.local:8765/api/falar" in html
    assert "http://jarvis.local:8765/api/casa" in html


def test_modo_servidor_usa_dominio_publico(monkeypatch):
    _limpar(monkeypatch)
    monkeypatch.setenv("JARVIS_AUDIO", "0")
    html = montar("172.18.0.3", 8765, "T", [], nome_rede="jarvis.local")
    assert "https://jarvis.example.com/api/falar" in html
    assert "https://jarvis.example.com/api/casa" in html
    assert "jarvis.local" not in html


def test_variavel_explicita_vence_e_perde_a_barra_final(monkeypatch):
    _limpar(monkeypatch)
    monkeypatch.setenv("JARVIS_URL_PUBLICO", "https://outro.exemplo.com/")
    assert remoto.url_publica() == "https://outro.exemplo.com"
    html = montar("10.0.0.2", 8765, "T", [], nome_rede="jarvis.local")
    assert "https://outro.exemplo.com/api/falar" in html
    assert "jarvis.local" not in html


# ------------------------------------------------ estado real (config.yaml)
def test_servidor_explicito_vence_a_variavel(monkeypatch):
    """Config com áudio desligado e SEM env: é a VPS, e o URL é o público."""
    _limpar(monkeypatch)
    assert remoto.url_publica(True) == remoto.URL_PUBLICO_PADRAO
    assert remoto.url_publica(False) == ""
    # a env diz servidor, mas a config (estado real) diz PC: manda a config
    monkeypatch.setenv("JARVIS_AUDIO", "0")
    assert remoto.url_publica(False) == ""


def test_url_explicita_vence_o_estado_servidor(monkeypatch):
    _limpar(monkeypatch)
    monkeypatch.setenv("JARVIS_URL_PUBLICO", "https://outro.exemplo.com")
    assert remoto.url_publica(False) == "https://outro.exemplo.com"
    assert remoto.url_publica(True) == "https://outro.exemplo.com"


def test_pagina_com_servidor_true_sem_env(monkeypatch):
    _limpar(monkeypatch)
    html = montar("172.18.0.3", 8765, "T", [], nome_rede="jarvis.local",
                  servidor=True)
    assert "https://jarvis.example.com/api/falar" in html
    assert "jarvis.local" not in html


# ------------------------------------------------------- comando `celular`
def _rodar_celular(monkeypatch, tmp_path, audio_habilitado, ips):
    from types import SimpleNamespace

    from typer.testing import CliRunner

    from interfaces import cli

    cfg = SimpleNamespace(
        paths=SimpleNamespace(database=tmp_path / "db" / "x.db"),
        audio=SimpleNamespace(habilitado=audio_habilitado))
    (tmp_path / "db").mkdir()
    monkeypatch.setattr(cli, "load_config", lambda _c=None: cfg)
    monkeypatch.setattr(cli, "_registro",
                        lambda _c: SimpleNamespace(para_json=lambda: []))
    monkeypatch.setattr(remoto, "enderecos_lan", lambda: ips)
    monkeypatch.setattr(remoto, "endereco_tailscale", lambda: {})
    return CliRunner().invoke(cli.app, ["celular"])


def test_celular_servidor_sem_lan_mostra_url_publica(monkeypatch, tmp_path):
    _limpar(monkeypatch)
    r = _rodar_celular(monkeypatch, tmp_path, False, [])
    assert r.exit_code == 0, r.output
    assert "jarvis.example.com/api/falar" in r.output
    assert "em rede nenhuma" not in r.output


def test_celular_pc_sem_lan_continua_a_falhar(monkeypatch, tmp_path):
    _limpar(monkeypatch)
    r = _rodar_celular(monkeypatch, tmp_path, True, [])
    assert r.exit_code == 1
    assert "em rede nenhuma" in r.output


def test_celular_pc_normal_inalterado(monkeypatch, tmp_path):
    _limpar(monkeypatch)
    r = _rodar_celular(monkeypatch, tmp_path, True, ["192.168.1.5"])
    assert r.exit_code == 0, r.output
    assert "jarvis.local:8765/api/falar" in r.output
    assert "exemplo" not in r.output
