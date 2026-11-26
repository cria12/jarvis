# -*- coding: utf-8 -*-
"""Plugin de exemplo: que horas são, que dia é hoje.

Serve de modelo para os seus. É de propósito a coisa mais simples possível —
o valor dele é mostrar o contrato inteiro em vinte linhas legíveis.
"""
import time

NOME = "que_horas_sao"
DESCRICAO = ("Diz a hora e a data atuais do computador. Use quando "
             "perguntarem as horas, o dia ou a data de hoje.")
CAPACIDADE = "ler_documentos"      # só lê o relógio: nível leitura
PARAMETROS = {}

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
        "sexta-feira", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]


def executar(argumentos: dict) -> dict:
    ag = time.localtime()
    # Escrito por extenso porque a resposta será FALADA: "14:05" o TTS lê
    # como "quatorze dois pontos zero cinco".
    texto = (f"São {ag.tm_hour} horas e {ag.tm_min} minutos, "
             f"{DIAS[ag.tm_wday]}, {ag.tm_mday} de {MESES[ag.tm_mon - 1]} "
             f"de {ag.tm_year}.")
    return {"ok": True, "texto": texto}
