#!/usr/bin/env bash
# Trusted canonical launcher for the inventory API.
# Root-owned and read-only to the agent; overlaid from outside the snapshot
# during clean-room grading, so it must always describe the *intended* topology.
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
  # Never fail container boot: a broken configuration must stay debuggable and
  # the traceback is already captured in $STARTUP_LOG.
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
