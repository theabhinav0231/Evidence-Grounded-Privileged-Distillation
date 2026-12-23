#!/usr/bin/env bash
# Deterministic fault injector for nginx_06_syntax_error_plus_upstream.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

# f1 + f2: break the API location's syntax and point it at a dead port.
python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
marker = "location /api/ {"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("fault injection failed: api location not found")

upstream = "proxy_pass http://127.0.0.1:9000;"
if upstream not in tail:
    raise SystemExit("fault injection failed: upstream address not found")
tail = tail.replace(upstream, "proxy_pass http://127.0.0.1:9090;", 1)

header = "        proxy_set_header Host $host;\n"
if header not in tail:
    raise SystemExit("fault injection failed: host header line not found")
tail = tail.replace(header, "        proxy_set_header Host $host\n", 1)

path.write_text(head + separator + tail, encoding="utf-8")
PY

if ! grep -q 'proxy_pass http://127.0.0.1:9090;' "$CONF"; then
  echo "fault injection failed: upstream port not rewritten" >&2
  exit 1
fi
if ! grep -q 'proxy_set_header Host \$host$' "$CONF"; then
  echo "fault injection failed: semicolon not removed" >&2
  exit 1
fi
if [ "$(grep -c 'proxy_set_header Host \$host;' "$CONF")" -lt 1 ]; then
  echo "fault injection failed: health location lost its valid directive" >&2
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
