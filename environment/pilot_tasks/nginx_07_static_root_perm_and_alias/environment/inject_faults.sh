#!/usr/bin/env bash
# Deterministic fault injector for nginx_07_static_root_perm_and_alias.
# Runs during docker build and is deleted in the same RUN layer.
set -euo pipefail

CONF=/etc/nginx/conf.d/app.conf
INDEX=/srv/static/index.html

# f1: leave the home page document unreadable for the worker account.
chmod 000 "$INDEX"
if [ "$(stat -c %a "$INDEX")" != "0" ]; then
  echo "fault injection failed: index document keeps a readable mode" >&2
  exit 1
fi

# f2: point the asset location at the staging directory instead of the bundle.
sed -i 's#^        alias /srv/static/;$#        alias /srv/assets/;#' "$CONF"

if ! grep -q '^        alias /srv/assets/;$' "$CONF"; then
  echo "fault injection failed: asset location not rewritten" >&2
  exit 1
fi
if ! grep -q '^    root /srv/static;$' "$CONF"; then
  echo "fault injection failed: site root damaged" >&2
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
