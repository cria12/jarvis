"""core/computer_use.py com um ecrã e um rato falsos: sem X11, sem Tesseract."""
import asyncio
import json

import numpy as np
import pytest

from core import computer_use as cu


class Falso:
    """Rato/teclado/ecrã de mentira. Regista tudo o que lhe pedem."""

    def __init__(self, w=1920, h=1080):
        self.pos = (500, 500)
        self.eventos = []
        self.img = np.zeros((h, w, 4), np.uint8)
        self.janela = "xfce4-terminal|t"
        self.ao_clicar = None          # callback(x, y) que muda o "ecrã"
        self.canto_em = None           # após n movimentos, o "utilizador" vai ao canto
        self.movimentos = 0

    def posicao(self):
        return self.pos

    def mover(self, x, y):
        self.movimentos += 1
        self.pos = (x, y)
        if self.canto_em is not None and self.movimentos >= self.canto_em:
            self.pos = (0, 0)
        self.eventos.append(("mover", x, y))

    def botao(self, n, baixo):
        self.eventos.append(("botao", n, baixo))
        if not baixo and self.ao_clicar:
            self.ao_clicar(*self.pos)

    def teclar(self, nomes):
        self.eventos.append(("teclar", list(nomes)))

    def digitar(self, texto):
        self.eventos.append(("digitar", texto))

    def capturar(self, regiao):
        self.regiao = regiao
        x, y, w, h = regiao
        return self.img[y:y + h, x:x + w].copy()

    def janela_ativa(self):
        return self.janela


class Relogio:
    def __init__(self):
        self.t = 1000.0
        self.dormidas = []

    def agora(self):
        return self.t

    def dormir(self, s):
        self.dormidas.append(s)
        self.t += s


def novo(loc=None, **kw):
    b, r = Falso(), Relogio()
    ecra = cu.Ecra(0, 0, 1920, 1080, nome="T")
    c = cu.ComputerUse(backend=b, ecra=ecra, calib=cu.Calibracao(),
                       localizador=loc or cu.Localizador(b, ecra, usar_acessibilidade=False,
                                                         ocr=lambda img, e: ""),
                       dormir=r.dormir, relogio=r.agora, **kw)
    return c, b, r


def test_mapa_frações_para_px_com_calibracao():
    e = cu.Ecra(0, 0, 1920, 1080)
    m = cu.Mapa(e)
    assert m.px(0.45, 0.82) == (int(0.45 * 1920), int(0.82 * 1080))
    assert m.px(1.0, 1.0) == (1919, 1079)                  # nunca fora do ecrã
    m2 = cu.Mapa(cu.Ecra(1920, 0, 2560, 1440), cu.Calibracao(dx=4, dy=-2))
    assert m2.px(0.5, 0.5) == (1920 + 1280 + 4, 720 - 2)    # 2.º monitor + desvio
    fx, fy = m2.fracao(*m2.px(0.25, 0.75))
    assert abs(fx - 0.25) < 1e-3 and abs(fy - 0.75) < 1e-3
    with pytest.raises(cu.Recusado):
        m.px(1.2, 0.5)


def test_movimento_suave_chega_ao_alvo_sem_saltos():
    c, b, _ = novo()
    c.mover(1500, 300)
    passos = [e for e in b.eventos if e[0] == "mover"]
    assert len(passos) >= 6 and passos[-1][1:] == (1500, 300)
    xs = [p[1] for p in passos]
    assert xs == sorted(xs)                                 # sempre na mesma direção
    saltos = [b2 - a for a, b2 in zip([500] + xs, xs)]
    assert max(saltos) < (1500 - 500) * 0.6                # sem teletransporte
    assert cu.suavizar(0) == 0 and cu.suavizar(1) == 1 and cu.suavizar(0.25) < 0.25


def test_failsafe_no_canto_para_tudo():
    c, b, _ = novo()
    b.pos = (1, 2)
    r = c.executar({"action": "click", "coordinates": {"x": 0.5, "y": 0.5}})
    assert not r["ok"] and r["failsafe"]
    assert not [e for e in b.eventos if e[0] == "botao"]
    # A meio de um movimento: o utilizador atira o rato para o canto.
    b.pos, b.canto_em, b.eventos = (900, 900), 3, []
    r = c.executar({"action": "click", "coordinates": {"x": 0.1, "y": 0.1}})
    assert r.get("failsafe") and not [e for e in b.eventos if e[0] == "botao"]
    # E um alvo no próprio canto nem se tenta.
    b.canto_em, b.pos = None, (900, 900)
    assert "canto" in c.executar({"action": "click", "coordinates": {"x": 0, "y": 0}})["erro"]


