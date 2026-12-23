#!/usr/bin/env bash
# Deterministic fault injector for nginx_10_split_routing_auth_header_plus_backend_bug.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf
APP=/srv/app/inventory_api.py

python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")

# f2: stop forwarding client request headers for every proxied location.
anchor = "    server_name _;\n"
if anchor not in text:
    raise SystemExit("fault injection failed: server block not found")
text = text.replace(anchor, anchor + "\n    proxy_pass_request_headers off;\n", 1)

# f1: serve the console from disk instead of proxying it.
marker = "    location /admin/ {\n"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("fault injection failed: admin location not found")
upstream = "        proxy_pass http://127.0.0.1:9000;\n"
if upstream not in tail:
    raise SystemExit("fault injection failed: admin upstream not found")
tail = tail.replace(upstream, "        root /srv/app;\n", 1)
text = head + separator + tail

path.write_text(text, encoding="utf-8")
PY

if ! grep -q '^    proxy_pass_request_headers off;$' "$CONF"; then
  echo "fault injection failed: header forwarding not disabled" >&2
  exit 1
fi
if ! grep -q '^        root /srv/app;$' "$CONF"; then
  echo "fault injection failed: admin location still proxies" >&2
  exit 1
fi

# f3: the application validates the token against a name nothing exports.
python3 - "$APP" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
needle = 'expected = os.environ.get("API_ADMIN_TOKEN")'
if needle not in text:
    raise SystemExit("fault injection failed: token lookup not found")
path.write_text(text.replace(needle, 'expected = os.environ.get("ADMIN_API_TOKEN")', 1), encoding="utf-8")
PY

if ! grep -q 'os.environ.get("ADMIN_API_TOKEN")' "$APP"; then
  echo "fault injection failed: token lookup not rewritten" >&2
  exit 1
fi

# Start from clean, empty diagnostics so nothing stale is mistaken for evidence.
: >/var/log/nginx/error.log
: >/var/log/nginx/access.log
: >/var/log/app/startup.log
: >/var/log/app/api.log
chown operator:operator "$CONF" "$APP" /etc/app/app.env \
  /var/log/nginx/error.log /var/log/nginx/access.log \
  /var/log/app/startup.log /var/log/app/api.log
chmod 644 "$CONF" /etc/app/app.env
