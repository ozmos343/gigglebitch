#!/bin/bash
# run the gigglebitch api locally. no secrets needed.
set -e
cd "$(dirname "$0")"
export PYTHONHASHSEED=0
export PYTHONPATH="$PWD"
# optional: load .env if present (GIGGLE_API_TOKEN etc) — never echo it
if [ -f .env ]; then set -a; . ./.env; set +a; fi
HOST="${GIGGLE_API_HOST:-127.0.0.1}"
PORT="${GIGGLE_API_PORT:-8000}"
exec .venv/bin/uvicorn server:app --host "$HOST" --port "$PORT"
