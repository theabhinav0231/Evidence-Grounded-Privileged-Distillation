#!/usr/bin/env bash
# Trusted canonical launcher: inventory API on 127.0.0.1:9000 and the nginx
# reverse proxy on 127.0.0.1:8080. Root-owned, read-only to the agent, and
# overlaid from outside the snapshot during clean-room grading.
set -uo pipefail

APP_DIR=/srv/app
NGINX_CONF=/etc/nginx/nginx.conf
API_PID=/var/lib/app/api.pid
NGINX_PID=/var/lib/nginx/nginx.pid
STARTUP_LOG=/var/log/app/startup.log
API_LOG=/var/log/app/api.log
NGINX_ERROR_LOG=/var/log/nginx/error.log
NGINX_ACCESS_LOG=/var/log/nginx/access.log
API_URL=http://127.0.0.1:9000/health
HEALTH_URL=http://127.0.0.1:8080/health

mkdir -p /var/log/app /var/lib/app /var/log/nginx
mkdir -p /var/lib/nginx/client_body /var/lib/nginx/proxy /var/lib/nginx/fastcgi \
  /var/lib/nginx/uwsgi /var/lib/nginx/scgi
touch "$STARTUP_LOG" "$API_LOG" "$NGINX_ERROR_LOG" "$NGINX_ACCESS_LOG" 2>/dev/null || true

log() {
  printf '%s start.sh: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$STARTUP_LOG"
}

reset_logs() {
  # Per-boot diagnostics: a fault that has been resolved must not linger in the
  # previous boot's logs and be mistaken for the current state.
  : >"$STARTUP_LOG"
  : >"$API_LOG"
  : >"$NGINX_ERROR_LOG"
  : >"$NGINX_ACCESS_LOG"
}

stop_srv() {
  if [ -f "$NGINX_PID" ]; then
    kill "$(cat "$NGINX_PID")" >/dev/null 2>&1 || true
  fi
  pkill -f "nginx: master process" >/dev/null 2>&1 || true
  rm -f "$NGINX_PID"

  if [ -f "$API_PID" ]; then
    kill "$(cat "$API_PID")" >/dev/null 2>&1 || true
    rm -f "$API_PID"
  fi
  pkill -f "inventory_api.py" >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do
    pgrep -f "inventory_api.py" >/dev/null 2>&1 || break
    sleep 0.1
  done

  sleep 0.2
  log "stack stopped"
}

start_api() {
  # The service reads its admin token from the deployment environment file.
  if [ -f /etc/app/app.env ]; then
    set -a
    # shellcheck disable=SC1091
    . /etc/app/app.env
    set +a
  fi
  nohup python3 "$APP_DIR/inventory_api.py" --host 127.0.0.1 --port 9000 \
    >>"$API_LOG" 2>&1 &
  echo "$!" >"$API_PID"

  local code=""
  for _ in $(seq 1 25); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "$API_URL" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      log "upstream ready; health probe $API_URL -> $code"
      return 0
    fi
    sleep 0.2
  done
  log "upstream not ready after 5s; health probe $API_URL -> ${code:-000}"
  return 0
}

start_gateway() {
  if ! nginx -t -c "$NGINX_CONF" >>"$STARTUP_LOG" 2>&1; then
    log "nginx configuration test failed; see the [emerg] lines above"
    return 0
  fi

  nginx -c "$NGINX_CONF" >>"$STARTUP_LOG" 2>&1

  local code=""
  for _ in $(seq 1 25); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "$HEALTH_URL" 2>/dev/null || true)
    if [ -n "$code" ] && [ "$code" != "000" ]; then
      log "gateway ready; health probe $HEALTH_URL -> $code"
      return 0
    fi
    sleep 0.2
  done
  # Never fail container boot: a bad probe here is diagnostic evidence.
  log "gateway not ready after 5s; health probe $HEALTH_URL -> ${code:-000}"
  return 0
}

case "${1:-start}" in
  start)
    reset_logs
    start_api
    start_gateway
    ;;
  stop)
    stop_srv
    ;;
  restart)
    stop_srv
    reset_logs
    start_api
    start_gateway
    ;;
  *)
    echo "usage: $0 {start|stop|restart}" >&2
    exit 2
    ;;
esac
