"""Verificação do sistema: o botão do painel que diz, em segundos, o que está
de pé AGORA no JARVIS que está a correr — e o que fazer quando não está.

DIFERENTE DO DOUTOR, E COM AS PEÇAS DELE
core/doutor.py diagnostica a MÁQUINA a partir do config (o Ollama responde?
a voz está no disco?) e pode correr com o JARVIS desligado. Isto pergunta ao
JARVIS VIVO: o microfone que o loop abriu, o Whisper que carregou, a pílula
que lançou, a ponte que ligou. Os itens, o relatório e a medição de tempo
são os do doutor (Item, Relatorio, _medir), e a verificação da voz no disco
é a dele.

O MICROFONE SEM TOCAR NO PORTAUDIO
A tentação era abrir um stream de teste e medir o nível. Não: o PortAudio
não é thread-safe a abrir e fechar streams (o crash 0xc0000005 de setembro,
ver adapters/audio.py), e o laço de voz tem o microfone aberto. O nível vem
do MedidorNivel, que o próprio laço alimenta com os quadros que já lê — zero
chamadas ao PortAudio daqui. Nem `query_devices`: o dispositivo "existe" se
o loop o abriu e ele está a mandar quadros.

CADA ITEM COM PRAZO, TODOS EM PARALELO
O Ollama tem 4 s, o `claude auth status` e o OCR (um PowerShell) 15 s; o
resto é ler atributos. Correm juntos, e a verificação inteira cabe no prazo
do mais lento — um item que estoure vira ERRO com a exceção, nunca uma
página em branco.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

from core.doutor import AVISO, ERRO, OK, PULADO, Item, Relatorio, _medir

SEM_JANELA = 0x08000000          # CREATE_NO_WINDOW: nada de consola a piscar
PRAZO_TOTAL_S = 20.0


# ------------------------------------------------------- nível do microfone
class MedidorNivel:
    """O nível de entrada, medido nos quadros que o laço de voz já lê.

    Guarda o PICO dos últimos segundos, e não o último quadro: entre duas
    palavras o nível cai para o ruído da sala, e a verificação diria "muito
    baixo" a meio de uma frase. Nunca levanta — corre na thread do microfone.
    """

    JANELA_S = 3.0

    def __init__(self, relogio: Callable[[], float] = time.monotonic):
        self._relogio = relogio
        self.ultimo_em = 0.0
        self.pico_db = -120.0
        self._pico_em = 0.0
        self.quadros = 0

    @staticmethod
    def db(frame: bytes) -> float:
        import numpy as np

        s = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
        if s.size == 0:
            return -120.0
        rms = math.sqrt(float(np.dot(s, s)) / s.size)
        return 20.0 * math.log10(rms / 32768.0 + 1e-6)

    def medir(self, frame: bytes) -> None:
        try:
            nivel = self.db(frame)
        except Exception:
            return
        agora = self._relogio()
        if nivel >= self.pico_db or agora - self._pico_em > self.JANELA_S:
            self.pico_db, self._pico_em = nivel, agora
        self.ultimo_em = agora
        self.quadros += 1

    def ha_s(self) -> float:
        """Segundos desde o último quadro (infinito se nunca houve)."""
        return math.inf if not self.quadros else self._relogio() - self.ultimo_em


# -------------------------------------------------------------- contexto
def _obter_json(url: str, timeout: float) -> Any:
    import urllib.request

    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def _correr(cmd: List[str], timeout: float) -> Tuple[int, str, str]:
    kw = {"creationflags": SEM_JANELA} if sys.platform == "win32" else {}
    r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                       stdin=subprocess.DEVNULL, **kw)
    dec = lambda b: (b or b"").decode("utf-8", "ignore")   # noqa: E731
    return r.returncode, dec(r.stdout), dec(r.stderr)


def _uia_disponivel() -> Tuple[bool, str]:
    from adapters import uia

    return uia.disponivel()


@dataclass
class Contexto:
    """O JARVIS vivo, visto de fora. O app preenche; os testes trocam o
    mundo real (rede, processos, COM) por dublês."""
    cfg: Any
    loop: Any = None                  # VoiceLoop (None = servidor sem loop)
    pilula: Any = None                # subprocess.Popen da pílula
    ponte_pc: Any = None              # interfaces.ponte.Ponte, no PC
    pc_ligado: Optional[bool] = None  # na VPS: o PC está ligado pela ponte?
    pasta: Optional[Path] = None
    plataforma: str = sys.platform
    obter_json: Callable[[str, float], Any] = _obter_json
    correr: Callable[[List[str], float], Tuple[int, str, str]] = _correr
    uia: Callable[[], Tuple[bool, str]] = _uia_disponivel
    encontrar_claude: Optional[Callable[[str], Optional[str]]] = None

    @property
    def sem_audio(self) -> bool:
        return not getattr(getattr(self.cfg, "audio", None), "habilitado", True)

    @property
    def assistente(self):
        return getattr(self.loop, "assistant", None)


def _componente(ctx: Contexto, nome: str) -> Optional[dict]:
    saude = getattr(ctx.loop, "saude", None)
    return getattr(saude, "componentes", {}).get(nome) if saude is not None else None


def _servidor(ctx: Contexto) -> Optional[Item]:
    if ctx.sem_audio:
        return Item("", PULADO, "modo servidor (VPS): sem microfone, voz nem ecrã")
    if ctx.loop is None:
        return Item("", ERRO, "o loop de voz não está a correr neste servidor",
                    "arranque o JARVIS normalmente (python jarvis.py voz)")
    return None


# ----------------------------------------------------------- verificações
def _microfone(ctx: Contexto) -> Item:
    pulado = _servidor(ctx)
    if pulado:
        return pulado
    loop = ctx.loop
    mic = getattr(loop, "mic", None)
    if mic is None:
        pronto = getattr(loop, "_audio_pronto", None)
        if pronto is not None and not pronto.is_set():
            return Item("", AVISO, "o microfone ainda está a abrir",
                        "espere uns segundos e verifique de novo")
        tentou = list(getattr(mic, "tentativas", []) or [])
        return Item("", ERRO, "o microfone não abriu" + (f" ({tentou[-1]})" if tentou else ""),
                    "confirme que está ligado e o nome em audio.input_device; "
                    "o seletor de entrada está no painel")
    nome = getattr(mic, "device_nome", "") or "microfone"
    origem = str(getattr(mic, "device_origem", "") or "")
    med = getattr(loop, "nivel_entrada", None)
    if getattr(loop, "_mudo", False):
        return Item("", AVISO, f"'{nome}' pronto, mas MUDO: o nível não é medido",
                    "tire do mudo (botão do microfone no painel) e fale, depois "
                    "verifique de novo")
    if med is None or med.ha_s() > 5.0:
        return Item("", ERRO, f"'{nome}' aberto, mas sem áudio a chegar",
                    "o dispositivo deixou de mandar som: troque de microfone no "
                    "painel ou reinicie o JARVIS")
    detalhe = f"'{nome}' · nível {med.pico_db:.0f} dBFS"
    if med.pico_db < -65.0:
        return Item("", AVISO, detalhe + " (quase silêncio)",
                    "fale perto do microfone; se continuar, está mudo no Windows "
                    "ou com o ganho a zero (Definições > Som > Entrada)")
    if origem.startswith("fallback"):
        return Item("", AVISO, detalhe + f" — {origem}",
                    "o microfone do config não abriu; confira audio.input_device")
    return Item("", OK, detalhe)


def _whisper(ctx: Contexto) -> Item:
    pulado = _servidor(ctx)
    if pulado:
        return pulado
    c = _componente(ctx, "stt")
    if getattr(ctx.loop, "stt", None) is None or (c and c.get("ok") is False):
        motivo = (c or {}).get("detalhe", "")
        return Item("", ERRO, "o Whisper não carregou" + (f" ({motivo})" if motivo else ""),
                    "veja o registo do arranque; com a VRAM cheia ele cai para a CPU")
    if c and c.get("ok") is None:
        return Item("", AVISO, "o Whisper ainda está a carregar", "espere e verifique de novo")
    stt = ctx.loop.stt
    if getattr(stt, "_model", True) is None:
        return Item("", AVISO, "o Whisper ainda não carregou o modelo",
                    "a primeira fala carrega-o; espere e verifique de novo")
    dispositivo = str(getattr(stt, "device", "") or "")
    modelo = getattr(stt, "modelo", "") or getattr(ctx.cfg.audio, "stt_model", "")
    return Item("", OK, f"Whisper {modelo}" + (f" na {dispositivo}" if dispositivo else ""))


def _mesmo_modelo(pedido: str, nome: str) -> bool:
    return nome == pedido or nome == f"{pedido}:latest" or (
        ":" not in pedido and nome.split(":")[0] == pedido)


def _ollama(ctx: Contexto) -> Item:
    llm_cfg = ctx.cfg.llm
    if (getattr(llm_cfg, "provider", "ollama") or "ollama") != "ollama":
        return Item("", PULADO, f"o modelo não é do Ollama ({llm_cfg.provider})")
    llm = getattr(ctx.assistente, "llm", None)
    pedido = str(getattr(llm, "model", "") or llm_cfg.model)
    base = llm_cfg.host.rstrip("/")
    try:
        nomes = [m.get("name", "") for m in (ctx.obter_json(base + "/api/tags", 4.0)
                                            or {}).get("models", [])]
    except Exception as exc:
        return Item("", ERRO, f"o Ollama não responde em {llm_cfg.host} ({type(exc).__name__})",
                    "inicie o Ollama (ollama serve, ou abra a app)")
    if getattr(llm, "recusado", False) is True:
        return Item("", ERRO, f"'{pedido}' recusado: {getattr(llm, 'aviso', '')}",
                    "troque OLLAMA_MODEL por um modelo que a conta possa usar")
    if not any(_mesmo_modelo(pedido, n) for n in nomes):
        # Os modelos da nuvem do Ollama não aparecem em /api/tags até ao 1.º uso.
        return Item("", ERRO, f"'{pedido}' não está baixado ({len(nomes)} modelos no Ollama)",
                    f"ollama pull {pedido}")
    try:
        carregados = [m.get("name", "") for m in (ctx.obter_json(base + "/api/ps", 4.0)
                                                 or {}).get("models", [])]
    except Exception:
        carregados = []
    if any(_mesmo_modelo(pedido, n) for n in carregados):
        return Item("", OK, f"{pedido} a responder e carregado na memória")
    return Item("", AVISO, f"{pedido} baixado, mas não está carregado",
                "a primeira resposta vai demorar (carregar leva até um minuto); "
                "faça uma pergunta qualquer para o aquecer")


def _tts(ctx: Contexto) -> Item:
    pulado = _servidor(ctx)
    if pulado:
        return pulado
    c = _componente(ctx, "tts")
    if getattr(ctx.loop, "tts", None) is None or (c and c.get("ok") is False):
        from core.doutor import _voz_tts

        disco = _voz_tts(ctx.cfg)            # o doutor diz o que falta no disco
        return Item("", ERRO, f"a voz não carregou. {disco.detalhe}".strip(),
                    disco.acao or "veja o registo do arranque")
    saida = _componente(ctx, "saida_audio")
    if saida and saida.get("ok") is False:
        return Item("", ERRO, f"voz pronta, mas sem altifalante ({saida.get('detalhe', '')})",
                    "escolha a saída de áudio no painel")
    motor = getattr(ctx.cfg.audio, "tts_engine", "piper")
    voz = getattr(ctx.cfg.audio, "tts_voice", "")
    return Item("", OK, f"{motor} · {voz}" if motor == "piper" else motor)


def _ponte(ctx: Contexto) -> Item:
    if ctx.sem_audio:
        if ctx.pc_ligado is None:
            return Item("", PULADO, "esta é a VPS")
        if ctx.pc_ligado:
            return Item("", OK, "o PC está ligado a esta VPS pela ponte")
        return Item("", AVISO, "o PC não está ligado à VPS",
                    "o JARVIS do PC está desligado, ou sem rede; pedidos do PC "
                    "(arquivos, ecrã) falham até ele voltar")
    ponte = ctx.ponte_pc
    if ponte is None:
        return Item("", PULADO, "a ponte não arrancou neste servidor")
    if getattr(ponte, "ligada", False):
        return Item("", OK, "ligada à VPS")
    from interfaces.ponte import caminho

    # Só a EXISTÊNCIA do ficheiro de pareamento: o conteúdo é segredo.
    if ctx.pasta is not None and not caminho(ctx.pasta).exists():
        return Item("", PULADO, "não pareada com a VPS",
                    "python jarvis.py ponte parear (se quiser a Siri a chegar ao PC)")
    return Item("", ERRO, "pareada, mas desligada da VPS",
                "a VPS está em baixo ou sem rede; a ponte volta a tentar sozinha")


def _pilula(ctx: Contexto) -> Item:
    pulado = _servidor(ctx)
    if pulado:
        return pulado
    if not getattr(getattr(ctx.cfg, "pilula", None), "habilitada", False):
        return Item("", PULADO, "desligada nas definições")
    if ctx.plataforma != "win32":
        return Item("", PULADO, "só existe no Windows")
    proc = ctx.pilula
    if proc is None:
        return Item("", ERRO, "a pílula não está a correr",
                    "veja data/pilula.log; reiniciar o JARVIS volta a lançá-la")
    codigo = proc.poll()
    if codigo is None:
        return Item("", OK, f"a correr (processo {getattr(proc, 'pid', '?')})")
    if codigo == 0:
        return Item("", AVISO, "fechada pelo menu dela",
                    "guarde as definições da pílula para a abrir de novo")
    return Item("", ERRO, f"a pílula caiu (código {codigo})", "veja data/pilula.log")


def _teclas(ctx: Contexto) -> Item:
    pulado = _servidor(ctx)
    if pulado:
        return pulado
    a = getattr(ctx.cfg, "atalhos", None)
    if a is None or not a.habilitados:
        return Item("", PULADO, "desligadas nas definições")
    if getattr(ctx.loop, "atalhos", None) is None:
        if ctx.plataforma != "win32":
            return Item("", PULADO, "só existem no Windows")
        return Item("", ERRO, "ligadas no config, mas não ativas",
                    "veja o registo (\"teclas de falar\"): a tecla pode não existir")
    rot = lambda t: (t or "—").replace("_", " ")          # noqa: E731
    return Item("", OK, f"comando: {rot(a.comando)} · ditado: {rot(a.ditado)} "
                        f"· estilo {a.nivel}")


def _palavra(ctx: Contexto) -> Item:
    """A palavra é fixa ("Jarvis"); o que se ajusta é a dica do Whisper."""
    pulado = _servidor(ctx)
    if pulado:
        return pulado
    dica = getattr(ctx.cfg.audio, "stt_dica", "") or ""
    if "jarvis" not in dica.lower():
        return Item("", AVISO, "\"Jarvis\" não está na dica do reconhecimento",
                    "sem ela o Whisper ouve \"a visita\" em vez de \"Jarvis\"; "
                    "ponha \"Jarvis\" na dica, nas definições")
    return Item("", OK, "\"Jarvis\" — o Whisper conhece o nome")


def _catalogo(ctx: Contexto) -> Item:
    if ctx.sem_audio:
        return Item("", PULADO, "o catálogo de apps é do PC")
    cat = getattr(ctx.assistente, "catalogo", None)
    if cat is None:
        return Item("", ERRO, "catálogo indisponível", "veja data/catalogo.db")
    n = cat.total(so_ativos=True)
    spotify = cat.resolver("spotify")
    if n == 0:
        return Item("", ERRO, "catálogo vazio",
                    "ligue ferramentas.catalogo.descobrir_no_boot e reinicie")
    if spotify is None:
        return Item("", AVISO, f"{n} apps · Spotify não encontrado",
                    "instale o Spotify (da Loja ou do site) para \"põe música\"")
    return Item("", OK, f"{n} apps · Spotify encontrado")


def _claude(ctx: Contexto) -> Item:
    if ctx.sem_audio:
        return Item("", PULADO, "o agente de código corre no PC")
    ag = getattr(ctx.cfg, "agente_codigo", None)
    if ag is not None and not ag.habilitado:
        return Item("", PULADO, "agente de código desligado no config")
    procurar = ctx.encontrar_claude
    if procurar is None:
        from core.agente_codigo import encontrar_claude as procurar
    exe = procurar(getattr(ag, "executavel", "") or "")
    if not exe:
        return Item("", AVISO, "Claude Code não instalado",
                    "instale-o (irm https://claude.ai/install.ps1 | iex) para "
                    "\"Jarvis, preciso de uma landing page\"")
    try:
        codigo, saida, erro = ctx.correr([exe, "auth", "status"], 15.0)
    except subprocess.TimeoutExpired:
        return Item("", AVISO, "o `claude auth status` não respondeu em 15 s")
    texto = (saida or "") + (erro or "")
    logado: Optional[bool] = None
    try:
        dados = json.loads(saida)
        if isinstance(dados, dict) and "loggedIn" in dados:
            logado = bool(dados["loggedIn"])
    except ValueError:
        baixo = texto.lower()
        if "not logged" in baixo or "não autenticado" in baixo:
            logado = False
        elif "logged in" in baixo:
            logado = True
    if logado is None:
        logado = codigo == 0
    if not logado:
        return Item("", AVISO, "instalado, mas sem sessão iniciada",
                    "abra um terminal, corra `claude` e faça /login")
    return Item("", OK, f"instalado e autenticado ({Path(exe).name})")


SCRIPT_OCR = (
    "[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]"
    " | Out-Null; ([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages"
    " | ForEach-Object { $_.LanguageTag }) -join ','")


def _ocr(ctx: Contexto) -> Item:
    pulado = _servidor(ctx)
    if pulado:
        return pulado
    if ctx.plataforma != "win32":
        return Item("", PULADO, "o OCR nativo só existe no Windows")
    try:
        codigo, saida, erro = ctx.correr(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", SCRIPT_OCR], 15.0)
    except subprocess.TimeoutExpired:
        return Item("", AVISO, "o PowerShell do OCR não respondeu em 15 s")
    idiomas = [i for i in (saida or "").strip().split(",") if i]
    if codigo != 0:
        return Item("", ERRO, f"o OCR do Windows falhou ({(erro or '').strip()[:80]})",
                    "o \"lê o ecrã\" não vai funcionar")
    if not idiomas:
        return Item("", ERRO, "nenhum idioma de OCR instalado",
                    "Definições do Windows > Hora e idioma > Idioma: adicione o "
                    "português com \"reconhecimento ótico de carateres\"")
    tem_pt = any(i.lower().startswith("pt") for i in idiomas)
    if not tem_pt:
        return Item("", AVISO, "OCR sem português (" + ", ".join(idiomas) + ")",
                    "adicione o pacote de idioma português para ler o ecrã com acentos")
    return Item("", OK, "OCR disponível: " + ", ".join(idiomas))


def _uia(ctx: Contexto) -> Item:
    pulado = _servidor(ctx)
    if pulado:
        return pulado
    ok, motivo = ctx.uia()
    if ok:
        return Item("", OK, "disponível (\"clica em…\", \"escreve aqui\")")
    return Item("", ERRO, motivo or "indisponível", "pip install comtypes")


def _definicoes(ctx: Contexto) -> Item:
    aplicadas = list(getattr(ctx.cfg, "definicoes_aplicadas", []) or [])
    ignoradas = [a for a in aplicadas if a.startswith("ignorado")]
    validas = [a for a in aplicadas if not a.startswith("ignorado")]
    if ignoradas:
        return Item("", AVISO, "; ".join(ignoradas)[:200],
                    "abra as definições e grave de novo (ou apague data/definicoes.yaml)")
    if not validas:
        return Item("", OK, "nenhuma: vale o config.yaml")
    return Item("", OK, f"{len(validas)} por cima do config.yaml: " + ", ".join(validas)[:200])


VERIFICACOES: List[Tuple[str, Callable[[Contexto], Item]]] = [
    ("Microfone", _microfone),
    ("Reconhecimento (Whisper)", _whisper),
    ("IA local (Ollama)", _ollama),
    ("Voz (TTS)", _tts),
    ("Palavra de ativação", _palavra),
    ("Teclas de falar", _teclas),
    ("Pílula", _pilula),
    ("Ponte com a VPS", _ponte),
    ("Catálogo de apps", _catalogo),
    ("Claude Code", _claude),
    ("OCR do Windows", _ocr),
    ("Automação de interface (UIA)", _uia),
    ("Definições do painel", _definicoes),
]


def verificar(ctx: Contexto, prazo_s: float = PRAZO_TOTAL_S) -> Relatorio:
    """Todas as verificações em paralelo; a ordem do relatório é a da lista."""
    rel = Relatorio()
    # Sem `with`: a saída do `with` espera por TODAS as threads, e um item
    # preso seguraria a resposta. Assim as que passam do prazo são largadas.
    ex = ThreadPoolExecutor(max_workers=len(VERIFICACOES),
                            thread_name_prefix="verificacao")
    futuros = [(nome, ex.submit(_medir, nome, lambda fn=fn: fn(ctx)))
               for nome, fn in VERIFICACOES]
    fim = time.monotonic() + prazo_s
    for nome, fut in futuros:
        try:
            rel.itens.append(fut.result(timeout=max(0.1, fim - time.monotonic())))
        except Exception:
            rel.itens.append(Item(nome, ERRO, f"não acabou em {prazo_s:.0f} s"))
    ex.shutdown(wait=False, cancel_futures=True)
    return rel
