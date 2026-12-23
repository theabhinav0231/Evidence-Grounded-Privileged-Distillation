#!/usr/bin/env bash
# Deterministic fault injector for nginx_03_proxy_read_timeout.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf

# f1: give the report route one second to read a response that needs about 2.2s.
sed -i 's/^        proxy_read_timeout 10s;$/        proxy_read_timeout 1s;/' "$CONF"

if ! grep -q '^        proxy_read_timeout 1s;$' "$CONF"; then
  echo "fault injection failed: report read budget not reduced" >&2
  exit 1
fi
if ! grep -q 'location = /api/report {' "$CONF"; then
  echo "fault injection failed: report location missing" >&2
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
