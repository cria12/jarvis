# -*- coding: utf-8 -*-
"""Diagnóstico do JARVIS: o que está de pé, o que não está, e por quê.

Portado do `jarvis doctor` do OpenJarvis, com o conteúdo desta máquina.

POR QUE ISTO EXISTE AQUI
Nas últimas semanas o JARVIS "não subiu" por cinco motivos diferentes, e cada
um levou dezenas de minutos para ser achado: modelo não baixado, microfone
trocado pelo Windows, VRAM ocupada pelo Ollama quente, áudio travado num host
API morto, porta errada no navegador. Nenhum deles é difícil de detectar. O
que faltava era um lugar que checasse todos de uma vez e dissesse, em uma
linha cada, o que fazer.

Cada verificação é INDEPENDENTE e nunca levanta: uma que estoure vira um item
com "erro", não uma tela em branco. E cada uma tem um orçamento de tempo —
a sondagem de áudio nesta máquina já levou oito minutos, e um diagnóstico que
demora oito minutos não diagnostica nada.
"""
from __future__ import annotations

import shutil
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

from core.config import Config

OK, AVISO, ERRO, PULADO = "ok", "aviso", "erro", "pulado"


@dataclass
class Item:
    nome: str
    estado: str
    detalhe: str = ""
    acao: str = ""          # o que fazer, quando não está OK
    ms: float = 0.0

    def para_json(self) -> dict:
        return self.__dict__.copy()


@dataclass
class Relatorio:
    itens: List[Item] = field(default_factory=list)

    @property
    def resumo(self) -> dict:
        c = {OK: 0, AVISO: 0, ERRO: 0, PULADO: 0}
        for i in self.itens:
            c[i.estado] = c.get(i.estado, 0) + 1
        return c

    @property
    def saudavel(self) -> bool:
        return not any(i.estado == ERRO for i in self.itens)

    def para_json(self) -> dict:
        return {"itens": [i.para_json() for i in self.itens],
                "resumo": self.resumo, "saudavel": self.saudavel}

    def texto(self) -> str:
        marca = {OK: "✔", AVISO: "!", ERRO: "✘", PULADO: "-"}
        linhas = []
        for i in self.itens:
            linha = f" {marca[i.estado]} {i.nome:26} {i.detalhe}"
            if i.acao and i.estado in (AVISO, ERRO):
                linha += f"\n     → {i.acao}"
            linhas.append(linha)
        r = self.resumo
        linhas.append(f"\n {r[OK]} ok · {r[AVISO]} avisos · {r[ERRO]} erros")
        return "\n".join(linhas)


def _medir(nome: str, fn: Callable[[], Item]) -> Item:
    t0 = time.perf_counter()
    try:
        item = fn()
    except Exception as exc:
        item = Item(nome, ERRO, f"{type(exc).__name__}: {exc}")
    item.nome = nome
    item.ms = (time.perf_counter() - t0) * 1000
    return item


# ------------------------------------------------------------ verificações
def _ollama(cfg: Config) -> Item:
    import urllib.request, json

    alvo = cfg.llm.host.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(alvo, timeout=4) as r:
            nomes = [m.get("name", "") for m in json.load(r).get("models", [])]
    except Exception as exc:
        return Item("", ERRO, f"não respondeu em {cfg.llm.host} ({type(exc).__name__})",
                    "inicie o Ollama: ollama serve")
    pedido = cfg.llm.model
    base = pedido.split(":")[0]
    tem = any(n == pedido or n == f"{pedido}:latest" or n.split(":")[0] == base
              for n in nomes)
    if tem:
        return Item("", OK, f"{pedido} disponível · {len(nomes)} modelos baixados")
    reserva = (cfg.llm.modelo_reserva or "").strip()
    if reserva and any(n.split(":")[0] == reserva.split(":")[0] for n in nomes):
        return Item("", AVISO, f"'{pedido}' não baixado; usando a reserva '{reserva}'",
                    f"ollama pull {pedido}")
    return Item("", ERRO, f"'{pedido}' não baixado e sem reserva",
                f"ollama pull {pedido}")


