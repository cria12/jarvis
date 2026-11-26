# -*- coding: utf-8 -*-
"""Vigia: avisa o dono no WhatsApp quando algo importante avaria — e quando volta.

O INCIDENTE (11/11): o Ollama Cloud passou a responder 402 (sem créditos) a
todos os pedidos. O JARVIS da VPS calou-se, e o Tiago só deu por isso quando
tentou falar com ele. O painel sabia (/api/saude dizia "recusado"), mas
ninguém olha para o painel da VPS; o WhatsApp, sim.

Corre NA VPS, porque é lá que vive o canal do WhatsApp e é ela que está
sempre ligada. O estado dela, sabe-o diretamente; o do PC, chega pela ponte
(interfaces/ponte.py): o PC manda um resumo da saúde a cada minuto
("saude_pc") e um "vou_desligar" quando sai a bem.

O QUE VIGIA (cada condição tem uma chave, um prazo e duas mensagens):

  llm_vps    o modelo da VPS recusado (402, plano, chave) ou sem resposta há
             mais de 2 min. Ver `Vigia._passo_llm` para o porquê da sonda.
  pc_ram     RAM do PC ≥ 95% em TODOS os relatórios de 5 min seguidos. Este PC
             vive a 93–96% (16 GB): abaixo disso seria um aviso por dia.
  pc_ollama  o Ollama do PC não responde há 2 min (2–3 relatórios).
  pc_voz     microfone, STT, TTS, alto-falante ou VAD falhados há 2 min.
  ponte      o PC deixou de falar com a VPS há 15 min SEM ter dito que ia
             desligar. Ver `Vigia._passo_ponte`: o Tiago desliga o PC à noite,
             e um "PC desligado" todas as noites seria ruído.

AS REGRAS DAS MENSAGENS:
  * uma por condição até ela se resolver; depois, um "resolvido" curto — e
    só depois de 2 min bons seguidos (ESTAVEL_S), para um sobe-e-desce não
    dar dois avisos por minuto;
  * no máximo MAX_POR_DIA alertas por dia (os "resolvido" não contam: cada um
    segue um alerta que saiu, por isso também não passam do limite);
  * nada entre 00:00 e 07:30 de Lisboa: o que disparar de noite fica na fila
    e sai de manhã — se ainda estiver avariado. O que se resolveu sozinho de
    noite sai da fila sem mensagem nenhuma;
  * o estado fica em data/vigia.json: o Easypanel substitui o contentor sem
    avisar, e um reinício não pode repetir o aviso de há uma hora.

Desliga-se com JARVIS_ALERTAS=0. Ligado por omissão; sem canal do WhatsApp,
a fila espera (e as condições que se resolvem saem dela sem mensagem).
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from core import info_agora

ARQUIVO = "vigia.json"
INTERVALO_S = 30.0

# ----------------------------------------------------------- prazos
PRAZO_LLM_S = 120.0
PRAZO_RAM_S = 300.0
PRAZO_OLLAMA_PC_S = 120.0
PRAZO_VOZ_S = 120.0
PRAZO_PONTE_S = 900.0
ESTAVEL_S = 120.0           # tempo bom seguido antes do "resolvido"

# Sonda do LLM da VPS: /api/tags (lista de modelos), que não gasta tokens.
SONDA_S = 180.0             # tudo bem: uma espreitadela a cada 3 min
SONDA_SUSPEITA_S = 60.0     # algo mal: confirmar a cada minuto (e ver voltar)

RAM_CRITICA = 95.0          # entra em alerta
RAM_NORMAL = 92.0           # sai do alerta (histerese: 94% não é "resolvido")

# O resumo do PC chega a cada 60 s; passado isto, o estado do PC é
# desconhecido (desligado, a dormir, ponte em baixo) e não se avalia.
RELATORIO_FRESCO_S = 150.0
# "O PC estava ativo": um relatório até 5 min antes da queda, com alguém a
# mexer no rato ou no teclado há menos de 30 min.
ATIVO_ANTES_S = 300.0
OCIOSO_MAX_S = 1800.0

MAX_POR_DIA = 6
ESPERA_FALHA_S = 300.0      # a Evolution recusou: tentar de novo em 5 min
SILENCIO = ((0, 0), (7, 30))     # nada de mensagens (vai para a fila)
NOITE_PONTE = ((0, 0), (8, 0))   # a queda da ponte nem entra na fila

COMPONENTES_VOZ = {"microfone": "o microfone", "stt": "o reconhecimento de fala",
                   "tts": "a voz", "saida_audio": "o alto-falante",
                   "vad": "o detetor de fala"}
CONDICOES_PC = ("pc_ram", "pc_ollama", "pc_voz")


def ligado(valor: Optional[str] = None) -> bool:
    """JARVIS_ALERTAS: ligado por omissão; "0"/"nao"/"off"/"false" desliga."""
    bruto = os.environ.get("JARVIS_ALERTAS", "1") if valor is None else valor
    return (bruto or "").strip().lower() not in ("0", "nao", "não", "off", "false")


def _entre(dt: datetime, faixa) -> bool:
    (h0, m0), (h1, m1) = faixa
    minutos = dt.hour * 60 + dt.minute
    return h0 * 60 + m0 <= minutos < h1 * 60 + m1


def em_silencio(dt: datetime) -> bool:
    return _entre(dt, SILENCIO)


def _duracao(segundos: float) -> str:
    minutos = max(1, int(round(segundos / 60.0)))
    if minutos < 60:
        return f"{minutos} min"
    h, m = divmod(minutos, 60)
    return f"{h} h" + (f" {m} min" if m else "")


# ------------------------------------------------------- PC: o resumo
def resumo_de_saude(saude: Optional[dict], ram: Optional[dict],
                    ollama_ok: Optional[bool], ollama_detalhe: str = "",
                    ocioso_s: Optional[float] = None) -> dict:
    """O que o PC manda à VPS a cada minuto: só o que a vigia avalia.

    Compacto de propósito — o /api/saude inteiro leva GPU, CPU e o detalhe
    de cada componente; pela ponte vai a RAM, o Ollama e só os componentes
    de voz FALHADOS."""
    from interfaces.ponte import TIPO_SAUDE

    comps = (saude or {}).get("componentes") or {}
    voz = {nome: str(c.get("detalhe") or "falhou")[:120]
           for nome, c in comps.items()
           if nome in COMPONENTES_VOZ and isinstance(c, dict) and c.get("ok") is False}
    percent = (ram or {}).get("percent")
    return {"tipo": TIPO_SAUDE, "v": 1,
            "ram": {"percent": percent},
            "ollama": {"ok": ollama_ok, "detalhe": str(ollama_detalhe or "")[:120]},
            "voz": voz,
            "ocioso_s": None if ocioso_s is None else int(ocioso_s)}


def ler_relatorio(msg: dict) -> dict:
    """O resumo vindo do PC, limpo. É DADO: números e textos curtos, nunca
    nada que se execute; o que não se reconhece fica de fora."""
    saida: dict = {}
    ram = msg.get("ram") if isinstance(msg.get("ram"), dict) else {}
    try:
        p = float(ram.get("percent"))
        if 0.0 <= p <= 100.0:
            saida["ram"] = p
    except (TypeError, ValueError):
        pass
    oll = msg.get("ollama") if isinstance(msg.get("ollama"), dict) else {}
    if isinstance(oll.get("ok"), bool):
        saida["ollama"] = oll["ok"]
        saida["ollama_detalhe"] = str(oll.get("detalhe") or "")[:120]
    voz = msg.get("voz")
    if isinstance(voz, dict):
        saida["voz"] = {k: str(v)[:120] for k, v in voz.items() if k in COMPONENTES_VOZ}
    try:
        saida["ocioso_s"] = None if msg.get("ocioso_s") is None else float(msg["ocioso_s"])
    except (TypeError, ValueError):
        saida["ocioso_s"] = None
    return saida


# --------------------------------------------------------- mensagens
def texto_alerta(chave: str, detalhe: dict, ha_s: float) -> str:
    d, dur = detalhe or {}, _duracao(ha_s)
    if chave == "llm_vps":
        aviso = str(d.get("aviso") or "").strip().rstrip(".")
        if d.get("motivo") == "recusado":
            return ("⚠️ JARVIS: o modelo da VPS está a ser recusado"
                    + (f": {aviso}." if aviso else ". Confira a chave e o plano do Ollama Cloud."))
        if d.get("motivo") == "indisponivel" and aviso:
            return f"⚠️ JARVIS: o modelo da VPS está indisponível há {dur}: {aviso}."
        return (f"⚠️ JARVIS: o Ollama da VPS não responde há {dur} — reinicie o "
                f"serviço do Ollama no Easypanel.")
    if chave == "pc_ram":
        return (f"⚠️ JARVIS: o PC está com a RAM a {float(d.get('percent', 0)):.0f}% "
                f"há {dur} — feche o ChatGPT ou corra wsl --shutdown.")
    if chave == "pc_ollama":
        det = str(d.get("detalhe") or "")
        if "não está instalado" in det:
            return f"⚠️ JARVIS: no PC, {det}."
        return f"⚠️ JARVIS: o Ollama do PC não responde há {dur} — abra o Ollama no PC."
    if chave == "pc_voz":
        falhas = d.get("falhas") or {}
        nomes = [COMPONENTES_VOZ.get(n, n) for n in sorted(falhas)] or ["a voz"]
        lista = (", ".join(nomes[:-1]) + " e " + nomes[-1]) if len(nomes) > 1 else nomes[0]
        verbo = "falharam" if len(nomes) > 1 else "falhou"
        primeiro = str(next(iter(falhas.values()), "") or "")[:80]
        return (f"⚠️ JARVIS: no PC {verbo} {lista}" + (f" ({primeiro})" if primeiro else "")
                + ". Reinicie o JARVIS no PC; se é o microfone, veja se está ligado.")
    if chave == "ponte":
        return (f"⚠️ JARVIS: o PC deixou de falar com a VPS há {dur}, sem ter desligado. "
                f"Se o PC está ligado, reinicie o JARVIS nele — entretanto respondo eu.")
    return f"⚠️ JARVIS: {chave} avariado há {dur}."


RESOLVIDO = {
    "llm_vps": "✅ JARVIS: resolvido — o modelo da VPS voltou a responder.",
    "pc_ram": "✅ JARVIS: resolvido — a RAM do PC voltou ao normal.",
    "pc_ollama": "✅ JARVIS: resolvido — o Ollama do PC voltou.",
    "pc_voz": "✅ JARVIS: resolvido — a voz do PC voltou a funcionar.",
    "ponte": "✅ JARVIS: resolvido — o PC voltou a ligar-se à VPS.",
}


def _estado_vazio() -> dict:
    return {"condicoes": {}, "fila": [], "dia": "", "alertas_hoje": 0,
            "ponte": {"ligada": False, "caiu_em": None, "elegivel": False,
                      "limpo": False, "relatorio_em": None, "ocioso_s": None},
            "ponte_alertada_dia": ""}


class Vigia:
    """Decide QUANDO avisar; o que medir e por onde mandar vem de fora
    (testável sem rede, sem WhatsApp e sem relógio verdadeiro).

    estado_llm()   -> {"disponivel", "recusado", "aviso"} lidos do adapter
    sondar_llm()   -> True/False: o Ollama da VPS respondeu à lista de modelos
    ponte_ligada() -> o PC está ligado agora?
    enviar(texto)  -> a Evolution aceitou?
    """

    def __init__(self, pasta: Path, enviar: Callable[[str], bool],
                 tem_canal: Callable[[], bool] = lambda: True,
                 estado_llm: Optional[Callable[[], dict]] = None,
                 sondar_llm: Optional[Callable[[], bool]] = None,
                 ponte_ligada: Optional[Callable[[], bool]] = None,
                 agora: Callable[[], datetime] = info_agora.agora_local,
                 registar: Callable[[str], object] = lambda _t: None) -> None:
        self.arquivo = Path(pasta) / ARQUIVO
        self.enviar, self.tem_canal = enviar, tem_canal
        self.estado_llm, self.sondar_llm, self.ponte_ligada = estado_llm, sondar_llm, ponte_ligada
        self.agora, self.registar = agora, registar
        self._trava = threading.RLock()
        self._e = self._carregar()
        self._proxima_sonda = 0.0
        self._sonda_ok: Optional[bool] = None
        self._proxima_tentativa = 0.0
        self._parar = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------ estado
    def _carregar(self) -> dict:
        e = _estado_vazio()
        try:
            lido = json.loads(self.arquivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return e
        if isinstance(lido, dict):
            for k in e:
                if isinstance(lido.get(k), type(e[k])):
                    e[k] = lido[k]
            e["ponte"] = {**_estado_vazio()["ponte"], **e["ponte"]}
        return e

    _gravado = ""

    def _guardar(self) -> None:
        """Só quando muda: a cada 30 s, quase sempre não mudou nada. Por um
        ficheiro temporário — um contentor morto a meio da escrita não pode
        deixar um JSON partido (que faria repetir os avisos todos)."""
        texto = json.dumps(self._e, ensure_ascii=False, sort_keys=True)
        if texto == self._gravado:
            return
        try:
            self.arquivo.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.arquivo.with_suffix(".tmp")
            tmp.write_text(texto, encoding="utf-8")
            os.replace(tmp, self.arquivo)
            self._gravado = texto
        except OSError:
            pass

    def estado(self) -> dict:
        with self._trava:
            return json.loads(json.dumps(self._e))

    def _cond(self, chave: str) -> dict:
        return self._e["condicoes"].setdefault(
            chave, {"estado": "ok", "desde": None, "livre_desde": None, "detalhe": {}})

    # ------------------------------------------------- a máquina de estados
    def _observar(self, chave: str, ativo: bool, ts: float, prazo: float,
                  detalhe: Optional[dict] = None, desde: Optional[float] = None) -> None:
        c = self._cond(chave)
        if ativo:
            c["livre_desde"] = None
            if c["desde"] is None:
                c["desde"] = desde if desde is not None else ts
            if detalhe:
                c["detalhe"] = detalhe
            if c["estado"] == "ok" and ts - c["desde"] >= prazo:
                self._disparar(chave)
            return
        c["desde"] = None
        if c["estado"] == "pendente":
            self._recuperar(chave)          # nunca chegou a sair: some sem ruído
        elif c["estado"] == "alertado":
            if c["livre_desde"] is None:
                c["livre_desde"] = ts
            if ts - c["livre_desde"] >= ESTAVEL_S:
                self._recuperar(chave)

    def _disparar(self, chave: str) -> None:
        c, fila = self._cond(chave), self._e["fila"]
        resolvido = [i for i in fila if i["chave"] == chave and i["tipo"] == "resolvido"]
        if resolvido:
            # O "resolvido" ainda não saiu (de noite) e já avariou outra vez:
            # para o Tiago continua avariado — nem um nem outro.
            for i in resolvido:
                fila.remove(i)
            c["estado"] = "alertado"
            return
        c["estado"] = "pendente"
        fila.append({"chave": chave, "tipo": "alerta"})
        self.registar(f"vigia: {chave} avariado — aviso na fila")

    def _recuperar(self, chave: str) -> None:
        c, fila = self._cond(chave), self._e["fila"]
        if c["estado"] == "pendente":
            fila[:] = [i for i in fila if i["chave"] != chave]
            self.registar(f"vigia: {chave} resolveu-se antes de o aviso sair")
        elif c["estado"] == "alertado":
            fila.append({"chave": chave, "tipo": "resolvido"})
            self.registar(f"vigia: {chave} resolvido")
        c["estado"], c["livre_desde"], c["desde"] = "ok", None, None

    # ---------------------------------------------------------- o passo
    def passo(self, agora: Optional[datetime] = None) -> List[str]:
        """Avalia o que é da VPS, despacha a fila; devolve o que foi enviado."""
        dt = agora or self.agora()
        ts = dt.timestamp()
        # A sonda fica FORA da trava: um Ollama encravado pode levar segundos
        # a responder, e o relatório do PC não pode esperar por ela.
        medida = self._medir_llm(ts)
        with self._trava:
            self._passo_llm(ts, medida)
            self._passo_ponte(dt, ts)
            self._passo_pc_desconhecido(ts)
            enviados = self._despachar(dt, ts)
            self._guardar()
        return enviados

    def _medir_llm(self, ts: float) -> Optional[dict]:
        if self.estado_llm is None:
            return None
        try:
            e = dict(self.estado_llm() or {})
        except Exception:
            e = {}
        sondar = self.sondar_llm is not None and ts >= self._proxima_sonda
        if sondar:
            try:
                self._sonda_ok = bool(self.sondar_llm())
            except Exception:
                self._sonda_ok = False
        e["_sondou"] = sondar
        return e

    def _passo_llm(self, ts: float, e: Optional[dict]) -> None:
        """Os sinais que o adapter JÁ guarda (`recusado`, `disponivel`), mais
        uma sonda barata.

        Porquê assim: as bandeiras são postas pelos turnos reais e pela sonda
        do arranque — de graça, mas só mudam quando alguém fala. Um Ollama
        local que cai sem ninguém a perguntar nada passaria despercebido; daí
        a lista de modelos (/api/tags) a cada 3 min, que não carrega modelo
        nem gasta um token (também no Ollama Cloud). Um pedido de 1 token a
        cada poucos segundos faria o contrário: gastava a conta que se quer
        vigiar. Quando algo está mal, a sonda passa a 1 por minuto — para
        confirmar a avaria e para ver a recuperação cedo."""
        if e is None:
            return
        if e.get("recusado") is True:
            motivo = "recusado"
        elif e.get("disponivel") is False:
            motivo = "indisponivel"
        elif self._sonda_ok is False:
            motivo = "sem_resposta"
        else:
            motivo = ""
        if e.get("_sondou"):
            self._proxima_sonda = ts + (SONDA_SUSPEITA_S if motivo else SONDA_S)
        self._observar("llm_vps", bool(motivo), ts, PRAZO_LLM_S,
                       {"motivo": motivo, "aviso": str(e.get("aviso") or "")[:200]}
                       if motivo else None)

    def _passo_ponte(self, dt: datetime, ts: float) -> None:
        """A queda da ponte. O PROBLEMA: o Tiago desliga o PC todas as noites
        (e o Windows desliga-o sem dar tempo a ninguém), e "o PC não fala com
        a VPS" cada noite seria ruído — o tipo de aviso que ensina a ignorar
        todos os outros. Por isso só avisa se TUDO isto for verdade:

          1. o PC não disse "vou_desligar" (o JARVIS a sair a bem, o Windows a
             encerrar a sessão ou a suspender — ver interfaces/sessao_windows);
          2. o PC estava ativo: um relatório até 5 min antes da queda, com
             rato/teclado mexidos há menos de 30 min (um PC esquecido que
             adormece não é avaria);
          3. 15 min sem voltar (o JARVIS a reiniciar volta em segundos);
          4. nem entre as 00:00 e as 08:00 — essa queda é descartada, não vai
             para a fila: um PC desligado à noite é o normal;
          5. uma vez por dia, no máximo.

        Sem `ponte_ligada` (testes de outras partes), nada a fazer."""
        if self.ponte_ligada is None:
            return
        try:
            ligada = bool(self.ponte_ligada())
        except Exception:
            return
        p = self._e["ponte"]
        if ligada and not p["ligada"]:
            p.update(ligada=True, caiu_em=None, elegivel=False)
        elif not ligada and p["ligada"]:
            ativo = (p["relatorio_em"] is not None
                     and ts - p["relatorio_em"] <= ATIVO_ANTES_S
                     and (p["ocioso_s"] is None or p["ocioso_s"] < OCIOSO_MAX_S))
            p.update(ligada=False, caiu_em=ts, elegivel=bool(ativo and not p["limpo"]))
            if p["limpo"]:
                self.registar("vigia: o PC avisou que ia desligar — sem alerta")
        if ligada:
            self._observar("ponte", False, ts, PRAZO_PONTE_S)
            return
        if not p["elegivel"] or p["caiu_em"] is None:
            return
        if ts - p["caiu_em"] < PRAZO_PONTE_S:
            return
        if self._cond("ponte")["estado"] != "ok":
            return
        dia = dt.date().isoformat()
        if _entre(dt, NOITE_PONTE) or self._e["ponte_alertada_dia"] == dia:
            p["elegivel"] = False
            self.registar("vigia: o PC está em baixo, mas é de noite (ou já avisei hoje)")
            return
        self._observar("ponte", True, ts, PRAZO_PONTE_S, desde=p["caiu_em"])

    def _passo_pc_desconhecido(self, ts: float) -> None:
        """Sem relatório fresco, o estado do PC não se sabe. Não é "resolvido"
        (o PC pode só estar desligado) nem é avaria nova: as contagens
        recomeçam, o aviso que ainda não saiu cai, e o que já saiu fica à
        espera de o PC voltar e dizer como está."""
        p = self._e["ponte"]
        if p["relatorio_em"] is not None and ts - p["relatorio_em"] <= RELATORIO_FRESCO_S \
                and p["ligada"]:
            return
        for chave in CONDICOES_PC:
            c = self._e["condicoes"].get(chave)
            if c is None:
                continue
            c["desde"] = c["livre_desde"] = None
            if c["estado"] == "pendente":
                self._recuperar(chave)

    # ---------------------------------------------------- vindo do PC
    def mensagem_do_pc(self, msg: dict, agora: Optional[datetime] = None) -> None:
        """Um "saude_pc" ou um "vou_desligar" que chegou pela ponte."""
        from interfaces.ponte import TIPO_DESLIGAR, TIPO_SAUDE

        if not isinstance(msg, dict):
            return
        dt = agora or self.agora()
        ts = dt.timestamp()
        with self._trava:
            p = self._e["ponte"]
            if msg.get("tipo") == TIPO_DESLIGAR:
                p["limpo"] = True
                self.registar(f"vigia: o PC vai desligar ({str(msg.get('motivo') or '')[:20]})")
            elif msg.get("tipo") == TIPO_SAUDE:
                self._relatorio(ler_relatorio(msg), ts)
            else:
                return
            self._guardar()

    def _relatorio(self, r: dict, ts: float) -> None:
        p = self._e["ponte"]
        # Um relatório novo = o PC está de pé. Um "vou_desligar" antigo (o
        # Windows cancelou o encerramento, o JARVIS reiniciou) já não vale.
        p.update(relatorio_em=ts, ocioso_s=r.get("ocioso_s"), limpo=False)
        if "ram" in r:
            alerta = self._cond("pc_ram")["estado"] != "ok"
            limite = RAM_NORMAL if alerta else RAM_CRITICA
            self._observar("pc_ram", r["ram"] >= limite, ts, PRAZO_RAM_S,
                           {"percent": r["ram"]})
        if "ollama" in r:
            self._observar("pc_ollama", not r["ollama"], ts, PRAZO_OLLAMA_PC_S,
                           {"detalhe": r.get("ollama_detalhe", "")})
        if "voz" in r:
            self._observar("pc_voz", bool(r["voz"]), ts, PRAZO_VOZ_S, {"falhas": r["voz"]})

    # ------------------------------------------------------- despachar
    def _despachar(self, dt: datetime, ts: float) -> List[str]:
        fila = self._e["fila"]
        if not fila or em_silencio(dt) or ts < self._proxima_tentativa:
            return []
        try:
            if not self.tem_canal():
                return []
        except Exception:
            return []
        dia = dt.date().isoformat()
        if self._e["dia"] != dia:
            self._e["dia"], self._e["alertas_hoje"] = dia, 0
        enviados: List[str] = []
        for item in list(fila):
            chave, tipo = item["chave"], item["tipo"]
            c = self._cond(chave)
            if tipo == "alerta":
                if self._e["alertas_hoje"] >= MAX_POR_DIA:
                    continue            # fica na fila: amanhã, se ainda for verdade
                texto = texto_alerta(chave, c.get("detalhe") or {},
                                     ts - (c["desde"] if c["desde"] is not None else ts))
            else:
                texto = RESOLVIDO.get(chave, f"✅ JARVIS: {chave} resolvido.")
            try:
                ok = bool(self.enviar(texto))
            except Exception as exc:
                ok = False
                self.registar(f"vigia: envio falhou ({type(exc).__name__})")
            if not ok:
                self._proxima_tentativa = ts + ESPERA_FALHA_S
                self.registar("vigia: o WhatsApp não aceitou; tento de novo em 5 min")
                break
            fila.remove(item)
            enviados.append(texto)
            if tipo == "alerta":
                c["estado"] = "alertado"
                self._e["alertas_hoje"] += 1
                if chave == "ponte":
                    self._e["ponte_alertada_dia"] = dia
            self.registar(f"vigia: enviado no WhatsApp — {texto[:60]}")
        return enviados

    # ------------------------------------------------------------- laço
    def iniciar(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._laco, name="vigia", daemon=True)
        self._thread.start()

    def parar(self) -> None:
        self._parar.set()

    def _laco(self) -> None:
        # Como no bom dia: uma exceção mataria a thread em silêncio — e uma
        # vigia calada é exatamente o que ela existe para evitar.
        while not self._parar.is_set():
            try:
                self.passo()
            except Exception as exc:
                self.registar(f"vigia: erro no laço ({type(exc).__name__}: {exc})")
            self._parar.wait(INTERVALO_S)

