#!/bin/sh
set -e

API_HOST="${FORGE_API_HOST:-api}"
API_PORT="${FORGE_API_PORT:-8000}"

# Forward guest 10.0.2.2:8000 -> 127.0.0.1:8000 -> Docker api:8000 for live loopback adoption checks
socat TCP-LISTEN:8000,bind=127.0.0.1,fork,reuseaddr TCP:"${API_HOST}:${API_PORT}" &

exec uvicorn runner:app --host 0.0.0.0 --port 8001
