#!/usr/bin/env bash
# Deterministic fault injector for fastapi_05_pagination_off_by_one.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

APP=/srv/app/main.py
DB=/var/lib/app/catalogue.db

# f1: make the window 0-based and ask for one row too many.
sed -i 's/offset = (page - 1) \* limit/offset = page * limit/' "$APP"
sed -i 's/(limit, offset)/(limit + 1, offset)/' "$APP"

if ! grep -Fq 'offset = page * limit' "$APP"; then
  echo "fault injection failed: window arithmetic unchanged" >&2
  exit 1
fi
if ! grep -Fq '(limit + 1, offset)' "$APP"; then
  echo "fault injection failed: row limit unchanged" >&2
  exit 1
fi

# Seed a deterministic twelve-row catalogue (ids 1..12).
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
    [(f"item-{index:02d}", index) for index in range(1, 13)],
)
connection.commit()
connection.close()
PY
chown operator:operator "$DB"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
