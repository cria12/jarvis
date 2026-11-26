# -*- coding: utf-8 -*-
"""Fábrica de provedores de LLM.

Hoje só existe um provedor — o Ollama — e é por escolha, não por falta de
tempo: o pilar do projeto é soberania de dados, sem chamada a API paga. Esta
fábrica não está aqui para abrir a porta ao OpenAI; está aqui porque "qual
modelo está rodando" virou uma decisão com regras (variável de ambiente,
modelo de reserva, modelo que raciocina), e essas regras precisavam de um
lugar próprio em vez de crescerem dentro do orquestrador.

Trocar de modelo, na prática:

    # no .env, ou no ambiente da sessão
    OLLAMA_MODEL=deepseek-r1:7b

    # ou no config.yaml
    llm:
      model: deepseek-r1:7b
      modelo_reserva: qwen3:8b
"""
from __future__ import annotations

from typing import List

from adapters.llm_ollama import OllamaLLM
from core.config import Config, LLMCfg

PROVEDORES = {"ollama": OllamaLLM}


def criar_llm(cfg: Config | LLMCfg, verificar: bool = True):
    """Instancia o provedor declarado no config.

    Um provedor desconhecido NÃO cai em silêncio para o padrão: escrever
    `provider: openai` e receber um Ollama seria pior que o erro — você
    acharia que a troca funcionou.
    """
    llm_cfg = cfg.llm if isinstance(cfg, Config) else cfg
    nome = (llm_cfg.provider or "ollama").strip().lower()
    classe = PROVEDORES.get(nome)
    if classe is None:
        raise ValueError(
            f"provedor de LLM desconhecido: '{llm_cfg.provider}'. "
            f"Disponíveis: {', '.join(sorted(PROVEDORES))}"
        )
    return classe(llm_cfg, verificar=verificar)


def diagnostico(llm) -> dict:
    """Estado do provedor, para o painel e para o /api/saude."""
    return {
        "provedor": getattr(llm.cfg, "provider", "ollama"),
        "host": getattr(llm.cfg, "host", ""),
        "modelo_pedido": getattr(llm.cfg, "model", ""),
        "modelo_em_uso": getattr(llm, "model", ""),
        "raciocina": bool(getattr(llm, "raciocina", False)),
        "disponivel": bool(getattr(llm, "disponivel", True)),
        # Recusa de plano/chave (Ollama Cloud): o modelo aparece em
        # "instalados", e mesmo assim nenhuma pergunta passa.
        "recusado": getattr(llm, "recusado", False) is True,
        "aviso": getattr(llm, "aviso", ""),
        "instalados": _instalados(llm),
    }


def _instalados(llm) -> List[str]:
    try:
        return llm.modelos()
    except Exception:
        return []
