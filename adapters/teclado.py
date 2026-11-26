# -*- coding: utf-8 -*-
"""Digitação sintética no Windows, para a janela que estiver em foco.

POR QUE ctypes E NÃO pyautogui/pynput

Porque o texto é PORTUGUÊS. O `pyautogui` digita por código de tecla (scancode)
e depende do layout do teclado: "ç", "ã" e "õ" saem errados ou simplesmente
não saem em teclado que não seja ABNT. O `SendInput` com a bandeira
KEYEVENTF_UNICODE manda o CARACTERE, não a tecla — funciona igual em qualquer
layout, e é o mesmo caminho que o Windows usa para colar texto.

De quebra evita uma dependência: o projeto já resolve janelas com ctypes puro
(adapters/janelas.py), e este arquivo tem quarenta linhas.

O QUE ESTE MÓDULO DELIBERADAMENTE NÃO FAZ: teclar Enter.

Digitar texto e apertar Enter são duas coisas muito diferentes quando você não
sabe qual janela está em foco. Texto errado numa janela errada é um
aborrecimento; Enter numa janela errada envia a mensagem, executa o comando no
terminal, confirma o diálogo. A fronteira fica aqui, e mover ela é decisão de
quem usa — não deste módulo.
"""
from __future__ import annotations

import ctypes
import re
import sys
import time
from ctypes import wintypes
from typing import Optional

INPUT_KEYBOARD = 1
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_KEYUP = 0x0002


# ULONG_PTR: 8 bytes em x64, 4 em x86. Errar isto desalinha a struct inteira.
ULONG_PTR = wintypes.WPARAM

# CARACTERES DE CONTROLE NUNCA SÃO DIGITADOS. O docstring acima promete "não
# tecla Enter" — mas com KEYEVENTF_UNICODE um CR dentro do TEXTO chega à
# janela como WM_CHAR 13, que o terminal trata exatamente como Enter. A
# promessa só valia enquanto ninguém mandasse uma quebra de linha; um pedido
# pelo celular ou um texto colado manda. Tab, Esc e Backspace idem.
CONTROLE = re.compile(r"[\x00-\x1f\x7f]")
# O mesmo, poupando a quebra de linha (só para colar; ver `digitar`).
CONTROLE_SEM_QUEBRA = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")

# Janelas onde o ditado se recusa a digitar. Mesmo sem Enter, texto numa
# linha de comando fica À ESPERA de um Enter — o próximo que alguém apertar,
# por qualquer motivo, executa o que foi ditado.
CLASSES_TERMINAL = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS",
                    "PseudoConsoleWindow", "mintty", "VirtualConsoleClass")


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _MOUSEINPUT(ctypes.Structure):
    """Não usamos o mouse — mas a união PRECISA dele para ter o tamanho certo.

    O MOUSEINPUT é o maior membro da união INPUT (32 bytes em x64, contra 24
    do KEYBDINPUT). Declarar a união só com o teclado dá sizeof(INPUT) = 32 em
    vez de 40, e o SendInput recusa TODOS os eventos com ERROR_INVALID_PARAMETER
    (87) — sem digitar nada e sem exceção nenhuma do lado do Python.
    """
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


# Confere na importação, não na primeira digitação. O sintoma do tamanho
# errado é "não acontece nada", que é péssimo de diagnosticar em produção.
_ESPERADO = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
# `ctypes.wintypes` usa os tipos nativos do host quando importado em Linux
# (por exemplo, LONG pode ter 8 bytes). A estrutura só é usada pelo SendInput
# no Windows; deixar o módulo importável permite que os outros comandos e
# testes do JARVIS corram em Linux, onde o ditado por teclado não está ativo.
if sys.platform == "win32":
    assert ctypes.sizeof(_INPUT) == _ESPERADO, (
        f"INPUT tem {ctypes.sizeof(_INPUT)} bytes, esperado {_ESPERADO}"
    )


def _evento(unidade: int, solta: bool) -> _INPUT:
    bandeiras = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if solta else 0)
    return _INPUT(type=INPUT_KEYBOARD,
                  u=_INPUTUNION(ki=_KEYBDINPUT(wVk=0, wScan=unidade,
                                               dwFlags=bandeiras, time=0,
                                               dwExtraInfo=0)))


