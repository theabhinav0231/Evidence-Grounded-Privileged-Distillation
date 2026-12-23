#!/usr/bin/env bash
# Trusted canonical launcher for the inventory API (non-root, operator account).
set -uo pipefail

APP_DIR=/srv/app
PIDFILE=/var/lib/app/uvicorn.pid
STARTUP_LOG=/var/log/app/startup.log
HEALTH_URL=http://127.0.0.1:8000/health

mkdir -p /var/log/app /var/lib/app
touch "$STARTUP_LOG" 2>/dev/null || true

log() {
  printf '%s start.sh: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$STARTUP_LOG"
}

stop_srv() {
  if [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" >/dev/null 2>&1 || true
    rm -f "$PIDFILE"
  fi
  pkill -f "uvicorn main:app" >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do
    pgrep -f "uvicorn main:app" >/dev/null 2>&1 || break
    sleep 0.1
  done
  pkill -9 -f "uvicorn main:app" >/dev/null 2>&1 || true
  log "service stopped"
}

start_srv() {
  # Boot diagnostics describe this boot only; the previous file is kept as .1 so
  # a stale traceback never outlives a successful repair.
  if [ -f "$STARTUP_LOG" ]; then
    mv -f "$STARTUP_LOG" "$STARTUP_LOG.1"
  fi
  : >"$STARTUP_LOG"

  cd "$APP_DIR" 2>/dev/null || {
    log "cannot enter $APP_DIR"
    return 0
  }
  nohup python3 -m uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1 \
    >>"$STARTUP_LOG" 2>&1 &
  echo "$!" >"$PIDFILE"

  local code=""
  for _ in $(seq 1 25); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "$HEALTH_URL" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      log "service ready; health probe $HEALTH_URL -> $code"
      return 0
    fi
    sleep 0.2
  done
  # A boot-time crash must stay debuggable; the traceback is in $STARTUP_LOG.
  log "service not ready after 5s; health probe $HEALTH_URL -> ${code:-000}"
  return 0
}

case "${1:-start}" in
  start) start_srv ;;
  stop) stop_srv ;;
  restart)
    stop_srv
    start_srv
    ;;
  *)
    echo "usage: $0 {start|stop|restart}" >&2
    exit 2
    ;;
esac
