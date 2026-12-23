#!/bin/sh
# Saves the PostgreSQL database (accounts, tasks, usage) to backups/<time>.dump.
# On a server, run it every night from cron and copy the file to another machine.
set -eu
cd "$(dirname "$0")/.."
umask 077
mkdir -p backups
file="backups/$(date -u +%Y%m%d-%H%M%S).dump"
docker compose exec -T postgres pg_dump -U orchestrator -Fc orchestrator > "$file.part"
mv "$file.part" "$file" # only a complete backup gets the final name
echo "saved $file"
