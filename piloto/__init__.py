# -*- coding: utf-8 -*-
"""Piloto automático por visão para jogos de corrida (27/10: "tudo isso para
ele dirigir sozinho").

  vision_pipeline.py   captura a janela do jogo e encontra a estrada
  driving_logic.py     da estrada vista → volante, acelerador, drift
  input_controller.py  volante/acelerador → teclas (SendInput por scan code)
  voice_control.py     o JARVIS liga/desliga o piloto (processo à parte)
  main.py              o laço: captura → visão → decisão → teclas

Corre num PROCESSO à parte (python -m piloto.main): 30-60 análises por
segundo em numpy não podem disputar o GIL com o Whisper do loop de voz.
Sem OpenCV de propósito: as DLLs nativas não assinadas são as que o Smart
App Control bloqueia (ver o pyarrow no requirements.txt); o mss é Python
puro e o numpy já cá estava.
"""
