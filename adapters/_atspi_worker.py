"""Processo auxiliar do AT-SPI: corre no Python DO SISTEMA, não no venv.

Porquê à parte: o AT-SPI em Python é o PyGObject (`gi`) + Atspi-2.0.typelib,
que esta máquina tem em /usr/lib/python3.13/site-packages, mas que não existe
no venv (compilar o PyGObject lá dentro exige as dependências de
desenvolvimento da GLib). O venv fala com este processo por JSON, uma linha
por pedido, uma linha por resposta, em stdin/stdout.

Pedidos: {"op": "frente"} · {"op": "listar", "id": ...} ·
{"op": "textos", "id": ...} · {"op": "agir", "id": ..., "caminho": [...],
"acao": "invocar|focar|escrever|alternar", "texto": "..."} · {"op": "fim"}

Só LÊ e só faz a ação pedida no elemento pedido. As regras (lista negra,
palavras-passe, janelas do JARVIS) ficam no venv, em adapters/atspi.py.
"""
import json
import sys

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi  # noqa: E402

MAX_ELEMENTOS = 4000
MAX_PROFUNDIDADE = 60
S = Atspi.StateType


def _estados(el):
    try:
        st = el.get_state_set()
    except Exception:
        return set()
    nomes = set()
    for nome, tipo in (("ativo", S.ACTIVE), ("visivel", S.VISIBLE), ("mostrado", S.SHOWING),
                       ("ativado", S.ENABLED), ("sensivel", S.SENSITIVE),
                       ("focado", S.FOCUSED), ("focavel", S.FOCUSABLE),
                       ("marcado", S.CHECKED), ("editavel", S.EDITABLE),
                       ("so_leitura", S.READ_ONLY), ("selecionado", S.SELECTED),
                       ("marcavel", S.CHECKABLE)):
        try:
            if st.contains(tipo):
                nomes.add(nome)
        except Exception:
            pass
    return nomes


def _retangulo(el):
    try:
        r = el.get_extents(Atspi.CoordType.SCREEN)
        return [int(r.x), int(r.y), int(r.width), int(r.height)]
    except Exception:
        return [0, 0, 0, 0]


def _acoes(el):
    try:
        if el.get_action_iface() is None:
            return []
        return [Atspi.Action.get_action_name(el, i) for i in range(Atspi.Action.get_n_actions(el))]
    except Exception:
        return []


def _janelas():
    """[(id, app, janela)] de todas as janelas de topo."""
    d = Atspi.get_desktop(0)
    saida = []
    for i in range(d.get_child_count()):
        app = d.get_child_at_index(i)
        if app is None:
            continue
        try:
            n = app.get_child_count()
        except Exception:
            continue
        for j in range(n):
            try:
                jan = app.get_child_at_index(j)
            except Exception:
                continue
            if jan is not None:
                saida.append((f"{app.get_process_id()}:{i}:{j}", app, jan))
    return saida


def _por_id(ident):
    for jid, app, jan in _janelas():
        if jid == ident:
            return app, jan
    return None, None


IGNORAR_APPS = {"xfwm4", "xfce4-panel", "xfdesktop", "xfce4-notifyd", "plank"}


def frente(pid=0, titulo=""):
    """A janela da frente. O X diz qual é (pid + título); o AT-SPI só sabe
    que está "ativa" — e o xfwm4 diz-se sempre ativo, por isso é o pid do X
    que manda, e o estado e o título desempatam."""
    def descr(jid, app, jan):
        return {"id": jid, "titulo": jan.get_name() or "", "app": app.get_name() or "",
                "pid": int(app.get_process_id()), "retangulo": _retangulo(jan)}

    todas = _janelas()
    if pid:
        da_app = [(jid, app, jan) for jid, app, jan in todas
                  if int(app.get_process_id()) == int(pid)]
        for jid, app, jan in da_app:
            if titulo and (jan.get_name() or "") == titulo:
                return descr(jid, app, jan)
        for jid, app, jan in da_app:
            if "ativo" in _estados(jan):
                return descr(jid, app, jan)
        if da_app:
            return descr(*da_app[0])
    for jid, app, jan in todas:
        if (app.get_name() or "") in IGNORAR_APPS:
            continue
        if "ativo" in _estados(jan):
            return descr(jid, app, jan)
    return None


def _percorrer(raiz):
    """(caminho, elemento) em largura, só o que está no ecrã."""
    fila = [([], raiz)]
    vistos = 0
    while fila and vistos < MAX_ELEMENTOS:
        caminho, el = fila.pop(0)
        vistos += 1
        yield caminho, el
        if len(caminho) >= MAX_PROFUNDIDADE:
            continue
        try:
            n = el.get_child_count()
        except Exception:
            continue
        for k in range(min(n, 500)):
            try:
                filho = el.get_child_at_index(k)
            except Exception:
                continue
            if filho is None:
                continue
            est = _estados(filho)
            # Um nó escondido não tem filhos visíveis que interessem.
            if est and "mostrado" not in est and "visivel" not in est:
                continue
            fila.append((caminho + [k], filho))


