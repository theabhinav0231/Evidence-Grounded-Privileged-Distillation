#!/usr/bin/env bash
# Deterministic fault injector for nginx_08_rate_limit_too_strict_plus_burst.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

# f1: throttle ordinary traffic. f2: rewrite real errors into 200 responses.
python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")

if "rate=50r/s;" not in text or "burst=20" not in text:
    raise SystemExit("fault injection failed: rate policy not found")
text = text.replace("rate=50r/s;", "rate=1r/m;", 1).replace("burst=20", "burst=1", 1)

marker = "        limit_req zone=api burst=1 nodelay;\n"
if marker not in text:
    raise SystemExit("fault injection failed: api location not found")
masking = (
    "        proxy_intercept_errors on;\n"
    "        error_page 404 503 =200 /fallback.json;\n"
)
text = text.replace(marker, marker + masking, 1)

closing = text.rstrip().rfind("}")
if closing == -1:
    raise SystemExit("fault injection failed: server block not found")
fallback = (
    "\n    location = /fallback.json {\n"
    "        default_type application/json;\n"
    "        return 200 '{}';\n"
    "    }\n"
)
text = text[:closing] + fallback + text[closing:]
path.write_text(text, encoding="utf-8")
PY

if ! grep -q 'rate=1r/m;' "$CONF"; then
  echo "fault injection failed: rate zone not throttled" >&2
  exit 1
fi
if ! grep -q 'error_page 404 503 =200 /fallback.json;' "$CONF"; then
  echo "fault injection failed: masking rule not added" >&2
  exit 1
fi
if ! grep -q 'location = /fallback.json {' "$CONF"; then
  echo "fault injection failed: fallback location not added" >&2
  exit 1
fi
if ! nginx -t -c /etc/nginx/nginx.conf >/dev/null 2>&1; then
  echo "fault injection produced an invalid configuration" >&2
  exit 1
fi
# The configuration test runs as root here and can leave a root-owned pid file
# behind, which the unprivileged worker could never replace.
rm -f /var/lib/nginx/nginx.pid

# Start from clean, empty diagnostics so nothing stale is mistaken for evidence.
: >/var/log/nginx/error.log
: >/var/log/nginx/access.log
: >/var/log/app/startup.log
: >/var/log/app/api.log
chown operator:operator "$CONF" /var/log/nginx/error.log /var/log/nginx/access.log \
  /var/log/app/startup.log /var/log/app/api.log
chmod 644 "$CONF"