def test_drag_larga_o_botao_mesmo_com_failsafe():
    c, b, _ = novo()
    b.canto_em = 20             # já com o botão em baixo
    r = c.executar({"action": "drag_and_drop", "coordinates": {"x": 0.2, "y": 0.2},
                    "to": {"x": 0.8, "y": 0.8}})
    assert r.get("failsafe")
    botoes = [e for e in b.eventos if e[0] == "botao"]
    assert botoes == [("botao", 1, True), ("botao", 1, False)]


def test_cooldown_e_limite_por_minuto():
    c, b, r = novo(intervalo_min_s=0.1, max_por_minuto=3)
    for _ in range(3):
        assert c.executar({"action": "hotkey", "keys": ["ctrl", "c"]})["ok"]
    assert any(abs(d - 0.1) < 1e-6 for d in r.dormidas)    # esperou entre ações
    x = c.executar({"action": "hotkey", "keys": "ctrl+c"})
    assert not x["ok"] and "por minuto" in x["erro"]
    r.t += 61
    assert c.executar({"action": "hotkey", "keys": "ctrl+c"})["ok"]


def test_teclas_e_texto():
    assert cu.nomes_x11(["Ctrl", "Shift", "T"]) == ["Control_L", "Shift_L", "t"]
    assert cu.nomes_x11(["alt", "F4"]) == ["Alt_L", "F4"]
    assert cu.nomes_x11(["super"]) == ["Super_L"] and cu.nomes_x11(["Enter"]) == ["Return"]
    c, b, _ = novo()
    assert c.executar({"action": "type_text", "text": "Olá, ação ✓"})["ok"]
    assert ("digitar", "Olá, ação ✓") in b.eventos
    assert not c.executar({"action": "type_text", "text": ""})["ok"]
    assert not c.executar({"action": "voar"})["ok"]


TSV = "\t".join(["level", "page_num", "block_num", "par_num", "line_num", "word_num",
                 "left", "top", "width", "height", "conf", "text"]) + "\n"


def linha(bloco, lin, x, y, w, h, texto, conf=92):
    return "\t".join(map(str, [5, 1, bloco, 1, lin, 1, x, y, w, h, conf, texto])) + "\n"


def test_ocr_encontra_o_texto_e_desempata_pela_dica():
    tsv = TSV + linha(1, 1, 100, 50, 80, 20, "Enviar") + linha(2, 1, 800, 860, 80, 20, "Enviar") \
        + linha(3, 1, 300, 300, 60, 20, "Guardar") + linha(3, 1, 370, 300, 50, 20, "como") \
        + linha(4, 1, 10, 10, 40, 20, "lixo", conf=10)
    pal = cu.palavras_ocr_tsv(tsv)
    assert len(pal) == 4                                    # conf 10 fora
    a = cu.melhor_correspondencia(pal, "Botão Enviar", dica=(864, 885))
    assert (a.x, a.y) == (840, 870) and a.texto == "Enviar"
    a = cu.melhor_correspondencia(pal, "o botão 'Guardar como'")
    assert a.texto == "Guardar como" and a.caixa == (300, 300, 120, 20)
    assert cu.melhor_correspondencia(pal, "Cancelar") is None
    # Região ampliada 2×: as caixas voltam a px do ecrã.
    p2 = cu.palavras_ocr_tsv(TSV + linha(1, 1, 200, 100, 160, 40, "OK"), 1000, 500, 2.0)
    assert (p2[0]["x"], p2[0]["y"], p2[0]["w"]) == (1100, 550, 80)


def ocr_de(b, palavras):
    """OCR falso como o verdadeiro: responde em px da região capturada,
    ampliados pela escala. palavras = [(x, y, w, h, texto)] absolutos."""
    def ocr(img, escala):
        rx, ry, rw, rh = b.regiao
        t = TSV
        for x, y, w, h, texto in palavras:
            if rx <= x and x + w <= rx + rw and ry <= y and y + h <= ry + rh:
                t += linha(1, 1, int((x - rx) * escala), int((y - ry) * escala),
                           int(w * escala), int(h * escala), texto)
        return t
    return ocr


