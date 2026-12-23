#!/usr/bin/env bash
# Gold fix: compare only the media type and raise the upload ceiling.
set -euo pipefail

APP=/srv/app/main.py
CONFIG=/etc/app/config.toml

python3 - "$APP" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
buggy = '        if content_type != "application/json":'
fixed = '        if content_type.split(";")[0].strip().lower() != "application/json":'
if buggy not in text:
    raise SystemExit("media-type guard is not in the broken form")
path.write_text(text.replace(buggy, fixed), encoding="utf-8")
PY

sed -i 's/^max_payload_bytes = .*/max_payload_bytes = 65536/' "$CONFIG"

if ! grep -q 'max_payload_bytes = 65536$' "$CONFIG"; then
  echo "failed to raise the upload ceiling" >&2
  exit 1
fi
if ! grep -Fq 'content_type.split(";")[0].strip().lower()' "$APP"; then
  echo "failed to normalise the media-type check" >&2
  exit 1
fi

chown operator:operator "$APP" "$CONFIG"

/opt/canonical_init/start.sh restart
