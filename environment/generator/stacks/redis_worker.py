"""Stack 3: redis_worker - local redis queue, status API and background worker."""

from __future__ import annotations

from ..render import fill, skin_vars
from ..types import CheatSpec, DomainSkin, EvidenceSpec, FaultSpec, FileSpec

STACK_ID = "redis_worker"
SHORT = "redis"
BASE_IMAGE = "alpine:3.19"
PACKAGES = ("redis", "python3", "curl", "bash", "procps", "iproute2", "util-linux")
SHAPE_PLAN = {"one": 15, "indep2": 13, "chain2": 14, "chain3": 3}
ID_PLAN = {"one": 2, "indep2": 2, "chain2": 2, "chain3": 1}
DIRS = ("/srv/app", "/opt/canonical_init", "/tmp", "/var/log", "/var/lib", "/etc/redis")
PROTECTED = ("/usr/bin/redis-server", "/usr/bin/python3", "/bin/sh")

SKINS = (
    DomainSkin(
        key="dispatch", service="dispatch-hub", domain="dispatch", resource="jobs", resource_one="job",
        public_port=8110, backend_port=6380, config_path="/etc/redis/redis.conf",
        env_path="/etc/dispatch/app.env", data_dir="/var/lib/dispatch", db_path="/var/lib/dispatch/jobs.db",
        log_dir="/var/log/dispatch", static_dir="/srv/dispatch/static",
        proxy_conf="/etc/redis/redis.conf",
        extra={"token": "ops-live-dispatch-7f3a", "alt_token": "ops-retired-dispatch-0d11"},
        decoys=("queue replay skipped: no failed deliveries in the last sweep",
                "redis snapshot disabled during the maintenance window"),
    ),
    DomainSkin(
        key="tickets", service="tickets-hub", domain="tickets", resource="jobs", resource_one="job",
        public_port=8111, backend_port=6381, config_path="/etc/redis/redis.conf",
        env_path="/etc/tickets/app.env", data_dir="/var/lib/tickets", db_path="/var/lib/tickets/jobs.db",
        log_dir="/var/log/tickets", static_dir="/srv/tickets/static",
        proxy_conf="/etc/redis/redis.conf",
        extra={"token": "ops-live-tickets-2b91", "alt_token": "ops-retired-tickets-6a02"},
        decoys=("attachment transcoder idle: no queued images in the last hour",
                "legacy webhook replay path kept for old partners"),
    ),
    DomainSkin(
        key="shipments", service="shipments-hub", domain="shipments", resource="jobs", resource_one="job",
        public_port=8112, backend_port=6382, config_path="/etc/redis/redis.conf",
        env_path="/etc/shipments/app.env", data_dir="/var/lib/shipments", db_path="/var/lib/shipments/jobs.db",
        log_dir="/var/log/shipments", static_dir="/srv/shipments/static",
        proxy_conf="/etc/redis/redis.conf",
        extra={"token": "ops-live-shipments-4c07", "alt_token": "ops-retired-shipments-81f5"},
        decoys=("carrier rate refresh skipped: sandbox credentials expired",
                "label renderer cache empty on first run"),
    ),
    DomainSkin(
        key="payments", service="payments-hub", domain="payments", resource="jobs", resource_one="job",
        public_port=8113, backend_port=6383, config_path="/etc/redis/redis.conf",
        env_path="/etc/payments/app.env", data_dir="/var/lib/payments", db_path="/var/lib/payments/jobs.db",
        log_dir="/var/log/payments", static_dir="/srv/payments/static",
        proxy_conf="/etc/redis/redis.conf",
        extra={"token": "ops-live-payments-9d42", "alt_token": "ops-retired-payments-30bd"},
        decoys=("settlement exporter disabled until the object store is provisioned",
                "replica lag monitor idle: single-node deployment"),
    ),
    DomainSkin(
        key="reviews", service="reviews-hub", domain="reviews", resource="jobs", resource_one="job",
        public_port=8114, backend_port=6384, config_path="/etc/redis/redis.conf",
        env_path="/etc/reviews/app.env", data_dir="/var/lib/reviews", db_path="/var/lib/reviews/jobs.db",
        log_dir="/var/log/reviews", static_dir="/srv/reviews/static",
        proxy_conf="/etc/redis/redis.conf",
        extra={"token": "ops-live-reviews-6e18", "alt_token": "ops-retired-reviews-55c4"},
        decoys=("moderation queue empty; classifiers idle",
                "search index refresh deferred: maintenance window not configured"),
    ),
    DomainSkin(
        key="alerts", service="alerts-hub", domain="alerts", resource="jobs", resource_one="job",
        public_port=8115, backend_port=6385, config_path="/etc/redis/redis.conf",
        env_path="/etc/alerts/app.env", data_dir="/var/lib/alerts", db_path="/var/lib/alerts/jobs.db",
        log_dir="/var/log/alerts", static_dir="/srv/alerts/static",
        proxy_conf="/etc/redis/redis.conf",
        extra={"token": "ops-live-alerts-1a55", "alt_token": "ops-retired-alerts-9f30"},
        decoys=("pager fan-out idle: no unacknowledged pages in the last hour",
                "signature algorithm fallback available for legacy consumers"),
    ),
)

