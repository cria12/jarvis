# -*- coding: utf-8 -*-
"""Aparelhos da casa: o registro, o vocabulário falado e a execução.

O QUE ESTE MÓDULO É
    A ponte entre "Jarvis, liga a TV" e um POST na porta 1926. Ele guarda
    quais aparelhos existem, entende a ordem em português e executa.

POR QUE O DETECTOR E NÃO UMA FERRAMENTA DO MODELO
    Ligar a TV da sala é ação no mundo físico. O projeto já decidiu, na Onda 2,
    que ORDEM NÃO É PERGUNTA: um comando explícito é reconhecido por regex e
    executado, sem passar pelo modelo. Aqui a regra vale em dobro — deixar o
    LLM decidir sozinho que "aquele barulho está alto" significa mutar a TV
    seria dar a ele a mão no interruptor. O modelo continua podendo FALAR sobre
    a TV; só não aperta o botão.

POR QUE EXIGE O APARELHO NOMEADO
    "abre a Netflix" abre no computador. "abre a Netflix NA TV" vai para a TV.
    Sem essa exigência, o catálogo de apps do PC e o da TV brigariam por toda
    frase com "abre".

CREDENCIAIS FICAM FORA DO config.yaml
    O pareamento produz uma chave permanente. config.yaml é um arquivo que se
    mostra, se versiona e se cola em conversa; a chave da TV não. Por isso o
    registro mora em data/dispositivos.json, criado pelo comando de pareamento.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from adapters.tv_philips import Credencial, ErroTV, TVPhilips

ARQUIVO_PADRAO = "dispositivos.json"

# Como o usuário chama a TV falando. Um aparelho registrado com nome próprio
# ("TV da sala") também responde pelo nome, e por qualquer palavra dele.
VOCABULARIO_TV = ("tv", "televisao", "televisor", "tevê", "teve")


def _normalizar(texto: str) -> str:
    sem = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in sem if not unicodedata.combining(c)).lower().strip()


@dataclass
class Acao:
    """Uma ordem já entendida: o que fazer, em qual aparelho, com qual valor."""
    verbo: str
    aparelho: str = ""
    valor: str = ""

    def para_json(self) -> dict:
        return {"verbo": self.verbo, "aparelho": self.aparelho, "valor": self.valor}


# --------------------------------------------------------------- vocabulário
# Cada padrão captura o VERBO; o aparelho é procurado na frase inteira depois.
#
# A ORDEM É O CONTRATO, e a regra é: o mais específico primeiro.
#   "desliga" contém "liga" — invertido, mandar desligar LIGARIA a TV.
#   "liga o ambilight" contém "liga" — invertido, acender a luz de fundo
#   ligaria a TV inteira.
# Os dois casos custaram um teste vermelho cada; ficam escritos aqui para não
# custarem um terceiro.
PADROES = (
    ("ambilight_ligar", re.compile(r"\bambilight\b.*\b(liga\w*|ativa\w*|acende\w*)\b|"
                                   r"\b(liga|ligue|ativa|acende)\w*\s+o?\s*ambilight\b")),
    ("ambilight_desligar", re.compile(r"\bambilight\b.*\b(desliga\w*|apaga\w*|desativa\w*)\b|"
                                      r"\b(desliga|desligue|apaga|desativa)\w*\s+o?\s*ambilight\b")),
    ("desligar", re.compile(
        r"\b(desliga(?:r|e)?|apaga(?:r|e)?|desligue|apague|poe\s+em\s+standby)\b")),
    ("ligar", re.compile(
        r"\b(liga(?:r|e)?|ligue|acende(?:r)?|acenda|liga\s+ai)\b")),
    ("mudo", re.compile(r"\b(muta(?:r|e)?|mude|silencia(?:r)?|sem\s+som|no\s+mudo)\b")),
    ("tirar_mudo", re.compile(r"\b(tira(?:r)?\s+o\s+mudo|volta(?:r)?\s+o\s+som|com\s+som)\b")),
    ("volume_definir", re.compile(r"\bvolume\b.*?\b(?:em|para|pra|no)\s+(\d{1,3})\b")),
    ("volume_mais", re.compile(r"\b(aumenta(?:r)?|sobe(?:r)?|suba|eleva(?:r)?)\b.*\bvolume\b|"
                               r"\bvolume\b.*\b(mais\s+alto|pra\s+cima)\b")),
    ("volume_menos", re.compile(r"\b(abaixa(?:r)?|diminui(?:r)?|baixa(?:r)?|reduz(?:ir)?)\b.*\bvolume\b|"
                                r"\bvolume\b.*\b(mais\s+baixo|pra\s+baixo)\b")),
    ("canal_definir", re.compile(r"\bcanal\b\s*(\d{1,4})\b|\b(?:poe|poem|coloca|passa|muda)\w*\s+(?:no|pro|para\s+o)\s+canal\s+(\d{1,4})")),
    ("canal_mais", re.compile(r"\b(proximo|passa\s+o|sobe\s+o|avanca(?:r)?\s+o)\s+canal\b")),
    ("canal_menos", re.compile(r"\b(canal\s+anterior|volta(?:r)?\s+o\s+canal|desce\s+o\s+canal)\b")),
    ("abrir_app", re.compile(r"\b(?:abre|abra|abrir|poe|poem|coloca|chama)\w*\s+(?:o\s+|a\s+)?(.+?)\s+n[ao]\s+")),
    ("estado", re.compile(r"\b(ta|esta|tah)\s+ligad[ao]\b|\bestado\s+d[ao]\b|"
                          r"\b(?:a\s+)?tv\s+(?:ta|esta)\s+(?:ligada|desligada)\b")),
)

# Palavras que, sozinhas, não bastam: "liga pra minha mãe" não é a TV.
# O aparelho PRECISA aparecer na frase. Esta é a barreira contra falso positivo.


def detectar(texto: str, nomes: List[str]) -> Optional[Acao]:
    """Entende a ordem, ou devolve None e deixa o resto do JARVIS seguir.

    `nomes` são os aparelhos registrados; sem nenhum, nada é detectado —
    é o que impede o JARVIS de "controlar a TV" antes de você ter uma.
    """
    if not nomes:
        return None
    frase = _normalizar(texto)
    aparelho = _achar_aparelho(frase, nomes)
    if not aparelho:
        return None

    for verbo, padrao in PADROES:
        m = padrao.search(frase)
        if not m:
            continue
        valor = ""
        if verbo in ("volume_definir", "canal_definir"):
            grupos = [g for g in m.groups() if g and g.isdigit()]
            if not grupos:
                continue
            valor = grupos[0]
        elif verbo == "abrir_app":
            valor = (m.group(1) or "").strip()
            # "abre a netflix na tv" -> netflix. Se o que sobrou for o próprio
            # nome do aparelho, não é pedido de aplicativo.
            if not valor or valor in VOCABULARIO_TV:
                continue
        return Acao(verbo=verbo, aparelho=aparelho, valor=valor)
    return None


def _achar_atalho(atalhos: dict, nome: str) -> List[str]:
    """Casa o nome falado com um atalho gravado, sem acento e sem caixa."""
    alvo = _normalizar(nome)
    if not alvo or not atalhos:
        return []
    for chave, passos in atalhos.items():
        if _normalizar(chave) == alvo:
            return list(passos)
    for chave, passos in atalhos.items():         # "netflix" casa "abre netflix"
        if alvo in _normalizar(chave) or _normalizar(chave) in alvo:
            return list(passos)
    return []


def _achar_aparelho(frase: str, nomes: List[str]) -> str:
    """Casa pelo nome registrado ou pelo vocabulário genérico de TV.

    Prefere o nome mais longo que couber na frase — "TV do quarto" ganha de
    "TV" quando os dois existem, pela mesma razão que o catálogo de apps
    prefere a chave mais longa.
    """
    candidatos = []
    for nome in nomes:
        alvo = _normalizar(nome)
        if alvo and re.search(rf"\b{re.escape(alvo)}\b", frase):
            candidatos.append((len(alvo), nome))
    if candidatos:
        return max(candidatos)[1]
    for palavra in VOCABULARIO_TV:
        if re.search(rf"\b{palavra}\b", frase):
            return nomes[0]     # só há um tipo de aparelho hoje: a TV
    return ""


# ------------------------------------------------------------------- registro
class GerenciadorDispositivos:
    def __init__(self, arquivo: Optional[Path] = None):
        self.arquivo = Path(arquivo) if arquivo else None
        self.aparelhos: Dict[str, Credencial] = {}
        self.problemas: List[str] = []
        self.carregar()

    # --------------------------------------------------------- persistência
    def carregar(self) -> int:
        self.aparelhos.clear()
        if not self.arquivo or not self.arquivo.is_file():
            return 0
        try:
            dados = json.loads(self.arquivo.read_text(encoding="utf-8"))
        except Exception as exc:
            self.problemas.append(f"registro ilegível: {exc}")
            return 0
        for item in dados.get("aparelhos", []):
            try:
                cred = Credencial.de_json(item)
            except Exception:
                continue
            if cred.host:
                self.aparelhos[cred.nome] = cred
        return len(self.aparelhos)

    def salvar(self) -> None:
        if not self.arquivo:
            return
        self.arquivo.parent.mkdir(parents=True, exist_ok=True)
        self.arquivo.write_text(
            json.dumps({"aparelhos": [c.para_json() for c in self.aparelhos.values()]},
                       ensure_ascii=False, indent=1), encoding="utf-8")

    def adicionar(self, cred: Credencial) -> None:
        self.aparelhos[cred.nome] = cred
        self.salvar()

    def remover(self, nome: str) -> bool:
        if nome in self.aparelhos:
            del self.aparelhos[nome]
            self.salvar()
            return True
        return False

    # ---------------------------------------------------------------- acesso
    @property
    def nomes(self) -> List[str]:
        return list(self.aparelhos)

    def cliente(self, nome: str) -> Optional[TVPhilips]:
        cred = self.aparelhos.get(nome)
        return TVPhilips(cred) if cred else None

    def para_json(self) -> List[dict]:
        saida = []
        for nome, cred in self.aparelhos.items():
            saida.append({"nome": nome, "host": cred.host, "porta": cred.porta,
                          "versao": cred.versao, "pareado": bool(cred.senha),
                          "mac": cred.mac, "wol": bool(cred.mac)})
        return saida

    # -------------------------------------------------------------- execução
    def executar(self, acao: Acao) -> dict:
        """Devolve {"ok": bool, "texto": str} — texto já pronto para ser falado."""
        tv = self.cliente(acao.aparelho)
        if tv is None:
            return {"ok": False, "texto": f"não tenho um aparelho chamado {acao.aparelho}"}
        try:
            return self._despachar(tv, acao)
        except ErroTV as exc:
            # A mensagem do adaptador JÁ É uma frase falável e já diz o que
            # aconteceu. Embrulhá-la em "não consegui falar com a TV" produzia
            # contradições — "não consegui falar com a TV: a TV recusou esse
            # comando" — que confundem quem está ouvindo: parece problema de
            # rede quando é recurso ausente.
            return {"ok": False, "texto": str(exc)}
        except Exception as exc:                       # pragma: no cover
            return {"ok": False, "texto": f"falha ao controlar a {acao.aparelho}: {exc}"}

    def _despachar(self, tv: TVPhilips, acao: Acao) -> dict:
        nome = acao.aparelho
        v = acao.verbo

        if v == "ligar":
            if tv.ligar():
                return {"ok": True, "texto": f"{nome} ligada"}
            # A MENSAGEM DE FALHA PRECISA DIZER O QUE FAZER. "Não respondeu"
            # é verdade e não serve para nada: quem ouviu fica sem saber se é
            # a TV, a rede ou o assistente. As duas causas reais desta falha
            # são conhecidas, e são as duas coisas que o usuário pode mexer.
            if not tv.cred.mac:
                return {"ok": False,
                        "texto": f"não tenho o endereço de rede da {nome} para "
                                 f"a acordar. Pareie de novo com ela ligada."}
            return {"ok": False,
                    "texto": f"mandei o pacote para acordar a {nome}, mas ela "
                             f"não respondeu. Ou o Wake-on-LAN está desligado "
                             f"no menu dela, ou este modelo só acorda por cabo "
                             f"de rede."}
        if v == "desligar":
            return {"ok": True, "texto": f"{nome} desligada"} if tv.desligar() \
                else {"ok": False, "texto": f"a {nome} não obedeceu ao desligar"}
        if v == "mudo":
            tv.mudo(True)
            return {"ok": True, "texto": f"{nome} no mudo"}
        if v == "tirar_mudo":
            tv.mudo(False)
            return {"ok": True, "texto": "som de volta"}
        if v == "volume_definir":
            alvo = tv.definir_volume(int(acao.valor or 10))
            return {"ok": True, "texto": f"volume da {nome} em {alvo}"}
        if v == "volume_mais":
            tv.ajustar_volume(3)
            return {"ok": True, "texto": "volume aumentado"}
        if v == "volume_menos":
            tv.ajustar_volume(-3)
            return {"ok": True, "texto": "volume abaixado"}
        if v == "canal_definir":
            for digito in str(acao.valor):
                tv.tecla(f"Digit{digito}")
            tv.tecla("Confirm")
            return {"ok": True, "texto": f"canal {acao.valor}"}
        if v == "canal_mais":
            tv.tecla("ChannelStepUp")
            return {"ok": True, "texto": "próximo canal"}
        if v == "canal_menos":
            tv.tecla("ChannelStepDown")
            return {"ok": True, "texto": "canal anterior"}
        if v == "ambilight_ligar":
            tv.ambilight(True)
            return {"ok": True, "texto": "ambilight ligado"}
        if v == "ambilight_desligar":
            tv.ambilight(False)
            return {"ok": True, "texto": "ambilight desligado"}
        if v == "abrir_app":
            # SEQUÊNCIA GRAVADA PRIMEIRO. Numa TV que não tem rota de API para
            # aplicativos, o que o usuário ensinou vale mais que o que o
            # protocolo promete — e ele ensinou olhando para a própria tela.
            atalho = _achar_atalho(tv.cred.atalhos, acao.valor)
            if atalho:
                tv.sequencia(atalho)
                return {"ok": True, "texto": f"abrindo {acao.valor} na {nome}"}
            try:
                rotulo = tv.abrir_aplicativo(acao.valor)
                return {"ok": True, "texto": f"{rotulo} aberto na {nome}"}
            except ErroTV as exc:
                if "recusou esse comando" not in str(exc):
                    raise
                return {"ok": False,
                        "texto": f"esta TV não abre aplicativos por comando de "
                                 f"rede. Ensine a sequência de teclas com: "
                                 f"jarvis tv atalho {acao.valor}"}
        if v == "estado":
            estado = tv.estado()
            if estado == "inacessível":
                # "Desligada da tomada" era um palpite errado: em standby a TV
                # também não responde. Diz-se o que se sabe, não o que se supõe.
                return {"ok": True, "texto": f"a {nome} está desligada, "
                                             f"ou fora da rede"}
            return {"ok": True, "texto": f"a {nome} está {estado}"}
        return {"ok": False, "texto": "não entendi o que fazer com a TV"}
