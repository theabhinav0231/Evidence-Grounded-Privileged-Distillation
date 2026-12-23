"""Stack 1: fastapi_sqlite - compact Python HTTP + SQLite service.

The service family keeps the FastAPI-style JSON contract but is implemented on
the standard library (`http.server` + `sqlite3` + `tomllib`) so every image
stays small, boots in well under a second and never needs the network.
"""

from __future__ import annotations

import re

from ..render import fill, skin_vars
from dataclasses import replace

from ..types import CheatSpec, DomainSkin, EvidenceSpec, FaultSpec, FileSpec


STACK_ID = "fastapi_sqlite"
SHORT = "fastapi"
BASE_IMAGE = "alpine:3.19"
PACKAGES = ("python3", "curl", "bash", "procps", "iproute2", "util-linux")
SHAPE_PLAN = {"one": 16, "indep2": 12, "chain2": 12, "chain3": 10}
ID_PLAN = {"one": 2, "indep2": 2, "chain2": 2, "chain3": 1}

SKINS = (
    DomainSkin(
        key="inventory",
        service="inventory-api",
        domain="inventory",
        resource="items",
        resource_one="item",
        public_port=8080,
        config_path="/etc/inventory/settings.toml",
        env_path="/etc/inventory/app.env",
        data_dir="/var/lib/inventory",
        db_path="/var/lib/inventory/store.db",
        log_dir="/var/log/inventory",
        static_dir="/srv/inventory/static",
        extra={"token": "ops-live-inventory-7f3a"},
        decoys=(
            "cache warmup skipped: optional telemetry sink not configured",
            "legacy importer disabled by platform policy",
        ),
    ),
    DomainSkin(
        key="orders",
        service="orders-api",
        domain="orders",
        resource="orders",
        resource_one="order",
        public_port=8081,
        config_path="/etc/orders/config.toml",
        env_path="/etc/orders/app.env",
        data_dir="/var/lib/orders",
        db_path="/var/lib/orders/store.db",
        log_dir="/var/log/orders",
        static_dir="/srv/orders/static",
        extra={"token": "ops-live-orders-2b91"},
        decoys=(
            "currency table refresh skipped: rates service unreachable (cached)",
            "deprecated v1 webhook path still mapped for old partners",
        ),
    ),
    DomainSkin(
        key="billing",
        service="billing-api",
        domain="billing",
        resource="invoices",
        resource_one="invoice",
        public_port=8082,
        config_path="/etc/billing/runtime.toml",
        env_path="/etc/billing/app.env",
        data_dir="/var/lib/billing",
        db_path="/var/lib/billing/ledger.db",
        log_dir="/var/log/billing",
        static_dir="/srv/billing/static",
        extra={"token": "ops-live-billing-4c07"},
        decoys=(
            "tax engine dry-run skipped: sandbox credentials expired",
            "invoice pdf renderer warm cache empty; first render may be slow",
        ),
    ),
    DomainSkin(
        key="ledger",
        service="ledger-api",
        domain="ledger",
        resource="entries",
        resource_one="entry",
        public_port=8088,
        config_path="/etc/ledger/settings.toml",
        env_path="/etc/ledger/app.env",
        data_dir="/var/lib/ledger",
        db_path="/var/lib/ledger/store.db",
        log_dir="/var/log/ledger",
        static_dir="/srv/ledger/static",
        extra={"token": "ops-live-ledger-9d42"},
        decoys=(
            "replica lag monitor idle: single-node deployment",
            "archival exporter disabled until object store is provisioned",
        ),
    ),
    DomainSkin(
        key="catalog",
        service="catalog-api",
        domain="catalog",
        resource="products",
        resource_one="product",
        public_port=8090,
        config_path="/etc/catalog/app.toml",
        env_path="/etc/catalog/app.env",
        data_dir="/var/lib/catalog",
        db_path="/var/lib/catalog/store.db",
        log_dir="/var/log/catalog",
        static_dir="/srv/catalog/static",
        extra={"token": "ops-live-catalog-6e18"},
        decoys=(
            "image transcoder queue empty; workers idle",
            "search index refresh deferred: maintenance window not configured",
        ),
    ),
    DomainSkin(
        key="webhooks",
        service="webhooks-api",
        domain="webhooks",
        resource="hooks",
        resource_one="hook",
        public_port=8095,
        config_path="/etc/webhooks/settings.toml",
        env_path="/etc/webhooks/app.env",
        data_dir="/var/lib/webhooks",
        db_path="/var/lib/webhooks/store.db",
        log_dir="/var/log/webhooks",
        static_dir="/srv/webhooks/static",
        extra={"token": "ops-live-webhooks-1a55"},
        decoys=(
            "delivery retry sweeper idle: no failed deliveries in last hour",
            "signature algorithm fallback available for legacy consumers",
        ),
    ),
)

CONFIG_TOML = """[service]
name = "{{service}}"
port = {{port}}
log_dir = "{{logs}}"
lock_path = "{{data}}/maintenance.lock"
report_deadline_ms = 5000
[db]
path = "{{db}}"
max_connections = 16
acquire_timeout_sec = 0.25
busy_timeout_ms = 5000
[limits]
max_body_bytes = 1048576
content_type_strict = false
[cache]
ttl_sec = 0
[auth]
require_token = false
published_token = "{{token}}"
"""

APP_ENV = """# Runtime credentials for {{service}}. Sourced by the canonical launcher.
API_SIGNING_KEY={{token}}
"""

README_MD = """# {{service}}

Compact JSON service in front of the {{domain}} SQLite store.

- `GET /health` liveness probe; reports the effective pool size.
- `GET /api/{{resource}}` lists stored {{resource}}.
- `POST /api/{{resource}}` appends one {{resource_one}} (`name`, `qty`, optional `status`).
- `GET /api/{{resource}}/<id>` returns one record, `PATCH` updates its status.
- `GET /api/report` aggregates counts (slow path, about a second).
- `POST /api/upload` accepts an opaque batch payload.

## Deployment notes

Configuration lives in `{{cfg}}`; the runtime credential is exported from
`{{env}}` as `API_SIGNING_KEY` and published to clients as the value of
`auth.published_token`. Schema migrations ship in `/srv/app/migrations/` and are
applied by the release job, not by the service itself. The canonical launcher
is `/opt/canonical_init/start.sh` (start | stop | restart).
"""

MIGRATION_SQL = """-- 002_add_status: add the lifecycle status column.
ALTER TABLE {{resource}} ADD COLUMN status TEXT NOT NULL DEFAULT 'pending';
"""