def listar(ident):
    _app, jan = _por_id(ident)
    if jan is None:
        return []
    saida = []
    for caminho, el in _percorrer(jan):
        if not caminho:
            continue
        try:
            papel = el.get_role_name()
        except Exception:
            continue
        nome = ""
        try:
            nome = (el.get_name() or "").strip() or (el.get_description() or "").strip()
        except Exception:
            pass
        r = _retangulo(el)
        if r[2] <= 0 or r[3] <= 0:
            continue
        saida.append({"caminho": caminho, "papel": papel, "nome": nome[:200],
                      "retangulo": r, "estados": sorted(_estados(el)), "acoes": _acoes(el)})
    return saida


def _texto_de(el):
    # Atspi.Text.get_text(el, …) e não el.get_text(): o Accessible tem um
    # get_text() próprio (obsoleto, sem argumentos) que esconde o da interface.
    try:
        if el.get_text_iface() is not None:
            n = Atspi.Text.get_character_count(el)
            if n > 0:
                return Atspi.Text.get_text(el, 0, min(n, 20000))
    except Exception:
        pass
    try:
        return el.get_name() or ""
    except Exception:
        return ""


PAPEIS_TEXTO = {"paragraph", "heading", "label", "static", "text", "terminal", "link",
                "list item", "section", "document web", "document text", "entry",
                "table cell", "caption", "article", "block quote"}


def textos(ident):
    _app, jan = _por_id(ident)
    if jan is None:
        return {"linhas": [], "janela": [0, 0, 0, 0]}
    linhas = []
    vistos = set()
    for caminho, el in _percorrer(jan):
        try:
            papel = el.get_role_name()
        except Exception:
            continue
        if papel not in PAPEIS_TEXTO:
            continue
        r = _retangulo(el)
        texto = (_texto_de(el) or "").replace("￼", " ").strip()
        if not texto or texto in vistos:
            continue
        vistos.add(texto)
        linhas.append(r + [texto[:4000]])
        if len(linhas) >= 1500:
            break
    return {"linhas": linhas, "janela": _retangulo(jan)}


def _navegar(jan, caminho):
    el = jan
    for k in caminho:
        el = el.get_child_at_index(int(k))
        if el is None:
            return None
    return el


PREFERIDAS = ("click", "press", "activate", "jump", "toggle", "open", "select")


def agir(ident, caminho, acao, texto=""):
    _app, jan = _por_id(ident)
    if jan is None:
        return {"ok": False, "erro": "a janela já não existe"}
    el = _navegar(jan, caminho)
    if el is None:
        return {"ok": False, "erro": "o elemento já não existe"}
    if acao == "focar":
        try:
            if el.get_component_iface() is not None and Atspi.Component.grab_focus(el):
                return {"ok": True}
        except Exception as exc:
            return {"ok": False, "erro": str(exc)}
        return {"ok": False, "erro": "o elemento não aceita o foco"}
    if acao == "escrever":
        try:
            if el.get_editable_text_iface() is not None and \
                    Atspi.EditableText.set_text_contents(el, texto):
                return {"ok": True}
        except Exception as exc:
            return {"ok": False, "erro": str(exc)}
        return {"ok": False, "erro": "o campo não aceita texto"}
    nomes = _acoes(el)
    ordem = list(PREFERIDAS) if acao != "alternar" else ["toggle", "click", "press"]
    for alvo in ordem:
        for i, n in enumerate(nomes):
            if n and n.lower().startswith(alvo):
                try:
                    if Atspi.Action.do_action(el, i):
                        return {"ok": True, "acao": n}
                except Exception as exc:
                    return {"ok": False, "erro": str(exc)}
    if nomes:
        try:
            if Atspi.Action.do_action(el, 0):
                return {"ok": True, "acao": nomes[0]}
        except Exception as exc:
            return {"ok": False, "erro": str(exc)}
    # Sem ação: um campo de texto "clicado" é um campo focado.
    try:
        if el.get_component_iface() is not None and Atspi.Component.grab_focus(el):
            return {"ok": True, "acao": "foco"}
    except Exception:
        pass
    return {"ok": False, "erro": "sem_acao"}


def main():
    for linha in sys.stdin:
        try:
            p = json.loads(linha)
            op = p.get("op")
            if op == "fim":
                break
            if op == "frente":
                r = frente(p.get("pid", 0), p.get("titulo", ""))
            elif op == "listar":
                r = listar(p["id"])
            elif op == "textos":
                r = textos(p["id"])
            elif op == "agir":
                r = agir(p["id"], p.get("caminho", []), p.get("acao", "invocar"),
                         p.get("texto", ""))
            elif op == "ping":
                r = "pong"
            else:
                r = {"erro": f"op desconhecida: {op}"}
            sys.stdout.write(json.dumps({"ok": True, "r": r}) + "\n")
        except Exception as exc:
            sys.stdout.write(json.dumps({"ok": False, "erro": f"{type(exc).__name__}: {exc}"}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
