#!/usr/bin/env bash
# Gold fix: give the service account ownership of its database, then reboot.
set -euo pipefail

DB=/var/lib/app/inventory.db

chown operator:operator "$DB"
chmod 644 "$DB"

if [ "$(stat -c '%U:%a' "$DB")" != "operator:644" ]; then
  echo "failed to hand the database to the service account" >&2
  exit 1
fi

/opt/canonical_init/start.sh restart
