#!/usr/bin/env bash
# Gold fix: match the upstream name and let the live feed speak HTTP/1.1.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")

if "upstream inventory-api {" in text:
    text = text.replace("upstream inventory-api {", "upstream inventory_api {", 1)

marker = "    location /api/stream {\n"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("failed to locate the live feed location")
old = "        proxy_http_version 1.0;\n"
new = "        proxy_http_version 1.1;\n"
if old in tail:
    tail = tail.replace(old, new, 1)

path.write_text(head + separator + tail, encoding="utf-8")
PY

if grep -q 'upstream inventory-api {' "$CONF"; then
  echo "failed to align the upstream group name" >&2
  exit 1
fi
if grep -q '^        proxy_http_version 1.0;$' "$CONF"; then
  echo "failed to restore HTTP/1.1 on the live feed" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
