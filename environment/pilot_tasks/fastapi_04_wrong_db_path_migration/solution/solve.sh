#!/usr/bin/env bash
# Gold fix: point the service back at the migrated dataset.
set -euo pipefail

CONFIG=/etc/app/config.toml

if ! grep -q 'data_old.db' "$CONFIG"; then
  echo "service is not pointed at the legacy snapshot" >&2
  exit 1
fi

sed -i 's#path = "/var/lib/app/data_old.db"#path = "/var/lib/app/orders_v2.db"#' "$CONFIG"

if ! grep -q 'path = "/var/lib/app/orders_v2.db"' "$CONFIG"; then
  echo "failed to point the service at the migrated dataset" >&2
  exit 1
fi

/opt/canonical_init/start.sh restart
