#!/usr/bin/env bash
# Inspect or undo TimescaleDB compression on price_observations.
# Usage: ./scripts/compression.sh status    read-only: chunk counts, compressed chunks, policy jobs, row counts
#        ./scripts/compression.sh undo      remove the columnstore policy and decompress every chunk
# Reads DATABASE_URL from the environment, or from .env without printing it (same as scripts/migrate.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -z "${DATABASE_URL:-}" ] && [ -f .env ]; then
  DATABASE_URL="$(grep -E '^DATABASE_URL=' .env | head -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e 's/[[:space:]]*#.*$//')"
fi
[ -n "${DATABASE_URL:-}" ] || { echo "DATABASE_URL is not set" >&2; exit 1; }
q() { psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -X -q "$@"; }

status() {
  q -c "SELECT hypertable_name, count(*) AS chunks, count(*) FILTER (WHERE is_compressed) AS compressed,
               min(range_start)::date AS oldest, max(range_end)::date AS newest
        FROM timescaledb_information.chunks GROUP BY 1 ORDER BY 1;"
  q -c "SELECT job_id, proc_name, hypertable_name, schedule_interval, config
        FROM timescaledb_information.jobs WHERE proc_name ILIKE '%columnstore%' OR proc_name ILIKE '%compress%';"
  q -c "SELECT (SELECT count(*) FROM listings) AS listings, (SELECT count(*) FROM price_observations) AS observations;"
}

undo() {
  echo "applying db/migrations/006_undo_compression.sql (policy off, chunks decompressed one at a time)"
  q -f db/migrations/006_undo_compression.sql
  status
}

case "${1:-status}" in
  status) status ;;
  undo) undo ;;
  *) echo "usage: $0 status|undo" >&2; exit 2 ;;
esac
