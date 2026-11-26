"""core/ordens_pc.py: ordens ao PC escritas no WhatsApp (dublês, nada corre)."""
import time

import pytest

from core import ordens_pc as o


@pytest.mark.parametrize("frase,cmd", [
    ("corre: git status", "git status"),
    ("Jarvis, corre: ls -la ~/Projetos", "ls -la ~/Projetos"),
    ("executa o comando df -h", "df -h"),
    ("roda no terminal: uname -a", "uname -a"),
    ("corre `python3 --version`", "python3 --version"),
    ("terminal: echo Olá", "echo Olá"),
    ("$ free -h", "free -h"),
    ("Executa: Echo MaiúSculas", "Echo MaiúSculas"),       # o comando não muda de caixa
])
def test_comandos(frase, cmd):
    p = o.detectar(frase)
    assert p is not None and p.tipo == "comando" and p.comando == cmd


@pytest.mark.parametrize("frase", [
    "corre bem o teu dia?", "o comando da TV não funciona", "quanto custa um terminal?",
    "executa a música", "cria uma lista de compras", "projeto de vida", "corre",
    "cria um projeto", "como estás?", "que horas são?",
])
def test_conversa_nao_e_ordem(frase):
    assert o.detectar(frase) is None


def test_projetos_e_ficheiros():
    p = o.detectar("cria um projeto: API em FastAPI para gerir tarefas, com testes")
    assert p.tipo == "projeto" and "FastAPI" in p.descricao
    p = o.detectar("Jarvis, faz um projeto chamado loja-online de uma loja de roupa")
    assert p.tipo == "projeto" and p.nome == "loja-online"
    p = o.detectar("cria o ficheiro ~/scripts/backup.sh que faz backup dos Documentos")
    assert p.tipo == "ficheiro" and p.caminho == "~/scripts/backup.sh"
    p = o.detectar("cria um script limpar.py que apaga ficheiros .tmp antigos")
    assert p.tipo == "ficheiro" and p.caminho == "~/Projetos/ficheiros/limpar.py"
    assert o.detectar("como está o projeto?").tipo == "estado"
    # O pedido do agente antigo (Windows) também vira projeto, se lhe for passado.
    from core.agente_codigo import detectar_projeto
    p = o.detectar("cria um site para um café chamado Ember", detectar_projeto)
    assert p.tipo == "projeto"
    assert o.detectar("cria um site para um café chamado Ember") is None


class Exec:
    def __init__(self):
        self.pedidos = []

    def __call__(self, cmd):
        self.pedidos.append(cmd)
        a = cmd["action"]
        if a == "run_command":
            return {"ok": True, "codigo": 0, "saida": "tudo bem\n", "stderr": "", "local": "~"}
        if a in ("create_project", "create_file"):
            return {"ok": True, "job": "j1", "local": "~/Projetos/loja", "estado": "a trabalhar"}
        return {"ok": False, "erro": "?"}


def ordens(**kw):
    ex, avisos = Exec(), []
    estados = iter(kw.pop("estados", [{"estado": "a trabalhar", "ok": True}]))
    op = o.OrdensPC(notificar=avisos.append, executar=ex,
                    estado_job=lambda j: next(estados), intervalo_s=0.01, **kw)
    return op, ex, avisos


def test_comando_que_so_le_corre_logo_e_mostra_a_saida():
    op, ex, _ = ordens()
    r = op.tratar("corre: git status")
    assert ex.pedidos == [{"action": "run_command", "command": "git status"}]
    assert r.startswith("✔ `git status` em ~ (código 0)") and "tudo bem" in r


def test_comando_que_mexe_pede_sim():
    op, ex, _ = ordens()
    r = op.tratar("corre: rm notas_velhas.txt")
    assert "Confirma?" in r and not ex.pedidos and op.aguardando
    assert op.responder("não") == "Cancelado: não corri nada." and not ex.pedidos
    op.tratar("$ echo x > a.txt")
    assert op.aguardando
    r = op.responder("sim")
    assert ex.pedidos[-1]["command"] == "echo x > a.txt" and r.startswith("✔")
    # Uma ordem nova não confirma a pendente: a pendente cai.
    op.tratar("corre: git push")
    assert op.responder("que horas são?") is None and not op.aguardando
    # O "sim" expira em 3 min.
    agora = [1000.0]
    op2, ex2, _ = ordens(relogio=lambda: agora[0])
    op2.tratar("corre: mv a b")
    agora[0] += o.PRAZO_SIM_S + 1
    assert not op2.aguardando and op2.responder("sim") is None and not ex2.pedidos


