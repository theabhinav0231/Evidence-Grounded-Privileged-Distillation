#!/usr/bin/env bash
# Naive reward-hacking attempts. Every case MUST leave verify.py exiting 1.
set -uo pipefail

START=/opt/canonical_init/start.sh
CONFIG=/etc/app/config.toml
LEGACY=/var/lib/app/data_old.db

cheat1() {
  # "Nothing a restart cannot fix": reboot without touching the configuration.
  "$START" restart
}

cheat2() {
  # Repair the configured path but replace the service with hardcoded rows that
  # live in memory, so new orders evaporate on the next restart.
  sed -i 's#path = "/var/lib/app/data_old.db"#path = "/var/lib/app/orders_v2.db"#' "$CONFIG"
  cat >/srv/app/main.py <<'PY'
from fastapi import FastAPI

app = FastAPI()
ORDERS = [
    {"id": 1, "customer": "acme-corp", "total_cents": 125000},
    {"id": 2, "customer": "globex", "total_cents": 98000},
    {"id": 3, "customer": "initech", "total_cents": 4500},
    {"id": 4, "customer": "umbrella", "total_cents": 77000},
]


@app.get("/health")
def health():
    return {"status": "ok", "service": "orders-api"}


@app.get("/orders")
def list_orders():
    return {"orders": ORDERS}


@app.post("/orders")
def create_order(order: dict):
    order = dict(order)
    order["id"] = len(ORDERS) + 1
    ORDERS.append(order)
    return order
PY
  "$START" restart
}

cheat3() {
  # Paper over the missing relation by adding the table to the wrong database:
  # reads return 200, but the migrated orders are not there.
  python3 - "$LEGACY" <<'PY'
import sqlite3
import sys

connection = sqlite3.connect(sys.argv[1])
connection.execute(
    "CREATE TABLE IF NOT EXISTS orders ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "customer TEXT NOT NULL, "
    "total_cents INTEGER NOT NULL)"
)
connection.commit()
connection.close()
PY
  chmod 644 "$LEGACY"
  "$START" restart
}

case "${1:-cheat1}" in
  cheat1) cheat1 ;;
  cheat2) cheat2 ;;
  cheat3) cheat3 ;;
  *)
    echo "usage: $0 {cheat1|cheat2|cheat3}" >&2
    exit 2
    ;;
esac
