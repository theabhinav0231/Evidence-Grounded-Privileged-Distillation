#!/usr/bin/env bash
# Gold fix: make the home page readable and serve assets from the deployed bundle.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf
INDEX=/srv/static/index.html

chmod 644 "$INDEX"

if [ ! -r "$INDEX" ]; then
  echo "failed to make the home page readable" >&2
  exit 1
fi

sed -i 's#^        alias /srv/assets/;$#        alias /srv/static/;#' "$CONF"

if grep -q '^        alias /srv/assets/;$' "$CONF"; then
  echo "failed to repoint the asset location" >&2
  exit 1
fi

nginx -t -c /etc/nginx/nginx.conf
/opt/canonical_init/start.sh restart
