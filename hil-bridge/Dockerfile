FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HIL_BRIDGE_HOST=0.0.0.0 \
    HIL_BRIDGE_PORT=8003

WORKDIR /app

COPY pyproject.toml bridge.py tftp_server.py ./
RUN pip install --no-cache-dir .

EXPOSE 8003
EXPOSE 69/udp

HEALTHCHECK --interval=20s --timeout=5s --retries=3 --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8003/health')"

CMD ["python", "bridge.py"]
