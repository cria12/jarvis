# -*- coding: utf-8 -*-
"""Pesquisa profunda: várias buscas, uma síntese, citações numeradas.

Portado do `deep_research` do OpenJarvis. O RAG normal deste projeto dá UM
salto: uma busca, uma resposta, em ~1,5 s — o orçamento da voz. Isto aqui é
o oposto de propósito: é um MODO EXPLÍCITO ("pesquisa profunda sobre X"),
demora dezenas de segundos, e em troca cruza fontes.

    1. DECOMPOR   o LLM quebra o tema em 2 a 4 sub-perguntas
    2. BUSCAR     cada uma vai aos documentos indexados E à web
    3. SINTETIZAR o LLM responde com [1], [2]... apontando para as fontes

O QUE NÃO É AUTOMÁTICO: o disparo. O OpenJarvis pode usar o agente de
pesquisa como padrão; aqui isso quebraria a promessa de latência para toda
pergunta comum. Você pede, ele avisa quanto vai demorar, e aí faz.

CITAÇÕES SÃO DADOS, NÃO PROSA. Os números [n] apontam para uma lista que a
interface mostra; na FALA eles somem (o `limpar_para_fala` não os remove —
aqui removemos antes), porque ouvir "abre colchete um fecha colchete" não é
citar nada.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import List, Optional

MAX_SUBPERGUNTAS = 4
MAX_FONTES = 8

PROMPT_DECOMPOR = """Você é um pesquisador. O usuário quer uma pesquisa aprofundada sobre um tema.
Quebre o tema em {n} sub-perguntas curtas e específicas, cada uma cobrindo um ângulo diferente (o que é, como funciona, prós e contras, comparação, uso prático).
Responda SOMENTE com um JSON: {{"perguntas": ["...", "..."]}}. Em português."""

PROMPT_SINTETIZAR = """Você é o JARVIS. Responda ao tema abaixo usando APENAS as fontes numeradas.

REGRAS:
- Escreva em português, em até seis frases, como quem FALA — sem listas, sem markdown.
- Cite a fonte de cada afirmação com o número entre colchetes, assim: [1], [3].
- Se as fontes se contradisserem, diga isso e cite as duas.
- Se algo não estiver em nenhuma fonte, não afirme. Diga o que faltou.
- Nunca invente números, nomes ou datas que não estejam nas fontes."""

CITACAO = re.compile(r"\s*\[(\d+)\]")


@dataclass
class Fonte:
    n: int
    origem: str          # "documento" | "web"
    titulo: str
    trecho: str
    referencia: str      # caminho do arquivo ou URL
    subpergunta: str

    def para_json(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Pesquisa:
    tema: str
    subperguntas: List[str] = field(default_factory=list)
    fontes: List[Fonte] = field(default_factory=list)
    resposta: str = ""
    etapas_ms: dict = field(default_factory=dict)

    @property
    def resposta_falada(self) -> str:
        """Sem os [n]: ouvir "abre colchete um" não é citar nada."""
        return re.sub(r"\s{2,}", " ", CITACAO.sub("", self.resposta)).strip()

    def citadas(self) -> List[Fonte]:
        usadas = {int(n) for n in CITACAO.findall(self.resposta)}
        return [f for f in self.fontes if f.n in usadas]

    def para_json(self) -> dict:
        return {"tema": self.tema, "subperguntas": self.subperguntas,
                "fontes": [f.para_json() for f in self.fontes],
                "citadas": [f.n for f in self.citadas()],
                "resposta": self.resposta, "resposta_falada": self.resposta_falada,
                "etapas_ms": self.etapas_ms}


def decompor(llm, tema: str, n: int = 3) -> List[str]:
    """Sub-perguntas via LLM. Se ele não devolver JSON, o tema vira a única."""
    msgs = [{"role": "system", "content": PROMPT_DECOMPOR.format(n=n)},
            {"role": "user", "content": tema}]
    texto = "".join(llm.stream(msgs)).strip()
    m = re.search(r"\{.*\}", texto, re.DOTALL)
    try:
        dados = json.loads(m.group(0)) if m else {}
        perguntas = [str(p).strip() for p in dados.get("perguntas", []) if str(p).strip()]
    except Exception:
        perguntas = []
    perguntas = perguntas[:MAX_SUBPERGUNTAS]
    return perguntas or [tema]


def coletar(retriever, ferramentas, subperguntas: List[str],
            por_pergunta_docs: int = 2, por_pergunta_web: int = 2) -> List[Fonte]:
    """Documentos primeiro (são do usuário), web depois. Sem duplicatas."""
    fontes: List[Fonte] = []
    vistos: set = set()

    def _add(origem, titulo, trecho, ref, sub):
        chave = (ref or titulo or trecho[:60]).lower()
        if chave in vistos or len(fontes) >= MAX_FONTES:
            return
        vistos.add(chave)
        fontes.append(Fonte(n=len(fontes) + 1, origem=origem, titulo=titulo[:120],
                            trecho=trecho[:600], referencia=ref, subpergunta=sub))

    for sub in subperguntas:
        if retriever is not None:
            try:
                r = retriever.retrieve(sub)
                for c in (r.chunks if r.confident else [])[:por_pergunta_docs]:
                    _add("documento", c.file_name, c.text, c.source_path, sub)
            except Exception:
                pass
        if ferramentas is not None:
            try:
                from adapters.tools import buscar_web

                w = buscar_web(sub, n=por_pergunta_web,
                               regiao=ferramentas.cfg.web.regiao,
                               timeout=ferramentas.cfg.web.timeout_s)
                for item in (w.itens if w.ok else []):
                    _add("web", item.titulo, item.trecho, item.url, sub)
            except Exception:
                pass
    return fontes


def sintetizar(llm, tema: str, fontes: List[Fonte], stop_flag=None):
    """Gera a resposta em streaming (para o painel); a fala vem depois, limpa."""
    blocos = "\n\n".join(
        f"[{f.origem if f.origem == 'web' else 'documento'} {f.n}] {f.titulo}\n{f.trecho}"
        for f in fontes)
    msgs = [{"role": "system", "content": PROMPT_SINTETIZAR},
            {"role": "user", "content": f"FONTES:\n{blocos}\n\nTEMA: {tema}"}]
    return llm.stream(msgs, stop_flag=stop_flag)


def pesquisar(llm, retriever, ferramentas, tema: str, stop_flag=None) -> Pesquisa:
    p = Pesquisa(tema=tema)
    t0 = time.perf_counter()
    p.subperguntas = decompor(llm, tema)
    p.etapas_ms["decompor"] = round((time.perf_counter() - t0) * 1000)

    t1 = time.perf_counter()
    p.fontes = coletar(retriever, ferramentas, p.subperguntas)
    p.etapas_ms["coletar"] = round((time.perf_counter() - t1) * 1000)

    t2 = time.perf_counter()
    if p.fontes:
        p.resposta = "".join(sintetizar(llm, tema, p.fontes, stop_flag)).strip()
    else:
        p.resposta = "Não encontrei fontes suficientes sobre isso, nem nos seus documentos nem na web."
    p.etapas_ms["sintetizar"] = round((time.perf_counter() - t2) * 1000)
    p.etapas_ms["total"] = round((time.perf_counter() - t0) * 1000)
    return p
