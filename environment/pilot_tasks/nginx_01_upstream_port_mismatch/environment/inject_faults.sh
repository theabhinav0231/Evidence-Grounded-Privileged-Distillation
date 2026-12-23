#!/usr/bin/env bash
# Deterministic fault injector for nginx_01_upstream_port_mismatch.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

# f1: point the reverse proxy at a port nothing is listening on.
sed -i 's#proxy_pass http://127.0.0.1:9000;#proxy_pass http://127.0.0.1:9001;#' "$CONF"
if ! grep -q 'proxy_pass http://127.0.0.1:9001;' "$CONF"; then
  echo "fault injection failed: upstream target not rewritten" >&2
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
