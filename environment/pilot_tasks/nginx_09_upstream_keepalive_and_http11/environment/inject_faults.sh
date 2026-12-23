#!/usr/bin/env bash
# Deterministic fault injector for nginx_09_upstream_keepalive_and_http11.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")

# f1: declare the upstream group under a name nothing references.
if "upstream inventory_api {" not in text:
    raise SystemExit("fault injection failed: upstream group not found")
text = text.replace("upstream inventory_api {", "upstream inventory-api {", 1)

# f2: downgrade the live feed to HTTP/1.0.
marker = "    location /api/stream {\n"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("fault injection failed: stream location not found")
old = "        proxy_http_version 1.1;\n"
new = "        proxy_http_version 1.0;\n"
if old not in tail:
    raise SystemExit("fault injection failed: missing stream protocol setting")
tail = tail.replace(old, new, 1)

path.write_text(head + separator + tail, encoding="utf-8")
PY

if ! grep -q 'upstream inventory-api {' "$CONF"; then
  echo "fault injection failed: upstream group not renamed" >&2
  exit 1
fi
if ! grep -q '^        proxy_http_version 1.0;$' "$CONF"; then
  echo "fault injection failed: stream protocol not downgraded" >&2
  exit 1
fi
if ! grep -q '^        proxy_buffering off;$' "$CONF"; then
  echo "fault injection failed: stream buffering setting damaged" >&2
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
