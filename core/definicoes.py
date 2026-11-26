"""Definições do painel: o que se pode mudar sem abrir o config.yaml.

    GET  /api/definicoes   valores em uso, o que cada campo aceita, e o que
                           está a sobrepor o config.yaml
    POST /api/definicoes   {"mudar": {secao: {campo: valor}}, "repor": ["secao.campo"]}

ONDE SE GRAVA: data/definicoes.yaml, POR CIMA do config.yaml
Escolha consciente, contra a alternativa de editar o config.yaml no sítio:

  - o config.yaml está no git e é editado à mão (e por outros ramos). Um
    painel a reescrevê-lo enchia o `git status` de mudanças que ninguém fez
    no editor, e cada merge passava a ter conflitos com as cores da pílula;
  - na VPS o config.yaml vem dentro da imagem e cada deploy repõe-no; só a
    pasta data/ é um volume. Uma definição gravada no config.yaml da VPS
    perdia-se no deploy seguinte, sem aviso;
  - preservar os comentários é a parte difícil: o config.yaml tem comentários
    na mesma linha, mapas em linha (`snippets: {}`) e blocos comentados. Um
    editor de linhas que acerta nos casos de hoje parte no primeiro estilo
    novo — e parte o ficheiro que impede o JARVIS de arrancar.

O preço de duas fontes é o "por que é que o meu config.yaml é ignorado?". Para
não ser uma armadilha: a precedência é declarada (ambiente > definições >
config.yaml), o painel marca cada campo sobreposto e tem "repor" (que tira a
chave do ficheiro), a verificação do sistema conta-os, e `load_config` regista
em `cfg.definicoes_aplicadas` o que veio daqui.

LISTA FECHADA
Só os campos de CAMPOS se mudam por aqui — nem pela API, nem à mão no
ficheiro de sobreposição. Os comandos nomeados, as ferramentas e a segurança
ficam no config.yaml: um painel que pudesse escrever `ferramentas.comandos`
seria uma forma de pôr o JARVIS a correr um executável qualquer.

UM VALOR MAU NÃO IMPEDE O ARRANQUE
Cada campo do ficheiro é validado sozinho ao carregar; o que não passa é
ignorado e fica ESCRITO na lista de aplicadas ("ignorado: …"), para aparecer
no painel em vez de cair calado para o config.yaml.
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

ARQUIVO = "definicoes.yaml"

ACESSORIOS = ["", "oculos", "oculos_sol", "auscultadores", "laco"]
POSICOES = ["topo", "topo_esquerda", "topo_direita", "baixo"]
ENFEITES = ["", "gorro", "abobora", "confettis"]      # "" = pelo calendário
NIVEIS_DITADO = ["exato", "limpo", "polido"]
# Limites do dicionário pessoal e dos snippets: o ditado percorre-os a cada
# trecho, e um mapa de dez mil entradas colado por engano tornava-o lento.
MAX_ENTRADAS = 300
MAX_CHAVE, MAX_TEXTO = 60, 2000


def _teclas() -> List[str]:
    try:
        from adapters.atalhos import TECLAS

        # Ordem natural: f2 antes de f10.
        return [""] + sorted(TECLAS, key=lambda t: (re.sub(r"\d+", "", t),
                                                    int(re.sub(r"\D", "", t) or 0)))
    except Exception:              # fora do Windows o módulo pode não abrir
        return [""]


# tipo, rótulo, ajuda e opções de cada campo. "aplica": "quente" = vale já,
# "pilula" = a pílula é reaberta com o valor novo, "reiniciar" = só depois de
# reiniciar o JARVIS (ver aplicar_a_quente e o app).
CAMPOS: Dict[str, Dict[str, dict]] = {
    "pilula": {
        "habilitada": {"tipo": "bool", "rotulo": "Mostrar a pílula no ecrã", "aplica": "pilula"},
        "cor_pilula": {"tipo": "cor", "rotulo": "Cor da pílula", "aplica": "pilula"},
        "cor_olhos": {"tipo": "cor", "rotulo": "Cor dos olhos", "aplica": "pilula"},
        "acessorio": {"tipo": "escolha", "rotulo": "Acessório", "opcoes": ACESSORIOS,
                      "aplica": "pilula"},
        "acessorio_musica": {"tipo": "escolha", "rotulo": "Acessório com música a tocar",
                             "opcoes": ACESSORIOS, "aplica": "pilula"},
        "posicao": {"tipo": "escolha", "rotulo": "Posição", "opcoes": POSICOES,
                    "aplica": "pilula"},
        "opacidade": {"tipo": "numero", "rotulo": "Opacidade", "min": 0.3, "max": 1.0,
                      "passo": 0.02, "aplica": "pilula"},
        "esconder_em_ecra_inteiro": {"tipo": "bool", "rotulo": "Esconder em ecrã inteiro",
                                     "aplica": "pilula"},
        "sempre_na_frente": {"tipo": "bool", "rotulo": "Sempre à frente das outras janelas",
                             "aplica": "pilula"},
        "enfeite": {"tipo": "escolha", "rotulo": "Enfeite (vazio = pelo calendário)",
                    "opcoes": ENFEITES, "aplica": "pilula"},
        "musica": {"tipo": "bool", "rotulo": "Espreitar a música do Spotify",
                   "aplica": "pilula"},
    },
    "atalhos": {
        "habilitados": {"tipo": "bool", "rotulo": "Teclas de falar ligadas", "aplica": "quente"},
        "comando": {"tipo": "escolha", "rotulo": "Tecla de comando", "opcoes": None,
                    "aplica": "quente"},
        "ditado": {"tipo": "escolha", "rotulo": "Tecla de ditado", "opcoes": None,
                   "aplica": "quente"},
        "som": {"tipo": "bool", "rotulo": "Bipe ao começar a ouvir", "aplica": "quente"},
        "nivel": {"tipo": "escolha", "rotulo": "Estilo do ditado", "opcoes": NIVEIS_DITADO,
                  "aplica": "quente"},
        "dicionario": {"tipo": "mapa", "rotulo": "Dicionário pessoal (ouvido → escrito)",
                       "aplica": "quente"},
        "snippets": {"tipo": "mapa", "rotulo": "Snippets (nome → texto)", "aplica": "quente"},
    },
    "palmas": {
        "habilitado": {"tipo": "bool", "rotulo": "Duas palmas = chegada", "aplica": "quente"},
        "sensibilidade": {"tipo": "numero", "rotulo": "Sensibilidade", "min": 0.0, "max": 1.0,
                          "passo": 0.05, "aplica": "quente"},
    },
    "audio": {
        "stt_dica": {"tipo": "texto", "rotulo": "Dica do reconhecimento (nomes que o "
                                                "Whisper deve conhecer)", "aplica": "quente"},
    },
    "historico": {
        "retencao_dias": {"tipo": "inteiro", "rotulo": "Guardar conversas (dias; 0 = sempre)",
                          "min": 0, "max": 3650, "aplica": "quente"},
        "resumos": {"tipo": "bool", "rotulo": "Resumir cada sessão", "aplica": "quente"},
        "resumo_apos_min": {"tipo": "numero", "rotulo": "Sessão acaba após (min sem falar)",
                            "min": 5, "max": 1440, "passo": 5, "aplica": "quente"},
    },
}


def campos() -> Dict[str, Dict[str, dict]]:
    """CAMPOS com as teclas preenchidas (lidas na hora, não na importação)."""
    teclas = _teclas()
    saida: Dict[str, Dict[str, dict]] = {}
    for sec, cs in CAMPOS.items():
        saida[sec] = {}
        for nome, meta in cs.items():
            m = dict(meta)
            if m.get("tipo") == "escolha" and m.get("opcoes") is None:
                m["opcoes"] = teclas
            saida[sec][nome] = m
    return saida


def _modelo(secao: str):
    from core import config as c

    return {"pilula": c.PilulaCfg, "atalhos": c.AtalhosCfg, "palmas": c.PalmasCfg,
            "audio": c.AudioCfg, "historico": c.HistoricoCfg}[secao]


def caminho_sobreposicao(caminho_config) -> Path:
    """data/definicoes.yaml AO LADO do config que se leu. Um config de teste em
    tmp_path tem a sua própria sobreposição — nunca a da máquina."""
    from core.config import ROOT

    base = Path(caminho_config).resolve().parent if caminho_config else ROOT
    return base / "data" / ARQUIVO


# ---------------------------------------------------------------- validar
def _validar_campo(secao: str, campo: str, valor) -> Tuple[object, str]:
    """(valor normalizado, "") ou (None, motivo). Tipo primeiro, depois o
    modelo pydantic da secção — os validadores dele (cor #RRGGBB, posição,
    acessório) são a regra, não uma cópia dela aqui."""
    meta = campos().get(secao, {}).get(campo)
    if meta is None:
        return None, "não é uma definição que se mude pelo painel"
    tipo = meta["tipo"]
    if tipo == "bool":
        if not isinstance(valor, bool):
            return None, "tem de ser verdadeiro ou falso"
    elif tipo in ("numero", "inteiro"):
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            return None, "tem de ser um número"
        if tipo == "inteiro" and float(valor) != int(valor):
            return None, "tem de ser um número inteiro"
        if not (meta.get("min", float("-inf")) <= valor <= meta.get("max", float("inf"))):
            return None, f"entre {meta.get('min')} e {meta.get('max')}"
        valor = int(valor) if tipo == "inteiro" else float(valor)
    elif tipo in ("texto", "cor", "escolha"):
        if not isinstance(valor, str):
            return None, "tem de ser texto"
        valor = valor.strip()
        if tipo == "texto" and len(valor) > 300:
            return None, "no máximo 300 caracteres"
        if tipo == "escolha" and valor.lower() not in meta["opcoes"]:
            return None, "opção desconhecida: " + repr(valor)
        if tipo == "escolha":
            valor = valor.lower()
    elif tipo == "mapa":
        if not isinstance(valor, dict):
            return None, "tem de ser uma lista de pares"
        if len(valor) > MAX_ENTRADAS:
            return None, f"no máximo {MAX_ENTRADAS} entradas"
        limpo: Dict[str, str] = {}
        for k, v in valor.items():
            if not isinstance(k, str) or not isinstance(v, str):
                return None, "cada par é texto → texto"
            k, v = k.strip(), v.strip()
            if not k or not v:
                continue                    # linha vazia do formulário
            if len(k) > MAX_CHAVE or len(v) > MAX_TEXTO:
                return None, f"'{k[:20]}' é demasiado comprido"
            limpo[k] = v
        valor = limpo
    try:
        modelo = _modelo(secao)(**{campo: valor})
    except Exception as exc:
        erros = getattr(exc, "errors", None)
        msg = erros()[0].get("msg", str(exc)) if callable(erros) else str(exc)
        return None, msg.replace("Value error, ", "")
    return getattr(modelo, campo), ""


def validar(pedido) -> Tuple[Dict[str, Dict[str, object]], Dict[str, str]]:
    """(mudanças normalizadas, erros por "secao.campo"). Tudo ou nada é
    decidido por quem chama: com UM erro, o app não grava nenhuma."""
    mudancas: Dict[str, Dict[str, object]] = {}
    erros: Dict[str, str] = {}
    if not isinstance(pedido, dict):
        return {}, {"": "o pedido tem de ser {secao: {campo: valor}}"}
    for secao, valores in pedido.items():
        if not isinstance(valores, dict):
            erros[str(secao)] = "tem de ser {campo: valor}"
            continue
        for campo, valor in valores.items():
            chave = f"{secao}.{campo}"
            novo, motivo = _validar_campo(str(secao), str(campo), valor)
            if motivo:
                erros[chave] = motivo
            else:
                mudancas.setdefault(str(secao), {})[str(campo)] = novo
    return mudancas, erros


# ------------------------------------------------------- ler e gravar
def ler(caminho: Path) -> Tuple[dict, str]:
    """(conteúdo, erro). Ficheiro ausente = vazio, sem erro."""
    caminho = Path(caminho)
    if not caminho.is_file():
        return {}, ""
    try:
        dados = yaml.safe_load(caminho.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        return {}, f"{caminho.name} ilegível ({type(exc).__name__})"
    if not isinstance(dados, dict):
        return {}, f"{caminho.name} não é um mapa"
    return dados, ""


CABECALHO = (
    "# Definições mudadas pelo painel (/definicoes). Por cima do config.yaml;\n"
    "# o ambiente (.env) ainda ganha a estas. Apagar uma chave = voltar ao\n"
    "# config.yaml. Só os campos de core/definicoes.py:CAMPOS são lidos.\n"
)


def _escrever(caminho: Path, dados: dict) -> None:
    """Escrita atómica: um JARVIS desligado a meio não deixa meio ficheiro."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    texto = CABECALHO + (yaml.safe_dump(dados, allow_unicode=True, sort_keys=True)
                         if dados else "")
    fd, tmp = tempfile.mkstemp(prefix=".definicoes-", suffix=".yaml",
                               dir=str(caminho.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(texto)
        os.replace(tmp, caminho)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def gravar(caminho: Path, mudancas: Dict[str, Dict[str, object]],
           repor: Optional[List[str]] = None) -> dict:
    """Junta as mudanças ao ficheiro (e tira as chaves a repor). Devolve o
    conteúdo novo. Mapas (dicionário, snippets) são SUBSTITUÍDOS inteiros:
    juntar não deixava apagar uma entrada."""
    dados, _erro = ler(caminho)      # ilegível: recomeça (o erro já foi mostrado)
    for chave in repor or []:
        secao, _, campo = str(chave).partition(".")
        if isinstance(dados.get(secao), dict):
            dados[secao].pop(campo, None)
            if not dados[secao]:
                dados.pop(secao)
    for secao, valores in mudancas.items():
        if not isinstance(dados.get(secao), dict):
            dados[secao] = {}
        dados[secao].update(valores)
    _escrever(Path(caminho), dados)
    return dados


def sobrepostos(caminho: Path) -> List[str]:
    dados, _ = ler(caminho)
    validos = campos()
    return sorted(f"{s}.{c}" for s, vs in dados.items() if isinstance(vs, dict)
                  for c in vs if c in validos.get(s, {}))


def aplicar_sobreposicao(data: dict, caminho: Path) -> List[str]:
    """Põe o ficheiro de definições por cima do dicionário do config.yaml.
    Devolve o que aplicou — e, escrito, o que ignorou e porquê."""
    dados, erro = ler(caminho)
    if erro:
        return [f"ignorado: {erro}"]
    aplicadas: List[str] = []
    for secao, valores in dados.items():
        if not isinstance(valores, dict):
            aplicadas.append(f"ignorado: {secao} não é um mapa")
            continue
        for campo, valor in valores.items():
            chave = f"{secao}.{campo}"
            novo, motivo = _validar_campo(str(secao), str(campo), valor)
            if motivo:
                aplicadas.append(f"ignorado: {chave} ({motivo})")
                continue
            if not isinstance(data.get(secao), dict):
                data[secao] = {}
            data[secao][campo] = novo
            aplicadas.append(chave)
    return aplicadas


# ------------------------------------------------------------ em uso
def valores(cfg) -> Dict[str, Dict[str, object]]:
    """O valor EM USO de cada campo (o que o painel mostra)."""
    saida: Dict[str, Dict[str, object]] = {}
    for secao, cs in CAMPOS.items():
        obj = getattr(cfg, secao, None)
        saida[secao] = {c: (dict(getattr(obj, c)) if isinstance(getattr(obj, c, None), dict)
                            else getattr(obj, c, None)) for c in cs}
    return saida


def aplicar_a_quente(cfg_vivo, cfg_novo, chaves: List[str]) -> List[str]:
    """Copia para o config EM USO os valores novos, NO SÍTIO.

    No sítio, e não trocando a secção inteira, porque há quem guarde a secção:
    o Whisper guarda `cfg.audio` (lê `stt_dica` a cada transcrição), o loop
    de voz e o ditado leem `cfg.atalhos` a cada trecho. Mudar o atributo do
    mesmo objeto chega a todos de uma vez; um objeto novo só chegava a quem
    o fosse buscar outra vez. Devolve as chaves copiadas."""
    feitas: List[str] = []
    for chave in chaves:
        secao, _, campo = chave.partition(".")
        alvo, fonte = getattr(cfg_vivo, secao, None), getattr(cfg_novo, secao, None)
        if alvo is None or fonte is None or not hasattr(fonte, campo):
            continue
        valor = getattr(fonte, campo)
        try:
            setattr(alvo, campo, dict(valor) if isinstance(valor, dict) else valor)
            feitas.append(chave)
        except Exception:
            continue
    return feitas
