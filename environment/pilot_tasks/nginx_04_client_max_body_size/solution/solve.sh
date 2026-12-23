#!/usr/bin/env bash
# Gold fix: allow realistic request bodies through the gateway.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

sed -i 's/^    client_max_body_size 1k;$/    client_max_body_size 5m;/' "$CONF"

if ! grep -q '^    client_max_body_size 5m;$' "$CONF"; then
  echo "failed to restore the request body ceiling" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
