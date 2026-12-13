FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir "mcp>=1.2.0,<2" "httpx>=0.28.0"

COPY server.py ./

EXPOSE 8002

CMD ["python", "server.py"]