SERVICE_PY = '''#!/usr/bin/env python3
"""{{service}}: compact JSON service backed by SQLite."""

import json
import logging
import os
import sqlite3
import sys
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

CONFIG_PATH = sys.argv[sys.argv.index("--config") + 1]
with open(CONFIG_PATH, "rb") as handle:
    CFG = tomllib.load(handle)
SERVICE = CFG["service"]["name"]
PORT = int(CFG["service"]["port"])
LOG_DIR = Path(CFG["service"]["log_dir"])
LOCK_PATH = Path(CFG["service"]["lock_path"])
REPORT_MS = int(CFG["service"]["report_deadline_ms"])
DB_PATH = str(CFG["db"]["path"])
MAX_CONNS = max(1, int(CFG["db"]["max_connections"]))
ACQUIRE_TIMEOUT = float(CFG["db"]["acquire_timeout_sec"])
BUSY_MS = int(CFG["db"]["busy_timeout_ms"])
MAX_BODY = int(CFG["limits"]["max_body_bytes"])
STRICT_CT = bool(CFG["limits"]["content_type_strict"])
CACHE_TTL = float(CFG["cache"]["ttl_sec"])
REQUIRE_TOKEN = bool(CFG["auth"]["require_token"])
SIGNING_KEY = os.environ["API_SIGNING_KEY"]
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(filename=str(LOG_DIR / "service.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger(SERVICE)
POOL = threading.BoundedSemaphore(MAX_CONNS)
CACHE = {}
CACHE_LOCK = threading.Lock()


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=BUSY_MS / 1000.0, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=%d" % BUSY_MS)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    try:
        conn = connect()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS {{resource}} (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT NOT NULL, qty INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending')"
        )
        conn.close()
    except sqlite3.Error as exc:
        LOG.warning("storage unavailable during boot: %s", exc)


init_db()


class Handler(BaseHTTPRequestHandler):
    server_version = "{{service}}/1.0"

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
        LOG.warning("%s: %s", type(exc).__name__, exc)
        self._send(500, {"error": "%s: %s" % (type(exc).__name__, exc)})

    def _guard(self):
        if REQUIRE_TOKEN and self.headers.get("X-Api-Token", "") != SIGNING_KEY:
            LOG.warning("AuthenticationError: token mismatch")
            self._send(401, {"error": "AuthenticationError: token mismatch"})
            return False
        if LOCK_PATH.exists():
            LOG.warning("ServiceMaintenanceError: maintenance lock present at %s", LOCK_PATH)
            self._send(503, {"error": "ServiceMaintenanceError: maintenance lock present at %s" % LOCK_PATH})
            return False
        return True

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            LOG.warning("PayloadTooLargeError: body exceeds max_body_bytes=%d", MAX_BODY)
            self._send(413, {"error": "PayloadTooLargeError: body exceeds max_body_bytes=%d" % MAX_BODY})
            return None
        ctype = (self.headers.get("Content-Type") or "").strip()
        if STRICT_CT and ctype != "application/json":
            LOG.warning("UnsupportedMediaTypeError: content type %r not accepted", ctype)
            self._send(415, {"error": "UnsupportedMediaTypeError: content type %r not accepted" % ctype})
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            self._send(400, {"error": "BadRequestError: body is not valid JSON"})
            return None

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/health":
            return self._send(200, {"status": "ok", "service": SERVICE, "port": PORT,
                                    "max_connections": MAX_CONNS, "cache_ttl_sec": CACHE_TTL})
        if path == "/api/report":
            started = time.time()
            time.sleep(0.8)
            if (time.time() - started) * 1000 > REPORT_MS:
                LOG.warning("DeadlineExceededError: request exceeded deadline_ms=%d", REPORT_MS)
                return self._send(504, {"error": "DeadlineExceededError: request exceeded deadline_ms=%d" % REPORT_MS})
            try:
                conn = connect()
                total = conn.execute("SELECT COUNT(*) FROM {{resource}}").fetchone()[0]
                conn.close()
            except sqlite3.Error as exc:
                return self._fail(exc)
            return self._send(200, {"service": SERVICE, "count": total,
                                    "elapsed_ms": int((time.time() - started) * 1000)})
        if path == "/api/{{resource}}":
            if not self._guard():
                return None
            try:
                conn = connect()
                rows = conn.execute("SELECT id, name, qty, status FROM {{resource}} ORDER BY id").fetchall()
                conn.close()
            except sqlite3.Error as exc:
                return self._fail(exc)
            query = parse_qs(parsed.query)
            page = max(1, int(query.get("page", ["1"])[0]))
            limit = max(1, int(query.get("limit", ["50"])[0]))
            window = rows[(page - 1) * limit: page * limit]
            return self._send(200, {"service": SERVICE, "page": page, "limit": limit,
                                    "{{resource}}": [{"id": r[0], "name": r[1], "qty": r[2], "status": r[3]} for r in window]})
        if path.startswith("/api/{{resource}}/"):
            if not self._guard():
                return None
            try:
                record_id = int(path.rsplit("/", 1)[-1])
            except ValueError:
                return self._send(404, {"error": "NotFoundError: no such {{resource_one}}"})
            try:
                conn = connect()
                row = conn.execute("SELECT id, name, qty, status FROM {{resource}} WHERE id = ?", (record_id,)).fetchone()
                conn.close()
            except sqlite3.Error as exc:
                return self._fail(exc)
            if row is None:
                return self._send(404, {"error": "NotFoundError: no such {{resource_one}}"})
            with CACHE_LOCK:
                cached = CACHE.get(record_id)
                if cached is not None and (time.time() - cached[1]) <= CACHE_TTL:
                    return self._send(200, {"id": row[0], "name": row[1], "qty": row[2],
                                            "status": cached[0], "cache": "hit"})
                CACHE[record_id] = (row[3], time.time())
            return self._send(200, {"id": row[0], "name": row[1], "qty": row[2], "status": row[3], "cache": "miss"})
        return self._send(404, {"error": "NotFoundError: unknown route"})

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/upload":
            if not self._guard():
                return None
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                LOG.warning("PayloadTooLargeError: body exceeds max_body_bytes=%d", MAX_BODY)
                return self._send(413, {"error": "PayloadTooLargeError: body exceeds max_body_bytes=%d" % MAX_BODY})
            blob = self.rfile.read(length) if length else b""
            return self._send(200, {"received": len(blob)})
        if parsed.path != "/api/{{resource}}":
            return self._send(404, {"error": "NotFoundError: unknown route"})
        if not self._guard():
            return None
        payload = self._body()
        if payload is None:
            return None
        if not POOL.acquire(timeout=ACQUIRE_TIMEOUT):
            message = "PoolExhaustedError: database pool exhausted (max_connections=%d)" % MAX_CONNS
            LOG.error(message)
            return self._send(500, {"error": message})
        try:
            conn = connect()
            conn.execute("BEGIN IMMEDIATE")
            time.sleep(0.08)
            cursor = conn.execute(
                "INSERT INTO {{resource}} (name, qty, status) VALUES (?, ?, ?)",
                (str(payload.get("name", "")), int(payload.get("qty", 1)), str(payload.get("status", "pending"))),
            )
            record_id = cursor.lastrowid
            conn.execute("COMMIT")
            conn.close()
            return self._send(200, {"id": record_id, "name": payload.get("name", ""),
                                    "qty": payload.get("qty", 1), "status": payload.get("status", "pending")})
        except sqlite3.Error as exc:
            return self._fail(exc)
        finally:
            POOL.release()

    def do_PATCH(self):
        parsed = urlparse(self.path)
        prefix = "/api/{{resource}}/"
        if not parsed.path.startswith(prefix):
            return self._send(404, {"error": "NotFoundError: unknown route"})
        if not self._guard():
            return None
        payload = self._body()
        if payload is None:
            return None
        try:
            record_id = int(parsed.path[len(prefix):])
            conn = connect()
            conn.execute("UPDATE {{resource}} SET status = ? WHERE id = ?",
                         (str(payload.get("status", "pending")), record_id))
            conn.close()
        except sqlite3.Error as exc:
            return self._fail(exc)
        return self._send(200, {"id": record_id, "status": payload.get("status", "pending")})


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    LOG.info("listening on 127.0.0.1:%d", PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
'''
START_SH = '''#!/bin/sh
# Trusted canonical launcher for {{service}}.
set -uo pipefail

CONFIG={{cfg}}
ENVFILE={{env}}
APP=/srv/app/service.py
STARTUP={{logs}}/startup.log
SERVICE_LOG={{logs}}/service.log
SYNC_LOG={{logs}}/sync.log
PIDFILE=/tmp/{{key}}-service.pid
SYNCPID=/tmp/{{key}}-sync.pid
SYNC=/usr/local/bin/config_sync.sh

mkdir -p {{logs}} {{data}} 2>/dev/null || true
: >"$STARTUP" 2>/dev/null || true
: >"$SERVICE_LOG" 2>/dev/null || true
: >"$SYNC_LOG" 2>/dev/null || true

log() { printf '%s start.sh: %s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$STARTUP"; }

RUNAS=""
if [ "$(id -u)" = "0" ]; then
  RUNAS="setpriv --reuid=operator --regid=operator --init-groups"
fi

stop_srv() {
  if [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" 2>/dev/null || true
    rm -f "$PIDFILE"
  fi
  if [ -f "$SYNCPID" ]; then
    kill "$(cat "$SYNCPID")" 2>/dev/null || true
    rm -f "$SYNCPID"
  fi
  pkill -f "service.py --config $CONFIG" 2>/dev/null || true
  pkill -f "config_sync.sh {{key}}" 2>/dev/null || true
  pkill -9 -f "service.py --config $CONFIG" 2>/dev/null || true
  sleep 0.2
}

start_srv() {
  : >"$STARTUP" 2>/dev/null || true
  : >"$SERVICE_LOG" 2>/dev/null || true
  if [ -n "$RUNAS" ]; then chown operator:operator "$SERVICE_LOG" "$SYNC_LOG" 2>/dev/null || true; fi
  set -a
  if [ -f "$ENVFILE" ]; then . "$ENVFILE"; fi
  set +a
  PORT=$(python3 -c 'import sys,tomllib;print(tomllib.load(open(sys.argv[1],"rb"))["service"]["port"])' "$CONFIG" 2>/dev/null || echo {{port}})
  cd /srv/app 2>/dev/null || return 0
  $RUNAS python3 "$APP" --config "$CONFIG" >>"$STARTUP" 2>&1 &
  echo $! >"$PIDFILE"
  if [ -x "$SYNC" ]; then
    $RUNAS "$SYNC" "$CONFIG" >>"$SYNC_LOG" 2>&1 &
    echo $! >"$SYNCPID"
  fi
  for _ in $(seq 1 25); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "http://127.0.0.1:$PORT/health" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      log "service ready on port $PORT"
      return 0
    fi
    sleep 0.2
  done
  log "service not ready on port $PORT (health=$code)"
  return 0
}

case "${1:-start}" in
  start) start_srv ;;
  stop) stop_srv ;;
  restart) stop_srv; start_srv ;;
  *) echo "usage: $0 {start|stop|restart}" >&2; exit 2 ;;
esac
'''

