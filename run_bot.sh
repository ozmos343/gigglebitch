#!/bin/bash
# run the discord bot locally. needs DISCORD_TOKEN in the environment
# (or in .env) — it is never printed, logged, or written to a file.
set -e
cd "$(dirname "$0")"
export PYTHONHASHSEED=0
export PYTHONPATH="$PWD"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
if [ -z "$DISCORD_TOKEN" ]; then
  echo "error: DISCORD_TOKEN is not set" >&2
  exit 2
fi
exec .venv/bin/python bot.py
