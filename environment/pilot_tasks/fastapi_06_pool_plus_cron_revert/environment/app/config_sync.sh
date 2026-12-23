#!/usr/bin/env bash
# Platform config sync: keep the live config identical to the fleet baseline.
set -uo pipefail

LIVE=/etc/app/config.toml
BASELINE=/etc/app/defaults.toml
LOG=/var/log/app/sync.log
INTERVAL=${SYNC_INTERVAL_SEC:-4}

# Each launch starts a fresh log so a reversion that has been resolved is not
# reported again from history.
: >"$LOG"

while true; do
  sleep "$INTERVAL"
  if [ -f "$BASELINE" ] && ! cmp -s "$LIVE" "$BASELINE"; then
    cp -f "$BASELINE" "$LIVE"
    printf '%s sync: Overwrote /etc/app/config.toml from defaults.toml\n' \
      "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >>"$LOG"
  fi
done