class Teclado:
    """Digita texto na janela em foco. Windows (SendInput) e Linux/X11 (XTest)."""

    # Na classe e não só no __init__: os testes constroem-no com __new__.
    x11 = None

    def __init__(self, pausa_s: float = 0.0, max_por_lote: int = 200) -> None:
        # Permite instanciar o adapter em testes com dublês no Linux. Os
        # métodos reais continuam dependentes da API Win32.
        self.user32 = (ctypes.WinDLL("user32", use_last_error=True)
                       if sys.platform == "win32" else None)
        # Linux/X11 (25/11): as mesmas operações pelo XTest (adapters/x11.py).
        # "Colar" passa a ser escrever: o Ctrl+V no X exige um processo dono
        # da área de transferência, e escrever dá o mesmo texto, exato.
        self.x11 = None
        if self.user32 is None and sys.platform.startswith("linux"):
            from adapters import x11 as _x11

            if _x11.disponivel():
                self.x11 = _x11
        # Pausa entre teclas do plano B (sem colar). Zero = PAUSA_LENTA_S.
        self.pausa_s = pausa_s
        self.max_por_lote = max_por_lote

    def digitar(self, texto: str, quebras: bool = False) -> int:
        """Digita o texto. Devolve quantos caracteres foram enviados.

        Emoji e outros caracteres fora do plano básico viram PAR de unidades
        UTF-16 (substitutos). Enviar só uma metade produz lixo na tela, então
        a codificação é feita em utf-16-le e cada unidade vira um evento.

        `quebras=True` (o ditado polido: "nova linha", tópicos) deixa passar
        as quebras de linha — mas SÓ coladas. Colar uma quebra insere texto;
        teclá-la (plano B, abaixo) seria Enter, e por isso lá ela vira espaço.
        Os terminais continuam recusados antes de tudo.
        """
        texto = texto or ""
        if quebras:
            texto = texto.replace("\r\n", "\n").replace("\r", "\n")
            texto = CONTROLE_SEM_QUEBRA.sub(" ", texto)
        else:
            texto = CONTROLE.sub(" ", texto)
        if not texto:
            return 0
        if self.foco_e_terminal():
            raise RuntimeError("não digito em janelas de terminal; ponha o "
                               "foco noutro programa e continue a ditar")
        self._exigir_campo()
        if pc_bloqueado():
            # Com o ecrã bloqueado o Windows recusa as teclas sintéticas, e o
            # erro do SendInput ("administrador?") despistava quem dita pela
            # Siri, longe do PC.
            raise RuntimeError("o PC está bloqueado; desbloqueie o ecrã para "
                               "eu poder escrever")
        # COLAR, NÃO TECLAR. Medido no Bloco de notas do Windows 11 (01/10):
        # "abc def ghi olá teste" saiu "abc eeeeeeeeeeeeeeeee", e um ditado
        # inteiro saiu "olá" + 108 espaços. Com KEYEVENTF_UNICODE o caractere
        # é lido quando a janela PROCESSA a tecla, não quando ela é enviada;
        # o Bloco de notas pára a cada palavra (corretor) e as teclas que
        # esperam na fila saem todas com a letra errada. Nenhum ritmo rápido
        # foi fiável — nem palavra a palavra com pausa. Colar entrega o texto
        # inteiro de uma vez, exato, em qualquer programa.
        # CRLF ao colar: os controlos antigos do Windows (e o Word) só
        # mudam de linha com o par.
        if self._colar(texto.replace("\n", "\r\n") if quebras else texto):
            return len(texto)
        # Sem colar (a área de transferência tem uma imagem ou ficheiros, que
        # não sabemos repor): tecla a tecla, devagar — 20 ms por caractere
        # foi o ritmo que o Bloco de notas aguentou sem trocar letras.
        texto = CONTROLE.sub(" ", texto)
        for caractere in texto:
            self._enviar(caractere)
            time.sleep(self.pausa_s or PAUSA_LENTA_S)
        return len(texto)

    def colar_texto(self, texto: str) -> int:
        """Cola um texto com PARÁGRAFOS (o rascunho do modo escrever).

        `digitar` troca as quebras de linha por espaços — teclá-las seria
        Enter. COLADAS não são: o Ctrl+V entrega o texto inteiro à caixa, e
        Word, Gmail e WhatsApp põem as linhas sem enviar nada. O terminal,
        onde colar uma linha a executa, continua recusado.
        """
        if self.user32 is None and self.x11 is None:
            raise RuntimeError("colagem no teclado só está disponível no Windows")
        texto = (texto or "").replace("\r\n", "\n").replace("\r", "\n")
        # Fora as quebras de linha, nenhum caractere de controlo (um Tab
        # saltaria de campo num formulário).
        texto = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", texto).strip()
        if not texto:
            return 0
        if self.foco_e_terminal():
            raise RuntimeError("não colo texto em janelas de terminal")
        self._exigir_campo()
        if pc_bloqueado():
            raise RuntimeError("o PC está bloqueado; desbloqueie o ecrã para "
                               "eu poder escrever")
        if self._colar(texto.replace("\n", "\r\n")):
            return len(texto)
        # Sem poder repor a área de transferência: tecla a tecla, sem as
        # quebras de linha (ver `digitar`).
        return self.digitar(texto)

    def _exigir_campo(self) -> None:
        """Linux: sem janela ativa, ou com o foco na área de trabalho/painel,
        não há caixa de texto — e as teclas iam para o vazio (ou disparavam
        atalhos do ambiente de trabalho). No Windows o SendInput não sabe
        isto e a verificação não existe."""
        if self.x11 is None:
            return
        _titulo, classe, _pid = self.x11.janela_ativa()
        if self.x11.classe_sem_texto(classe):
            raise RuntimeError("não encontrei um campo de texto ativo: clique "
                               "na caixa onde quer o texto e repita")

    def _colar(self, texto: str) -> bool:
        """Cola `texto` com Ctrl+V e devolve a área de transferência como
        estava. False quando não dá para a repor — então nem se toca nela."""
        if self.x11 is not None:
            self.x11.digitar(texto.replace("\r\n", "\n"))
            return True
        antes = _ler_texto_da_area()
        if antes is None:
            return False
        if not _escrever_na_area(texto):
            return False
        marca = _user32.GetClipboardSequenceNumber()
        self._ctrl_v()
        # A janela lê a área quando processa o Ctrl+V, não quando o enviamos.
        # Repor cedo demais colaria o que lá estava antes.
        time.sleep(ESPERA_COLAR_S)
        if _user32.GetClipboardSequenceNumber() == marca:
            _escrever_na_area(antes)
        return True

    # ------------------------------------------- reescrever a seleção
    def copiar_selecao(self) -> Optional[str]:
        """O texto selecionado na janela em foco, pela via do Ctrl+C.

        "" quando não há seleção; None quando a área de transferência tem
        algo que não sabemos repor (imagem, ficheiros) — então nem se lhe
        toca. Em qualquer caso a área volta a ter o que tinha antes: quem
        pediu "torna isto mais curto" não pediu para perder o que copiou.

        Como se sabe que não havia seleção: a área é esvaziada antes do
        Ctrl+C e o número de sequência dela não muda — o programa não copiou
        nada.
        """
        if self.foco_e_terminal():
            # No terminal, Ctrl+C não copia: INTERROMPE o que está a correr.
            raise RuntimeError("não copio de janelas de terminal")
        if pc_bloqueado():
            raise RuntimeError("o PC está bloqueado")
        if self.x11 is not None:
            return _copiar_selecao_x11(self)
        antes = _ler_texto_da_area()
        if antes is None:
            return None
        if not _escrever_na_area(""):
            return None
        marca = _user32.GetClipboardSequenceNumber()
        try:
            self._ctrl_c()
            fim = time.time() + ESPERA_COPIAR_S
            while time.time() < fim and _user32.GetClipboardSequenceNumber() == marca:
                time.sleep(0.03)
            if _user32.GetClipboardSequenceNumber() == marca:
                return ""
            time.sleep(0.05)          # o programa pode pôr vários formatos seguidos
            return _ler_texto_da_area() or ""
        finally:
            _escrever_na_area(antes)

    def substituir_selecao(self, texto: str) -> bool:
        """Cola `texto` por cima da seleção (core/reescrever.py).

        Como `colar_texto`, mantém as quebras de linha — coladas não são
        Enter. Mas ao contrário dele NÃO apara o texto nem cai para teclar:
        a seleção de um parágrafo inteiro leva a quebra de linha do fim, e
        tirá-la colava o parágrafo seguinte a este; e teclar sem as quebras
        estragaria um texto em tópicos. Sem poder colar, devolve False e o
        texto do dono fica como estava.
        """
        texto = (texto or "").replace("\r\n", "\n").replace("\r", "\n")
        texto = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", texto)
        if not texto.strip():
            return False
        if self.foco_e_terminal():
            raise RuntimeError("não colo em janelas de terminal")
        if pc_bloqueado():
            raise RuntimeError("o PC está bloqueado")
        return self._colar(texto.replace("\n", "\r\n"))

    def _ctrl_c(self) -> None:
        self._atalho_ctrl(VK_C)

    def _ctrl_v(self) -> None:
        self._atalho_ctrl(VK_V)

    def _atalho_ctrl(self, vk: int) -> None:
        if self.x11 is not None:
            self.x11.teclar_vks((VK_CONTROL, vk))
            return
        eventos = (_INPUT * 4)(
            _tecla(VK_CONTROL, False), _tecla(vk, False),
            _tecla(vk, True), _tecla(VK_CONTROL, True))
        enviados = self.user32.SendInput(4, eventos, ctypes.sizeof(_INPUT))
        if enviados != 4:
            codigo = ctypes.get_last_error()
            raise OSError(f"o Windows aceitou {enviados} de 4 eventos (erro "
                          f"{codigo}): a janela em foco roda como administrador?"
                          if codigo == 5 else
                          f"o Windows aceitou {enviados} de 4 eventos (erro {codigo})")

    def _enviar(self, texto: str) -> None:
        """Manda um pedaço numa única chamada ao SendInput."""
        if getattr(self, "x11", None) is not None:
            self.x11.digitar(texto)
            return
        if getattr(self, "user32", None) is None:
            raise RuntimeError("digitação no teclado só está disponível no Windows")
        eventos = []
        for unidade in _unidades(texto):
            eventos.append(_evento(unidade, solta=False))
            eventos.append(_evento(unidade, solta=True))
        if not eventos:
            return
        vetor = (_INPUT * len(eventos))(*eventos)
        enviados = self.user32.SendInput(len(eventos), vetor,
                                         ctypes.sizeof(_INPUT))
        if enviados != len(eventos):
            # Sem esta checagem o texto sumia sem erro nenhum: o SendInput
            # devolve uma CONTAGEM, não levanta exceção. O código do erro
            # separa as duas causas reais, que pedem ações opostas.
            codigo = ctypes.get_last_error()
            causa = {
                5: "a janela em foco roda como administrador e o Windows "
                   "recusa entrada de um processo comum",
                87: "parâmetro inválido — a struct INPUT está com o tamanho "
                    "errado para esta arquitetura",
            }.get(codigo, "causa desconhecida")
            raise OSError(
                f"o Windows aceitou {enviados} de {len(eventos)} eventos "
                f"(erro {codigo}): {causa}")

    def atalho_pressionado(self, tecla: int, ctrl: bool = True,
                           alt: bool = True) -> bool:
        """Ctrl+Alt+<tecla> está pressionado AGORA?

        Lido por sondagem em vez de RegisterHotKey de propósito: RegisterHotKey
        exige um laço de mensagens do Windows, e o laço desta ferramenta é o do
        áudio, que já roda a cada 32 ms. Sondar ali sai de graça e não
        acrescenta thread nem dependência.
        """
        VK_CONTROL, VK_MENU = 0x11, 0x12
        def baixo(vk: int) -> bool:
            if self.x11 is not None:
                return self.x11.tecla_em_baixo(vk)
            return bool(self.user32.GetAsyncKeyState(vk) & 0x8000)
        if ctrl and not baixo(VK_CONTROL):
            return False
        if alt and not baixo(VK_MENU):
            return False
        return baixo(tecla)

    def foco_e_terminal(self) -> bool:
        if getattr(self, "x11", None) is not None:
            return self.x11.classe_e_terminal(self.x11.janela_ativa()[1])
        try:
            jan = self.user32.GetForegroundWindow()
            buf = ctypes.create_unicode_buffer(256)
            self.user32.GetClassNameW(jan, buf, 256)
            return buf.value in CLASSES_TERMINAL
        except Exception:
            return False

    def janela_em_foco(self) -> str:
        """Título da janela que vai receber o texto. Para o log e para o alerta."""
        if getattr(self, "x11", None) is not None:
            return self.x11.janela_ativa()[0]
        try:
            jan = self.user32.GetForegroundWindow()
            n = self.user32.GetWindowTextLengthW(jan)
            buf = ctypes.create_unicode_buffer(n + 1)
            self.user32.GetWindowTextW(jan, buf, n + 1)
            return buf.value
        except Exception:
            return ""


