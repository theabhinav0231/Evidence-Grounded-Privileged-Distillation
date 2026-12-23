#!/usr/bin/env bash
# Deterministic fault injector for fastapi_03_missing_env_secret.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

ENV_FILE=/etc/app/app.env
DB=/var/lib/app/inventory.db

# f1: the platform wrote the signing key under a misspelled name.
sed -i 's/^API_SIGNING_KEY=/API_SIGN_KEY=/' "$ENV_FILE"
if grep -q '^API_SIGNING_KEY=' "$ENV_FILE"; then
  echo "fault injection failed: signing key name unchanged" >&2
  exit 1
fi
grep -q '^API_SIGN_KEY=' "$ENV_FILE"
chown operator:operator "$ENV_FILE"
chmod 600 "$ENV_FILE"

# Seed the data set the authenticated endpoints serve.
python3 - "$DB" <<'PY'
import sqlite3
import sys

connection = sqlite3.connect(sys.argv[1])
connection.execute(
    "CREATE TABLE IF NOT EXISTS items ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "name TEXT NOT NULL, "
    "qty INTEGER NOT NULL)"
)
connection.executemany(
    "INSERT INTO items (name, qty) VALUES (?, ?)",
    [("widget-a", 5), ("widget-b", 2), ("widget-c", 9)],
)
connection.commit()
connection.close()
PY
chown operator:operator "$DB"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
