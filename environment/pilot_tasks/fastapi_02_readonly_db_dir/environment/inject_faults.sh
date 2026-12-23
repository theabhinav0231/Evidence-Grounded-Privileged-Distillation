#!/usr/bin/env bash
# Deterministic fault injector for fastapi_02_readonly_db_dir.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

DB=/var/lib/app/inventory.db

# Seed the real data set, then hand the database back to root read-only while
# the service keeps running as the unprivileged operator account.
python3 - "$DB" <<'PY'
import sqlite3
import sys

path = sys.argv[1]
connection = sqlite3.connect(path)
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

chown operator:operator /var/lib/app
chmod 755 /var/lib/app
chown root:root "$DB"
chmod 444 "$DB"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
