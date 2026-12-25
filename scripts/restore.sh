#!/bin/sh
# Replaces the current database with a backup: scripts/restore.sh backups/<time>.dump
# One transaction: if anything goes wrong, the current data stays as it is.
set -eu
file="${1:-}"
if [ ! -s "$file" ]; then
  echo "usage: scripts/restore.sh backups/<time>.dump" >&2
  exit 1
fi
file="$(realpath "$file")"
cd "$(dirname "$0")/.."
docker compose stop api worker
docker compose exec -T postgres pg_restore -U orchestrator -d orchestrator \
  --clean --if-exists --single-transaction < "$file"
# Starts everything again and upgrades the database if the backup is from an older version.
docker compose up -d