# --------------------------------------------------- área de transferência
VK_CONTROL, VK_V, VK_C = 0x11, 0x56, 0x43
# Quanto esperar que o programa ponha a seleção na área depois do Ctrl+C.
ESPERA_COPIAR_S = 0.8
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
# Quanto esperar entre o Ctrl+V e repor a área. A janela lê a área quando
# processa a tecla; o Bloco de notas leva poucos ms, mas um programa ocupado
# pode levar mais. Meio segundo por frase ditada não se nota.
ESPERA_COLAR_S = 0.5
# Ritmo do plano B (tecla a tecla), quando não se pode usar a área.
PAUSA_LENTA_S = 0.02
# Formatos que acompanham texto copiado e que perder não estraga nada (a
# formatação de uma cópia do Chrome). Se a área tiver outra coisa SEM texto —
# uma imagem, ficheiros do Explorador —, não há como repor: não se toca nela.
_TEXTO = {1, 7, 13, 16}

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32.GetClipboardData.restype = wintypes.HANDLE
    _user32.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.EnumClipboardFormats.argtypes = (wintypes.UINT,)
    _user32.EnumClipboardFormats.restype = wintypes.UINT
    _user32.OpenClipboard.argtypes = (wintypes.HWND,)
    _user32.RegisterClipboardFormatW.argtypes = (wintypes.LPCWSTR,)
    _user32.RegisterClipboardFormatW.restype = wintypes.UINT
    _kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    _kernel32.GlobalFree.argtypes = (wintypes.HGLOBAL,)