def test_click_element_confirma_e_reajusta():
    b, r = Falso(), Relogio()
    ocr = ocr_de(b, [(400, 600, 100, 30, "Enviar")])
    ecra = cu.Ecra(0, 0, 1920, 1080)
    c = cu.ComputerUse(backend=b, ecra=ecra, calib=cu.Calibracao(),
                       localizador=cu.Localizador(b, ecra, usar_acessibilidade=False, ocr=ocr),
                       dormir=r.dormir, relogio=r.agora)
    # O ecrã só reage ao 3.º clique (os dois primeiros "não pegaram").
    cliques = []

    def ao_clicar(x, y):
        cliques.append((x, y))
        if len(cliques) == 3:
            b.img[600:640, 400:520] = 255
    b.ao_clicar = ao_clicar
    res = c.executar({"action": "click_element", "target_description": "Botão Enviar",
                      "coordinates": {"x": 0.25, "y": 0.57}, "verify_success": True})
    assert res["ok"] and res["verificado"] and res["tentativas"] == 3
    assert cliques[0] == (450, 615)                         # centro da caixa do OCR
    assert cliques[1] != cliques[2]                         # re-offset entre tentativas
    assert res["encontrado"]["fonte"] == "ocr"
    # Ecrã que nunca reage: 3 tentativas e diz que falhou.
    b.ao_clicar, cliques[:] = None, []
    b.img[:] = 0
    res = c.executar({"action": "click_element", "target_description": "Enviar"})
    assert not res["ok"] and res["tentativas"] == 3 and "não reagiu" in res["erro"]


def test_janela_nova_tambem_conta_como_sucesso():
    c, b, _ = novo()
    b.ao_clicar = lambda x, y: setattr(b, "janela", "firefox|Nova")
    r = c.executar({"action": "click", "coordinates": {"x": 0.5, "y": 0.5},
                    "verify_success": True})
    assert r["ok"] and r["tentativas"] == 1 and r["encontrado"]["fonte"] == "coordenadas"


def test_nunca_carrega_em_pagar_ou_comprar():
    tsv = TSV + linha(1, 1, 400, 600, 120, 30, "Pagar") + linha(1, 1, 530, 600, 90, 30, "agora")
    b = Falso()
    ecra = cu.Ecra(0, 0, 1920, 1080)
    c = cu.ComputerUse(backend=b, ecra=ecra, calib=cu.Calibracao(),
                       localizador=cu.Localizador(b, ecra, usar_acessibilidade=False,
                                                  ocr=lambda i, e: tsv),
                       dormir=lambda s: None)
    for desc in ("Pagar agora", "botão finalizar compra", "Comprar"):
        r = c.executar({"action": "click_element", "target_description": desc,
                        "coordinates": {"x": 0.25, "y": 0.56}})
        assert not r["ok"] and "não carrega" in r["erro"]
    # Pedido inocente, mas o elemento encontrado ali diz "Pagar agora": também não.
    r = c.executar({"action": "click_element", "target_description": "pagr agra"})
    assert not r["ok"] and "não carrega" in r["erro"]
    assert not [e for e in b.eventos if e[0] == "botao"]
    # Enviar/apagar são ordens explícitas e passam (por voz continuam proibidas).
    assert cu.proibido("Botão Enviar") is None and cu.proibido("Apagar") is None
    assert cu.proibido("Esvaziar lixo") == "esvaziar lixo"


def test_locate_devolve_frações():
    tsv = TSV + linha(1, 1, 940, 530, 40, 20, "OK")
    b = Falso()
    ecra = cu.Ecra(0, 0, 1920, 1080)
    c = cu.ComputerUse(backend=b, ecra=ecra, calib=cu.Calibracao(),
                       localizador=cu.Localizador(b, ecra, usar_acessibilidade=False,
                                                  ocr=lambda i, e: tsv))
    r = c.executar({"action": "locate", "target_description": "OK"})
    assert r["ok"] and r["coordinates"] == {"x": 0.5, "y": 0.5}
    assert not [e for e in b.eventos if e[0] in ("botao", "mover")]


def test_calibracao_ajusta_desvio_e_escala(tmp_path):
    e = cu.Ecra(0, 0, 1920, 1080, nome="T")
    alvos = [(fx * 1920, fy * 1080) for fx, fy in cu.ALVOS_CALIBRACAO]
    perfeito = cu._ajustar([(a, a) for a in alvos], e)
    assert (perfeito.dx, perfeito.dy, perfeito.escala_x, perfeito.erro_medio_px) == (0, 0, 1.0, 0.0)
    torto = cu._ajustar([(a, (a[0] + 5, a[1] * 1.01 - 3)) for a in alvos], e)
    assert torto.dx == 5 and torto.escala_x == 1.0
    assert abs(torto.escala_y - 1.01) < 1e-4 and abs(torto.dy + 3) < 0.2
    # Com a calibração, o alvo pedido cai onde o X o põe de verdade.
    m = cu.Mapa(e, torto)
    assert m.px(0.5, 0.5) == (int(960 + 5), int(540 * 1.01 - 3))
    torto.guardar(tmp_path / "c.json")
    assert cu.Calibracao.carregar(tmp_path / "c.json").escala_y == torto.escala_y


