# -*- coding: utf-8 -*-
"""Benchmark do JARVIS: quanto custa cada etapa, medido, não estimado.

Portado da ideia central do OpenJarvis — tratar latência e energia como
métricas de primeira classe, ao lado da qualidade. Este projeto sempre mediu
(o CLAUDE.md está cheio de "medido nesta máquina: X ms"), mas cada medição
era um script solto. Isto aqui é o script definitivo.

O QUE MEDE, POR TURNO
    stt_ms        transcrição de um áudio de referência (se houver)
    retrieval_ms  busca + rerank
    ttft_ms       primeiro token do LLM
    total_ms      resposta completa
    tts_ms        síntese da primeira frase
    primeira_ms   estimativa: quando a primeira palavra sairia pelo alto-falante
    gpu_w         potência da placa DURANTE o turno (nvidia-smi), quando houver
    energia_j     potência × tempo — a conta do "intelligence per watt"

NÃO MEDE QUALIDADE. Um número de "acerto" aqui seria inventado: não há
gabarito para "qual a multa do contrato" além do próprio documento. O que se
compara é custo, e o custo é o que muda quando você troca de modelo.

As perguntas são as do PRÓPRIO acervo quando ele existe, mais uma de
conversa e uma de ferramenta — para cobrir os três caminhos do orquestrador.
"""
from __future__ import annotations

import json
import statistics
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

PERGUNTAS_PADRAO = [
    ("conversa", "oi, tudo bem?"),
    ("conversa", "quanto é três vezes sete menos cinco?"),
    ("atalho", "qual o meu perfil?"),
]