def _vram(cfg: Config) -> Item:
    from interfaces.metrics import gpu

    g = gpu()
    if not g or g.get("total_mb", 0) == 0:
        return Item("", PULADO, "sem GPU NVIDIA detectada (ou nvidia-smi ausente)")
    usado, total = g.get("usado_mb", 0), g.get("total_mb", 1)
    pct = usado / total * 100
    detalhe = f"{usado} / {total} MiB ({pct:.0f}%)"
    if pct > 92:
        return Item("", AVISO, detalhe,
                    "quase cheia: o Whisper pode travar ao carregar. "
                    "Descarregue o Ollama antes de reiniciar o JARVIS")
    return Item("", OK, detalhe)


def _ram(cfg: Config) -> Item:
    from interfaces.metrics import ram

    r = ram()
    pct = r.get("percent", 0)
    detalhe = f"{r.get('usado_gb', 0):.1f} / {r.get('total_gb', 0):.1f} GB ({pct:.0f}%)"
    if pct > 90:
        return Item("", AVISO, detalhe, "feche programas pesados; o JARVIS sozinho usa ~5,5 GB")
    return Item("", OK, detalhe)


def _modelo_stt(cfg: Config) -> Item:
    raiz = cfg.paths.models
    candidatos = list(raiz.glob(f"**/*{cfg.audio.stt_model}*")) if raiz.exists() else []
    cache = Path.home() / ".cache" / "huggingface"
    if candidatos or cache.exists():
        return Item("", OK, f"Whisper {cfg.audio.stt_model} (GPU) / {cfg.audio.stt_model_cpu} (CPU)")
    return Item("", AVISO, f"modelo Whisper '{cfg.audio.stt_model}' não encontrado localmente",
                "ele baixa sozinho na primeira execução; precisa de internet uma vez")


def _voz_tts(cfg: Config) -> Item:
    if (cfg.audio.tts_engine or "piper").lower() == "voicebox":
        import urllib.request

        try:
            urllib.request.urlopen(cfg.audio.voicebox_url.rstrip("/") + "/profiles", timeout=3)
            return Item("", OK, f"Voicebox em {cfg.audio.voicebox_url} "
                                f"(perfil: {cfg.audio.voicebox_profile or 'o primeiro'})")
        except Exception:
            return Item("", AVISO, f"Voicebox não responde em {cfg.audio.voicebox_url}",
                        "abra o Voicebox, ou o JARVIS fala com o Piper de reserva")
    caminho = cfg.paths.models / "piper" / (cfg.audio.tts_voice + ".onnx")
    if caminho.exists():
        return Item("", OK, f"Piper {cfg.audio.tts_voice}")
    return Item("", ERRO, f"voz Piper ausente: {caminho.name}",
                f"python -m piper.download_voices {cfg.audio.tts_voice} "
                f"--download-dir {cfg.paths.models / 'piper'}")


def _audio(cfg: Config) -> Item:
    """Só ENUMERA — abrir dispositivo aqui é o que trava por minutos."""
    try:
        import sounddevice as sd
    except Exception as exc:
        return Item("", ERRO, f"sounddevice indisponível: {exc}")
    disp = sd.query_devices()
    entradas = [d for d in disp if d["max_input_channels"] > 0]
    saidas = [d for d in disp if d["max_output_channels"] > 0]
    pedido = cfg.audio.input_device
    detalhe = f"{len(entradas)} entradas · {len(saidas)} saídas"
    if isinstance(pedido, str) and pedido:
        achou = any(pedido.lower() in str(d["name"]).lower() for d in entradas)
        if not achou:
            nomes = "; ".join(str(d["name"])[:28] for d in entradas[:4])
            return Item("", AVISO, f"{detalhe} — microfone '{pedido}' não está na lista",
                        f"ele vai cair no padrão do sistema. Existentes: {nomes}")
        detalhe += f" · '{pedido}' presente"
    return Item("", OK, detalhe)


