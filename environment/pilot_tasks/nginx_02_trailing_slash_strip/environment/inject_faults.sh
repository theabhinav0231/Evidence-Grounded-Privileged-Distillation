#!/usr/bin/env bash
# Deterministic fault injector for nginx_02_trailing_slash_strip.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

# f1: keep the API location's matched prefix out of the forwarded URI.
python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
marker = "location /api/ {"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("fault injection failed: api location not found")
needle = "proxy_pass http://127.0.0.1:9000;"
if needle not in tail:
    raise SystemExit("fault injection failed: upstream address not found")
tail = tail.replace(needle, "proxy_pass http://127.0.0.1:9000/;", 1)
path.write_text(head + separator + tail, encoding="utf-8")
PY

if ! grep -q 'proxy_pass http://127.0.0.1:9000/;' "$CONF"; then
  echo "fault injection failed: trailing slash not applied" >&2
  exit 1
fi
if ! grep -q 'proxy_pass http://127.0.0.1:9000/health;' "$CONF"; then
  echo "fault injection failed: health location was modified" >&2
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
