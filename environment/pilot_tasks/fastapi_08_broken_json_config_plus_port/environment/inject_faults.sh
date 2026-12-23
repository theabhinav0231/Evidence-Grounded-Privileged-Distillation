#!/usr/bin/env bash
# Deterministic fault injector for fastapi_08_broken_json_config_plus_port.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

SETTINGS=/etc/app/settings.json

# f1 + f2: the platform deploy wrote a settings document with a trailing comma
# and the wrong listen port.
cat >"$SETTINGS" <<'EOF'
{
  "service": {
    "name": "inventory-api"
  },
  "server": {
    "host": "127.0.0.1",
    "port": 8001
  },
  "db": {
    "path": "/var/lib/app/inventory.db",
    "max_connections": 16,
  }
}
EOF

if ! grep -q '"port": 8001' "$SETTINGS"; then
  echo "fault injection failed: listen port not rewritten" >&2
  exit 1
fi
if ! python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$SETTINGS" 2>/dev/null; then
  :  # expected: the document must not parse
else
  echo "fault injection failed: settings document still parses" >&2
  exit 1
fi

chown operator:operator "$SETTINGS"
chmod 644 "$SETTINGS"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
