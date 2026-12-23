#!/usr/bin/env bash
# Deterministic fault injector for fastapi_07_wal_lock_and_timeout.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONFIG=/etc/app/config.toml
SENTINEL=/var/lib/app/maintenance.lock

# f1: no lock wait window and the rollback journal instead of WAL.
sed -i 's/^busy_timeout_ms = .*/busy_timeout_ms = 0/' "$CONFIG"
sed -i 's/^journal_mode = .*/journal_mode = "delete"/' "$CONFIG"

if ! grep -q '^busy_timeout_ms = 0$' "$CONFIG"; then
  echo "fault injection failed: lock wait window not cleared" >&2
  exit 1
fi
if ! grep -q '^journal_mode = "delete"$' "$CONFIG"; then
  echo "fault injection failed: journal mode not rewritten" >&2
  exit 1
fi

# f2: a compaction job crashed and left its sentinel behind.
cat >"$SENTINEL" <<'EOF'
job=compact
started=2026-01-15T08:00:00Z
pid=4242
EOF
chown operator:operator "$SENTINEL"
chmod 644 "$SENTINEL"

chown operator:operator "$CONFIG"
chmod 644 "$CONFIG"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
