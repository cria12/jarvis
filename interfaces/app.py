"""Painel do JARVIS: servidor FastAPI + interface HUD.

POLÍTICA DE EVENT LOOP NO WINDOWS
O `ProactorEventLoop` (padrão do Python no Windows) despeja tracebacks de
`ConnectionResetError [WinError 10054]` sempre que o navegador fecha um socket
de forma abrupta — recarregar a página basta. O erro é cosmético (o servidor
continua atendendo), mas polui o log a ponto de esconder falhas reais. O
`SelectorEventLoop` fecha os sockets sem esse ruído.

Isso PRECISA ser configurado antes de qualquer loop existir, por isso está no
topo do módulo e não dentro de uma função.

O áudio continua sendo capturado e reproduzido no processo Python, no hardware
da máquina. O navegador é painel de controle: nenhuma permissão de microfone,
nenhuma latência de rede no caminho do som.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from adapters.audio import listar_dispositivos
from core import remoto
from core.assistant import Assistant
from core.config import Config, load_config
from core.dispositivos import Acao
from interfaces import metrics
from interfaces.voice_loop import VoiceLoop

app = FastAPI(title="JARVIS")

_loop_voz: Optional[VoiceLoop] = None
_cfg: Optional[Config] = None
_servidor = None                       # uvicorn.Server, para o botão SHUTDOWN
_mdns = None                           # RespondedorMDNS, quando aberto à rede
_clientes: List[WebSocket] = []
_lock = threading.Lock()
_asyncio_loop: Optional[asyncio.AbstractEventLoop] = None
_historico: List[dict] = []
_log: List[dict] = []
# Pedidos vindos do celular que ainda esperam a resposta do turno. Ver
# `_esperar_resposta`: cada um é um dicionário com um threading.Event.
_aguardando: List[dict] = []
# O último pedido remoto cuja resposta passou do prazo — ela continua a ser
# feita, e "e então?" (ou a mesma pergunta) vai buscá-la. Ver _turno_remoto.
_atrasado: Optional[dict] = None
# No PC: o cliente da ponte para a VPS (ver definir_servidor).
_ponte_cliente = None
from core.tools import PEDE_CONTINUACAO  # noqa: E402  (também o assistente o usa)


def definir_servidor(servidor) -> None:
    """Recebe a instância do uvicorn para permitir desligamento pela UI.

    É também aqui que o nome na rede nasce, e não por acaso: este é o único
    ponto do código que sabe em que endereço o servidor subiu. Anunciar
    `jarvis.local` quando ele só escuta em 127.0.0.1 seria mentir para a rede.
    """
    global _servidor, _mdns, _ponte_cliente
    _servidor = servidor
    host = getattr(getattr(servidor, "config", None), "host", "")
    # A ponte para a VPS (interfaces/ponte.py) só no PC: em modo servidor
    # (sem áudio) este JARVIS É a VPS, e não há para onde se ligar.
    if _cfg is None or _cfg.audio.habilitado:
        from interfaces.ponte import Ponte

        porta = int(getattr(getattr(servidor, "config", None), "port", 8765) or 8765)
        # A memória vai como função: o assistente pode ainda não ter subido,
        # e a ponte a pede só quando liga (fatos sincronizados com a VPS).
        _ponte_cliente = Ponte(_pasta_dados(), porta,
                               emitir=lambda t, n: _difundir(_registrar_log(t, n)),
                               memoria=_memoria_da_ponte,
                               abandonar=abandonar_pedido,
                               saude=_saude_para_a_vps)
        # Testes e trabalhos (core/avaliacoes.py): a mesma lista nos dois.
        _ponte_cliente.obter_avaliacoes = _avaliacoes_da_ponte
        _ponte_cliente.iniciar()
        _vigiar_fim_de_sessao(_ponte_cliente)
        # Lembretes que tocam no PC também vão ao WhatsApp, pela VPS: quem
        # marca "daqui a 30 minutos" pela Siri não está ao pé do alto-falante.
        if _loop_voz is not None:
            _loop_voz.avisar = _ponte_cliente.avisar_no_whatsapp
        _lancar_pilula(porta)
    if host in ("0.0.0.0", "::"):
        from interfaces.mdns import RespondedorMDNS

        _mdns = RespondedorMDNS()
        if _mdns.iniciar():
            _difundir(_registrar_log(
                f"na rede como {_mdns.nome} — o celular pode usar esse nome "
                f"no lugar do IP"))
        else:
            _difundir(_registrar_log(_mdns.erro, "aviso"))


def _registrar_log(texto: str, nivel: str = "info") -> dict:
    evento = {"tipo": "log", "texto": texto, "nivel": nivel, "ts": time.time()}
    with _lock:
        _log.append(evento)
        del _log[:-200]
    return evento


def _difundir(evento: dict) -> None:
    """Ponte das threads de áudio para o mundo asyncio dos WebSockets."""
    tipo = evento.get("tipo")
    if tipo in ("transcricao", "resposta", "fontes", "enfileirado"):
        with _lock:
            _historico.append(evento)
            del _historico[:-60]
    if tipo == "log":
        evento.setdefault("ts", time.time())
        with _lock:
            # `_difundir(_registrar_log(...))` é o padrão do arquivo inteiro, e
            # `_registrar_log` já grava. Sem esta checagem cada linha entrava
            # duas vezes — e um registro de visitas duplicado faz parecer que
            # o celular mandou cada pedido em dobro.
            if not (_log and _log[-1] is evento):
                _log.append(evento)
            del _log[:-200]
    if tipo in ("transcricao", "resposta", "token") and _aguardando:
        _casar_com_pedido_remoto(tipo, str(evento.get("texto", "")))
    if tipo == "interrompido" and _aguardando:
        # Um turno interrompido não emite "resposta". Sem isto, o celular que
        # o pediu esperava o prazo inteiro e recebia vazio, sem saber porquê.
        _casar_com_pedido_remoto("resposta", "fui interrompido antes de terminar",
                                 falhou=True)
    if tipo == "erro":
        # O texto CRU fica sempre no registo (sobrevive a recarregar o
        # painel); quem ouve recebe outra coisa só se o erro for conhecido.
        _registrar_log(f"erro no turno: {evento.get('texto', '')}", "erro")
    if tipo == "erro" and _aguardando:
        # Idem para um turno que falhou (Ollama fora do prazo, por exemplo):
        # dizer já o que houve vale mais que deixar o celular esperar o prazo.
        # Recusa de plano/chave do Ollama Cloud vira frase curta em português —
        # visto a 08/10: a Siri leu "ResponseError: this model is not included
        # in your" cru e cortado. Erro inesperado segue como antes, à vista.
        # O LLM fora (Ollama em baixo, prazo, 5xx) também vira frase (11/11).
        # `falhou` é o que deixa a cadeia de cérebros (ver _atender) saber
        # que isto não é uma resposta: a VPS responde em vez do PC.
        from adapters.llm_ollama import frase_de_erro, frase_de_indisponivel

        texto_erro = str(evento.get("texto", ""))
        _casar_com_pedido_remoto(
            "resposta", frase_de_erro(texto_erro)
            or frase_de_indisponivel(texto_erro)
            or f"tive um problema a responder: {texto_erro}", falhou=True)
    loop = _asyncio_loop
    if loop is None or loop.is_closed():
        return
    envio = _enviar_todos(evento)
    try:
        asyncio.run_coroutine_threadsafe(envio, loop)
    except RuntimeError:
        # If the loop closes between the check and scheduling, it has not
        # consumed the coroutine. Close it to avoid a shutdown-time leak.
        envio.close()


def _casar_com_pedido_remoto(tipo: str, texto: str, falhou: bool = False) -> None:
    """Liga a resposta ao pedido do celular que a provocou.

    Máquina de dois estados por pedido: primeiro o eco da transcrição prova
    que o turno é o nosso; só depois a próxima resposta é aceita. Sem o eco,
    um pedido do celular roubaria a resposta de uma pergunta falada no PC.

    `falhou`: o texto é o aviso de um turno que falhou ou foi interrompido,
    não uma resposta. Fica marcado no pedido (guarda estrutural, não pelo
    texto) para o `ok` dizer a verdade.
    """
    with _lock:
        for p in _aguardando:
            if p["pronto"].is_set():
                continue
            if tipo == "transcricao":
                if texto.strip().lower() == p["alvo"]:
                    p["eco"] = True
                    break
            elif tipo == "token":
                if p["eco"]:
                    p["parcial"] += texto
                    break
            elif p["eco"]:
                p["texto"] = texto
                if falhou:
                    p["falhou"] = True
                p["pronto"].set()
                break


PRAZO_ENVIO_S = 3.0


async def _enviar_todos(evento: dict) -> None:
    """Um cliente lento não pode segurar os outros: cada envio tem prazo, e
    quem não recebe a tempo é tratado como desligado (o painel reconecta)."""
    mortos = []
    for ws in list(_clientes):
        try:
            await asyncio.wait_for(ws.send_json(evento), PRAZO_ENVIO_S)
        except Exception:
            mortos.append(ws)
    for ws in mortos:
        if ws in _clientes:
            _clientes.remove(ws)
            # Fechar em segundo plano: se o envio encravou, o close também
            # pode encravar, e ninguém aqui deve esperar por ele.
            asyncio.ensure_future(_fechar_calado(ws))


async def _fechar_calado(ws: WebSocket) -> None:
    try:
        await asyncio.wait_for(ws.close(), PRAZO_ENVIO_S)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# PORTEIRO — uma regra para o servidor inteiro, em vez de uma por rota.
#
# Antes, o token era conferido rota a rota, e só as quatro rotas do celular o
# conferiam. O resto — /ws, /api/agenda, /api/memoria, /api/perfis, o "sim"
# que libera o modo de edição — respondia a qualquer aparelho do Wi-Fi assim
# que o servidor subia em 0.0.0.0. Uma lista de rotas protegidas falha
# ABERTA: a próxima rota nova nasce desprotegida. Um porteiro na frente de
# tudo falha FECHADA: a rota nova nasce exigindo token.
#
# E o próprio PC também tem porteiro, de outro tipo. "Veio de 127.0.0.1"
# não prova que foi o painel: qualquer site aberto no navegador deste PC
# consegue mandar um POST para 127.0.0.1:8765 ou abrir um WebSocket para lá
# (WebSocket não obedece a CORS). Daí duas conferências no localhost:
#   - Origin, quando o navegador a manda, tem de ser o próprio painel;
#   - Host tem de ser um nome local — é o que barra DNS rebinding, em que
#     evil.com passa a resolver para 127.0.0.1 e a origem parece "a mesma".
# Clientes que não são navegador (Atalhos do iOS, curl, jarvis_ditado) não
# mandam Origin e passam pela regra do token, como sempre.
# ---------------------------------------------------------------------------
COOKIE_TOKEN = "jarvis_token"
NOMES_LOCAIS = ("127.0.0.1", "localhost", "[::1]", "::1")


def _rota_do_codigo(caminho: str) -> bool:
    """As únicas rotas que um estranho pode abrir: a página do celular, que
    confere o código de 6 dígitos ela mesma."""
    return (caminho == "/celular" or caminho.startswith("/c/")
            or caminho == "/api/ponte/parear"
            # O webhook do WhatsApp autentica-se pelo segredo NO CAMINHO (a
            # Evolution não manda o nosso token); ver api_whatsapp.
            or caminho.startswith("/api/whatsapp/"))


def _so_host(valor: str) -> str:
    valor = (valor or "").strip().lower()
    if valor.startswith("["):                      # [::1]:8765
        return valor.split("]")[0] + "]"
    return valor.rsplit(":", 1)[0] if valor.count(":") == 1 else valor


def _origem_confere(cabecalhos) -> bool:
    """Sem Origin: não é navegador, ou é navegação direta — passa. Com
    Origin: tem de ser o mesmo endereço que foi pedido."""
    from urllib.parse import urlsplit

    origem = cabecalhos.get("origin")
    if not origem:
        return True
    return urlsplit(origem).netloc.lower() == (cabecalhos.get("host") or "").lower()


def _token_apresentado(conexao) -> str:
    """Cabeçalho (Atalhos) ou cookie (navegador do celular, depois da página
    /celular). NUNCA a query string: `?token=` fica no histórico do Safari,
    em capturas de ecrã e em qualquer log de proxy pelo caminho."""
    return (conexao.headers.get(remoto.CABECALHO)
            or conexao.cookies.get(COOKIE_TOKEN) or "")


def _pasta_dados() -> Path:
    return _cfg.paths.database.parent if _cfg else Path("data")


def _veredito(conexao) -> tuple:
    """(passa, status, motivo) para um pedido HTTP ou WebSocket."""
    cliente = getattr(conexao.client, "host", "") if conexao.client else ""
    if not _origem_confere(conexao.headers):
        return False, 403, f"origem estranha {conexao.headers.get('origin')!r}"
    if not remoto.exige_token(cliente):
        if _so_host(conexao.headers.get("host", "")) not in NOMES_LOCAIS:
            return False, 403, (f"pedido local com Host "
                                f"{conexao.headers.get('host')!r}")
        return True, 200, ""
    if _rota_do_codigo(conexao.url.path):
        return True, 200, ""
    apresentado = _token_apresentado(conexao)
    if remoto.confere(remoto.token_atual(_pasta_dados(), criar=False), apresentado):
        return True, 200, ""
    recebido = apresentado.strip()
    pista = (f"{recebido[:6]}…{len(recebido)} caracteres" if recebido
             else "nenhum token")
    return False, 401, f"{cliente} em {conexao.url.path}: {pista}"


@app.middleware("http")
async def _porteiro(request: Request, call_next):
    passa, status, motivo = _veredito(request)
    if passa:
        return await call_next(request)
    _difundir(_registrar_log(f"acesso recusado: {motivo}", "aviso"))
    if "text/html" in (request.headers.get("accept") or ""):
        return HTMLResponse(
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<body style='font:17px/1.5 -apple-system;padding:24px;"
            "background:#0b0f14;color:#d7e3ee'><h2 style='color:#ff9a8b'>"
            "JARVIS: acesso só com token</h2><p>Para configurar o celular, "
            "peça um código no PC com <code>python jarvis.py celular</code> e "
            "abra o endereço <b>/c/SEUCODIGO</b> que ele mostrar.</p></body>",
            status_code=status)
    # "texto" é o campo que o atalho da Siri mostra. Só com "erro", a Siri não
    # mostrava NADA — visto a 01/10: o atalho tinha ficado com o marcador
    # COLAR_TOKEN, e para quem usa era "o Jarvis não responde".
    return JSONResponse({"ok": False, "erro": "token inválido" if status == 401
                         else "origem recusada",
                         "texto": _explicar_recusa(request, status)},
                        status_code=status)


def _explicar_recusa(request: Request, status: int) -> str:
    if status != 401:
        return "O JARVIS recusou o pedido: a origem não é permitida."
    enviado = (request.headers.get("x-jarvis-token") or "").strip()
    if not enviado:
        return ("O atalho não mandou o token. Adicione o cabeçalho "
                "x-jarvis-token com o token da VPS.")
    if "COLAR" in enviado.upper():
        return ("O atalho ainda tem COLAR_TOKEN no lugar do token. Troque pelo "
                "token da VPS no cabeçalho x-jarvis-token.")
    return ("Token errado no atalho. Confira o cabeçalho x-jarvis-token: tem "
            "de ser o token da VPS, inteiro.")


def construir(cfg: Optional[Config] = None) -> FastAPI:
    global _loop_voz, _cfg
    _cfg = cfg or load_config()
    assistente = Assistant(_cfg, session_id="voz")
    _loop_voz = VoiceLoop(_cfg, assistente, on_event=_difundir)
    # O foco a descer na pílula (core/foco.py): cada mudança vai ao /ws.
    org = getattr(assistente, "organizador", None)
    if org is not None:
        org.foco.ao_mudar = lambda dados: _difundir({"tipo": "foco", **dados})
    # Lembretes que tocam aqui também chegam ao WhatsApp do dono, quando o
    # canal está configurado (na VPS, onde não há alto-falante).
    if _sou_a_vps():
        _loop_voz.avisar = avisar_no_whatsapp
        _loop_voz.entregar_agendada = _agendada_na_vps
    return app


# ------------------------------------------------------------------ ciclo
@app.on_event("startup")
async def _startup() -> None:
    global _asyncio_loop
    _asyncio_loop = asyncio.get_running_loop()
    if _loop_voz is None:
        return
    _loop_voz.start()
    _registrar_log("servidor no ar; aquecendo modelos")
    threading.Thread(target=_aquecer, daemon=True).start()
    asyncio.create_task(_telemetria())
    if _sou_a_vps():
        _iniciar_bom_dia()
        _iniciar_vigia()
    _iniciar_historico()


def _iniciar_historico() -> None:
    """Retenção do histórico e resumos das sessões (core/historico.py), numa
    thread própria. Lê `_cfg.historico` a cada passagem: as definições do
    painel valem sem reiniciar."""
    global _vigia_historico
    if _vigia_historico is not None or _cfg is None or not hasattr(_cfg, "historico"):
        return
    from core.historico import VigiaHistorico

    assistente = getattr(_loop_voz, "assistant", None)
    llm = getattr(assistente, "llm", None)
    _vigia_historico = VigiaHistorico(
        _cfg.paths.database, cfg=lambda: _cfg.historico,
        gerar=(lambda msgs: "".join(llm.stream(msgs))) if llm is not None else None,
        ocupado=lambda: bool(_loop_voz is not None and _loop_voz.turno_ha_s() > 0),
        registar=lambda t: _difundir(_registrar_log(t)))
    _vigia_historico.iniciar()


_vigia_historico = None


# ------------------------------------------------- alertas de avaria (11/11)
# O Ollama Cloud passou a recusar tudo (402) e a VPS calou-se; o Tiago só
# soube ao tentar falar com ela. A vigia (core/vigia.py) avisa no WhatsApp.
# Na VPS: ela mesma. No PC: o resumo da saúde e a despedida, pela ponte.
_vigia = None
SONDA_RECUSA_S = 900.0        # recusado: 1 pedido de 1 token a cada 15 min
_sonda_recusa_em: Optional[float] = None


def _iniciar_vigia() -> None:
    """Só na VPS, e desligável com JARVIS_ALERTAS=0. Sem canal do WhatsApp
    a vigia corre na mesma (a fila espera pelo canal)."""
    global _vigia
    from core import vigia

    if not vigia.ligado() or _vigia is not None:
        return
    _vigia = vigia.Vigia(
        _pasta_dados(), enviar=avisar_no_whatsapp,
        tem_canal=lambda: (_pasta_dados() / ARQUIVO_CANAL_WHATSAPP).exists(),
        estado_llm=_estado_llm_vps, sondar_llm=_sondar_llm_vps,
        ponte_ligada=lambda: _ponte is not None,
        registar=lambda t: _difundir(_registrar_log(t)))
    _vigia.iniciar()
    _registrar_log("vigia: alertas de avaria no WhatsApp ligados")


def _llm_daqui():
    return getattr(getattr(_loop_voz, "assistant", None), "llm", None)


def _estado_llm_vps() -> dict:
    """As bandeiras que o adapter já guarda (as mesmas do /api/saude)."""
    llm = _llm_daqui()
    if llm is None:
        return {}
    return {"disponivel": getattr(llm, "disponivel", True) is not False,
            "recusado": getattr(llm, "recusado", False) is True,
            "aviso": str(getattr(llm, "aviso", "") or "")}


def _sondar_llm_vps() -> bool:
    """A sonda da vigia: a lista de modelos (/api/tags), que não gasta tokens.

    Com o modelo RECUSADO, e no máximo a cada 15 min, também um pedido de 1
    token (`reconfirmar_recusa`): a recusa só se desfaz com um pedido que
    passe, e sem ninguém a falar com a VPS o "resolvido" nunca chegaria
    depois de o Tiago carregar a conta. Um 402 não cobra; o 1.º que passa
    custa 1 token e desfaz a recusa — daí em diante não há mais nenhum."""
    global _sonda_recusa_em
    llm = _llm_daqui()
    if llm is None or not hasattr(llm, "modelos"):
        return True
    agora = time.monotonic()
    if getattr(llm, "recusado", False) is True and hasattr(llm, "reconfirmar_recusa") \
            and (_sonda_recusa_em is None or agora - _sonda_recusa_em >= SONDA_RECUSA_S):
        _sonda_recusa_em = agora
        try:
            llm.reconfirmar_recusa()
        except Exception:
            pass
    return bool(llm.modelos())


def _saude_para_a_vps() -> Optional[dict]:
    """No PC: o resumo que vai à vigia da VPS a cada minuto (ver ponte.TIPO_SAUDE).

    O Ollama é medido aqui, com a lista de modelos (/api/tags local, 3 s de
    prazo): as bandeiras do adapter só mudam com turnos, e um Ollama que cai
    com o PC parado não mudaria nada."""
    if _loop_voz is None or _cfg is None:
        return None
    from core import vigia
    from interfaces.metrics import checar_ollama
    from interfaces.sessao_windows import segundos_ocioso

    modelo = str(getattr(_llm_daqui(), "model", "") or _cfg.llm.model)
    ok, detalhe = checar_ollama(_cfg.llm.host, modelo, timeout=3.0)
    # Só o "modelo não instalado" segue: o resto traz o endereço do Ollama.
    detalhe = detalhe if (not ok and "não está instalado" in detalhe) else ""
    return vigia.resumo_de_saude(_loop_voz.saude.para_json(), metrics.ram(), ok,
                                 detalhe, segundos_ocioso())


def _vigiar_fim_de_sessao(ponte) -> None:
    """No PC: o Windows a encerrar ou a suspender diz "vou desligar" à VPS
    (interfaces/sessao_windows.py) — sob o pythonw, o `_shutdown` não corre."""
    try:
        from interfaces import sessao_windows

        sessao_windows.vigiar(ponte.despedir, ponte.retomar)
    except Exception as exc:
        _registrar_log(f"fim de sessão: não consegui vigiar ({type(exc).__name__})", "aviso")


def _aquecer() -> None:
    inicio = time.perf_counter()
    _loop_voz.warmup()
    _difundir(_registrar_log(
        f"inicialização concluída em {time.perf_counter() - inicio:.1f}s"))


async def _telemetria() -> None:
    """Empurra CPU/RAM/GPU para o painel a cada segundo.

    Se este laço morrer, o painel congela — por isso ele engole exceções em vez
    de deixar a task terminar. Foi exatamente esse tipo de silêncio que fez a
    interface antiga ficar presa em INITIALIZING.
    """
    while True:
        try:
            await _enviar_todos({"tipo": "metricas", "dados": metrics.instantaneo()})
        except Exception:
            pass
        await asyncio.sleep(1.0)


def _lancar_pilula(porta: int) -> None:
    """A pílula no topo do ecrã (interfaces/pilula.py): processo à parte,
    lançado aqui — só o arranque real passa por `definir_servidor`, por isso
    nenhum teste com TestClient abre uma janela."""
    global _pilula, _porta_pilula
    _porta_pilula = porta
    try:
        from interfaces import pilula

        _pilula = pilula.lancar(_cfg, porta)
        if _pilula is not None:
            _registrar_log("pílula no ecrã")
            threading.Thread(target=_vigiar_pilula, args=(porta,), name="vigia-pilula",
                             daemon=True).start()
    except Exception as exc:          # enfeite: nunca impede o servidor de subir
        _registrar_log(f"pílula não arrancou: {type(exc).__name__}: {exc}", "aviso")


def _vigiar_pilula(porta: int, intervalo: float = 20.0, max_por_hora: int = 5) -> None:
    """Visto a 23/10: a pílula sumiu a meio da tarde, sem nada no registo.
    Se ela morrer sem ter sido fechada pelo menu ("Sair da pílula" sai com
    código 0), volta a ser lançada — no máximo umas vezes por hora, para uma
    pílula que rebenta ao arrancar não ficar em ciclo."""
    global _pilula
    from interfaces import pilula

    relancamentos: List[float] = []
    while True:
        time.sleep(intervalo)
        proc = _pilula
        if proc is None:
            return
        codigo = proc.poll()
        if codigo is None:
            continue
        if proc is not _pilula:
            return        # relançada pelas definições: a vigia nova é a dela
        if codigo == 0:
            _registrar_log("pílula fechada pelo menu")
            return
        agora = time.time()
        relancamentos = [t for t in relancamentos if agora - t < 3600]
        if len(relancamentos) >= max_por_hora:
            _registrar_log("pílula: caiu demasiadas vezes; fica fechada", "aviso")
            return
        relancamentos.append(agora)
        _registrar_log(f"pílula caiu (código {codigo}); a voltar a abri-la", "aviso")
        _pilula = pilula.lancar(_cfg, porta)


_pilula = None
_porta_pilula: Optional[int] = None
_trava_pilula = threading.Lock()


def _relancar_pilula() -> bool:
    """Fecha a pílula e abre-a de novo, com as definições novas (ela lê o
    config ao arrancar, sobreposição incluída). False = não há pílula que
    este servidor tenha lançado (testes, VPS): vale no próximo arranque.

    A ordem conta: `_pilula` passa a None ANTES de a matar, para a vigia —
    que vê o processo morto — não a relançar ela também (duas pílulas)."""
    global _pilula
    if _porta_pilula is None:
        return False
    from interfaces import pilula

    with _trava_pilula:
        velha, _pilula = _pilula, None
        pilula.parar(velha)
        _lancar_pilula(_porta_pilula)
    return True


@app.on_event("shutdown")
async def _shutdown() -> None:
    # Primeiro de tudo: a VPS fica a saber que este PC sai A BEM (painel,
    # reinício, Ctrl+C), e a vigia não toma a ponte em baixo por avaria.
    if _ponte_cliente is not None:
        _ponte_cliente.despedir("desligar")
    if _vigia is not None:
        _vigia.parar()
    if _vigia_historico is not None:
        _vigia_historico.parar()
    if _pilula is not None:
        from interfaces import pilula

        pilula.parar(_pilula)
    if _bom_dia is not None:
        _bom_dia.parar()
    if _loop_voz is not None:
        _loop_voz.stop()


# ------------------------------------------------------------------- API
@app.get("/api/saude")
async def api_saude() -> JSONResponse:
    if _loop_voz is None:
        return JSONResponse({"estado": "offline", "falhas": ["servidor sem loop de voz"]})
    dados = _loop_voz.saude.para_json()
    dados["estado_voz"] = _loop_voz.estado.value
    # Lido pelo vigilante do autostart: um turno vivo há muito tempo é o
    # sintoma de travamento que o código de saída do processo nunca mostra.
    dados["turno_s"] = round(_loop_voz.turno_ha_s(), 1)
    dados["metricas"] = metrics.instantaneo()
    # O estado do LLM AGORA, lido dos atributos (sem pedido ao Ollama): uma
    # recusa de plano/chave vista a meio da conversa aparece aqui também,
    # não só a que o aquecimento apanhou.
    llm = getattr(getattr(_loop_voz, "assistant", None), "llm", None)
    if llm is not None:
        dados["llm"] = {"modelo_em_uso": str(getattr(llm, "model", "")),
                        "disponivel": getattr(llm, "disponivel", True) is not False,
                        "recusado": getattr(llm, "recusado", False) is True,
                        "aviso": str(getattr(llm, "aviso", "") or "")}
    return JSONResponse(dados)


@app.get("/api/dispositivos")
async def api_dispositivos() -> JSONResponse:
    try:
        dados = listar_dispositivos()
    except Exception as exc:
        return JSONResponse({"entradas": [], "saidas": [], "erro": str(exc)})
    # Quem está com o aparelho na mão, agora. Serve para responder a pergunta
    # "o JARVIS está bloqueando meu áudio?" sem ter que adivinhar.
    player = getattr(_loop_voz, "player", None) if _loop_voz else None
    mic = getattr(_loop_voz, "mic", None) if _loop_voz else None
    dados["em_uso"] = {
        "saida_aberta": bool(player is not None and player._stream is not None),
        "saida_nome": getattr(player, "device_nome", ""),
        # POR QUE este aparelho: "padrão do sistema" ou "fallback: ...". Se for
        # fallback, o padrão do Windows recusou a abertura e o JARVIS está
        # falando em outro alto-falante — que é indistinguível, para quem
        # escuta, de ele não estar falando nada.
        "saida_origem": getattr(player, "device_origem", ""),
        "saida_tentativas": list(getattr(player, "tentativas", [])),
        "entrada_aberta": bool(mic is not None and getattr(mic, "_stream", None)),
        "entrada_nome": getattr(mic, "device_nome", ""),
        "entrada_origem": getattr(mic, "device_origem", ""),
        # O que foi tentado antes de chegar aqui. Vazio = o primeiro
        # candidato abriu; com itens = o preferido do config falhou, e o
        # motivo está escrito.
        "entrada_tentativas": list(getattr(mic, "tentativas", [])),
    }
    return JSONResponse(dados)


@app.get("/api/indice")
async def api_indice() -> JSONResponse:
    """Estatísticas do acervo indexado, para o painel RAG."""
    if _loop_voz is None or _cfg is None:
        return JSONResponse({"chunks": 0, "arquivos": 0})
    try:
        from adapters.registry import FileRegistry

        arquivos, chunks_reg = FileRegistry(_cfg.paths.database).stats()
        return JSONResponse({
            "arquivos": arquivos,
            "chunks": (_loop_voz.assistant.store.count_rows()
                       if _loop_voz.assistant.store is not None else 0),
            "chunks_registro": chunks_reg,
            "embeddings": _cfg.embeddings.model,
            "reranker": _cfg.reranker.model,
            "llm": _cfg.llm.model,
            "stt": f"{getattr(_loop_voz.stt, 'modelo', _cfg.audio.stt_model)}"
                   f" ({getattr(_loop_voz.stt, 'device', '?')})",
            "tts": _cfg.audio.tts_voice,
            "trechos_por_resposta": _cfg.retrieval.top_n_rerank,
            "modo_conversa": _cfg.retrieval.responder_sem_contexto,
            "formatos": _formatos_suportados(),
        })
    except Exception as exc:
        return JSONResponse({"erro": str(exc)}, status_code=500)


def _formatos_suportados() -> dict:
    """Agrupa as extensões por família, para o painel não virar uma lista de 89."""
    from ingestion.loaders import SUPPORTED_EXTENSIONS

    grupos = {
        "documentos": {".pdf", ".docx", ".pptx", ".rtf", ".epub", ".txt", ".md", ".markdown"},
        "planilhas": {".xlsx", ".xlsm", ".csv", ".tsv"},
        "web": {".html", ".htm", ".xml"},
        "legendas": {".srt", ".vtt"},
    }
    usados = set().union(*grupos.values())
    saida = {
        nome: sorted(e.lstrip(".") for e in exts & SUPPORTED_EXTENSIONS)
        for nome, exts in grupos.items()
    }
    saida["código e config"] = sorted(
        e.lstrip(".") for e in SUPPORTED_EXTENSIONS - usados
    )
    saida["_total"] = len(SUPPORTED_EXTENSIONS)
    return saida


@app.get("/api/catalogo")
async def api_catalogo() -> JSONResponse:
    """Catálogo agrupado por categoria, para a aba de curadoria."""
    if _loop_voz is None or getattr(_loop_voz.assistant, "catalogo", None) is None:
        return JSONResponse({"erro": "catálogo indisponível", "grupos": {}})
    cat = _loop_voz.assistant.catalogo
    grupos: dict = {}
    for f in cat.listar(so_ativos=False):
        grupos.setdefault(f.categoria, []).append(f.para_json())
    return JSONResponse({
        "total": cat.total(so_ativos=False),
        "ativos": cat.total(so_ativos=True),
        "categorias": cat.categorias(),
        "grupos": dict(sorted(grupos.items(), key=lambda kv: (-len(kv[1]), kv[0]))),
    })


@app.get("/api/seguranca")
async def api_seguranca() -> JSONResponse:
    if _loop_voz is None:
        return JSONResponse({"nivel": "desconhecido"})
    return JSONResponse(_loop_voz.assistant.seguranca.para_json())


@app.get("/api/janelas")
async def api_janelas() -> JSONResponse:
    janelas = getattr(_loop_voz.assistant, "janelas", None) if _loop_voz else None
    if janelas is None:
        return JSONResponse({"janelas": [], "erro": "gerenciador desligado"})
    return JSONResponse(janelas.estado())


@app.get("/api/aula")
async def api_aula() -> JSONResponse:
    if _loop_voz is None or getattr(_loop_voz.assistant, "aula", None) is None:
        return JSONResponse({"ativa": False, "pendentes": [], "linha": []})
    return JSONResponse(_loop_voz.assistant.aula.para_json())


@app.get("/api/aula/exportar")
async def api_aula_exportar():
    """Baixa a linha do tempo da aula como Markdown."""
    from fastapi.responses import PlainTextResponse

    if _loop_voz is None or getattr(_loop_voz.assistant, "aula", None) is None:
        return PlainTextResponse("# sem aula registrada")
    md = _loop_voz.assistant.aula.exportar_markdown()
    return PlainTextResponse(md, headers={
        "Content-Disposition": 'attachment; filename="aula.md"'})


@app.get("/api/voz")
async def api_voz() -> JSONResponse:
    """Qual motor de voz está falando, e se caiu para a reserva."""
    tts = getattr(_loop_voz, "tts", None) if _loop_voz else None
    if tts is None:
        return JSONResponse({"motor_tts": "nenhum"})
    if hasattr(tts, "para_json"):
        return JSONResponse(tts.para_json())
    return JSONResponse({"motor_tts": "piper",
                         "voz": getattr(_cfg.audio, "tts_voice", ""),
                         "sample_rate": getattr(tts, "sample_rate", 0)})


@app.get("/api/llm")
async def api_llm() -> JSONResponse:
    """Qual modelo está de fato rodando, e por quê.

    Existe porque a resposta para "troquei o modelo no config e nada mudou"
    tem de estar na tela, não num palpite: aqui aparecem o modelo pedido, o
    que está em uso, o aviso de queda para a reserva e o que há instalado.
    """
    llm = getattr(_loop_voz.assistant, "llm", None) if _loop_voz else None
    if llm is None:
        return JSONResponse({"erro": "assistente indisponível"})
    from adapters.llm import diagnostico

    dados = diagnostico(llm)
    dados["env_aplicado"] = list(getattr(_cfg, "env_aplicado", []) or [])
    dados["debug_pensamento"] = bool(getattr(llm.cfg, "debug_pensamento", False))
    dados["pensamento"] = (getattr(llm, "pensamento", "") or "")[:4000]
    return JSONResponse(dados)


@app.get("/api/perfis")
async def api_perfis() -> JSONResponse:
    perfis = getattr(_loop_voz.assistant, "perfis", None) if _loop_voz else None
    if perfis is None:
        return JSONResponse({"ativo": "", "disponiveis": []})
    return JSONResponse(perfis.para_json())


@app.post("/api/perfis/{nome}")
async def api_perfil_trocar(nome: str) -> JSONResponse:
    perfis = getattr(_loop_voz.assistant, "perfis", None) if _loop_voz else None
    if perfis is None:
        return JSONResponse({"ok": False, "erro": "perfis indisponíveis"})
    p = perfis.trocar(nome)
    if p is None:
        return JSONResponse({"ok": False, "erro": f"perfil desconhecido: {nome}"})
    return JSONResponse({"ok": True, **perfis.para_json()})


@app.get("/api/resumo")
async def api_resumo(fresco: bool = False) -> JSONResponse:
    """O último resumo do dia; com ?fresco=1, monta um agora (sem falar)."""
    a = _loop_voz.assistant if _loop_voz else None
    if a is None:
        return JSONResponse({"erro": "assistente indisponível"})
    if fresco or getattr(a, "ultimo_resumo", None) is None:
        from core.resumo_dia import montar

        a.ultimo_resumo = await asyncio.get_running_loop().run_in_executor(
            None, lambda: montar(_cfg, assistente=a))
    return JSONResponse(a.ultimo_resumo.para_json())


@app.get("/api/pesquisa")
async def api_pesquisa() -> JSONResponse:
    a = _loop_voz.assistant if _loop_voz else None
    p = getattr(a, "ultima_pesquisa", None) if a else None
    return JSONResponse(p.para_json() if p else {"tema": "", "fontes": []})


@app.get("/api/agenda")
async def api_agenda() -> JSONResponse:
    ag = getattr(_loop_voz.assistant, "agendador", None) if _loop_voz else None
    if ag is None:
        return JSONResponse({"tarefas": [], "rodando": False})
    return JSONResponse(ag.para_json())


@app.post("/api/agenda")
async def api_agenda_criar(corpo: dict) -> JSONResponse:
    """{"pergunta": "...", "tipo": "once|interval|cron", "valor": "...", "falar": true}"""
    ag = getattr(_loop_voz.assistant, "agendador", None) if _loop_voz else None
    if ag is None:
        return JSONResponse({"ok": False, "erro": "agendador indisponível"})
    try:
        t = ag.criar(str(corpo.get("pergunta", "")), str(corpo.get("tipo", "")),
                     str(corpo.get("valor", "")), bool(corpo.get("falar", True)))
    except ValueError as exc:
        return JSONResponse({"ok": False, "erro": str(exc)})
    return JSONResponse({"ok": True, "tarefa": t.para_json()})


@app.post("/api/agenda/{id_}/{acao}")
async def api_agenda_acao(id_: str, acao: str) -> JSONResponse:
    ag = getattr(_loop_voz.assistant, "agendador", None) if _loop_voz else None
    if ag is None:
        return JSONResponse({"ok": False})
    fn = {"pausar": ag.pausar, "retomar": ag.retomar, "cancelar": ag.cancelar}.get(acao)
    if fn is None:
        return JSONResponse({"ok": False, "erro": f"ação desconhecida: {acao}"})
    return JSONResponse({"ok": bool(fn(id_)), "execucoes": ag.execucoes(id_, 5)})


@app.get("/api/skills")
async def api_skills() -> JSONResponse:
    skills = getattr(_loop_voz.assistant, "skills", None) if _loop_voz else None
    if skills is None:
        return JSONResponse({"skills": [], "problemas": [], "pasta": ""})
    return JSONResponse(skills.para_json())


@app.post("/api/skills/recarregar")
async def api_skills_recarregar() -> JSONResponse:
    skills = getattr(_loop_voz.assistant, "skills", None) if _loop_voz else None
    if skills is None:
        return JSONResponse({"ok": False})
    n = skills.carregar()
    return JSONResponse({"ok": True, "carregadas": n, **skills.para_json()})


@app.get("/api/plugins")
async def api_plugins() -> JSONResponse:
    plugins = getattr(_loop_voz.assistant, "plugins", None) if _loop_voz else None
    if plugins is None:
        return JSONResponse({"plugins": [], "problemas": [], "pasta": ""})
    return JSONResponse(plugins.para_json())


@app.post("/api/plugins/recarregar")
async def api_plugins_recarregar() -> JSONResponse:
    """Relê a pasta sem reiniciar o JARVIS — o ciclo de quem escreve plugin."""
    plugins = getattr(_loop_voz.assistant, "plugins", None) if _loop_voz else None
    if plugins is None:
        return JSONResponse({"ok": False, "erro": "plugins indisponíveis"})
    n = plugins.carregar()
    return JSONResponse({"ok": True, "carregados": n, **plugins.para_json()})


@app.get("/api/memoria")
async def api_memoria(q: str = "") -> JSONResponse:
    """Fatos guardados e, com ?q=, uma busca no histórico de conversas."""
    memoria = getattr(_loop_voz.assistant, "memoria", None) if _loop_voz else None
    if memoria is None:
        return JSONResponse({"fatos": [], "historico": [], "stats": {}})
    return JSONResponse({
        "fatos": [f.para_json() for f in memoria.listar(limite=100)],
        "historico": [o.para_json() for o in memoria.procurar(q, limite=30)]
                     if q.strip() else [],
        "stats": memoria.estatisticas(),
    })


@app.delete("/api/memoria/{id_fato}")
async def api_memoria_esquecer(id_fato: int) -> JSONResponse:
    memoria = getattr(_loop_voz.assistant, "memoria", None) if _loop_voz else None
    if memoria is None:
        return JSONResponse({"ok": False})
    return JSONResponse({"ok": memoria.esquecer(id_fato)})


# ---------------------------------------------------------------------------
# ACESSO REMOTO — o que o celular usa.
#
# Dois endpoints, de propósito:
#   /api/falar  manda uma frase e deixa o JARVIS inteiro decidir (RAG, modos,
#               aparelhos, tudo). É o "Ei Siri, Jarvis".
#   /api/casa   aperta um botão direto num aparelho, sem modelo nenhum no
#               caminho. É o atalho de tela inicial "Ligar TV": ~200 ms,
#               funciona com o Ollama descarregado.
#
# Ambos exigem token quando a ligação não vem do próprio PC. Ver core/remoto.py.
# ---------------------------------------------------------------------------
def _autorizado(request: Request, aceitar_codigo: bool = False,
                codigo_extra: str = "") -> bool:
    """O token é a regra; o código de 6 dígitos só abre a página de ajuda.

    `aceitar_codigo` é passado APENAS pela página /celular. A API nunca o
    aceita: um código curto existe para o primeiro acesso, não para virar
    uma segunda senha permanente e mais fraca.
    """
    cliente = getattr(request.client, "host", "") if request.client else ""
    if not remoto.exige_token(cliente):
        return True
    pasta = _pasta_dados()
    apresentado = _token_apresentado(request)
    if remoto.confere(remoto.token_atual(pasta, criar=False), apresentado):
        return True
    if aceitar_codigo and remoto.conferir_codigo(
            pasta, codigo_extra or request.query_params.get("c")):
        return True

    # REGISTRAR A RECUSA. Um 401 mudo obriga a adivinhar o que o celular
    # mandou — e na primeira vez que isso aconteceu aqui, a causa (uma URL
    # partida na cópia) só apareceu depois de meia hora de suposições. O
    # prefixo basta para reconhecer truncamento sem despejar segredo no log.
    recebido = (apresentado or "").strip()
    pista = (f"{recebido[:6]}…{len(recebido)} caracteres" if recebido
             else "nenhum token")
    _difundir(_registrar_log(f"acesso recusado de {cliente}: {pista}", "aviso"))
    return False


def _registrar_visita(request: Request, detalhe: str = "") -> None:
    """Anota que um pedido chegou de fora deste PC.

    EXISTE PARA RESPONDER A UMA PERGUNTA SÓ: "a Siri chegou a chamar?".
    Sem isto, um atalho que não dispara e um atalho que dispara e falha são
    indistinguíveis — dos dois lados vê-se apenas silêncio, e a depuração vira
    adivinhação sobre o aparelho que não se pode inspecionar.
    """
    cliente = getattr(request.client, "host", "") if request.client else ""
    if not remoto.exige_token(cliente):
        return                      # o próprio painel não polui o log
    agente = (request.headers.get("user-agent") or "")[:40]
    texto = f"pedido de {cliente} em {request.url.path}"
    if detalhe:
        texto += f" · {detalhe}"
    if agente:
        texto += f" · {agente}"
    _difundir(_registrar_log(texto))


def _turno_remoto(texto: str, falar: bool, limite_s: float,
                  rapido: bool = False) -> tuple:
    """Dispara o turno e devolve o que foi respondido.

    A ORDEM DAS DUAS PRIMEIRAS LINHAS É O TESTE INTEIRO. O pedido se registra
    ANTES de o turno começar: registrar depois é uma corrida que o assistente
    ganha sempre que responde rápido — e responder rápido é o objetivo do
    projeto. Quem chegasse atrasado esperaria os 45 segundos inteiros por uma
    resposta que já tinha passado.

    O casamento é pelo ECO da transcrição: sem ele, um pedido do celular
    capturaria a resposta de uma pergunta feita na frente do PC.
    """
    global _atrasado
    alvo = texto.strip().lower()
    # A MESMA PERGUNTA, OU "E ENTÃO?", DEPOIS DE UMA RESPOSTA ATRASADA.
    # Antes, "pergunte de novo" recomeçava a resposta do zero — e no CPU da
    # VPS ela voltava a não caber no prazo. Agora a resposta atrasada continua
    # a ser feita e fica guardada; a nova pergunta só a vai buscar.
    atrasado = _atrasado
    if atrasado is not None and (alvo == atrasado["alvo"]
                                 or PEDE_CONTINUACAO.match(alvo)):
        if atrasado["pronto"].wait(timeout=limite_s):
            _atrasado = None
            with _lock:
                if atrasado in _aguardando:
                    _aguardando.remove(atrasado)
            return atrasado["texto"], bool(atrasado["texto"]) and not atrasado.get("falhou")
        return _resposta_no_prazo(atrasado["parcial"]), False

    # PERGUNTA NOVA: a atrasada é abandonada. No CPU da VPS ela continuava a
    # ocupar o assistente, a nova passava também do prazo atrás dela, e ao fim
    # de três a fila enchia e tudo era recusado — a Siri "deixava de
    # funcionar". Quem pergunta outra coisa já desistiu da anterior.
    if atrasado is not None:
        _atrasado = None
        with _lock:
            if atrasado in _aguardando:
                _aguardando.remove(atrasado)
        if not atrasado["pronto"].is_set():
            _loop_voz.abandonar(atrasado["pedido"])

    pendente = {"eco": False, "texto": "", "parcial": "", "pedido": texto.strip(),
                "alvo": alvo, "pronto": threading.Event()}
    with _lock:
        _aguardando.append(pendente)
    completo = False
    try:
        if _loop_voz.processar_texto(texto, falar, rapido=rapido) is False:
            # Recusada (fila cheia). Esperar o prazo para depois dizer "ainda
            # estou a pensar" numa pergunta que nunca vai ser feita era mentir
            # — e "e então" esperaria por ela para sempre.
            with _lock:
                if pendente in _aguardando:
                    _aguardando.remove(pendente)
            return "Estou ocupado com outros pedidos. Tente daqui a pouco.", False
        # Devolve (texto, completo). "completo" separa a resposta inteira da
        # que foi cortada pelo prazo — o texto chega nos dois casos, mas o ok
        # tem de dizer a verdade.
        if pendente["pronto"].wait(timeout=limite_s):
            completo = True
            # Um turno que falhou (LLM fora, interrompido) devolve o aviso,
            # mas não é resposta: ok=False. Visto a 11/11: o aviso do PC
            # chegava à VPS como ok=True e era entregue como se fosse.
            return pendente["texto"], (bool(pendente["texto"])
                                       and not pendente.get("falhou"))
        # Prazo esgotado: o turno CONTINUA, e o pedido fica à espera da
        # resposta (em _aguardando) para a próxima pergunta a ir buscar. Só
        # um fica guardado: o anterior, se ainda lá estiver, sai.
        with _lock:
            if _atrasado is not None and _atrasado in _aguardando:
                _aguardando.remove(_atrasado)
        _atrasado = pendente
        return _resposta_no_prazo(pendente["parcial"]), False
    finally:
        if completo:
            with _lock:
                if pendente in _aguardando:
                    _aguardando.remove(pendente)


def _resposta_no_prazo(parcial: str) -> str:
    """O que devolver quando o prazo acaba antes da resposta.

    A Siri não espera para sempre, e quando desiste mostra "Ocorreu um erro"
    — que o usuário não consegue distinguir de uma falha real. Um prazo do
    lado do servidor, curto o suficiente para vencer a Siri, garante que ela
    recebe SEMPRE alguma coisa: o que já estiver escrito, cortado na última
    frase completa, ou um aviso honesto se ainda não houver nada.
    """
    limpo = " ".join(parcial.split())
    fim = max(limpo.rfind(". "), limpo.rfind("! "), limpo.rfind("? "))
    if limpo.endswith((".", "!", "?")):
        fim = len(limpo) - 1
    # Cortada, a resposta avisa que há mais: sem isto, "Olá." parecia a
    # resposta inteira, e o resto ficava perdido na VPS.
    if fim > 0:
        return limpo[:fim + 1] + " Diga \"e então\" para o resto."
    if limpo:
        return limpo + "… Diga \"e então\" para o resto."
    # A resposta continua a ser feita e fica guardada (ver _turno_remoto):
    # "e então" vai buscá-la sem começar de novo.
    return "Ainda estou a pensar. Diga \"e então\" daqui a uns segundos."


# ------------------------------------------------------- ponte com o PC
# Na VPS: o JARVIS do PC liga-se aqui (interfaces/ponte.py) e, enquanto está
# ligado, os pedidos da Siri vão para ele — que tem os arquivos, o ditado, a
# TV, o WhatsApp e a GPU. Sem PC, a VPS responde sozinha, como antes.
_ponte: Optional[WebSocket] = None
# Cada espera pertence à conexão que recebeu o pedido.  Sem essa associação,
# uma ponte que caiu deixava o pedido pendurado até o prazo inteiro e uma ponte
# nova poderia, por engano, acordar a espera antiga.
_ponte_pedidos: Dict[str, tuple["asyncio.Future", WebSocket]] = {}
_ponte_envio: Optional[asyncio.Lock] = None
# Folga para a ida e volta pela internet: o PC responde dentro do prazo
# dele (limite - folga) e a VPS ainda tem tempo de devolver à Siri.
FOLGA_PONTE_S = 1.5

# ------------------------------------------------- cadeia de cérebros (11/11)
# PC (qwen3:8b na GPU) → VPS (modelo pequeno no CPU) → frase honesta. Medido a
# 11/11: o 1.º turno do PC levou 20,7 s (RAM a paginar), o PC devolveu "Ainda
# estou a pensar…" e a VPS passou-o à Siri tal e qual — com um modelo dela
# pronto a responder em 1,4–6 s. Agora o PC tem um prazo que deixa à VPS o
# tempo de responder ela mesma, e tudo cabe no `limite_s` do pedido (a Siri
# desiste aos ~8 s).
#
# A reserva é o tempo guardado para a VPS; o mínimo impede que um `limite_s`
# pequeno deixe o PC sem hipótese nenhuma. Com limite 8: PC 3,5 s, VPS 4,5 s.
# Com limite 40 (WhatsApp): PC 35,5 s — aí a pressa não manda.
RESERVA_VPS_S = 4.5
PRAZO_PC_MIN_S = 2.5
# Prefixo FALADO, só quando o PC era esperado (ponte ligada ou acabada de
# cair) e foi a VPS a responder com o modelo dela: a resposta vem de um
# modelo mais fraco e sem os documentos, e quem ouve deve sabê-lo. Em todas
# as outras respostas, dizer quem respondeu seria ruído — fica no JSON
# ("respondeu") e no registo.
NOTA_SEM_PC = "Sem o PC: "
SEM_RESPOSTA = "Não consegui responder agora. Tente de novo daqui a pouco."

# Quedas da ponte vistas deste lado (VPS), para o registo e /api/ponte.
_ponte_quedas: List[float] = []
_ponte_ligada_em = 0.0
_ponte_caiu_em = 0.0
# Uma queda da ponte dura 2–3 s (o PC volta a ligar logo). Um pedido que
# chegue nesse intervalo espera um pouco pelo PC em vez de o dar por
# desligado; passada a janela, o PC está mesmo fora.
JANELA_RELIGAR_S = 8.0


def _reserva_vps() -> float:
    try:
        return max(0.0, float(os.environ.get("JARVIS_RESERVA_VPS_S", RESERVA_VPS_S)))
    except ValueError:
        return RESERVA_VPS_S


def _prazo_do_pc(limite: float) -> float:
    """Quanto a VPS espera pelo PC antes de responder ela mesma."""
    return max(PRAZO_PC_MIN_S, limite - _reserva_vps())


def _quedas_na_ultima_hora(quedas: List[float], agora: Optional[float] = None) -> int:
    agora = time.time() if agora is None else agora
    quedas[:] = [t for t in quedas if agora - t < 3600.0]
    return len(quedas)


async def _esperar_ponte(prazo: float) -> bool:
    """Depois de uma queda recente, espera até `prazo` s pelo regresso do PC."""
    if _ponte is not None:
        return True
    if not _ponte_caiu_em or time.monotonic() - _ponte_caiu_em > JANELA_RELIGAR_S:
        return False
    fim = time.monotonic() + max(0.0, prazo)
    while _ponte is None and time.monotonic() < fim:
        await asyncio.sleep(0.05)
    return _ponte is not None


async def _abandonar_no_pc(texto: str) -> None:
    """Diz ao PC que já ninguém espera por este turno (ver ponte.TIPO_ABANDONAR).

    Sem isto o PC continuava a gerar uma resposta que a VPS já deu: a GPU
    ocupada, a pergunta seguinte atrás dela na fila, e — com falar=True — o
    PC a falar na sala por cima do que o telemóvel já leu. Um PC antigo
    ignora o "tipo" que não conhece, e o turno é abandonado na pergunta
    seguinte, como antes.
    """
    ws = _ponte
    if ws is None or _ponte_envio is None:
        return
    try:
        async with _ponte_envio:
            await asyncio.wait_for(
                ws.send_json({"tipo": "abandonar", "texto": texto}), 2)
    except Exception:
        pass


def abandonar_pedido(texto: str) -> str:
    """No PC: a VPS desistiu de esperar por `texto` e respondeu ela mesma.

    Tira o pedido de quem espera e interrompe o turno (VoiceLoop.abandonar
    só toca na pergunta digitada com este texto, nunca numa fala do
    microfone). Devolve "fila", "turno" ou "".
    """
    global _atrasado
    alvo = (texto or "").strip().lower()
    if not alvo or _loop_voz is None:
        return ""
    with _lock:
        for p in list(_aguardando):
            if p.get("alvo") == alvo and not p["pronto"].is_set():
                _aguardando.remove(p)
                if _atrasado is p:
                    _atrasado = None
                # Acorda o /api/falar local que ainda esteja à espera: a
                # resposta dele já não vai a lado nenhum.
                p["falhou"] = True
                p["texto"] = p.get("texto") or "abandonado: a VPS respondeu"
                p["pronto"].set()
    try:
        return _loop_voz.abandonar((texto or "").strip()) or ""
    except Exception:
        return ""


def _falhar_pedidos_da_ponte(ws: WebSocket) -> None:
    """Libera os pedidos ainda pertencentes a uma ponte que se desconectou."""
    for pid, (futuro, dono) in list(_ponte_pedidos.items()):
        if dono is ws:
            _ponte_pedidos.pop(pid, None)
            if not futuro.done():
                futuro.set_result(None)


def _memoria_da_ponte():
    """A memória permanente deste lado (PC ou VPS), ou None se não subiu."""
    assistente = getattr(_loop_voz, "assistant", None) if _loop_voz else None
    memoria = getattr(assistente, "memoria", None)
    return memoria if hasattr(memoria, "aplicar_sync") else None


async def _enviar_memoria_ao_pc(ws: WebSocket, acao: str, itens: list) -> None:
    from interfaces.ponte import mensagens_memoria

    try:
        for msg in mensagens_memoria(acao, itens):
            # O mesmo cadeado dos pedidos: duas escritas no mesmo WebSocket
            # ao mesmo tempo corrompem a ligação.
            async with _ponte_envio:
                await asyncio.wait_for(ws.send_json(msg), 3)
    except Exception:
        pass        # a ponte caiu: no próximo arranque vai o estado inteiro


async def _ligar_memoria_ao_pc(ws: WebSocket):
    """Mesma memória nos dois (ver interfaces/ponte.py): observa os fatos
    desta VPS para os mandar ao PC e manda já o estado inteiro. Devolve a
    função que desliga o observador quando a ponte cai."""
    memoria = _memoria_da_ponte()
    if memoria is None:
        return lambda: None
    loop = asyncio.get_running_loop()

    def ao_mudar(itens: list) -> None:
        # Chamado por quem lembrou ou esqueceu: a thread do turno ou o
        # próprio event loop (DELETE do painel). Agendar serve aos dois.
        coro = _enviar_memoria_ao_pc(ws, "mudanca", itens)
        try:
            asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()            # o loop já fechou: o servidor está a sair

    cancelar = memoria.observar(ao_mudar)
    try:
        itens = await asyncio.to_thread(memoria.exportar_sync)
        await _enviar_memoria_ao_pc(ws, "estado", itens)
    except Exception:
        pass
    return cancelar


# Referências fortes às tarefas de envio em segundo plano (o asyncio só
# guarda referências fracas: sem isto uma tarefa podia ser recolhida a meio).
_tarefas_da_ponte: set = set()


def _avaliacoes_da_ponte():
    """A lista de testes e trabalhos deste lado (core/avaliacoes.loja)."""
    try:
        from core import avaliacoes

        return avaliacoes.loja(_pasta_dados())
    except Exception:
        return None


async def _enviar_avaliacoes_ao_pc(ws: WebSocket, itens: list) -> None:
    from interfaces.ponte import mensagem_avaliacoes

    try:
        async with _ponte_envio:
            await asyncio.wait_for(ws.send_json(mensagem_avaliacoes(itens)), 3)
    except Exception:
        pass        # a ponte caiu: no próximo arranque vai a lista inteira


async def _ligar_avaliacoes_ao_pc(ws: WebSocket):
    """Testes e trabalhos (ver interfaces/ponte.py, TIPO_AVALIACOES): manda
    já a lista desta VPS (o que se anotou pela Siri com o PC desligado) e
    cada mudança feita aqui. Devolve a função que desliga o observador."""
    lista = _avaliacoes_da_ponte()
    if lista is None:
        return lambda: None
    loop = asyncio.get_running_loop()

    def ao_mudar(itens: list) -> None:
        coro = _enviar_avaliacoes_ao_pc(ws, itens)
        try:
            asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()

    cancelar = lista.observar(ao_mudar)

    async def _estado_inicial() -> None:
        try:
            itens = await asyncio.to_thread(lista.exportar_sync)
            if itens:                   # lista vazia: não há o que fundir lá
                await _enviar_avaliacoes_ao_pc(ws, itens)
        except Exception:
            pass

    # Em segundo plano: ler o disco não pode atrasar a entrada no ciclo que
    # recebe do PC (um fecho que chegasse antes ficava sem resposta).
    tarefa = asyncio.create_task(_estado_inicial())
    _tarefas_da_ponte.add(tarefa)
    tarefa.add_done_callback(_tarefas_da_ponte.discard)
    return cancelar


async def _avaliacoes_do_pc(msg: dict) -> None:
    from interfaces.ponte import aplicar_mensagem_avaliacoes

    try:
        n = await asyncio.to_thread(aplicar_mensagem_avaliacoes, _avaliacoes_da_ponte(), msg)
    except Exception as exc:
        _difundir(_registrar_log(
            f"testes e trabalhos vindos do PC recusados: {type(exc).__name__}", "aviso"))
        return
    if n:
        _difundir(_registrar_log(f"testes e trabalhos: {n} vindo{'s' if n != 1 else ''} do PC"))


async def _aviso_do_pc(msg: dict) -> None:
    """Mensagens com "tipo" vindas do PC. Só a memória é conhecida; o resto
    (de um PC mais novo) é ignorado sem derrubar a ponte."""
    if msg.get("tipo") == "whatsapp":
        # Um lembrete que tocou no PC: a VPS é quem chega à Evolution.
        texto = str(msg.get("texto") or "")[:1000]
        if texto:
            ok = await asyncio.to_thread(avisar_no_whatsapp, texto)
            _difundir(_registrar_log("whatsapp: aviso do PC " +
                                     ("enviado" if ok else "sem canal configurado")))
        return
    if msg.get("tipo") == "avaliacoes":
        await _avaliacoes_do_pc(msg)
        return
    if msg.get("tipo") == "contatos":
        caminho = _pasta_dados() / "contatos.json"

        def guardar():
            try:
                antes = caminho.read_bytes()
            except OSError:
                antes = None
            n = _guardar_contatos_do_pc(msg.get("itens"))
            try:
                return n, caminho.read_bytes() != antes
            except OSError:
                return n, True

        n, mudou = await asyncio.to_thread(guardar)
        # A agenda vem a CADA ligação (o PC não sabe se a VPS é nova), mas o
        # registo só fala quando ela mudou: a 11/11, com a ponte a cair de
        # minuto a minuto, "contactos: 44 vindos do PC" enchia as 200 linhas
        # e empurrava para fora as que explicavam as quedas.
        if n is not None and mudou:
            _difundir(_registrar_log(f"contactos: {n} vindos do PC"))
        return
    if msg.get("tipo") in ("saude_pc", "vou_desligar"):
        # Para a vigia (core/vigia.py): o resumo da saúde do PC e a despedida.
        if _vigia is not None:
            await asyncio.to_thread(_vigia.mensagem_do_pc, msg)
        return
    if msg.get("tipo") != "memoria":
        return
    from interfaces.ponte import aplicar_mensagem_memoria

    try:
        n = await asyncio.to_thread(aplicar_mensagem_memoria,
                                    _memoria_da_ponte(), msg)
    except Exception as exc:
        _difundir(_registrar_log(
            f"memória vinda do PC recusada: {type(exc).__name__}", "aviso"))
        return
    if n:
        _difundir(_registrar_log(f"memória: {n} alteraç{'ões' if n != 1 else 'ão'}"
                                 f" vinda{'s' if n != 1 else ''} do PC"))


@app.post("/api/ponte/parear")
async def api_ponte_parear(request: Request) -> JSONResponse:
    """O PC troca o código de 6 dígitos pelo token (ver ponte.parear)."""
    try:
        corpo = await request.json()
    except Exception:
        corpo = {}
    pasta = _pasta_dados()
    if not remoto.conferir_codigo(pasta, str(corpo.get("codigo", ""))):
        _difundir(_registrar_log("ponte: código de pareamento errado", "aviso"))
        return JSONResponse({"ok": False, "erro": "código inválido"}, status_code=401)
    _difundir(_registrar_log("ponte: PC pareado"))
    return JSONResponse({"ok": True, "token": remoto.token_atual(pasta)})


@app.websocket("/api/ponte")
async def ponte_do_pc(ws: WebSocket) -> None:
    global _ponte, _ponte_envio, _ponte_ligada_em, _ponte_caiu_em
    passa, _status, motivo = _veredito(ws)
    if not passa:
        _difundir(_registrar_log(f"ponte recusada: {motivo}", "aviso"))
        await ws.close(code=1008)
        return
    await ws.accept()
    if _ponte_envio is None:
        _ponte_envio = asyncio.Lock()
    anterior, _ponte = _ponte, ws
    if anterior is not None:
        try:
            await anterior.close()          # um PC só: a ligação nova manda
        except Exception:
            pass
    ligada_em = _ponte_ligada_em = time.monotonic()
    _difundir(_registrar_log("ponte: o PC ligou-se — a Siri passa a ir para o PC"))
    desligar_memoria = lambda: None      # noqa: E731
    # O PORQUÊ deste lado (11/11): o `except Exception: pass` que aqui estava
    # escondia tudo — e o uvicorn, quando o endpoint sai sem fechar, corta o
    # TCP sem quadro de fecho, que o PC vê como 1006. Uma exceção NOSSA e uma
    # queda da rede ficavam iguais nos dois registos.
    porque = "fim"
    desligar_avaliacoes = lambda: None   # noqa: E731
    try:
        desligar_memoria = await _ligar_memoria_ao_pc(ws)
        desligar_avaliacoes = await _ligar_avaliacoes_ao_pc(ws)
        while True:
            msg = await ws.receive_json()
            if not isinstance(msg, dict):
                continue
            if "tipo" in msg:
                # Aviso (memória), não resposta: não tem "id" nem acorda
                # ninguém à espera em _ponte_pedidos. Um aviso que falhe
                # (disco, Evolution) não derruba a ligação.
                try:
                    await _aviso_do_pc(msg)
                except Exception as exc:
                    _difundir(_registrar_log(
                        f"ponte: aviso do PC falhou ({type(exc).__name__})", "aviso"))
                continue
            pendente = _ponte_pedidos.pop(str(msg.get("id")), None)
            futuro = pendente[0] if pendente is not None else None
            if futuro is not None and not futuro.done():
                futuro.set_result(msg.get("corpo") or {})
    except WebSocketDisconnect as exc:
        # 1005/1006 = o TCP caiu sem quadro de fecho (rede, proxy); outro
        # código = o PC fechou de propósito e disse porquê.
        porque = f"código {exc.code}"
    except Exception as exc:
        porque = f"{type(exc).__name__}: {str(exc)[:60]}"
    except asyncio.CancelledError:
        # O servidor a sair (ou o TestClient a fechar) cancela o endpoint:
        # não é queda da rede nem fecho do PC — e tem de se propagar.
        porque = "cancelada pelo servidor"
        raise
    finally:
        # Acorda já quem estava à espera deste PC.  Retornar None preserva o
        # contrato de _pedir_ao_pc e permite ao endpoint usar o fallback local
        # sem esperar pelo timeout remoto.
        desligar_memoria()
        desligar_avaliacoes()
        _falhar_pedidos_da_ponte(ws)
        _ponte_quedas.append(time.time())
        quedas = _quedas_na_ultima_hora(_ponte_quedas)
        durou = time.monotonic() - ligada_em
        if _ponte is ws:
            _ponte = None
            _ponte_caiu_em = time.monotonic()
            _difundir(_registrar_log(
                f"ponte: o PC desligou-se ({porque}; durou {durou:.0f} s; "
                f"{quedas} queda{'s' if quedas != 1 else ''} na última hora) "
                f"— respondo eu", "aviso"))
        else:
            # Já havia ligação nova: o PC voltou antes de esta dar pela queda.
            _difundir(_registrar_log(
                f"ponte: ligação antiga trocada pela nova ({porque}; durou "
                f"{durou:.0f} s; {quedas} na última hora)"))


@app.get("/api/ponte")
async def api_ponte_estado(request: Request) -> JSONResponse:
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    corpo = {"ligada": _ponte is not None,
             # Quedas vistas por este servidor (na VPS: ligações do PC que
             # acabaram). Para conferir ao vivo se a ponte estabilizou.
             "quedas_1h": _quedas_na_ultima_hora(_ponte_quedas)}
    if _ponte is not None:
        corpo["ligada_ha_s"] = round(time.monotonic() - _ponte_ligada_em)
    if _ponte_cliente is not None:
        # No PC: o lado que liga para fora (interfaces/ponte.py).
        corpo["cliente"] = _ponte_cliente.estado()
    return JSONResponse(corpo)


async def _pedir_ao_pc(rota: str, corpo: dict, prazo: float) -> Optional[dict]:
    """O corpo da resposta do PC, ou None se não há ponte ou ela falhou."""
    ws = _ponte
    if ws is None or _ponte_envio is None:
        return None
    import secrets

    pid = secrets.token_hex(8)
    futuro = asyncio.get_running_loop().create_future()
    _ponte_pedidos[pid] = (futuro, ws)
    try:
        async with _ponte_envio:
            await asyncio.wait_for(ws.send_json({"id": pid, "rota": rota,
                                                 "corpo": corpo}), 3)
        return await asyncio.wait_for(futuro, prazo)
    except Exception:
        return None
    finally:
        _ponte_pedidos.pop(pid, None)


# ------------------------------------------------------- canal WhatsApp
# O dono fala com o JARVIS por áudio ou texto no WhatsApp (core/canal_whatsapp).
# A Evolution chama /api/whatsapp/<segredo>; o segredo é gerado aqui e só
# aparece a quem tem a consola (python jarvis.py whatsapp).
ARQUIVO_SEGREDO_WHATSAPP = "whatsapp_segredo.txt"
ARQUIVO_CANAL_WHATSAPP = "whatsapp_canal.json"
_whatsapp_vistos = None
_whatsapp_voz = {}
# Até quando ignorar notas de voz "minhas" (a que o JARVIS acabou de mandar
# pode chegar pelo webhook antes de a Evolution devolver o id).
_whatsapp_falando_ate = 0.0


def segredo_whatsapp(pasta: Path, criar: bool = True) -> str:
    import secrets

    caminho = Path(pasta) / ARQUIVO_SEGREDO_WHATSAPP
    try:
        atual = caminho.read_text(encoding="utf-8").strip()
        if atual:
            return atual
    except OSError:
        pass
    if not criar:
        return ""
    novo = secrets.token_urlsafe(24)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(novo, encoding="utf-8")
    return novo


def _dono_whatsapp() -> str:
    from core.canal_whatsapp import DONO_PADRAO

    return os.environ.get("JARVIS_WHATSAPP_DONO", "").strip() or DONO_PADRAO


@app.post("/api/whatsapp/{segredo}/{evento_no_caminho}")
async def api_whatsapp_por_evento(segredo: str, evento_no_caminho: str,
                                  request: Request) -> JSONResponse:
    """Com "Webhook by Events" ligado, a Evolution chama URL/<nome-do-evento>
    (ex.: …/messages-upsert). O corpo é o mesmo."""
    return await api_whatsapp(segredo, request)


@app.post("/api/whatsapp/{segredo}")
async def api_whatsapp(segredo: str, request: Request) -> JSONResponse:
    """Webhook da Evolution (direto, ou reencaminhado pelo n8n)."""
    global _whatsapp_vistos
    import hmac

    from core.canal_whatsapp import Vistos, deve_responder, extrair

    certo = segredo_whatsapp(_pasta_dados(), criar=False)
    if not certo or not hmac.compare_digest(certo, segredo):
        _difundir(_registrar_log("whatsapp: webhook com segredo errado", "aviso"))
        return JSONResponse({"ok": False}, status_code=401)
    try:
        corpo = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "erro": "corpo inválido"}, status_code=400)
    entrada = extrair(corpo)
    from adapters import evolution
    from core.canal_whatsapp import e_do_dono

    evento = str((corpo.get("body") or corpo).get("event", "?") if isinstance(corpo, dict)
                 else "?")[:40]
    if entrada is None or entrada.tipo == "outro":
        _anotar_webhook(evento, entrada, False, "sem texto/áudio ou evento sem interesse")
        return JSONResponse({"ok": True, "ignorado": True})

    if not entrada.numero and entrada.lid and \
            entrada.lid == await asyncio.to_thread(_lid_do_dono, entrada):
        entrada.numero = _dono_whatsapp()
    do_dono = e_do_dono(entrada.numero, _dono_whatsapp())
    if not deve_responder(entrada, _dono_whatsapp(), evolution.foi_enviada,
                          _whatsapp_falando_ate, time.time()):
        # Outras pessoas (e, no número pessoal, as conversas do dono com
        # elas): nem uma palavra chega ao JARVIS, nem ao registo.
        _anotar_webhook(evento, entrada, do_dono,
                        "eco do JARVIS" if do_dono else "não é o dono")
        return JSONResponse({"ok": True, "ignorado": True})
    if _whatsapp_vistos is None:
        _whatsapp_vistos = Vistos()
    if not _whatsapp_vistos.novo(entrada.msg_id):
        _anotar_webhook(evento, entrada, True, "repetido")
        return JSONResponse({"ok": True, "repetido": True})
    _anotar_webhook(evento, entrada, True, "a responder")
    # Responde JÁ à Evolution (ela reenvia se esperar demais) e trata depois.
    asyncio.get_running_loop().create_task(_tratar_whatsapp(entrada))
    return JSONResponse({"ok": True})


_whatsapp_lid_dono: Dict[str, str] = {}


def _lid_do_dono(entrada) -> str:
    """O @lid do dono (dígitos), perguntado uma vez à Evolution e guardado.

    Só a Evolution responde por ele, com o token da instância que veio no
    webhook; um @lid qualquer nunca passa por dono sem esta igualdade.
    JARVIS_WHATSAPP_LID força o valor (se a Evolution não o souber dizer)."""
    fixo = "".join(c for c in os.environ.get("JARVIS_WHATSAPP_LID", "") if c.isdigit())
    if fixo:
        return fixo
    with _lock:
        guardado = _whatsapp_lid_dono.get(entrada.instancia)
    if guardado:
        return guardado
    if not entrada.instancia or not entrada.apikey:
        return ""
    from adapters import evolution

    lid = evolution.lid_do_numero(entrada.instancia, entrada.apikey, _dono_whatsapp())
    if lid:
        with _lock:
            _whatsapp_lid_dono[entrada.instancia] = lid
    return lid


_whatsapp_diagnostico: List[dict] = []


def _anotar_webhook(evento: str, entrada, do_dono: bool, decisao: str) -> None:
    """O que chegou e o que se decidiu — SEM números nem texto.

    Visto a 10/10: "as features do WhatsApp não funcionam" e o registo não
    dizia nada, porque tudo o que se ignora é ignorado em silêncio (de
    propósito: são as conversas privadas do dono). Isto diz só o tipo de
    evento e o porquê, que é o que falta para saber onde a mensagem morreu.
    """
    resumo = {"ts": time.time(), "evento": evento,
              "tipo": getattr(entrada, "tipo", "-"),
              "de_mim": bool(getattr(entrada, "de_mim", False)),
              "so_lid": bool(getattr(entrada, "lid", "")),
              "do_dono": bool(do_dono), "decisao": decisao}
    with _lock:
        _whatsapp_diagnostico.append(resumo)
        del _whatsapp_diagnostico[:-30]
    if do_dono:
        _difundir(_registrar_log(f"whatsapp: {evento} {resumo['tipo']} do dono → {decisao}"))


@app.get("/api/whatsapp-diagnostico")
async def api_whatsapp_diagnostico(request: Request) -> JSONResponse:
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    pasta = _pasta_dados()
    with _lock:
        ultimos = list(_whatsapp_diagnostico)
    return JSONResponse({
        "segredo_criado": bool(segredo_whatsapp(pasta, criar=False)),
        "canal_guardado": (pasta / ARQUIVO_CANAL_WHATSAPP).exists(),
        "evolution": __import__("adapters.evolution", fromlist=["x"]).url_base(),
        "dono": _dono_whatsapp()[-3:],
        "webhooks": ultimos})


def _guardar_canal(entrada) -> None:
    """Instância e token, para os avisos que nascem do JARVIS (lembretes)."""
    if not entrada.instancia or not entrada.apikey:
        return
    try:
        caminho = _pasta_dados() / ARQUIVO_CANAL_WHATSAPP
        caminho.write_text(json.dumps({"instancia": entrada.instancia,
                                       "apikey": entrada.apikey,
                                       "lid": getattr(entrada, "lid", "")}),
                           encoding="utf-8")
    except OSError:
        pass


def avisar_no_whatsapp(texto: str) -> bool:
    """Manda uma mensagem ao dono pelo WhatsApp (ex.: um lembrete que tocou)."""
    from adapters import evolution

    try:
        canal = json.loads((_pasta_dados() / ARQUIVO_CANAL_WHATSAPP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return _enviar_ao_dono(evolution.enviar_texto, canal["instancia"], canal["apikey"],
                           canal.get("lid", ""), texto)


def _enviar_ao_dono(enviar, inst: str, chave: str, lid: str, conteudo) -> bool:
    """Para a conversa por onde o dono fala.

    Visto a 10/10: a conversa "Tu" vem pelo @lid; a resposta mandada para o
    número (…@s.whatsapp.net) chegava ao iPhone como "A aguardar mensagem" e
    só abria 3 minutos depois. Pelo mesmo @lid chega já. Se a Evolution
    recusar o @lid, vai pelo número, como antes."""
    if lid and enviar(inst, chave, f"{lid}@lid", conteudo):
        return True
    return enviar(inst, chave, _dono_whatsapp(), conteudo)


def _voz_do_servidor():
    """Transcritor e locutor da VPS, criados uma vez (os modelos são pesados)."""
    if not _whatsapp_voz and _cfg is not None:
        from adapters.voz_servidor import Locutor, Transcritor

        _whatsapp_voz["ouvir"] = Transcritor(_cfg.audio, _cfg.paths.models)
        _whatsapp_voz["falar"] = Locutor(_cfg.audio, _cfg.paths.models)
    return _whatsapp_voz.get("ouvir"), _whatsapp_voz.get("falar")


async def _tratar_whatsapp(entrada) -> None:
    from adapters import evolution
    from core.canal_whatsapp import (AVISO_CHAMADA, AVISO_SEM_AUDIO, MARCA, fatias,
                                     limpar_para_whatsapp)
    from core.generator import limpar_para_fala

    laco = asyncio.get_running_loop()
    numero = _dono_whatsapp()
    inst, chave = entrada.instancia, entrada.apikey

    def mandar_texto(texto: str) -> None:
        # A marca 🤖: no número pessoal, sem ela o JARVIS responderia a si mesmo.
        for parte in fatias(MARCA + texto):
            _enviar_ao_dono(evolution.enviar_texto, inst, chave, entrada.lid, parte)

    try:
        await laco.run_in_executor(None, _guardar_canal, entrada)
        if entrada.tipo == "chamada":
            _difundir(_registrar_log("whatsapp: chamada do dono — pedi um áudio"))
            await laco.run_in_executor(None, mandar_texto, AVISO_CHAMADA)
            return

        texto = entrada.texto
        if entrada.tipo == "audio":
            await laco.run_in_executor(None, evolution.marcar_a_gravar, inst, chave,
                                       f"{entrada.lid}@lid" if entrada.lid else numero)
            bruto = b""
            if entrada.audio_base64:
                import base64

                try:
                    bruto = base64.b64decode(entrada.audio_base64)
                except Exception:
                    bruto = b""
            if not bruto:
                bruto = await laco.run_in_executor(
                    None, evolution.baixar_midia, inst, chave, entrada.chave)
            ouvir, _ = _voz_do_servidor()
            texto = await laco.run_in_executor(None, ouvir.transcrever, bruto) if ouvir else ""
            if not texto:
                await laco.run_in_executor(None, mandar_texto, AVISO_SEM_AUDIO)
                return
        _difundir(_registrar_log(f"whatsapp ({entrada.tipo}): \"{texto[:60]}\""))

        r = await _atender(texto, False, True, 40.0)
        resposta = limpar_para_whatsapp(limpar_para_fala(r["texto"]).strip() or r["texto"])
        if not resposta:
            return
        if r.get("abrir"):
            # No WhatsApp não há atalho que abra o endereço: vai como link,
            # e um toque no iPhone abre-o (liga, abre a app, toca a música).
            await laco.run_in_executor(None, mandar_texto,
                                       f"{resposta}\n{r['abrir']}")
            return

        if entrada.tipo == "audio":
            _, falar = _voz_do_servidor()
            try:
                wav = await laco.run_in_executor(None, falar.falar, resposta)
                global _whatsapp_falando_ate
                _whatsapp_falando_ate = time.time() + 20.0
                if await laco.run_in_executor(None, _enviar_ao_dono, evolution.enviar_audio,
                                              inst, chave, entrada.lid, wav):
                    return
            except Exception as exc:
                _difundir(_registrar_log(f"whatsapp: sem voz ({type(exc).__name__}: {exc})",
                                         "aviso"))
        await laco.run_in_executor(None, mandar_texto, resposta)
    except Exception as exc:
        _difundir(_registrar_log(f"whatsapp: falhou ({type(exc).__name__}: {exc})", "erro"))


@app.post("/api/falar")
async def api_falar(request: Request) -> JSONResponse:
    """Um turno vindo de fora: celular, atalho do iOS, qualquer cliente HTTP."""
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    if _loop_voz is None:
        return JSONResponse({"ok": False, "erro": "assistente não está no ar"},
                            status_code=503)
    try:
        corpo = await request.json()
    except Exception:
        corpo = {}
    texto = str(corpo.get("texto", "")).strip()
    _registrar_visita(request, f'"{texto[:40]}"' if texto else "SEM TEXTO")
    if not texto:
        return JSONResponse({"ok": False, "erro": "sem texto"}, status_code=400)

    # falar=True: o PC responde em voz alta na sala. False: só devolve o texto,
    # para o celular ler com a voz dele — que é o que faz sentido de fone.
    falar = bool(corpo.get("falar", True))
    esperar = bool(corpo.get("esperar", True))
    rapido = bool(corpo.get("rapido", False))
    try:
        limite = float(corpo.get("limite_s", 45))
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "erro": "limite_s inválido"}, status_code=400)
    if not math.isfinite(limite) or limite <= 0:
        return JSONResponse({"ok": False, "erro": "limite_s inválido"}, status_code=400)

    if not esperar:
        laco = asyncio.get_running_loop()
        await laco.run_in_executor(None, _loop_voz.processar_texto, texto, falar)
        return JSONResponse({"ok": True, "texto": ""})

    r = await _atender(texto, falar, rapido, limite)
    return _responder_falar(request, r["texto"], r["ok"], r.get("abrir", ""),
                            r.get("respondeu", ""))


@app.post("/api/computer_use")
async def api_computer_use(request: Request) -> JSONResponse:
    """Ação física no ecrã deste PC (core/computer_use.py):
    {"action": "click_element", "target_description": "Botão Enviar",
     "coordinates": {"x": 0.45, "y": 0.82}, "verify_success": true}.
    O porteiro já exigiu o token (ou o localhost)."""
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    try:
        corpo = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "erro": "JSON inválido"}, status_code=400)
    if not isinstance(corpo, dict):
        return JSONResponse({"ok": False, "erro": "o corpo tem de ser um objeto"},
                            status_code=400)
    from core import computer_use

    _registrar_visita(request, f"computer_use {str(corpo.get('action'))[:20]}")
    laco = asyncio.get_running_loop()
    r = await laco.run_in_executor(None, computer_use.executar, corpo)
    return JSONResponse(r, status_code=200 if r.get("ok") else 422)


@app.post("/api/mostrar")
async def api_mostrar(request: Request) -> JSONResponse:
    """Mostra um texto no painel SEM turno nem voz.

    Para quem está fora do JARVIS e quer só avisar — o servidor MCP
    (interfaces/mcp_jarvis.py), quando o Claude Code termina uma tarefa.
    Passar por /api/falar faria o texto virar uma PERGUNTA ao assistente.
    """
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    try:
        corpo = await request.json()
    except Exception:
        corpo = {}
    texto = " ".join(str(corpo.get("texto", "")).split())[:500]
    if not texto:
        return JSONResponse({"ok": False, "erro": "sem texto"}, status_code=400)
    origem = re.sub(r"[^\w .-]", "", str(corpo.get("origem") or "Claude"))[:30] or "Claude"
    _difundir({"tipo": "mensagem_externa", "texto": texto, "origem": origem,
               "ts": time.time()})
    _difundir(_registrar_log(f"{origem}: {texto}"))
    return JSONResponse({"ok": True})


def _contatos_locais():
    """Os contactos deste JARVIS (no PC, os do WhatsApp), ou None."""
    mensageiro = getattr(getattr(_loop_voz, "assistant", None), "mensageiro", None)
    contatos = getattr(mensageiro, "contatos", None)
    if contatos is not None:
        return contatos
    try:
        from core.mensagens import ARQUIVO_CONTATOS, Contatos

        caminho = _pasta_dados() / ARQUIVO_CONTATOS
        return Contatos(caminho) if caminho.exists() else None
    except Exception:
        return None


def _guardar_contatos_do_pc(itens) -> Optional[int]:
    """A agenda do PC, para a VPS saber quem é o "Papai" (ver ponte.TIPO_CONTATOS)."""
    from core.mensagens import ARQUIVO_CONTATOS, numero_valido
    from interfaces.ponte import MAX_CONTATOS

    if not isinstance(itens, list):
        return None
    limpos = []
    for c in itens[:MAX_CONTATOS]:
        if not isinstance(c, dict):
            continue
        nome = str(c.get("nome") or "").strip()[:80]
        numero = "".join(ch for ch in str(c.get("numero") or "") if ch.isdigit())
        apelidos = [str(a).strip()[:40] for a in (c.get("apelidos") or [])
                    if isinstance(a, str) and a.strip()][:10]
        if nome and numero_valido(numero):
            limpos.append({"nome": nome, "numero": numero, "apelidos": apelidos})
    caminho = _pasta_dados() / ARQUIVO_CONTATOS
    try:
        caminho.write_text(json.dumps({"contatos": limpos}, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    except OSError:
        return None
    return len(limpos)


_mensageiro_vps = None


def _enviar_pela_evolution(numero: str, texto: str):
    """(enviada?, explicação) — o `enviar` do Mensageiro da VPS."""
    from adapters import evolution

    try:
        canal = json.loads((_pasta_dados() / ARQUIVO_CANAL_WHATSAPP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "o WhatsApp ainda não está ligado à VPS"
    if evolution.enviar_texto(canal["instancia"], canal["apikey"], numero, texto):
        return True, ""
    return False, "a Evolution não aceitou a mensagem"


def _mensagem_na_vps(texto: str) -> Optional[str]:
    """Pedidos de mensagem tratados na VPS, pela Evolution, ou None.

    Visto a 10/10: "manda mensagem ao Papai" ia pela ponte ao PC, que dizia
    "enviada" depois de carregar em Enter no WhatsApp Desktop — e nada saía.
    Com a Evolution ligada, a VPS envia ela mesma (também com o PC
    desligado), com a mesma conversa: contacto, texto, "Confirma?", "sim".
    """
    global _mensageiro_vps
    from core.generator import remover_vocativo
    from core.mensagens import ARQUIVO_CONTATOS, Contatos, Mensageiro, detectar

    pasta = _pasta_dados()
    if not _sou_a_vps() or not (pasta / ARQUIVO_CANAL_WHATSAPP).exists():
        return None
    ordem = remover_vocativo(texto or "").strip()
    if _mensageiro_vps is None:
        _mensageiro_vps = Mensageiro(pasta, enviar=_enviar_pela_evolution,
                                     codigo_pais=os.environ.get("JARVIS_CODIGO_PAIS", "351"))
    m = _mensageiro_vps
    if m.aguardando:
        resposta = m.continuar(ordem)
    else:
        cmd = detectar(ordem)
        if cmd is None or cmd[0] != "iniciar":
            return None
        m.contatos = Contatos(pasta / ARQUIVO_CONTATOS)   # a última vinda do PC
        resposta = m.iniciar(cmd[1], cmd[2])
    _difundir(_registrar_log(f"mensagem (VPS): {resposta[:120]}"))
    return resposta


def _info_na_vps(texto: str) -> Optional[str]:
    """A resposta de core/info_agora para este pedido (só na VPS), ou None."""
    if not _sou_a_vps():
        return None
    from core import info_agora

    pedido = info_agora.detectar(texto)
    if pedido is None:
        return None
    if _mudanca_para_o_pc(pedido):
        return None
    resposta = info_agora.responder(pedido, _cfg, getattr(_loop_voz, "assistant", None))
    _difundir(_registrar_log(f"agora (VPS, {pedido[0]}): {resposta[:100]}"))
    return resposta


def _mudanca_para_o_pc(pedido) -> bool:
    """"Tenho teste de…", "já fiz o teste…" com a ponte de pé: vai ao PC pela
    ponte (é ele a fonte da lista e quem marca os lembretes de estudo). Sem
    ponte, a VPS guarda, e a lista segue para o PC quando ele se ligar."""
    if _ponte is None or not pedido or pedido[0] != "avaliacoes":
        return False
    from core.avaliacoes import e_mudanca

    return e_mudanca(pedido[1])


def _agendada_na_vps(pergunta: str) -> bool:
    """Tarefa agendada que vai ao WhatsApp em vez de ser falada (ver
    VoiceLoop.entregar_agendada). Os lembretes têm caminho próprio."""
    if pergunta.strip().lower().startswith("lembrete"):
        return False
    if not (_pasta_dados() / ARQUIVO_CANAL_WHATSAPP).exists():
        return False
    from core import info_agora

    pedido = info_agora.detectar(pergunta)
    if pedido is None:
        return False
    texto = info_agora.responder(pedido, _cfg, getattr(_loop_voz, "assistant", None))
    return bool(avisar_no_whatsapp(texto))


_bom_dia = None


def _iniciar_bom_dia() -> None:
    """O bom dia diário no WhatsApp (core/bom_dia.py). Só na VPS."""
    global _bom_dia
    from core import bom_dia

    hora = bom_dia.hora_marcada()
    if hora is None or _bom_dia is not None:
        return
    assistente = getattr(_loop_voz, "assistant", None)
    _bom_dia = bom_dia.RotinaBomDia(
        _pasta_dados(), enviar=avisar_no_whatsapp,
        montar=lambda: bom_dia.montar_mensagem(_cfg, assistente),
        tem_canal=lambda: (_pasta_dados() / ARQUIVO_CANAL_WHATSAPP).exists(),
        hora=hora, registar=lambda t: _difundir(_registrar_log(t)))
    _bom_dia.iniciar()
    _registrar_log(f"bom dia no WhatsApp às {hora[0]:02d}:{hora[1]:02d}")


def _eu() -> str:
    """Quem é este JARVIS na cadeia de cérebros: "vps" ou "pc"."""
    return "vps" if _sou_a_vps() else "pc"


def _precisa_do_pc(texto: str) -> Optional[str]:
    """O que este pedido só se faz no PC ("a TV", "o ditado"…), ou None."""
    from core.tools import pedido_do_pc

    precisa = pedido_do_pc(texto)
    # Lembretes a VPS faz sozinha quando há WhatsApp: é por lá que avisa.
    if precisa == "lembretes" and (_pasta_dados() / ARQUIVO_CANAL_WHATSAPP).exists():
        precisa = None
    return precisa


def _continua_aqui(texto: str) -> bool:
    """"E então?" (ou a mesma pergunta) para uma resposta que ESTE lado ficou
    a dever. Com a cadeia, a resposta atrasada pode ser da VPS mesmo com o PC
    ligado; mandar o "e então" ao PC era perguntar a quem não sabe de nada."""
    atrasado = _atrasado
    alvo = texto.strip().lower()
    return atrasado is not None and bool(alvo == atrasado["alvo"]
                                         or PEDE_CONTINUACAO.match(alvo))


async def _atender(texto: str, falar: bool, rapido: bool, limite: float) -> dict:
    """{"texto", "ok", "abrir", "respondeu"} para um pedido de fora — Siri ou
    WhatsApp.

    O MESMO caminho para os dois, e uma cadeia que nunca fica calada: com a
    ponte responde o PC; se ele demora ou falha, a VPS com o modelo dela; se
    nem esse responde, uma frase a dizê-lo. "abrir" é um endereço para o
    iPhone abrir (ligar, abrir uma app, tocar música — ver core/iphone.py);
    "respondeu" diz quem respondeu ("pc" ou "vps").
    """
    inicio = time.monotonic()
    r = await _cadeia_de_cerebros(texto, falar, rapido, limite, inicio)
    r.setdefault("abrir", "")
    r.setdefault("respondeu", _eu())
    # Nunca vazio: a Siri lê o vazio como "Ocorreu um erro".
    if not str(r.get("texto") or "").strip() and not r["abrir"]:
        r["texto"], r["ok"] = SEM_RESPOSTA, False
    if r.pop("registar", False) or _sou_a_vps():
        _difundir(_registrar_log(
            f"respondeu: {r['respondeu']} em {time.monotonic() - inicio:.1f} s"
            + (f" ({r['porque']})" if r.get("porque") else "")
            + ("" if r["ok"] else " [incompleta]")))
    r.pop("porque", None)
    return r


async def _cadeia_de_cerebros(texto: str, falar: bool, rapido: bool,
                              limite: float, inicio: float) -> dict:
    # Mensagens para outras pessoas: a VPS, pela Evolution — antes da ponte.
    resposta = await asyncio.to_thread(_mensagem_na_vps, texto)
    if resposta is not None:
        return {"texto": resposta, "ok": True}

    # Tempo, câmbio, bitcoin, manchetes e o resumo do dia: a VPS vê-os ela
    # mesma (core/info_agora.py), também com o PC ligado — ir a casa pela
    # ponte para trazer o mesmo número só acrescentava segundos.
    resposta = await asyncio.to_thread(_info_na_vps, texto)
    if resposta is not None:
        return {"texto": resposta, "ok": True}

    # PC ligado pela ponte: é ele quem responde (arquivos, ditado, TV,
    # WhatsApp, GPU). Se demorar, falhar ou a ponte cair a meio, a VPS
    # responde sozinha — menos o que só o PC sabe fazer.
    pc_esperado = False
    porque = ""
    if not _continua_aqui(texto):
        precisa = None
        if _ponte is None and _ponte_caiu_em:
            # A ponte caiu há segundos e o PC está a voltar (2–3 s): vale a
            # pena esperar um pouco. O que só o PC faz espera mais.
            precisa = _precisa_do_pc(texto)
            await _esperar_ponte(min(JANELA_RELIGAR_S, limite / 2) if precisa
                                 else max(0.0, _prazo_do_pc(limite) - PRAZO_PC_MIN_S))
            pc_esperado = _ponte is None and (
                time.monotonic() - _ponte_caiu_em <= JANELA_RELIGAR_S)
        if _ponte is not None:
            pc_esperado = True
            precisa = precisa or _precisa_do_pc(texto)
            gasto = time.monotonic() - inicio
            if precisa:
                # Só o PC o pode fazer: tem o prazo todo, como sempre teve.
                # Ao fim do prazo DELE o PC devolve o que tiver; a folga é
                # a ida e volta pela internet.
                limite_pc = max(2.0, limite - gasto - FOLGA_PONTE_S)
                espera = limite_pc + FOLGA_PONTE_S
            else:
                # O resto a VPS também sabe: o PC responde dentro do prazo
                # dele ou a VPS responde no tempo que ficou reservado.
                espera = limite_pc = max(PRAZO_PC_MIN_S, _prazo_do_pc(limite) - gasto)
            do_pc = await _pedir_ao_pc(
                "falar", {"texto": texto, "falar": falar, "rapido": rapido,
                          "limite_s": limite_pc}, prazo=espera)
            texto_pc = str((do_pc or {}).get("texto") or "")
            abrir_pc = str((do_pc or {}).get("abrir") or "")
            if do_pc is not None and do_pc.get("ok") and (texto_pc or abrir_pc):
                return {"texto": texto_pc, "ok": True, "abrir": abrir_pc,
                        "respondeu": "pc", "registar": True}
            porque = ("o PC não respondeu a tempo" if do_pc is None
                      else "o PC não acabou a tempo ou falhou")
            if precisa:
                # A VPS não finge o que é do PC. O que ele tiver dito
                # ("Ainda estou a pensar… diga 'e então'") é verdade e o
                # "e então" vai lá buscar o resto — o turno NÃO é abandonado.
                if texto_pc:
                    return {"texto": texto_pc, "ok": False, "abrir": abrir_pc,
                            "respondeu": "pc", "registar": True, "porque": porque}
                return {"texto": (f"Para {precisa} preciso do PC, e ele não "
                                  f"respondeu a tempo. Se não acontecer nada, "
                                  f"peça de novo daqui a pouco."),
                        "ok": False, "registar": True, "porque": porque}
            # Daqui em diante responde a VPS: o PC larga o turno, para não
            # haver duas respostas nem uma pergunta presa atrás desta.
            await _abandonar_no_pc(texto)
            _difundir(_registrar_log(f"ponte: {porque}; respondo eu", "aviso"))

    # Pedidos para o próprio iPhone ("liga para o Tiago", "abre o Spotify no
    # iPhone"): só do telemóvel (rapido), e antes de tudo — não precisam do
    # modelo nem do PC, salvo os contactos.
    if rapido:
        from core.iphone import detectar as acao_iphone

        acao = acao_iphone(texto, _contatos_locais(),
                           musica=os.environ.get("JARVIS_IPHONE_MUSICA", "spotify"))
        if acao is not None:
            _difundir(_registrar_log(f"iPhone: {acao.texto}"))
            return {"texto": acao.texto, "ok": True, "abrir": acao.abrir,
                    "porque": porque}

    # Sem o PC, a VPS não finge: abrir programas, a TV, o ditado, arquivos,
    # mensagens e a internet são do PC (ver tools.pedido_do_pc).
    if _sou_a_vps():
        precisa = _precisa_do_pc(texto)
        if precisa:
            _difundir(_registrar_log(f"sem o PC: recusei '{texto[:40]}' ({precisa})", "aviso"))
            return {"texto": (f"Para {precisa} preciso do PC, e ele está desligado ou "
                              f"sem ligação agora. Quando ele estiver ligado, peça de novo."),
                    "ok": True}

    # O prazo que sobra depois do que o PC gastou. Nunca menos de 1,5 s: um
    # modelo que já tem a resposta a meio devolve as frases feitas. Sem PC
    # no caminho, o prazo é o do pedido, como sempre foi.
    restante = limite
    if pc_esperado:
        restante = min(limite, max(1.5, limite - (time.monotonic() - inicio)))
    laco = asyncio.get_running_loop()
    resposta, completa = await laco.run_in_executor(
        None, _turno_remoto, texto, falar, restante, rapido)
    if pc_esperado and completa and resposta.strip():
        resposta = NOTA_SEM_PC + resposta
    return {"texto": resposta, "ok": completa, "porque": porque,
            "registar": pc_esperado}


_FORMATADO = re.compile(r"```|^(?:✔|✘|•|⏳|🛠|⚠)", re.M)


def _texto_formatado(texto: str) -> bool:
    """Saída de comando ou checklist (core/ordens_pc.py): fica como está."""
    return bool(_FORMATADO.search(texto or ""))


def _responder_falar(request: Request, resposta: str, completa: bool,
                     abrir: str = "", respondeu: str = "") -> JSONResponse:
    # A resposta vai ser LIDA pela Siri. O modelo põe emojis mesmo quando se
    # lhe pede que não ponha, e a Siri lê "😊" como "rosto sorridente". O
    # mesmo limpador que prepara o texto para o Piper serve aqui.
    from core.generator import limpar_para_fala

    # Exceto as saídas de comandos e as checklists (core/ordens_pc.py): vão
    # ser LIDAS no WhatsApp, e sem as quebras de linha um `ls` virava uma
    # linha só.
    if not _texto_formatado(resposta):
        resposta = limpar_para_fala(resposta).strip() or resposta
    cabecalho = {"x-jarvis-respondeu": respondeu} if respondeu else None
    if _veio_do_atalho(request):
        # SÓ o texto para o app Atalhos. Visto a 01/10: o atalho mostrava a
        # resposta inteira, e a Siri lia "Texto… erro, ok? True". Com uma
        # chave só, o "Obter valor do dicionário" continua a funcionar, e
        # quem mostra o dicionário inteiro ouve pouco mais que a resposta.
        # "abrir" só quando há o que abrir no iPhone (core/iphone.py).
        # Quem respondeu vai num cabeçalho, não no dicionário: uma chave a
        # mais seria lida em voz alta por quem mostra o dicionário inteiro.
        return JSONResponse({"texto": resposta, **({"abrir": abrir} if abrir else {})},
                            headers=cabecalho)
    corpo = {"ok": completa, "texto": resposta,
             "erro": "" if completa else "prazo esgotado"}
    if abrir:
        corpo["abrir"] = abrir
    if respondeu:
        # "pc" ou "vps" (cadeia de cérebros, ver _atender).
        corpo["respondeu"] = respondeu
    return JSONResponse(corpo, headers=cabecalho)


def _sou_a_vps() -> bool:
    """Modo servidor (sem microfone nem alto-falante): este JARVIS é a VPS."""
    audio = getattr(_cfg, "audio", None)
    return audio is not None and not getattr(audio, "habilitado", True)


def _veio_do_atalho(request: Request) -> bool:
    agente = (request.headers.get("user-agent") or "").lower()
    return "shortcut" in agente or "workflowkit" in agente


@app.get("/c/{codigo}", response_class=HTMLResponse)
async def pagina_do_celular_curta(codigo: str, request: Request) -> HTMLResponse:
    """O mesmo que /celular?c=NNNNNN, sem o ponto de interrogação.

    Digitar `?` e `=` num teclado de celular é troca de teclado duas vezes, e
    cada troca é uma chance de errar. O primeiro acesso do usuário aqui
    terminou em 404 justamente na parte da query. Um caminho é só barras.
    """
    return await pagina_do_celular(request, codigo_no_caminho=codigo)


@app.get("/celular", response_class=HTMLResponse)
async def pagina_do_celular(request: Request,
                            codigo_no_caminho: str = "") -> HTMLResponse:
    """Página de configuração para abrir NO iPhone, com botões de copiar."""
    from interfaces.pagina_celular import montar

    if not _autorizado(request, aceitar_codigo=True,
                       codigo_extra=codigo_no_caminho):
        return HTMLResponse(
            "<body style='font:17px -apple-system;padding:24px;"
            "background:#0b0f14;color:#d7e3ee'>"
            "<h2 style='color:#ff9a8b'>Código ou token inválido</h2>"
            "<p>No PC, rode <code>python jarvis.py celular</code>: ele mostra "
            "um código de 6 dígitos válido por 15 minutos.</p>"
            "<p style='color:#7c8fa0'>Se você colou um endereço longo, ele "
            "provavelmente foi cortado. Use o código.</p></body>",
            status_code=401)
    pasta = _cfg.paths.database.parent if _cfg else Path("data")
    disp = getattr(_loop_voz.assistant, "dispositivos", None) if _loop_voz else None
    ips = remoto.enderecos_lan()
    # O IP que o celular usou para chegar aqui é, por definição, o que funciona
    # dele — melhor que qualquer palpite nosso sobre qual interface anunciar.
    destino = (request.url.hostname or (ips[0] if ips else "127.0.0.1"))
    nome_rede = _mdns.nome if (_mdns is not None and _mdns.ativo) else ""
    ts = remoto.endereco_tailscale()
    fora = (ts.get("nome") or ts.get("ip") or "") if ts.get("ligado") else ""
    token = remoto.token_atual(pasta, criar=False)
    resposta = HTMLResponse(montar(destino, request.url.port or 8765, token,
                                   disp.para_json() if disp else [],
                                   nome_rede=nome_rede, fora_de_casa=fora,
                                   servidor=_sou_a_vps()))
    # O código é de USO ÚNICO (ver remoto.conferir_codigo). Recarregar a
    # página continua a funcionar pelo cookie: HttpOnly, para nenhum script
    # o ler, e SameSite=Strict, para nenhum outro site o mandar de carona.
    if remoto.exige_token(getattr(request.client, "host", "")):
        # Secure quando se chegou por HTTPS — direto ou atrás do proxy do
        # domínio público (Cloudflare/Traefik), que avisa em X-Forwarded-Proto.
        # Aí o cookie nunca viaja em HTTP simples, nem no redirecionamento.
        https = (request.url.scheme == "https"
                 or request.headers.get("x-forwarded-proto", "").lower() == "https")
        resposta.set_cookie(COOKIE_TOKEN, token, max_age=180 * 24 * 3600,
                            httponly=True, samesite="strict", secure=https)
    return resposta


@app.get("/api/log")
async def api_log(request: Request, n: int = 40) -> JSONResponse:
    """Últimas linhas do registro — para depurar o celular de fora do PC."""
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    with _lock:
        linhas = list(_log[-max(1, min(n, 200)):])
    return JSONResponse({"linhas": linhas})


@app.get("/api/casa")
async def api_casa(request: Request) -> JSONResponse:
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    disp = getattr(_loop_voz.assistant, "dispositivos", None) if _loop_voz else None
    if disp is None:
        return JSONResponse({"aparelhos": []})
    return JSONResponse({"aparelhos": disp.para_json()})


@app.post("/api/casa")
async def api_casa_agir(request: Request) -> JSONResponse:
    """Ação direta num aparelho, sem passar pelo modelo."""
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    try:
        corpo = await request.json()
    except Exception:
        corpo = {}
    # Na VPS a TV não existe — está na rede de casa. Pela ponte, o PC liga-a.
    if _ponte is not None:
        do_pc = await _pedir_ao_pc("casa", corpo, prazo=15.0)
        if do_pc is not None:
            return JSONResponse(do_pc)
    disp = getattr(_loop_voz.assistant, "dispositivos", None) if _loop_voz else None
    if disp is None or not disp.nomes:
        return JSONResponse({"ok": False, "erro": "nenhum aparelho pareado"},
                            status_code=404)
    _registrar_visita(request, f'verbo={corpo.get("verbo", "?")}')
    acao = Acao(verbo=str(corpo.get("verbo", "")).strip(),
                aparelho=str(corpo.get("aparelho", "")).strip() or disp.nomes[0],
                valor=str(corpo.get("valor", "")).strip())
    if not acao.verbo:
        return JSONResponse({"ok": False, "erro": "sem verbo"}, status_code=400)
    seg = getattr(_loop_voz.assistant, "seguranca", None)
    if seg is not None:
        pode, motivo = seg.permite("controlar_dispositivo")
        if not pode:
            return JSONResponse({"ok": False, "erro": motivo}, status_code=403)
    laco = asyncio.get_running_loop()
    r = await laco.run_in_executor(None, disp.executar, acao)
    _difundir(_registrar_log(f"celular: {r.get('texto', '')}",
                             "info" if r.get("ok") else "aviso"))
    return JSONResponse(r)


@app.exception_handler(404)
async def nao_encontrado(request: Request, exc) -> HTMLResponse:
    """Um 404 mudo manda o usuário adivinhar. Este diz onde ele está e o que
    fazer — porque quem cai aqui digitou algo no celular e não tem como saber
    se errou o caminho, a porta ou o endereço."""
    return HTMLResponse(
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<body style='font:17px/1.5 -apple-system;padding:24px;"
        "background:#0b0f14;color:#d7e3ee'>"
        "<h2 style='color:#6fd3ff'>JARVIS</h2>"
        "<p>Você chegou ao servidor certo, mas este endereço não existe.</p>"
        "<p>Para configurar o celular, peça um código no PC com "
        "<code>python jarvis.py celular</code> e abra:</p>"
        "<p style='font-family:ui-monospace;background:#121a23;padding:10px;"
        "border-radius:8px'>" + str(request.url.hostname) + ":" +
        str(request.url.port or 8765) + "/c/<b>SEUCODIGO</b></p>"
        "<p style='color:#7c8fa0;font-size:14px'>O painel do assistente fica "
        "na raiz: <b>/</b></p></body>",
        status_code=404)


def _executar_sugestao(sug) -> dict:
    """Aplica uma sugestão aprovada: abre a ferramenta ou busca o termo."""
    from core.tools import NOME_ABRIR, NOME_BUSCA

    ferr = getattr(_loop_voz.assistant, "ferramentas", None)
    if ferr is None:
        return {"ok": False, "texto": "ferramentas desligadas"}
    if sug.tipo == "abrir":
        return ferr.executar(NOME_ABRIR, {"alvo": sug.alvo})
    return ferr.executar(NOME_BUSCA, {"consulta": sug.alvo})


@app.websocket("/ws")
async def websocket(ws: WebSocket) -> None:
    # O middleware HTTP não vê WebSockets; o porteiro é chamado à mão. E é
    # aqui que ele mais importa: este canal manda desligar, limpar a memória,
    # dar o "sim" do modo de edição e ditar texto.
    passa, _status, motivo = _veredito(ws)
    if not passa:
        _difundir(_registrar_log(f"WebSocket recusado: {motivo}", "aviso"))
        await ws.close(code=1008)
        return
    await ws.accept()
    _clientes.append(ws)
    try:
        if _loop_voz is not None:
            await ws.send_json({"tipo": "estado", "estado": _loop_voz.estado.value})
            await ws.send_json({"tipo": "saude", "saude": _loop_voz.saude.para_json()})
        await ws.send_json({"tipo": "metricas", "dados": metrics.instantaneo()})
        # Uma pílula relançada a meio de um foco tem de voltar a mostrá-lo.
        org = getattr(getattr(_loop_voz, "assistant", None), "organizador", None)
        if org is not None and org.foco.ativo:
            await ws.send_json({"tipo": "foco", "evento": "estado", **org.foco.para_json()})
        # Copiar sob a trava, mandar FORA dela. `_lock` é um threading.Lock e
        # o laço de voz o pede a cada linha de log: segurá-lo durante um
        # `await` de rede fazia um celular lento no Tailscale congelar o
        # assistente inteiro enquanto recebia o histórico.
        with _lock:
            atrasados = list(_log[-40:]) + list(_historico[-16:])
        for evento in atrasados:
            await ws.send_json(evento)

        while True:
            msg = await ws.receive_json()
            cmd = msg.get("cmd")
            if _loop_voz is None:
                continue

            if cmd == "alternar":
                if _loop_voz.estado.value in ("falando", "processando"):
                    _loop_voz.interromper_por_clique()
                else:
                    _loop_voz.alternar_mudo()
            elif cmd == "mutar":
                _loop_voz.mutar()
            elif cmd == "texto":
                _loop_voz.processar_texto(msg.get("texto", ""), falar=msg.get("falar", True))
            elif cmd == "dispositivo":
                # Abrir um dispositivo de áudio pode levar segundos (headset
                # Bluetooth a acordar). No event loop, isso parava o servidor
                # inteiro — painel, celular e TV — durante a troca.
                await asyncio.get_running_loop().run_in_executor(
                    None, lambda: _loop_voz.trocar_dispositivo(
                        entrada=msg.get("entrada"), saida=msg.get("saida")))
                await _enviar_todos({"tipo": "saude",
                                     "saude": _loop_voz.saude.para_json()})
            elif cmd == "revalidar":
                _difundir(_registrar_log("revalidando serviços..."))
                await asyncio.get_running_loop().run_in_executor(None, _loop_voz.revalidar)
            elif cmd == "aula_aceitar":
                aula = getattr(_loop_voz.assistant, "aula", None)
                if aula is not None:
                    sug = aula.aceitar(msg.get("id", ""))
                    if sug is not None:
                        r = await asyncio.get_running_loop().run_in_executor(
                            None, _executar_sugestao, sug)
                        _difundir(_registrar_log(
                            r.get("texto", f"{sug.tipo}: {sug.alvo}"),
                            "info" if r.get("ok") else "aviso"))
                    await _enviar_todos({"tipo": "aula_mudou"})
            elif cmd == "aula_recusar":
                aula = getattr(_loop_voz.assistant, "aula", None)
                if aula is not None:
                    aula.recusar(msg.get("id", ""))
                    await _enviar_todos({"tipo": "aula_mudou"})
            elif cmd == "aula_alternar":
                aula = getattr(_loop_voz.assistant, "aula", None)
                if aula is not None:
                    texto = aula.desativar() if aula.ativa else aula.ativar()
                    _difundir(_registrar_log(texto))
                    await _enviar_todos({"tipo": "aula_mudou"})
            elif cmd == "catalogo_alternar":
                cat = getattr(_loop_voz.assistant, "catalogo", None)
                if cat is not None:
                    novo = "inativo" if msg.get("ativo") else "ativo"
                    cat.definir(msg.get("nome", ""), status=novo)
                    await ws.send_json({"tipo": "catalogo_mudou"})
            elif cmd == "catalogo_apelido":
                cat = getattr(_loop_voz.assistant, "catalogo", None)
                if cat is not None:
                    cat.definir(msg.get("nome", ""), apelidos=msg.get("apelidos", ""))
                    await ws.send_json({"tipo": "catalogo_mudou"})
            elif cmd == "catalogo_redescobrir":
                cat = getattr(_loop_voz.assistant, "catalogo", None)
                if cat is not None:
                    n = await asyncio.get_running_loop().run_in_executor(
                        None, cat.descobrir_apps)
                    _difundir(_registrar_log(f"catálogo: {n} programas verificados"))
                    await ws.send_json({"tipo": "catalogo_mudou"})
            elif cmd == "organizar_janelas":
                janelas = getattr(_loop_voz.assistant, "janelas", None)
                if janelas is not None:
                    r = await asyncio.get_running_loop().run_in_executor(
                        None, janelas.organizar, msg.get("layout", "auto"))
                    _difundir(_registrar_log(r.get("texto", "arranjo aplicado")))
            elif cmd == "desfazer_janelas":
                janelas = getattr(_loop_voz.assistant, "janelas", None)
                if janelas is not None:
                    r = await asyncio.get_running_loop().run_in_executor(
                        None, janelas.desfazer)
                    _difundir(_registrar_log(r.get("texto", "desfeito")))
            elif cmd == "modo_seguro":
                _difundir(_registrar_log(
                    _loop_voz.assistant.seguranca.rebaixar(), "aviso"))
                await _enviar_todos({"tipo": "seguranca",
                                     "dados": _loop_voz.assistant.seguranca.para_json()})
            elif cmd == "limpar":
                _loop_voz.assistant.memory.clear()
                with _lock:
                    _historico.clear()
                await _enviar_todos({"tipo": "limpo"})
            elif cmd == "desligar":
                _difundir(_registrar_log("desligamento solicitado pelo painel", "aviso"))
                await _enviar_todos({"tipo": "desligando"})
                _loop_voz.stop()
                if _servidor is not None:
                    _servidor.should_exit = True
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if ws in _clientes:
            _clientes.remove(ws)


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return PAGINA


# ---------------------------------------------------------------------------
# DEFINIÇÕES E VERIFICAÇÃO DO SISTEMA (core/definicoes.py, core/verificacao.py)
#
# Mudar definições é escrever no disco e reabrir a pílula: só do PRÓPRIO PC
# (localhost) ou com o token, como o resto da API — o porteiro já o garante,
# e `_autorizado` repete-o aqui de propósito, para uma mudança no porteiro não
# abrir isto sem se dar por isso. E só com corpo JSON: um formulário de outro
# site (POST "simples", sem pré-verificação CORS) nunca chega a ser lido.
# ---------------------------------------------------------------------------
@app.get("/definicoes", response_class=HTMLResponse)
async def pagina_definicoes() -> str:
    from interfaces.pagina_definicoes import PAGINA_DEFINICOES

    return PAGINA_DEFINICOES


def _caminho_definicoes() -> Path:
    from core.definicoes import caminho_sobreposicao

    return caminho_sobreposicao(getattr(_cfg, "arquivo", "") or None)


def _estado_definicoes() -> dict:
    from core import bom_dia, definicoes

    caminho = _caminho_definicoes()
    _dados, erro = definicoes.ler(caminho)
    hora = bom_dia.hora_marcada()
    return {
        "valores": definicoes.valores(_cfg),
        "campos": definicoes.campos(),
        "sobrepostos": definicoes.sobrepostos(caminho),
        "erro_ficheiro": erro,
        "ignorados": [a for a in getattr(_cfg, "definicoes_aplicadas", [])
                      if a.startswith("ignorado")],
        "arquivo": caminho.name,
        "vps": _sou_a_vps(),
        "palavra_ativacao": "Jarvis",
        "bom_dia": {"hora": f"{hora[0]:02d}:{hora[1]:02d}" if hora else None,
                    "aqui": _sou_a_vps()},
    }


def _pedido_json(request: Request) -> bool:
    tipo = (request.headers.get("content-type") or "").split(";")[0].strip()
    return tipo == "application/json"


@app.get("/api/definicoes")
async def api_definicoes(request: Request) -> JSONResponse:
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    if _cfg is None or not hasattr(_cfg, "pilula"):
        return JSONResponse({"ok": False, "erro": "configuração indisponível"})
    return JSONResponse({"ok": True, **_estado_definicoes()})


@app.post("/api/definicoes")
async def api_definicoes_gravar(request: Request) -> JSONResponse:
    from core import definicoes

    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    if not _pedido_json(request):
        return JSONResponse({"ok": False, "erro": "o pedido tem de ser JSON"},
                            status_code=415)
    if _cfg is None or not hasattr(_cfg, "pilula"):
        return JSONResponse({"ok": False, "erro": "configuração indisponível"})
    try:
        corpo = await request.json()
    except ValueError:
        return JSONResponse({"ok": False, "erro": "JSON inválido"}, status_code=400)
    if not isinstance(corpo, dict):
        return JSONResponse({"ok": False, "erro": "JSON inválido"}, status_code=400)
    mudancas, erros = definicoes.validar(corpo.get("mudar") or {})
    validos = definicoes.campos()
    repor = [str(c) for c in (corpo.get("repor") or []) if isinstance(c, str)]
    for chave in repor:
        secao, _, campo = chave.partition(".")
        if campo not in validos.get(secao, {}):
            erros[chave] = "não é uma definição que se mude pelo painel"
    if erros:
        # Tudo ou nada: metade das mudanças gravadas e metade recusadas deixava
        # o painel a mostrar um estado que ninguém escolheu.
        return JSONResponse({"ok": False, "erros": erros}, status_code=422)
    chaves = sorted({f"{s}.{c}" for s, cs in mudancas.items() for c in cs} | set(repor))
    if not chaves:
        return JSONResponse({"ok": True, "aplicado": [], "reiniciar": [],
                             **_estado_definicoes()})
    try:
        definicoes.gravar(_caminho_definicoes(), mudancas, repor)
    except OSError as exc:
        return JSONResponse({"ok": False, "erro": f"não consegui gravar: {exc}"},
                            status_code=500)
    aplicado, reiniciar = await asyncio.to_thread(_aplicar_definicoes, chaves, mudancas)
    _difundir(_registrar_log("definições gravadas: " + ", ".join(chaves)))
    return JSONResponse({"ok": True, "aplicado": aplicado, "reiniciar": reiniciar,
                         **_estado_definicoes()})


def _aplicar_definicoes(chaves: List[str], mudancas: dict) -> tuple:
    """Põe as definições novas a valer AGORA, no que der. Devolve (o que
    passou a valer, o que só vale depois de reiniciar)."""
    from core import definicoes

    try:
        novo = load_config(getattr(_cfg, "arquivo", "") or None)
        _cfg.definicoes_aplicadas = novo.definicoes_aplicadas
    except Exception:
        # config.yaml partido à mão entretanto: vale ao menos o que se mudou
        # agora (já validado). O "repor" fica para o arranque.
        from types import SimpleNamespace

        novo = SimpleNamespace(**{s: SimpleNamespace(**cs) for s, cs in mudancas.items()})
    feitas = definicoes.aplicar_a_quente(_cfg, novo, chaves)
    reiniciar = [c for c in chaves if c not in feitas]
    aplicado = list(feitas)
    secoes = {c.split(".")[0] for c in feitas}
    loop = _loop_voz
    com_audio = bool(getattr(getattr(_cfg, "audio", None), "habilitado", False))
    if "pilula" in secoes:
        try:
            relancada = _relancar_pilula()
        except Exception as exc:
            relancada = False
            _registrar_log(f"pílula não reabriu: {exc}", "aviso")
        if not relancada:
            pil = [c for c in feitas if c.startswith("pilula.")]
            reiniciar += pil
            aplicado = [c for c in aplicado if c not in pil]
    # As teclas e as palmas guardam valores ao nascer (a tecla, a força da
    # palma): recriam-se com o config novo. O laço de voz lê o atributo de
    # novo a cada quadro, por isso a troca vale no quadro seguinte.
    if loop is not None and com_audio and any(
            c in feitas for c in ("atalhos.habilitados", "atalhos.comando",
                                  "atalhos.ditado", "atalhos.som")):
        try:
            from adapters.atalhos import criar_atalhos

            loop.atalhos = criar_atalhos(_cfg, emitir=loop._emitir,
                                         ao_comecar=loop._atalho_comecou)
        except Exception as exc:
            _registrar_log(f"teclas de falar: {exc}", "aviso")
            reiniciar += [c for c in feitas if c.startswith("atalhos.")]
    if loop is not None and com_audio and "palmas" in secoes:
        try:
            from core.palmas import criar_detector

            loop.palmas = criar_detector(_cfg)
        except Exception as exc:
            _registrar_log(f"palmas: {exc}", "aviso")
            reiniciar += [c for c in feitas if c.startswith("palmas.")]
    return aplicado, sorted(set(reiniciar))


@app.get("/api/palmas")
async def api_palmas(request: Request) -> JSONResponse:
    """Os últimos estalos que o detector de palmas ouviu, com as medidas e o
    motivo de cada recusa (23/10: "as palmas não funcionam" — para afinar a
    sensibilidade com o microfone e a sala reais, não às cegas)."""
    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    det = getattr(_loop_voz, "palmas", None)
    if det is None:
        return JSONResponse({"ok": False, "erro": "palmas desligadas ou sem áudio"})
    return JSONResponse({"ok": True, "sensibilidade": getattr(det, "sensibilidade", None),
                         "estalos": list(getattr(det, "estalos", []))[-20:]})


@app.post("/api/verificacao")
async def api_verificacao(request: Request) -> JSONResponse:
    """Corre a verificação do sistema. POST, e não GET: lança processos (o
    PowerShell do OCR, o `claude auth status`), e um <img> de outro site
    não deve conseguir pô-los a correr."""
    from core import verificacao

    if not _autorizado(request):
        return JSONResponse({"ok": False, "erro": "token inválido"}, status_code=401)
    if not _pedido_json(request):
        return JSONResponse({"ok": False, "erro": "o pedido tem de ser JSON"},
                            status_code=415)
    if _cfg is None:
        return JSONResponse({"ok": False, "erro": "configuração indisponível"})
    ctx = verificacao.Contexto(
        cfg=_cfg, loop=_loop_voz, pilula=_pilula, ponte_pc=_ponte_cliente,
        pc_ligado=(_ponte is not None) if _sou_a_vps() else None, pasta=_pasta_dados())
    rel = await asyncio.to_thread(verificacao.verificar, ctx)
    return JSONResponse({"ok": True, **rel.para_json()})


@app.get("/teleponto", response_class=HTMLResponse)
async def pagina_teleponto() -> str:
    """O teleponto que segue a voz (interfaces/teleponto.py). Aberto como o
    painel: não tem dados do dono — o guião vive no navegador."""
    from interfaces.teleponto import PAGINA_TELEPONTO

    return PAGINA_TELEPONTO


PAGINA = r"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>J.A.R.V.I.S</title>
<style>
:root{
  --bg:#050a12; --painel:#080f1c; --painel2:#0b1524; --borda:#12293f;
  --texto:#c8e3f5; --fraco:#4d6b85; --ciano:#2ea8d5; --ciano-forte:#4fd6ff;
  --ok:#2ecc71; --alerta:#e8b53a; --erro:#e0555a; --roxo:#a855f7;
}
*{box-sizing:border-box}
html,body{height:100%}
body{
  margin:0;background:var(--bg);color:var(--texto);overflow:hidden;
  font:12px/1.5 "Consolas","SF Mono",ui-monospace,monospace;
  letter-spacing:.02em;
}
body::before{ /* varredura sutil de CRT */
  content:"";position:fixed;inset:0;pointer-events:none;z-index:99;
  background:repeating-linear-gradient(180deg,rgba(0,0,0,0) 0 2px,rgba(0,0,0,.14) 2px 4px);
  opacity:.35;
}
#app{display:grid;grid-template-rows:34px 1fr;height:100vh}

/* ------------------------------------------------------------ topo */
#topo{
  display:flex;align-items:center;justify-content:space-between;
  padding:0 12px;border-bottom:1px solid var(--borda);background:var(--painel);
}
#marca{display:flex;align-items:center;gap:9px;font-weight:700;letter-spacing:.25em;color:var(--ciano-forte)}
#marca .losango{width:9px;height:9px;background:var(--ciano-forte);transform:rotate(45deg);
  box-shadow:0 0 10px var(--ciano-forte)}
#topo-dir{display:flex;align-items:center;gap:10px}
#status-topo{letter-spacing:.22em;font-size:11px;color:var(--alerta)}
#status-topo[data-e="online"]{color:var(--ok)}
#status-topo[data-e="offline"]{color:var(--erro)}
#status-topo[data-e="degradado"]{color:var(--alerta)}
#btn-desligar{
  background:#3a1216;color:#ff8a8f;border:1px solid #6d2026;border-radius:2px;
  padding:3px 10px;font:inherit;letter-spacing:.16em;cursor:pointer;font-size:10px;
}
#btn-desligar:hover{background:#521a20;color:#fff}

/* ------------------------------------------------------- 3 colunas */
#corpo{display:grid;grid-template-columns:242px 1fr 336px;min-height:0}
.coluna{min-height:0;display:flex;flex-direction:column;background:var(--painel)}
#esq{border-right:1px solid var(--borda)}
#dir{border-left:1px solid var(--borda)}
#centro{background:var(--bg);position:relative;min-width:0}

.abas{display:flex;border-bottom:1px solid var(--borda);flex:0 0 auto}
.abas button{
  flex:1;background:none;border:none;border-right:1px solid var(--borda);
  color:var(--fraco);font:inherit;font-size:10px;letter-spacing:.16em;
  padding:7px 0;cursor:pointer;
}
.abas button:last-child{border-right:none}
.abas button.ativa{color:var(--ciano-forte);background:rgba(46,168,213,.09);
  box-shadow:inset 0 -2px 0 var(--ciano)}
.painel-scroll{overflow-y:auto;padding:12px;flex:1;min-height:0}
.titulo-secao{
  text-align:center;color:var(--fraco);font-size:10px;letter-spacing:.3em;
  margin:2px 0 14px;
}
.titulo-secao::before,.titulo-secao::after{content:"— "}
.titulo-secao::after{content:" —"}

/* --------------------------------------------------------- medidores */
.medidor{margin-bottom:15px}
.medidor .cab{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:5px}
.medidor .nome{color:var(--ciano);font-size:11px;letter-spacing:.14em}
.medidor .val{font-size:11px;font-variant-numeric:tabular-nums}
.barra{height:9px;background:#0a1a2a;border:1px solid var(--borda);position:relative;overflow:hidden}
.barra i{
  position:absolute;inset:0 auto 0 0;width:0%;
  background:linear-gradient(90deg,#1d6f96,var(--ciano-forte));
  transition:width .45s ease;
}
.barra.quente i{background:linear-gradient(90deg,#8a5a12,#f0a93a)}
.barra.critica i{background:linear-gradient(90deg,#7a1f24,#e0555a)}
.medidor .sub{color:var(--fraco);font-size:10px;margin-top:4px}

.linha-info{display:flex;justify-content:space-between;padding:3px 0;border-bottom:1px dotted #10222f}
.linha-info span:first-child{color:var(--fraco)}
.linha-info span:last-child{color:var(--texto);text-align:right;max-width:62%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

select,input[type=text]{
  width:100%;background:#08131f;color:var(--texto);border:1px solid var(--borda);
  border-radius:2px;padding:5px 7px;font:inherit;font-size:11px;
}
select:focus,input:focus{outline:none;border-color:var(--ciano)}
label.campo{display:block;color:var(--fraco);font-size:10px;letter-spacing:.14em;margin:11px 0 4px}

/* ------------------------------------------------------------ centro */
#orbe-area{
  flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;
  gap:6px;min-height:0;padding:10px;
}
#radar{width:min(48vh,300px);height:min(48vh,300px);cursor:pointer;flex:0 0 auto;filter:drop-shadow(0 0 26px rgba(46,168,213,.20))}
#nome-orbe{letter-spacing:.55em;color:var(--fraco);font-size:11px;margin-top:-14px}
#estado-legenda{letter-spacing:.28em;font-size:12px;margin-top:8px}
#dica{color:var(--fraco);font-size:10px}

.svg-anel{fill:none;stroke:var(--ciano);opacity:.30}
#pulso1,#pulso2{fill:none;stroke:var(--cor-estado);opacity:0}
body[data-estado="ouvindo"] #pulso1{animation:pulsa 1.9s ease-out infinite}
body[data-estado="ouvindo"] #pulso2{animation:pulsa 1.9s ease-out .95s infinite}
body[data-estado="falando"] #pulso1{animation:pulsa 1.0s ease-out infinite}
body[data-estado="falando"] #pulso2{animation:pulsa 1.0s ease-out .5s infinite}
@keyframes pulsa{from{r:56;opacity:.65}to{r:150;opacity:0}}
#nucleo{fill:url(#grad-nucleo);transition:all .4s}
.marca{stroke:var(--ciano);opacity:.30}
.marca.forte{opacity:.65;stroke-width:1.6}
#varredura{transform-origin:160px 160px;animation:gira 7s linear infinite;opacity:.5}
body[data-estado="processando"] #varredura{animation-duration:1.3s;opacity:.95}
@keyframes gira{to{transform:rotate(360deg)}}
.satelite{fill:var(--ciano-forte);transform-origin:160px 160px}
.s1{animation:gira 13s linear infinite}
.s2{animation:gira 19s linear infinite reverse}
.s3{animation:gira 9s linear infinite}

body{--cor-estado:var(--ciano)}
body[data-estado="mudo"]{--cor-estado:#2ea8d5}
body[data-estado="ouvindo"]{--cor-estado:#2ecc71}
body[data-estado="processando"]{--cor-estado:#e8b53a}
body[data-estado="falando"]{--cor-estado:#a855f7}
#estado-legenda{color:var(--cor-estado)}

#controles{flex:0 0 auto;border-top:1px solid var(--borda);background:var(--painel);padding:10px 14px}
#linha-input{display:flex;align-items:center;gap:8px;margin-bottom:8px}
#linha-input .rot{color:var(--fraco);font-size:10px;letter-spacing:.16em}
.seg{display:flex;border:1px solid var(--borda);border-radius:2px;overflow:hidden}
.seg button{
  background:#08131f;border:none;color:var(--fraco);font:inherit;font-size:10px;
  letter-spacing:.16em;padding:4px 15px;cursor:pointer;
}
.seg button.ativa{background:var(--ciano);color:#04121c;font-weight:700}
#caixa-texto{display:none;gap:7px}
#caixa-texto.on{display:flex}
#caixa-texto button{
  background:#08131f;border:1px solid var(--borda);color:var(--ciano-forte);
  font:inherit;font-size:10px;padding:0 14px;cursor:pointer;letter-spacing:.14em;
}
#caixa-texto button:hover{border-color:var(--ciano);background:#0d2233}

/* -------------------------------------------------------------- log */
.log-linha{padding:2px 0;border-bottom:1px solid #0c1a27;word-break:break-word;font-size:11px}
.log-linha .hora{color:#2f4d63;margin-right:7px}
.log-linha.erro{color:#ff8a8f}
.log-linha.aviso{color:var(--alerta)}
.balao{border:1px solid var(--borda);background:var(--painel2);padding:8px 10px;margin-bottom:9px}
.balao.eu{border-left:2px solid var(--ciano)}
.balao.jarvis{border-left:2px solid var(--roxo)}
.balao .quem{color:var(--fraco);font-size:9px;letter-spacing:.2em;margin-bottom:4px}
.balao .met{color:#2f4d63;font-size:10px;margin-top:6px;font-variant-numeric:tabular-nums}
.balao.cortado{opacity:.5;font-style:italic}
.selo{display:inline-block;font-size:9px;letter-spacing:.14em;padding:1px 6px;
  border-radius:2px;margin-left:7px;vertical-align:1px}
.selo.docs{background:#0d2a1c;color:#4ade80;border:1px solid #1d5637}
.selo.conversa{background:#2a2210;color:#e8b53a;border:1px solid #574318}
.selo.web{background:#0d1f33;color:#4fd6ff;border:1px solid #1d4363}
.selo.acao{background:#231033;color:#c084fc;border:1px solid #452063}
.acao-linha{border-left:2px solid var(--ciano);background:#08131f;padding:5px 9px;
  margin-bottom:9px;font-size:11px;color:var(--ciano-forte)}
.acao-linha .det{color:var(--fraco);font-size:10px;margin-top:2px}
.fonte{border-left:2px solid var(--cor-estado);padding-left:9px;margin-bottom:12px}
.fonte .t{font-size:11px;color:var(--ciano-forte)}
.fonte .s{font-size:10px;color:var(--fraco)}
.fonte .x{font-size:10px;color:var(--fraco);margin-top:4px;max-height:70px;overflow:hidden}
.vazio{color:var(--fraco);font-size:11px;line-height:1.7}
.botoes-janela{display:grid;grid-template-columns:1fr 1fr;gap:5px}
.botoes-janela button{font-size:10px;padding:5px 0;letter-spacing:.1em}
.botoes-janela button.on{color:var(--ciano-forte);border-color:var(--ciano-forte);background:rgba(46,168,213,.14)}
.item-cat{display:flex;align-items:center;gap:6px;padding:4px 0;
  border-bottom:1px solid #0c1a27;font-size:11px}
.item-cat .nm{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.item-cat.off .nm{color:#3d5468;text-decoration:line-through}
.item-cat .lig{cursor:pointer;font-size:9px;letter-spacing:.1em;padding:1px 6px;
  border:1px solid var(--borda);border-radius:2px;background:#08131f;color:var(--fraco)}
.item-cat.on .lig{color:var(--ok);border-color:#1d5637}
.grupo-cat{color:var(--ciano);font-size:10px;letter-spacing:.14em;margin:10px 0 3px}
#selo-aula{font-size:10px;letter-spacing:.16em;padding:2px 8px;border-radius:2px;
  border:1px solid #452063;background:#231033;color:#c084fc;cursor:pointer;
  animation:respira 2.4s ease-in-out infinite}
#selo-ditado{font-size:10px;letter-spacing:.16em;padding:2px 8px;border-radius:2px;
  border:1px solid #1d5637;background:#0d2318;color:var(--ok);cursor:pointer;
  animation:respira 2.4s ease-in-out infinite}
@keyframes respira{0%,100%{opacity:1}50%{opacity:.55}}
.sug{border:1px solid var(--borda);background:var(--painel2);padding:7px 9px;
  margin-bottom:7px;border-left:2px solid var(--roxo)}
.sug .t{font-size:12px;margin-bottom:3px}
.sug .f{font-size:10px;color:var(--fraco);margin-bottom:6px;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sug .b{display:flex;gap:6px}
.sug .b button{flex:1;font-size:10px;padding:3px 0;letter-spacing:.1em}
.sug .b .sim{color:var(--ok);border-color:#1d5637}
.cd{display:flex;justify-content:space-between;font-size:10px;padding:2px 0;
  border-bottom:1px dotted #10222f;color:var(--fraco)}
.tl{font-size:10px;padding:2px 0;border-bottom:1px solid #0c1a27;display:flex;gap:6px}
.tl .h{color:#2f4d63;flex:0 0 52px}
.tl.sugestao{color:var(--roxo)}
.tl.acao{color:var(--ok)}
.tl.suprimida{color:var(--alerta)}
#selo-nivel{font-size:10px;letter-spacing:.16em;padding:2px 8px;border-radius:2px;
  border:1px solid #1d5637;background:#0d2a1c;color:#4ade80;cursor:pointer}
#selo-nivel[data-n="edicao"]{border-color:#574318;background:#2a2210;color:#e8b53a}
#selo-nivel[data-n="admin"]{border-color:#6d2026;background:#3a1216;color:#ff8a8f}
::-webkit-scrollbar{width:7px;height:7px}
::-webkit-scrollbar-thumb{background:#123047}
::-webkit-scrollbar-track{background:#070e18}
</style>
</head>
<body data-estado="mudo">
<div id="app">
  <div id="topo">
    <div id="marca"><span class="losango"></span>J.A.R.V.I.S</div>
    <div id="topo-dir">
      <span id="selo-aula" hidden onclick="enviar('aula_alternar')"
            title="Clique para sair do modo aula">🎓 MODO AULA</span>
      <span id="selo-ditado" hidden
            onclick="enviar('texto',{texto:'parar transcrição',falar:false})"
            title="Clique para parar de digitar">⌨ DITANDO</span>
      <span id="selo-nivel" data-n="leitura" title="Clique para voltar ao modo seguro"
            onclick="enviar('modo_seguro')">🔒 LEITURA</span>
      <a id="btn-definicoes" href="/definicoes" title="Definições e verificação do sistema"
         style="color:var(--ciano);text-decoration:none;letter-spacing:.16em;font-size:10px;
         border:1px solid var(--borda);padding:3px 8px;border-radius:2px">⚙ DEFINIÇÕES</a>
      <span id="status-topo" data-e="iniciando">INITIALIZING...</span>
      <button id="btn-desligar" onclick="desligar()">SHUTDOWN</button>
    </div>
  </div>

  <div id="corpo">
    <!-- ------------------------------------------------ coluna esquerda -->
    <div class="coluna" id="esq">
      <div class="abas" id="abas-esq">
        <button class="ativa" data-p="sistema">SIST</button>
        <button data-p="audio">ÁUDIO</button>
        <button data-p="rag">RAG</button>
        <button data-p="catalogo">APPS</button>
        <button data-p="eu">EU</button>
      </div>
      <div class="painel-scroll">
        <div data-painel="sistema">
          <div class="titulo-secao">SISTEMA</div>
          <div class="medidor">
            <div class="cab"><span class="nome">CPU</span><span class="val" id="cpu-v">--%</span></div>
            <div class="barra" id="cpu-b"><i></i></div>
            <div class="sub" id="cpu-s">—</div>
          </div>
          <div class="medidor">
            <div class="cab"><span class="nome">RAM</span><span class="val" id="ram-v">--%</span></div>
            <div class="barra" id="ram-b"><i></i></div>
            <div class="sub" id="ram-s">—</div>
          </div>
          <div class="medidor">
            <div class="cab"><span class="nome">GPU</span><span class="val" id="gpu-v">--%</span></div>
            <div class="barra" id="gpu-b"><i></i></div>
            <div class="sub" id="gpu-s">—</div>
          </div>
          <div class="titulo-secao" style="margin-top:20px">SUBSISTEMAS</div>
          <div id="lista-saude"></div>
        </div>

        <div data-painel="audio" hidden>
          <div class="titulo-secao">ÁUDIO</div>
          <label class="campo">MIC</label>
          <select id="sel-entrada" onchange="trocarDispositivo()"></select>
          <label class="campo">SAÍDA</label>
          <select id="sel-saida" onchange="trocarDispositivo()"></select>
          <div class="titulo-secao" style="margin-top:20px">DETECÇÃO DE FALA</div>
          <div class="linha-info"><span>quadro</span><span>512 amostras · 32 ms</span></div>
          <div class="linha-info"><span>silêncio p/ encerrar</span><span>500 ms</span></div>
          <div class="linha-info"><span>preroll</span><span>320 ms</span></div>
          <div class="linha-info"><span>barge-in</span><span>ativo · 320 ms</span></div>
        </div>

        <div data-painel="eu" hidden>
          <div class="titulo-secao">MODELO DE LINGUAGEM</div>
          <div id="llm-info" class="vazio">carregando...</div>
          <div id="llm-pensamento"></div>
          <div class="titulo-secao" style="margin-top:12px">VOZ</div>
          <div id="voz-info" class="vazio">carregando...</div>
          <div class="titulo-secao" style="margin-top:12px">AGENDA</div>
          <div id="agenda-lista" class="vazio">carregando...</div>
          <div class="vazio" style="margin-top:6px">
            Diga <b>&ldquo;me lembre às 15 de&hellip;&rdquo;</b>, <b>&ldquo;todo dia às 8&hellip;&rdquo;</b> ou <b>&ldquo;a cada 2 horas&hellip;&rdquo;</b>.
          </div>

          <div class="titulo-secao">PERFIL</div>
          <div class="botoes-janela" id="perfil-botoes"></div>
          <div id="perfil-tom" class="vazio">—</div>

          <div class="titulo-secao" style="margin-top:18px">O QUE EU SEI DE VOCÊ</div>
          <div id="memoria-stats" class="vazio">carregando...</div>
          <div id="memoria-fatos"></div>
          <div class="vazio" style="margin-top:6px">
            Diga <b>&ldquo;Jarvis, lembre que ...&rdquo;</b> para guardar algo novo.
          </div>

          <div class="titulo-secao" style="margin-top:18px">HISTÓRICO</div>
          <input type="text" id="busca-historico" placeholder="procurar nas conversas..."
                 style="margin:8px 0" onkeydown="if(event.key==='Enter')buscarHistorico()">
          <div id="memoria-historico"><p class="vazio">digite e tecle Enter</p></div>

          <div class="titulo-secao" style="margin-top:18px">PLUGINS</div>
          <div id="lista-plugins" class="vazio">carregando...</div>
          <button style="width:100%;margin-top:10px" onclick="recarregarPlugins()">
            RECARREGAR PLUGINS</button>

          <div class="titulo-secao" style="margin-top:18px">SKILLS</div>
          <div id="lista-skills" class="vazio">carregando...</div>
          <button style="width:100%;margin-top:10px" onclick="recarregarSkills()">
            RECARREGAR SKILLS</button>
        </div>

        <div data-painel="catalogo" hidden>
          <div class="titulo-secao">JANELAS</div>
          <div class="botoes-janela">
            <button onclick="enviar('organizar_janelas',{layout:'auto'})">ORGANIZAR</button>
            <button onclick="enviar('organizar_janelas',{layout:'lado_a_lado'})">2 COLUNAS</button>
            <button onclick="enviar('organizar_janelas',{layout:'grade'})">GRADE</button>
            <button onclick="enviar('desfazer_janelas')">DESFAZER</button>
          </div>
          <div class="titulo-secao" style="margin-top:18px">CATÁLOGO</div>
          <div id="resumo-catalogo" class="vazio">carregando...</div>
          <input type="text" id="filtro-catalogo" placeholder="filtrar..."
                 style="margin:8px 0" oninput="pintarCatalogo()">
          <div id="lista-catalogo"></div>
          <button style="width:100%;margin-top:10px"
                  onclick="enviar('catalogo_redescobrir')">REDESCOBRIR PROGRAMAS</button>
        </div>

        <div data-painel="rag" hidden>
          <div class="titulo-secao">ACERVO</div>
          <div id="lista-rag"><p class="vazio">carregando...</p></div>
        </div>
      </div>
    </div>

    <!-- -------------------------------------------------- coluna centro -->
    <div class="coluna" id="centro">
      <div id="orbe-area" onclick="enviar('alternar')">
        <svg id="radar" viewBox="0 0 320 320">
          <defs>
            <radialGradient id="grad-nucleo" cx="38%" cy="32%">
              <stop offset="0%" stop-color="var(--cor-estado)" stop-opacity=".95"/>
              <stop offset="55%" stop-color="var(--cor-estado)" stop-opacity=".35"/>
              <stop offset="100%" stop-color="#050a12" stop-opacity="0"/>
            </radialGradient>
            <linearGradient id="grad-varre" x1="0" y1="0" x2="1" y2="0">
              <stop offset="0%" stop-color="var(--cor-estado)" stop-opacity="0"/>
              <stop offset="100%" stop-color="var(--cor-estado)" stop-opacity=".28"/>
            </linearGradient>
          </defs>
          <g id="marcas"></g>
          <circle class="svg-anel" cx="160" cy="160" r="148" stroke-dasharray="2 9"/>
          <circle class="svg-anel" cx="160" cy="160" r="122"/>
          <circle class="svg-anel" cx="160" cy="160" r="94" stroke-dasharray="2 6"/>
          <circle class="svg-anel" cx="160" cy="160" r="68"/>
          <g id="varredura"><path d="M160 160 L160 38 A122 122 0 0 1 216 54 Z" fill="url(#grad-varre)"/></g>
          <circle id="pulso1" cx="160" cy="160" r="56" stroke-width="1.5"/>
          <circle id="pulso2" cx="160" cy="160" r="56" stroke-width="1.5"/>
          <circle id="nucleo" cx="160" cy="160" r="52"/>
          <circle class="satelite s1" cx="160" cy="42" r="3"/>
          <circle class="satelite s2" cx="278" cy="160" r="2.5"/>
          <circle class="satelite s3" cx="160" cy="248" r="2"/>
        </svg>
        <div id="nome-orbe">J.A.R.V.I.S</div>
        <div id="estado-legenda">MUTADO</div>
        <div id="dica">clique no orbe ou tecle espaço para ativar</div>
      </div>

      <div id="controles" onclick="event.stopPropagation()">
        <div id="linha-input">
          <span class="rot">INPUT:</span>
          <div class="seg">
            <button id="m-mic" class="ativa" onclick="modo('mic')">MIC</button>
            <button id="m-txt" onclick="modo('texto')">TEXT</button>
          </div>
          <span class="rot" id="ultima-metrica" style="margin-left:auto"></span>
        </div>
        <div id="caixa-texto">
          <input type="text" id="entrada-texto" placeholder="digite a pergunta e tecle Enter...">
          <button onclick="enviarTexto()">ENVIAR</button>
        </div>
      </div>
    </div>

    <!-- --------------------------------------------------- coluna direita -->
    <div class="coluna" id="dir">
      <div class="abas" id="abas-dir">
        <button class="ativa" data-p="conversa">CONVERSA</button>
        <button data-p="aula">AULA</button>
        <button data-p="fontes">FONTES</button>
        <button data-p="log">LOG</button>
      </div>
      <div class="painel-scroll">
        <div data-painel="conversa" id="conversa"><p class="vazio">Nenhuma interação ainda.</p></div>
        <div data-painel="aula" id="aula" hidden>
          <div id="aula-cabecalho"></div>
          <div class="titulo-secao">SUGESTÕES</div>
          <div id="aula-fila"><p class="vazio">Nada sugerido ainda.</p></div>
          <div class="titulo-secao" style="margin-top:16px">COOLDOWNS</div>
          <div id="aula-cooldowns"><p class="vazio">nenhum ativo</p></div>
          <div class="titulo-secao" style="margin-top:16px">LINHA DO TEMPO</div>
          <div id="aula-linha"></div>
        </div>

        <div data-painel="fontes" id="fontes" hidden><p class="vazio">As citações dos seus documentos aparecem aqui.</p></div>
        <div data-painel="log" id="log" hidden></div>
      </div>
    </div>
  </div>
</div>

<script>
const ROTULOS={
  mudo:["MUTADO","clique no orbe ou tecle espaço para ativar"],
  ouvindo:["OUVINDO","pode falar — detecto sozinho quando você parar"],
  processando:["PROCESSANDO","consultando seus documentos..."],
  falando:["FALANDO","fale por cima ou clique para interromper"],
};
let ws,balao=null,parcial="",modoAtual="mic",aoVivo=false;
// Procedência da resposta em curso. O evento "fontes" sempre chega ANTES do
// primeiro token, então quando o balão do JARVIS é criado já sabemos se a
// resposta vem dos arquivos do usuário ou do conhecimento do modelo.
let modoResposta="conversa";

/* ---------------------------------------------------------- abas */
function ligarAbas(idAbas){
  const cont=document.getElementById(idAbas);
  cont.querySelectorAll("button").forEach(b=>b.onclick=()=>{
    cont.querySelectorAll("button").forEach(x=>x.classList.remove("ativa"));
    b.classList.add("ativa");
    const raiz=cont.parentElement;
    raiz.querySelectorAll("[data-painel]").forEach(p=>p.hidden=p.dataset.painel!==b.dataset.p);
  });
}
ligarAbas("abas-esq");ligarAbas("abas-dir");

/* ------------------------------------------------------ conexão */
function conectar(){
  ws=new WebSocket(`ws://${location.host}/ws`);
  ws.onopen=()=>{aoVivo=true;carregarDispositivos();carregarRag();carregarCatalogo();carregarSeguranca();carregarAula();};
  ws.onmessage=e=>tratar(JSON.parse(e.data));
  ws.onclose=()=>{
    aoVivo=false;
    definirStatus("offline","SEM CONEXÃO");
    setTimeout(conectar,1500);   // reconecta sozinho: o painel nunca fica órfão
  };
  ws.onerror=()=>{};
}
function enviar(cmd,extra={}){if(ws&&ws.readyState===1)ws.send(JSON.stringify({cmd,...extra}));}
document.addEventListener("keydown",e=>{
  if(e.code==="Space"&&e.target===document.body){e.preventDefault();enviar("alternar");}
  // Esc interrompe a fala de qualquer lugar — inclusive com o cursor no campo
  // de texto, que é justamente quando o mouse está longe do orbe.
  if(e.key==="Escape"){enviar("mutar");}
});
// Listener explícito em vez de atributo inline: o inline depende do objeto
// `event` global, que alguns contextos (e navegadores automatizados) não
// entregam. Assim o Enter é confiável e testável.
document.getElementById("entrada-texto").addEventListener("keydown",e=>{
  if(e.key==="Enter"){e.preventDefault();enviarTexto();}
});

/* ------------------------------------------------------ comandos */
function modo(m){
  modoAtual=m;
  document.getElementById("m-mic").classList.toggle("ativa",m==="mic");
  document.getElementById("m-txt").classList.toggle("ativa",m==="texto");
  document.getElementById("caixa-texto").classList.toggle("on",m==="texto");
  if(m==="texto"){enviar("mutar");document.getElementById("entrada-texto").focus();}
}
function enviarTexto(){
  const el=document.getElementById("entrada-texto");
  const t=el.value.trim();
  if(!t)return;
  enviar("texto",{texto:t,falar:true});
  el.value="";
}
function desligar(){
  if(confirm("Desligar o JARVIS? O servidor será encerrado."))enviar("desligar");
}
async function carregarDispositivos(){
  try{
    const d=await (await fetch("/api/dispositivos")).json();
    preencher("sel-entrada",d.entradas);preencher("sel-saida",d.saidas);
  }catch(e){}
}
function preencher(id,itens){
  const s=document.getElementById(id);
  s.innerHTML=itens.map(i=>
    `<option value="${i.id}" ${i.padrao?"selected":""}>${i.id}: ${esc(i.nome)}</option>`).join("");
}
function trocarDispositivo(){
  enviar("dispositivo",{
    entrada:parseInt(document.getElementById("sel-entrada").value),
    saida:parseInt(document.getElementById("sel-saida").value)});
}
async function carregarRag(){
  try{
    const r=await (await fetch("/api/indice")).json();
    document.getElementById("lista-rag").innerHTML=
      linha("arquivos",r.arquivos)+linha("chunks",r.chunks)+
      linha("trechos/resposta",r.trechos_por_resposta)+
      `<div class="titulo-secao" style="margin-top:18px">MODELOS</div>`+
      linha("llm",r.llm)+linha("stt",r.stt)+linha("tts",r.tts)+
      linha("embeddings",(r.embeddings||"").split("/").pop())+
      linha("reranker",(r.reranker||"").split("/").pop())+
      linha("modo sem contexto", r.modo_conversa?"conversa":"estrito")+
      (r.chunks===0?`<p class="vazio" style="margin-top:14px">Índice vazio. Coloque arquivos em <b>data/documents/</b> e rode <b>jarvis.py indexar</b>.</p>`:"")+
      formatosHtml(r.formatos);
  }catch(e){}
}
const linha=(a,b)=>`<div class="linha-info"><span>${esc(a)}</span><span>${esc(String(b??"—"))}</span></div>`;

/* ---------------------------------------------------- catálogo e permissões */
let CATALOGO=null;
async function carregarCatalogo(){
  try{ CATALOGO=await (await fetch("/api/catalogo")).json(); pintarCatalogo(); }catch(e){}
}
function pintarCatalogo(){
  if(!CATALOGO||!CATALOGO.grupos)return;
  const cx=document.getElementById("filtro-catalogo");
  const filtro=((cx&&cx.value)||"").toLowerCase();
  document.getElementById("resumo-catalogo").innerHTML=
    `<b>${CATALOGO.ativos}</b> ativos de ${CATALOGO.total} — ${Object.keys(CATALOGO.grupos).length} categorias`;
  let html="";
  for(const [grupo,itens] of Object.entries(CATALOGO.grupos)){
    const vis=itens.filter(f=>!filtro||f.nome.toLowerCase().includes(filtro)
                             ||(f.apelidos||[]).join(" ").toLowerCase().includes(filtro));
    if(!vis.length)continue;
    html+=`<div class="grupo-cat">${esc(grupo)} (${vis.length})</div>`;
    for(const f of vis){
      const on=f.status==="ativo";
      html+=`<div class="item-cat ${on?"on":"off"}" title="${esc(f.descricao||"")}">`
          +`<span>${f.icone||"📦"}</span><span class="nm">${esc(f.nome)}</span>`
          +`<span class="lig" data-nome="${esc(f.nome)}" data-on="${on?1:0}">${on?"ON":"OFF"}</span></div>`;
    }
  }
  const alvo=document.getElementById("lista-catalogo");
  alvo.innerHTML=html||'<p class="vazio">nada encontrado com esse filtro</p>';
  // Listener delegado em vez de onclick inline: nomes de app têm aspas e
  // acentos que quebrariam a string do atributo.
  alvo.querySelectorAll(".lig").forEach(b=>b.onclick=()=>
    enviar("catalogo_alternar",{nome:b.dataset.nome, ativo:b.dataset.on==="1"}));
}

/* ------------------------------------------- perfil, memória e plugins */
async function carregarVoz(){
  try{
    const d=await (await fetch("/api/voz")).json();
    let html = linha("motor", d.motor_tts);
    if(d.motor_tts==="voicebox"){
      html += linha("perfil", d.perfil||"(nenhum)")
            + linha("engine", d.engine)
            + linha("última frase", d.ultimo_ms?`${Math.round(d.ultimo_ms)} ms`:"—");
      // Caiu para a reserva: o usuário está ouvindo o Piper, não a voz que
      // configurou. Isso tem de estar na tela, não só no log.
      if(d.usando_reserva)
        html += `<div class="item-cat off"><span>⚠️</span><span class="nm">falando com a voz reserva (${esc(d.reserva||"Piper")})</span></div>`;
      if(d.aviso)
        html += `<div class="item-cat off"><span>ℹ️</span><span class="nm">${esc(d.aviso)}</span></div>`;
    } else {
      html += linha("voz", d.voz||"");
    }
    document.getElementById("voz-info").innerHTML = html;
  }catch(e){}
}

async function carregarLlm(){
  try{
    const d=await (await fetch("/api/llm")).json();
    const cai = d.modelo_em_uso && d.modelo_pedido && d.modelo_em_uso!==d.modelo_pedido;
    document.getElementById("llm-info").innerHTML =
      linha("provedor", d.provedor)
      + linha("modelo", d.modelo_em_uso)
      + (cai?`<div class="item-cat off"><span>⚠️</span><span class="nm">${esc(d.aviso||"")}</span></div>`:"")
      + (d.disponivel?"":`<div class="item-cat off"><span>⛔</span><span class="nm">${esc(d.aviso||"indisponível")}</span></div>`)
      + linha("raciocina", d.raciocina?"sim (filtra <think>)":"não")
      + ((d.env_aplicado||[]).length?linha("via ambiente", d.env_aplicado.join(", ")):"");
    // O raciocínio NUNCA vai para o áudio; aqui ele é só material de leitura.
    const p=document.getElementById("llm-pensamento");
    p.innerHTML = (d.debug_pensamento && d.pensamento)
      ? `<div class="titulo-secao" style="margin-top:12px">RACIOCÍNIO DO ÚLTIMO TURNO</div>
         <div class="vazio" style="white-space:pre-wrap">${esc(d.pensamento)}</div>`
      : "";
  }catch(e){}
}

async function carregarPerfis(){
  try{
    const d=await (await fetch("/api/perfis")).json();
    const box=document.getElementById("perfil-botoes");
    box.innerHTML=(d.disponiveis||[]).map(p=>
      `<button data-n="${esc(p.nome)}"${p.nome===d.ativo?' class="on"':''}>`
      +`${esc(p.rotulo.toUpperCase())}</button>`).join("");
    box.querySelectorAll("button").forEach(b=>b.onclick=async()=>{
      await fetch("/api/perfis/"+b.dataset.n,{method:"POST"});
      carregarPerfis();
    });
    document.getElementById("perfil-tom").textContent=
      (d.perfil&&d.perfil.tom)||"—";
  }catch(e){}
}

async function carregarMemoria(){
  try{
    const d=await (await fetch("/api/memoria")).json();
    const st=d.stats||{};
    document.getElementById("memoria-stats").innerHTML=
      `<b>${st.fatos||0}</b> fatos · ${st.turnos||0} turnos em ${st.sessoes||0} sessões`;
    const alvo=document.getElementById("memoria-fatos");
    alvo.innerHTML=(d.fatos||[]).length
      ? d.fatos.map(f=>`<div class="item-cat on"><span>🧠</span>`
          +`<span class="nm">${esc(f.texto)}</span>`
          +`<span class="lig" data-id="${f.id}">ESQUECER</span></div>`).join("")
      : '<p class="vazio">nada guardado ainda</p>';
    alvo.querySelectorAll(".lig").forEach(b=>b.onclick=async()=>{
      await fetch("/api/memoria/"+b.dataset.id,{method:"DELETE"});
      carregarMemoria();
    });
  }catch(e){}
}

async function buscarHistorico(){
  const q=(document.getElementById("busca-historico").value||"").trim();
  const alvo=document.getElementById("memoria-historico");
  if(!q){ alvo.innerHTML='<p class="vazio">digite e tecle Enter</p>'; return; }
  try{
    const d=await (await fetch("/api/memoria?q="+encodeURIComponent(q))).json();
    alvo.innerHTML=(d.historico||[]).length
      ? d.historico.map(o=>`<div class="linha-info"><span>${esc(o.quando)} `
          +`${o.papel==="user"?"você":"jarvis"}</span>`
          +`<span style="max-width:60%">${esc(o.conteudo.slice(0,140))}</span></div>`).join("")
      : '<p class="vazio">nada encontrado</p>';
  }catch(e){}
}

async function carregarAgenda(){
  try{
    const d=await (await fetch("/api/agenda")).json();
    const alvo=document.getElementById("agenda-lista");
    const ativas=(d.tarefas||[]).filter(t=>t.estado!=="cancelada"&&t.estado!=="concluida");
    alvo.innerHTML = ativas.length
      ? ativas.map(t=>`<div class="item-cat ${t.estado==="ativa"?"on":"off"}">`
          +`<span>${t.tipo==="once"?"⏰":t.tipo==="cron"?"🔁":"⏱"}</span>`
          +`<span class="nm" title="${esc(t.tipo)} ${esc(t.valor)}">${esc(t.pergunta.replace(/^lembrete:\s*/i,""))}`
          +`<br><small style="color:var(--fraco)">${t.estado==="ativa"?"próx. "+esc(t.proxima_txt):t.estado} · ${t.execucoes}x</small></span>`
          +`<span class="lig" data-id="${t.id}" data-acao="${t.estado==="ativa"?"pausar":"retomar"}">${t.estado==="ativa"?"PAUSAR":"RETOMAR"}</span>`
          +`<span class="lig" data-id="${t.id}" data-acao="cancelar" style="margin-left:4px">✕</span></div>`).join("")
      : '<p class="vazio">nada agendado</p>';
    alvo.querySelectorAll(".lig").forEach(b=>b.onclick=async()=>{
      await fetch(`/api/agenda/${b.dataset.id}/${b.dataset.acao}`,{method:"POST"});
      carregarAgenda();
    });
  }catch(e){}
}

async function carregarSkills(){
  try{ pintarSkills(await (await fetch("/api/skills")).json()); }catch(e){}
}
async function recarregarSkills(){
  try{ pintarSkills(await (await fetch("/api/skills/recarregar",{method:"POST"})).json()); }catch(e){}
}
function pintarSkills(d){
  const alvo=document.getElementById("lista-skills");
  let html=(d.skills||[]).map(s=>
    `<div class="item-cat on" title="${esc(s.descricao)} — gatilhos: ${esc((s.gatilhos||[]).join(', '))}"><span>📘</span>`
    +`<span class="nm">${esc(s.nome)}</span><span class="lig">${s.usos||0}x</span></div>`).join("");
  html+=(d.problemas||[]).map(p=>
    `<div class="item-cat off"><span>⚠️</span><span class="nm">${esc(p.arquivo)}</span>`
    +`<span class="lig">${esc(p.motivo.slice(0,40))}</span></div>`).join("");
  alvo.innerHTML=html||'<p class="vazio">nenhuma skill em skills/</p>';
}

async function carregarPlugins(){
  try{ pintarPlugins(await (await fetch("/api/plugins")).json()); }catch(e){}
}
async function recarregarPlugins(){
  try{ pintarPlugins(await (await fetch("/api/plugins/recarregar",
                                        {method:"POST"})).json()); }catch(e){}
}
function pintarPlugins(d){
  const alvo=document.getElementById("lista-plugins");
  let html=(d.plugins||[]).map(p=>
    `<div class="item-cat on" title="${esc(p.descricao)}"><span>🔌</span>`
    +`<span class="nm">${esc(p.nome)}</span>`
    +`<span class="lig">${esc(p.capacidade)}</span></div>`).join("");
  // Um plugin recusado aparece COM O MOTIVO. Falhar em silêncio deixaria
  // quem escreveu o arquivo sem nenhuma pista do que houve.
  html+=(d.problemas||[]).map(p=>
    `<div class="item-cat off"><span>⚠️</span>`
    +`<span class="nm">${esc(p.arquivo)}</span>`
    +`<span class="lig">${esc(p.motivo.slice(0,40))}</span></div>`).join("");
  alvo.innerHTML=html||'<p class="vazio">nenhum plugin em plugins/</p>';
}

async function carregarSeguranca(){
  try{ pintarSeguranca(await (await fetch("/api/seguranca")).json()); }catch(e){}
}
function pintarSeguranca(d){
  if(!d||!d.nivel)return;
  const el=document.getElementById("selo-nivel");
  const ico={leitura:"🔒",edicao:"✏️",admin:"⚠️"}[d.nivel]||"🔒";
  const resta=d.segundos_restantes?` ${Math.ceil(d.segundos_restantes/60)}min`:"";
  el.dataset.n=d.nivel;
  el.textContent=`${ico} ${d.nivel.toUpperCase()}${resta}`;
}
setInterval(carregarSeguranca,15000);
carregarPerfis(); carregarMemoria(); carregarPlugins(); carregarSkills(); carregarLlm(); carregarVoz(); carregarAgenda();
// A aba EU não vive de polling: recarrega quando o usuário a abre, porque
// fatos e plugins só mudam por ação dele.
document.querySelectorAll('#abas-esq button').forEach(b=>b.addEventListener("click",()=>{
  if(b.dataset.p==="eu"){ carregarPerfis(); carregarMemoria(); carregarPlugins(); carregarSkills(); carregarLlm(); carregarVoz(); carregarAgenda(); }
}));

/* ------------------------------------------------------------- modo aula */
async function carregarAula(){
  try{ pintarAula(await (await fetch("/api/aula")).json()); }catch(e){}
}
function pintarAula(d){
  if(!d)return;
  document.getElementById("selo-aula").hidden = !d.ativa;
  const cab=document.getElementById("aula-cabecalho");
  cab.innerHTML = d.ativa
    ? `<p class="vazio">Gravando há <b>${Math.floor(d.duracao_s/60)}min</b>. Não vou falar.
       ${d.automatico
         ? 'Diga <b>"vamos abrir o&nbsp;X"</b> e eu abro na hora; o resto vira sugestão abaixo.'
         : "Aprove as sugestões abaixo."}
       <br><a href="/api/aula/exportar" style="color:var(--ciano)">baixar linha do tempo (.md)</a></p>`
    : `<p class="vazio">Modo aula desligado. Diga <b>"Jarvis, modo aula"</b> ou
       <a href="#" onclick="enviar('aula_alternar');return false" style="color:var(--ciano)">ligue aqui</a>.</p>`;

  const fila=document.getElementById("aula-fila");
  fila.innerHTML = (d.pendentes||[]).length
    ? d.pendentes.map(s=>`<div class="sug">
        <div class="t">${s.icone||"🔎"} <b>${esc(s.alvo)}</b>
          <span style="color:var(--fraco);font-size:10px">${s.tipo==="abrir"?"abrir":"buscar no Google"}</span></div>
        <div class="f" title="${esc(s.frase)}">"${esc(s.frase)}"</div>
        <div class="b">
          <button class="sim" data-sim="${s.id}">ABRIR</button>
          <button data-nao="${s.id}">IGNORAR</button>
        </div></div>`).join("")
    : '<p class="vazio">Nada sugerido ainda.</p>';
  fila.querySelectorAll("[data-sim]").forEach(b=>b.onclick=()=>enviar("aula_aceitar",{id:b.dataset.sim}));
  fila.querySelectorAll("[data-nao]").forEach(b=>b.onclick=()=>enviar("aula_recusar",{id:b.dataset.nao}));

  const cds=document.getElementById("aula-cooldowns");
  cds.innerHTML = (d.cooldowns||[]).length
    ? d.cooldowns.map(c=>`<div class="cd"><span>${esc(c.nome)}</span>
        <span>${Math.ceil(c.restante_s/60)}min${c.suprimidas?` · ${c.suprimidas}x ignoradas`:""}</span></div>`).join("")
    : '<p class="vazio">nenhum ativo</p>';

  const tl=document.getElementById("aula-linha");
  tl.innerHTML = (d.linha||[]).slice(-40).reverse().map(i=>
    `<div class="tl ${esc(i.tipo)}"><span class="h">${i.hora}</span>
     <span>${esc(i.texto)}${i.detalhe?` <span style="color:#2f4d63">— ${esc(i.detalhe)}</span>`:""}</span></div>`).join("");
}
setInterval(()=>{ if(!document.querySelector('[data-painel="aula"]').hidden) carregarAula(); }, 2000);
function formatosHtml(f){
  if(!f)return "";
  const grupos=Object.keys(f).filter(k=>k[0]!=="_");
  return `<div class="titulo-secao" style="margin-top:20px">FORMATOS ACEITOS (${f._total})</div>`+
    grupos.map(g=>`<div style="margin-bottom:9px">
      <div style="color:var(--ciano);font-size:10px;letter-spacing:.12em">${esc(g.toUpperCase())}</div>
      <div style="color:var(--fraco);font-size:10px;line-height:1.6;word-break:break-word">${esc(f[g].join(" · "))}</div>
    </div>`).join("");
}

/* ------------------------------------------------------- eventos */
function tratar(ev){
  switch(ev.tipo){
    case "estado":{
      document.body.dataset.estado=ev.estado;
      const [r,d]=ROTULOS[ev.estado]||["",""];
      document.getElementById("estado-legenda").textContent=r;
      document.getElementById("dica").textContent=d;
      break;
    }
    case "catalogo_mudou": carregarCatalogo(); break;
    case "aula_mudou": case "aula": case "aula_sugestoes": carregarAula(); break;
    case "seguranca": pintarSeguranca(ev.dados); break;
    case "metricas":{
      pintarMetricas(ev.dados);
      (ev.dados.alertas||[]).forEach(a=>addLog(a,true));  // 'true' = só uma vez
      break;
    }
    case "saude":pintarSaude(ev.saude);break;
    case "log":addLog(ev);break;
    case "resumo":{
      const m=ev.medicoes||{};
      addLog({texto:`📰 resumo do dia: ${m.secoes|0} seções${m.falhas?`, ${m.falhas} falharam`:""}`});
      break;
    }
    case "pesquisa":{
      const d=ev.dados||{};
      addLog({texto:`🔬 pesquisa: ${(d.subperguntas||[]).length} sub-perguntas, ${(d.fontes||[]).length} fontes, ${Math.round((d.etapas_ms||{}).total||0)/1000}s`});
      break;
    }
    case "agenda":{
      addLog({texto:`⏰ ${ev.texto}`, nivel:(ev.medicoes||{}).ok===0?"aviso":"info"});
      if(!document.querySelector('[data-painel="eu"]').hidden) carregarAgenda();
      break;
    }
    case "ditado":{
      const ativo = (ev.medicoes||{}).ativo;
      const alvo = (ev.dados||{}).janela || "";
      // Ditando, o texto NAO vira balao de conversa: ele foi para outro
      // aplicativo. Vira linha de log, com o destino, para voce ver onde caiu.
      addLog({texto: ativo ? `⌨ ${ev.texto}${alvo?"  →  "+alvo.slice(0,40):""}`
                           : `⌨ ${ev.texto}`,
              nivel: ativo ? "info" : "aviso"});
      const selo=document.getElementById("selo-ditado");
      if(selo) selo.hidden = !ativo;
      break;
    }
    case "enfileirado":{
      // O balão aparece na hora, com a posição na fila. O usuário precisa ver
      // que a pergunta dele FOI recebida — antes ela sumia sem sinal nenhum.
      addBalao("eu","VOCÊ",ev.texto,`na fila (${ev.na_fila}) — respondendo a anterior`);
      break;
    }
    case "transcricao":{
      addBalao("eu","VOCÊ",ev.texto,
        ev.origem==="texto"?"entrada por teclado":`STT ${Math.round(ev.stt_ms)}ms · ${ev.audio_s}s`);
      balao=null;parcial="";
      break;
    }
    case "token":{
      parcial+=ev.texto;
      if(!balao){
        const SELOS={documentos:["docs","DOS SEUS ARQUIVOS"],
                     web:["web","DA INTERNET"],
                     acao:["acao","AÇÃO"],
                     conversa:["conversa","CONVERSA"],
                     resumo:["acao","RESUMO DO DIA"],
                     pesquisa:["docs","PESQUISA PROFUNDA"],
                     agenda:["acao","AGENDA"],
                     memoria:["acao","MEMÓRIA"],
                     perfil:["acao","PERFIL"],
                     plugin:["acao","PLUGIN"],
                     comando:["acao","COMANDO"]};
        const [cls,txt]=SELOS[modoResposta]||SELOS.conversa;
        const selo=`<span class="selo ${cls}">${txt}</span>`;
        balao=addBalao("jarvis","JARVIS","","",selo);
      }
      balao.querySelector(".c").textContent=parcial;
      rolar();
      break;
    }
    case "resposta":{
      if(balao){
        const m=ev.medicoes||{},p=[];
        if(m.stt_ms)p.push(`stt ${Math.round(m.stt_ms)}ms`);
        if(m.retrieval_ms)p.push(`busca ${Math.round(m.retrieval_ms)}ms`);
        if(m.ttft_ms)p.push(`1º token ${Math.round(m.ttft_ms)}ms`);
        if(m.primeira_fala_ms)p.push(`1ª fala ${Math.round(m.primeira_fala_ms)}ms`);
        balao.querySelector(".met").textContent=p.join(" · ");
        document.getElementById("ultima-metrica").textContent=
          m.primeira_fala_ms?`1ª FALA ${Math.round(m.primeira_fala_ms)}ms`:"";
      }
      balao=null;
      break;
    }
    case "fontes":{
      const alvo=document.getElementById("fontes");
      modoResposta=(ev.medicoes&&ev.medicoes.modo)||"conversa";
      if(modoResposta==="web"){
        alvo.innerHTML=`<div class="titulo-secao">RESULTADOS DA INTERNET</div>`+
          ev.fontes.map(f=>`<div class="fonte">
            <div class="t">${esc(f.citation)}</div>
            <div class="s">${esc(f.source_path)}</div>
            <div class="x">${esc((f.text||"").slice(0,300))}…</div></div>`).join("");
        break;
      }
      if(!ev.fontes||!ev.fontes.length){
        const sc=ev.medicoes&&ev.medicoes.best_score;
        alvo.innerHTML=`<p class="vazio">Esta resposta veio do <b>conhecimento do modelo</b>, não dos seus arquivos.<br><br>
          Nada relevante foi encontrado em data/documents${sc!==undefined?` (melhor score ${sc}, abaixo do limiar)`:""}.
          O JARVIS conversa normalmente nesse caso, mas não vai atribuir a informação aos seus documentos.</p>`;
      }else{
        alvo.innerHTML=ev.fontes.map(f=>`<div class="fonte">
          <div class="t">${esc(f.citation)}</div>
          <div class="s">relevância ${f.score}</div>
          <div class="x">${esc((f.text||"").slice(0,300))}…</div></div>`).join("");
      }
      break;
    }
    case "acao":{
      const arg=(ev.argumentos&&ev.argumentos.argumentos)||{};
      if(ev.ferramenta==="lista"||ev.ferramenta==="nota"){addLog({texto:`${ev.ferramenta}: ${arg.acao||""} ${arg.lista||""}`});break;}
      const alvo=arg.consulta||arg.alvo||"";
      const rotulo=ev.ferramenta==="buscar_na_web"?"buscando na internet":"abrindo no computador";
      // O modo é fixado aqui porque o evento "fontes" (que normalmente define
      // o selo) chega ANTES da decisão de ferramenta e diria "conversa".
      if(ev.ferramenta!=="buscar_na_web")modoResposta="acao";
      addAcao(rotulo, alvo);
      addLog({texto:`${rotulo}: ${alvo}`});
      break;
    }
    case "acao_ok":{
      const ms=ev.medicoes&&ev.medicoes.busca_ms;
      addLog({texto:ev.texto+(ms?` (${Math.round(ms)}ms)`:""),
              nivel:(ev.medicoes&&ev.medicoes.ok===0)?"aviso":"info"});
      break;
    }
    case "interrompido":{if(balao)balao.classList.add("cortado");balao=null;break;}
    case "descartado":addLog({texto:"turno descartado: "+ev.motivo,nivel:"aviso"});break;
    case "erro":addLog({texto:ev.texto,nivel:"erro"});break;
    case "limpo":{document.getElementById("conversa").innerHTML="";balao=null;break;}
    case "desligando":definirStatus("offline","DESLIGANDO...");break;
  }
}

/* ------------------------------------------------------ pintores */
function pintarMetricas(d){
  barra("cpu",d.cpu.percent,`${d.cpu.nucleos}C/${d.cpu.threads}T · ${d.cpu.freq_mhz} MHz`);
  barra("ram",d.ram.percent,`${d.ram.usado_gb} / ${d.ram.total_gb} GB`);
  if(d.gpu.disponivel)
    barra("gpu",d.gpu.vram_percent,`${d.gpu.usado_mb} / ${d.gpu.total_mb} MB · ${d.gpu.temp}°C · uso ${d.gpu.percent}%`);
  else barra("gpu",0,d.gpu.nome);
}
function barra(id,pct,sub){
  pct=Math.max(0,Math.min(100,pct||0));
  document.getElementById(id+"-v").textContent=pct.toFixed(0)+"%";
  const b=document.getElementById(id+"-b");
  b.querySelector("i").style.width=pct+"%";
  b.classList.toggle("quente",pct>=70&&pct<88);
  b.classList.toggle("critica",pct>=88);
  document.getElementById(id+"-s").textContent=sub;
}
function definirStatus(e,txt){
  const el=document.getElementById("status-topo");
  el.dataset.e=e;el.textContent=txt;
}
function pintarSaude(s){
  if(!s)return;
  const mapa={online:"ONLINE",iniciando:"INITIALIZING...",degradado:"DEGRADADO",offline:"OFFLINE"};
  definirStatus(s.estado,mapa[s.estado]||s.estado.toUpperCase());
  const nomes={stt:"RECONHECIMENTO",tts:"SÍNTESE DE VOZ",llm:"MODELO DE LINGUAGEM",
    embeddings:"EMBEDDINGS",reranker:"RERANKER",microfone:"MICROFONE",
    saida_audio:"SAÍDA DE ÁUDIO",vad:"DETECÇÃO DE FALA"};
  const ordem=["llm","stt","tts","embeddings","reranker","microfone","saida_audio","vad"];
  const cor=v=>v===true?"var(--ok)":v===false?"var(--erro)":"var(--alerta)";
  const ico=v=>v===true?"OK":v===false?"FALHA":"...";
  document.getElementById("lista-saude").innerHTML=ordem.filter(k=>s.componentes[k])
    .map(k=>{const c=s.componentes[k];
      return `<div class="linha-info"><span>${nomes[k]||k}</span>
              <span style="color:${cor(c.ok)}" title="${esc(c.detalhe||"")}">${ico(c.ok)}</span></div>`;}).join("");
  if(s.falhas&&s.falhas.length)s.falhas.forEach(f=>addLog({texto:f,nivel:"erro"},true));
}
const vistos=new Set();
function addLog(ev,unico){
  if(unico){if(vistos.has(ev.texto))return;vistos.add(ev.texto);}
  const d=document.createElement("div");
  d.className="log-linha "+(ev.nivel||"info");
  const h=new Date((ev.ts||Date.now()/1000)*1000).toLocaleTimeString("pt-BR",{hour12:false});
  d.innerHTML=`<span class="hora">${h}</span>${esc(ev.texto)}`;
  const c=document.getElementById("log");
  c.appendChild(d);
  while(c.children.length>250)c.removeChild(c.firstChild);
  c.scrollTop=c.scrollHeight;
}
function addAcao(rotulo,detalhe){
  const c=document.getElementById("conversa");
  if(c.querySelector(".vazio"))c.innerHTML="";
  const d=document.createElement("div");
  d.className="acao-linha";
  d.innerHTML=`▸ ${esc(rotulo)}<div class="det">${esc(detalhe)}</div>`;
  c.appendChild(d);rolar();
}
function addBalao(cls,quem,txt,met,selo){
  const c=document.getElementById("conversa");
  if(c.querySelector(".vazio"))c.innerHTML="";
  const d=document.createElement("div");
  d.className="balao "+cls;
  d.innerHTML=`<div class="quem">${esc(quem)}${selo||""}</div><div class="c">${esc(txt)}</div><div class="met">${esc(met)}</div>`;
  c.appendChild(d);rolar();
  return d;
}
function rolar(){const c=document.getElementById("conversa");c.parentElement.scrollTop=c.parentElement.scrollHeight;}
function esc(s){const d=document.createElement("div");d.textContent=s??"";return d.innerHTML;}
/* Marcas de escala ao redor do anel externo: 60 traços, 1 em cada 5 mais
   longo. Geradas em JS para não inflar o HTML com 60 elementos escritos à mão. */
(function marcas(){
  const g=document.getElementById("marcas");let h="";
  for(let i=0;i<60;i++){
    const a=i*6*Math.PI/180,forte=i%5===0,r1=forte?142:147,r2=155;
    h+=`<line class="marca${forte?" forte":""}" x1="${160+r1*Math.cos(a)}" y1="${160+r1*Math.sin(a)}"
         x2="${160+r2*Math.cos(a)}" y2="${160+r2*Math.sin(a)}"/>`;
  }
  g.innerHTML=h;
})();
conectar();
</script>
</body>
</html>"""
