#!/usr/bin/env bash
# Deterministic fault injector for fastapi_09_cors_and_body_limit.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

APP=/srv/app/main.py
CONFIG=/etc/app/config.toml

# f1: compare the raw header instead of the media type.
python3 - "$APP" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
fixed = '        if content_type.split(";")[0].strip().lower() != "application/json":'
buggy = '        if content_type != "application/json":'
if fixed not in text:
    raise SystemExit("fault injection failed: media-type guard not found")
path.write_text(text.replace(fixed, buggy), encoding="utf-8")
PY

# f2: a 64-byte ceiling rejects every real batch.
sed -i 's/^max_payload_bytes = .*/max_payload_bytes = 64/' "$CONFIG"

if ! grep -q 'max_payload_bytes = 64$' "$CONFIG"; then
  echo "fault injection failed: payload cap not rewritten" >&2
  exit 1
fi
if ! grep -Fq 'if content_type != "application/json":' "$APP"; then
  echo "fault injection failed: media-type guard unchanged" >&2
  exit 1
fi

chown operator:operator "$APP" "$CONFIG"
chmod 644 "$CONFIG"

: >/var/log/app/worker.log
: >/var/log/app/startup.log
chown operator:operator /var/log/app/worker.log /var/log/app/startup.log
