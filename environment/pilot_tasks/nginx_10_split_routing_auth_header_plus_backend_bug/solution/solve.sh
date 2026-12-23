#!/usr/bin/env bash
# Gold fix: proxy the console again, forward its token, and read the token from
# the variable the deployment actually exports.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf
APP=/srv/app/inventory_api.py

python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")

header_line = "    proxy_pass_request_headers off;\n"
if header_line in text:
    text = text.replace(header_line, "", 1)

marker = "    location /admin/ {\n"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("failed to locate the admin location")
fs_root = "        root /srv/app;\n"
tail = tail.replace(fs_root, "        proxy_pass http://127.0.0.1:9000;\n", 1)
if "proxy_pass http://127.0.0.1:9000;\n" not in tail:
    raise SystemExit("the admin location does not proxy to the application")

path.write_text(head + separator + tail, encoding="utf-8")
PY

if grep -q 'proxy_pass_request_headers off;' "$CONF"; then
  echo "failed to re-enable request header forwarding" >&2
  exit 1
fi
if grep -q '^        root /srv/app;$' "$CONF"; then
  echo "failed to restore the admin proxy target" >&2
  exit 1
fi

python3 - "$APP" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
needle = 'expected = os.environ.get("ADMIN_API_TOKEN")'
if needle in text:
    text = text.replace(needle, 'expected = os.environ.get("API_ADMIN_TOKEN")', 1)
elif 'os.environ.get("API_ADMIN_TOKEN")' not in text:
    raise SystemExit("failed to locate the admin token lookup")
path.write_text(text, encoding="utf-8")
PY

if grep -q 'os.environ.get("ADMIN_API_TOKEN")' "$APP"; then
  echo "failed to align the token variable name" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