else:  # pragma: no cover - o ditado é só Windows; isto é para importar
    _user32 = _kernel32 = None


def _copiar_selecao_x11(teclado) -> Optional[str]:
    """Linux: Ctrl+C e lê a CLIPBOARD por um Tk de vida curta (num processo
    à parte: o Tk não pode nascer numa thread do servidor). A área não é
    reposta — no X ela é de quem a copiou, e o próprio Ctrl+C já a trocou,
    como faria um Ctrl+C à mão."""
    import os
    import subprocess

    def ler() -> Optional[str]:
        amb = os.environ.copy()
        tk = os.path.expanduser("~/.local/tk-8.6.16/lib/tk8.6")
        if os.path.isdir(tk):
            amb.setdefault("TK_LIBRARY", tk)
        try:
            r = subprocess.run(
                [sys.executable, "-c",
                 "import tkinter as t\nr=t.Tk();r.withdraw()\n"
                 "try:\n print(r.clipboard_get(),end='')\n"
                 "except Exception:\n pass"],
                capture_output=True, text=True, timeout=3, env=amb)
            return r.stdout
        except Exception:
            return None

    antes = ler()
    teclado._ctrl_c()
    fim = time.time() + ESPERA_COPIAR_S
    depois = antes
    while time.time() < fim:
        time.sleep(0.1)
        depois = ler()
        if depois != antes:
            break
    if depois is None:
        return None
    return "" if depois == antes else depois


