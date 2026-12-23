#!/usr/bin/env bash
# Deterministic fault injector for fastapi_01_pool_exhaustion.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONFIG=/etc/app/config.toml

# f1: cap the database connection pool at a single slot.
sed -i 's/^max_connections = .*/max_connections = 1/' "$CONFIG"
if ! grep -q '^max_connections = 1$' "$CONFIG"; then
  echo "fault injection failed: pool size not rewritten" >&2
  exit 1
fi

# Start from clean, empty diagnostics so nothing stale is mistaken for evidence.
: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator "$CONFIG" /var/log/app/worker.log /var/log/app/startup.log
chmod 644 "$CONFIG"
