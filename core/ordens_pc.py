# -*- coding: utf-8 -*-
"""Ordens ao PC escritas no WhatsApp (ou no painel): o Computer Use por texto.

    "corre: git status"              -> corre o comando e devolve a saída
    "executa o comando ls ~/Projetos"
    "$ df -h"
    "cria um projeto: API em FastAPI para gerir tarefas, com testes"
    "cria um site para um café chamado Ember"   (o agente antigo só era Windows)
    "cria o ficheiro ~/scripts/backup.sh que faz backup dos Documentos"
    "como está o projeto?"

O trabalho é do core/computer_use.py + core/acoes_pc.py (as mesmas travas:
sem sudo, sem apagar a pasta pessoal, zonas de chaves protegidas…). Aqui só
se reconhece a frase, se pergunta "sim" quando é preciso e se formata a
resposta para o WhatsApp.

REGRAS DESTE CANAL
- Comandos de terminal só POR ESCRITO. Pela voz, o Whisper pode ouvir
  "rm" onde se disse outra coisa; a voz recebe um "por escrito, no WhatsApp".
- Comandos que mexem (rm, mv, chmod, kill, git push/reset, pip install, >)
  pedem "sim" antes; os que só leem (ls, git status, df…) correm logo.
- Projetos e ficheiros vão para o Claude Code em segundo plano. A resposta é
  imediata ("estou a criar em ~/Projetos/x") e o aviso do fim chega ao
  WhatsApp só com ONDE ficou e a checklist, nunca o conteúdo.
- Pela voz um projeto também pede "sim" (frase mal ouvida = quota gasta).
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

PRAZO_SIM_S = 180
SAIDA_WHATSAPP = 3000
INTERVALO_ESTADO_S = 5.0

_VOCATIVO = re.compile(r"^\s*(?:ei\s+|ó\s+|oi\s+)?jarvis\s*[,:!.-]?\s*", re.I)
_ASPAS = "`'\"“”‘’«»"

_COMANDO = re.compile(
    r"^(?:"
    r"(?:corre|corra|executa|execute|roda|rode|run)(?:\s+(?:o|este))?(?:\s+comando)?"
    r"(?:\s+no\s+(?:terminal|pc))?\s*:\s*(?P<a>.+)"
    r"|(?:corre|corra|executa|execute|roda|rode)\s+(?:o\s+)?comando\s+(?P<b>.+)"
    r"|(?:corre|corra|executa|execute|roda|rode)\s+no\s+(?:terminal|pc)\s+(?P<c>.+)"
    r"|(?:corre|corra|executa|execute|roda|rode|run)\s+(?P<d>`[^`]+`)"
    r"|(?:terminal|comando|cmd|shell|bash)\s*:\s*(?P<e>.+)"
    r"|\$\s*(?P<f>\S.*)"
    r")$", re.I | re.S)

_PROJETO = re.compile(
    r"^(?:cria|crie|criar|faz|faça|faca|gera|gere|monta|monte|constr[oó]i)\s+"
    r"(?:(?:um|uma|o|a|me\s+um|me\s+uma)\s+)?(?:novo\s+)?projeto(?:\s+novo)?\b"
    r"(?:\s+chamado\s+(?P<nome>[\w.-]+))?\s*[:,-]?\s*(?P<desc>.*)$"
    r"|^projeto\s+novo\s*:\s*(?P<desc2>.+)$", re.I | re.S)

_FICHEIRO = re.compile(
    r"^(?:cria|crie|criar|faz|faça|faca|gera|gere|escreve|escreva)\s+"
    r"(?:(?:um|uma|o|a|me\s+um)\s+)?(?:novo\s+)?(?:ficheiro|arquivo|script)\s+"
    r"(?:em\s+|no\s+|na\s+|chamado\s+)?"
    r"(?P<path>[~/]?[\w.~/-]*[\w-]\.[A-Za-z0-9]{1,8}|~/[\w./-]+|/[\w./-]+)"
    r"\s*(?:[:,-]|que|com|para|a|onde)?\s*(?P<desc>.*)$", re.I | re.S)

_ESTADO = re.compile(
    r"^(?:como\s+(?:est[aá]|vai)|j[aá]\s+acabou|j[aá]\s+est[aá]\s+pronto|estado\s+d)"
    r".*\bprojeto\b|^o\s+projeto\s+j[aá]\s+(?:acabou|est[aá])", re.I)

# Comandos que mudam alguma coisa: pedem "sim". (Os perigosos de verdade nem
# chegam aqui: core/acoes_pc.py recusa-os.)
_MEXE = re.compile(
    r"\b(?:rm|rmdir|mv|chmod|chown|kill|pkill|killall|truncate|tee|unlink|"
    r"git\s+(?:push|reset|clean|checkout|rebase|merge|commit|stash\s+drop|branch\s+-[dD])|"
    r"pip3?\s+(?:install|uninstall)|python3?\s+-m\s+pip\s+(?:install|uninstall)|"
    r"npm\s+(?:install|i|uninstall|update)|apt(?:-get)?|snap|flatpak|systemctl|crontab|"
    r"sed\s+-i|find\b[^\n]*-(?:delete|exec))\b|(?<![<>&\d])>{1,2}(?!&)", re.I)

SIM = re.compile(r"^\s*(?:sim|s|pode|podes|confirmo|confirma|ok|okay|yes|claro|avan[çc]a|"
                 r"vai|corre|executa)\b", re.I)
NAO = re.compile(r"^\s*(?:n[aã]o|nao|cancela|cancelar|esquece|para|deixa|no)\b", re.I)


@dataclass
class Pedido:
    tipo: str                 # "comando" | "projeto" | "ficheiro" | "estado"
    comando: str = ""
    descricao: str = ""
    nome: str = ""
    caminho: str = ""


def _limpar(t: str) -> str:
    t = (t or "").strip()
    while len(t) >= 2 and t[0] in _ASPAS and t[-1] in _ASPAS:
        t = t[1:-1].strip()
    return t


def detectar(texto: str, projeto_do_agente: Optional[Callable[[str], object]] = None
             ) -> Optional[Pedido]:
    """Frase -> Pedido, ou None. PURA (sem I/O)."""
    t = _VOCATIVO.sub("", (texto or "").strip(), count=1).strip()
    if not t:
        return None
    m = _COMANDO.match(t)
    if m:
        cmd = _limpar(next(g for g in m.groups() if g))
        return Pedido("comando", comando=cmd) if cmd else None
    m = _FICHEIRO.match(t)
    if m:
        caminho = m.group("path")
        if "/" not in caminho:
            caminho = "~/Projetos/ficheiros/" + caminho
        desc = (m.group("desc") or "").strip(" .")
        return Pedido("ficheiro", caminho=caminho, descricao=t if len(desc) < 8 else t)
    m = _PROJETO.match(t)
    if m:
        desc = (m.group("desc") or m.group("desc2") or "").strip()
        if len(desc) >= 8:
            return Pedido("projeto", descricao=t, nome=m.group("nome") or "")
        return None
    if _ESTADO.search(t):
        return Pedido("estado")
    # "cria um site para um café": o agente de código antigo (core/agente_codigo.py)
    # só existe no Windows; neste PC o pedido dele vira um projeto do Claude.
    if projeto_do_agente is not None:
        try:
            p = projeto_do_agente(t)
        except Exception:
            p = None
        if p is not None:
            return Pedido("projeto", descricao=t, nome=getattr(p, "nome", "") or "")
    return None


def _crase(cmd: str) -> str:
    return "`" + cmd.replace("`", "'") + "`"


def formatar_comando(cmd: str, r: dict) -> str:
    """Resultado de run_command -> mensagem curta para o WhatsApp."""
    if r.get("codigo") is None and r.get("erro") and "saida" not in r:
        return f"✘ {r['erro']}"
    saida = (r.get("saida") or "").rstrip()
    erro = (r.get("stderr") or "").rstrip()
    corpo = saida
    if erro and (not r.get("ok") or not saida):
        corpo = (corpo + "\n" if corpo else "") + erro
    if len(corpo) > SAIDA_WHATSAPP:
        corpo = "…" + corpo[-SAIDA_WHATSAPP:]
    marca = "✔" if r.get("ok") else "✘"
    cab = f"{marca} {_crase(cmd)} em {r.get('local', '~')}"
    if r.get("codigo") is not None:
        cab += f" (código {r['codigo']})"
    if r.get("erro") and r.get("codigo") is None:
        cab += f": {r['erro']}"
    return cab + ("\n```\n" + corpo + "\n```" if corpo else "\n(sem saída)")


def formatar_fim(r: dict) -> str:
    """Fim de um create_project/create_file: onde ficou + checklist. Sem conteúdo."""
    linhas = []
    if r.get("ok"):
        linhas.append(f"✔ Pronto: {r.get('local', '?')}")
    else:
        linhas.append(f"✘ Não ficou pronto ({r.get('local', '?')}): {r.get('erro', 'falhou')}")
    for c in r.get("checklist") or []:
        if c.startswith("Pasta do projeto:"):
            continue
        linhas.append(f"• {c}")
    return "\n".join(linhas)


class OrdensPC:
    def __init__(self, notificar: Optional[Callable[[str], object]] = None,
                 executar: Optional[Callable[[dict], dict]] = None,
                 estado_job: Optional[Callable[[str], dict]] = None,
                 projeto_do_agente: Optional[Callable[[str], object]] = None,
                 relogio: Callable[[], float] = time.time,
                 intervalo_s: float = INTERVALO_ESTADO_S) -> None:
        if executar is None:
            from core import computer_use

            executar = computer_use.executar
        if estado_job is None:
            from core import acoes_pc

            estado_job = acoes_pc.estado_do_trabalho
        self.notificar = notificar
        self.executar = executar
        self.estado_job = estado_job
        self.projeto_do_agente = projeto_do_agente
        self.relogio = relogio
        self.intervalo_s = intervalo_s
        self.pendente: Optional[dict] = None
        self.trabalhos: List[dict] = []
        self._trava = threading.Lock()

    # ------------------------------------------------------------ "sim"
    @property
    def aguardando(self) -> bool:
        if self.pendente and self.relogio() - self.pendente["desde"] > PRAZO_SIM_S:
            self.pendente = None
        return self.pendente is not None

    def responder(self, ordem: str) -> Optional[str]:
        """O "sim"/"não" ao que ficou pendente. None se a frase é outra coisa
        (e então o pendente cai: uma ordem nova não confirma a antiga)."""
        if not self.aguardando:
            return None
        p, t = self.pendente, (ordem or "").strip()
        if NAO.match(t):
            self.pendente = None
            return "Cancelado: não corri nada."
        if SIM.match(t):
            self.pendente = None
            if p["tipo"] == "comando":
                return self._correr(p["comando"])
            return self._criar(p["pedido"])
        self.pendente = None
        return None

    # ------------------------------------------------------------ ordens
    def tratar(self, ordem: str, origem: str = "texto") -> Optional[str]:
        p = detectar(ordem, self.projeto_do_agente)
        if p is None:
            return None
        pela_voz = origem == "voz"
        if p.tipo == "comando":
            if pela_voz:
                return ("Comandos no terminal só por escrito: mande-me no WhatsApp, "
                        "por exemplo \"corre: git status\".")
            from core.acoes_pc import motivo_perigoso

            perigo = motivo_perigoso(p.comando)
            if perigo:                      # nem se pergunta: é recusado já
                return f"✘ Não corro isso: {perigo}. Faça-o você no terminal."
            if _MEXE.search(p.comando):
                self.pendente = {"tipo": "comando", "comando": p.comando, "desde": self.relogio()}
                return (f"⚠ Vou correr no PC: {_crase(p.comando)}\nIsto muda ficheiros ou "
                        "processos. Confirma? (sim / não)")
            return self._correr(p.comando)
        if p.tipo == "estado":
            return self._estado()
        if pela_voz:
            self.pendente = {"tipo": "criar", "pedido": p, "desde": self.relogio()}
            o_que = "o ficheiro " + p.caminho if p.tipo == "ficheiro" else "um projeto novo"
            return f"Vou pedir ao Claude Code {o_que}: \"{p.descricao}\". Confirma?"
        return self._criar(p)

    def _correr(self, cmd: str) -> str:
        r = self.executar({"action": "run_command", "command": cmd})
        return formatar_comando(cmd, r)

    def _criar(self, p: Pedido) -> str:
        if p.tipo == "ficheiro":
            r = self.executar({"action": "create_file", "path": p.caminho,
                               "description": p.descricao, "wait": False})
        else:
            r = self.executar({"action": "create_project", "description": p.descricao,
                               "name": p.nome, "wait": False})
        if not r.get("ok") or not r.get("job"):
            return f"✘ Não consegui começar: {r.get('erro', 'erro desconhecido')}"
        trabalho = {"job": r["job"], "local": r.get("local", "?"), "inicio": self.relogio()}
        with self._trava:
            self.trabalhos.append(trabalho)
        threading.Thread(target=self._vigiar, args=(trabalho,), daemon=True,
                         name=f"ordens-pc-{r['job']}").start()
        o_que = "o ficheiro" if p.tipo == "ficheiro" else "o projeto"
        return (f"🛠️ O Claude Code está a criar {o_que} em {r.get('local', '?')}. "
                "Aviso aqui quando acabar (costuma levar 2 a 5 minutos), só com o sítio "
                "e a checklist.")

    def _vigiar(self, trabalho: dict) -> None:
        while True:
            time.sleep(self.intervalo_s)
            try:
                e = self.estado_job(trabalho["job"])
            except Exception as exc:
                e = {"ok": False, "estado": "falhou", "erro": str(exc), "local": trabalho["local"]}
            if e.get("estado") != "a trabalhar":
                break
        with self._trava:
            if trabalho in self.trabalhos:
                self.trabalhos.remove(trabalho)
        if self.notificar is not None:
            try:
                self.notificar(formatar_fim(e))
            except Exception:
                pass

    def _estado(self) -> str:
        with self._trava:
            ativos = list(self.trabalhos)
        if not ativos:
            return "Não há nenhum projeto a ser criado agora."
        partes = []
        for t in ativos:
            minutos = (self.relogio() - t["inicio"]) / 60
            partes.append(f"⏳ {t['local']}: o Claude está a trabalhar há {minutos:.0f} min.")
        return "\n".join(partes)
