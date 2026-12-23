#!/usr/bin/env bash
# Gold fix: allow ordinary traffic again and stop rewriting errors into 200s.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")

masking = (
    "        proxy_intercept_errors on;\n"
    "        error_page 404 503 =200 /fallback.json;\n"
)
if masking in text:
    text = text.replace(masking, "", 1)

fallback = (
    "\n    location = /fallback.json {\n"
    "        default_type application/json;\n"
    "        return 200 '{}';\n"
    "    }\n"
)
if fallback in text:
    text = text.replace(fallback, "", 1)

text = text.replace("rate=1r/m;", "rate=50r/s;", 1).replace("burst=1", "burst=20", 1)
path.write_text(text, encoding="utf-8")
PY

if grep -q 'error_page' "$CONF"; then
  echo "failed to remove the masking rule" >&2
  exit 1
fi
if grep -q 'fallback.json' "$CONF"; then
  echo "failed to remove the fallback location" >&2
  exit 1
fi
if grep -q 'rate=1r/m;' "$CONF"; then
  echo "failed to restore a realistic rate zone" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