def test_centro_da_mira_na_captura():
    img = np.zeros((140, 140, 4), np.uint8)
    img[60:81, 69:72] = (255, 0, 255, 0)                    # BGRX magenta
    img[69:72, 60:81] = (255, 0, 255, 0)
    x, y = cu.centro_da_mira(img)
    assert abs(x - 70) < 1 and abs(y - 70) < 1
    assert cu.centro_da_mira(np.zeros((50, 50, 4), np.uint8)) is None


def test_pcct_encaminha_computer_use(monkeypatch):
    from remoto.pcct import server

    vistos = []
    monkeypatch.setattr(cu, "executar", lambda cmd: vistos.append(cmd) or {"ok": True, "ms": 1})

    class WS:
        def __init__(self):
            self.saida = []

        async def send(self, m):
            self.saida.append(json.loads(m))
    ws = WS()
    asyncio.run(server._acao(ws, {"type": "computer_use", "id": 7,
                                  "cmd": {"action": "click_element", "target_description": "OK"}}))
    assert vistos and ws.saida == [{"type": "computer_use", "resultado": {"ok": True, "ms": 1}, "id": 7}]
    asyncio.run(server._acao(ws, {"type": "computer_use", "id": 8}))
    assert ws.saida[-1]["type"] == "erro" and ws.saida[-1]["para"] == "computer_use"


def test_prefere_o_botao_a_palavra_numa_frase_e_a_janela_ativa():
    # A mesma palavra numa frase de outra janela e num botão: ganha o botão.
    tsv = TSV + linha(1, 1, 100, 100, 40, 15, "clica") + linha(1, 1, 145, 100, 40, 15, "no") \
        + linha(1, 1, 190, 100, 60, 15, "“Enviar”.") + linha(2, 1, 900, 400, 70, 25, "Enviar")
    a = cu.melhor_correspondencia(cu.palavras_ocr_tsv(tsv), "Botão Enviar")
    assert (a.x, a.y) == (935, 412)
    # A janela ativa é procurada antes do ecrã todo.
    b = Falso()
    b.geometria_ativa = lambda: (600, 300, 700, 450)
    regioes = []

    def ocr(img, escala):
        regioes.append((b.regiao, escala))
        return TSV + linha(1, 1, int(351 * escala), int(99 * escala), 70, 25, "Enviar")
    loc = cu.Localizador(b, cu.Ecra(0, 0, 1920, 1080), usar_acessibilidade=False, ocr=ocr)
    a = loc.localizar("Enviar")
    assert regioes == [((600, 300, 700, 450), 2.0)]
    assert (a.x, a.y) == (600 + 351 + 17, 300 + 99 + 6)


