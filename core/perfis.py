# -*- coding: utf-8 -*-
"""Perfis: Trabalho, Casa, Estudos.

O MESMO assistente, com a régua ajustada ao que você está fazendo.

O QUE UM PERFIL MUDA
  categorias    quais categorias do catálogo ele considera ao sugerir algo.
                Em Trabalho ele não oferece abrir o Spotify; em Casa oferece.
  nível         o nível de segurança em que a sessão começa.
  aula          se o Modo Aula pode ser sugerido/ativado por voz.
  tom           uma linha injetada no prompt do sistema. É a única coisa que
                o modelo vê do perfil — e é de propósito: perfil é política,
                não personagem. Nada aqui muda quem o JARVIS é.

O QUE UM PERFIL *NÃO* MUDA
Ele nunca ELEVA sozinho o nível de segurança acima de leitura. Um perfil é
conveniência; a barreira de edição continua exigindo "Jarvis, liberar edição"
e a confirmação falada. Se trocar de perfil pudesse liberar escrita, bastaria
dizer "modo trabalho" para contornar toda a Onda 1 — e o Modo PC Seguro
deixaria de significar coisa alguma.

O perfil ativo é PERSISTIDO. Trocar de perfil e reiniciar a máquina não deve
devolver você ao padrão sem avisar.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


def _sem_acento(t: str) -> str:
    """Normaliza para comparação: sem acento, sem caixa, sem sobras."""
    return "".join(c for c in unicodedata.normalize("NFD", (t or "").strip().lower())
                   if unicodedata.category(c) != "Mn")


@dataclass
class Perfil:
    nome: str
    rotulo: str
    categorias: List[str] = field(default_factory=list)   # vazio = todas
    nivel: str = "leitura"
    aula_permitida: bool = True
    tom: str = ""
    # O que abrir quando se CHEGA neste perfil (duas palmas, core/palmas.py).
    # Nomes falados, resolvidos pelo catálogo como "abre o X" — nunca um
    # executável escrito aqui. "A|B" tenta A e, se não abrir, B.
    apps: List[str] = field(default_factory=list)

    def para_json(self) -> dict:
        return {"nome": self.nome, "rotulo": self.rotulo,
                "categorias": self.categorias, "nivel": self.nivel,
                "aula_permitida": self.aula_permitida, "tom": self.tom,
                "apps": self.apps}


# AS CATEGORIAS SÃO AS DO CATÁLOGO, não um vocabulário inventado aqui.
#
# A primeira versão listava slugs de própria lavra ("desenvolvimento",
# "produtividade", "automacao") que o catálogo nunca produz — ele usa "Editor",
# "IA Local", "Mídia", as chaves de ICONES em adapters/catalogo.py. O efeito foi
# silencioso e ruim: em Trabalho, "roda isso no Ollama" não virava sugestão
# nenhuma, porque "IA Local" não estava na lista e o filtro barrava. Um teste
# amarra as duas pontas para isso não voltar.
PADRAO: Dict[str, Perfil] = {
    "trabalho": Perfil(
        nome="trabalho", rotulo="Trabalho",
        # Tudo menos Mídia e Imagem: no meio do trabalho ninguém quer um
        # cartão sugerindo o Spotify.
        categorias=["IA", "IA Local", "Editor", "Comunicação", "Navegador",
                    "Sistema", "App", "STT", "Voz"],
        tom="O usuário está trabalhando. Vá direto ao ponto e não puxe assunto.",
        # A música entra na CHEGADA mesmo sem Mídia nas categorias: as
        # categorias filtram sugestões, e isto é um pedido explícito do dono.
        apps=["Spotify", "Chrome", "Cursor|Visual Studio Code"],
    ),
    "estudos": Perfil(
        nome="estudos", rotulo="Estudos",
        # Mídia entra (OBS, gravador); Comunicação sai — Discord e WhatsApp
        # aparecendo no meio de uma aula gravada é exatamente o que atrapalha.
        categorias=["IA", "IA Local", "Editor", "Navegador", "Sistema", "App",
                    "Mídia", "Imagem", "STT", "Voz"],
        tom=("O usuário está estudando ou gravando aula. Explique o porquê das "
             "coisas, não só o passo a passo."),
    ),
    "casa": Perfil(
        nome="casa", rotulo="Casa",
        categorias=[],            # vazio = tudo, inclusive mídia e imagem
        aula_permitida=False,     # em casa ninguém está gravando aula
        tom="Conversa informal. Pode ser leve e breve.",
    ),
}
INICIAL = "trabalho"

# "modo trabalho", "perfil de estudos", "muda pra casa".
# NÃO casa "modo aula" nem "modo seguro": esses já têm dono em detectar_modo,
# e a ordem de checagem no orquestrador garante que cheguem lá primeiro.
_NOMES = r"trabalho|estudos?|casa|pessoal"
PADRAO_TROCAR = re.compile(
    r"^\s*(?:ei\s+)?(?:jarvis[,\s]+)?"
    r"(?:(?:ativ[ae]r?|entr[ae]r?\s+n?[oa]?|mud[ae]r?\s+(?:pra|para)|vai\s+(?:pra|para)|"
    r"muda|troca(?:r)?\s+(?:pra|para|de)?)\s*)?"
    r"(?:o\s+|no\s+)?(?:modo|perfil)\s+(?:de\s+)?(?P<nome>" + _NOMES + r")"
    r"\s*[.!?]*\s*$",
    re.IGNORECASE,
)
PADRAO_QUAL = re.compile(
    r"^\s*(?:ei\s+)?(?:jarvis[,\s]+)?"
    r"(?:qual\s+(?:é\s+)?(?:o\s+)?(?:meu\s+|seu\s+)?perfil(?:\s+ativo)?"
    r"|em\s+que\s+(?:modo|perfil)\s+(?:voc[êe]\s+)?(?:est[áa]|estamos)"
    r"|que\s+perfil\s+(?:est[áa]|t[áa])\s+ativo)\s*[.!?]*\s*$",
    re.IGNORECASE,
)
_APELIDOS = {"estudo": "estudos", "pessoal": "casa"}


def detectar_perfil(texto: str):
    """Devolve ("trocar", nome) | ("qual", None) | None."""
    t = (texto or "").strip()
    if not t:
        return None
    if PADRAO_QUAL.match(t):
        return ("qual", None)
    m = PADRAO_TROCAR.match(t)
    if m:
        nome = m.group("nome").lower()
        nome = _APELIDOS.get(nome, nome)
        if nome in PADRAO:
            return ("trocar", nome)
    return None


class GerenciadorPerfis:
    def __init__(self, arquivo: Optional[Path] = None,
                 perfis: Optional[Dict[str, Perfil]] = None,
                 inicial: str = INICIAL):
        self.perfis = dict(perfis or PADRAO)
        self.arquivo = arquivo
        self._ativo = inicial if inicial in self.perfis else next(iter(self.perfis))
        self.trocado_em = time.time()
        self._carregar()

    # ------------------------------------------------------------ estado
    @property
    def ativo(self) -> Perfil:
        return self.perfis[self._ativo]

    def trocar(self, nome: str) -> Optional[Perfil]:
        nome = (nome or "").strip().lower()
        if nome not in self.perfis:
            return None
        self._ativo = nome
        self.trocado_em = time.time()
        self._salvar()
        return self.ativo

    def permite_categoria(self, categoria: str) -> bool:
        """Lista vazia libera tudo; é assim que 'Casa' não precisa enumerar.

        Compara sem acento e sem caixa: as categorias vêm do catálogo, onde
        são escritas para humano lerem ("Comunicação", "Mídia"), e comparar
        literalmente já custou um bug — bastava um acento fora do lugar para
        uma ferramenta legítima sumir das sugestões, sem nada no log.
        """
        cats = self.ativo.categorias
        if not cats:
            return True
        alvo = _sem_acento(categoria or "")
        return any(alvo == _sem_acento(c) for c in cats)

    def filtrar(self, itens, chave="categoria"):
        """Filtra dicionários do catálogo pelo perfil ativo."""
        return [i for i in itens
                if self.permite_categoria(
                    i.get(chave, "") if isinstance(i, dict)
                    else getattr(i, chave, ""))]

    def bloco_para_prompt(self) -> str:
        tom = self.ativo.tom
        return f"CONTEXTO DO MOMENTO ({self.ativo.rotulo}): {tom}" if tom else ""

    def para_json(self) -> dict:
        return {"ativo": self._ativo,
                "perfil": self.ativo.para_json(),
                "disponiveis": [p.para_json() for p in self.perfis.values()]}

    # -------------------------------------------------------- persistência
    def _carregar(self) -> None:
        if self.arquivo is None or not self.arquivo.exists():
            return
        try:
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
            nome = str(dados.get("ativo", "")).lower()
            if nome in self.perfis:
                self._ativo = nome
        except Exception:
            pass   # arquivo corrompido não pode impedir o assistente de subir

    def _salvar(self) -> None:
        if self.arquivo is None:
            return
        try:
            self.arquivo.parent.mkdir(parents=True, exist_ok=True)
            self.arquivo.write_text(
                json.dumps({"ativo": self._ativo, "em": time.time()},
                           ensure_ascii=False),
                encoding="utf-8")
        except Exception:
            pass
