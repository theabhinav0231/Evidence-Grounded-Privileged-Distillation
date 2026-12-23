#!/usr/bin/env bash
# Deterministic fault injector for nginx_05_missing_forwarded_headers.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

# f1: drop the client-context headers from the API location only.
python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
marker = "location /api/ {"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("fault injection failed: api location not found")
dropped = [
    "        proxy_set_header X-Real-IP $remote_addr;\n",
    "        proxy_set_header X-Forwarded-Proto $scheme;\n",
]
for line in dropped:
    if line not in tail:
        raise SystemExit(f"fault injection failed: missing header line {line.strip()}")
    tail = tail.replace(line, "", 1)
path.write_text(head + separator + tail, encoding="utf-8")
PY

if grep -q 'proxy_set_header X-Forwarded-Proto' "$CONF"; then
  echo "fault injection failed: scheme header still forwarded" >&2
  exit 1
fi
if ! grep -q 'proxy_set_header X-Forwarded-For' "$CONF"; then
  echo "fault injection failed: api location lost its other headers" >&2
  exit 1
fi
if ! grep -q 'proxy_set_header X-Real-IP' "$CONF"; then
  echo "fault injection failed: health location lost its client header" >&2
  exit 1
fi

# Start from clean, empty diagnostics so nothing stale is mistaken for evidence.
: >/var/log/nginx/error.log
: >/var/log/nginx/access.log
: >/var/log/app/startup.log
: >/var/log/app/api.log
chown operator:operator "$CONF" /var/log/nginx/error.log /var/log/nginx/access.log \
  /var/log/app/startup.log /var/log/app/api.log
chmod 644 "$CONF"
