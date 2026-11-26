# -*- coding: utf-8 -*-
"""Modelo recusado pelo host remoto (Ollama Cloud) — sem rede.

O caso real (08/10): na VPS, OLLAMA_BASE_URL=https://ollama.com e
OLLAMA_MODEL=deepseek-v4.1-flash. O modelo constava de /api/tags, o adapter
deu-o como disponível, e TODAS as perguntas falharam com um ResponseError 403
("this model is not included in your…") que a Siri leu cru, em inglês e
cortado. Estes testes simulam o cliente do ollama e prendem o comportamento
novo: a recusa é vista no arranque, cai para a reserva se ela responder, e a
meio da conversa vira frase curta em português.
"""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import ollama
import pytest

from adapters import llm_ollama
from adapters.llm_ollama import (LLMRecusado, OllamaLLM, _host_remoto,
                                 frase_de_erro, recusa_de_acesso)
from core.config import LLMCfg

NUVEM = "https://ollama.com"
PLANO = ollama.ResponseError(
    '{"error":"this model is not included in your subscription plan"}', 403)
CHAVE = ollama.ResponseError('{"error":"unauthorized"}', 401)


class _ClienteFalso:
    """Imita o ollama.Client: `list` devolve o catálogo; `chat` levanta o
    erro configurado para o modelo (ou responde 1 token)."""

    def __init__(self, modelos, erros=None):
        self._modelos = modelos
        self.erros = dict(erros or {})
        self.chats = []

    def list(self):
        return {"models": [{"model": m} for m in self._modelos]}

    def chat(self, model, messages, stream=False, **kw):
        self.chats.append({"model": model, "stream": stream, **kw})
        erro = self.erros.get(model)
        if stream:
            def gerar():
                # Como a biblioteca real: o erro HTTP só sai no 1.º pedaço.
                if erro is not None:
                    raise erro
                yield {"message": {"content": "olá"}, "done": True}
            return gerar()
        if erro is not None:
            raise erro
        return {"message": {"content": "ok"}}


def _llm(monkeypatch, cliente, host=NUVEM, model="deepseek-v4.1-flash",
         reserva="", verificar=True):
    monkeypatch.setattr(llm_ollama.ollama, "Client", lambda **kw: cliente)
    cfg = LLMCfg(host=host, model=model, modelo_reserva=reserva)
    return OllamaLLM(cfg, verificar=verificar)


# ----------------------------------------------------------------- arranque
def test_modelo_fora_do_plano_e_visto_no_arranque(monkeypatch):
    cli = _ClienteFalso(["deepseek-v4.1-flash", "gpt-oss:20b"],
                        {"deepseek-v4.1-flash": PLANO})
    llm = _llm(monkeypatch, cli)
    assert llm.disponivel is False and llm.recusado is True
    assert "deepseek-v4.1-flash" in llm.aviso
    assert "não está incluído no seu plano do Ollama Cloud" in llm.aviso
    assert "OLLAMA_MODEL" in llm.aviso
    assert len(cli.chats) == 1 and cli.chats[0]["options"]["num_predict"] == 1


def test_chave_invalida(monkeypatch):
    monkeypatch.setenv("OLLAMA_API_KEY", "chave-errada")
    cli = _ClienteFalso(["deepseek-v4.1-flash"], {"deepseek-v4.1-flash": CHAVE})
    llm = _llm(monkeypatch, cli)
    assert llm.recusado is True and llm.disponivel is False
    assert "OLLAMA_API_KEY inválida" in llm.aviso


def test_chave_em_falta(monkeypatch):
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    cli = _ClienteFalso(["deepseek-v4.1-flash"], {"deepseek-v4.1-flash": CHAVE})
    llm = _llm(monkeypatch, cli)
    assert "OLLAMA_API_KEY em falta" in llm.aviso


def test_recusado_cai_para_a_reserva_que_responde(monkeypatch):
    cli = _ClienteFalso(["deepseek-v4.1-flash", "gpt-oss:20b"],
                        {"deepseek-v4.1-flash": PLANO})
    llm = _llm(monkeypatch, cli, reserva="gpt-oss:20b")
    assert llm.model == "gpt-oss:20b"
    assert llm.disponivel is True and llm.recusado is False
    assert "plano" in llm.aviso and "gpt-oss:20b" in llm.aviso
    # A reserva foi PROVADA com um pedido, não só achada na lista.
    assert [c["model"] for c in cli.chats] == ["deepseek-v4.1-flash", "gpt-oss:20b"]
    # E o aquecimento não repete o pedido que a sonda já fez.
    llm.warmup()
    assert len(cli.chats) == 2


