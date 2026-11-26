"""CLI do JARVIS. Por enquanto: indexar, status e uma busca de verificação."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import List

import typer
from rich.console import Console
from rich.table import Table

from core.config import load_config

app = typer.Typer(add_completion=False, help="JARVIS local — assistente com RAG offline")
console = Console()


@app.command()
def indexar(
    force: bool = typer.Option(False, "--force", help="Reindexa tudo, ignorando os hashes."),
    config: Path = typer.Option(None, "--config", help="Caminho alternativo do config.yaml."),
) -> None:
    """Processa data/documents/, gera embeddings e grava no banco vetorial."""
    from ingestion.pipeline import IngestionPipeline

    cfg = load_config(config)
    console.print(f"[bold]Documentos:[/bold] {cfg.paths.documents}")
    console.print(f"[bold]Modelo de embedding:[/bold] {cfg.embeddings.model} (CPU)")

    with console.status("Carregando modelo de embeddings (baixa ~2,2 GB na 1ª vez)..."):
        pipeline = IngestionPipeline(cfg)

    def on_progress(event: str, detail: str) -> None:
        icons = {"index": "[green]+[/green]", "skip": "[dim]=[/dim]",
                 "remove": "[red]-[/red]", "error": "[red]![/red]",
                 "index_build": "[cyan]*[/cyan]"}
        console.print(f"  {icons.get(event, ' ')} {detail}")

    started = time.perf_counter()
    report = pipeline.run(force=force, on_progress=on_progress)
    elapsed = time.perf_counter() - started

    table = Table(title="Resultado da ingestão", show_header=False)
    table.add_row("Arquivos indexados", str(report.indexed))
    table.add_row("Inalterados (pulados)", str(report.skipped))
    table.add_row("Removidos do índice", str(report.removed))
    table.add_row("Chunks gravados", str(report.chunks_written))
    table.add_row("Total de chunks na base", str(pipeline.store.count_rows()))
    table.add_row("Tempo", f"{elapsed:.1f} s")
    console.print(table)

    if report.errors:
        console.print("\n[bold red]Falhas:[/bold red]")
        for path, err in report.errors:
            console.print(f"  [red]![/red] {path} — {err}")


@app.command()
def status(config: Path = typer.Option(None, "--config")) -> None:
    """Mostra o que já está indexado."""
    from adapters.registry import FileRegistry
    from adapters.vectorstore import VectorStore

    cfg = load_config(config)
    registry = FileRegistry(cfg.paths.database)
    store = VectorStore(cfg.paths.vectordb, cfg.embeddings.dim)
    n_files, n_chunks = registry.stats()

    table = Table(title="Estado do índice", show_header=False)
    table.add_row("Arquivos registrados", str(n_files))
    table.add_row("Chunks (registro)", str(n_chunks))
    table.add_row("Linhas no LanceDB", str(store.count_rows()))
    table.add_row("Modelo de embedding", cfg.embeddings.model)
    table.add_row("Dimensões", str(cfg.embeddings.dim))
    console.print(table)


@app.command()
def buscar(
    pergunta: str = typer.Argument(..., help="Texto a procurar nos documentos."),
    n: int = typer.Option(5, "-n", help="Quantos trechos exibir."),
    config: Path = typer.Option(None, "--config"),
) -> None:
    """Busca semântica pura — verificação da Etapa 3.1.

    A busca híbrida com rerank e o portão de confiança chegam na Etapa 3.2.
    """
    from adapters.embeddings import EmbeddingModel
    from adapters.vectorstore import VectorStore

    cfg = load_config(config)
    store = VectorStore(cfg.paths.vectordb, cfg.embeddings.dim)
    if store.count_rows() == 0:
        console.print("[yellow]Índice vazio. Rode `jarvis indexar` primeiro.[/yellow]")
        raise typer.Exit(1)

    with console.status("Carregando modelo..."):
        embedder = EmbeddingModel(cfg.embeddings, cache_dir=cfg.paths.models)

    started = time.perf_counter()
    vector = embedder.embed_query(pergunta)
    hits = store.search_dense(vector, limit=n)
    elapsed = (time.perf_counter() - started) * 1000

    console.print(f"\n[dim]{len(hits)} trechos em {elapsed:.0f} ms[/dim]\n")
    for i, hit in enumerate(hits, start=1):
        # _distance é distância de cosseno: 0 = idêntico. Similaridade = 1 - d.
        sim = 1 - hit.get("_distance", 1.0)
        origem = hit["file_name"]
        if hit.get("page", -1) > 0:
            origem += f", p. {hit['page']}"
        if hit.get("section"):
            origem += f" — {hit['section']}"
        console.print(f"[bold cyan]{i}. {origem}[/bold cyan]  [dim]similaridade {sim:.3f}[/dim]")
        preview = " ".join(hit["text"].split())[:400]
        console.print(f"   {preview}...\n")


@app.command()
def voz(
    host: str = typer.Option("127.0.0.1", "--host", help="Interface de rede do painel."),
    port: int = typer.Option(8765, "--port", help="Porta do painel web."),
    config: Path = typer.Option(None, "--config"),
) -> None:
    """Inicia o assistente de voz com o painel web.

    O áudio é capturado e reproduzido pelo processo Python, no hardware da
    máquina. O navegador só mostra o estado, a transcrição e as citações —
    fechá-lo não interrompe o assistente.
    """
    import uvicorn

    # Importar `interfaces.app` já aplica a política de event loop do Windows
    # (SelectorEventLoop). Precisa vir antes de qualquer objeto do uvicorn.
    from interfaces.app import construir, definir_servidor
    from interfaces.ponte import PING_SERVIDOR_S

    cfg = load_config(config)
    console.print("[bold cyan]JARVIS — assistente de voz[/bold cyan]")
    console.print(f"  LLM        {cfg.llm.model}")
    console.print(f"  STT        whisper {cfg.audio.stt_model} ({cfg.audio.stt_device})")
    console.print(f"  TTS        {cfg.audio.tts_voice}")
    console.print(f"  Contexto   {cfg.retrieval.top_n_rerank} trechos por resposta")
    console.print(f"\n  Painel:    [bold]http://{host}:{port}[/bold]")
    console.print("  [dim]Clique no orbe (ou tecle espaço) para ativar o microfone.[/dim]\n")

    # Escutar fora do localhost é uma decisão de segurança, não um detalhe de
    # rede: garante o token AGORA e mostra o endereço, para que ninguém suba
    # aberto sem perceber que subiu.
    if host not in ("127.0.0.1", "localhost"):
        from core.remoto import enderecos_lan, token_atual

        token = token_atual(cfg.paths.database.parent)
        ips = enderecos_lan()
        console.print("[bold yellow]  aberto para a rede local[/bold yellow] — "
                      "pedidos de fora deste PC exigem token")
        if ips:
            console.print(f"  celular:   [bold]http://{ips[0]}:{port}/api/falar[/bold]")
        # NUNCA o token inteiro no arranque: na VPS isto vai para o registo do
        # Easypanel, que fica guardado e visível a quem abrir o painel. Visto
        # na primeira implantação. O token completo só na página /celular,
        # aberta com o código de uso único (`jarvis celular`).
        console.print(f"  token:     [dim]{token[:4]}… (completo só na "
                      f"página /celular)[/dim]\n")

    # `construir` monta o loop de voz nos globais do módulo; por isso passamos o
    # objeto app, e não a string "interfaces.app:app" — um reimport perderia o
    # estado e criaria um segundo VoiceLoop disputando o microfone.
    aplicacao = construir(cfg)

    # Server explícito (em vez de uvicorn.run) para que o botão SHUTDOWN do
    # painel possa marcar `should_exit` e encerrar o processo com limpeza.
    servidor = uvicorn.Server(
        uvicorn.Config(aplicacao, host=host, port=port, log_level="warning",
                       # A ponte do PC (10/10): o uvicorn fechava-a com 1011 ao
                       # 1.º ping sem resposta em 20 s, num soluço da rede do
                       # PC. O mesmo prazo largo dos dois lados.
                       # O INTERVALO deixou de ser igual ao do PC (11/11): com
                       # 25 s nos dois, a ponte caía sempre num múltiplo de
                       # 25 s. Ver PING_S em interfaces/ponte.py.
                       ws_ping_interval=PING_SERVIDOR_S, ws_ping_timeout=60.0)
    )
    definir_servidor(servidor)
    servidor.run()
    console.print("\n[dim]JARVIS encerrado.[/dim]")


@app.command()
def doutor(config: Path = typer.Option(None, "--config"),
           so: str = typer.Option("", "--so", help="filtra por nome, ex: --so ollama,audio"),
           json_: bool = typer.Option(False, "--json")) -> None:
    """Diagnóstico completo: Ollama, VRAM, áudio, índice, servidor, plugins."""
    import json as _json

    from core.doutor import diagnosticar

    cfg = load_config(config)
    rel = diagnosticar(cfg, [x for x in so.split(",") if x.strip()] or None)
    if json_:
        typer.echo(_json.dumps(rel.para_json(), ensure_ascii=False, indent=1))
    else:
        typer.echo(rel.texto())
    raise typer.Exit(code=0 if rel.saudavel else 1)


@app.command()
def bench(config: Path = typer.Option(None, "--config"),
          repeticoes: int = typer.Option(1, "--repeticoes", "-n"),
          sem_tts: bool = typer.Option(False, "--sem-tts")) -> None:
    """Mede latência e energia por turno: rag, ttft, total, tts, 1ª palavra, W, J."""
    from core.assistant import Assistant
    from core.bench import rodar, salvar

    cfg = load_config(config)
    typer.echo("carregando modelos...")
    a = Assistant(cfg, session_id="bench")
    a.warmup()
    tts = None
    if not sem_tts:
        from adapters.audio import TextToSpeech

        try:
            tts = TextToSpeech(cfg.audio, cfg.paths.models)
            tts.warmup()
        except Exception as exc:
            typer.echo(f"(sem TTS: {exc})")
    rel = rodar(cfg, a, tts=tts, repeticoes=repeticoes)
    typer.echo(rel.texto())
    caminho = salvar(rel, cfg.paths.database.parent / "bench")
    typer.echo(f"\nsalvo em {caminho}")


@app.command()
def resumo(config: Path = typer.Option(None, "--config"),
           json_: bool = typer.Option(False, "--json")) -> None:
    """Monta o resumo do dia (tempo, agenda, notícias) e imprime o texto falado."""
    import json as _json

    from core.resumo_dia import montar

    cfg = load_config(config)
    r = montar(cfg)
    if json_:
        typer.echo(_json.dumps(r.para_json(), ensure_ascii=False, indent=1))
        return
    for s_ in r.secoes:
        marca = "✔" if s_.ok else "!"
        typer.echo(f" {marca} {s_.nome:9} {s_.ms:6.0f} ms  {s_.texto[:100]}")
    typer.echo("\n" + r.texto())


@app.command()
def agenda(config: Path = typer.Option(None, "--config")) -> None:
    """Lista as tarefas agendadas e a próxima execução de cada uma."""
    from core.agendador import Agendador

    cfg = load_config(config)
    ag = Agendador(cfg.paths.database.parent / "agenda.db")
    tarefas = ag.listar()
    if not tarefas:
        typer.echo("nada agendado. Diga: \"me lembre às 15 de...\" ou \"todo dia às 8...\"")
        return
    for t in tarefas:
        typer.echo(f" {t.id}  {t.tipo:8} {t.valor:18} {t.estado:9} "
                   f"próx. {t.para_json()['proxima_txt'] or '—':11} {t.execucoes:3}x  {t.pergunta[:50]}")


@app.command()
def whatsapp(url: str = typer.Option("", "--url", help="endereço público do JARVIS")):
    """O endereço do webhook para a Evolution (ou o n8n) chamar o JARVIS.

    Corre-se na consola da VPS. O segredo no endereço é a única chave do
    webhook: quem o tiver pode falar com o JARVIS como se fosse o dono, por
    isso só se mostra aqui, a quem já tem a consola.
    """
    from core.remoto import url_publica
    from interfaces.app import segredo_whatsapp

    cfg = load_config()
    base = (url or url_publica(not cfg.audio.habilitado)
            or "https://jarvis.example.com").rstrip("/")
    segredo = segredo_whatsapp(cfg.paths.database.parent)
    console.print("\n[bold]Webhook do WhatsApp para o JARVIS[/bold]")
    console.print(f"  [green]{base}/api/whatsapp/{segredo}[/green]")
    console.print("  Evolution: Eventos MESSAGES_UPSERT e CALL; 'Webhook Base64' ligado.")
    console.print("  Só o número do dono é atendido "
                  f"({os.environ.get('JARVIS_WHATSAPP_DONO') or '351912345678'}).\n")


ponte_app = typer.Typer(help="Ponte PC ⇄ VPS: a Siri pela VPS chega a este PC.")
app.add_typer(ponte_app, name="ponte")


@ponte_app.command("parear")
def ponte_parear(codigo: str = typer.Argument(..., help="código de 6 dígitos da VPS"),
                 url: str = typer.Option("https://jarvis.example.com", "--url",
                                         help="endereço da VPS")):
    """Liga este PC à VPS. O código sai na consola da VPS:
    python -m interfaces.cli celular"""
    from interfaces import ponte

    ok, msg = ponte.parear(load_config().paths.database.parent, url, codigo)
    console.print(f"[green]{msg}[/green]" if ok else f"[red]{msg}[/red]")
    if ok:
        console.print("O JARVIS em execução liga-se sozinho em até 20 s.")


@ponte_app.command("estado")
def ponte_estado():
    from interfaces import ponte

    cfg = ponte.ler(load_config().paths.database.parent)
    console.print(f"ponte para [bold]{cfg['url']}[/bold] (token {cfg['token'][:4]}…)"
                  if cfg else "[yellow]Sem ponte.[/yellow] Use: jarvis ponte parear CODIGO")


@ponte_app.command("desligar")
def ponte_desligar():
    from interfaces import ponte

    ponte.caminho(load_config().paths.database.parent).unlink(missing_ok=True)
    console.print("Ponte removida. Reinicie o JARVIS para cortar a ligação já.")


contatos_app = typer.Typer(help="Contactos para as mensagens por voz (WhatsApp).")
app.add_typer(contatos_app, name="contatos")


def _contatos():
    from core.mensagens import ARQUIVO_CONTATOS, Contatos

    cfg = load_config()
    return Contatos(cfg.paths.database.parent / ARQUIVO_CONTATOS), cfg


@contatos_app.command("listar")
def contatos_listar():
    c, _ = _contatos()
    if not c.lista:
        console.print("[yellow]Nenhum contacto.[/yellow] Importe do iPhone com "
                      "[bold]jarvis contatos importar ficheiro.vcf[/bold].")
    for x in sorted(c.lista, key=lambda x: x.nome.lower()):
        apelidos = f"  [dim]({', '.join(x.apelidos)})[/dim]" if x.apelidos else ""
        console.print(f"  {x.nome:30s} +{x.numero}{apelidos}")


@contatos_app.command("adicionar")
def contatos_adicionar(nome: str, numero: str,
                       apelido: List[str] = typer.Option(None, "--apelido",
                           help="outro nome falado, ex.: --apelido filho")):
    from core.mensagens import normalizar_numero

    c, cfg = _contatos()
    x = c.adicionar(nome, normalizar_numero(numero, cfg.mensagens.codigo_pais), apelido)
    console.print(f"[green]Guardado:[/green] {x.nome} +{x.numero}")


@contatos_app.command("remover")
def contatos_remover(nome: str):
    c, _ = _contatos()
    console.print("[green]Removido.[/green]" if c.remover(nome)
                  else f"[yellow]Não há contacto chamado {nome}.[/yellow]")


@contatos_app.command("importar")
def contatos_importar(arquivo: Path):
    """No iPhone: Contactos > escolher > Partilhar contacto > guarde o .vcf no PC."""
    c, cfg = _contatos()
    n, fora = c.importar_vcf(arquivo, cfg.mensagens.codigo_pais)
    console.print(f"[green]{n} contactos importados.[/green]")
    if fora:
        console.print(f"[yellow]{len(fora)} ficaram de fora:[/yellow]")
        for nome, motivo in fora:
            console.print(f"  {nome}: [dim]{motivo}[/dim]")


tv_app = typer.Typer(help="TV Philips: encontrar, parear e testar.")
app.add_typer(tv_app, name="tv")


def _registro(cfg):
    from core.dispositivos import ARQUIVO_PADRAO, GerenciadorDispositivos

    return GerenciadorDispositivos(cfg.paths.database.parent / ARQUIVO_PADRAO)


@tv_app.command("procurar")
def tv_procurar(config: Path = typer.Option(None, "--config"),
                faixa: str = typer.Option("", "--faixa",
                                          help="prefixo, ex: 192.168.0")) -> None:
    """Varre a rede local atrás de TVs Philips."""
    from adapters.tv_philips import sondar, varrer
    from core.remoto import enderecos_lan

    prefixo = faixa.strip()
    if not prefixo:
        locais = enderecos_lan()
        if not locais:
            console.print("[red]sem rede.[/red]")
            raise typer.Exit(1)
        prefixo = ".".join(locais[0].split(".")[:3])
        console.print(f"[dim]minha rede: {locais[0]} — varrendo {prefixo}.1-254[/dim]")

    if prefixo.count(".") == 3:            # um IP inteiro: pergunta direto
        cred = sondar(prefixo, timeout_s=4.0)
        achados = [cred] if cred else []
    else:
        with console.status("perguntando a cada endereço da rede..."):
            achados = varrer(prefixo)

    if not achados:
        console.print("[yellow]nenhuma TV Philips respondeu.[/yellow]")
        console.print("[dim]A TV precisa estar LIGADA e na mesma rede que este PC.[/dim]")
        raise typer.Exit(1)
    for cred in achados:
        console.print(f"  [green]•[/green] [bold]{cred.nome}[/bold]  {cred.host}  "
                      f"porta {cred.porta}  API v{cred.versao}")
    console.print(f"\nPareie com: [bold]python jarvis.py tv parear {achados[0].host}[/bold]")


PENDENTE = "pareamento_pendente.json"


@tv_app.command("parear")
def tv_parear(host: str = typer.Argument(..., help="IP da TV."),
              nome: str = typer.Option("", "--nome", help="como você vai chamá-la."),
              pedir: bool = typer.Option(False, "--pedir",
                                         help="só pede o PIN à TV e para."),
              pin: str = typer.Option("", "--pin",
                                      help="conclui um pareamento já pedido."),
              config: Path = typer.Option(None, "--config")) -> None:
    """Pareia com a TV: ela mostra um PIN na tela, você digita aqui.

    A TV dá 60 SEGUNDOS entre mostrar o PIN e recebê-lo de volta. Quem estiver
    ao lado dela digita no mesmo comando; quem estiver a conduzir de longe usa
    `--pedir` e depois `--pin 1234`, que guarda o estado entre as duas
    chamadas. É a mesma troca, partida onde o relógio permite.
    """
    import json as _json

    from adapters.tv_philips import (Credencial, ErroTV, TVPhilips,
                                     confirmar_pareamento, pedir_pareamento,
                                     sondar)

    cfg = load_config(config)
    pendente = cfg.paths.database.parent / PENDENTE

    if pin.strip():
        if not pendente.is_file():
            console.print("[red]nada pendente.[/red] Rode antes com --pedir.")
            raise typer.Exit(1)
        guardado = _json.loads(pendente.read_text(encoding="utf-8"))
        cred = Credencial.de_json(guardado["credencial"])
        try:
            cred = confirmar_pareamento(cred, guardado["device_id"],
                                        guardado["auth_key"],
                                        int(guardado["timestamp"]), pin.strip())
        except ErroTV as exc:
            console.print(f"[red]{exc}[/red]")
            console.print("[dim]PIN errado ou os 60 s passaram; peça outro "
                          "com --pedir.[/dim]")
            raise typer.Exit(1)
        pendente.unlink(missing_ok=True)
        cred.nome = nome.strip() or cred.nome
        _gravar_aparelho(cfg, cred)
        return

    with console.status(f"perguntando à TV em {host}..."):
        cred = sondar(host, timeout_s=5.0)
    if cred is None:
        console.print(f"[red]nada respondeu em {host}.[/red] "
                      "A TV está ligada e nesta rede?")
        raise typer.Exit(1)
    cred.nome = nome.strip() or cred.nome
    console.print(f"achei: [bold]{cred.nome}[/bold] (API v{cred.versao}, porta {cred.porta})")

    if cred.porta == 1925:
        # Geração antiga: a API é aberta, não há PIN nenhum a trocar.
        console.print("[dim]Esta geração não usa pareamento — já está pronta.[/dim]")
    else:
        try:
            device_id, auth_key, ts = pedir_pareamento(cred)
        except ErroTV as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if pedir:
            pendente.parent.mkdir(parents=True, exist_ok=True)
            pendente.write_text(_json.dumps(
                {"credencial": cred.para_json(), "device_id": device_id,
                 "auth_key": auth_key, "timestamp": ts}), encoding="utf-8")
            console.print("\n[bold yellow]A TV está mostrando um PIN de 4 "
                          "dígitos.[/bold yellow]")
            console.print(f"Conclua em até 60 s: [bold]python jarvis.py tv "
                          f"parear {host} --pin XXXX[/bold]")
            return
        console.print("\n[bold yellow]Olhe a tela da TV: ela está mostrando um PIN.[/bold yellow]")
        digitado = typer.prompt("PIN de 4 dígitos")
        try:
            cred = confirmar_pareamento(cred, device_id, auth_key, ts, digitado)
        except ErroTV as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        cred.nome = nome.strip() or cred.nome

    _gravar_aparelho(cfg, cred)


def _gravar_aparelho(cfg, cred) -> None:
    """Fecha o pareamento: captura o MAC e grava no registro.

    O MAC é pedido AGORA, com a TV acordada e a credencial já válida, porque
    é a única janela em que ele é obtenível — dormindo, a TV não responde a
    ninguém. Sem ele, o Wake-on-LAN não existe, e ligar a TV deixa de ser
    possível para sempre.
    """
    from adapters.tv_philips import TVPhilips

    if not cred.mac:
        cred.mac = TVPhilips(cred).mac_pela_rede()
    _registro(cfg).adicionar(cred)
    console.print(f"\n[green]pareado[/green] como [bold]{cred.nome}[/bold]")
    if cred.mac:
        console.print(f"  MAC {cred.mac} — Wake-on-LAN disponível (ligar a TV apagada)")
    else:
        console.print("  [yellow]sem MAC: dá para desligar, mas não para ligar.[/yellow]")
    console.print('\nTeste: [bold]python jarvis.py tv testar[/bold]')


@tv_app.command("listar")
def tv_listar(config: Path = typer.Option(None, "--config")) -> None:
    """Mostra os aparelhos pareados e se cada um responde agora."""
    cfg = load_config(config)
    reg = _registro(cfg)
    if not reg.nomes:
        console.print("nada pareado. Rode [bold]python jarvis.py tv procurar[/bold]")
        return
    tabela = Table(title="Aparelhos")
    for col in ("Nome", "Endereço", "API", "WoL", "Agora"):
        tabela.add_column(col)
    for item in reg.para_json():
        tv = reg.cliente(item["nome"])
        tabela.add_row(item["nome"], f'{item["host"]}:{item["porta"]}',
                       f'v{item["versao"]}', "sim" if item["wol"] else "não",
                       tv.estado() if tv else "?")
    console.print(tabela)


@tv_app.command("testar")
def tv_testar(acao: str = typer.Argument("estado", help="estado|ligar|desligar|mudo|volume"),
              valor: str = typer.Argument(""),
              aparelho: str = typer.Option("", "--aparelho"),
              config: Path = typer.Option(None, "--config")) -> None:
    """Executa uma ação direto, sem passar pela voz."""
    from core.dispositivos import Acao

    cfg = load_config(config)
    reg = _registro(cfg)
    if not reg.nomes:
        console.print("[yellow]nada pareado.[/yellow]")
        raise typer.Exit(1)
    verbo = {"volume": "volume_definir", "mudo": "mudo"}.get(acao, acao)
    r = reg.executar(Acao(verbo=verbo, aparelho=aparelho or reg.nomes[0], valor=valor))
    cor = "green" if r.get("ok") else "red"
    console.print(f"[{cor}]{r.get('texto')}[/{cor}]")
    raise typer.Exit(code=0 if r.get("ok") else 1)


@tv_app.command("tecla")
def tv_tecla(teclas: List[str] = typer.Argument(..., help="teclas, em ordem."),
             aparelho: str = typer.Option("", "--aparelho"),
             espera: float = typer.Option(1.5, "--espera",
                                          help="segundos entre uma e outra."),
             config: Path = typer.Option(None, "--config")) -> None:
    """Manda teclas do controle remoto, para descobrir o que faz o quê.

    Exemplos:
        jarvis tv tecla Online
        jarvis tv tecla Online CursorRight CursorRight Confirm --espera 3
    """
    from adapters.tv_philips import ErroTV, PREFIXO_ESPERA

    cfg = load_config(config)
    reg = _registro(cfg)
    if not reg.nomes:
        console.print("[yellow]nada pareado.[/yellow]")
        raise typer.Exit(1)
    tv = reg.cliente(aparelho or reg.nomes[0])
    passos = []
    for t in teclas:
        if passos:
            passos.append(f"{PREFIXO_ESPERA}{espera}")
        passos.append(t)
    try:
        for passo in passos:
            if passo.startswith(PREFIXO_ESPERA):
                continue
            console.print(f"  [dim]->[/dim] {passo}")
        tv.sequencia(passos)
    except ErroTV as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    console.print("[green]enviado.[/green] Veja o que aconteceu na tela.")
    console.print("[dim]Se foi o que queria: jarvis tv atalho <nome> "
                  + " ".join(teclas) + "[/dim]")


@tv_app.command("atalho")
def tv_atalho(nome: str = typer.Argument(..., help="como você vai chamar, ex: netflix"),
              teclas: List[str] = typer.Argument(None, help="a sequência de teclas."),
              aparelho: str = typer.Option("", "--aparelho"),
              espera: float = typer.Option(2.0, "--espera"),
              apagar: bool = typer.Option(False, "--apagar"),
              config: Path = typer.Option(None, "--config")) -> None:
    """Grava (ou apaga) uma sequência de teclas com um nome falável.

    Depois de gravada, "Jarvis, abre a netflix na tv" toca esta sequência.
    """
    from adapters.tv_philips import PREFIXO_ESPERA

    cfg = load_config(config)
    reg = _registro(cfg)
    if not reg.nomes:
        console.print("[yellow]nada pareado.[/yellow]")
        raise typer.Exit(1)
    alvo = aparelho or reg.nomes[0]
    cred = reg.aparelhos[alvo]

    if apagar:
        if cred.atalhos.pop(nome, None) is None:
            console.print(f"[yellow]'{nome}' não estava gravado.[/yellow]")
        else:
            reg.salvar()
            console.print(f"[green]'{nome}' apagado.[/green]")
        return

    if not teclas:
        if not cred.atalhos:
            console.print("nenhum atalho gravado ainda.")
            return
        for chave, passos in cred.atalhos.items():
            console.print(f"  [bold]{chave}[/bold]  {' '.join(passos)}")
        return

    passos = []
    for t in teclas:
        if passos:
            passos.append(f"{PREFIXO_ESPERA}{espera}")
        passos.append(t)
    cred.atalhos[nome] = passos
    reg.salvar()
    console.print(f"[green]gravado[/green] '{nome}' em {alvo}: "
                  f"{' '.join(passos)}")
    console.print(f'\nTeste dizendo: [bold]"Jarvis, abre {nome} na tv"[/bold]')


@app.command()
def celular(config: Path = typer.Option(None, "--config"),
            porta: int = typer.Option(8765, "--porta")) -> None:
    """Mostra o endereço e o token para configurar o Atalho do iPhone."""
    from core.remoto import enderecos_lan, token_atual, url_publica

    cfg = load_config(config)
    token = token_atual(cfg.paths.database.parent)
    ips = enderecos_lan()
    # Estado real do modo servidor (config.yaml + env), não só a variável.
    publica = url_publica(not cfg.audio.habilitado)
    console.print("[bold cyan]JARVIS no iPhone[/bold cyan]\n")
    # Num contentor (VPS) pode não haver endereço de LAN, e o URL público basta:
    # só sai com erro se não houver nenhum dos dois.
    if not ips and not publica:
        console.print("[red]este PC não está em rede nenhuma.[/red]")
        raise typer.Exit(1)

    # QUAL ENDEREÇO ANUNCIAR, quando a máquina tem várias redes ao mesmo tempo.
    # `enderecos_lan` devolve primeiro o da rota padrão — que aqui é o cabo USB
    # do celular, uma rede onde o iPhone nunca vai estar. A pista boa é o
    # aparelho já pareado: o celular está na mesma casa que a TV, logo o
    # endereço certo é o que divide a rede com ela.
    aparelhos = _registro(cfg).para_json()
    for item in aparelhos:
        rede = ".".join(str(item.get("host", "")).split(".")[:3])
        iguais = [ip for ip in ips if ip.startswith(rede + ".")]
        if iguais:
            ips = iguais + [ip for ip in ips if ip not in iguais]
            console.print(f"[dim]usando a rede de '{item['nome']}' "
                          f"({rede}.x) — é onde o celular vai estar[/dim]\n")
            break
    from core.remoto import criar_codigo

    codigo = criar_codigo(cfg.paths.database.parent)
    console.print("[bold]No iPhone, abra o Safari e escreva:[/bold]\n")
    _pagina = (f"{publica}/c/{codigo}" if publica
               else f"{ips[0]}:{porta}/celular?c={codigo}")
    console.print(f"     [bold green]{_pagina}[/bold green]\n")
    console.print("[dim]Curto de propósito: um token de 43 caracteres colado "
                  "num celular quase sempre chega cortado, e o servidor só "
                  "consegue dizer '401'. O código vale 15 minutos e morre "
                  "após 10 erros; a página do outro lado tem o token com "
                  "botão de copiar.[/dim]\n")
    from core.remoto import endereco_tailscale

    ts = endereco_tailscale()
    if ts.get("ligado"):
        alvo_ts = ts.get("nome") or ts.get("ip")
        console.print("  [bold green]Fora de casa (Tailscale):[/bold green]")
        console.print(f"    http://{alvo_ts}:{porta}/api/falar")
        console.print("  [dim]Serve em casa e fora, com a app Tailscale ligada "
                      "no iPhone. É a URL recomendada para o Atalho.[/dim]\n")
    elif ts:
        console.print("  [yellow]Tailscale instalado mas desligado[/yellow] — "
                      "entre na conta pelo ícone na bandeja.\n")
    if publica:
        console.print("  [bold green]Servidor (endereço público):[/bold green]")
        console.print(f"    {publica}/api/falar")
        console.print("  [dim]Em modo servidor 'jarvis.local' não existe; o "
                      "Atalho usa este endereço (JARVIS_URL_PUBLICO).[/dim]\n")
        console.print("Se o servidor não estiver no ar, suba-o (docs/VPS.md).")
        return
    console.print("  [bold]Só em casa, prefira o NOME ao número:[/bold]")
    console.print(f"    http://jarvis.local:{porta}/api/falar")
    console.print("  [dim]O IP vem do roteador e pode mudar; o nome não. O "
                  "JARVIS anuncia 'jarvis.local' na rede enquanto estiver "
                  "aberto para ela.[/dim]\n")
    console.print(f"  [dim]reserva, se o nome falhar: http://{ips[0]}:{porta}/api/falar[/dim]")
    # Só o início: o token completo está na página que o código acima abre.
    # Numa consola partilhada (Easypanel) o ecrã fica no histórico.
    console.print(f"  [dim]Token       {token[:4]}… (completo na página do "
                  f"código)[/dim]\n")
    console.print("Se o servidor não estiver no ar, suba aberto para a rede:")
    console.print(f"  [bold]python jarvis.py voz --host 0.0.0.0 --port {porta}[/bold]")
    if len(ips) > 1:
        console.print(f"[dim]outros endereços desta máquina: {', '.join(ips[1:])}[/dim]")


@app.command()
def dispositivos() -> None:
    """Lista os dispositivos de áudio vistos pelo sistema."""
    import sounddevice as sd

    tabela = Table(title="Dispositivos de áudio")
    tabela.add_column("#"); tabela.add_column("Nome"); tabela.add_column("In")
    tabela.add_column("Out"); tabela.add_column("Taxa")
    padrao_in, padrao_out = sd.default.device
    for i, d in enumerate(sd.query_devices()):
        marca = ""
        if i == padrao_in:
            marca = " [green](entrada padrão)[/green]"
        if i == padrao_out:
            marca += " [magenta](saída padrão)[/magenta]"
        tabela.add_row(str(i), d["name"] + marca, str(d["max_input_channels"]),
                       str(d["max_output_channels"]), str(int(d["default_samplerate"])))
    console.print(tabela)


if __name__ == "__main__":
    app()
