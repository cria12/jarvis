# -*- coding: utf-8 -*-
"""Skills: conhecimento de COMO fazer, em Markdown, no padrão agentskills.io.

Portado do OpenJarvis. A diferença para os plugins é a mesma que ele faz:

    plugin   uma FERRAMENTA — código que executa algo (plugins/*.py)
    skill    uma INSTRUÇÃO — texto que ensina o modelo a fazer algo bem
             (skills/<nome>/SKILL.md)

Uma skill não roda nada. Quando a pergunta casa com ela, o conteúdo do
SKILL.md entra no prompt do sistema, e o modelo segue aquelas instruções com
as ferramentas que já tem. É o mecanismo mais barato que existe para melhorar
uma resposta: zero código, zero risco de execução.

FORMATO (agentskills.io, o mesmo do OpenJarvis, do Hermes e do OpenClaw):

    ---
    name: revisar-contrato
    description: Como analisar cláusulas de um contrato de locação
    metadata:
      jarvis:
        gatilhos: [contrato, locação, aluguel, cláusula]
    ---
    Ao analisar um contrato, faça nesta ordem:
    1. ...

Só `name` e `description` são obrigatórios. Os `gatilhos` são nossos: sem
eles, a skill é casada pelas palavras do `description`.

SELEÇÃO SEM LLM
O OpenJarvis põe um catálogo de skills no prompt e deixa o agente invocar. Aqui
a seleção é por palavra, antes do LLM — pelo mesmo motivo de tudo neste
projeto: uma inferência extra custa ~1 s no orçamento de voz. Uma skill
casada é injetada; nenhuma casada, o prompt fica como está.

O QUE NÃO ENTRA: `skill.toml` com pipelines de ferramentas. Isso os plugins já
fazem em Python, com o portão de segurança na frente. Duas formas de executar
código seriam duas superfícies para vigiar.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

ARQUIVO = "SKILL.md"
MAX_CHARS_INJETADOS = 2500      # ~600 tokens: cabe no orçamento sem afogar o prompt


def _sem_acento(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", (t or "").lower())
                   if unicodedata.category(c) != "Mn")


@dataclass
class Skill:
    nome: str
    descricao: str
    corpo: str
    gatilhos: List[str] = field(default_factory=list)
    licenca: str = ""
    arquivo: str = ""
    usos: int = 0

    def casa(self, pergunta: str) -> int:
        """Quantos gatilhos aparecem na pergunta. 0 = não se aplica."""
        p = f" {_sem_acento(pergunta)} "
        return sum(1 for g in self.gatilhos if f" {g} " in p or
                   (len(g) >= 5 and g in p))

    def bloco_para_prompt(self) -> str:
        corpo = self.corpo.strip()
        if len(corpo) > MAX_CHARS_INJETADOS:
            corpo = corpo[:MAX_CHARS_INJETADOS].rstrip() + " (...)"
        return f"INSTRUÇÕES DA SKILL «{self.nome}» ({self.descricao}):\n{corpo}"

    def para_json(self) -> dict:
        return {"nome": self.nome, "descricao": self.descricao,
                "gatilhos": self.gatilhos, "licenca": self.licenca,
                "arquivo": self.arquivo, "usos": self.usos,
                "tamanho": len(self.corpo)}


FRONTMATTER = re.compile(r"^\s*---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)


def _ler_frontmatter(texto: str) -> tuple:
    """Devolve (metadados, corpo). Usa o yaml do projeto; falha vira erro claro."""
    m = FRONTMATTER.match(texto)
    if not m:
        raise ValueError("sem frontmatter YAML (bloco entre --- no topo)")
    import yaml

    meta = yaml.safe_load(m.group(1)) or {}
    if not isinstance(meta, dict):
        raise ValueError("frontmatter não é um mapa chave: valor")
    return meta, m.group(2)


def _gatilhos_de(meta: dict) -> List[str]:
    """Gatilhos explícitos, ou as palavras úteis da descrição."""
    nossos = ((meta.get("metadata") or {}).get("jarvis") or {}).get("gatilhos")
    if isinstance(nossos, list) and nossos:
        return [_sem_acento(str(g)).strip() for g in nossos if str(g).strip()]
    palavras = re.findall(r"[a-zà-ú0-9]{4,}", _sem_acento(meta.get("description", "")))
    # Sem estas, "como analisar um contrato" casaria com qualquer pergunta
    # que tivesse "como" ou "para".
    ruido = {"como", "para", "sobre", "quando", "onde", "qual", "quais",
             "fazer", "usar", "cada", "mais", "menos", "este", "esta", "isso"}
    return sorted({p for p in palavras if p not in ruido})


class GerenciadorSkills:
    def __init__(self, pasta: Optional[Path] = None):
        self.pasta = Path(pasta) if pasta else None
        self.skills: Dict[str, Skill] = {}
        self.problemas: List[dict] = []
        self.carregar()

    def carregar(self) -> int:
        self.skills.clear()
        self.problemas.clear()
        if self.pasta is None or not self.pasta.is_dir():
            return 0
        # skills/<nome>/SKILL.md (o padrão) e também skills/<nome>.md, que é
        # mais prático para quem escreve uma só.
        candidatos = sorted(list(self.pasta.glob(f"*/{ARQUIVO}"))
                            + [p for p in self.pasta.glob("*.md")
                               if not p.name.startswith("_")])
        for arquivo in candidatos:
            try:
                self._carregar_um(arquivo)
            except Exception as exc:
                self.problemas.append({"arquivo": str(arquivo.relative_to(self.pasta)),
                                       "motivo": f"{type(exc).__name__}: {exc}"})
        return len(self.skills)

    def _carregar_um(self, arquivo: Path) -> None:
        meta, corpo = _ler_frontmatter(arquivo.read_text(encoding="utf-8"))
        nome = str(meta.get("name", "")).strip()
        descricao = str(meta.get("description", "")).strip()
        if not nome or not descricao:
            raise ValueError("`name` e `description` são obrigatórios no frontmatter")
        if not corpo.strip():
            raise ValueError("SKILL.md sem instruções depois do frontmatter")
        if nome in self.skills:
            raise ValueError(f"nome '{nome}' repetido")
        self.skills[nome] = Skill(
            nome=nome, descricao=descricao, corpo=corpo,
            gatilhos=_gatilhos_de(meta), licenca=str(meta.get("license", "")),
            arquivo=str(arquivo.relative_to(self.pasta)))

    # ------------------------------------------------------------ uso
    def relevantes(self, pergunta: str, limite: int = 2) -> List[Skill]:
        """As skills que casam, mais gatilhos primeiro. No máximo `limite`."""
        pontuadas = [(s.casa(pergunta), s) for s in self.skills.values()]
        pontuadas = [(n, s) for n, s in pontuadas if n > 0]
        pontuadas.sort(key=lambda par: (-par[0], par[1].nome))
        escolhidas = [s for _, s in pontuadas[:limite]]
        for s in escolhidas:
            s.usos += 1
        return escolhidas

    def bloco_para_prompt(self, pergunta: str) -> str:
        blocos = [s.bloco_para_prompt() for s in self.relevantes(pergunta)]
        return "\n\n".join(blocos)

    def para_json(self) -> dict:
        return {"pasta": str(self.pasta) if self.pasta else "",
                "skills": [s.para_json() for s in self.skills.values()],
                "problemas": self.problemas}
