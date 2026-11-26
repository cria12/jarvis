"""Gera deploy/Dockerfile.easypanel com o código do roteador embutido.

O serviço "router" do Easypanel usa a fonte "Dockerfile" (não há repositório
Git): o vps_router.py e o core/canal_whatsapp.py vão dentro do próprio
Dockerfile, em gzip+base64. Correr depois de mudar qualquer um dos dois:

    python remoto/controle/deploy/gerar_dockerfile.py
"""
import base64
import gzip
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
DESTINO = Path(__file__).with_name("Dockerfile.easypanel")


def _b64(rel: str) -> str:
    return base64.b64encode(gzip.compress((RAIZ / rel).read_bytes(), 9, mtime=0)).decode()


def gerar() -> str:
    return f'''# vps_router (controle.example.com) para o Easypanel, como fonte "Dockerfile".
# Gerado por remoto/controle/deploy/gerar_dockerfile.py: o código vai embutido
# (gzip+base64) porque o serviço não tem repositório Git.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=Europe/Lisbon \\
    ROUTER_HOST=0.0.0.0 ROUTER_PORT=8780 ROUTER_STT_PASTA=/modelos
WORKDIR /app
RUN pip install "fastapi>=0.110" "uvicorn[standard]>=0.29" "httpx>=0.27" "redis>=5" \\
    "faster-whisper==1.2.1" "av>=12" numpy
RUN echo '{_b64("core/canal_whatsapp.py")}' | base64 -d | gunzip > canal_whatsapp.py \\
 && echo '{_b64("remoto/controle/vps_router.py")}' | base64 -d | gunzip > vps_router.py \\
 && python -c "import vps_router"
EXPOSE 8780
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \\
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8780/saude',timeout=4)"
CMD ["uvicorn", "vps_router:app", "--host", "0.0.0.0", "--port", "8780", "--proxy-headers", "--forwarded-allow-ips", "*"]
'''


if __name__ == "__main__":
    DESTINO.write_text(gerar(), encoding="utf-8")
    print(DESTINO, DESTINO.stat().st_size, "bytes")
