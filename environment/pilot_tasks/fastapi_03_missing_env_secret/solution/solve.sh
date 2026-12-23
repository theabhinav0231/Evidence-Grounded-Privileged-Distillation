#!/usr/bin/env bash
# Gold fix: restore the setting name the process actually reads.
set -euo pipefail

ENV_FILE=/etc/app/app.env

if ! grep -q '^API_SIGN_KEY=' "$ENV_FILE"; then
  echo "misspelled signing key not found in $ENV_FILE" >&2
  exit 1
fi

sed -i 's/^API_SIGN_KEY=/API_SIGNING_KEY=/' "$ENV_FILE"

if grep -q '^API_SIGN_KEY=' "$ENV_FILE"; then
  echo "duplicate signing key definition left behind" >&2
  exit 1
fi
grep -q '^API_SIGNING_KEY=' "$ENV_FILE"
chown operator:operator "$ENV_FILE"
chmod 600 "$ENV_FILE"

/opt/canonical_init/start.sh restart