def test_reserva_tambem_recusada_fica_indisponivel(monkeypatch):
    cli = _ClienteFalso(["deepseek-v4.1-flash", "gpt-oss:120b"],
                        {"deepseek-v4.1-flash": PLANO, "gpt-oss:120b": PLANO})
    llm = _llm(monkeypatch, cli, reserva="gpt-oss:120b")
    assert llm.recusado is True and llm.model == "deepseek-v4.1-flash"
    assert "deepseek-v4.1-flash" in llm.aviso


def test_falha_generica_na_sonda_nao_desliga_mas_avisa(monkeypatch):
    """Rede caída não é recusa de plano: não desliga — e não passa calada."""
    cli = _ClienteFalso(["deepseek-v4.1-flash"],
                        {"deepseek-v4.1-flash": httpx.ConnectError("sem rota")})
    llm = _llm(monkeypatch, cli)
    assert llm.disponivel is True and llm.recusado is False
    assert "não consegui confirmar" in llm.aviso and "ConnectError" in llm.aviso


@pytest.mark.parametrize("host", ["http://127.0.0.1:11434", "http://localhost:11434",
                                  "http://jarvis_ollama:11434", "100.93.168.60",
                                  "http://192.168.1.20:11434", "http://pc.local:11434"])
def test_host_local_nao_e_sondado_no_arranque(monkeypatch, host):
    """Tudo como antes: só a lista na construção; o aquecimento é que fala."""
    cli = _ClienteFalso(["qwen3:8b"])
    llm = _llm(monkeypatch, cli, host=host, model="qwen3:8b")
    assert cli.chats == []
    assert llm.disponivel is True and llm.aviso == "" and llm.recusado is False
    llm.warmup()
    assert len(cli.chats) == 1


def test_host_remoto_reconhecido():
    assert _host_remoto("https://ollama.com")
    assert _host_remoto("ollama.com:443")
    assert _host_remoto("http://8.8.8.8:11434")
    assert not _host_remoto("")
    assert not _host_remoto("http://[::1]:11434")


# ---------------------------------------------------------------- conversa
def test_recusa_a_meio_do_stream_vira_llmrecusado(monkeypatch):
    """O plano pode mudar com o JARVIS no ar (ou ele nasceu sem verificar)."""
    cli = _ClienteFalso(["deepseek-v4.1-flash"])
    llm = _llm(monkeypatch, cli)
    assert llm.disponivel is True
    cli.erros["deepseek-v4.1-flash"] = PLANO
    with pytest.raises(LLMRecusado) as exc:
        list(llm.stream([{"role": "user", "content": "oi"}]))
    assert "não está incluído no seu plano" in str(exc.value)
    assert llm.recusado is True and llm.disponivel is False


def test_recusa_no_decidir_e_no_decidir_stream(monkeypatch):
    cli = _ClienteFalso(["deepseek-v4.1-flash"], {"deepseek-v4.1-flash": CHAVE})
    llm = _llm(monkeypatch, cli, verificar=False)
    with pytest.raises(LLMRecusado):
        llm.decidir([{"role": "user", "content": "oi"}], [])
    with pytest.raises(LLMRecusado):
        list(llm.decidir_stream([{"role": "user", "content": "oi"}], []))


def test_erro_generico_no_stream_sobe_intacto(monkeypatch):
    cli = _ClienteFalso(["qwen3:8b"], {"qwen3:8b": ollama.ResponseError("boom", 500)})
    llm = _llm(monkeypatch, cli, host="http://127.0.0.1:11434", model="qwen3:8b")
    with pytest.raises(ollama.ResponseError):
        list(llm.stream([{"role": "user", "content": "oi"}]))
    assert llm.recusado is False


def test_aquecimento_sem_verificar_apanha_a_recusa(monkeypatch):
    cli = _ClienteFalso(["deepseek-v4.1-flash"], {"deepseek-v4.1-flash": PLANO})
    llm = _llm(monkeypatch, cli, verificar=False)
    llm.warmup()
    assert llm.recusado is True


