#!/usr/bin/env bash
# Deterministic fault injector for fastapi_10_schema_drift_plus_cache_stale.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

APP=/srv/app/main.py
CONFIG=/etc/app/config.toml
DB=/var/lib/app/orders.db

# f1: the live database is still on the pre-migration schema.
python3 - "$DB" <<'PY'
import sqlite3
import sys

connection = sqlite3.connect(sys.argv[1])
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
PY
chown operator:operator "$DB"

if sqlite3 "$DB" "PRAGMA table_info(orders);" | grep -q '|status|'; then
  echo "fault injection failed: status column already present" >&2
  exit 1
fi

# f2: status updates never invalidate the read cache.
python3 - "$APP" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
needle = "    CACHE.pop(order_id, None)\n"
if needle not in text:
    raise SystemExit("fault injection failed: cache invalidation not found")
path.write_text(text.replace(needle, ""), encoding="utf-8")
PY
sed -i 's/^cache_ttl_sec = .*/cache_ttl_sec = 99999/' "$CONFIG"

# f3: the paid state can no longer advance to shipped.
python3 - "$APP" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
needle = '    "paid": {"shipped"},'
if needle not in text:
    raise SystemExit("fault injection failed: transition table not found")
path.write_text(text.replace(needle, '    "paid": set(),'), encoding="utf-8")
PY

if ! grep -q 'cache_ttl_sec = 99999$' "$CONFIG"; then
  echo "fault injection failed: cache lifetime not rewritten" >&2
  exit 1
fi
if grep -Fq 'CACHE.pop(order_id, None)' "$APP"; then
  echo "fault injection failed: cache invalidation still present" >&2
  exit 1
fi
if ! grep -Fq '"paid": set(),' "$APP"; then
  echo "fault injection failed: transition table unchanged" >&2
  exit 1
fi

chown operator:operator "$APP" "$CONFIG"
chmod 644 "$CONFIG"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
