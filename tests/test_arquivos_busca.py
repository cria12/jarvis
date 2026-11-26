# -*- coding: utf-8 -*-
"""Busca de arquivos: as falhas que passavam caladas.

Todas as três devolviam uma resposta plausível — ou um "não achei" que
parecia verdade — e por isso nenhuma se denunciava sozinha.
"""
from __future__ import annotations

import subprocess

import pytest

from adapters import arquivos
from core.tools import _nada_encontrado, detectar_arquivo_ou_tela


class _Espiao:
    """Captura o script PowerShell que seria executado, sem executar."""

    def __init__(self):
        self.script = ""
        self.sql = ""

    def __call__(self, cmd, **kw):
        self.script = cmd[-1]
        self.sql = (kw.get("env") or {}).get(arquivos.VARIAVEL_SQL, "")

        class R:
            stdout = ""
            stderr = ""
        return R()


@pytest.fixture
def espiao(monkeypatch):
    e = _Espiao()
    monkeypatch.setattr(subprocess, "run", e)
    monkeypatch.setattr(arquivos.sys, "platform", "win32")
    return e


def test_pastas_de_lixo_saem_dentro_da_consulta(espiao):
    """Filtrar só em Python, depois de pedir os N mais recentes, deixava a
    busca vazia: os 32 CSVs mais novos eram dados de teste do numpy no .venv."""
    arquivos.buscar("", raizes=["C:/Users/User/Downloads"], extensoes=[".csv"])
    for pasta in (".venv", "site-packages", "node_modules", "AppData"):
        assert f"NOT System.ItemUrl LIKE '%/{pasta}/%'" in espiao.sql


def test_so_tipo_e_data_nao_exige_nome(espiao):
    """"acha o PDF de ontem" não tem nome nenhum. Exigir "pdf" no NOME do
    arquivo não achava nada."""
    arquivos.buscar("", raizes=["C:/x"], extensoes=[".pdf"], dias=2)
    assert "System.ItemNameDisplay" not in espiao.sql.split("WHERE", 1)[1]
    assert "FileExtension='.pdf'" in espiao.sql


def test_saida_do_powershell_em_utf8(espiao):
    """Sem isto, "Cópia de Plano.xlsx" chegava como "C\ufffdpia" — lido pela Siri."""
    arquivos.buscar("plano", raizes=["C:/x"])
    assert "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8" in espiao.script


@pytest.mark.parametrize("termo", [
    "x'); Start-Process calc; ('",
    "x’); Start-Process calc; (’",       # aspa curva: o PowerShell a aceita
    "x`\"; iex 'calc'",
])
def test_termo_malicioso_nunca_entra_no_script(espiao, termo):
    """O script do PowerShell é FIXO; a consulta vai por variável de
    ambiente. Nenhum pedaço do termo pode aparecer no código executado."""
    arquivos.buscar(termo, raizes=["C:/x"])
    assert "calc" not in espiao.script
    assert "$env:" + arquivos.VARIAVEL_SQL in espiao.script
    # E dentro do SQL, as aspas foram neutralizadas: o termo não fecha a string.
    assert "calc" in espiao.sql
    argumento = espiao.sql.split("FREETEXT('", 1)[1].split("'))", 1)[0]
    assert "calc" in argumento
    assert not any(aspa in argumento for aspa in ("'", "’", "`", '"'))


def test_extensao_do_modelo_so_passa_se_for_extensao(espiao):
    """As extensões vêm do modelo, que pode ter lido um texto malicioso."""
    arquivos.buscar("", raizes=["C:/x"],
                    extensoes=["pdf", ".XLSX", "pdf') OR (1=1", "a" * 30])
    assert "FileExtension='.pdf'" in espiao.sql
    assert "FileExtension='.xlsx'" in espiao.sql
    assert "1=1" not in espiao.sql and "aaaaaaaaaaaa" not in espiao.sql


def test_sem_termo_e_sem_filtro_nao_busca(espiao):
    assert arquivos.buscar("", raizes=["C:/x"]) == []
    assert espiao.script == ""


@pytest.mark.parametrize("frase,dias", [
    ("acha o pdf desta semana", 7), ("acha o pdf dessa semana", 7),
    ("acha o pdf da última semana", 7), ("acha o pdf deste mês", 31),
    ("acha o pdf de ontem", 2), ("acha o pdf de hoje", 1),
])
def test_vocabulario_do_tempo(frase, dias):
    """"desta semana" faltava e a data era ignorada em silêncio: devolvia o
    PDF mais recente, que parecia a resposta certa."""
    nome, args = detectar_arquivo_ou_tela(frase, _cfg())
    assert args.get("dias") == dias
    assert args["termo"] == "", "o tipo não pode virar termo de nome"
    assert args["extensoes"] == [".pdf"]


def _cfg():
    from core.config import FerramentasCfg
    return FerramentasCfg()


@pytest.mark.parametrize("args,esperado", [
    (("", 7, [".pdf"]), "não achei nenhum PDF desta semana nas suas pastas"),
    (("", None, [".xlsx"]), "não achei nenhuma planilha nas suas pastas"),
    (("contrato", None, None), "não achei nenhum arquivo com 'contrato' nas suas pastas"),
])
def test_nao_achei_diz_o_que_se_procurou(args, esperado):
    assert _nada_encontrado(*args) == esperado


def test_nome_com_underscore_chega_legivel(tmp_path):
    """"Guia_Atalhos.pdf" chegava à Siri como "GuiaAtalhos.pdf": o limpador de
    fala apagava os underscores como se fossem itálico de markdown."""
    from core.generator import limpar_para_fala
    from tests.test_voice import montar_assistente

    a = montar_assistente(tmp_path, "x")

    class F:
        def executar(self, nome, argumentos):
            return {"ok": True, "tipo": "arquivos", "fontes": [], "arquivos": [
                {"nome": "Guia_Atalhos_e_Teclado.pdf", "pasta": "C:/Users/User/Downloads"}]}

    a.ferramentas = F()
    a.modo_rapido = True
    final = [e for e in a.ask("acha o pdf deste mês") if e.kind == "done"][-1]
    assert "Guia Atalhos e Teclado.pdf" in limpar_para_fala(final.text)