# ------------------------------------------------------------ frase da Siri
def test_frase_de_erro_para_quem_ouve():
    aviso = recusa_de_acesso(PLANO, "deepseek-v4.1-flash")
    frase = frase_de_erro(f"LLMRecusado: {aviso}")
    assert frase == ("Não consigo responder agora: o modelo deepseek-v4.1-flash "
                     "não está incluído no seu plano do Ollama Cloud. "
                     "Troque OLLAMA_MODEL.")
    # A decisão de ferramenta embrulha o erro; a frase continua a sair.
    assert frase_de_erro(f"decisão de ferramenta falhou: LLMRecusado: {aviso}") == frase
    # O texto cru e cortado que a Siri leu também é reconhecido.
    cru = frase_de_erro("ResponseError: this model is not included in your ")
    assert cru.startswith("Não consigo responder agora:") and "plano" in cru
    assert "OLLAMA_API_KEY" in frase_de_erro("ResponseError: unauthorized (status code: 401)")
    # Erro inesperado NÃO é disfarçado: o chamador segue com o genérico.
    assert frase_de_erro("ReadTimeout: o Ollama não respondeu") == ""
    assert frase_de_erro("ResponseError: boom (status code: 500)") == ""


def test_difundir_da_a_siri_a_frase_e_guarda_o_cru_no_log(monkeypatch):
    from interfaces import app as app_mod
    import threading

    monkeypatch.setattr(app_mod, "_asyncio_loop", None)
    aviso = recusa_de_acesso(PLANO, "deepseek-v4.1-flash")
    pend = {"eco": True, "texto": "", "parcial": "", "pedido": "oi", "alvo": "oi",
            "pronto": threading.Event()}
    app_mod._aguardando.append(pend)
    try:
        app_mod._difundir({"tipo": "erro", "texto": f"LLMRecusado: {aviso}"})
    finally:
        if pend in app_mod._aguardando:
            app_mod._aguardando.remove(pend)
    assert pend["pronto"].is_set()
    assert pend["texto"].startswith("Não consigo responder agora: o modelo")
    assert "ResponseError" not in pend["texto"]
    assert any("LLMRecusado" in e["texto"] and e["nivel"] == "erro"
               for e in app_mod._log[-3:])


def test_difundir_erro_generico_continua_como_antes(monkeypatch):
    from interfaces import app as app_mod
    import threading

    monkeypatch.setattr(app_mod, "_asyncio_loop", None)
    pend = {"eco": True, "texto": "", "parcial": "", "pedido": "oi", "alvo": "oi",
            "pronto": threading.Event()}
    app_mod._aguardando.append(pend)
    try:
        app_mod._difundir({"tipo": "erro", "texto": "KeyError: 'x'"})
    finally:
        if pend in app_mod._aguardando:
            app_mod._aguardando.remove(pend)
    assert pend["texto"] == "tive um problema a responder: KeyError: 'x'"
    assert any(e["texto"] == "erro no turno: KeyError: 'x'" for e in app_mod._log[-3:])


# ------------------------------------------------------------ saúde/aquecer
def test_aquecer_llm_falha_a_vista_com_o_aviso(monkeypatch):
    from interfaces import voice_loop as vl

    monkeypatch.setattr(vl, "checar_ollama", lambda host, modelo: (True, modelo))
    llm = SimpleNamespace(model="deepseek-v4.1-flash", recusado=True,
                          aviso="o modelo deepseek-v4.1-flash não está incluído "
                                "no seu plano do Ollama Cloud — troque OLLAMA_MODEL",
                          warmup=lambda: None)
    falso = SimpleNamespace(assistant=SimpleNamespace(llm=llm),
                            cfg=SimpleNamespace(llm=SimpleNamespace(host=NUVEM,
                                                                   model=llm.model)),
                            _emitir=lambda ev: None,
                            _pre_ler_prompt_fixo=lambda: None)
    with pytest.raises(RuntimeError, match="não está incluído no seu plano"):
        vl.VoiceLoop._aquecer_llm(falso)


