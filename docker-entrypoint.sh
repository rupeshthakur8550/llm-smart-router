#!/bin/sh
set -eu

# Auto-run Alembic migrations when configured with PostgreSQL unless explicitly skipped.
if [ "${SKIP_MIGRATIONS:-false}" != "true" ] && [ -n "${DATABASE_URL:-}" ]; then
  case "${DATABASE_URL}" in
    postgresql*)
      .venv/bin/alembic upgrade head
      ;;
  esac
fi

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"
WORKERS="${GATEWAY_WORKERS:-1}"

exec .venv/bin/uvicorn llm_playground.main:app \
  --host "${HOST}" \
  --port "${PORT}" \
  --workers "${WORKERS}"
