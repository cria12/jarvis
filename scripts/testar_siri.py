"""Bateria completa como a Siri: corre na consola da VPS (ou no PC).

    python scripts/testar_siri.py           # tudo
    python scripts/testar_siri.py conversa  # só um grupo

Cada pedido vai a http://127.0.0.1:8765/api/falar com o mesmo corpo do atalho
(falar=false, rapido=true, limite_s=8). Na VPS, com a ponte ligada, quem
responde é o PC — é exatamente o caminho da Siri.

Não manda mensagens a ninguém (a do WhatsApp é cancelada na confirmação) e
o ditado escreve só no Bloco de notas que ele próprio abre.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

URL = "http://127.0.0.1:8765"
LIMITE_SIRI = 8.0

GRUPOS = {
    "basico": ["que horas são?", "que dia é amanhã?", "quanto é 15% de 240?",
               "quanto é 37 vezes 12?"],
    "conversa": ["como vai você poderia me dizer quem foi que pintou a Mona Lisa",
                 "qual a capital da França?", "e a de Portugal?",
                 "quem dirigiu o Jurassic Park?", "o que você sabe sobre mim?"],
    "pc": ["procura pdf desta semana", "abre a calculadora", "a TV está ligada?",
           "pesquisa a previsão do tempo para amanhã em Lisboa"],
    "longa": ["me explica em detalhe como funciona um motor de carro", "e então?"],
    "mensagem": ["Jarvis, mensagem para Tiago", "o que acaba em 715",
                 "isto é só um teste", "não"],
    "ditado": ["Jarvis, modo ditado", "Teste do ditado pela Siri.", "parar ditado"],
    "lembrete": ["me lembra daqui a 30 minutos de testar o Jarvis"],
}


def falar(texto: str) -> tuple:
    corpo = json.dumps({"texto": texto, "falar": False, "rapido": True,
                        "limite_s": LIMITE_SIRI}).encode("utf-8")
    req = urllib.request.Request(URL + "/api/falar", data=corpo, method="POST",
                                 headers={"content-type": "application/json"})
    t0 = time.time()
    try:
        r = json.loads(urllib.request.urlopen(req, timeout=40).read())
    except Exception as exc:
        return time.time() - t0, False, f"ERRO {type(exc).__name__}: {exc}"
    return time.time() - t0, bool(r.get("ok")), str(r.get("texto") or "")


def ponte() -> str:
    try:
        r = json.loads(urllib.request.urlopen(URL + "/api/ponte", timeout=5).read())
        return "LIGADA (responde o PC)" if r.get("ligada") else "desligada (responde a VPS)"
    except Exception:
        return "?"


def main(nomes) -> None:
    print(f"ponte: {ponte()}")
    falhas = 0
    for nome in nomes or GRUPOS:
        print(f"\n== {nome}")
        for texto in GRUPOS[nome]:
            dt, ok, resposta = falar(texto)
            bom = ok and dt <= LIMITE_SIRI + 0.5 and resposta
            falhas += 0 if bom else 1
            print(f"{'OK ' if bom else '!! '}{dt:4.1f}s {texto!r}\n      -> {resposta[:150]!r}")
    print(f"\n{falhas} com problema")


if __name__ == "__main__":
    main(sys.argv[1:])
