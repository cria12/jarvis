# JARVIS em modo servidor — para a VPS (Hostinger + Easypanel). Ver docs/VPS.md.
#
# Python 3.10 porque é o do PC: o servidor tem de ser o MESMO JARVIS que já
# foi testado lá, não uma variação com outra versão da linguagem.
FROM python:3.10-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    # Sem microfone, alto-falante, Whisper e voz: o celular manda texto.
    JARVIS_AUDIO=0 \
    # WhatsApp do PC não existe num servidor Linux.
    JARVIS_MENSAGENS=0 \
    # Sem documentos na VPS: poupa ~3 GB de RAM (e5 + reranker), medido.
    JARVIS_DOCUMENTOS=0 \
    # Ferramentas são do PC; a lista delas custava ~775 tokens por pergunta.
    JARVIS_FERRAMENTAS=0 \
    # O Ollama é o serviço vizinho do docker-compose.
    OLLAMA_BASE_URL=http://ollama:11434 \
    # A VPS corre em UTC: sem isto, "que horas são?" dava uma hora a menos
    # do que em Portugal (visto a 30/09: 20:15 com o relógio de casa a 21:15).
    TZ=Europe/Lisbon

WORKDIR /app

# Dependências primeiro: mudam pouco, e assim a camada fica em cache e cada
# atualização do código não reinstala 1 GB de bibliotecas.
COPY requirements-servidor.txt .
RUN pip install -r requirements-servidor.txt

COPY . .

# Dados (token, memória, contactos, TV, índice, modelos) vivem num VOLUME
# montado em /app/data: sobrevivem a cada nova versão do contentor.
VOLUME /app/data
EXPOSE 8765

# "Nunca desligar": o Easypanel corre em Docker Swarm, que SUBSTITUI um
# contentor que fica "unhealthy". O teste é o mesmo que o vigilante do PC
# usa: o servidor responde e nenhum turno está preso.
HEALTHCHECK --interval=30s --timeout=10s --start-period=300s --retries=4 \
  CMD python -c "import json,urllib.request as u,sys; d=json.load(u.urlopen('http://127.0.0.1:8765/api/saude',timeout=8)); sys.exit(1 if float(d.get('turno_s') or 0) > 600 else 0)"

CMD ["python", "jarvis.py", "voz", "--host", "0.0.0.0", "--port", "8765"]