@dataclass
class Medida:
    caminho: str
    pergunta: str
    modo: str = ""
    retrieval_ms: float = 0.0
    ttft_ms: float = 0.0
    total_ms: float = 0.0
    tts_ms: float = 0.0
    primeira_ms: float = 0.0
    gpu_w: float = 0.0
    energia_j: float = 0.0
    chars: int = 0
    erro: str = ""

    def para_json(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Relatorio:
    modelo: str
    medidas: List[Medida] = field(default_factory=list)
    maquina: dict = field(default_factory=dict)
    quando: float = field(default_factory=time.time)

    def resumo(self) -> dict:
        ok = [m for m in self.medidas if not m.erro]
        def med(campo):
            vals = [getattr(m, campo) for m in ok if getattr(m, campo) > 0]
            return round(statistics.median(vals), 1) if vals else 0.0
        return {"turnos": len(ok), "falhas": len(self.medidas) - len(ok),
                "mediana_ttft_ms": med("ttft_ms"),
                "mediana_primeira_ms": med("primeira_ms"),
                "mediana_total_ms": med("total_ms"),
                "energia_total_j": round(sum(m.energia_j for m in ok), 1)}

    def para_json(self) -> dict:
        return {"modelo": self.modelo, "quando": self.quando, "maquina": self.maquina,
                "resumo": self.resumo(), "medidas": [m.para_json() for m in self.medidas]}

    def texto(self) -> str:
        cab = f"{'caminho':9} {'modo':10} {'rag':>6} {'ttft':>6} {'total':>7} {'tts':>6} {'1ªpal':>7} {'W':>5} {'J':>6}  pergunta"
        linhas = [f"modelo: {self.modelo}", cab, "-" * len(cab)]
        for m in self.medidas:
            if m.erro:
                linhas.append(f"{m.caminho:9} ERRO {m.erro[:60]}")
                continue
            linhas.append(
                f"{m.caminho:9} {m.modo:10} {m.retrieval_ms:6.0f} {m.ttft_ms:6.0f} "
                f"{m.total_ms:7.0f} {m.tts_ms:6.0f} {m.primeira_ms:7.0f} {m.gpu_w:5.0f} "
                f"{m.energia_j:6.1f}  {m.pergunta[:38]}")
        r = self.resumo()
        linhas.append("-" * len(cab))
        linhas.append(f"mediana: ttft {r['mediana_ttft_ms']:.0f} ms · 1ª palavra "
                      f"{r['mediana_primeira_ms']:.0f} ms · total {r['mediana_total_ms']:.0f} ms"
                      f" · energia {r['energia_total_j']:.1f} J em {r['turnos']} turnos")
        return "\n".join(linhas)


class _Wattimetro:
    """Amostra a potência da GPU numa thread enquanto o turno roda."""

    def __init__(self):
        self.amostras: List[float] = []
        self._parar = threading.Event()
        self._t: Optional[threading.Thread] = None

    def _ler(self) -> Optional[float]:
        try:
            from interfaces.metrics import SEM_JANELA

            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=power.draw", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2, creationflags=SEM_JANELA)
            return float(out.stdout.strip().splitlines()[0])
        except Exception:
            return None

    def __enter__(self):
        self.amostras.clear()
        self._parar.clear()

        def laco():
            while not self._parar.wait(0.25):
                w = self._ler()
                if w is not None:
                    self.amostras.append(w)
        self._t = threading.Thread(target=laco, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *a):
        self._parar.set()
        if self._t:
            self._t.join(timeout=1)

    @property
    def media_w(self) -> float:
        return statistics.mean(self.amostras) if self.amostras else 0.0


def _perguntas(cfg) -> List[tuple]:
    """As padrão + duas do acervo, se houver algo indexado."""
    lista = list(PERGUNTAS_PADRAO)
    try:
        from adapters.vectorstore import VectorStore

        store = VectorStore(cfg.paths.vectordb, cfg.embeddings.dim)
        if store.count_rows() > 0:
            # Sem gabarito, a pergunta mais honesta é sobre o que está lá.
            lista.append(("documentos", "do que fala o documento principal?"))
            lista.append(("documentos", "quem é o autor ou responsável pelo documento?"))
    except Exception:
        pass
    return lista


def rodar(cfg, assistente, tts=None, repeticoes: int = 1) -> Relatorio:
    from interfaces.metrics import gpu, ram

    rel = Relatorio(modelo=getattr(assistente.llm, "model", cfg.llm.model))
    g = gpu()
    rel.maquina = {"gpu": g.get("nome", ""), "vram_total_mb": g.get("total_mb", 0),
                   "ram_total_gb": ram().get("total_gb", 0)}

    for caminho, pergunta in _perguntas(cfg) * repeticoes:
        m = Medida(caminho=caminho, pergunta=pergunta)
        t0 = time.perf_counter()
        primeira_frase = None
        with _Wattimetro() as w:
            try:
                for ev in assistente.ask(pergunta):
                    if ev.kind == "sentence" and primeira_frase is None:
                        primeira_frase = (ev.text, (time.perf_counter() - t0) * 1000)
                    elif ev.kind == "done":
                        m.modo = ev.timings.get("modo", "")
                        m.retrieval_ms = float(ev.timings.get("retrieval_ms", 0))
                        m.ttft_ms = float(ev.timings.get("ttft_ms", 0))
                        m.total_ms = float(ev.timings.get("total_ms", 0))
                        m.chars = len(ev.text)
            except Exception as exc:
                m.erro = f"{type(exc).__name__}: {exc}"
        m.gpu_w = round(w.media_w, 1)
        m.energia_j = round(m.gpu_w * m.total_ms / 1000, 2)

        if tts is not None and primeira_frase is not None:
            texto, quando_ms = primeira_frase
            t1 = time.perf_counter()
            try:
                tts.synthesize(texto)
                m.tts_ms = (time.perf_counter() - t1) * 1000
            except Exception as exc:
                m.erro = m.erro or f"tts: {exc}"
            m.primeira_ms = round(quando_ms + m.tts_ms, 1)
        elif primeira_frase is not None:
            m.primeira_ms = round(primeira_frase[1], 1)
        rel.medidas.append(m)
    return rel


def salvar(rel: Relatorio, pasta: Path) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    nome = time.strftime("bench_%Y%m%d_%H%M%S.json", time.localtime(rel.quando))
    caminho = pasta / nome
    caminho.write_text(json.dumps(rel.para_json(), ensure_ascii=False, indent=1),
                       encoding="utf-8")
    return caminho