def _indice(cfg: Config) -> Item:
    try:
        from adapters.vectorstore import VectorStore

        store = VectorStore(cfg.paths.vectordb, cfg.embeddings.dim)
        n = store.count_rows()
    except Exception as exc:
        return Item("", AVISO, f"índice não pôde ser aberto ({type(exc).__name__})",
                    "python jarvis.py indexar")
    docs = [p for p in cfg.paths.documents.rglob("*") if p.is_file()
            and not p.name.startswith(".")] if cfg.paths.documents.exists() else []
    if n == 0:
        return Item("", AVISO, f"0 trechos indexados; {len(docs)} arquivos em data/documents",
                    "python jarvis.py indexar")
    return Item("", OK, f"{n} trechos · {len(docs)} arquivos em data/documents")


def _porta(cfg: Config) -> Item:
    from autostart import PORTA_PADRAO

    with socket.socket() as s:
        s.settimeout(0.5)
        ocupada = s.connect_ex(("127.0.0.1", PORTA_PADRAO)) == 0
    if ocupada:
        return Item("", OK, f"servidor no ar em http://127.0.0.1:{PORTA_PADRAO}")
    return Item("", AVISO, f"nada ouvindo na porta {PORTA_PADRAO}",
                "python autostart.py  (ou a tarefa agendada 'JARVIS - Assistente Local')")


def _env(cfg: Config) -> Item:
    if cfg.env_aplicado:
        return Item("", OK, "sobrepondo o config: " + ", ".join(cfg.env_aplicado))
    return Item("", OK, "nenhuma variável de ambiente sobrepõe o config.yaml")


def _plugins(cfg: Config) -> Item:
    from core.plugins import GerenciadorPlugins
    from core.tools import CAPACIDADE_DA_FERRAMENTA

    g = GerenciadorPlugins(Path(__file__).resolve().parent.parent / "plugins",
                           nomes_reservados=set(CAPACIDADE_DA_FERRAMENTA))
    if g.problemas:
        p = g.problemas[0]
        return Item("", AVISO, f"{len(g.plugins)} carregados, {len(g.problemas)} recusados",
                    f"{p['arquivo']}: {p['motivo']}")
    return Item("", OK, f"{len(g.plugins)} plugins: {', '.join(g.plugins) or '—'}")


def _skills(cfg: Config) -> Item:
    try:
        from core.skills import GerenciadorSkills
    except Exception:
        return Item("", PULADO, "módulo de skills ausente")
    g = GerenciadorSkills(Path(__file__).resolve().parent.parent / "skills")
    if g.problemas:
        p = g.problemas[0]
        return Item("", AVISO, f"{len(g.skills)} carregadas, {len(g.problemas)} recusadas",
                    f"{p['arquivo']}: {p['motivo']}")
    return Item("", OK, f"{len(g.skills)} skills: {', '.join(g.skills) or '—'}")


def _disco(cfg: Config) -> Item:
    uso = shutil.disk_usage(str(cfg.paths.models.anchor or "C:\\"))
    livre_gb = uso.free / 1e9
    if livre_gb < 10:
        return Item("", AVISO, f"{livre_gb:.0f} GB livres",
                    "um modelo novo do Ollama precisa de 4-6 GB")
    return Item("", OK, f"{livre_gb:.0f} GB livres")


