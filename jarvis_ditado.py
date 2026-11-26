# -*- coding: utf-8 -*-
"""Ditado por voz: fala em qualquer janela, texto digitado ali.

    python jarvis_ditado.py

Fica escutando. Diga "começar a transcrição" e tudo que você falar é digitado
na janela em foco. Diga "encerrar a transcrição" para voltar a só esperar.

AS FRASES ACIMA NÃO SÃO ARBITRÁRIAS: são as que sobreviveram à medição.
Alimentando o Whisper com áudio real, 8 tentativas de cada:

    começar a transcrição ..... 8/8      Jarvis, transcreva ..... 3/8
    iniciar transcrição ....... 8/8      chega de transcrição ... 4/8
    encerrar a transcrição .... 8/8      Jarvis, pare ........... 0/8

"Jarvis, transcreva" continua funcionando — só não é a aposta melhor. O nome
é palavra inglesa num modelo ouvindo português, e ele o destrói de um jeito
diferente a cada vez: "Aviso e transcreva", "Aviso transqueiva", "A vista é
unsqueva".

POR QUE ELE NÃO USA SpeechRecognition NEM VOSK

Porque este projeto já resolveu reconhecimento de fala em português, e resolveu
apanhando. O `adapters/audio.py` carrega o Whisper na GPU (173 ms por turno
contra ~4 s na CPU), escolhe o microfone por NOME — porque o Windows troca o
padrão sozinho e o PortAudio leva 40 s para desistir de um endpoint morto —,
corta a fala com VAD de verdade e descarta as frases que o Whisper inventa
quando recebe só ruído ("Legendas pela comunidade Amara.org" é a mais famosa).

Escrever isso de novo com outra biblioteca significaria reencontrar cada uma
dessas armadilhas. Este arquivo é a parte nova: gatilho, estado e digitação.

ATALHO DE TECLADO: Ctrl+Alt+D LIGA E DESLIGA, sempre.

O gatilho por voz é conveniência; este é a garantia. Medindo com áudio real,
o Whisper devolveu "Jarvis, transcreva" como "Aviso e transcreva" numa
execução e "Aviso transqueiva" na seguinte — ele erra o nome próprio E o
verbo, de formas diferentes a cada vez. Enquanto ligar por voz falhar você
só repete a frase; mas se DESLIGAR por voz falhar, o assistente segue
digitando tudo que você fala, em qualquer janela. Um desligamento que não
depende de reconhecimento de fala não é luxo, é o mínimo.

O QUE ELE NUNCA FAZ: teclar Enter.

Digitar num campo errado é um aborrecimento. Enter num campo errado envia a
mensagem, executa o comando no terminal, confirma o diálogo. O ditado escreve;
quem decide enviar é você.
"""
from __future__ import annotations

# OpenMP SEM espera ativa (27/10). O Silero VAD (pysilero-vad 3.x, ggml)
# corre ~31 vezes por segundo, e as threads do OpenMP ficavam a girar entre
# quadros: 298% de CPU com o JARVIS parado, o que deixava a busca nos
# documentos 2x mais lenta. Com PASSIVE: 3%, e 0,9 ms por quadro. Tem de
# estar no ambiente ANTES de qualquer biblioteca carregar o OpenMP.
import os as _os

_os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

import argparse
import re
import sys
import time
from typing import Optional

from adapters.audio import MicrophoneStream, SpeechToText, TurnDetector
from adapters.teclado import Teclado
from core.config import load_config

# ---------------------------------------------------------------- gatilhos
#
# O NOME É OPCIONAL, e isso foi decidido medindo, não por preguiça.
#
# Alimentando o Whisper com áudio real das frases de comando, "Jarvis,
# transcreva" voltou como "Aviso e transcreva." e "parar transcrição" como
# "Ará Transcrição." — o nome próprio e o verbo são justamente o que ele mais
# erra, porque "Jarvis" é palavra inglesa num modelo ouvindo português.
#
# Exigir o nome faria o gatilho falhar. Aceitar "aviso" como apelido seria
# pior: "aviso importante para a equipe" ligaria a digitação sozinha. Quem
# carrega o significado aqui é TRANSCREVER/TRANSCRIÇÃO — palavra rara na
# conversa normal e impossível de confundir. O nome, quando vem, é bem-vindo;
# quando o Whisper o destrói, o comando ainda funciona.
# "já viz" e "avisse" saíram do Whisper ouvindo "Jarvis" — o espaço no meio
# é dele, não da pessoa.
NOME = (r"j[áàâa]?rv[ií]?[sz]|jarves|jarvez|darvis|"
        r"j[áa]\s*v[ií][sz]|avisse")