def pc_bloqueado() -> bool:
    """O ecrã de bloqueio está ativo? (a área de trabalho de entrada deixa de
    ser a "Default" do utilizador)."""
    if _user32 is None:
        return False
    try:
        _user32.OpenInputDesktop.restype = wintypes.HANDLE
        desk = _user32.OpenInputDesktop(0, False, 0x0100)   # DESKTOP_READOBJECTS
        if not desk:
            return True                  # sem acesso à área de entrada: bloqueado
        try:
            nome = ctypes.create_unicode_buffer(64)
            precisa = wintypes.DWORD()
            _user32.GetUserObjectInformationW(desk, 2, nome, ctypes.sizeof(nome),
                                              ctypes.byref(precisa))
            return nome.value.lower() != "default"
        finally:
            _user32.CloseDesktop(desk)
    except Exception:
        return False


def _abrir_area() -> bool:
    """Outro programa pode estar com a área aberta nesse instante."""
    for _ in range(10):
        if _user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def _ler_texto_da_area() -> Optional[str]:
    """O texto que lá está ("" se vazia), ou None se não dá para o repor."""
    if _user32 is None or not _abrir_area():
        return None
    try:
        formatos, f = set(), 0
        while True:
            f = _user32.EnumClipboardFormats(f)
            if not f:
                break
            formatos.add(f)
        if not formatos:
            return ""
        if CF_UNICODETEXT not in formatos:
            return None if formatos - _TEXTO else ""
        h = _user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = _kernel32.GlobalLock(h)
        if not p:
            return None
        try:
            return ctypes.wstring_at(p)
        finally:
            _kernel32.GlobalUnlock(h)
    finally:
        _user32.CloseClipboard()