def _aparelhos(cfg: Config) -> Item:
    """Aparelhos pareados e se respondem AGORA.

    A pergunta que este item responde é a que mais confunde no uso diário:
    "a TV não obedeceu — é o JARVIS ou é a TV?". Sem isso, um cabo de rede
    trocado vira uma hora de depuração no lugar errado.
    """
    from core.dispositivos import ARQUIVO_PADRAO, GerenciadorDispositivos

    reg = GerenciadorDispositivos(cfg.paths.database.parent / ARQUIVO_PADRAO)
    if not reg.nomes:
        return Item("", PULADO, "nenhum aparelho pareado",
                    "python jarvis.py tv procurar")
    partes, problemas = [], 0
    for nome in reg.nomes:
        tv = reg.cliente(nome)
        estado = tv.estado() if tv else "inacessível"
        if estado == "inacessível":
            problemas += 1
        sem_wol = "" if (tv and tv.cred.mac) else " (sem WoL)"
        partes.append(f"{nome}: {estado}{sem_wol}")
    detalhe = " · ".join(partes)
    if problemas:
        return Item("", AVISO, detalhe,
                    "aparelho desligado da tomada, ou este PC está em outra rede")
    return Item("", OK, detalhe)


def _firewall(cfg: Config) -> Item:
    """O celular só chega se o firewall deixar entrar.

    Este item existe porque o sintoma, sem ele, é mudo: do PC tudo funciona
    (tráfego local não passa pelo firewall), do celular dá "não foi possível
    aceder", e nada em log nenhum menciona firewall. Foi exatamente assim que
    aconteceu aqui.
    """
    import subprocess
    import sys

    # netsh e creationflags só existem no Windows. No Linux não há regra
    # "JARVIS painel" a procurar: dizemos só se a porta está aberta à rede.
    if sys.platform != "win32":
        if _porta_escuta_em_tudo():
            return Item("", PULADO, "Linux: porta 8765 aberta à rede; se o "
                                    "celular não conectar, confira nftables/"
                                    "iptables")
        return Item("", PULADO, "Linux: o servidor só escuta no próprio PC — "
                                "nada a liberar")

    def regra(nome: str) -> bool:
        r = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             f"name={nome}"], capture_output=True, timeout=10,
            creationflags=0x08000000)
        return nome.lower() in r.stdout.decode("cp850", "ignore").lower()

    try:
        antiga = regra("JARVIS painel")
        tailscale = regra("JARVIS painel (Tailscale)")
    except Exception as exc:
        return Item("", PULADO, f"não consegui consultar o firewall ({exc})")

    # A regra antiga abria a porta em QUALQUER perfil de rede, Wi-Fi público
    # incluído. O token segura o acesso, mas uma porta que só o Tailscale
    # alcança é um alvo a menos.
    if antiga:
        return Item("", AVISO, "a regra antiga 'JARVIS painel' abre a porta "
                               "8765 em qualquer rede, até Wi-Fi público",
                    "rode de novo abrir_porta_celular.ps1: ele troca por "
                    "regras só para o Tailscale e para a rede de casa privada")
    # Só é problema se o servidor estiver de fato aberto para a rede: em
    # 127.0.0.1 ninguém de fora tentaria entrar mesmo.
    aberto = _porta_escuta_em_tudo()
    if tailscale:
        return Item("", OK, "porta 8765 liberada só para o Tailscale e a "
                            "rede de casa (se estiver marcada como privada)")
    if not aberto:
        return Item("", PULADO, "sem regra, mas o servidor só escuta no "
                                "próprio PC — nada a liberar")
    return Item("", AVISO, "servidor aberto para a rede, mas o firewall não "
                           "tem regra para a porta 8765",
                "rode abrir_porta_celular.ps1 (clique direito > Executar com "
                "o PowerShell) — sem isso o celular não conecta")


def _porta_escuta_em_tudo(porta: int = 8765) -> bool:
    """O servidor está ouvindo em 0.0.0.0 (rede) ou só em 127.0.0.1?"""
    import subprocess
    import sys

    if sys.platform != "win32":
        try:
            import psutil

            return any(
                c.status == psutil.CONN_LISTEN and c.laddr
                and c.laddr.port == porta and c.laddr.ip in ("0.0.0.0", "::")
                for c in psutil.net_connections(kind="tcp"))
        except Exception:
            return False

    try:
        r = subprocess.run(["netstat", "-an"], capture_output=True, timeout=10,
                           creationflags=0x08000000)
        saida = r.stdout.decode("cp850", "ignore")
    except Exception:
        return False
    for linha in saida.splitlines():
        if f":{porta} " in linha and "listening" in linha.lower():
            return linha.strip().startswith(("TCP    0.0.0.0", "  TCP    0.0.0.0")) \
                or "0.0.0.0:%d" % porta in linha
    return False


