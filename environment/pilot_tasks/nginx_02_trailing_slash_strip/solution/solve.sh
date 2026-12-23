#!/usr/bin/env bash
# Gold fix: forward the API location without stripping its prefix.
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
needle = "proxy_pass http://127.0.0.1:9000/;"
if needle not in tail:
    raise SystemExit("the api location does not forward with a trailing slash")
tail = tail.replace(needle, "proxy_pass http://127.0.0.1:9000;", 1)
path.write_text(head + separator + tail, encoding="utf-8")
PY

if grep -q 'proxy_pass http://127.0.0.1:9000/;' "$CONF"; then
  echo "failed to remove the trailing slash" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