# LIGAR é ESTRITO: um falso positivo começa a digitar no meio do seu texto.
#
# O MODO VERBAL faz o trabalho que o nome não consegue fazer. "Transcreva" é
# imperativo — ninguém diz isso conversando, é uma ordem dirigida a alguém.
# "Transcrever" é infinitivo e aparece em frases comuns: "vou transcrever essa
# entrevista depois". Por isso o imperativo basta sozinho, e o infinitivo só
# vale acompanhado do nome ou de um "começar/iniciar" explícito.
INICIAR = re.compile(
    rf"(?:{NOME})\W{{0,4}}(?:transcrev[ae]r?|transcri[çc][ãa]o)\b"   # com nome
    rf"|\btranscreva\b"                                              # imperativo
    rf"|\b(?:começ[ae]r?|inici[ae]r?|faz(?:er)?)\s+(?:a\s+)?"
    rf"(?:transcrever|transcri[çc][ãa]o)\b",
    re.IGNORECASE,
)

# PARAR é PERMISSIVO, e a assimetria é deliberada.
#
# Os dois erros custam coisas muito diferentes. Um falso "parar" interrompe o
# ditado e você diz "transcreva" de novo — dois segundos. Um "parar" que NÃO
# é reconhecido deixa o assistente digitando tudo que você falar, em qualquer
# janela, sem você conseguir desligá-lo pela voz.
#
# A PALAVRA "transcrição" SOZINHA basta — e isso é seguro por construção.
#
# Esta expressão só é consultada quando o ditado JÁ ESTÁ ATIVO. Fora daí ela
# nunca roda, então não há risco de "a transcrição ficou boa" ligar coisa
# alguma. Ativo, o cálculo se inverte: medindo com áudio real, "parar
# transcrição" acertou 6 de 8 e o verbo foi destruído nas outras duas
# ("Arata", "Para a transição") — mas a palavra "transcrição" sobreviveu em
# todas. Amarrar o desligamento ao verbo é amarrá-lo à parte frágil.
#
# O preço: ditar a palavra "transcrição" encerra o ditado. É um preço barato
# perto de não conseguir desligar.
PARAR = re.compile(
    r"\btrans(?:cri|i)[çc][ãa]o\b|\btranscrever\b"
    r"|\b(?:par(?:ar|e|a)|paragem|encerr(?:ar|e)|[ct]h?[ie]ga|acabou|fim)\b"
    r"[\s,]*(?:a\s+|de\s+|com\s+a\s+)?(?:digitar|escrever)"
    rf"|(?:{NOME})\W{{0,4}}(?:par[ae]|chega|pode\s+parar)\b",
    re.IGNORECASE,
)


# O verbo de comando que precede a palavra "transcrição". Fica no FIM do texto
# ditado quando o casamento começa na palavra seguinte.
RABO_COMANDO = re.compile(
    r"\b(?:par(?:ar|e|a)|paragem|encerr(?:ar|e|ando)|[ct]h?[ie]ga|acabou|fim)\b"
    r"[\s,]*(?:a|de|com\s+a)?[\s,]*$",
    re.IGNORECASE,
)


def _sino(frequencia: int, ms: int) -> None:
    """Aviso sonoro. Falha em silêncio: o log já diz o que aconteceu."""
    try:
        import winsound

        winsound.Beep(frequencia, ms)
    except Exception:
        pass


def anunciar(texto: str, nivel: str = "info") -> None:
    marca = {"info": "·", "ok": "▶", "parou": "■", "erro": "!"}.get(nivel, "·")
    print(f"{time.strftime('%H:%M:%S')} {marca} {texto}", flush=True)