def _escrever_na_area(texto: str) -> bool:
    """Põe `texto` na área, FORA do histórico (Win+V) e da nuvem: o ditado não
    tem de ficar guardado, nem o texto do utilizador duplicado ao repor."""
    if _user32 is None or not _abrir_area():
        return False
    try:
        _user32.EmptyClipboard()
        if not texto:
            return True
        dados = ctypes.create_unicode_buffer(texto)
        h = _kernel32.GlobalAlloc(GMEM_MOVEABLE, ctypes.sizeof(dados))
        if not h:
            return False
        p = _kernel32.GlobalLock(h)
        ctypes.memmove(p, dados, ctypes.sizeof(dados))
        _kernel32.GlobalUnlock(h)
        if not _user32.SetClipboardData(CF_UNICODETEXT, h):
            _kernel32.GlobalFree(h)
            return False
        for nome in ("ExcludeClipboardContentFromMonitorProcessing",
                     "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard"):
            zero = _kernel32.GlobalAlloc(GMEM_MOVEABLE, 4)
            if zero:
                q = _kernel32.GlobalLock(zero)
                ctypes.memset(q, 0, 4)
                _kernel32.GlobalUnlock(zero)
                if not _user32.SetClipboardData(
                        _user32.RegisterClipboardFormatW(nome), zero):
                    _kernel32.GlobalFree(zero)
        return True
    finally:
        _user32.CloseClipboard()


def _tecla(vk: int, solta: bool) -> _INPUT:
    """Tecla VIRTUAL (não unicode): o Ctrl+V tem de ser o atalho a sério."""
    return _INPUT(type=INPUT_KEYBOARD,
                  u=_INPUTUNION(ki=_KEYBDINPUT(wVk=vk, wScan=0,
                                               dwFlags=KEYEVENTF_KEYUP if solta else 0,
                                               time=0, dwExtraInfo=0)))


def _pedacos(texto: str, tamanho: int):
    """Fatia o texto para o vetor de eventos não crescer sem limite."""
    if tamanho <= 0:
        yield texto
        return
    for i in range(0, len(texto), tamanho):
        yield texto[i:i + tamanho]


def _unidades(texto: str):
    """Cada caractere vira uma ou duas unidades UTF-16."""
    dados = texto.encode("utf-16-le")
    for i in range(0, len(dados), 2):
        yield int.from_bytes(dados[i:i + 2], "little")
