#!/usr/bin/env bash
# Deterministic fault injector for nginx_04_client_max_body_size.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

# f1: cap every request body far below the size of a normal import batch.
sed -i 's/^    client_max_body_size 5m;$/    client_max_body_size 1k;/' "$CONF"

if ! grep -q '^    client_max_body_size 1k;$' "$CONF"; then
  echo "fault injection failed: request body ceiling not reduced" >&2
  exit 1
fi
if ! grep -q '^    listen 127.0.0.1:8080;$' "$CONF"; then
  echo "fault injection failed: listen directive damaged" >&2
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
