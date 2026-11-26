# -*- coding: utf-8 -*-
"""Memória permanente: fatos, histórico e os comandos de voz que a operam.

O que estes testes protegem, em uma frase: o assistente só guarda o que
mandaram guardar, e nunca confunde "procura o contrato" (arquivo) com
"procura no histórico" (conversa).
"""
import sqlite3
import time

import pytest

from core.memoria_permanente import MemoriaPermanente
from core.tools import detectar_memoria


@pytest.fixture
def mem(tmp_path):
    return MemoriaPermanente(tmp_path / "j.db")


# ------------------------------------------------------------------ fatos
def test_fato_guardado_volta_na_listagem(mem):
    f = mem.lembrar("meu editor preferido é o VS Code")
    assert f is not None
    assert [x.texto for x in mem.listar()] == ["meu editor preferido é o VS Code"]


def test_fato_curto_demais_e_recusado(mem):
    assert mem.lembrar("ok") is None
    assert mem.listar() == []


def test_o_mesmo_fato_dito_duas_vezes_nao_duplica(mem):
    a = mem.lembrar("trabalho com automação")
    b = mem.lembrar("Trabalho com automação")   # maiúscula não cria outro
    assert a.id == b.id
    assert len(mem.listar()) == 1


def test_esquecer_por_trecho_apaga_o_que_casa(mem):
    mem.lembrar("meu editor é o VS Code")
    mem.lembrar("moro em São Paulo")
    assert mem.esquecer_por_texto("VS Code") == 1
    assert [f.texto for f in mem.listar()] == ["moro em São Paulo"]


def test_esquecer_trecho_curto_nao_varre_o_banco(mem):
    """Um trecho de duas letras casaria com quase tudo. Não pode apagar nada."""
    mem.lembrar("meu editor é o VS Code")
    assert mem.esquecer_por_texto("me") == 0
    assert len(mem.listar()) == 1


def test_so_os_fatos_relevantes_entram_no_prompt(mem):
    mem.lembrar("meu editor preferido é o VS Code")
    mem.lembrar("meu time é o Palmeiras")
    bloco = mem.bloco_para_prompt("qual editor eu devo usar para Python?")
    assert "VS Code" in bloco
    assert "Palmeiras" not in bloco


def test_pergunta_sem_relacao_nao_injeta_nada(mem):
    mem.lembrar("meu time é o Palmeiras")
    assert mem.bloco_para_prompt("que horas são?") == ""


def test_uso_de_um_fato_e_contabilizado(mem):
    mem.lembrar("meu editor preferido é o VS Code")
    mem.bloco_para_prompt("qual editor eu uso?")
    assert mem.listar()[0].usos == 1


# -------------------------------------------------------------- histórico
def _semear_turnos(db_path, linhas):
    """Cria a tabela de turnos como a memória de conversa faz."""
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE IF NOT EXISTS turns ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, "
                "role TEXT, content TEXT, created_at REAL)")
    con.executemany("INSERT INTO turns (session_id, role, content, created_at) "
                    "VALUES ('s1',?,?,?)",
                    [(p, c, time.time()) for p, c in linhas])
    con.commit()
    con.close()


def test_busca_no_historico_acha_o_que_foi_dito(tmp_path):
    db = tmp_path / "j.db"
    _semear_turnos(db, [("user", "me fala sobre o Ollama"),
                        ("assistant", "o Ollama roda modelos locais"),
                        ("user", "e o prazo do aviso prévio?")])
    achados = MemoriaPermanente(db).procurar("Ollama")
    assert len(achados) == 2
    assert all("Ollama" in o.conteudo for o in achados)


def test_historico_vazio_nao_quebra(mem):
    """Sem tabela de turnos ainda — o banco é novo. Devolve lista vazia."""
    assert mem.procurar("qualquer coisa") == []
    assert mem.estatisticas()["turnos"] == 0


def test_termo_de_uma_letra_nao_e_busca(tmp_path):
    db = tmp_path / "j.db"
    _semear_turnos(db, [("user", "abre o Chrome")])
    assert MemoriaPermanente(db).procurar("a") == []