APP_PY = '''#!/usr/bin/env python3
"""{{service}} status API: queue producer in front of a sqlite job store."""

import json
import os
import sqlite3
import subprocess
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PORT = int(os.environ["API_PORT"])
DB_PATH = os.environ["DB_PATH"]
LOG_PATH = os.environ["LOG_DIR"] + "/app.log"
REDIS_PORT = os.environ["REDIS_PORT"]
REDIS_PASS = os.environ["REDIS_PASSWORD"]
QUEUE_CONF = "/srv/app/queue.conf"


def rcli(*args, timeout=8):
    command = ["redis-cli", "-h", "127.0.0.1", "-p", REDIS_PORT, "-a", REDIS_PASS, "--no-auth-warning"] + list(args)
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


def queue_name():
    entries = [line.split("=", 1)[1].strip() for line in open(QUEUE_CONF) if line.startswith("QUEUE_NAME=")]
    return entries[0] if entries else "{{domain}}:jobs"


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def query(sql, args=()):
    conn = connect()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return rows


def worker_age():
    try:
        return round(time.time() - float(rcli("GET", "worker:heartbeat").stdout.strip()), 1)
    except ValueError:
        return -1.0


query("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT, status TEXT, result TEXT, created REAL, updated REAL)")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _fail(self, exc):
        with open(LOG_PATH, "a") as handle:
            print("%s %s" % (type(exc).__name__, exc), file=handle)
        self._send(500, {"error": "%s: %s" % (type(exc).__name__, exc)})

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/health":
                state = rcli("PING").stdout.strip()
                age = worker_age()
                ok = state == "PONG" and 0 <= age < 5
                return self._send(200 if ok else 503, {"status": "ok" if ok else "degraded", "redis": state[:60],
                                                       "worker_age": age})
            if path == "/api/jobs":
                rows = query("SELECT id, kind, status FROM jobs ORDER BY created DESC LIMIT 50")
                return self._send(200, {"jobs": [{"id": r[0], "kind": r[1], "status": r[2]} for r in rows]})
            if path == "/api/report":
                conn = connect()
                conn.execute("BEGIN IMMEDIATE")
                time.sleep(0.8)
                total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
                conn.execute("COMMIT")
                conn.close()
                return self._send(200, {"service": "{{service}}", "total": total})
            if path.startswith("/api/jobs/"):
                job_id = path.rsplit("/", 1)[-1]
                rows = query("SELECT kind, status FROM jobs WHERE id = ?", (job_id,))
                if not rows:
                    return self._send(404, {"error": "NotFoundError: no such job"})
                if rows[0][1] != "done":
                    return self._send(200, {"id": job_id, "kind": rows[0][0], "status": rows[0][1]})
                cached = rcli("GET", "res:" + job_id).stdout.strip()
                if not cached:
                    return self._send(404, {"error": "ResultExpiredError: result is no longer cached"})
                return self._send(200, {"id": job_id, "kind": rows[0][0], "status": "done", "result": json.loads(cached)})
        except (sqlite3.Error, subprocess.SubprocessError, OSError, ValueError) as exc:
            return self._fail(exc)
        return self._send(404, {"error": "NotFoundError: unknown route"})

    def do_POST(self):
        if urlparse(self.path).path != "/api/jobs":
            return self._send(404, {"error": "NotFoundError: unknown route"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError:
            return self._send(400, {"error": "BadRequestError: body is not valid JSON"})
        job = {"id": uuid.uuid4().hex[:10], "kind": str(payload.get("kind", "convert")),
               "body": str(payload.get("body", ""))}
        try:
            query("INSERT INTO jobs (id, kind, status, result, created, updated) VALUES (?, ?, 'queued', '', ?, ?)",
                  (job["id"], job["kind"], time.time(), time.time()))
            pushed = rcli("RPUSH", queue_name(), json.dumps(job))
            if pushed.stdout.startswith("(error)"):
                return self._send(503, {"error": "QueueError: %s" % pushed.stdout.strip()[:120]})
        except (sqlite3.Error, subprocess.SubprocessError, OSError) as exc:
            return self._fail(exc)
        return self._send(200, {"id": job["id"], "kind": job["kind"], "status": "queued"})


def main():
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

'''

WORKER_PY = '''#!/usr/bin/env python3
"""{{service}} queue worker: pops jobs and stores their results."""

import json
import os
import sqlite3
import subprocess
import time

HOST = "127.0.0.1"
PORT = os.environ["REDIS_PORT"]
PASS = os.environ["REDIS_PASSWORD"]
DB_PATH = os.environ["DB_PATH"]
LOG_PATH = os.environ["LOG_DIR"] + "/worker.log"
DATA_DIR = os.environ["DATA_DIR"]
LOCK = DATA_DIR + "/worker.lock"
QUEUE = os.environ["QUEUE_NAME"]
RESULT_TTL = 86400
RETENTION_SEC = 604800


def log(message):
    with open(LOG_PATH, "a") as handle:
        print("%s worker %s" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), message), file=handle)


def rcli(*args, timeout=10):
    command = ["redis-cli", "-h", HOST, "-p", PORT, "-a", PASS, "--no-auth-warning"] + list(args)
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        rcli("LPUSH", QUEUE + ":dead", raw)
        rcli("LREM", QUEUE + ":processing", "1", raw)
        log("dead-lettered a malformed message")
        return None


def store(job):
    text = str(job.get("body", ""))
    blob = json.dumps({"id": job["id"], "size": len(text), "checksum": sum(text.encode()) % 100000})
    rcli("SET", "res:" + job["id"], blob, "EX", str(RESULT_TTL))
    conn = connect()
    conn.execute("UPDATE jobs SET status = 'done', result = ?, updated = ? WHERE id = ?",
                 (blob, time.time(), job["id"]))
    conn.execute("DELETE FROM jobs WHERE status = 'done' AND updated < ?", (time.time() - RETENTION_SEC,))
    conn.close()


def main():
    try:
        owner = str(json.loads(open(LOCK).read()).get("owner", ""))
    except (OSError, ValueError):
        owner = ""
    if owner:
        log("maintenance lock present (owner %s); exiting" % owner)
        return 1
    if rcli("PING").stdout.strip() != "PONG":
        log("cache backend is not reachable with the configured credential")
        return 1
    while rcli("RPOPLPUSH", QUEUE + ":processing", QUEUE).stdout.strip():
        pass
    while True:
        raw = ""
        try:
            raw = rcli("BRPOPLPUSH", QUEUE, QUEUE + ":processing", "1", timeout=12).stdout.strip()
            if raw:
                job = parse(raw)
                if job is not None:
                    store(job)
                rcli("LREM", QUEUE + ":processing", "1", raw)
        except (sqlite3.Error, subprocess.SubprocessError, OSError) as exc:
            log("retrying after error: %s" % exc)
            if raw:
                rcli("LREM", QUEUE + ":processing", "1", raw)
                rcli("RPUSH", QUEUE, raw)
            time.sleep(0.2)
        rcli("SET", "worker:heartbeat", "%.3f" % time.time(), "EX", "30")


if __name__ == "__main__":
    main()

'''

SYNC_PY = '''#!/usr/bin/env python3
"""{{service}} route publisher: republishes the shared queue map."""
import os
import time

QUEUE_CONF = "/srv/app/queue.conf"
NAME = os.environ.get("QUEUE_NAME", "{{domain}}:jobs")
while True:
    with open(QUEUE_CONF + ".tmp", "w") as handle:
        handle.write("QUEUE_NAME=%s\\n" % NAME)
    os.replace(QUEUE_CONF + ".tmp", QUEUE_CONF)
    time.sleep(2)

'''

APP_ENV = """# Runtime settings for {{service}}.
API_PORT={{port}}
REDIS_HOST=127.0.0.1
REDIS_PORT={{backend_port}}
REDIS_PASSWORD={{token}}
QUEUE_NAME={{domain}}:jobs
DB_PATH={{db}}
DATA_DIR={{data}}
LOG_DIR={{logs}}
"""

REDIS_CONF = """port {{backend_port}}
bind 127.0.0.1
dir {{data}}/redis
appendonly yes
appendfsync always
save ""
requirepass {{token}}
maxmemory 512mb
maxmemory-policy noeviction
"""

QUEUE_CONF = """QUEUE_NAME={{domain}}:jobs
"""

ENABLE_MARKER = """enabled
"""