def test_api_saude_mostra_o_aviso_do_llm(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from interfaces import app as app_mod

    llm = SimpleNamespace(model="deepseek-v4.1-flash", disponivel=False,
                          recusado=True, aviso="o modelo … troque OLLAMA_MODEL")
    loop = SimpleNamespace(
        saude=SimpleNamespace(para_json=lambda: {"estado": "degradado",
                                                 "componentes": {}, "falhas": []}),
        estado=SimpleNamespace(value="ouvindo"), turno_ha_s=lambda: 0.0,
        assistant=SimpleNamespace(llm=llm))
    monkeypatch.setattr(app_mod, "_loop_voz", loop)

    class _CfgFalso:
        class paths:
            database = tmp_path / "jarvis.db"

    monkeypatch.setattr(app_mod, "_cfg", _CfgFalso())
    http = TestClient(app_mod.app, client=("127.0.0.1", 50000))
    dados = http.get("/api/saude", headers={"host": "127.0.0.1:8765"}).json()
    assert dados["llm"] == {"modelo_em_uso": "deepseek-v4.1-flash", "disponivel": False,
                            "recusado": True, "aviso": "o modelo … troque OLLAMA_MODEL"}


# ------------------------------------------- o que NÃO é recusa (revisão)
LIMITE = ollama.ResponseError(
    '{"error":"you have reached your session usage limit, '
    'upgrade for higher limits"}', 429)
FALHA_500 = ollama.ResponseError(
    '{"error":"internal error, please upgrade the runner"}', 500)


def test_limite_de_uso_429_nao_e_recusa(monkeypatch):
    """O 429 do Ollama Cloud fala em "upgrade": lido sem o status, trocava o
    modelo para sempre por um aperto que passa sozinho."""
    assert recusa_de_acesso(LIMITE, "deepseek-v4.1-flash") == ""
    cli = _ClienteFalso(["deepseek-v4.1-flash", "gpt-oss:20b"],
                        {"deepseek-v4.1-flash": LIMITE})
    llm = _llm(monkeypatch, cli, reserva="gpt-oss:20b")
    assert llm.model == "deepseek-v4.1-flash"
    assert llm.recusado is False and llm.disponivel is True
    # A meio da conversa sobe intacto, sem marcar nada.
    with pytest.raises(ollama.ResponseError):
        list(llm.stream([{"role": "user", "content": "oi"}]))
    assert llm.recusado is False and llm.disponivel is True


def test_limite_de_uso_tem_frase_propria():
    frase = frase_de_erro(f"ResponseError: {LIMITE}")
    assert frase == ("Não consigo responder agora: atingi o limite de uso do "
                     "Ollama Cloud. Tente daqui a pouco.")
    assert "OLLAMA_MODEL" not in frase


def test_500_com_upgrade_no_texto_nao_e_recusa(monkeypatch):
    assert recusa_de_acesso(FALHA_500, "x") == ""
    assert frase_de_erro(f"ResponseError: {FALHA_500}") == ""
    cli = _ClienteFalso(["deepseek-v4.1-flash"], {"deepseek-v4.1-flash": FALHA_500})
    llm = _llm(monkeypatch, cli)
    assert llm.recusado is False and llm.disponivel is True
    with pytest.raises(ollama.ResponseError):
        llm.decidir([{"role": "user", "content": "oi"}], [])
    assert llm.recusado is False


def test_403_sem_texto_conhecido_continua_recusa():
    seco = ollama.ResponseError("nope", 403)
    assert "não está incluído no seu plano" in recusa_de_acesso(seco, "m")


@pytest.mark.parametrize("caminho", ["stream", "decidir", "decidir_stream", "warmup"])
def test_recusado_limpa_depois_de_um_pedido_bem_sucedido(monkeypatch, caminho):
    """O plano mudou (ou a chave foi corrigida) com o JARVIS no ar: a saúde
    não pode dizer "recusado" até reiniciar com o LLM a responder."""
    cli = _ClienteFalso(["deepseek-v4.1-flash"], {"deepseek-v4.1-flash": PLANO})
    llm = _llm(monkeypatch, cli)
    assert llm.recusado is True and llm.aviso
    del cli.erros["deepseek-v4.1-flash"]
    msgs = [{"role": "user", "content": "oi"}]
    if caminho == "stream":
        assert "".join(llm.stream(msgs)) == "olá"
    elif caminho == "decidir":
        llm.decidir(msgs, [])
    elif caminho == "decidir_stream":
        list(llm.decidir_stream(msgs, []))
    else:
        llm.warmup()
    assert llm.recusado is False and llm.disponivel is True
    assert llm.aviso == ""


def test_sucesso_sem_recusa_nao_apaga_o_aviso_da_reserva(monkeypatch):
    cli = _ClienteFalso(["deepseek-v4.1-flash", "gpt-oss:20b"],
                        {"deepseek-v4.1-flash": PLANO})
    llm = _llm(monkeypatch, cli, reserva="gpt-oss:20b")
    aviso = llm.aviso
    list(llm.stream([{"role": "user", "content": "oi"}]))
    assert llm.aviso == aviso and "gpt-oss:20b" in aviso


@pytest.mark.parametrize("erro", [PLANO, CHAVE])
def test_host_local_nunca_traduz_para_recusa(monkeypatch, erro):
    """Num Ollama desta máquina não há plano nem chave: um 401/403 (de um
    proxy, digamos) sobe intacto e não marca nada."""
    cli = _ClienteFalso(["qwen3:8b"], {"qwen3:8b": erro})
    llm = _llm(monkeypatch, cli, host="http://127.0.0.1:11434", model="qwen3:8b")
    msgs = [{"role": "user", "content": "oi"}]
    with pytest.raises(ollama.ResponseError) as exc:
        list(llm.stream(msgs))
    assert not isinstance(exc.value, LLMRecusado)
    with pytest.raises(ollama.ResponseError):
        llm.decidir(msgs, [])
    with pytest.raises(ollama.ResponseError):
        list(llm.decidir_stream(msgs, []))
    llm.warmup()
    assert llm.recusado is False and llm.disponivel is True


@pytest.mark.parametrize("host", ["http://pc.tail1234.ts.net:11434",
                                  "http://host.docker.internal:11434",
                                  "http://ollama.internal:11434",
                                  "http://servidor.lan:11434",
                                  "http://nas.home.arpa:11434",
                                  "http://PC.LOCAL.:11434"])
def test_nomes_privados_nao_sao_remotos(host):
    assert not _host_remoto(host)


def test_sonda_usa_prazo_curto(monkeypatch):
    """O prazo de 90 s é para respostas longas; a sonda de 1 token não pode
    segurar a abertura da porta tanto tempo."""
    cli = _ClienteFalso(["deepseek-v4.1-flash"])
    criados = []

    def fabrica(**kw):
        criados.append(kw)
        return cli

    monkeypatch.setattr(llm_ollama.ollama, "Client", fabrica)
    cfg = LLMCfg(host=NUVEM, model="deepseek-v4.1-flash", timeout_s=90)
    OllamaLLM(cfg)
    assert len(cli.chats) == 1
    prazos = [kw["timeout"] for kw in criados]
    assert prazos[0].read == 90           # o cliente das perguntas
    assert len(prazos) == 2 and prazos[1].read == 15.0 and prazos[1].connect == 5.0


def test_aviso_de_falha_nao_mostra_credenciais_do_host(monkeypatch):
    host = "https://jarvis:s3gredo@proxy.exemplo.com"
    cli = _ClienteFalso(["deepseek-v4.1-flash"], {"deepseek-v4.1-flash": httpx.ConnectError(
        f"falhou ao ligar a {host}/api/chat")})
    llm = _llm(monkeypatch, cli, host=host)
    assert "não consegui confirmar" in llm.aviso
    assert "s3gredo" not in llm.aviso and "jarvis:" not in llm.aviso
    assert "https://***@proxy.exemplo.com" in llm.aviso


def test_aviso_de_offline_nao_mostra_credenciais(monkeypatch):
    cli = _ClienteFalso([])
    llm = _llm(monkeypatch, cli, host="https://u:p4ss@ollama.exemplo.com")
    assert llm.disponivel is False and "p4ss" not in llm.aviso
    assert "***@ollama.exemplo.com" in llm.aviso


# --------------------------------------------- 402: créditos esgotados (11/11)
SEM_CREDITO = ollama.ResponseError(
    '{"error":"Add usage credits or subscribe and save up to 66%: https://ollama.com/plans"}', 402)


def test_creditos_esgotados_e_visto_no_arranque(monkeypatch):
    """A VPS ficou calada: o Ollama Cloud passou a responder 402 a tudo, e o
    erro genérico não dizia nada a ninguém."""
    cli = _ClienteFalso(["gemma4:31b"], {"gemma4:31b": SEM_CREDITO})
    llm = _llm(monkeypatch, cli, model="gemma4:31b")
    assert llm.recusado is True and llm.disponivel is False
    assert "acabaram os créditos do Ollama Cloud" in llm.aviso


def test_creditos_esgotados_a_meio_vira_frase():
    assert recusa_de_acesso(SEM_CREDITO, "gemma4:31b").startswith("acabaram os créditos")
    frase = frase_de_erro(f"ResponseError: {SEM_CREDITO} (status code: 402)")
    assert frase == ("Não consigo responder agora: acabaram os créditos do Ollama Cloud. "
                     "Adicione créditos em ollama.com ou use um Ollama local.")
