# -*- coding: utf-8 -*-
"""A decisão do modelo começa ENQUANTO a busca nos documentos corre.

Medido a 27/10 no PC: a busca (e5 + LanceDB + reranker no CPU) custava ~0,7 s
em CADA pergunta, e só depois disso o modelo começava a ler o prompt. Quase
todas as perguntas são de conversa (o acervo tem 3 trechos) e acabam no mesmo
prompt de decisão, montado com a busca vazia. Então ele é montado e mandado
logo: a GPU lê-o enquanto o CPU procura.

  - a busca não achou nada (o normal): usa-se o que o modelo já adiantou;
  - a busca achou contexto: cancela-se, e segue a resposta com os documentos.

Os eventos ficam numa fila, por ordem; quem os consome não vê diferença
nenhuma para `llm.decidir_stream`.
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Callable, Iterator, List, Optional


class DecisaoAdiantada:
    def __init__(self, llm, mensagens: List[dict], msgs_decisao: List[dict],
                 defs: List[dict], stop_flag: Optional[Callable[[], bool]] = None):
        self.mensagens = mensagens          # o prompt de conversa (busca vazia)
        self.msgs_decisao = msgs_decisao
        self.defs = defs
        self._fila: "queue.Queue" = queue.Queue()
        self._cancelada = threading.Event()
        # Marcas de tempo (perf_counter) para o registo do turno: quando o
        # pedido saiu e quando chegou o 1º pedaço do modelo.
        self.t_criada = time.perf_counter()
        self.t_pedido: float = 0.0
        self.t_primeiro: float = 0.0

        def parar() -> bool:
            return self._cancelada.is_set() or bool(stop_flag is not None and stop_flag())

        self._fio = threading.Thread(target=self._correr, args=(llm, parar),
                                     name="decisao-adiantada", daemon=True)
        self._fio.start()

    def _correr(self, llm, parar) -> None:
        try:
            self.t_pedido = time.perf_counter()
            for ev in llm.decidir_stream(self.msgs_decisao, self.defs, stop_flag=parar):
                if self._cancelada.is_set():
                    break
                if not self.t_primeiro:
                    self.t_primeiro = time.perf_counter()
                self._fila.put(("ev", ev))
        except Exception as exc:            # chega a quem consome, como no síncrono
            self._fila.put(("erro", exc))
            return
        self._fila.put(("fim", None))

    @property
    def cancelada(self) -> bool:
        return self._cancelada.is_set()

    def cancelar(self) -> None:
        self._cancelada.set()

    def eventos(self) -> Iterator[dict]:
        """Os eventos de `decidir_stream`, pela ordem. Fechar = cancelar."""
        try:
            while True:
                tipo, valor = self._fila.get()
                if tipo == "fim":
                    return
                if tipo == "erro":
                    raise valor
                yield valor
        finally:
            self.cancelar()
