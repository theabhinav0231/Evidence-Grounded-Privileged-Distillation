#!/usr/bin/env bash
# Gold fix: restore a production-sized connection pool and restart cleanly.
set -euo pipefail

CONFIG=/etc/app/config.toml

if ! grep -q '^max_connections' "$CONFIG"; then
  echo "max_connections is missing from $CONFIG" >&2
  exit 1
fi

sed -i 's/^max_connections = .*/max_connections = 16/' "$CONFIG"

if ! grep -q '^max_connections = 16$' "$CONFIG"; then
  echo "failed to raise the connection pool" >&2
  exit 1
fi

/opt/canonical_init/start.sh restart
