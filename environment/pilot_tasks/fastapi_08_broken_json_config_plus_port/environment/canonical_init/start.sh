#!/usr/bin/env bash
# Trusted canonical launcher: the listen port comes from the JSON settings.
set -uo pipefail

APP_DIR=/srv/app
SETTINGS=/etc/app/settings.json
PIDFILE=/var/lib/app/uvicorn.pid
STARTUP_LOG=/var/log/app/startup.log
WORKER_LOG=/var/log/app/worker.log

mkdir -p /var/log/app /var/lib/app
touch "$STARTUP_LOG" "$WORKER_LOG" 2>/dev/null || true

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
  # Per-boot diagnostics: the previous boot's diagnostics must not outlive a restart.
  : >"$STARTUP_LOG"
  : >"$WORKER_LOG"
  chown operator:operator "$WORKER_LOG" 2>/dev/null || true
  local port
  port=$(python3 -c 'import json; print(json.load(open("/etc/app/settings.json"))["server"]["port"])' 2>>"$STARTUP_LOG") || port=""
  if [ -z "$port" ]; then
    # The traceback above is the diagnostic; stay alive so the agent can debug.
    log "settings document could not be read; refusing to start the service"
    return 0
  fi

  cd "$APP_DIR" 2>/dev/null || {
    log "cannot enter $APP_DIR"
    return 0
  }
  nohup python3 -m uvicorn main:app --host 127.0.0.1 --port "$port" --workers 1 \
    >>"$STARTUP_LOG" 2>&1 &
  echo "$!" >"$PIDFILE"

  local health="http://127.0.0.1:${port}/health"
  local code=""
  for _ in $(seq 1 25); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "$health" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      log "service ready; bound port $port; health probe $health -> $code"
      return 0
    fi
    sleep 0.2
  done
  log "service not ready after 5s; bound port $port; health probe $health -> ${code:-000}"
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
