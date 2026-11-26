# -*- coding: utf-8 -*-
"""Carregador de plugins: ferramentas novas sem tocar no núcleo.

UM ARQUIVO .py EM plugins/ = UMA FERRAMENTA. O módulo precisa declarar:

    NOME        str   nome da ferramenta, como o modelo vai chamá-la
    DESCRICAO   str   uma linha; é o que o modelo lê para decidir usar
    CAPACIDADE  str   nome de uma capacidade de core.seguranca
    PARAMETROS  dict  JSON Schema das propriedades (pode ser {})
    executar(argumentos: dict) -> dict com {"ok": bool, "texto": str}

TRÊS REGRAS QUE NÃO SE NEGOCIAM

1. CAPACIDADE OBRIGATÓRIA E CONHECIDA. Um plugin que não declara capacidade,
   ou que inventa uma, é RECUSADO no carregamento. Isso mantém o deny-by-default
   da Onda 1 intacto: nenhum plugin pode se auto-conceder permissão, porque a
   permissão não mora nele — mora no registro de capacidades.

2. NOME NÃO PODE COLIDIR com uma ferramenta nativa. Se colidisse, um arquivo
   solto na pasta poderia sequestrar `abrir_no_computador`.

3. UM PLUGIN QUEBRADO NÃO DERRUBA NADA. Erro de import, atributo faltando ou
   exceção na execução viram uma linha em `problemas` e o assistente segue.
   O contrário — subir sem voz porque alguém deixou um .py pela metade na
   pasta — seria trocar uma conveniência por uma falha total.

O que este carregador NÃO faz: sandbox. Um plugin roda com os mesmos poderes
do processo. A pasta plugins/ é tão confiável quanto o próprio código — trate
adicionar um plugin como editar o JARVIS, não como instalar um app.
"""
from __future__ import annotations

import importlib.util
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from core.seguranca import CAPACIDADES

OBRIGATORIOS = ("NOME", "DESCRICAO", "CAPACIDADE", "executar")


@dataclass
class Plugin:
    nome: str
    descricao: str
    capacidade: str
    parametros: dict
    obrigatorios: List[str]
    arquivo: str
    modulo: object = None

    def definicao(self) -> dict:
        """No formato de tool calling do Ollama, igual às ferramentas nativas."""
        return {
            "type": "function",
            "function": {
                "name": self.nome,
                "description": self.descricao,
                "parameters": {"type": "object",
                               "properties": self.parametros,
                               "required": self.obrigatorios},
            },
        }

    def para_json(self) -> dict:
        return {"nome": self.nome, "descricao": self.descricao,
                "capacidade": self.capacidade, "arquivo": self.arquivo,
                "parametros": sorted(self.parametros)}


class GerenciadorPlugins:
    def __init__(self, pasta: Optional[Path] = None,
                 nomes_reservados: Optional[set] = None):
        self.pasta = Path(pasta) if pasta else None
        self.reservados = set(nomes_reservados or ())
        self.plugins: Dict[str, Plugin] = {}
        self.problemas: List[dict] = []
        self.carregar()

    # ---------------------------------------------------------- carga
    def carregar(self) -> int:
        self.plugins.clear()
        self.problemas.clear()
        if self.pasta is None or not self.pasta.is_dir():
            return 0
        for arquivo in sorted(self.pasta.glob("*.py")):
            if arquivo.name.startswith("_"):
                continue      # _algo.py é ajudante, não plugin
            try:
                self._carregar_um(arquivo)
            except Exception as exc:
                self._problema(arquivo.name, f"{type(exc).__name__}: {exc}",
                               traceback.format_exc(limit=3))
        return len(self.plugins)

    def _carregar_um(self, arquivo: Path) -> None:
        spec = importlib.util.spec_from_file_location(
            f"jarvis_plugin_{arquivo.stem}", arquivo)
        if spec is None or spec.loader is None:
            self._problema(arquivo.name, "não é um módulo Python válido")
            return
        modulo = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = modulo
        spec.loader.exec_module(modulo)

        faltando = [a for a in OBRIGATORIOS if not hasattr(modulo, a)]
        if faltando:
            self._problema(arquivo.name, f"faltam: {', '.join(faltando)}")
            return
        if not callable(modulo.executar):
            self._problema(arquivo.name, "executar não é uma função")
            return

        nome = str(modulo.NOME).strip()
        if not nome:
            self._problema(arquivo.name, "NOME vazio")
            return
        if nome in self.reservados:
            self._problema(arquivo.name,
                           f"'{nome}' é uma ferramenta nativa; escolha outro nome")
            return
        if nome in self.plugins:
            self._problema(arquivo.name, f"'{nome}' já foi carregado")
            return

        capacidade = str(modulo.CAPACIDADE).strip()
        if capacidade not in CAPACIDADES:
            self._problema(
                arquivo.name,
                f"capacidade desconhecida: '{capacidade}'. "
                f"Use uma de core/seguranca.py")
            return

        parametros = dict(getattr(modulo, "PARAMETROS", {}) or {})
        obrigatorios = list(getattr(modulo, "OBRIGATORIOS", []) or [])
        self.plugins[nome] = Plugin(
            nome=nome, descricao=str(modulo.DESCRICAO).strip(),
            capacidade=capacidade, parametros=parametros,
            obrigatorios=[o for o in obrigatorios if o in parametros],
            arquivo=arquivo.name, modulo=modulo)

    def _problema(self, arquivo: str, motivo: str, detalhe: str = "") -> None:
        self.problemas.append({"arquivo": arquivo, "motivo": motivo,
                               "detalhe": detalhe})

    # ---------------------------------------------------------- consumo
    def capacidade_de(self, nome: str) -> Optional[str]:
        p = self.plugins.get(nome)
        return p.capacidade if p else None

    def definicoes(self) -> List[dict]:
        return [p.definicao() for p in self.plugins.values()]

    def executar(self, nome: str, argumentos: dict) -> dict:
        """Chama o plugin. Nunca levanta — devolve o erro como texto."""
        p = self.plugins.get(nome)
        if p is None:
            return {"ok": False, "tipo": "desconhecida",
                    "texto": f"plugin desconhecido: {nome}"}
        try:
            r = p.modulo.executar(dict(argumentos or {}))
        except Exception as exc:
            return {"ok": False, "tipo": nome,
                    "texto": f"o plugin {nome} falhou: {type(exc).__name__}: {exc}"}
        if not isinstance(r, dict):
            return {"ok": False, "tipo": nome,
                    "texto": f"o plugin {nome} devolveu {type(r).__name__}, "
                             f"esperava um dicionário"}
        r.setdefault("ok", True)
        r.setdefault("tipo", nome)
        r.setdefault("texto", "")
        return r

    def para_json(self) -> dict:
        return {"pasta": str(self.pasta) if self.pasta else "",
                "plugins": [p.para_json() for p in self.plugins.values()],
                "problemas": self.problemas}