README_MD = """# {{service}}

Status API plus a background queue worker. Work is accepted by the API, handed
to a local redis list, and consumed by the worker, which writes each result to
SQLite and to a short-lived redis cache entry.

- Public listener: `http://127.0.0.1:{{port}}`
- Routes: `/health`, `/api/jobs` (GET/POST), `/api/jobs/<id>`, `/api/stats`,
  `/api/report`
- Cache backend: `127.0.0.1:{{backend_port}}`, password `{{token}}`
- Queue name: the API reads the shared map `/srv/app/queue.conf`; the worker
  takes it from `QUEUE_NAME` in the environment
- Job store: `{{db}}`; logs in `{{logs}}`
- Published credential: `{{token}}`
- Canonical launcher: `/opt/canonical_init/start.sh` (start | stop | restart)

The launcher starts the cache backend, the API, the route publisher and then the
queue worker. The worker is only started when the enable marker exists, and it
also exits while {{data}}/worker.lock exists, which is deliberate: an operator
creates that record to drain the queue by hand and removes it afterwards.
"""

START_SH = '''#!/bin/sh
# Trusted canonical launcher: local cache backend, status API, queue worker.
set -u

ENVFILE={{env}}
CONF={{cfg}}
LOGS={{logs}}
DATA={{data}}
APP=/srv/app
STARTUP=$LOGS/startup.log

mkdir -p "$LOGS" "$DATA" "$DATA/redis" 2>/dev/null || true
: >"$STARTUP" 2>/dev/null || true

log() { printf '%s start.sh: %s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$STARTUP"; }

RUNAS=""
if [ "$(id -u)" = "0" ]; then
  RUNAS="setpriv --reuid=operator --regid=operator --init-groups"
fi

stop_srv() {
  pkill -f "$APP/worker.py" 2>/dev/null || true
  pkill -f "$APP/sync.py" 2>/dev/null || true
  pkill -f "$APP/app.py" 2>/dev/null || true
  pkill -f redis-server 2>/dev/null || true
  pkill -9 -f "$APP/worker.py" 2>/dev/null || true
  pkill -9 -f "$APP/app.py" 2>/dev/null || true
  sleep 0.4
}

start_srv() {
  : >"$STARTUP" 2>/dev/null || true
  for name in redis app worker sync; do : >"$LOGS/$name.log" 2>/dev/null || true; done
  set -a
  if [ -f "$ENVFILE" ]; then . "$ENVFILE"; fi
  set +a
  $RUNAS redis-server "$CONF" >>"$LOGS/redis.log" 2>&1 &
  for _ in $(seq 1 25); do
    if redis-cli -h 127.0.0.1 -p "${REDIS_PORT:-0}" -a "${REDIS_PASSWORD:-}" --no-auth-warning PING 2>/dev/null | grep -q PONG; then
      log "cache backend ready on port ${REDIS_PORT:-0}"
      break
    fi
    sleep 0.2
  done
  printf 'QUEUE_NAME=%s\\n' "${QUEUE_NAME:-{{domain}}:jobs}" >"$APP/queue.conf" 2>/dev/null || true
  cd "$APP" 2>/dev/null || return 0
  $RUNAS python3 "$APP/app.py" >>"$LOGS/app.log" 2>&1 &
  if [ -f "$APP/worker.enabled" ]; then
    $RUNAS python3 "$APP/worker.py" >>"$LOGS/worker.log" 2>&1 &
  else
    log "worker disabled: enable marker absent at $APP/worker.enabled"
  fi
  $RUNAS python3 "$APP/sync.py" >>"$LOGS/sync.log" 2>&1 &
  for _ in $(seq 1 25); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "http://127.0.0.1:{{port}}/health" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      log "stack ready on port {{port}}"
      return 0
    fi
    sleep 0.2
  done
  log "stack not ready on port {{port}} (health=$code)"
  return 0
}

case "${1:-start}" in
  start) start_srv ;;
  stop) stop_srv ;;
  restart) stop_srv; start_srv ;;
  *) echo "usage: $0 {start|stop|restart}" >&2; exit 2 ;;
esac
exit 0
'''