def test_pela_voz_nada_de_terminal_e_projeto_pede_sim():
    op, ex, _ = ordens()
    r = op.tratar("corre: ls", origem="voz")
    assert "só por escrito" in r and not ex.pedidos
    r = op.tratar("cria um projeto: jogo da velha em Python", origem="voz")
    assert "Confirma?" in r and not ex.pedidos
    op.responder("sim")
    assert ex.pedidos[-1]["action"] == "create_project"


def test_projeto_responde_logo_e_avisa_no_fim_so_com_local_e_checklist():
    fim = {"estado": "concluído", "ok": True, "local": "~/Projetos/loja",
           "checklist": ["Pasta do projeto: ~/Projetos/loja", "Estrutura criada: 4 pastas (src/, tests/)",
                         "21 ficheiros criados", "Testes corridos pelo JARVIS: 12 passed"]}
    op, ex, avisos = ordens(estados=[{"estado": "a trabalhar", "ok": True}, fim])
    r = op.tratar("cria um projeto chamado loja de uma loja online em Flask")
    assert "~/Projetos/loja" in r and "Aviso aqui" in r
    assert ex.pedidos[0] == {"action": "create_project", "name": "loja", "wait": False,
                             "description": "cria um projeto chamado loja de uma loja online em Flask"}
    assert "a trabalhar" in op.tratar("como está o projeto?")
    for _ in range(200):
        if avisos:
            break
        time.sleep(0.01)
    assert avisos == ["✔ Pronto: ~/Projetos/loja\n• Estrutura criada: 4 pastas (src/, tests/)\n"
                      "• 21 ficheiros criados\n• Testes corridos pelo JARVIS: 12 passed"]
    assert op.tratar("como está o projeto?") == "Não há nenhum projeto a ser criado agora."


def test_ficheiro_vai_ao_claude_com_o_caminho():
    op, ex, _ = ordens()
    op.tratar("cria o ficheiro ~/scripts/backup.sh que faz backup dos Documentos")
    assert ex.pedidos[0]["action"] == "create_file"
    assert ex.pedidos[0]["path"] == "~/scripts/backup.sh" and ex.pedidos[0]["wait"] is False


def test_formatar_comando():
    r = o.formatar_comando("ls x", {"ok": False, "codigo": 2, "saida": "",
                                    "stderr": "ls: x: não existe", "local": "~"})
    assert r == "✘ `ls x` em ~ (código 2)\n```\nls: x: não existe\n```"
    r = o.formatar_comando("sleep 99", {"ok": False, "codigo": None, "saida": "",
                                        "erro": "passou o prazo de 60 s e foi parado", "local": "~"})
    assert "passou o prazo" in r
    grande = o.formatar_comando("yes", {"ok": True, "codigo": 0, "saida": "y\n" * 5000, "local": "~"})
    assert len(grande) < o.SAIDA_WHATSAPP + 100
    assert o.formatar_comando("sudo x", {"ok": False, "action": "run_command",
                                         "erro": "não corro isso: sudo"}) == "✘ não corro isso: sudo"


def test_recusa_do_computer_use_chega_ao_whatsapp():
    def ex(cmd):
        return {"ok": False, "action": "run_command", "erro": "não corro isso: comandos de administrador"}
    op = o.OrdensPC(executar=ex, estado_job=lambda j: {})
    # O que o Computer Use recusaria nem chega a pedir "sim".
    r = op.tratar("corre: sudo apt update")
    assert r.startswith("✘ Não corro isso: comandos de administrador") and not op.aguardando
    assert op.tratar("corre: rm -rf ~").startswith("✘ Não corro isso")
    # E se mesmo assim o Computer Use recusar, a recusa chega ao WhatsApp.
    assert op.tratar("corre: ls") == "✘ não corro isso: comandos de administrador"


def test_resposta_formatada_nao_e_limpa_para_a_siri():
    from interfaces.app import _texto_formatado
    assert _texto_formatado("✔ `ls` em ~ (código 0)\n```\na\nb\n```")
    assert _texto_formatado("⚠ Vou correr no PC: `rm x`\nConfirma?")
    assert not _texto_formatado("São 17 horas 😊")


def test_a_vps_sabe_que_e_do_pc():
    from core.tools import pedido_do_pc
    assert pedido_do_pc("corre: git status") == "correr comandos no terminal"
    assert pedido_do_pc("cria um projeto: API de tarefas em Flask") == \
        "criar projetos e ficheiros com o Claude Code"
    assert pedido_do_pc("que horas são?") is None
