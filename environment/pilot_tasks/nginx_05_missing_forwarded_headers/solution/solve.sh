#!/usr/bin/env bash
# Gold fix: forward the client context the application validates.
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

anchor = "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
if anchor not in tail:
    raise SystemExit("the api location does not forward the client address chain")

wanted = [
    "        proxy_set_header X-Real-IP $remote_addr;\n",
    "        proxy_set_header X-Forwarded-Proto $scheme;\n",
]
if "X-Real-IP" in tail.split("}", 1)[0] and "X-Forwarded-Proto" in tail.split("}", 1)[0]:
    raise SystemExit("the client context headers are already present")

tail = tail.replace(anchor, anchor + "".join(wanted), 1)
path.write_text(head + separator + tail, encoding="utf-8")
PY

if ! grep -q 'proxy_set_header X-Forwarded-Proto \$scheme;' "$CONF"; then
  echo "failed to add the scheme header" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
