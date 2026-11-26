#!/usr/bin/env python3
"""Bateria AO VIVO do Computer Use: missões reais em apps e sites deste PC.

    .venv/bin/python scripts/bateria_computer_use.py            # todas
    .venv/bin/python scripts/bateria_computer_use.py chrome     # só as que têm "chrome" no nome

Cada missão abre a app, dá ordens ao core/computer_use.py (as mesmas que o
telemóvel ou a API mandariam) e confere o resultado POR FORA: o ficheiro
existe, o título da janela mudou, a página registou o clique. O "ok" do
próprio Computer Use não chega para passar.

Mexe no rato e no teclado durante uns minutos. Rato no canto superior
esquerdo = fail-safe, pára tudo.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, List, Optional

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from core import computer_use as cu  # noqa: E402

PASTA = Path(tempfile.mkdtemp(prefix="bateria_cu_"))
CHROME_PERFIL = PASTA / "chrome-perfil"
LOG: List[str] = []


def log(t: str) -> None:
    print(t, flush=True)
    LOG.append(t)


class PassoFalhou(RuntimeError):
    pass


def cmd(c: dict, opcional: bool = False) -> dict:
    """Uma ordem ao Computer Use. Se falhar, a missão pára aqui (a não ser
    que o passo seja opcional): carregar em Enter depois de um passo falhado
    executou o comando errado no VS Code (bateria de 26/11)."""
    r = cu.padrao().executar(c)
    resumo = {k: r[k] for k in ("ok", "px", "tentativas", "verificado", "erro", "ms") if k in r}
    if "encontrado" in r:
        resumo["achou"] = f'{r["encontrado"]["texto"]!r}/{r["encontrado"]["fonte"]}'
    log(f"    {c.get('action')} {c.get('target_description') or c.get('keys') or c.get('text', '')!s:.40} -> {json.dumps(resumo, ensure_ascii=False)}")
    if not r.get("ok") and not opcional:
        raise PassoFalhou(r.get("erro") or "passo falhou")
    return r


def titulo() -> str:
    return cu.padrao().backend.janela_ativa()


def esperar(cond: Callable[[], bool], s: float = 10.0) -> bool:
    fim = time.time() + s
    while time.time() < fim:
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def esperar_titulo(trecho: str, s: float = 12.0) -> bool:
    return esperar(lambda: trecho.lower() in titulo().lower(), s)


def lancar(*args: str, env: Optional[dict] = None) -> subprocess.Popen:
    return subprocess.Popen(list(args), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, env=env)


def fechar(p: Optional[subprocess.Popen]) -> None:
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except Exception:
            p.kill()


def chrome(url: str) -> subprocess.Popen:
    """Chrome num perfil à parte: não toca nos separadores nem nas contas do dono."""
    p = lancar("google-chrome", f"--user-data-dir={CHROME_PERFIL}", "--no-first-run",
               "--no-default-browser-check", "--disable-features=Translate",
               "--window-position=200,80", "--window-size=1400,900", "--new-window", url)
    return p


# ---------------------------------------------------------------- páginas
FORM = """<!doctype html><html lang=pt><meta charset=utf-8><title>Formulario CU</title>
<style>body{font:22px sans-serif;margin:40px;background:#fff}label{display:block;margin:18px 0}
input[type=text]{font:22px sans-serif;padding:8px;width:420px}button{font:24px sans-serif;padding:10px 30px}
select{font:22px sans-serif}#zona{width:300px;height:160px;border:3px dashed #888;margin-top:20px;padding:10px}
#caixa{width:110px;height:60px;background:orange;cursor:move;user-select:none;padding:8px}</style>
<h1>Pedido de teste</h1>
<label>Nome <input id=nome type=text placeholder="Escreva o seu nome"></label>
<label><input id=termos type=checkbox> Aceito os termos</label>
<label>Cor <select id=cor><option>Azul</option><option>Verde</option></select></label>
<button id=env onclick="document.title='OK '+nome.value+' termos='+(termos.checked?1:0)+' cor='+cor.value">Enviar pedido</button>
<div id=caixa>Arrastar</div><div id=zona>Largar aqui</div>
<script>
let a=null;caixa.onmousedown=e=>{a={x:e.clientX-caixa.offsetLeft,y:e.clientY-caixa.offsetTop};caixa.style.position='absolute'};
onmousemove=e=>{if(a){caixa.style.left=(e.clientX-a.x)+'px';caixa.style.top=(e.clientY-a.y)+'px'}};
onmouseup=e=>{if(!a)return;a=null;const r=zona.getBoundingClientRect(),c=caixa.getBoundingClientRect();
 const cx=c.left+c.width/2,cy=c.top+c.height/2;if(cx>r.left&&cx<r.right&&cy>r.top&&cy<r.bottom)document.title='LARGADO';};
</script></html>"""


# ---------------------------------------------------------------- missões
def m_terminal() -> bool:
    alvo = PASTA / "teste_terminal.txt"
    p = lancar("xfce4-terminal", f"--working-directory={PASTA}", "--title=CU-Terminal",
               "--geometry=100x25+300+200", "--disable-server")
    try:
        if not esperar_titulo("CU-Terminal"):
            log("    a janela do terminal não apareceu"); return False
        time.sleep(0.8)
        cmd({"action": "type_text", "text": "echo 'Olá ação ✓' > teste_terminal.txt"})
        cmd({"action": "hotkey", "keys": ["enter"]})
        return esperar(lambda: alvo.read_text(encoding="utf-8").strip() == "Olá ação ✓", 5)
    finally:
        fechar(p)


def m_thunar_pasta() -> bool:
    (PASTA / "Relatorio_Final").mkdir(exist_ok=True)
    (PASTA / "Relatorio_Final" / "dentro.txt").write_text("x")
    p = lancar("thunar", str(PASTA))
    try:
        if not esperar_titulo(PASTA.name):
            log("    o Thunar não abriu"); return False
        time.sleep(1.0)
        r = cmd({"action": "double_click", "target_description": "Relatorio_Final",
                 "verify_success": True})
        return r.get("ok") and esperar_titulo("Relatorio_Final", 5)
    finally:
        fechar(p)


def m_thunar_menu() -> bool:
    p = lancar("thunar", str(PASTA))
    try:
        if not esperar_titulo(PASTA.name):
            return False
        time.sleep(1.0)
        r = cmd({"action": "click_element", "target_description": "Ficheiro",
                 "verify_success": True}, opcional=True)
        if not r.get("ok"):
            r = cmd({"action": "click_element", "target_description": "File", "verify_success": True})
        cmd({"action": "hotkey", "keys": ["esc"]}, opcional=True)
        return bool(r.get("ok"))
    finally:
        fechar(p)


def m_chrome_formulario() -> bool:
    pag = PASTA / "form.html"
    pag.write_text(FORM, encoding="utf-8")
    p = chrome(pag.as_uri())
    try:
        if not esperar_titulo("Formulario CU", 20):
            log("    o Chrome não abriu a página"); return False
        time.sleep(1.5)
        cmd({"action": "click_element", "target_description": "Escreva o seu nome"})
        cmd({"action": "type_text", "text": "Tiago Sá"})
        cmd({"action": "click_element", "target_description": "Aceito os termos"})
        cmd({"action": "click_element", "target_description": "botão Enviar pedido",
             "verify_success": True})
        ok = esperar_titulo("OK Tiago Sá termos=1", 5)
        if not ok:
            log(f"    título: {titulo()!r}")
        return ok
    finally:
        fechar(p)


def m_chrome_arrastar() -> bool:
    pag = PASTA / "form.html"
    pag.write_text(FORM, encoding="utf-8")
    p = chrome(pag.as_uri())
    try:
        if not esperar_titulo("Formulario CU", 20):
            return False
        time.sleep(1.5)
        loc = cmd({"action": "locate", "target_description": "Arrastar"})
        zona = cmd({"action": "locate", "target_description": "Largar aqui"})
        if not (loc.get("ok") and zona.get("ok")):
            return False
        cmd({"action": "drag_and_drop", "coordinates": loc["coordinates"],
             "to": {"x": zona["coordinates"]["x"], "y": zona["coordinates"]["y"] + 0.03}})
        ok = esperar_titulo("LARGADO", 4)
        if not ok:
            log(f"    título: {titulo()!r}")
        return ok
    finally:
        fechar(p)


def m_chrome_site_publico() -> bool:
    p = chrome("https://example.com/")
    try:
        if not esperar_titulo("Example Domain", 25):
            log("    example.com não abriu (sem rede?)"); return False
        time.sleep(1.5)
        r = cmd({"action": "click_element", "target_description": "Learn more", "verify_success": True},
                opcional=True)
        if not r.get("ok"):
            r = cmd({"action": "click_element", "target_description": "More information",
                     "verify_success": True})
        # O link leva à IANA ("Example Domains"): o título tem de mudar de facto.
        ok = esperar(lambda: "example domain -" not in titulo().lower(), 12)
        log(f"    título depois: {titulo()!r}")
        return ok
    finally:
        fechar(p)


def m_chrome_pesquisa_wikipedia() -> bool:
    p = chrome("https://pt.wikipedia.org/wiki/Wikip%C3%A9dia:P%C3%A1gina_principal")
    try:
        if not esperar_titulo("Wikipédia", 25):
            log("    a Wikipédia não abriu"); return False
        time.sleep(2.0)
        r = cmd({"action": "click_element", "target_description": "Pesquisar na Wikipédia"}, opcional=True)
        if not r.get("ok"):
            r = cmd({"action": "click_element", "target_description": "Pesquisar"})
        cmd({"action": "type_text", "text": "Aveiro"})
        cmd({"action": "hotkey", "keys": ["enter"]})
        ok = esperar_titulo("Aveiro", 15)
        log(f"    título depois: {titulo()!r}")
        return ok
    finally:
        fechar(p)


def m_definicoes() -> bool:
    p = lancar("xfce4-settings-manager")
    try:
        if not esperar(lambda: "settings" in titulo().lower() or "defini" in titulo().lower(), 12):
            log(f"    o gestor de definições não abriu ({titulo()!r})"); return False
        time.sleep(1.5)
        r = cmd({"action": "click_element", "target_description": "Aparência", "verify_success": True},
                opcional=True)
        if not r.get("ok"):
            r = cmd({"action": "click_element", "target_description": "Appearance",
                     "verify_success": True})
        ok = esperar(lambda: "apar" in titulo().lower() or "appear" in titulo().lower(), 8)
        log(f"    título depois: {titulo()!r}")
        cmd({"action": "hotkey", "keys": ["esc"]})
        return ok
    finally:
        fechar(p)
        subprocess.run(["pkill", "-f", "^xfce4-appearance-settings"], capture_output=True)


def m_vscode_menu() -> bool:
    if not shutil.which("code"):
        return True
    p = lancar("code", "--new-window", "--disable-extensions", "--user-data-dir",
               str(PASTA / "vscode"), str(PASTA))
    try:
        if not esperar(lambda: "visual studio code" in titulo().lower(), 30):
            log(f"    o VS Code não abriu ({titulo()!r})"); return False
        time.sleep(3)
        # Num perfil novo o VS Code abre um diálogo modal de boas-vindas com
        # "Continue with GitHub" já focado: o Enter da 1.ª bateria carregou
        # nele (abriu o login do GitHub). Uma pessoa fecha-o primeiro.
        if cmd({"action": "wait_for", "target_description": "Continue without Signing In",
                "timeout_s": 6}, opcional=True).get("ok"):
            cmd({"action": "click_element", "target_description": "Continue without Signing In",
                 "verify_success": True})
        # 2.ª página das boas-vindas ("Make It Yours", temas): "Get Started".
        if cmd({"action": "wait_for", "target_description": "Get Started", "timeout_s": 4},
               opcional=True).get("ok"):
            cmd({"action": "click_element", "target_description": "Get Started",
                 "verify_success": True})
        # A paleta tem de abrir mesmo (o atalho repete-se se não abriu).
        cmd({"action": "hotkey", "keys": ["ctrl", "shift", "p"], "verify_success": True})
        cmd({"action": "type_text", "text": "New Untitled Text File",
             "wait_for": "New Untitled Text File"})
        # Enter executava o 1.º da lista, que é "File: Compare New Untitled
        # Text Files" (abria um diff). Clica-se na opção EXATA.
        cmd({"action": "click_element", "target_description": "File: New Untitled Text File",
             "verify_success": True})
        time.sleep(1.0)
        cmd({"action": "type_text", "text": "escrito pelo JARVIS"})
        ok = esperar(lambda: "untitled-1 " in titulo().lower() and "↔" not in titulo(), 5)
        log(f"    título depois: {titulo()!r}")
        return ok
    finally:
        fechar(p)
        subprocess.run(["pkill", "-f", f"user-data-dir {PASTA}/vscode"], capture_output=True)


def m_comandos_e_ficheiros() -> bool:
    """As permissões novas (core/acoes_pc.py): comando, criar e editar ficheiro,
    e as recusas (sudo, ~/.ssh). A resposta nunca traz o conteúdo."""
    pasta = Path.home() / f".bateria_cu_{os.getpid()}"
    try:
        r = cmd({"action": "run_command", "command": "echo $((6*7))", "cwd": "~"})
        ok = r.get("saida", "").strip() == "42"
        r = cmd({"action": "write_file", "path": f"{pasta}/notas/a.txt", "content": "segredo 1\n"})
        ok &= "segredo" not in json.dumps(r) and bool(r.get("checklist"))
        cmd({"action": "edit_file", "path": f"{pasta}/notas/a.txt", "find": "1", "replace": "2"})
        ok &= (pasta / "notas" / "a.txt").read_text() == "segredo 2\n"
        ok &= not cmd({"action": "run_command", "command": "sudo true"}, opcional=True).get("ok")
        ok &= not cmd({"action": "write_file", "path": "~/.ssh/x", "content": "a"}, opcional=True).get("ok")
        return bool(ok)
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


def m_failsafe() -> bool:
    """Põe o rato no canto (como a pessoa faria) e confirma que tudo pára."""
    c = cu.padrao()
    c.backend.mover(0, 0)
    r = cmd({"action": "click", "coordinates": {"x": 0.5, "y": 0.5}}, opcional=True)
    c.backend.mover(900, 500)
    return bool(r.get("failsafe")) and not r.get("ok")


MISSOES = [("terminal_escreve_ficheiro", m_terminal), ("thunar_abre_pasta", m_thunar_pasta),
           ("thunar_menu", m_thunar_menu), ("chrome_formulario", m_chrome_formulario),
           ("chrome_arrastar", m_chrome_arrastar), ("chrome_site_publico", m_chrome_site_publico),
           ("chrome_pesquisa_wikipedia", m_chrome_pesquisa_wikipedia),
           ("definicoes_aparencia", m_definicoes), ("vscode_paleta", m_vscode_menu),
           ("comandos_e_ficheiros", m_comandos_e_ficheiros),
           ("failsafe_canto", m_failsafe)]


def main(argv: List[str]) -> int:
    filtro = argv[0] if argv else ""
    res = []
    for nome, f in MISSOES:
        if filtro and filtro not in nome:
            continue
        log(f"\n▶ {nome}")
        t0 = time.time()
        try:
            ok = bool(f())
        except PassoFalhou as exc:
            log(f"    passo falhou, missão parada: {exc}")
            ok = False
        except Exception as exc:
            log(f"    exceção: {type(exc).__name__}: {exc}")
            ok = False
        res.append((nome, ok, time.time() - t0))
        log(f"  {'✔' if ok else '✘'} {nome} ({time.time() - t0:.1f} s)")
        time.sleep(0.8)
    log("\n=== RESULTADO ===")
    for nome, ok, s in res:
        log(f"  {'✔' if ok else '✘'} {nome:32s} {s:5.1f} s")
    log(f"  {sum(ok for _, ok, _ in res)}/{len(res)} missões cumpridas")
    shutil.rmtree(PASTA, ignore_errors=True)
    return 0 if all(ok for _, ok, _ in res) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
