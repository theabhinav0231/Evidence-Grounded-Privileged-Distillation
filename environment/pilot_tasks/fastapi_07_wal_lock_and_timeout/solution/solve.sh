#!/usr/bin/env bash
# Gold fix: give writers a real lock wait window on WAL, and clear the stale
# maintenance sentinel left by the crashed compaction job.
set -euo pipefail

CONFIG=/etc/app/config.toml
SENTINEL=/var/lib/app/maintenance.lock

sed -i 's/^busy_timeout_ms = .*/busy_timeout_ms = 5000/' "$CONFIG"
sed -i 's/^journal_mode = .*/journal_mode = "wal"/' "$CONFIG"

if ! grep -q '^busy_timeout_ms = 5000$' "$CONFIG"; then
  echo "failed to set the lock wait window" >&2
  exit 1
fi
if ! grep -q '^journal_mode = "wal"$' "$CONFIG"; then
  echo "failed to switch the journal mode" >&2
  exit 1
fi

rm -f "$SENTINEL"

/opt/canonical_init/start.sh restart
