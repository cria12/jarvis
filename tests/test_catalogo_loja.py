"""Apps da Microsoft Store no catálogo (23/10: "abre o Spotify" falhava —
o Spotify do Tiago é o da Loja, sem atalho .lnk no Menu Iniciar)."""
from __future__ import annotations

import adapters.catalogo as cat


def test_apps_da_loja_entram_no_catalogo_e_abrem_pelo_appsfolder(tmp_path, monkeypatch):
    monkeypatch.setattr(cat, "_PLATAFORMA", "win32")
    monkeypatch.setattr(cat, "_atalhos_do_menu_iniciar", lambda: [])
    monkeypatch.setattr(cat, "_apps_da_loja", lambda *a, **k: [
        ("Spotify", "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"),
        ("WhatsApp", "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App")])
    c = cat.Catalogo(tmp_path / "catalogo.db")
    c.descobrir_apps()
    f = c.resolver("spotify")
    assert f is not None and f.nome == "Spotify"
    assert f.executavel == r"shell:AppsFolder\SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"
    assert c.resolver("whatsapp").executavel.startswith(r"shell:AppsFolder\5319275A")


def test_a_descoberta_repetida_nao_duplica(tmp_path, monkeypatch):
    monkeypatch.setattr(cat, "_PLATAFORMA", "win32")
    monkeypatch.setattr(cat, "_atalhos_do_menu_iniciar", lambda: [])
    monkeypatch.setattr(cat, "_apps_da_loja", lambda *a, **k: [("Spotify", "S.M_1!Spotify")])
    c = cat.Catalogo(tmp_path / "catalogo.db")
    c.descobrir_apps()
    total = c.total()
    c.descobrir_apps()
    assert c.total() == total
