"""Teste unificado do JARVIS no Linux: ambiente, microfone, voz, RAG e tarefas.

    .venv/bin/python scripts/testar_linux.py            # tudo
    .venv/bin/python scripts/testar_linux.py --mudo     # não toca som
    .venv/bin/python scripts/testar_linux.py --sem-mic  # salta a gravação

Funciona com o JARVIS ligado ou desligado:
  * ligado   -> RAG e tarefas vão pelo /api/falar do servidor (o caminho real
               do atalho/celular) e o Whisper do teste corre na CPU, para não
               disputar a VRAM com o assistente;
  * desligado -> carrega o Assistant aqui mesmo e usa a GPU como o voz faria.

Não envia mensagens, não abre apps e não mexe no índice de documentos.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

import jarvis  # noqa: E402,F401  (OMP passivo + silenciador do ALSA)
from core.config import load_config  # noqa: E402

URL = "http://127.0.0.1:8765"
resultados: list = []


def item(nome: str, ok: bool, detalhe: str) -> None:
    resultados.append(ok)
    print(f" {'✔' if ok else '✘'} {nome:<22} {detalhe}")


def http(caminho: str, corpo: dict | None = None, timeout: float = 60):
    dados = json.dumps(corpo).encode() if corpo is not None else None
    req = urllib.request.Request(URL + caminho, data=dados,
                                 method="POST" if dados else "GET",
                                 headers={"content-type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def servidor_no_ar() -> bool:
    """O painel responde? (mesmo com algum componente em falha, que o
    testar_ambiente/saude mostra à parte)."""
    try:
        return bool(http("/api/saude", timeout=3).get("componentes"))
    except Exception:
        return False


def testar_saude() -> None:
    print("\n== Componentes do JARVIS em execução")
    try:
        comp = http("/api/saude", timeout=5).get("componentes", {})
    except Exception as exc:
        item("painel", False, str(exc))
        return
    for nome, c in comp.items():
        item(nome, bool(c.get("ok")), str(c.get("detalhe", ""))[:90])


def testar_ambiente(cfg) -> None:
    print("\n== Ambiente")
    item("Python do venv", ".venv" in sys.executable, sys.executable)
    item(".env", (RAIZ / ".env").exists(), str(RAIZ / ".env"))
    for nome in ("documents", "vectordb", "models"):
        p = getattr(cfg.paths, nome)
        item(f"pasta {nome}", Path(p).exists(), str(p))
    try:
        tags = json.loads(urllib.request.urlopen(
            cfg.llm.host.rstrip("/") + "/api/tags", timeout=5).read())
        nomes = [m["name"] for m in tags.get("models", [])]
        item("Ollama", cfg.llm.model in nomes,
             f"{cfg.llm.host} · {cfg.llm.model} {'presente' if cfg.llm.model in nomes else 'EM FALTA'}")
    except Exception as exc:
        item("Ollama", False, f"{cfg.llm.host} inacessível ({exc})")


def testar_microfone(cfg) -> None:
    import numpy as np

    from adapters.audio import MicrophoneStream

    print("\n== Microfone (fale durante 3 s)")
    try:
        mic = MicrophoneStream(cfg.audio)
    except Exception as exc:
        item("abrir microfone", False, str(exc))
        return
    preferido = mic.device_origem.startswith("nome")
    item("abrir microfone", True,
         f"{mic.device_nome} ({mic.device_origem})")
    if not preferido:
        item("microfone do config", False,
             f"'{cfg.audio.input_device}' não abriu — tentativas: "
             + "; ".join(mic.tentativas))
    mic.resume()
    quadros = []
    fim = time.time() + 3.0
    while time.time() < fim:
        q = mic.read(timeout=0.5)
        if q:
            quadros.append(q)
    mic.close()
    pcm = np.frombuffer(b"".join(quadros), dtype=np.int16).astype(np.float32)
    if pcm.size == 0:
        item("captura", False, "nenhum áudio chegou")
        return
    pico = float(np.abs(pcm).max()) / 32768
    rms = float(np.sqrt(np.mean(pcm ** 2))) / 32768
    db = 20 * np.log10(max(rms, 1e-9))
    item("captura", pico > 0.01,
         f"{pcm.size / cfg.audio.sample_rate:.1f} s · pico {pico:.2f} · "
         f"RMS {db:.0f} dBFS" + ("" if pico > 0.01 else " — silêncio total?"))


def testar_voz(cfg, mudo: bool, stt_cpu: bool) -> None:
    import numpy as np

    from adapters.audio import AudioPlayer, SpeechToText, TextToSpeech

    print("\n== Voz (Piper -> alto-falante -> Whisper)")
    frase = "Olá, eu sou o Jarvis e estou a funcionar no Linux."
    t0 = time.time()
    tts = TextToSpeech(cfg.audio, cfg.paths.models)
    pcm = tts.synthesize(frase)
    item("TTS (Piper)", len(pcm) > 0,
         f"{len(pcm) / 2 / tts.sample_rate:.1f} s de áudio em {time.time() - t0:.2f} s")

    if not mudo:
        try:
            saida = cfg.audio.output_device or None
            player = AudioPlayer(tts.sample_rate, device=saida)
            player.play(pcm)
            player.aguardar_fim(timeout=15)
            player.close()
            item("saída de áudio", True, "frase tocada (ouviu no headset?)")
        except Exception as exc:
            item("saída de áudio", False, f"{type(exc).__name__}: {exc}")

    if stt_cpu:
        cfg.audio.stt_device = "cpu"
    t0 = time.time()
    stt = SpeechToText(cfg.audio, cfg.paths.models)
    carga = time.time() - t0
    amostras = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    n = int(len(amostras) * cfg.audio.sample_rate / tts.sample_rate)
    a16 = np.interp(np.linspace(0, len(amostras) - 1, n),
                    np.arange(len(amostras)), amostras).astype(np.int16)
    t0 = time.time()
    texto = stt.transcribe(a16.tobytes())
    dt = time.time() - t0
    certo = "linux" in texto.lower()
    item(f"STT ({stt.modelo}/{stt.device})", bool(texto),
         f"{dt * 1000:.0f} ms (carga {carga:.1f} s) -> {texto!r}"
         + ("" if certo else "  [transcrição diferente da frase]"))


# (nome, pergunta, palavras das quais pelo menos uma TEM de aparecer)
PERGUNTAS = [
    ("RAG (documentos)", "No roadmap do Jarvis AI, o que traz a versão 2.0?",
     ("memória", "agentes", "automaç")),
    # A hora TEM de ser a do relógio: "hora" sozinho deixava passar uma
    # resposta velha ("17 horas e 26" às 18h12).
    ("tarefa (plugin)", "que horas são?", None),
    ("tarefa (cálculo)", "quanto é 15% de 240?", ("36",)),
]


def confere(resposta: str, palavras) -> bool:
    r = (resposta or "").lower()
    if palavras is None:                 # a hora: a do relógio, com 1 min de folga
        import datetime as _dt
        import re as _re

        m = _re.search(r"(\d{1,2}) horas?(?: e (\d{1,2}|um) minutos?)?", r)
        if not m:
            return False
        h, mi = int(m.group(1)), m.group(2)
        mi = 1 if mi == "um" else int(mi or 0)
        agora = _dt.datetime.now()
        dito = agora.replace(hour=h % 24, minute=mi, second=0, microsecond=0)
        return abs((agora - dito).total_seconds()) <= 120
    return any(p in r for p in palavras)


def testar_rag_tarefas(cfg, no_ar: bool) -> None:
    from adapters.vectorstore import VectorStore

    print("\n== RAG e tarefas")
    try:
        n = VectorStore(cfg.paths.vectordb, cfg.embeddings.dim).count_rows()
        item("índice LanceDB", n > 0, f"{n} trechos em {cfg.paths.vectordb}")
    except Exception as exc:
        item("índice LanceDB", False, f"{type(exc).__name__}: {exc}")

    if no_ar:
        for nome, pergunta, palavras in PERGUNTAS:
            t0 = time.time()
            try:
                r = http("/api/falar", {"texto": pergunta, "falar": False,
                                        "limite_s": 45})
                txt = str(r.get("texto", ""))
                ok = bool(r.get("ok")) and confere(txt, palavras)
            except Exception as exc:
                ok, txt = False, f"{type(exc).__name__}: {exc}"
            item(nome, ok, f"{time.time() - t0:.1f} s -> {str(txt)[:140]!r}")
        return

    from core.assistant import Assistant

    a = Assistant(cfg, session_id="testar-linux")
    a.warmup()
    for nome, pergunta, palavras in PERGUNTAS:
        t0 = time.time()
        resposta = ""
        try:
            for ev in a.ask(pergunta):
                if getattr(ev, "kind", "") == "done":
                    resposta = str(getattr(ev, "text", ""))
        except Exception as exc:
            resposta = f"ERRO {type(exc).__name__}: {exc}"
        item(nome, confere(resposta, palavras),
             f"{time.time() - t0:.1f} s -> {resposta[:140]!r}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mudo", action="store_true", help="não toca a frase de teste")
    ap.add_argument("--sem-mic", action="store_true", help="salta a gravação")
    args = ap.parse_args()

    cfg = load_config(None)
    no_ar = servidor_no_ar()
    print(f"JARVIS {'LIGADO' if no_ar else 'desligado'} em {URL}")
    testar_ambiente(cfg)
    if no_ar:
        testar_saude()
    if not args.sem_mic:
        testar_microfone(cfg)
    testar_voz(cfg, args.mudo, stt_cpu=no_ar)
    testar_rag_tarefas(cfg, no_ar)

    falhas = resultados.count(False)
    print(f"\n{len(resultados) - falhas} ok · {falhas} com problema")
    return 1 if falhas else 0


if __name__ == "__main__":
    import os

    codigo = main()
    sys.stdout.flush()
    # os._exit e não sys.exit: uma tentativa de abrir um microfone que travou
    # (TimeoutError no _com_limite) deixa uma thread presa no PortAudio, e o
    # interpretador ficava à espera dela para sempre.
    os._exit(codigo)
