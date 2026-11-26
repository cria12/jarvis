# -*- coding: utf-8 -*-
"""Mede o JARVIS como a Siri o usa: `python scripts/medir_siri.py`.

Corre no próprio servidor (pelo localhost, que dispensa o token) e faz
perguntas com os mesmos parâmetros do Atalho: rapido=true, limite_s=8. Existe
para a consola web do Easypanel, que congela quando se cola um bloco longo.
"""
import json
import sys
import time
import urllib.request

PERGUNTAS = sys.argv[1:] or [
    "que horas são?", "oi, tudo bem?", "quem sou eu?",
    "qual a capital da Itália?", "quem foi Albert Einstein?",
    "me dá uma dica para dormir melhor",
]

ok_total = 0
for pergunta in PERGUNTAS:
    corpo = json.dumps({"texto": pergunta, "falar": False, "rapido": True,
                        "limite_s": 8}).encode()
    pedido = urllib.request.Request("http://127.0.0.1:8765/api/falar", data=corpo,
                                    headers={"Content-Type": "application/json"})
    t0 = time.time()
    resposta = json.load(urllib.request.urlopen(pedido, timeout=60))
    ok_total += bool(resposta.get("ok"))
    print(f"{time.time() - t0:5.1f}s {'OK ' if resposta.get('ok') else 'CORTADA'} "
          f"{pergunta!r} -> {resposta.get('texto', '')[:80]!r}", flush=True)
print(f"\n{ok_total} de {len(PERGUNTAS)} completas dentro dos 8 s")
