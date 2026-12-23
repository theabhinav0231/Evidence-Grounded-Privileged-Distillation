#!/usr/bin/env bash
# Gold fix: restore the missing semicolon and point the proxy at the live API.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
marker = "location /api/ {"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("failed to locate the api location")

broken_header = "        proxy_set_header Host $host\n"
if broken_header not in tail:
    raise SystemExit("the host header directive does not need a semicolon")
tail = tail.replace(broken_header, "        proxy_set_header Host $host;\n", 1)

wrong_port = "proxy_pass http://127.0.0.1:9090;"
if wrong_port not in tail:
    raise SystemExit("the api location does not forward to the dead port")
tail = tail.replace(wrong_port, "proxy_pass http://127.0.0.1:9000;", 1)

path.write_text(head + separator + tail, encoding="utf-8")
PY

if ! grep -q 'proxy_pass http://127.0.0.1:9000;' "$CONF"; then
  echo "failed to restore the upstream address" >&2
  exit 1
fi
if grep -q 'proxy_pass http://127.0.0.1:9090;' "$CONF"; then
  echo "failed to remove the dead upstream address" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
