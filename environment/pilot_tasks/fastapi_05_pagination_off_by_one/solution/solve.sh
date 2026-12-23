#!/usr/bin/env bash
# Gold fix: restore 1-based windows and an exact row limit.
set -euo pipefail

APP=/srv/app/main.py

sed -i 's/offset = page \* limit/offset = (page - 1) * limit/' "$APP"
sed -i 's/(limit + 1, offset)/(limit, offset)/' "$APP"

if ! grep -Fq 'offset = (page - 1) * limit' "$APP"; then
  echo "failed to restore the 1-based window" >&2
  exit 1
fi
if ! grep -Fq '(limit, offset)' "$APP"; then
  echo "failed to restore the exact row limit" >&2
  exit 1
fi

/opt/canonical_init/start.sh restart