class Ditado:
    """Máquina de dois estados: ESPERANDO o gatilho, ou DIGITANDO."""

    def __init__(self, cfg, teclado: Optional[Teclado] = None,
                 espaco: str = " ") -> None:
        self.cfg = cfg
        self.teclado = teclado or Teclado()
        self.espaco = espaco
        self.ativo = False
        self.digitados = 0

    # ------------------------------------------------------------ decisão
    def processar(self, fala: str) -> Optional[str]:
        """Decide o que fazer com uma fala. Devolve o texto digitado, se houve.

        A ordem importa: PARAR é checado antes de qualquer digitação, senão a
        própria frase "parar transcrição" seria digitada antes de o comando
        surtir efeito — e ficaria no meio do texto do usuário.
        """
        fala = (fala or "").strip()
        if not fala:
            return None

        if self.ativo:
            m = PARAR.search(fala)
            if m:
                # O que veio ANTES do comando ainda é ditado legítimo:
                # "...e é isso. Parar transcrição." digita a primeira parte.
                #
                # A vírgula final some (era só o separador entre o ditado e a
                # ordem); o PONTO fica. Ele é a pontuação da frase que a pessoa
                # ditou, e comê-lo entregava "e é isso" no lugar de "e é isso."
                # O casamento agora começa em "transcrição", então o verbo que
                # veio antes ("parar", "encerrar") ficaria no texto ditado:
                # "primeira frase parar". Este rabo é parte do comando, não da
                # frase da pessoa, e sai junto.
                antes = RABO_COMANDO.sub("", fala[:m.start()])
                antes = antes.rstrip().rstrip(",;")
                digitado = self._digitar(antes) if antes else None
                self.parar()
                return digitado
            return self._digitar(fala)

        m = INICIAR.search(fala)
        if m:
            self.iniciar()
            # Texto DEPOIS do gatilho já é ditado: quem diz "Jarvis,
            # transcreva: bom dia a todos" não quer perder o "bom dia".
            resto = fala[m.end():].strip(" ,.:;")
            return self._digitar(resto) if resto else None
        return None

    # ------------------------------------------------------------- estado
    def iniciar(self) -> None:
        self.ativo = True
        alvo = self.teclado.janela_em_foco() or "(janela sem título)"
        anunciar(f"TRANSCREVENDO -> {alvo[:70]}", "ok")
        anunciar('diga "encerrar a transcrição" — ou tecle Ctrl+Alt+D')
        _sino(880, 120)

    def parar(self) -> None:
        if not self.ativo:
            return
        self.ativo = False
        anunciar(f"parado. {self.digitados} caracteres digitados nesta sessão",
                 "parou")
        _sino(440, 160)

    # ---------------------------------------------------------- digitação
    def _digitar(self, texto: str) -> Optional[str]:
        if not texto:
            return None
        # Espaço ANTES, não depois: assim a frase seguinte encosta na anterior
        # sem deixar um espaço solto pendurado quando o ditado termina.
        saida = (self.espaco if self.digitados else "") + texto
        try:
            self.teclado.digitar(saida)
        except OSError as exc:
            anunciar(str(exc), "erro")
            return None
        self.digitados += len(saida)
        anunciar(f'digitado: "{texto[:60]}"')
        return saida


def escutar(ditado: Ditado, cfg) -> None:
    """Laço principal: microfone -> VAD -> Whisper -> máquina de estados."""
    anunciar("carregando o reconhecimento de fala...")
    stt = SpeechToText(cfg.audio, cfg.paths.models)
    mic = MicrophoneStream(cfg.audio)
    detector = TurnDetector(cfg.audio)

    anunciar(f"microfone: {getattr(mic, 'device_nome', '?')}")
    anunciar('pronto. diga "começar a transcrição" — ou tecle Ctrl+Alt+D')
    anunciar('("Jarvis, transcreva" também liga; aquela é a mais confiável)')
    mic.resume()
    try:
        VK_D = 0x44
        atalho_solto = True
        while True:
            # Sondagem do atalho no MESMO laço do áudio: ele já acorda a cada
            # quadro. `atalho_solto` evita que segurar a tecla por meio segundo
            # ligue e desligue dezenas de vezes.
            if ditado.teclado.atalho_pressionado(VK_D):
                if atalho_solto:
                    atalho_solto = False
                    ditado.parar() if ditado.ativo else ditado.iniciar()
            else:
                atalho_solto = True

            quadro = mic.read(timeout=0.5)
            if quadro is None:
                continue
            audio = detector.process(quadro)
            if audio is None:
                continue
            try:
                fala = stt.transcribe(audio)
            except Exception as exc:
                anunciar(f"falha ao transcrever: {type(exc).__name__}: {exc}",
                         "erro")
                continue
            if not fala:
                continue          # ruído: o filtro anti-alucinação já barrou
            if not ditado.ativo:
                anunciar(f'ouvi: "{fala[:60]}"')
            ditado.processar(fala)
    except KeyboardInterrupt:
        anunciar("encerrando", "parou")
    finally:
        ditado.parar()
        mic.close()


def main() -> int:
    p = argparse.ArgumentParser(description="Ditado por voz do JARVIS")
    p.add_argument("--sem-gatilho", action="store_true",
                   help="já começa transcrevendo, sem esperar 'Jarvis, transcreva'")
    p.add_argument("--espaco", default=" ",
                   help="o que separa as frases (padrão: um espaço)")
    args = p.parse_args()

    if sys.platform != "win32":
        anunciar("este script usa SendInput do Windows", "erro")
        return 2

    cfg = load_config()
    ditado = Ditado(cfg, espaco=args.espaco)
    if args.sem_gatilho:
        ditado.iniciar()
    escutar(ditado, cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
