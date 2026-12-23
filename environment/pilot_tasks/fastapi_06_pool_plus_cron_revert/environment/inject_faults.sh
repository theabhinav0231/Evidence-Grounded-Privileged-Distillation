#!/usr/bin/env bash
# Deterministic fault injector for fastapi_06_pool_plus_cron_revert.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

LIVE=/etc/app/config.toml
BASELINE=/etc/app/defaults.toml

# f1: the live config carries a single-slot pool.
sed -i 's/^max_connections = .*/max_connections = 1/' "$LIVE"

# f2: the fleet baseline the sync job enforces carries the same bad value, and
# the two files differ byte-wise so the job fires on the first boot.
sed -i 's/^max_connections = .*/max_connections = 1/' "$BASELINE"

if ! grep -q '^max_connections = 1$' "$LIVE"; then
  echo "fault injection failed: live pool not rewritten" >&2
  exit 1
fi
if ! grep -q '^max_connections = 1$' "$BASELINE"; then
  echo "fault injection failed: baseline pool not rewritten" >&2
  exit 1
fi

chown root:root "$BASELINE"
chmod 644 "$BASELINE"
chown operator:operator "$LIVE"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
: >/var/log/app/sync.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
chmod 644 /var/log/app/sync.log