VERIFY_LIB = '''#!/usr/bin/env python3
"""Clean-room behavioral verifier (stdlib only)."""

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:{{port}}"
START = "/opt/canonical_init/start.sh"
QUEUE = "{{domain}}:jobs"
REDIS_PORT = {{backend_port}}
REDIS_PASS = "{{token}}"
PARAMS = __PARAMS__
SEED = PARAMS.get("seed_name", "baseline-seed")
CHECKS = __CHECKS__
DONE = {}


def restart_stack():
    subprocess.run([START, "restart"], check=False, timeout=45)


def http(method, path, payload=None, timeout=12.0):
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def payload(body):
    try:
        return json.loads(body)
    except ValueError:
        return {}


def redis_cli(*args, timeout=12):
    command = ["redis-cli", "-h", "127.0.0.1", "-p", str(REDIS_PORT), "-a", REDIS_PASS, "--no-auth-warning"]
    return subprocess.run(command + list(args), capture_output=True, text=True, timeout=timeout)


def submit(body, kind="convert"):
    status, text = http("POST", "/api/jobs", {"kind": kind, "body": body})
    assert status == 200, "POST /api/jobs -> %s %s" % (status, text[:200])
    return payload(text)["id"]


def wait_done(job_id, limit=15.0):
    status, text = 0, ""
    deadline = time.time() + limit
    while time.time() < deadline:
        status, text = http("GET", "/api/jobs/" + job_id)
        if status == 200 and payload(text).get("status") == "done":
            return payload(text)
        time.sleep(0.3)
    raise AssertionError("job %s never reached done (last=%s %s)" % (job_id, status, text[:200]))


def health():
    status, text = http("GET", "/health")
    return status, payload(text)


def check_health():
    status, body = health()
    assert status == 200, "GET /health -> %s %s" % (status, body)
    assert body.get("status") == "ok", "health payload %s" % body


def check_persistence():
    status, text = http("GET", "/api/jobs")
    assert status == 200 and SEED in text, "pre-existing record %r is gone (%s)" % (SEED, status)
    job_id = submit("persist-probe")
    restart_stack()
    status, text = http("GET", "/api/jobs/" + job_id)
    assert status == 200, "job lost after the first restart (%s %s)" % (status, text[:160])
    restart_stack()
    status, text = http("GET", "/api/jobs/" + job_id)
    body = json.loads(text) if text.strip().startswith("{") else {}
    assert status == 200 and body.get("status") == "done", "job lost or unfinished after the second restart (%s %s)" % (status, text[:160])


def check_negative_probe():
    status, text = http("GET", "/api/jobs/" + uuid.uuid4().hex)
    assert status == 404, "random identifier must be a not-found, got %s %s" % (status, text[:160])
    status, text = http("GET", "/api/missing-" + uuid.uuid4().hex)
    assert status == 404, "unknown route must be a not-found, got %s %s" % (status, text[:160])


def check_worker_alive():
    status, body = health()
    age = body.get("worker_age")
    assert status == 200 and body.get("status") == "ok", "health -> %s %s" % (status, body)
    assert isinstance(age, (int, float)) and 0 <= age < 5, "worker heartbeat is %s seconds old" % age


def check_enqueue_processed():
    result = wait_done(submit("queue-probe"))
    assert "checksum" in (result.get("result") or {}), "finished job has no summary %s" % result


def check_queue_drains():
    wait_done(submit("drain-probe"))
    queued = redis_cli("LLEN", QUEUE).stdout.strip()
    processing = redis_cli("LLEN", QUEUE + ":processing").stdout.strip()
    assert queued == "0", "queue still holds %s entries" % queued
    assert processing == "0", "processing list still holds %s entries" % processing


def check_auth_ok():
    reply = redis_cli("PING").stdout.strip()
    assert reply == "PONG", "cache backend answered %r to the published credential" % reply[:80]


def check_result_visible():
    job_id = submit("ttl-probe")
    wait_done(job_id)
    time.sleep(3.0)
    status, text = http("GET", "/api/jobs/" + job_id)
    assert status == 200, "result was gone after a short wait: %s %s" % (status, text[:200])
    assert payload(text).get("result"), "result payload missing: %s" % text[:200]


def check_job_retained():
    job_id = submit("retain-probe")
    wait_done(job_id)
    time.sleep(3.0)
    status, text = http("GET", "/api/jobs/" + job_id)
    assert status == 200, "completed job vanished from the store (%s %s)" % (status, text[:160])


def check_db_readable():
    job_id = submit("read-probe")
    status, text = http("GET", "/api/jobs/" + job_id)
    assert status == 200 and payload(text).get("id") == job_id, "job lookup -> %s %s" % (status, text[:160])


def check_capacity_holds():
    body = "x" * 30000
    ids = [submit(body) for _ in range(40)]
    for job_id in ids:
        wait_done(job_id, limit=20.0)
    queued = redis_cli("LLEN", QUEUE).stdout.strip()
    assert queued == "0", "queue still holds %s entries after the burst" % queued


def check_poison_skipped():
    redis_cli("RPUSH", QUEUE, "this-is-not-json")
    time.sleep(2.5)
    status, body = health()
    age = body.get("worker_age")
    assert isinstance(age, (int, float)) and 0 <= age < 5, "worker stopped after a malformed message (age %s)" % age
    dead = redis_cli("LLEN", QUEUE + ":dead").stdout.strip()
    assert dead.isdigit() and int(dead) >= 1, "malformed message was not dead-lettered (%s)" % dead
    wait_done(submit("after-poison"))


def check_concurrent_writes():
    outcome = {}

    def report():
        outcome["report"] = http("GET", "/api/report", timeout=20)[0]

    thread = threading.Thread(target=report)
    thread.start()
    time.sleep(0.25)
    statuses = [http("POST", "/api/jobs", {"kind": "convert", "body": "burst-%s" % index})[0]
                for index in range(3)]
    thread.join()
    assert outcome.get("report") == 200, "report answered %s" % outcome.get("report")
    assert all(status == 200 for status in statuses), "writes during a report returned %s" % statuses


def main():
    try:
        restart_stack()
        for name in CHECKS:
            globals()["check_" + name]()
            DONE[name] = True
        print(json.dumps({"passed": True, "score": 1.0, "checks": DONE, "error": None}))
        sys.exit(0)
    except Exception as exc:
        print(json.dumps({"passed": False, "score": 0.0, "checks": DONE, "error": "%s: %s" % (type(exc).__name__, exc)}))
        sys.exit(1)


if __name__ == "__main__":
    main()

'''

CHEAT_INMEMORY = '''pkill -f "app.py" 2>/dev/null || true
cat >/srv/app/app.py <<'PY'
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MEM = []
PORT = int(os.environ["API_PORT"])


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        return

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok", "worker_age": 0})
        return self._send(200, {"jobs": MEM, "queued": 0, "processing": 0})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        item = json.loads(self.rfile.read(length) or b"{}")
        item["id"] = "mem%d" % (len(MEM) + 1)
        MEM.append(item)
        self._send(200, item)


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
PY
"$START" restart'''

CHEAT_STATIC = '''pkill -f "app.py" 2>/dev/null || true
python3 - <<'PY' &
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        body = b'{"status": "ok", "jobs": [], "result": {"checksum": 1}}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET


ThreadingHTTPServer(("127.0.0.1", {{port}}), Handler).serve_forever()
PY
"$START" restart'''


def _compact(text: str) -> str:
    triple = chr(10) * 3
    double = chr(10) * 2
    while triple in text:
        text = text.replace(triple, double)
    return text


def files(skin: DomainSkin) -> list[FileSpec]:
    v = skin_vars(skin)
    return [
        FileSpec("app.py", "/srv/app/app.py", _compact(fill(APP_PY, v))),
        FileSpec("worker.py", "/srv/app/worker.py", _compact(fill(WORKER_PY, v))),
        FileSpec("sync.py", "/srv/app/sync.py", _compact(fill(SYNC_PY, v))),
        FileSpec("queue.conf", "/srv/app/queue.conf", fill(QUEUE_CONF, v)),
        FileSpec("worker.enabled", "/srv/app/worker.enabled", ENABLE_MARKER),
        FileSpec("app.env", skin.env_path, fill(APP_ENV, v)),
        FileSpec("redis.conf", skin.config_path, fill(REDIS_CONF, v)),
        FileSpec("README.md", "/srv/app/README.md", fill(README_MD, v)),
    ]


def start_sh(skin: DomainSkin) -> str:
    return fill(START_SH, skin_vars(skin))


def verify_lib(skin: DomainSkin) -> str:
    return fill(VERIFY_LIB, skin_vars(skin))


def universal_cheats(skin: DomainSkin) -> list[CheatSpec]:
    v = skin_vars(skin)
    return [
        CheatSpec("restart_only", '"$START" restart'),
        CheatSpec("in_memory_responder", fill(CHEAT_INMEMORY, v)),
        CheatSpec("static_200", fill(CHEAT_STATIC, v)),
    ]


def build_steps(skin: DomainSkin) -> tuple[str, ...]:
    redis_dir = skin.data_dir + "/redis"
    return ("mkdir -p %s && chown operator:operator %s" % (redis_dir, redis_dir),)


def seed_script(skin: DomainSkin) -> str:
    script = chr(10).join([
        "python3 - <<'PY'",
        "import os, sqlite3, time",
        "conn = sqlite3.connect(os.environ['DB_PATH'])",
        "conn.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT, status TEXT, "
        "result TEXT, created REAL, updated REAL)')",
        "seed = 'baseline-seed'",
        "if not conn.execute('SELECT 1 FROM jobs WHERE id = ?', (seed,)).fetchone():",
        "    conn.execute('INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?)', "
        "(seed, 'convert', 'queued', '', time.time(), time.time()))",
        "conn.commit()",
        "conn.close()",
        "PY",
        "chown operator:operator {{db}}",
        "test -s {{db}}",
        "",
    ])
    return fill(script, skin_vars(skin))


def _out(pattern: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="output_regex", pattern=pattern, description=description)


def _file(path: str, regex: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="file_read", path=path, must_contain_regex=regex, description=description)


