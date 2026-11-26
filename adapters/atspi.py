"""Automação de interface no Linux pelo AT-SPI (substituto de adapters/uia.py).

"clica na caixa de busca", "onde está o botão exportar?", "lê a janela": o
mesmo que o UI Automation faz no Windows, pela árvore de acessibilidade do
Linux (o bus org.a11y.Bus). `LeitorATSPI` tem a MESMA forma que
`uia.LeitorUIA` — core/acoes_ecra.py não sabe qual dos dois está a usar.

COMO
O AT-SPI em Python é o PyGObject do SISTEMA (/usr/bin/python3); o venv não o
tem. Um processo auxiliar (adapters/_atspi_worker.py) fica vivo e responde a
JSON, uma linha por pedido — arrancar um Python por pergunta custaria
~150 ms cada.

QUANDO NÃO HÁ ÁRVORE
O Chrome, o VS Code e as apps Electron só publicam a árvore se a
acessibilidade estiver LIGADA quando arrancam (org.a11y.Status IsEnabled).
`ligar_acessibilidade()` liga-a para a sessão; quem já estava aberto só a
publica depois de reiniciado. Nesse caso `listar` devolve [] e quem chama diz
"Elemento não encontrado no ecrã" — nunca trava.

As regras de segurança são as do uia.py (lista negra, palavras-passe) e
correm AQUI, no venv, antes de qualquer ação.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from adapters import uia as U
from adapters.uia import Controlo, JanelaFrente

PYTHON_SISTEMA = "/usr/bin/python3"
WORKER = Path(__file__).with_name("_atspi_worker.py")
PRAZO_S = 8.0
NAO_ENCONTRADO = "Elemento não encontrado no ecrã."

# papel do AT-SPI -> tipo do UIA (para o resto do JARVIS, um só vocabulário)
PAPEIS: Dict[str, int] = {
    "push button": U.BOTAO, "toggle button": U.BOTAO, "button": U.BOTAO,
    "check box": U.CAIXA, "check menu item": U.CAIXA, "switch": U.CAIXA,
    "combo box": U.COMBO,
    "entry": U.CAMPO, "password text": U.CAMPO, "spin button": U.CAMPO,
    "search box": U.CAMPO, "editbar": U.CAMPO,
    "link": U.LIGACAO,
    "list item": U.ITEM_LISTA,
    "menu item": U.ITEM_MENU, "menu": U.ITEM_MENU,
    "radio button": U.OPCAO, "radio menu item": U.OPCAO,
    "page tab": U.SEPARADOR,
    "label": U.TEXTO, "static": U.TEXTO, "heading": U.TEXTO,
    "tree item": U.ITEM_ARVORE, "table cell": U.ITEM_DADOS,
}


def ligar_acessibilidade() -> bool:
    """Liga org.a11y.Status IsEnabled nesta sessão (as apps que arrancarem a
    seguir publicam a árvore). True se ficou ligado."""
    if not shutil.which("gdbus"):
        return False
    try:
        subprocess.run(["gdbus", "call", "--session", "--dest", "org.a11y.Bus",
                        "--object-path", "/org/a11y/bus", "--method",
                        "org.freedesktop.DBus.Properties.Set", "org.a11y.Status",
                        "IsEnabled", "<true>"], capture_output=True, timeout=3)
        r = subprocess.run(["gdbus", "call", "--session", "--dest", "org.a11y.Bus",
                            "--object-path", "/org/a11y/bus", "--method",
                            "org.freedesktop.DBus.Properties.Get", "org.a11y.Status",
                            "IsEnabled"], capture_output=True, text=True, timeout=3)
        return "true" in r.stdout
    except Exception:
        return False


class _Worker:
    """O processo auxiliar, arrancado na primeira utilização e reaproveitado."""

    def __init__(self, python: str = PYTHON_SISTEMA, script: Path = WORKER):
        self.python, self.script = python, script
        self._p: Optional[subprocess.Popen] = None
        self._trava = threading.Lock()

    def _arrancar(self) -> None:
        amb = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        self._p = subprocess.Popen([self.python, "-I", str(self.script)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                   env=amb)

    def pedir(self, pedido: dict):
        with self._trava:
            for tentativa in range(2):
                if self._p is None or self._p.poll() is not None:
                    self._arrancar()
                try:
                    self._p.stdin.write(json.dumps(pedido) + "\n")
                    self._p.stdin.flush()
                    linha = _ler_linha(self._p, PRAZO_S)
                except Exception:
                    linha = None
                if linha:
                    r = json.loads(linha)
                    if not r.get("ok"):
                        raise RuntimeError(r.get("erro", "AT-SPI falhou"))
                    return r.get("r")
                # sem resposta: mata e tenta uma vez de novo
                self.fechar()
            raise RuntimeError("o AT-SPI não respondeu")

    def fechar(self) -> None:
        if self._p is not None:
            try:
                self._p.kill()
            except Exception:
                pass
        self._p = None


def _ler_linha(p: subprocess.Popen, prazo: float) -> Optional[str]:
    resultado: List[str] = []

    def ler():
        resultado.append(p.stdout.readline())

    t = threading.Thread(target=ler, daemon=True)
    t.start()
    t.join(prazo)
    return resultado[0] if resultado else None


_WORKER: Optional[_Worker] = None


def _worker() -> _Worker:
    global _WORKER
    if _WORKER is None:
        _WORKER = _Worker()
    return _WORKER


def disponivel() -> Tuple[bool, str]:
    if not sys.platform.startswith("linux"):
        return False, "o AT-SPI só existe no Linux"
    if not Path(PYTHON_SISTEMA).exists():
        return False, "falta o Python do sistema com o AT-SPI"
    try:
        if _worker().pedir({"op": "ping"}) == "pong":
            return True, ""
    except Exception as exc:
        return False, f"a árvore de acessibilidade não responde ({exc})"
    return False, "a árvore de acessibilidade não responde"


def traduzir(item: dict) -> Optional[Controlo]:
    """Um elemento do processo auxiliar -> Controlo (o vocabulário do uia.py)."""
    papel = str(item.get("papel", ""))
    estados = set(item.get("estados") or ())
    acoes = [str(a).lower() for a in item.get("acoes") or ()]
    tipo = PAPEIS.get(papel)
    if papel == "text":
        tipo = U.CAMPO if "editavel" in estados else U.TEXTO
    if tipo is None:
        return None
    x, y, w, h = (int(v) for v in item.get("retangulo", (0, 0, 0, 0)))
    if w <= 0 or h <= 0:
        return None
    padroes = set()
    if any(a.startswith(("click", "press", "activate", "jump", "open")) for a in acoes):
        padroes.add("invocar")
    if "marcavel" in estados or any(a.startswith("toggle") for a in acoes):
        padroes.add("alternar")
    if "editavel" in estados:
        padroes.add("valor")
    if any(a.startswith("select") for a in acoes):
        padroes.add("selecionar")
    marcado = ("marcado" in estados) if "alternar" in padroes else None
    return Controlo(nome=str(item.get("nome", ""))[:200], tipo=tipo, retangulo=(x, y, w, h),
                    ativado=("ativado" in estados or "sensivel" in estados or not estados),
                    senha=(papel == "password text"), padroes=frozenset(padroes),
                    marcado=marcado, so_leitura=("so_leitura" in estados),
                    _elemento={"caminho": list(item.get("caminho") or [])})


def _hwnd(ident: str) -> int:
    """Um inteiro estável para a janela (o core compara janelas por hwnd)."""
    pid, i, j = (int(v) for v in ident.split(":"))
    return pid * 10000 + i * 100 + j


class LeitorATSPI:
    """A mesma forma que uia.LeitorUIA. Os testes passam `pedir` dublê."""

    def __init__(self, pedir=None, clicar=None):
        self._pedir = pedir or (lambda p: _worker().pedir(p))
        self._clicar = clicar
        self._ids: Dict[int, str] = {}

    def disponivel(self) -> Tuple[bool, str]:
        try:
            if self._pedir({"op": "ping"}) == "pong":
                return True, ""
        except Exception as exc:
            return False, f"a árvore de acessibilidade não responde ({exc})"
        return False, "a árvore de acessibilidade não responde"

    def janela_da_frente(self) -> Optional[JanelaFrente]:
        pid, titulo = 0, ""
        try:
            from adapters import x11

            titulo, _classe, pid = x11.janela_ativa()
        except Exception:
            pass
        try:
            r = self._pedir({"op": "frente", "pid": pid, "titulo": titulo})
        except Exception:
            return None
        if not r:
            return None
        h = _hwnd(r["id"])
        self._ids[h] = r["id"]
        return JanelaFrente(hwnd=h, titulo=str(r.get("titulo") or r.get("app") or ""),
                            classe=str(r.get("app", "")), pid=int(r.get("pid", 0)))

    def _id(self, hwnd: int) -> str:
        if hwnd not in self._ids:
            self.janela_da_frente()
        if hwnd not in self._ids:
            raise RuntimeError("a janela já não existe")
        return self._ids[hwnd]

    def listar(self, hwnd: int) -> List[Controlo]:
        itens = self._pedir({"op": "listar", "id": self._id(hwnd)}) or []
        saida = []
        for item in itens:
            c = traduzir(item)
            if c is not None:
                c._elemento["id"] = self._ids[hwnd]
                saida.append(c)
        return saida

    def textos(self, hwnd: int, tipos=None, maximo: int = 1500):
        r = self._pedir({"op": "textos", "id": self._id(hwnd)}) or {}
        linhas = [tuple(l) for l in (r.get("linhas") or [])][:maximo]
        return linhas, tuple(r.get("janela") or (0, 0, 0, 0))

    # ------------------------------------------------------------- ações
    def _agir(self, c: Controlo, acao: str, texto: str = "") -> None:
        U._barreira(c)
        el = c._elemento or {}
        r = self._pedir({"op": "agir", "id": el.get("id"), "caminho": el.get("caminho", []),
                         "acao": acao, "texto": texto}) or {}
        if r.get("ok"):
            return
        if r.get("erro") == "sem_acao" and acao == "invocar":
            # Sem ação AT-SPI (muitos elementos web): o clique do rato no centro.
            x, y, w, h = c.retangulo
            clicar = self._clicar
            if clicar is None:
                from adapters import x11

                clicar = x11.clicar
            clicar(x + w // 2, y + h // 2)
            return
        raise RuntimeError(r.get("erro") or "a ação falhou")

    def invocar(self, c: Controlo) -> None:
        self._agir(c, "invocar")

    def alternar(self, c: Controlo) -> None:
        self._agir(c, "alternar")

    def selecionar(self, c: Controlo) -> None:
        self._agir(c, "invocar")

    def escrever(self, c: Controlo, texto: str) -> None:
        if U.campo_sensivel(c):
            raise PermissionError("campo de palavra-passe ou de pagamento")
        self._agir(c, "escrever", texto)

    # --------------------------------------------- atalhos do pedido da Fase 1
    def encontrar_elemento(self, nome_ou_papel: str, janela_foco: bool = True
                           ) -> Tuple[Optional[Controlo], str]:
        """(controlo, "") ou (None, motivo). Procura por nome (difuso, como no
        Windows) e, sem nome que case, pelo tipo falado ("campo", "botão")."""
        janela = self.janela_da_frente() if janela_foco else None
        if janela is None:
            return None, NAO_ENCONTRADO
        try:
            controlos = self.listar(janela.hwnd)
        except Exception:
            return None, NAO_ENCONTRADO
        if not controlos:
            return None, (NAO_ENCONTRADO + " Esta janela não publica a árvore de "
                          "acessibilidade; se for o navegador, reinicie-o.")
        candidatos = U.procurar(controlos, nome_ou_papel)
        if candidatos:
            vencedor, _empatados = U.escolher(candidatos)
            return (vencedor or candidatos[0][1]), ""
        alvo = U.normalizar(nome_ou_papel)
        for c in controlos:
            if U.normalizar(c.tipo_falado) in alvo:
                return c, ""
        return None, NAO_ENCONTRADO

    @staticmethod
    def obter_coordenadas(elemento: Controlo) -> Tuple[int, int, int, int]:
        return tuple(elemento.retangulo)


_ACESSIBILIDADE_LIGADA = False


def leitor_padrao():
    """O leitor de interface desta plataforma. No Linux liga a acessibilidade
    da sessão na primeira vez (as apps abertas DEPOIS passam a publicar a
    árvore; o Chrome já aberto só depois de reiniciado)."""
    global _ACESSIBILIDADE_LIGADA
    if sys.platform.startswith("linux"):
        if not _ACESSIBILIDADE_LIGADA:
            _ACESSIBILIDADE_LIGADA = True
            ligar_acessibilidade()
        return LeitorATSPI()
    return U.LeitorUIA()