# --------------------------------------------------------- comandos de voz
@pytest.mark.parametrize("frase,acao", [
    ("Jarvis, lembre que meu editor preferido é o VS Code", "lembrar"),
    ("lembra que eu trabalho com automação", "lembrar"),
    ("anota que a reunião é às três", "lembrar"),
    ("esqueça que eu uso o VS Code", "esquecer"),
    ("o que você sabe sobre mim?", "listar_fatos"),
    ("mostra sua memória", "listar_fatos"),
    ("o que eu falei sobre o Ollama?", "historico"),
    ("procura no histórico por 9router", "historico"),
])
def test_comando_de_memoria_e_reconhecido(frase, acao):
    r = detectar_memoria(frase)
    assert r is not None and r[0] == acao


@pytest.mark.parametrize("frase", [
    "procura o contrato de locação",   # isto é busca de ARQUIVO
    "acha o arquivo doc",
    "abre o Chrome",
    "o que tem na tela?",
    "quem foi o campeão da Copa?",
    "",
])
def test_o_que_nao_e_comando_de_memoria_passa_direto(frase):
    assert detectar_memoria(frase) is None


def test_o_fato_extraido_nao_carrega_o_verbo(mem):
    _, fato = detectar_memoria("lembre que meu editor é o VS Code")
    assert fato == "meu editor é o VS Code"
    assert mem.lembrar(fato).texto == "meu editor é o VS Code"


def test_o_indice_de_texto_e_realmente_consultavel(tmp_path):
    """Regressão: o índice existia, mas TODA consulta nele falhava.

    A tabela era de conteúdo externo com o nome de coluna errado, e o erro
    caía no mesmo `except` de "esta build não tem FTS5" — a busca virou LIKE
    em silêncio. Aqui a exigência é dupla: se o FTS foi declarado disponível,
    ele tem de devolver resultado de verdade.
    """
    db = tmp_path / "j.db"
    _semear_turnos(db, [("user", "me explica o Ollama de novo"),
                        ("assistant", "o Ollama roda modelos locais")])
    m = MemoriaPermanente(db)
    achados = m.procurar("Ollama")
    assert len(achados) == 2
    if m.tem_fts:
        import sqlite3
        con = sqlite3.connect(db)
        n = con.execute("SELECT count(*) FROM turnos_idx "
                        "WHERE turnos_idx MATCH '\"Ollama\"'").fetchone()[0]
        con.close()
        assert n == 2, "o índice foi criado mas não indexou nada"


def test_turno_novo_entra_no_indice_sozinho(tmp_path):
    db = tmp_path / "j.db"
    _semear_turnos(db, [("user", "primeira conversa")])
    m = MemoriaPermanente(db)                      # índice criado aqui
    _semear_turnos(db, [("user", "falamos de Portainer depois")])
    assert len(m.procurar("Portainer")) == 1, "o gatilho não indexou o novo turno"


@pytest.mark.parametrize("termo", ['aspas " soltas', "asterisco *", "hifen - solto",
                                   "dois: pontos", "parenteses ("])
def test_pontuacao_na_fala_nao_quebra_a_busca(tmp_path, termo):
    """O MATCH do FTS5 recebe expressão, não texto livre."""
    db = tmp_path / "j.db"
    _semear_turnos(db, [("user", "qualquer coisa")])
    assert MemoriaPermanente(db).procurar(termo) == []


def test_identidade_entra_sempre_no_prompt(tmp_path):
    """"Quem sou eu?" não tem palavra em comum com "O usuário se chama
    Rui" — e é exatamente a pergunta em que o nome tem de estar lá."""
    from core.memoria_permanente import CATEGORIA_IDENTIDADE, MemoriaPermanente

    m = MemoriaPermanente(tmp_path / "j.db")
    m.lembrar("O usuário se chama Rui", categoria=CATEGORIA_IDENTIDADE)
    m.lembrar("gosta de café sem açúcar")
    bloco = m.bloco_para_prompt("quem sou eu?")
    assert "Rui" in bloco
    assert "café" not in bloco, "fato comum continua a entrar só quando é relevante"
    assert "café" in m.bloco_para_prompt("como eu gosto do café?")