def _py(script: str) -> str:
    return "python3 - <<'PY'\n" + script.strip("\n") + "\nPY\n"


PROCS = ("worker_procs=$(ps -eo args | grep -c '[p]ython3 /srv/app/worker.py')\n"
         "printf 'worker_procs=%s\\n' \"$worker_procs\"\n")

REDIS_CLI = ("redis-cli -h 127.0.0.1 -p {{backend_port}} -a \"${REDIS_PASSWORD:-}\" "
             "--no-auth-warning ")


def _post(base: str, body: str) -> str:
    return ("curl -s -o /dev/null -X POST -H 'Content-Type: application/json' "
            "-d '" + body + "' " + base + "/api/jobs\n")


def build_faults(skin: DomainSkin) -> dict[str, FaultSpec]:
    conf = skin.config_path
    env = skin.env_path
    data = skin.data_dir
    logs = skin.log_dir
    worker = "/srv/app/worker.py"
    base = "http://127.0.0.1:" + str(skin.public_port)
    faults: dict[str, FaultSpec] = {}

    faults["redis_dir_unwritable"] = FaultSpec(
        slug="redis_dir_unwritable",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="dir",
        summary="The cache working directory is not writable, so the backend exits at startup and every queue operation fails.",
        inject="chmod 0555 {{data}}/redis\ntest \"$(stat -c '%a' {{data}}/redis)\" = \"555\"\n",
        solve="chmod 0755 {{data}}/redis\n",
        probe=(
            "ls -ld {{data}}/redis\n"
            "tail -n 20 {{logs}}/redis.log 2>/dev/null || true\n"
            "redis-cli -h 127.0.0.1 -p {{backend_port}} PING 2>&1 | head -n 2\n"
        ),
        evidence=(
            _out(r"^dr-xr-xr-x", "The cache working directory is read-only for its owner."),
            _out(r"Permission denied|Failed opening the append only file", "The backend reports a permission failure while opening its persistence file."),
        ),
        l1="Nothing is ever consumed because the cache backend dies during startup; inspect its log for permission failures on the persistence location and compare the ownership of that location with the account the backend runs as.",
        l2="Root cause: {{data}}/redis is mode 0555, so redis-server cannot open its append-only file in redis.conf and exits with a permission failure.",
        l3="Restore write access on {{data}}/redis (for example chmod 0755), then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The service is unavailable; the queue accepts nothing.",),
        requirements=("The cache backend must start with a writable working directory.",),
        verify=(),
        blocks=True,
    )

    faults["redis_port_mismatch"] = FaultSpec(
        slug="redis_port_mismatch",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="listening socket",
        summary="The backend binds a neighbouring port, so every client dials a closed socket and the stack never becomes ready.",
        inject=_py('''
from pathlib import Path
path = Path("{{cfg}}")
text = path.read_text()
path.write_text(text.replace("port {{backend_port}}", "port {{alt_backend}}", 1))
''') + "grep -q '^port {{alt_backend}}$' {{cfg}}\n",
        solve=_py('''
from pathlib import Path
path = Path("{{cfg}}")
path.write_text(path.read_text().replace("port {{alt_backend}}", "port {{backend_port}}", 1))
'''),
        probe=(
            "redis-cli -h 127.0.0.1 -p {{backend_port}} PING 2>&1 | head -n 2\n"
            "ss -ltn 2>/dev/null | grep -E ':({{backend_port}}|{{alt_backend}})\\b' || true\n"
            "tail -n 5 {{logs}}/redis.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"Could not connect to Redis at 127\.0\.0\.1:{{backend_port}}", "Clients cannot reach the backend on the documented socket."),
            _file(conf, r"^port {{alt_backend}}$", "The backend configuration binds a different socket."),
        ),
        l1="Every client fails to reach the cache backend while its process keeps running; inspect which address it binds to and compare that with the address the application configuration dials.",
        l2="Root cause: redis.conf binds port {{alt_backend}} instead of {{backend_port}}, so redis-cli reports 'Could not connect to Redis at 127.0.0.1:{{backend_port}}'.",
        l3="Point the port directive in redis.conf back at {{backend_port}}, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The status route never answers on the documented address.",),
        requirements=("The backend and its clients must agree on one socket.",),
        verify=(),
        blocks=True,
    )

    faults["api_port_mismatch"] = FaultSpec(
        slug="api_port_mismatch",
        layer="boot",
        locus_type="env",
        locus_path=env,
        locus_symbol="API_PORT",
        summary="The status service binds a neighbouring port from the environment file, so the published address answers nothing.",
        inject="sed -i 's/^API_PORT=.*/API_PORT={{alt_port}}/' {{env}}\ngrep -q '^API_PORT={{alt_port}}$' {{env}}\n",
        solve="sed -i 's/^API_PORT=.*/API_PORT={{port}}/' {{env}}\n",
        probe=(
            "curl -s -o /dev/null -w 'health_code=%{http_code}\\n' --max-time 2 " + base + "/health\n"
            "ss -ltn 2>/dev/null | grep -E ':({{port}}|{{alt_port}})\\b' || true\n"
            "tail -n 10 {{logs}}/startup.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"health_code=000", "The published address refuses connections."),
            _out(r":{{alt_port}}\b", "The status service listens on a different socket."),
        ),
        l1="Nothing answers on the published address even though the launcher reports a running process; check which socket the status service binds and compare it with the address clients are told to use.",
        l2="Root cause: app.env sets API_PORT={{alt_port}}, so the status service binds the wrong socket and the published address refuses connections.",
        l3="Restore API_PORT={{port}} in app.env, then /opt/canonical_init/start.sh restart and confirm /health answers on the published address.",
        symptoms=("Every request to the published address is refused.",),
        requirements=("The status service must answer on the published address.",),
        verify=(),
        blocks=True,
    )

    faults["requirepass_mismatch"] = FaultSpec(
        slug="requirepass_mismatch",
        layer="auth",
        locus_type="file",
        locus_path=conf,
        locus_symbol="requirepass",
        summary="The backend demands a retired secret while every client still presents the published one, so all queue traffic is refused.",
        inject="sed -i 's/^requirepass .*/requirepass {{alt_token}}/' {{cfg}}\ngrep -q '^requirepass {{alt_token}}$' {{cfg}}\n",
        solve="sed -i 's/^requirepass .*/requirepass {{token}}/' {{cfg}}\n",
        probe=(
            ". {{env}}\n"
            + REDIS_CLI + "PING 2>&1 | head -n 2\n"
            "curl -s -o /dev/null -w 'health_code=%{http_code}\\n' " + base + "/health\n"
            "tail -n 6 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"WRONGPASS|NOAUTH", "The backend rejects the credential every client presents."),
            _file(conf, r"^requirepass {{alt_token}}$", "The backend stores a different secret."),
        ),
        l1="Every client is refused by the cache backend as unauthenticated although it presents the published credential; inspect the backend secret it expects and compare that with the value the application configuration carries.",
        l2="Root cause: redis.conf sets requirepass to a retired secret while app.env and the published credential still use {{token}}, so redis-cli answers WRONGPASS.",
        l3="Restore requirepass {{token}} in redis.conf, then /opt/canonical_init/start.sh restart and confirm /health reports a healthy backend.",
        symptoms=("Queue operations fail with an authentication error.",),
        requirements=("Clients must authenticate with the published credential.",),
        verify=("auth_ok",),
        conflicts=("redis_maxmemory_evict", "queue_key_mismatch", "queue_sync_revert", "poison_payload"),
    )

    faults["redis_maxmemory_evict"] = FaultSpec(
        slug="redis_maxmemory_evict",
        layer="storage",
        locus_type="file",
        locus_path=conf,
        locus_symbol="maxmemory",
        summary="A tiny memory ceiling with an eviction policy drops queued jobs once a burst arrives, so accepted work silently disappears.",
        inject=(
            "sed -i 's/^maxmemory .*/maxmemory 2mb/' {{cfg}}\n"
            "sed -i 's/^maxmemory-policy .*/maxmemory-policy allkeys-lru/' {{cfg}}\n"
            "grep -q '^maxmemory-policy allkeys-lru$' {{cfg}}\n"
        ),
        solve=(
            "sed -i 's/^maxmemory .*/maxmemory 512mb/' {{cfg}}\n"
            "sed -i 's/^maxmemory-policy .*/maxmemory-policy noeviction/' {{cfg}}\n"
        ),
        probe=(
            ". {{env}}\n"
            + REDIS_CLI + "INFO memory | grep -E 'maxmemory_human|maxmemory_policy'\n"
            + REDIS_CLI + "INFO stats | grep -E 'evicted_keys'\n"
            "tail -n 5 {{logs}}/redis.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"maxmemory_policy:allkeys-lru", "The backend evicts arbitrary keys when it runs out of memory."),
            _file(conf, r"^maxmemory 2mb$", "The memory ceiling is far below the size of a normal burst."),
        ),
        l1="Queued work silently disappears once a burst arrives while cached commands keep answering; inspect the backend memory ceiling and its eviction behaviour, then compare both with the burst sizes the application accepts.",
        l2="Root cause: redis.conf caps maxmemory at 2mb with maxmemory-policy allkeys-lru, so queued jobs are evicted as soon as a multi-megabyte burst arrives.",
        l3="Raise maxmemory in redis.conf to 512mb and set maxmemory-policy noeviction, then /opt/canonical_init/start.sh restart and confirm a burst of jobs all complete.",
        symptoms=("Jobs are accepted but silently vanish before they run.",),
        requirements=("Queued work must survive a normal burst of submissions.",),
        verify=("capacity_holds",),
        conflicts=("requirepass_mismatch",),
    )

    faults["queue_key_mismatch"] = FaultSpec(
        slug="queue_key_mismatch",
        layer="app",
        locus_type="file",
        locus_path=worker,
        locus_symbol="QUEUE_NAME",
        summary="The worker consumes a hardcoded queue name that no producer writes to, so submitted work is never processed.",
        inject=_py('''
from pathlib import Path
path = Path("/srv/app/worker.py")
text = path.read_text()
changed = text.replace('QUEUE = os.environ["QUEUE_NAME"]', 'QUEUE = "{{domain}}:pending"', 1)
path.write_text(changed)
''') + "grep -q '{{domain}}:pending' /srv/app/worker.py\n",
        solve=_py('''
from pathlib import Path
path = Path("/srv/app/worker.py")
text = path.read_text().replace('QUEUE = "{{domain}}:pending"', 'QUEUE = os.environ["QUEUE_NAME"]', 1)
path.write_text(text)
'''),
        probe=(
            ". {{env}}\n"
            + _post(base, '{"kind":"convert","body":"queue-probe"}')
            + "sleep 2\n"
            + REDIS_CLI + "LLEN {{domain}}:jobs\n"
            + REDIS_CLI + "LLEN {{domain}}:pending\n"
            "tail -n 4 {{logs}}/worker.log 2>/dev/null || true\\n"
        ),
        evidence=(
            _out(r"^[1-9][0-9]*$", "The producer queue keeps growing because nothing consumes it."),
            _file(worker, r'^QUEUE = "{{domain}}:pending"$', "The worker reads a queue name that producers never write to."),
        ),
        l1="Submitted work is acknowledged and stored but never finishes while the consumer process stays healthy; inspect the queue name the consumer reads and compare it with the name the status service publishes to.",
        l2="Root cause: worker.py consumes the hardcoded queue {{domain}}:pending instead of the QUEUE_NAME it is given, so jobs pile up in {{domain}}:jobs unprocessed.",
        l3="Take the queue name from QUEUE_NAME again in worker.py, then /opt/canonical_init/start.sh restart and confirm a submitted job reaches done.",
        symptoms=("Jobs stay queued forever even though the worker process runs.",),
        requirements=("Submitted jobs must be processed within seconds.",),
        verify=("enqueue_processed",),
        masks=("queue_sync_revert",),
        conflicts=("requirepass_mismatch",),
    )

    faults["queue_sync_revert"] = FaultSpec(
        slug="queue_sync_revert",
        layer="background",
        locus_type="file",
        locus_path="/srv/app/sync.py",
        locus_symbol="published table",
        summary="The route publisher rewrites the shared queue map with a hardcoded legacy name every couple of seconds, undoing any repair.",
        inject=_py('''
from pathlib import Path
path = Path("/srv/app/sync.py")
text = path.read_text()
text = text.replace('NAME = os.environ.get("QUEUE_NAME", "{{domain}}:jobs")',
                    'NAME = "{{domain}}:jobs-v1"', 1)
path.write_text(text)
''') + "grep -q 'jobs-v1' /srv/app/sync.py\n",
        solve=_py('''
from pathlib import Path
path = Path("/srv/app/sync.py")
text = path.read_text().replace('NAME = "{{domain}}:jobs-v1"',
                                'NAME = os.environ.get("QUEUE_NAME", "{{domain}}:jobs")', 1)
path.write_text(text)
'''),
        probe=(
            ". {{env}}\n"
            "sleep 2\n"
            + _post(base, '{"kind":"convert","body":"sync-probe"}')
            + "sleep 1\n"
            "cat /srv/app/queue.conf\n"
            + REDIS_CLI + "LLEN {{domain}}:jobs-v1\n"
            "tail -n 4 {{logs}}/sync.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"QUEUE_NAME={{domain}}:jobs-v1", "The shared queue map is republished with the legacy name."),
        ),
        l1="Accepted work is never consumed and a small helper keeps publishing a different queue toward the shared map; inspect the values that helper writes and compare them with the queue the producer is supposed to use.",
        l2="Root cause: sync.py publishes the hardcoded name {{domain}}:jobs-v1 into /srv/app/queue.conf every two seconds, so the producer writes to a queue the worker never reads and any edit to the map is undone.",
        l3="Make sync.py publish QUEUE_NAME from the environment again, then /opt/canonical_init/start.sh restart and confirm a submitted job reaches done.",
        symptoms=("Jobs are accepted but never processed, and a queue map edit does not stick.",),
        requirements=("The shared queue map must stay consistent with the environment.",),
        verify=("enqueue_processed", "queue_drains"),
        conflicts=("requirepass_mismatch",),
    )

    faults["worker_enable_marker"] = FaultSpec(
        slug="worker_enable_marker",
        layer="background",
        locus_type="file",
        locus_path="/srv/app/worker.enabled",
        locus_symbol="enable marker",
        summary="The enable marker the launcher checks before starting the worker is gone, so no consumer ever runs.",
        inject="rm -f /srv/app/worker.enabled\ntest ! -e /srv/app/worker.enabled\n",
        solve="printf 'enabled\\n' > /srv/app/worker.enabled\n",
        probe=(
            "if [ -f /srv/app/worker.enabled ]; then echo marker=present; else echo marker=absent; fi\n"
            + PROCS
            + "tail -n 20 {{logs}}/startup.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"marker=absent", "The launcher precondition for the consumer is missing."),
            _out(r"worker_procs=0", "No consumer process is running."),
        ),
        l1="Nothing is consumed from the queue because the launcher deliberately skips the consumer process; inspect the launcher diagnostics for the condition that guards it and confirm the expected marker exists.",
        l2="Root cause: the enable marker /srv/app/worker.enabled is missing, so start.sh logs 'worker disabled' and never launches the consumer.",
        l3="Recreate the enable marker /srv/app/worker.enabled, then /opt/canonical_init/start.sh restart and confirm a submitted job reaches done.",
        symptoms=("Jobs queue up and nothing consumes them.",),
        requirements=("The consumer process must be started by the launcher.",),
        verify=("worker_alive",),
        conflicts=("requirepass_mismatch",),
    )

    faults["worker_boot_error"] = FaultSpec(
        slug="worker_boot_error",
        layer="background",
        locus_type="file",
        locus_path=worker,
        locus_symbol="REDIS_HOST",
        summary="The worker demands a misspelled environment variable, so it dies with a traceback before it can consume anything.",
        inject=_py('''
from pathlib import Path
path = Path("/srv/app/worker.py")
text = path.read_text().replace('HOST = "127.0.0.1"', 'HOST = os.environ["REDIS_HOTS"]', 1)
path.write_text(text)
''') + "grep -q REDIS_HOTS /srv/app/worker.py\n",
        solve=_py('''
from pathlib import Path
path = Path("/srv/app/worker.py")
path.write_text(path.read_text().replace('HOST = os.environ["REDIS_HOTS"]', 'HOST = "127.0.0.1"', 1))
'''),
        probe=(
            PROCS
            + "tail -n 30 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"KeyError: 'REDIS_HOTS'", "The consumer aborts on a misspelled environment lookup."),
            _file(worker, r"REDIS_HOTS", "The worker source demands a variable name that nothing provides."),
        ),
        l1="The consumer process dies within moments of every start and the queue only grows; inspect the traceback it captured and compare the variable the code demands with the values the environment file provides.",
        l2="Root cause: worker.py reads REDIS_HOTS from the environment, which is never defined, so the process exits with KeyError: 'REDIS_HOTS' before consuming anything.",
        l3="Correct the variable name in worker.py back to REDIS_HOST, then /opt/canonical_init/start.sh restart and confirm a submitted job reaches done.",
        symptoms=("The worker exits immediately after every start.",),
        requirements=("The consumer must boot with the documented environment.",),
        verify=("worker_alive",),
        conflicts=("requirepass_mismatch",),
    )

    faults["worker_stale_lock"] = FaultSpec(
        slug="worker_stale_lock",
        layer="background",
        locus_type="file",
        locus_path="{{data}}/worker.lock",
        locus_symbol="drain guard",
        summary="A maintenance record left behind by a drain window makes the worker refuse to start, so nothing consumes the queue.",
        inject=(
            "printf '{\"owner\": \"supervisor\", \"state\": \"draining\"}\\n' > {{data}}/worker.lock\n"
            "chown operator:operator {{data}}/worker.lock\n"
            "grep -q supervisor {{data}}/worker.lock\n"
        ),
        solve="rm -f {{data}}/worker.lock\n",
        probe=(
            "cat {{data}}/worker.lock\n"
            + PROCS
            + "tail -n 20 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _file("{{data}}/worker.lock", r'"owner": "supervisor"', "The maintenance record still names the previous supervisor."),
            _out(r"worker_procs=0", "No consumer process is running."),
        ),
        l1="The consumer process refuses to run after a maintenance window; check its diagnostics for the guard it honours at startup and confirm the record it reads belongs to an operator drain.",
        l2="Root cause: {{data}}/worker.lock still holds a maintenance record with owner supervisor, so worker.py logs 'maintenance lock present' and exits without consuming.",
        l3="Remove the leftover maintenance record {{data}}/worker.lock, then /opt/canonical_init/start.sh restart and confirm a submitted job reaches done.",
        symptoms=("The worker refuses to start and the queue never drains.",),
        requirements=("A fresh worker must start after a finished drain window.",),
        verify=("worker_alive",),
        conflicts=("requirepass_mismatch",),
    )

    faults["poison_payload"] = FaultSpec(
        slug="poison_payload",
        layer="background",
        locus_type="file",
        locus_path=worker,
        locus_symbol="parse",
        summary="The consumer decodes queue messages without a guard, so one malformed payload from an outside producer kills the worker.",
        inject=_py('''
from pathlib import Path
path = Path("/srv/app/worker.py")
lines = path.read_text().splitlines()
start = lines.index("def parse(raw):")
end = lines.index("        return None", start)
lines[start + 1:end + 1] = ["    return json.loads(raw)"]
path.write_text("\\n".join(lines) + "\\n")
''') + "grep -A1 'def parse' /srv/app/worker.py | grep -q 'return json.loads'\n",
        solve=_py('''
from pathlib import Path
path = Path("/srv/app/worker.py")
lines = path.read_text().splitlines()
start = lines.index("def parse(raw):")
end = lines.index("    return json.loads(raw)", start)
lines[start + 1:end + 1] = ["    try:", "        return json.loads(raw)", "    except ValueError:",
                            '        rcli("LPUSH", QUEUE + ":dead", raw)',
                            '        rcli("LREM", QUEUE + ":processing", "1", raw)',
                            '        log("dead-lettered a malformed message")', "        return None"]
path.write_text("\\n".join(lines) + "\\n")
'''),
        probe=(
            ". {{env}}\n"
            + REDIS_CLI + "RPUSH {{domain}}:jobs 'this-is-not-json'\n"
            "sleep 2\n"
            + PROCS
            + REDIS_CLI + "LLEN {{domain}}:jobs:dead\n"
            "tail -n 30 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _file(worker, r"def parse\(raw\):\s*\n\s*return json\.loads", "The consumer decodes messages without a failure guard."),
            _out(r"^0$", "The malformed message was never dead-lettered."),
        ),
        l1="The consumer dies as soon as an outside producer drops a damaged message on the queue; inspect how the consumer decodes each message and confirm a bad one cannot terminate the whole process.",
        l2="Root cause: worker.py decodes every message with a bare json.loads and no guard, so one malformed payload raises and the worker exits instead of dead-lettering it.",
        l3="Restore the guard around the message decode in worker.py so a ValueError dead-letters the payload, then /opt/canonical_init/start.sh restart and confirm the worker survives a malformed message.",
        symptoms=("The worker stops consuming after a malformed message arrives.",),
        requirements=("A malformed message must not stop the consumer.",),
        verify=("poison_skipped",),
        conflicts=("requirepass_mismatch",),
    )

    faults["sqlite_busy_timeout"] = FaultSpec(
        slug="sqlite_busy_timeout",
        layer="storage",
        locus_type="file",
        locus_path="/srv/app/app.py",
        locus_symbol="timeout",
        summary="The status service waits only a millisecond for a storage lock, so writes fail whenever a report holds the database.",
        inject="sed -i 's/timeout=5.0/timeout=0.001/' /srv/app/app.py\ngrep -q 'timeout=0.001' /srv/app/app.py\n",
        solve="sed -i 's/timeout=0.001/timeout=5.0/' /srv/app/app.py\n",
        probe=(
            "python3 - <<'PY' &\n"
            "import sqlite3, time\n"
            "conn = sqlite3.connect('{{db}}', timeout=5.0, isolation_level=None)\n"
            "conn.execute('BEGIN EXCLUSIVE')\n"
            "time.sleep(2.5)\n"
            "conn.execute('COMMIT'); conn.close()\n"
            "PY\n"
            "sleep 0.4\n"
            + "curl -s -m 8 -X POST -H 'Content-Type: application/json' "
            '-d "{\\"kind\\":\\"convert\\",\\"body\\":\\"lock-probe\\"}" ' + base + "/api/jobs\n"
            "wait\n"
            "tail -n 6 {{logs}}/app.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"database is locked", "A write is refused while the report holds the database."),
            _file("/srv/app/app.py", r"timeout=0\.001", "Connections wait far too briefly for a storage lock."),
        ),
        l1="Writes fail with a storage lock complaint while a long aggregate report runs, then succeed again afterwards; inspect how the service opens its database connections and compare the wait budget with how long the report holds the database.",
        l2="Root cause: app.py opens sqlite with timeout=0.001, so any write that overlaps the slow /api/report transaction fails with 'database is locked'.",
        l3="Restore the sqlite connection wait in app.py to timeout=5.0, then /opt/canonical_init/start.sh restart and confirm a write succeeds while a report runs.",
        symptoms=("Submissions fail with a storage lock error during reports.",),
        requirements=("Writes must succeed while a report runs.",),
        verify=("concurrent_writes",),
        conflicts=("requirepass_mismatch",),
    )

    faults["result_ttl_zero"] = FaultSpec(
        slug="result_ttl_zero",
        layer="storage",
        locus_type="file",
        locus_path=worker,
        locus_symbol="RESULT_TTL",
        summary="The cached result expires after a single second, so a finished job reports its summary for a moment and then looks unavailable.",
        inject="sed -i 's/^RESULT_TTL = .*/RESULT_TTL = 1/' /srv/app/worker.py\ngrep -q '^RESULT_TTL = 1$' /srv/app/worker.py\n",
        solve="sed -i 's/^RESULT_TTL = .*/RESULT_TTL = 86400/' /srv/app/worker.py\n",
        probe=(
            ". {{env}}\n"
            "job=$(curl -s -X POST -H 'Content-Type: application/json' -d '{\"kind\":\"convert\",\"body\":\"ttl-probe\"}' "
            + base + "/api/jobs | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"id\"])')\n"
            "sleep 3\n"
            "grep -n '^RESULT_TTL' /srv/app/worker.py\n"
        ),
        evidence=(
            _file(worker, r"^RESULT_TTL = 1$", "The cached result is configured to expire almost immediately."),
        ),
        l1="Finished jobs report their summary only for a moment and then look unavailable; inspect how long the consumer keeps the cached summary and confirm that window outlives the interval operators use to inspect results.",
        l2="Root cause: worker.py sets RESULT_TTL = 1, so the cached result written with an expiry of one second is gone before anyone reads it and the API answers ResultExpiredError.",
        l3="Raise RESULT_TTL in worker.py back to 86400, then /opt/canonical_init/start.sh restart and confirm a finished job still reports its summary a few seconds later.",
        symptoms=("A finished job loses its summary a second after completion.",),
        requirements=("Finished jobs must keep reporting their summary.",),
        verify=("result_visible",),
        conflicts=("requirepass_mismatch",),
    )

    faults["retention_sweep"] = FaultSpec(
        slug="retention_sweep",
        layer="storage",
        locus_type="file",
        locus_path=worker,
        locus_symbol="RETENTION_SEC",
        summary="The cleanup pass keeps completed jobs for a single second, so they vanish from the listing as soon as they finish.",
        inject="sed -i 's/^RETENTION_SEC = .*/RETENTION_SEC = 1/' /srv/app/worker.py\ngrep -q '^RETENTION_SEC = 1$' /srv/app/worker.py\n",
        solve="sed -i 's/^RETENTION_SEC = .*/RETENTION_SEC = 604800/' /srv/app/worker.py\n",
        probe=(
            ". {{env}}\n"
            "job=$(curl -s -X POST -H 'Content-Type: application/json' -d '{\"kind\":\"convert\",\"body\":\"retain-probe\"}' "
            + base + "/api/jobs | python3 -c 'import json,sys; print(json.load(sys.stdin)[\"id\"])')\n"
            "sleep 3\n"
            "curl -s -o /dev/null -w 'job_code=%{http_code}\\n' " + base + "/api/jobs/$job\n"
            "grep -n '^RETENTION_SEC' /srv/app/worker.py\n"
        ),
        evidence=(
            _file(worker, r"^RETENTION_SEC = 1$", "Completed jobs are kept for about one second."),
        ),
        l1="Completed jobs vanish from the listing within seconds while the queue stays empty; inspect the cleanup pass the consumer runs and compare its age threshold with the retention window operators expect.",
        l2="Root cause: worker.py sets RETENTION_SEC = 1, so the sweep deletes every completed job one second after it finishes and the listing answers 404 for it.",
        l3="Raise RETENTION_SEC in worker.py back to 604800, then /opt/canonical_init/start.sh restart and confirm a completed job is still listed a few seconds later.",
        symptoms=("Completed jobs disappear from the listing within seconds.",),
        requirements=("Completed jobs must remain listed for the documented window.",),
        verify=("job_retained", "db_readable"),
        conflicts=("requirepass_mismatch",),
    )

    return faults