def test_api_web_exige_token_e_executa(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from interfaces import app as app_mod

    monkeypatch.setenv("JARVIS_TOKEN", "token-de-teste")

    class _Cfg:
        class paths:
            database = tmp_path / "jarvis.db"

    monkeypatch.setattr(app_mod, "_cfg", _Cfg())
    vistos = []
    monkeypatch.setattr(cu, "executar", lambda c: vistos.append(c) or {"ok": c["action"] == "click"})
    cli = TestClient(app_mod.app, client=("203.0.113.9", 5000))
    cmd = {"action": "click", "coordinates": {"x": 0.45, "y": 0.82}}
    assert cli.post("/api/computer_use", json=cmd).status_code == 401
    assert not vistos
    r = cli.post("/api/computer_use", json=cmd, headers={"x-jarvis-token": "token-de-teste"})
    assert r.status_code == 200 and r.json() == {"ok": True} and vistos == [cmd]
    r = cli.post("/api/computer_use", json={"action": "x"}, headers={"x-jarvis-token": "token-de-teste"})
    assert r.status_code == 422
    r = cli.post("/api/computer_use", json=[1], headers={"x-jarvis-token": "token-de-teste"})
    assert r.status_code == 400


def test_nao_aceita_so_metade_das_palavras():
    # Bateria 26/11: "Pesquisar na Wikipédia" casou com o logótipo "A WIKIPEDIA,".
    tsv = TSV + linha(1, 1, 100, 40, 20, 15, "A") + linha(1, 1, 125, 40, 120, 15, "WIKIPEDIA,")
    assert cu.melhor_correspondencia(cu.palavras_ocr_tsv(tsv), "Pesquisar na Wikipédia") is None
    tsv += linha(2, 1, 400, 40, 90, 15, "Pesquisar") + linha(2, 1, 495, 40, 25, 15, "na") \
        + linha(2, 1, 525, 40, 100, 15, "Wikipédia")
    a = cu.melhor_correspondencia(cu.palavras_ocr_tsv(tsv), "Pesquisar na Wikipédia")
    assert a.texto == "Pesquisar na Wikipédia"


def test_segunda_leitura_ampliada_quando_a_primeira_falha():
    b = Falso()
    b.geometria_ativa = lambda: (200, 80, 1400, 900)
    escalas = []

    def ocr(img, escala):
        escalas.append(escala)
        if escala < 2:
            return TSV + linha(1, 1, 50, 50, 90, 15, "Pesquisar") + linha(1, 1, 145, 50, 60, 15, "entel")
        return TSV + linha(1, 1, 100, 100, 180, 30, "Pesquisar") + linha(1, 1, 290, 100, 200, 30, "Wikipédia")
    loc = cu.Localizador(b, cu.Ecra(0, 0, 1920, 1080), usar_acessibilidade=False, ocr=ocr)
    a = loc.localizar("Pesquisar Wikipédia")
    assert escalas == [1.0, 2.0] and a.texto == "Pesquisar Wikipédia"
    assert (a.x, a.y) == (200 + 50 + 97, 80 + 50 + 7)


def test_hotkey_verificado_repete_se_a_app_o_engoliu_e_wait_for():
    c, b, _ = novo()
    b.geometria_ativa = lambda: (100, 100, 400, 300)
    vezes = []

    def teclar(nomes):
        vezes.append(nomes)
        if len(vezes) == 2:                       # o 1.º perdeu-se
            b.img[150:200, 150:300] = 200
    b.teclar = teclar
    r = c.executar({"action": "hotkey", "keys": "ctrl+shift+p", "verify_success": True})
    assert r["ok"] and r["verificado"] and r["tentativas"] == 2 and len(vezes) == 2
    # wait_for: o texto aparece -> ok; não aparece -> falha com motivo.
    achou = cu.Alvo(5, 5, (0, 0, 10, 10), "Guardado", 1.0, "ocr")
    c.loc = type("L", (), {"localizar": lambda self, d, dica=None: achou if d == "Guardado" else None})()
    r = c.executar({"action": "hotkey", "keys": ["ctrl", "s"], "wait_for": "Guardado"})
    assert r["ok"] and r["apareceu"]["texto"] == "Guardado"
    r = c.executar({"action": "type_text", "text": "x", "wait_for": "Nunca", "timeout_s": 1})
    assert not r["ok"] and "não apareceu" in r["erro"]
    r = c.executar({"action": "wait_for", "target_description": "Guardado"})
    assert r["ok"] and r["esperado"]


def test_fora_da_janela_ativa_so_quase_exato():
    janela = (240, 90, 1440, 900)
    chat = linha(1, 1, 1700, 1000, 30, 15, "New") + linha(1, 1, 1735, 1000, 60, 15, "Untitled") \
        + linha(1, 1, 1800, 1000, 30, 15, "Text") + linha(1, 1, 1835, 1000, 30, 15, "File")
    pal = cu.palavras_ocr_tsv(TSV + chat)
    # Fora da janela e não exato (falta o "File:" do início): não serve.
    assert cu.melhor_correspondencia(pal, "File: New Untitled Text File", janela=janela) is None
    # Exato fora da janela ainda serve (barra de tarefas, outra app)...
    assert cu.melhor_correspondencia(pal, "New Untitled Text File", janela=janela) is not None
    # ...mas perde para o mesmo texto dentro da janela ativa.
    dentro = linha(2, 1, 600, 160, 30, 15, "New") + linha(2, 1, 635, 160, 60, 15, "Untitled") \
        + linha(2, 1, 700, 160, 30, 15, "Text") + linha(2, 1, 735, 160, 30, 15, "File")
    a = cu.melhor_correspondencia(cu.palavras_ocr_tsv(TSV + chat + dentro),
                                  "New Untitled Text File", janela=janela)
    assert a.y == 167
