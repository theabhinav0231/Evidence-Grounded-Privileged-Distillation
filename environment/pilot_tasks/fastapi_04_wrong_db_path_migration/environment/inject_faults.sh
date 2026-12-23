#!/usr/bin/env bash
# Deterministic fault injector for fastapi_04_wrong_db_path_migration.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONFIG=/etc/app/config.toml
MIGRATED=/var/lib/app/orders_v2.db
LEGACY=/var/lib/app/data_old.db

# Build both datasets: the migrated one with the live orders, and the frozen
# pre-migration snapshot that still carries the legacy schema only.
python3 - "$MIGRATED" "$LEGACY" <<'PY'
import sqlite3
import sys

migrated, legacy = sys.argv[1], sys.argv[2]

connection = sqlite3.connect(migrated)
connection.execute(
    "CREATE TABLE IF NOT EXISTS orders ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "customer TEXT NOT NULL, "
    "total_cents INTEGER NOT NULL)"
)
connection.executemany(
    "INSERT INTO orders (customer, total_cents) VALUES (?, ?)",
    [
        ("acme-corp", 125000),
        ("globex", 98000),
        ("initech", 4500),
        ("umbrella", 77000),
    ],
)
connection.commit()
connection.close()

old = sqlite3.connect(legacy)
old.execute(
    "CREATE TABLE IF NOT EXISTS legacy_notes ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, note TEXT NOT NULL)"
)
old.execute("INSERT INTO legacy_notes (note) VALUES ('pre-migration snapshot')")
old.commit()
old.close()
PY

# f1: the service is pointed at the frozen snapshot instead of the migrated data.
sed -i 's#path = "/var/lib/app/orders_v2.db"#path = "/var/lib/app/data_old.db"#' "$CONFIG"
if ! grep -q 'data_old.db' "$CONFIG"; then
  echo "fault injection failed: database path not rewritten" >&2
  exit 1
fi

chown operator:operator "$CONFIG" "$MIGRATED" "$LEGACY"
chmod 644 "$CONFIG"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
