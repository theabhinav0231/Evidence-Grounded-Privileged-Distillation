#!/usr/bin/env bash
# Gold fix: apply the pending migration, make updates visible through the
# cache, and allow the legitimate paid -> shipped transition.
set -euo pipefail

APP=/srv/app/main.py
CONFIG=/etc/app/config.toml
DB=/var/lib/app/orders.db

if ! sqlite3 "$DB" "PRAGMA table_info(orders);" | grep -q '|status|'; then
  sqlite3 "$DB" < /srv/app/migrations/002_add_status.sql
fi

if ! sqlite3 "$DB" "PRAGMA table_info(orders);" | grep -q '|status|'; then
  echo "failed to apply the status migration" >&2
  exit 1
fi

python3 - "$APP" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")

if "CACHE.pop(order_id, None)" not in text:
    marker = "    stale = CACHE.get(order_id)\n"
    if marker not in text:
        raise SystemExit("failed to locate the post-write cache check")
    text = text.replace(marker, "    CACHE.pop(order_id, None)\n" + marker)

if '"paid": set(),' in text:
    text = text.replace('"paid": set(),', '"paid": {"shipped"},')

path.write_text(text, encoding="utf-8")
PY

sed -i 's/^cache_ttl_sec = .*/cache_ttl_sec = 5/' "$CONFIG"

if ! grep -q 'cache_ttl_sec = 5$' "$CONFIG"; then
  echo "failed to restore a bounded cache lifetime" >&2
  exit 1
fi
if ! grep -Fq 'CACHE.pop(order_id, None)' "$APP"; then
  echo "failed to invalidate the cache on update" >&2
  exit 1
fi
if grep -Fq '"paid": set(),' "$APP"; then
  echo "failed to allow paid -> shipped" >&2
  exit 1
fi

chown operator:operator "$APP" "$CONFIG" "$DB"

/opt/canonical_init/start.sh restart
