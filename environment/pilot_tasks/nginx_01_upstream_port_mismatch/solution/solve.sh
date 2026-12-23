#!/usr/bin/env bash
# Gold fix: point the reverse proxy back at the port the inventory API binds.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

sed -i 's#proxy_pass http://127.0.0.1:9001;#proxy_pass http://127.0.0.1:9000;#' "$CONF"

if ! grep -q 'proxy_pass http://127.0.0.1:9000;' "$CONF"; then
  echo "failed to restore the upstream target" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