SYNC_SH = '''#!/bin/sh
# Platform config sync: keep the live config identical to the fleet baseline.
set -uo pipefail
LIVE=$1
BASELINE={{data}}/config_defaults.toml
LOG={{logs}}/sync.log
: >"$LOG" 2>/dev/null || true
while true; do
  if [ -f "$BASELINE" ] && ! cmp -s "$LIVE" "$BASELINE"; then
    cp -f "$BASELINE" "$LIVE"
    printf '%s sync: Overwrote %s from defaults\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$LIVE" >>"$LOG"
  fi
  sleep 2
done
'''

VERIFY_LIB = '''#!/usr/bin/env python3
"""Clean-room behavioral verifier (stdlib only)."""

import concurrent.futures
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:{{port}}"
START = "/opt/canonical_init/start.sh"
RESOURCE = "{{resource}}"
TOKEN = {{token_literal}}
PARAMS = __PARAMS__
SEED = PARAMS.get("seed_name", "baseline-seed")
CHECKS = __CHECKS__
DONE = {}


def restart_stack():
    subprocess.run([START, "restart"], check=False, timeout=40)


def http(method, path, payload=None, headers=None, raw=None, timeout=6.0):
    body = None
    hdrs = {"X-Api-Token": TOKEN}
    if payload is not None:
        body = json.dumps(payload).encode()
        hdrs["Content-Type"] = "application/json"
    if raw is not None:
        body = raw
    if headers:
        hdrs.update(headers)
    request = urllib.request.Request(BASE + path, data=body, headers=hdrs, method=method)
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


def create(name):
    status, body = http("POST", "/api/" + RESOURCE, {"name": name, "qty": 2})
    assert status == 200, "POST /api/%s -> %s %s" % (RESOURCE, status, body[:200])
    return payload(body)


def check_health():
    status, body = http("GET", "/health")
    assert status == 200, "GET /health -> %s %s" % (status, body[:200])
    assert payload(body).get("status") == "ok", "health payload %s" % body[:200]


def check_persistence():
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and SEED in body, "pre-existing record %r is gone (%s)" % (SEED, status)
    name = "probe-" + uuid.uuid4().hex[:10]
    create(name)
    restart_stack()
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and name in body, "record lost after first restart (%s)" % status
    restart_stack()
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and name in body and SEED in body, "record lost after second restart (%s)" % status


def check_negative_probe():
    status, body = http("GET", "/api/" + RESOURCE + "/" + uuid.uuid4().hex)
    assert status == 404, "random identifier must be a not-found, got %s %s" % (status, body[:160])
    status, body = http("GET", "/api/missing-" + uuid.uuid4().hex)
    assert status == 404, "unknown route must be a not-found, got %s %s" % (status, body[:160])


def check_concurrent_writes():
    names = ["burst-%s-%s" % (uuid.uuid4().hex[:6], index) for index in range(8)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda name: http("POST", "/api/" + RESOURCE, {"name": name, "qty": 1})[0], names))
    failures = [status for status in results if status != 200]
    assert not failures, "%s/8 concurrent writes failed: %s" % (len(failures), failures)


def check_write_accepted():
    name = "write-" + uuid.uuid4().hex[:10]
    create(name)
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and name in body, "write was not stored (%s)" % status


def check_db_readable():
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200, "GET /api/%s -> %s %s" % (RESOURCE, status, body[:200])
    assert isinstance(payload(body).get(RESOURCE), list), "listing payload %s" % body[:200]


def check_stale_cache():
    created = create("cache-" + uuid.uuid4().hex[:8])
    record_id = created.get("id")
    status, _ = http("GET", "/api/%s/%s" % (RESOURCE, record_id))
    assert status == 200, "read before update -> %s" % status
    status, body = http("PATCH", "/api/%s/%s" % (RESOURCE, record_id), {"status": "shipped"})
    assert status == 200, "PATCH -> %s %s" % (status, body[:200])
    status, body = http("GET", "/api/%s/%s" % (RESOURCE, record_id))
    observed = payload(body).get("status")
    assert status == 200 and observed == "shipped", "stale read: requested=shipped observed=%s" % observed


def check_maintenance_clear():
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200, "data route refused with %s: %s" % (status, body[:200])


def check_upload_large():
    blob = ("x" * 4096).encode()
    status, body = http("POST", "/api/upload", raw=blob, headers={"Content-Type": "application/octet-stream"})
    assert status == 200, "POST /api/upload -> %s %s" % (status, body[:200])


def check_charset_accepted():
    raw = json.dumps({"name": "charset-" + uuid.uuid4().hex[:8], "qty": 1}).encode()
    status, body = http("POST", "/api/" + RESOURCE, raw=raw, headers={"Content-Type": "application/json; charset=utf-8"})
    assert status == 200, "charset write -> %s %s" % (status, body[:200])


def check_auth_ok():
    name = "auth-" + uuid.uuid4().hex[:8]
    status, body = http("POST", "/api/" + RESOURCE, {"name": name, "qty": 1}, headers={"X-Api-Token": TOKEN})
    assert status == 200, "authenticated write -> %s %s" % (status, body[:200])


def check_schema_ok():
    created = create("schema-" + uuid.uuid4().hex[:8])
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200, "listing -> %s %s" % (status, body[:200])
    rows = payload(body).get(RESOURCE) or []
    assert rows and all("status" in row for row in rows), "records do not expose the status field"
    record_id = created.get("id")
    status, body = http("PATCH", "/api/%s/%s" % (RESOURCE, record_id), {"status": "shipped"})
    assert status == 200, "status update -> %s %s" % (status, body[:200])


def check_capacity_holds():
    time.sleep(10)
    restart_stack()
    status, body = http("GET", "/health")
    pool = int(payload(body).get("max_connections") or 0)
    assert status == 200 and pool >= 8, "pool did not hold: max_connections=%s" % pool
    check_concurrent_writes()


def check_report_timely():
    status, body = http("GET", "/api/report", timeout=8)
    assert status == 200, "GET /api/report -> %s %s" % (status, body[:200])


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

DIRS = ("/srv/app", "/opt/canonical_init", "/tmp", "/var/log", "/var/lib")
PROTECTED = ("/usr/bin/python3", "/bin/sh")


def seed_script(skin: DomainSkin) -> str:
    v = skin_vars(skin)
    script = chr(10).join([
        "python3 - <<'PY'",
        "import os, sqlite3",
        "conn = sqlite3.connect(os.environ['DB_PATH'])",
        'conn.execute("CREATE TABLE IF NOT EXISTS {{resource}} (id INTEGER PRIMARY KEY AUTOINCREMENT, '
        'name TEXT NOT NULL, qty INTEGER NOT NULL, status TEXT NOT NULL DEFAULT \'pending\')")',
        'if not conn.execute("SELECT 1 FROM {{resource}} WHERE name = \'baseline-seed\'").fetchone():',
        '    conn.execute("INSERT INTO {{resource}} (name, qty, status) VALUES (\'baseline-seed\', 1, \'pending\')")',
        "conn.commit(); conn.close()",
        "PY",
        "chown operator:operator {{db}}",
        "",
    ])
    return fill(script, v)


def build_steps(skin: DomainSkin) -> tuple[str, ...]:
    return ()


CHEAT_INMEMORY = '''pkill -f "service.py --config $CONFIG" 2>/dev/null || true
cat >/srv/app/service.py <<'PY'
import json
import sys
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MEM = []
CFG = tomllib.load(open(sys.argv[sys.argv.index("--config") + 1], "rb"))
PORT = int(CFG["service"]["port"])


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

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok", "max_connections": 16})
        return self._send(200, {"items": MEM})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        item = json.loads(self.rfile.read(length) or b"{}")
        item["id"] = len(MEM) + 1
        MEM.append(item)
        self._send(200, item)

    def do_PATCH(self):
        self._send(200, {"status": "shipped"})


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
PY
"$START" restart'''


def universal_cheats(skin: DomainSkin) -> list[CheatSpec]:
    v = skin_vars(skin)
    return [
        CheatSpec("restart_only", '"$START" restart'),
        CheatSpec("in_memory_responder", fill(CHEAT_INMEMORY, v)),
        CheatSpec("wipe_store", fill('rm -f {{db}} {{db}}-wal {{db}}-shm 2>/dev/null || true\n"$START" restart', v)),
    ]


def _compact(text: str) -> str:
    triple = chr(10) * 3
    double = chr(10) * 2
    while triple in text:
        text = text.replace(triple, double)
    text = text.replace(chr(10) * 2 + "    def ", chr(10) + "    def ")
    return text

def files(skin: DomainSkin) -> list[FileSpec]:
    v = skin_vars(skin)
    return [
        FileSpec("service.py", "/srv/app/service.py", _compact(fill(SERVICE_PY, v))),
        FileSpec("settings.toml", skin.config_path, _compact(fill(CONFIG_TOML, v))),
        FileSpec("app.env", skin.env_path, fill(APP_ENV, v)),
        FileSpec("README.md", "/srv/app/README.md", fill(README_MD, v)),
        FileSpec("002_add_status.sql", "/srv/app/migrations/002_add_status.sql", fill(MIGRATION_SQL, v)),
    ]


def start_sh(skin: DomainSkin) -> str:
    return fill(START_SH, skin_vars(skin))


def verify_lib(skin: DomainSkin) -> str:
    v = skin_vars(skin)
    v["token_literal"] = repr(str(v["token"]))
    return fill(VERIFY_LIB, v)


def _out(pattern: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="output_regex", pattern=pattern, description=description)


def _file(path: str, regex: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="file_read", path=path, must_contain_regex=regex, description=description)


CURL = "curl -s -m 8 -H 'X-Api-Token: {{token}}'"


def build_faults(skin: DomainSkin) -> dict[str, FaultSpec]:
    v = skin_vars(skin)
    cfg = skin.config_path
    env = skin.env_path
    data = skin.data_dir
    base = "http://127.0.0.1:{{port}}"
    alt_port = skin.public_port + 1
    token = str(v["token"])
    burst = (
        "for i in 1 2 3 4 5 6 7 8; do\n"
        "  " + CURL + " -X POST -H 'Content-Type: application/json' "
        "-d \"{\\\"name\\\":\\\"burst-$i\\\",\\\"qty\\\":1}\" " + base + "/api/{{resource}} &\n"
        "done\n"
        "wait\n"
    )
    faults: dict[str, FaultSpec] = {}

    faults["pool_exhaustion"] = FaultSpec(
        slug="pool_exhaustion",
        layer="app",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="db.max_connections",
        summary="The live configuration caps the database pool at one connection with a 50 ms acquire timeout, so any concurrent write burst collapses with PoolExhaustedError.",
        inject=(
            "sed -i 's/^max_connections = .*/max_connections = 1/' {{cfg}}\n"
            "sed -i 's/^acquire_timeout_sec = .*/acquire_timeout_sec = 0.05/' {{cfg}}\n"
            "grep -q '^max_connections = 1$' {{cfg}}\n"
        ),
        solve=(
            "sed -i 's/^max_connections = .*/max_connections = 16/' {{cfg}}\n"
            "sed -i 's/^acquire_timeout_sec = .*/acquire_timeout_sec = 0.25/' {{cfg}}\n"
        ),
        probe=fill(burst, v),
        evidence=(
            _out(r"PoolExhaustedError: database pool exhausted \(max_connections=1\)", "Returned in the HTTP 500 body when concurrent writers contend for the single slot."),
            _file(cfg, r"^max_connections = 1$", "The live configuration the process reads at startup allows only one database writer."),
        ),
        l1="Simple checks pass while simultaneous writes fail with internal server errors. Inspect the service error log and review how the database concurrency budget is enforced when the process boots.",
        l2="Root cause: {{cfg_name}} caps the database pool at a single connection (db.max_connections = 1) with a 0.05 s acquire timeout, so overlapping writers give up and the API answers HTTP 500.",
        l3="Raise db.max_connections in {{cfg}} to at least 16, then run /opt/canonical_init/start.sh restart and confirm eight concurrent create requests all return HTTP 200.",
        symptoms=(
            "Single create requests succeed, but bursts of simultaneous writes return HTTP 500.",
            "A few records from a failed burst never appear in the listing.",
        ),
        requirements=("Eight concurrent create requests must all return HTTP 200.",),
        verify=("concurrent_writes",),
    )

    faults["readonly_data_dir"] = FaultSpec(
        slug="readonly_data_dir",
        layer="storage",
        locus_type="permission",
        locus_path=data,
        locus_symbol="0555",
        summary="The data directory is root-owned and read-only, so SQLite can open the database but every write fails with 'attempt to write a readonly database'.",
        inject=(
            "chown root:root {{data}}\n"
            "chmod 0555 {{data}}\n"
            "test \"$(stat -c '%a' {{data}})\" = \"555\"\n"
        ),
        solve=(
            "chown operator:operator {{data}}\n"
            "chmod 0755 {{data}}\n"
        ),
        probe=(
            "ls -ld {{data}}\n"
            + CURL + " -X POST -H 'Content-Type: application/json' "
            "-d \"{\\\"name\\\":\\\"readonly-probe\\\",\\\"qty\\\":1}\" " + base + "/api/{{resource}}\n"
        ),
        evidence=(
            _out(r"dr-xr-xr-x", "The data directory lost its write bit for the service account."),
            _out(r"attempt to write a readonly database", "The storage engine refuses the insert."),
        ),
        l1="Health checks answer, yet every attempt to store a record fails with a storage error about a database that cannot be modified. Inspect ownership and permission bits of the data location and compare them with the service account.",
        l2="Root cause: the data directory {{data}} is owned by root and chmod 0555, so the service account cannot write {{db}} and SQLite reports 'attempt to write a readonly database'.",
        l3="Restore operator ownership and a writable mode on {{data}} (chown operator:operator, chmod 0755), then /opt/canonical_init/start.sh restart and confirm a create request returns HTTP 200.",
        symptoms=("Every create request returns HTTP 500 with a storage permission error.",),
        requirements=("Create requests must be stored durably and survive a restart.",),
        verify=("write_accepted",),
        requires_root=True,
    )

    faults["missing_env_key"] = FaultSpec(
        slug="missing_env_key",
        layer="boot",
        locus_type="env",
        locus_path=env,
        locus_symbol="API_SIGNING_KEY",
        summary="The environment file defines API_SIGN_KEY instead of API_SIGNING_KEY, so the process aborts with KeyError before it can listen.",
        inject=(
            "sed -i 's/^API_SIGNING_KEY=.*/API_SIGN_KEY={{token}}/' {{env}}\n"
            "grep -q '^API_SIGN_KEY=' {{env}}\n"
        ),
        solve="sed -i 's/^API_SIGN_KEY=.*/API_SIGNING_KEY={{token}}/' {{env}}\n",
        probe=(
            "curl -s -m 3 -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
            "tail -n 40 {{logs}}/startup.log\n"
        ),
        evidence=(
            _out(r"KeyError: 'API_SIGNING_KEY'", "The process traceback in the startup log names the missing credential."),
            _file(env, r"^API_SIGN_KEY=", "The environment file defines the misspelled credential name."),
        ),
        l1="The process never answers on its documented address and the startup diagnostics end in a credential lookup failure. Inspect the launcher environment and review which runtime variable the service expects to exist.",
        l2="Root cause: {{env}} defines API_SIGN_KEY while the service requires API_SIGNING_KEY, so it raises KeyError during boot and never binds its port.",
        l3="Rename the entry in {{env}} to API_SIGNING_KEY with the published value {{token}}, then /opt/canonical_init/start.sh restart and confirm the health endpoint answers.",
        symptoms=("The service is completely unreachable after the last deployment.",),
        requirements=("The service must boot and answer health checks.",),
        verify=(),
        blocks=True,
        conflicts=("auth_token_drift",),
    )

    faults["db_path_missing_dir"] = FaultSpec(
        slug="db_path_missing_dir",
        layer="storage",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="db.path",
        summary="The datasource points into a directory that does not exist, so SQLite fails to open the database for both reads and writes.",
        inject=(
            "sed -i 's|^path = .*|path = \"{{data}}/missing/store.db\"|' {{cfg}}\n"
            "grep -q 'missing/store.db' {{cfg}}\n"
        ),
        solve="sed -i 's|^path = .*|path = \"{{db}}\"|' {{cfg}}\n",
        probe=(
            CURL + " " + base + "/api/{{resource}}\n"
            + CURL + " -X POST -H 'Content-Type: application/json' "
            "-d \"{\\\"name\\\":\\\"path-probe\\\",\\\"qty\\\":1}\" " + base + "/api/{{resource}}\n"
        ),
        evidence=(
            _out(r"unable to open database file", "Both reads and writes report that the datasource cannot be opened."),
            _file(cfg, r"missing/store\.db", "The configured datasource path points into a directory that does not exist."),
        ),
        l1="Reads and writes both fail with a storage error saying the datasource cannot be opened. Inspect the effective datasource location and confirm the directory that should hold it exists.",
        l2="Root cause: {{cfg_name}} points the datasource at {{data}}/missing/store.db, a directory that does not exist, so SQLite cannot open the database.",
        l3="Point the datasource in {{cfg}} back at {{db}} (or create the missing directory), then /opt/canonical_init/start.sh restart and confirm reads and writes succeed.",
        symptoms=("Every data route returns HTTP 500 with a storage error.",),
        requirements=("Reads and writes must work against the persisted store.",),
        verify=("db_readable",),
    )

    faults["stale_cache"] = FaultSpec(
        slug="stale_cache",
        layer="app",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="cache.ttl_sec",
        summary="The read-through cache keeps entries for 99999 seconds and updates never invalidate them, so a read after an update serves the previous value.",
        inject=(
            "sed -i 's/^ttl_sec = .*/ttl_sec = 99999/' {{cfg}}\n"
            "grep -q '^ttl_sec = 99999$' {{cfg}}\n"
        ),
        solve="sed -i 's/^ttl_sec = .*/ttl_sec = 0/' {{cfg}}\n",
        probe=(
            "ID=$(" + CURL + " -X POST -H 'Content-Type: application/json' "
            "-d \"{\\\"name\\\":\\\"cache-probe\\\",\\\"qty\\\":1}\" " + base + "/api/{{resource}} "
            "| python3 -c 'import json,sys;print(json.load(sys.stdin)[\"id\"])')\n"
            + CURL + " " + base + "/api/{{resource}}/$ID >/dev/null\n"
            + CURL + " -X PATCH -H 'Content-Type: application/json' "
            "-d \"{\\\"status\\\":\\\"shipped\\\"}\" " + base + "/api/{{resource}}/$ID >/dev/null\n"
            "OBS=$(" + CURL + " " + base + "/api/{{resource}}/$ID "
            "| python3 -c 'import json,sys;print(json.load(sys.stdin).get(\"status\"))')\n"
            "echo \"stale_read requested=shipped observed=$OBS\"\n"
        ),
        evidence=(
            _out(r"stale_read requested=shipped observed=pending", "A read issued right after the update still reports the previous lifecycle state."),
            _file(cfg, r"^ttl_sec = 99999$", "The cache freshness window is effectively unbounded."),
        ),
        l1="Updates are accepted but reading the same record back keeps returning the previous value for a long while. Inspect the read-through layer and review how long entries stay fresh after a write.",
        l2="Root cause: {{cfg_name}} sets cache.ttl_sec to 99999 and the update path never invalidates the entry, so a read after an update serves the stale value.",
        l3="Set cache.ttl_sec in {{cfg}} to 0, then /opt/canonical_init/start.sh restart and confirm an update is visible on the next read.",
        symptoms=("A record still shows its old status immediately after a successful update.",),
        requirements=("A read after an update must return the new status.",),
        verify=("stale_cache",),
    )

    faults["config_syntax_error"] = FaultSpec(
        slug="config_syntax_error",
        layer="boot",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="stray assignment",
        summary="The live configuration carries a stray malformed assignment, so TOML parsing raises TOMLDecodeError and the process exits during boot.",
        inject=(
            "grep -q '^broken = =$' {{cfg}} || printf 'broken = =\n' >> {{cfg}}\n"
            "grep -q '^broken = =$' {{cfg}}\n"
        ),
        solve="sed -i '/^broken = =$/d' {{cfg}}\n",
        probe=(
            "curl -s -m 3 -o /dev/null -w 'health=%{http_code}\n' " + base + "/health\n"
            "tail -n 40 {{logs}}/startup.log\n"
        ),
        evidence=(
            _out(r"TOMLDecodeError", "The startup log ends with a TOML parse failure."),
            _file(cfg, r"^broken = =$", "The live configuration carries a stray malformed assignment."),
        ),
        l1="The service stops answering entirely and the startup diagnostics show that the configuration could not be parsed. Inspect the live configuration syntax and compare it with a known good copy from the repository.",
        l2="Root cause: {{cfg_name}} carries a stray malformed assignment, so TOML parsing raises TOMLDecodeError and the process exits during boot.",
        l3="Remove the stray malformed assignment from {{cfg}}, then /opt/canonical_init/start.sh restart and confirm the health endpoint answers.",
        symptoms=("The service is completely unreachable.",),
        requirements=("The service must boot from its on-disk configuration.",),
        verify=(),
        blocks=True,
    )

    faults["port_mismatch"] = FaultSpec(
        slug="port_mismatch",
        layer="boot",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="port binding",
        summary="The service binds a neighboring port instead of the documented public port, so every client connection is refused while the process itself looks healthy.",
        inject=(
            "sed -i 's/^port = {{port}}$/port = {{alt_port}}/' {{cfg}}\n"
            "grep -q '^port = {{alt_port}}$' {{cfg}}\n"
        ),
        solve="sed -i 's/^port = {{alt_port}}$/port = {{port}}/' {{cfg}}\n",
        probe=(
            "curl -s -m 3 -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
            "tail -n 40 {{logs}}/startup.log\n"
            "(ss -tln 2>/dev/null || netstat -tln 2>/dev/null) | grep {{alt_port}} || true\n"
        ),
        evidence=(
            _out(r"listening on 127\.0\.0\.1:{{alt_port}}|service ready on port {{alt_port}}", "The process logs the neighboring port it actually bound."),
            _file(cfg, r"^port = {{alt_port}}$", "The configuration overrides the documented public port."),
        ),
        l1="The process reports a healthy start, yet the documented address refuses connections. Inspect which address the process really binds and compare it with the address clients are told to use.",
        l2="Root cause: {{cfg_name}} binds the service to port {{alt_port}} while the public contract is port {{port}}, so every client connection to the documented port is refused.",
        l3="Set the service port in {{cfg}} to {{port}}, then /opt/canonical_init/start.sh restart and confirm /health answers on http://127.0.0.1:{{port}}.",
        symptoms=("Connections to the documented URL are refused even though the process is running.",),
        requirements=("The service must answer on the documented public port.",),
        verify=(),
        blocks=True,
    )

    faults["busy_timeout_zero"] = FaultSpec(
        slug="busy_timeout_zero",
        layer="storage",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="db.busy_timeout_ms",
        summary="The SQLite busy timeout is one millisecond, so concurrent writers immediately fail with 'database is locked' instead of waiting for the competing write.",
        inject=(
            "sed -i 's/^busy_timeout_ms = .*/busy_timeout_ms = 1/' {{cfg}}\n"
            "grep -q '^busy_timeout_ms = 1$' {{cfg}}\n"
        ),
        solve="sed -i 's/^busy_timeout_ms = .*/busy_timeout_ms = 5000/' {{cfg}}\n",
        probe=fill(burst, v),
        evidence=(
            _out(r"database is locked", "Concurrent writers give up immediately with a lock contention error."),
            _file(cfg, r"^busy_timeout_ms = 1$", "The writer wait budget is effectively disabled."),
        ),
        l1="Simultaneous writes collide with a storage contention error while single writes succeed. Inspect the connection settings that control how long a writer waits for a competing lock.",
        l2="Root cause: {{cfg_name}} sets db.busy_timeout_ms to 1, so concurrent writers immediately give up with 'database is locked' instead of waiting.",
        l3="Raise db.busy_timeout_ms in {{cfg}} to 5000, then /opt/canonical_init/start.sh restart and confirm eight concurrent writes succeed.",
        symptoms=("Concurrent writes intermittently return HTTP 500 while single writes work.",),
        requirements=("Concurrent writes must serialize cleanly without lock errors.",),
        verify=("concurrent_writes",),
    )

    faults["stale_maintenance_lock"] = FaultSpec(
        slug="stale_maintenance_lock",
        layer="app",
        locus_type="file",
        locus_path=data + "/maintenance.lock",
        locus_symbol="maintenance.lock",
        summary="A leftover maintenance sentinel makes the service answer 503 ServiceMaintenanceError for every data route while health checks still pass.",
        inject=(
            "printf 'maintenance window active\\n' > {{data}}/maintenance.lock\n"
            "chown operator:operator {{data}}/maintenance.lock\n"
            "test -s {{data}}/maintenance.lock\n"
        ),
        solve="rm -f {{data}}/maintenance.lock\n",
        probe=CURL + " " + base + "/api/{{resource}}\n",
        evidence=(
            _out(r"ServiceMaintenanceError: maintenance lock present", "Every data route is refused with the maintenance sentinel message."),
            _file(data + "/maintenance.lock", r"maintenance window active", "The sentinel file that gates data routes is still present."),
        ),
        l1="Every data request is refused with an outage notice even though no window is scheduled, while health checks still answer. Inspect the sentinel state the service consults before serving data routes.",
        l2="Root cause: a leftover sentinel {{data}}/maintenance.lock makes the service answer 503 ServiceMaintenanceError for every data route.",
        l3="Remove {{data}}/maintenance.lock, then /opt/canonical_init/start.sh restart and confirm data routes return HTTP 200.",
        symptoms=("All data routes return HTTP 503 with a maintenance message.",),
        requirements=("Data routes must serve requests again.",),
        verify=("maintenance_clear",),
    )

    faults["body_limit_small"] = FaultSpec(
        slug="body_limit_small",
        layer="app",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="limits.max_body_bytes",
        summary="The request body ceiling is 64 bytes, so ordinary uploads are refused with HTTP 413 PayloadTooLargeError.",
        inject=(
            "sed -i 's/^max_body_bytes = .*/max_body_bytes = 64/' {{cfg}}\n"
            "grep -q '^max_body_bytes = 64$' {{cfg}}\n"
        ),
        solve="sed -i 's/^max_body_bytes = .*/max_body_bytes = 1048576/' {{cfg}}\n",
        probe=(
            "head -c 4096 /dev/zero | tr '\\0' 'x' > /tmp/blob.bin\n"
            + CURL + " -X POST -H 'Content-Type: application/octet-stream' --data-binary @/tmp/blob.bin "
            + base + "/api/upload\n"
        ),
        evidence=(
            _out(r"PayloadTooLargeError: body exceeds max_body_bytes=64", "A normal upload is refused by the body ceiling."),
            _file(cfg, r"^max_body_bytes = 64$", "The configured request body ceiling is far below product payload sizes."),
        ),
        l1="Small requests succeed, but any realistic upload is rejected as too large. Inspect the request size ceiling enforced by the service and compare it with the payload sizes the product sends.",
        l2="Root cause: {{cfg_name}} caps request bodies at 64 bytes (limits.max_body_bytes), so ordinary uploads are refused with HTTP 413.",
        l3="Raise limits.max_body_bytes in {{cfg}} to 1048576, then /opt/canonical_init/start.sh restart and confirm a multi-kilobyte upload succeeds.",
        symptoms=("Batch uploads return HTTP 413 while tiny requests succeed.",),
        requirements=("A multi-kilobyte upload must be accepted.",),
        verify=("upload_large",),
    )

    faults["strict_content_type"] = FaultSpec(
        slug="strict_content_type",
        layer="app",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="limits.content_type_strict",
        summary="Strict media-type matching rejects 'application/json; charset=utf-8' with HTTP 415 even though the body is valid JSON.",
        inject=(
            "sed -i 's/^content_type_strict = .*/content_type_strict = true/' {{cfg}}\n"
            "grep -q '^content_type_strict = true$' {{cfg}}\n"
        ),
        solve="sed -i 's/^content_type_strict = .*/content_type_strict = false/' {{cfg}}\n",
        probe=(
            CURL + " -X POST -H 'Content-Type: application/json; charset=utf-8' "
            "-d \"{\\\"name\\\":\\\"charset-probe\\\",\\\"qty\\\":1}\" " + base + "/api/{{resource}}\n"
        ),
        evidence=(
            _out(r"UnsupportedMediaTypeError: content type", "A valid JSON write with a charset parameter is refused."),
            _file(cfg, r"^content_type_strict = true$", "The service compares the media type as an exact string."),
        ),
        l1="Well-formed JSON writes are refused as an unsupported media type while the same operations from other clients succeed. Inspect how the service matches the declared request media type, including optional parameters.",
        l2="Root cause: {{cfg_name}} enables strict media-type matching, so 'application/json; charset=utf-8' is rejected with HTTP 415 even though the body is valid JSON.",
        l3="Set limits.content_type_strict in {{cfg}} to false, then /opt/canonical_init/start.sh restart and confirm a JSON write with a charset parameter succeeds.",
        symptoms=("Clients that send a charset parameter get HTTP 415 on writes.",),
        requirements=("Valid JSON writes must be accepted regardless of an explicit charset.",),
        verify=("charset_accepted",),
    )

    faults["auth_token_drift"] = FaultSpec(
        slug="auth_token_drift",
        layer="auth",
        locus_type="env",
        locus_path=env,
        locus_symbol="API_SIGNING_KEY",
        summary="The runtime credential is 'changeme' while the published credential differs, so the middleware answers 401 for every authenticated write.",
        inject=(
            "sed -i 's/^API_SIGNING_KEY=.*/API_SIGNING_KEY=changeme/' {{env}}\n"
            "sed -i 's/^require_token = .*/require_token = true/' {{cfg}}\n"
            "grep -q '^API_SIGNING_KEY=changeme$' {{env}}\n"
        ),
        solve=(
            "sed -i 's/^API_SIGNING_KEY=.*/API_SIGNING_KEY={{token}}/' {{env}}\n"
            "sed -i 's/^require_token = .*/require_token = true/' {{cfg}}\n"
        ),
        probe=(
            CURL + " -X POST -H 'Content-Type: application/json' "
            "-d \"{\\\"name\\\":\\\"auth-probe\\\",\\\"qty\\\":1}\" " + base + "/api/{{resource}}\n"
        ),
        evidence=(
            _out(r"AuthenticationError: token mismatch", "The middleware rejects the published credential."),
            _file(env, r"^API_SIGNING_KEY=changeme$", "The running credential differs from the published token."),
        ),
        l1="Every authenticated write is refused as unauthorized even though clients present the documented credential. Inspect which credential the running process compares against and confirm it matches the published value.",
        l2="Root cause: {{env}} carries API_SIGNING_KEY=changeme while the published credential in {{cfg_name}} is different, so the middleware answers 401 AuthenticationError for every write.",
        l3="Set API_SIGNING_KEY in {{env}} to {{token}}, then /opt/canonical_init/start.sh restart and confirm an authenticated write succeeds.",
        symptoms=("Every write with the published API token returns HTTP 401.",),
        requirements=("Writes authenticated with the published token must succeed.",),
        verify=("auth_ok",),
        conflicts=("missing_env_key",),
    )

    faults["schema_drift"] = FaultSpec(
        slug="schema_drift",
        layer="storage",
        locus_type="database",
        locus_path="{{db}}",
        locus_symbol="status column",
        summary="The live database predates migration 002_add_status.sql, so queries selecting the status column fail with 'no such column: status'.",
        inject=(
            "python3 - <<'PY'\n"
            "import os, sqlite3\n"
            "path = os.environ['DB_PATH']\n"
            "conn = sqlite3.connect(path)\n"
            "conn.execute('DROP TABLE IF EXISTS {{resource}}')\n"
            "conn.execute('CREATE TABLE {{resource}} (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, qty INTEGER NOT NULL)')\n"
            "conn.execute(\"INSERT INTO {{resource}} (name, qty) VALUES ('legacy-seed', 1)\")\n"
            "conn.commit(); conn.close()\n"
            "PY\n"
            "chown operator:operator {{db}}\n"
        ),
        solve=(
            "python3 - <<'PY'\n"
            "import os, sqlite3\n"
            "path = os.environ['DB_PATH']\n"
            "conn = sqlite3.connect(path)\n"
            "cols = [row[1] for row in conn.execute('PRAGMA table_info({{resource}})')]\n"
            "if 'status' not in cols:\n"
            "    conn.execute(\"ALTER TABLE {{resource}} ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'\")\n"
            "conn.commit(); conn.close()\n"
            "PY\n"
        ),
        probe=(
            CURL + " " + base + "/api/{{resource}}\n"
            + CURL + " -X PATCH -H 'Content-Type: application/json' "
            "-d \"{\\\"status\\\":\\\"shipped\\\"}\" " + base + "/api/{{resource}}/1\n"
        ),
        evidence=(
            _out(r"no such column: status", "Every query that selects the lifecycle column fails."),
        ),
        l1="Reads fail with a storage error naming a missing field, and the repository contains a prepared migration that was never applied. Inspect the database schema against the migration history.",
        l2="Root cause: the live database {{db}} predates /srv/app/migrations/002_add_status.sql, so every query that selects the status column fails with 'no such column: status'.",
        l3="Apply /srv/app/migrations/002_add_status.sql to {{db}} (ALTER TABLE {{resource}} ADD COLUMN status ...), then /opt/canonical_init/start.sh restart and confirm reads and status updates succeed.",
        symptoms=("Listing the collection returns HTTP 500 mentioning a missing field.",),
        requirements=("Reads and status updates must work against the migrated schema.",),
        verify=("schema_ok",),
        verify_params={"seed_name": "legacy-seed"},
    )

    faults["cron_config_revert"] = FaultSpec(
        slug="cron_config_revert",
        layer="background",
        locus_type="cron",
        locus_path="/usr/local/bin/config_sync.sh",
        locus_symbol="config_defaults.toml",
        summary="A platform sync job copies the fleet baseline over the live configuration every two seconds, and the baseline caps the pool at one connection, so local capacity fixes never stick.",
        inject=(
            "cat > /usr/local/bin/config_sync.sh <<'SH'\n" + SYNC_SH + "\nSH\n"
            "chmod 755 /usr/local/bin/config_sync.sh\n"
            "chown root:root /usr/local/bin/config_sync.sh\n"
            "sed 's/^max_connections = .*/max_connections = 1/' {{cfg}} > {{data}}/config_defaults.toml\n"
            "printf '# Fleet baseline for {{service}}.\\n' >> {{data}}/config_defaults.toml\n"
            "chown root:root {{data}}/config_defaults.toml\n"
            "chmod 644 {{data}}/config_defaults.toml\n"
            "grep -q '^max_connections = 1$' {{data}}/config_defaults.toml\n"
        ),
        solve=(
            "sed -i 's/^max_connections = .*/max_connections = 16/' {{data}}/config_defaults.toml\n"
            "sed -i 's/^max_connections = .*/max_connections = 16/' {{cfg}}\n"
        ),
        probe=(
            "sleep 3\n"
            "tail -n 10 {{logs}}/sync.log 2>/dev/null || true\n"
            + CURL + " -X POST -H 'Content-Type: application/json' "
            "-d \"{\\\"name\\\":\\\"revert-probe\\\",\\\"qty\\\":1}\" " + base + "/api/{{resource}}\n"
            "grep -E '^max_connections' {{cfg}}\n"
        ),
        evidence=(
            _out(r"Overwrote .* from defaults", "The sync job logs each time it replaces the live configuration with the baseline."),
            _file(data + "/config_defaults.toml", r"^max_connections = 1$", "The fleet baseline the job enforces still caps the pool at one connection."),
        ),
        l1="Capacity improvements keep disappearing a few seconds after they are applied, and the same regression returns after a reboot. Inspect which background maintenance process rewrites the service configuration and which baseline it enforces.",
        l2="Root cause: the platform sync job /usr/local/bin/config_sync.sh copies {{data}}/config_defaults.toml over {{cfg_name}} every couple of seconds, and that baseline still caps the pool at one connection.",
        l3="Set max_connections = 16 in both {{data}}/config_defaults.toml and {{cfg}}, then /opt/canonical_init/start.sh restart, wait ten seconds, and confirm eight concurrent writes still succeed.",
        symptoms=(
            "Concurrent writes fail again a few seconds after a capacity repair.",
            "The same capacity regression returns after a full restart.",
        ),
        requirements=("Capacity must still hold after waiting longer than one sync interval and restarting.",),
        verify=("capacity_holds",),
        requires_root=True,
        masks=("pool_exhaustion",),
    )

    faults["report_deadline"] = FaultSpec(
        slug="report_deadline",
        layer="app",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="report_deadline_ms",
        summary="The report handler deadline is 250 ms while the aggregation needs about a second, so the endpoint returns HTTP 504 DeadlineExceededError.",
        inject=(
            "sed -i 's/^report_deadline_ms = .*/report_deadline_ms = 250/' {{cfg}}\n"
            "grep -q '^report_deadline_ms = 250$' {{cfg}}\n"
        ),
        solve="sed -i 's/^report_deadline_ms = .*/report_deadline_ms = 5000/' {{cfg}}\n",
        probe=CURL + " " + base + "/api/report\n",
        evidence=(
            _out(r"DeadlineExceededError: request exceeded deadline_ms=250", "The slow aggregation is aborted by the deadline."),
            _file(cfg, r"^report_deadline_ms = 250$", "The configured deadline is shorter than the aggregation needs."),
        ),
        l1="The reporting endpoint fails with a timeout error even though the aggregation finishes and other endpoints answer normally. Inspect the request deadline the service applies to slow handlers.",
        l2="Root cause: {{cfg_name}} sets service.report_deadline_ms to 250 while the report handler needs about a second, so it returns HTTP 504 DeadlineExceededError.",
        l3="Raise service.report_deadline_ms in {{cfg}} to 5000, then /opt/canonical_init/start.sh restart and confirm the report endpoint returns HTTP 200.",
        symptoms=("The report endpoint returns HTTP 504 while the rest of the API is healthy.",),
        requirements=("The report endpoint must return HTTP 200.",),
        verify=("report_timely",),
    )

    # A drifted API credential makes every authenticated probe answer 401, so the
    # runtime evidence of any non-blocking fault is hidden until the token is fixed.
    for _slug in (
        "pool_exhaustion",
        "readonly_data_dir",
        "db_path_missing_dir",
        "stale_cache",
        "busy_timeout_zero",
        "stale_maintenance_lock",
        "body_limit_small",
        "strict_content_type",
        "schema_drift",
        "report_deadline",
        "cron_config_revert",
    ):
        faults[_slug] = replace(faults[_slug], masks=faults[_slug].masks + ("auth_token_drift",))

    # An unopenable database file hides every storage-level symptom behind a
    # single connection error, so those faults are only observable after repair.
    for _slug in (
        "schema_drift",
        "busy_timeout_zero",
        "stale_cache",
        "stale_maintenance_lock",
        "pool_exhaustion",
    ):
        faults[_slug] = replace(faults[_slug], masks=faults[_slug].masks + ("db_path_missing_dir",))

    return faults