def _acesso_remoto(cfg: Config) -> Item:
    """O celular só alcança o JARVIS se houver rede, token e — de preferência
    — um nome que sobreviva à troca de IP."""
    from core.remoto import enderecos_lan, token_atual

    ips = enderecos_lan()
    if not ips:
        return Item("", AVISO, "esta máquina não está em rede nenhuma",
                    "sem rede local, o celular não alcança o JARVIS")
    tem_token = bool(token_atual(cfg.paths.database.parent, criar=False))
    detalhe = f"{ips[0]}" + (" · token definido" if tem_token else " · sem token")
    if not tem_token:
        return Item("", PULADO, detalhe, "python jarvis.py celular")

    # O nome só existe enquanto o servidor está no ar e aberto à rede; aqui
    # perguntamos à rede, que é a única resposta que vale.
    nome = _nome_na_rede()
    if nome:
        return Item("", OK, f"{detalhe} · atende por {nome}")
    return Item("", OK, f"{detalhe} · sem nome na rede (o Atalho do celular "
                        f"depende do IP, que pode mudar)")


def _nome_na_rede(nome: str = "jarvis.local", timeout_s: float = 2.0) -> str:
    """Pergunta por `jarvis.local` em multicast e vê se alguém responde.

    Pergunta de verdade, e não ao sistema operacional: `Resolve-DnsName` deste
    Windows responde pelo nome da máquina mesmo quando NADA responde na rede,
    e foi essa falsa confirmação que quase deixou o celular sem rumo.
    """
    import socket
    import struct

    try:
        from interfaces.mdns import GRUPO, PORTA, _codificar_nome

        from core.remoto import enderecos_lan

        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", PORTA))
        # ENTRAR NO GRUPO, e não só na porta. Sem isto o socket escuta a
        # porta certa e nunca vê nada: a resposta vem em multicast, e
        # multicast não é entregue a quem não se inscreveu. O sintoma foi um
        # "sem nome na rede" enquanto o nome funcionava perfeitamente.
        for ip in enderecos_lan():
            try:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             socket.inet_aton(GRUPO) + socket.inet_aton(ip))
            except OSError:
                pass
        s.settimeout(timeout_s)
        pergunta = (struct.pack("!HHHHHH", 0, 0, 1, 0, 0, 0)
                    + _codificar_nome(nome) + struct.pack("!HH", 1, 1))
        s.sendto(pergunta, (GRUPO, PORTA))
        fim = time.time() + timeout_s
        while time.time() < fim:
            dados, _ = s.recvfrom(2048)
            if len(dados) > 12 and struct.unpack("!H", dados[2:4])[0] & 0x8000:
                s.close()
                return nome
    except Exception:
        pass
    return ""


VERIFICACOES = [
    ("Ollama e modelo", _ollama),
    ("VRAM", _vram),
    ("RAM", _ram),
    ("Disco", _disco),
    ("Reconhecimento (STT)", _modelo_stt),
    ("Voz (TTS)", _voz_tts),
    ("Dispositivos de áudio", _audio),
    ("Índice de documentos", _indice),
    ("Servidor", _porta),
    ("Ambiente (.env)", _env),
    ("Plugins", _plugins),
    ("Skills", _skills),
    ("Aparelhos da casa", _aparelhos),
    ("Acesso remoto", _acesso_remoto),
    ("Firewall", _firewall),
]


def diagnosticar(cfg: Config, apenas: Optional[List[str]] = None) -> Relatorio:
    rel = Relatorio()
    for nome, fn in VERIFICACOES:
        if apenas and not any(a.lower() in nome.lower() for a in apenas):
            continue
        rel.itens.append(_medir(nome, lambda fn=fn: fn(cfg)))
    return rel
