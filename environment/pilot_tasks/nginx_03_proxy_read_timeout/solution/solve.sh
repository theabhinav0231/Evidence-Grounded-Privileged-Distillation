#!/usr/bin/env bash
# Gold fix: give the report route enough time to read the upstream response.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

sed -i 's/^        proxy_read_timeout 1s;$/        proxy_read_timeout 10s;/' "$CONF"

if ! grep -q '^        proxy_read_timeout 10s;$' "$CONF"; then
  echo "failed to restore the report read budget" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
