"""Servidor MCP do JARVIS, por stdio: o Claude Code e o Claude Desktop usam
os lembretes, notas, hábitos e o foco do JARVIS, e mostram mensagens no painel.

    python -m interfaces.mcp_jarvis          (a partir da pasta do projeto)
    python <projeto>/interfaces/mcp_jarvis.py  (de qualquer pasta)

Como ligar: docs/MCP.md.

JSON-RPC 2.0 À MÃO, SEM DEPENDÊNCIAS
O transporte stdio do MCP é uma mensagem JSON por linha, e um servidor só de
ferramentas precisa de quatro métodos: initialize, tools/list, tools/call e
ping. O SDK oficial puxaria pydantic novo, anyio e companhia para dentro do
venv do JARVIS — que tem pyarrow fixado por causa do Smart App Control e
não ganha nada em trocar de versões por isto.

STDOUT É SÓ DO PROTOCOLO
Qualquer `print` perdido (de um import, de um aviso) corromperia a conversa
com o Claude. O stdout real fica guardado para as respostas e `sys.stdout`
passa a apontar para o stderr, que o Claude mostra como registo.

DOIS CAMINHOS, CONFORME O QUE É
  - dados que vivem em ficheiro (lembretes em agenda.db, notas e hábitos na
    memória permanente de jarvis.db): escritos DIRETO, funcionam com o
    JARVIS desligado. O agendador do JARVIS lê agenda.db a cada minuto, por
    isso um lembrete criado aqui toca na hora.
  - o que vive no processo do JARVIS (o foco, o painel, as listas de outro
    módulo): pelo servidor local http://127.0.0.1:8765. O foco vai como a
    frase falada ("foco de 25 minutos") por /api/falar — o mesmo caminho do
    celular — e herda o aviso por voz e WhatsApp no fim.

O QUE NÃO ESTÁ AQUI, DE PROPÓSITO
Nada de "executar comando", "abrir programa" ou "correr rotina": um servidor
MCP é chamado por um modelo, e dar a um modelo o comando livre do PC por esta
porta contornaria o portão de segurança da voz inteiro.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:        # corrido como script, de outra pasta
    sys.path.insert(0, str(RAIZ))

VERSAO_PROTOCOLO = "2025-06-18"
PROTOCOLOS = {"2024-11-05", "2025-03-26", "2025-06-18"}
URL_PADRAO = "http://127.0.0.1:8765"

ERRO_PARSE, ERRO_PEDIDO, ERRO_METODO, ERRO_PARAMS, ERRO_INTERNO = (
    -32700, -32600, -32601, -32602, -32603)


class FalhaFerramenta(Exception):
    """Erro que vai para o Claude como resultado com isError, não como erro
    de protocolo: o modelo lê-o e pode corrigir o pedido."""


def _texto(schema_props: dict, obrigatorios: List[str]) -> dict:
    return {"type": "object", "properties": schema_props,
            "required": obrigatorios, "additionalProperties": False}


def pasta_de_dados() -> Path:
    """JARVIS_MCP_DADOS (testes) ou a pasta da base no config.yaml."""
    env = os.environ.get("JARVIS_MCP_DADOS")
    if env:
        return Path(env)
    try:
        from core.config import load_config

        return load_config().paths.database.parent
    except Exception:
        return RAIZ / "data"


def _http_json(url: str, corpo: dict, timeout: float) -> dict:
    dados = json.dumps(corpo).encode("utf-8")
    pedido = urllib.request.Request(url, data=dados, method="POST",
                                    headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(pedido, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


class ServidorMCP:
    def __init__(self, pasta: Optional[Path] = None, url: Optional[str] = None,
                 http: Callable[[str, dict, float], dict] = _http_json):
        self.pasta = Path(pasta) if pasta else pasta_de_dados()
        self.url = (url or os.environ.get("JARVIS_MCP_URL") or URL_PADRAO).rstrip("/")
        self.http = http
        self.iniciado = False
        self.ferramentas = self._definir_ferramentas()

    # ---------------------------------------------------------- recursos
    def _memoria(self):
        from core.memoria_permanente import MemoriaPermanente

        return MemoriaPermanente(self.pasta / "jarvis.db")

    def _agendador(self):
        from core.agendador import Agendador

        return Agendador(self.pasta / "agenda.db")

    def _falar_ao_jarvis(self, frase: str) -> str:
        """Uma frase ao JARVIS em execução, sem voz no PC; devolve a resposta."""
        try:
            r = self.http(self.url + "/api/falar",
                          {"texto": frase, "falar": False, "esperar": True,
                           "limite_s": 20}, 25.0)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise FalhaFerramenta(
                f"o JARVIS não está a correr em {self.url} ({exc}); "
                "o foco e as listas vivem no processo dele") from exc
        if not r.get("ok", True) and r.get("erro"):
            raise FalhaFerramenta(str(r["erro"]))
        return str(r.get("texto") or r.get("resposta") or "feito")

    # ------------------------------------------------------- ferramentas
    def _definir_ferramentas(self) -> Dict[str, dict]:
        f: Dict[str, dict] = {}

        def reg(nome, descricao, schema, funcao):
            f[nome] = {"definicao": {"name": nome, "description": descricao,
                                     "inputSchema": schema},
                       "funcao": funcao}

        texto = {"type": "string"}
        reg("adicionar_lembrete",
            "Cria um lembrete no JARVIS (fala no PC e manda para o WhatsApp na hora). "
            "'quando' em português ('daqui a 20 minutos', 'amanhã às 9', 'às 15h30', "
            "'todo dia às 8') ou ISO 8601 ('2026-10-23T15:00').",
            _texto({"texto": texto, "quando": texto}, ["texto", "quando"]),
            self._adicionar_lembrete)
        reg("listar_lembretes", "Lista os lembretes e tarefas agendadas ativas do JARVIS.",
            _texto({}, []), self._listar_lembretes)
        reg("adicionar_nota", "Guarda uma nota rápida no JARVIS.",
            _texto({"texto": texto}, ["texto"]), self._adicionar_nota)
        reg("procurar_notas", "Procura nas notas do JARVIS por palavras.",
            _texto({"termo": texto}, ["termo"]), self._procurar_notas)
        reg("listar_notas", "Lista as notas mais recentes do JARVIS.",
            _texto({"limite": {"type": "integer", "minimum": 1, "maximum": 100}}, []),
            self._listar_notas)
        reg("marcar_habito", "Marca um hábito como feito hoje e devolve a sequência de dias.",
            _texto({"nome": texto}, ["nome"]), self._marcar_habito)
        reg("ver_habitos", "Mostra os hábitos e as sequências (ou só um, pelo nome).",
            _texto({"nome": texto}, []), self._ver_habitos)
        reg("iniciar_foco", "Começa um temporizador de foco no JARVIS (precisa do JARVIS a correr).",
            _texto({"minutos": {"type": "integer", "minimum": 1, "maximum": 240},
                    "tema": texto}, ["minutos"]), self._iniciar_foco)
        reg("estado_foco", "Quanto falta no foco atual do JARVIS.",
            _texto({}, []), lambda a: self._falar_ao_jarvis("quanto falta no foco?"))
        reg("cancelar_foco", "Cancela o foco atual do JARVIS.",
            _texto({}, []), lambda a: self._falar_ao_jarvis("cancela o foco"))
        reg("mostrar_mensagem",
            "Mostra uma mensagem curta no painel do JARVIS (sem a falar). Útil para "
            "avisar que uma tarefa terminou.",
            _texto({"texto": texto}, ["texto"]), self._mostrar_mensagem)
        # PONTO DE EXTENSÃO: as listas são de core/listas.py. Só aparecem
        # quando ele existe. A frase é montada e passa pelo detetor DELE (o
        # que ele entende por voz, entende aqui) e corre direto na memória,
        # como as notas — sem precisar do JARVIS de pé.
        if importlib.util.find_spec("core.listas") is not None:
            reg("adicionar_a_lista", "Acrescenta um item a uma lista do JARVIS "
                "(compras, tarefas, filmes…).",
                _texto({"item": texto, "lista": texto}, ["item", "lista"]),
                lambda a: self._lista(f"adiciona {self._arg(a, 'item', 120)} "
                                      f"à lista de {self._arg(a, 'lista', 30)}"))
            reg("ver_lista", "Lê uma lista do JARVIS.",
                _texto({"lista": texto}, ["lista"]),
                lambda a: self._lista(f"o que tenho na lista de {self._arg(a, 'lista', 30)}?"))
        return f

    def _lista(self, frase: str) -> str:
        from core import listas

        pedido = listas.detectar(frase)
        if pedido is None:
            raise FalhaFerramenta(f"não percebi o pedido de lista: {frase}")
        return listas.executar(pedido, self._memoria())

    @staticmethod
    def _arg(args: dict, nome: str, maximo: int = 300) -> str:
        valor = args.get(nome)
        if not isinstance(valor, str) or not valor.strip():
            raise FalhaFerramenta(f"falta o argumento '{nome}'")
        return " ".join(valor.split())[:maximo]

    def _adicionar_lembrete(self, a: dict) -> str:
        from core.tools import detectar_agendamento

        texto, quando = self._arg(a, "texto"), self._arg(a, "quando", 80)
        ag = None
        try:
            alvo = datetime.fromisoformat(quando)
            ag = ("once", alvo.isoformat(timespec="minutes"), texto)
        except ValueError:
            ag = (detectar_agendamento(f"me lembra {quando} de {texto}")
                  or detectar_agendamento(f"{quando} {texto}"))
        if ag is None:
            raise FalhaFerramenta(f"não percebi quando: '{quando}'")
        tipo, valor, _ = ag
        pergunta = f"lembrete: {texto}" if tipo == "once" else texto
        try:
            t = self._agendador().criar(pergunta, tipo, valor, falar=True)
        except ValueError as exc:
            raise FalhaFerramenta(f"não consegui agendar: {exc}") from exc
        return f"Lembrete criado para {t.para_json()['proxima_txt']}: {texto}"

    def _listar_lembretes(self, a: dict) -> str:
        tarefas = self._agendador().listar(estado="ativa")
        if not tarefas:
            return "Não há lembretes ativos."
        return "\n".join(f"- {t.para_json()['proxima_txt']} ({t.tipo}): {t.pergunta}"
                         for t in tarefas)

    def _adicionar_nota(self, a: dict) -> str:
        from core.produtividade import Notas

        nota = Notas(self._memoria()).anotar(self._arg(a, "texto", 480))
        if nota is None:
            raise FalhaFerramenta("nota curta demais")
        return f"Nota guardada: {nota.texto}"

    def _procurar_notas(self, a: dict) -> str:
        from core.produtividade import Notas

        achadas = Notas(self._memoria()).procurar(self._arg(a, "termo"), limite=10)
        if not achadas:
            return "Nenhuma nota encontrada."
        return "\n".join(f"- [{n.para_json()['quando']}] {n.texto}" for n in achadas)

    def _listar_notas(self, a: dict) -> str:
        from core.produtividade import Notas

        limite = a.get("limite", 20)
        if isinstance(limite, bool) or not isinstance(limite, int) or not 1 <= limite <= 100:
            limite = 20
        notas = Notas(self._memoria()).listar(limite=limite)
        if not notas:
            return "Ainda não há notas."
        return "\n".join(f"- [{n.para_json()['quando']}] {n.texto}" for n in notas)

    def _marcar_habito(self, a: dict) -> str:
        from core.produtividade import Habitos

        nome = self._arg(a, "nome", 60)
        try:
            novo, seq = Habitos(self._memoria()).marcar(nome)
        except ValueError as exc:
            raise FalhaFerramenta(str(exc)) from exc
        estado = "marcado" if novo else "já estava marcado hoje"
        return f"Hábito {nome} {estado}. Sequência: {seq} dia(s) seguidos."

    def _ver_habitos(self, a: dict) -> str:
        from core.produtividade import Habitos

        habitos = Habitos(self._memoria())
        nome = a.get("nome")
        nomes = [nome] if isinstance(nome, str) and nome.strip() else habitos.nomes()
        if not nomes:
            return "Ainda não há hábitos marcados."
        linhas = []
        for n in nomes:
            seq, hoje = habitos.sequencia(n)
            linhas.append(f"- {n}: {seq} dia(s) seguidos{'' if hoje else ' (falta hoje)'}")
        return "\n".join(linhas)

    def _iniciar_foco(self, a: dict) -> str:
        minutos = a.get("minutos")
        if isinstance(minutos, bool) or not isinstance(minutos, int) or not 1 <= minutos <= 240:
            raise FalhaFerramenta("minutos tem de ser um inteiro de 1 a 240")
        tema = a.get("tema")
        sobre = (f" para {' '.join(tema.split())[:60]}"
                 if isinstance(tema, str) and tema.strip() else "")
        return self._falar_ao_jarvis(f"foco de {minutos} minutos{sobre}")

    def _mostrar_mensagem(self, a: dict) -> str:
        texto = self._arg(a, "texto", 500)
        try:
            r = self.http(self.url + "/api/mostrar", {"texto": texto, "origem": "Claude"}, 3.0)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise FalhaFerramenta(f"o painel do JARVIS não está de pé em {self.url} ({exc})") from exc
        if not r.get("ok"):
            raise FalhaFerramenta(str(r.get("erro") or "o painel recusou a mensagem"))
        return "Mensagem mostrada no painel do JARVIS."

    # ---------------------------------------------------------- protocolo
    @staticmethod
    def _resposta(id_, resultado) -> dict:
        return {"jsonrpc": "2.0", "id": id_, "result": resultado}

    @staticmethod
    def _erro(id_, codigo: int, mensagem: str) -> dict:
        return {"jsonrpc": "2.0", "id": id_, "error": {"code": codigo, "message": mensagem}}

    def tratar(self, msg) -> Optional[dict]:
        """Uma mensagem JSON-RPC -> a resposta (ou None, para notificações)."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" \
                or not isinstance(msg.get("method"), str):
            return self._erro(msg.get("id") if isinstance(msg, dict) else None,
                              ERRO_PEDIDO, "pedido JSON-RPC inválido")
        metodo, id_ = msg["method"], msg.get("id")
        notificacao = "id" not in msg
        params = msg.get("params") or {}
        if notificacao:
            if metodo == "notifications/initialized":
                self.iniciado = True
            return None                       # notificações não têm resposta
        if not isinstance(params, dict):
            return self._erro(id_, ERRO_PARAMS, "params tem de ser um objeto")

        if metodo == "initialize":
            pedido = params.get("protocolVersion")
            return self._resposta(id_, {
                "protocolVersion": pedido if pedido in PROTOCOLOS else VERSAO_PROTOCOLO,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "jarvis", "version": "1.0.0"},
                "instructions": ("Ferramentas do assistente pessoal JARVIS do Tiago: "
                                 "lembretes, notas, hábitos, foco e mensagens no painel."),
            })
        if metodo == "ping":
            return self._resposta(id_, {})
        if metodo == "tools/list":
            return self._resposta(id_, {"tools": [f["definicao"]
                                                  for f in self.ferramentas.values()]})
        if metodo == "tools/call":
            nome = params.get("name")
            args = params.get("arguments") or {}
            if nome not in self.ferramentas:
                return self._erro(id_, ERRO_PARAMS, f"ferramenta desconhecida: {nome}")
            if not isinstance(args, dict):
                return self._erro(id_, ERRO_PARAMS, "arguments tem de ser um objeto")
            try:
                texto, erro = str(self.ferramentas[nome]["funcao"](args)), False
            except FalhaFerramenta as exc:
                texto, erro = str(exc), True
            except Exception as exc:          # nunca derruba o servidor
                texto, erro = f"{type(exc).__name__}: {exc}", True
            return self._resposta(id_, {"content": [{"type": "text", "text": texto}],
                                        "isError": erro})
        return self._erro(id_, ERRO_METODO, f"método desconhecido: {metodo}")

    def tratar_linha(self, linha: str) -> Optional[str]:
        linha = (linha or "").strip()
        if not linha:
            return None
        try:
            msg = json.loads(linha)
        except json.JSONDecodeError:
            return json.dumps(self._erro(None, ERRO_PARSE, "JSON inválido"))
        if isinstance(msg, list):             # lote (versões antigas do protocolo)
            respostas = [r for r in (self.tratar(m) for m in msg) if r is not None]
            return json.dumps(respostas, ensure_ascii=False) if respostas else None
        r = self.tratar(msg)
        return json.dumps(r, ensure_ascii=False) if r is not None else None

    def servir(self, entrada, saida) -> None:
        """Lê linhas de `entrada` (bytes) e escreve respostas em `saida` (bytes)."""
        for bruto in entrada:
            resposta = self.tratar_linha(bruto.decode("utf-8", errors="replace"))
            if resposta is not None:
                saida.write(resposta.encode("utf-8") + b"\n")
                saida.flush()


def main() -> None:
    protocolo = sys.stdout.buffer
    sys.stdout = sys.stderr                  # ver o topo: stdout é só do protocolo
    ServidorMCP().servir(sys.stdin.buffer, protocolo)


if __name__ == "__main__":
    main()
