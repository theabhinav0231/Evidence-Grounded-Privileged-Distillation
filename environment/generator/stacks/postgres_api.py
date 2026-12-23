"""Stack 4: postgres_api - local PostgreSQL cluster + psql-backed Python API."""

from __future__ import annotations

from dataclasses import replace

from ..render import fill, skin_vars
from ..types import CheatSpec, DomainSkin, EvidenceSpec, FaultSpec, FileSpec

STACK_ID = "postgres_api"
SHORT = "postgres"
BASE_IMAGE = "alpine:3.21"
PACKAGES = ("postgresql17", "postgresql17-client", "python3", "curl", "bash", "procps", "util-linux")
SHAPE_PLAN = {"one": 13, "indep2": 6, "chain2": 9, "chain3": 12}
ID_PLAN = {"one": 2, "indep2": 2, "chain2": 1, "chain3": 1}
DIRS = ("/srv/app", "/srv/app/migrations", "/opt/canonical_init", "/tmp", "/var/log", "/var/lib",
        "/usr/local/bin")
PROTECTED = ("/usr/libexec/postgresql17/postgres", "/usr/libexec/postgresql17/psql", "/usr/bin/python3",
             "/bin/sh")

SKINS = (
    DomainSkin(
        key="orders", service="orders-store", domain="orders", resource="orders", resource_one="order",
        public_port=8112, backend_port=5433, config_path="/var/lib/orders/pgdata/postgresql.conf",
        env_path="/etc/orders/app.env", data_dir="/var/lib/orders", db_path="/var/lib/orders/pgdata",
        log_dir="/var/log/orders", static_dir="/srv/app/migrations",
        extra={"token": "ops-live-orders-4f2c", "dbname": "orders_db", "pguser": "app", "pgsuper": "dba"},
        decoys=("currency table refresh skipped: rates feed unreachable, cached values in use",
                "deprecated v1 webhook mapping retained for old partners"),
    ),
    DomainSkin(
        key="billing", service="billing-store", domain="billing", resource="invoices", resource_one="invoice",
        public_port=8114, backend_port=5433, config_path="/var/lib/billing/pgdata/postgresql.conf",
        env_path="/etc/billing/app.env", data_dir="/var/lib/billing", db_path="/var/lib/billing/pgdata",
        log_dir="/var/log/billing", static_dir="/srv/app/migrations",
        extra={"token": "ops-live-billing-8b71", "dbname": "billing_db", "pguser": "app", "pgsuper": "dba"},
        decoys=("tax engine dry-run skipped: sandbox credentials expired",
                "invoice renderer cache empty on first boot"),
    ),
    DomainSkin(
        key="ledger", service="ledger-store", domain="ledger", resource="entries", resource_one="entry",
        public_port=8116, backend_port=5433, config_path="/var/lib/ledger/pgdata/postgresql.conf",
        env_path="/etc/ledger/app.env", data_dir="/var/lib/ledger", db_path="/var/lib/ledger/pgdata",
        log_dir="/var/log/ledger", static_dir="/srv/app/migrations",
        extra={"token": "ops-live-ledger-2d95", "dbname": "ledger_db", "pguser": "app", "pgsuper": "dba"},
        decoys=("replica lag monitor idle on a single-node deployment",
                "archival exporter disabled until object storage is provisioned"),
    ),
    DomainSkin(
        key="inventory", service="inventory-store", domain="inventory", resource="items", resource_one="item",
        public_port=8118, backend_port=5433, config_path="/var/lib/inventory/pgdata/postgresql.conf",
        env_path="/etc/inventory/app.env", data_dir="/var/lib/inventory", db_path="/var/lib/inventory/pgdata",
        log_dir="/var/log/inventory", static_dir="/srv/app/migrations",
        extra={"token": "ops-live-inventory-6e30", "dbname": "inventory_db", "pguser": "app", "pgsuper": "dba"},
        decoys=("cache warmup skipped: optional telemetry sink not configured",
                "legacy client header ignored by policy"),
    ),
    DomainSkin(
        key="tickets", service="tickets-store", domain="tickets", resource="tickets", resource_one="ticket",
        public_port=8120, backend_port=5433, config_path="/var/lib/tickets/pgdata/postgresql.conf",
        env_path="/etc/tickets/app.env", data_dir="/var/lib/tickets", db_path="/var/lib/tickets/pgdata",
        log_dir="/var/log/tickets", static_dir="/srv/app/migrations",
        extra={"token": "ops-live-tickets-1c47", "dbname": "tickets_db", "pguser": "app", "pgsuper": "dba"},
        decoys=("attachment scanner queue empty; workers idle",
                "search index refresh deferred to the maintenance window"),
    ),
    DomainSkin(
        key="shipments", service="shipments-store", domain="shipments", resource="shipments",
        resource_one="shipment", public_port=8122, backend_port=5433,
        config_path="/var/lib/shipments/pgdata/postgresql.conf", env_path="/etc/shipments/app.env",
        data_dir="/var/lib/shipments", db_path="/var/lib/shipments/pgdata", log_dir="/var/log/shipments",
        static_dir="/srv/app/migrations",
        extra={"token": "ops-live-shipments-9a08", "dbname": "shipments_db", "pguser": "app", "pgsuper": "dba"},
        decoys=("carrier rate cache primed from yesterday's snapshot",
                "delivery retry sweeper idle: no failed handoffs"),
    ),
)

API_PY = '''#!/usr/bin/env python3
"""{{service}}: JSON API over the local PostgreSQL cluster."""

import json
import logging
import os
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PORT = int(os.environ["API_PORT"])
TOKEN = os.environ["API_TOKEN"]
LOG_DIR = Path(os.environ["LOG_DIR"])
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(filename=str(LOG_DIR / "service.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger("{{service}}")
PSQL = ["psql", "-X", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1",
        "-h", os.environ["PG_HOST"], "-p", os.environ["PG_PORT"],
        "-U", os.environ["PG_USER"], "-d", os.environ["PG_DATABASE"]]
PENV = dict(os.environ, PGPASSWORD=os.environ["PG_PASSWORD"], PGCONNECT_TIMEOUT="2", LC_ALL="C")

HEALTH_SQL = ("SELECT json_build_object('records', count(*), 'columns', "
              "(SELECT count(*) FROM information_schema.columns "
              "WHERE table_schema = 'public' AND table_name = '{{resource}}')) FROM {{resource}};")
LIST_SQL = ("SELECT COALESCE(json_agg(json_build_object('id', id, 'name', name, 'qty', qty) "
            "ORDER BY id), '[]'::json) FROM {{resource}};")
REPORT_SQL = ("SELECT json_build_object('records', (SELECT count(*) FROM {{resource}}), "
              "'checksum', (SELECT sum(g) FROM generate_series(1, 2000000) AS g));")
STATS_SQL = ("SELECT json_build_object('service', '{{service}}', 'records', count(*)) FROM {{resource}};")
INSERT_SQL = ("INSERT INTO {{resource}} (name, qty) VALUES (:'nm', :'qty'::int) "
              "RETURNING json_build_object('id', id, 'name', name, 'qty', qty);")


class SqlError(RuntimeError):
    pass


def _run(command, stdin_text=None, timeout=20):
    try:
        proc = subprocess.run(command, input=stdin_text, capture_output=True, text=True,
                              timeout=timeout, env=PENV,
                              stdin=None if stdin_text is not None else subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise SqlError("QueryTimeoutError: storage did not answer within %ss" % timeout)
    if proc.returncode != 0:
        lines = [line.strip() for line in (proc.stderr or proc.stdout).splitlines() if line.strip()]
        picked = [line for line in lines if "ERROR:" in line or "FATAL:" in line]
        raise SqlError(picked[0] if picked else (lines[-1] if lines else "SqlError: psql failed"))
    return proc.stdout.strip()


def query(statement):
    return _run(PSQL + ["-c", statement])


def write_row(name, qty):
    return _run(PSQL + ["-v", "nm=" + name, "-v", "qty=" + str(qty), "-f", "-"], stdin_text=INSERT_SQL)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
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

    def _fail(self, exc, code=500):
        LOG.warning("%s: %s", type(exc).__name__, exc)
        self._send(code, {"error": str(exc)})

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            try:
                payload = json.loads(query(HEALTH_SQL))
            except SqlError as exc:
                return self._fail(exc, 503)
            return self._send(200, {"status": "ok", "service": "{{service}}",
                                    "records": payload["records"], "columns": payload["columns"]})
        if path == "/api/{{resource}}":
            try:
                rows = json.loads(query(LIST_SQL))
            except SqlError as exc:
                return self._fail(exc)
            return self._send(200, {"{{resource}}": rows})
        if path == "/api/report":
            try:
                return self._send(200, json.loads(query(REPORT_SQL)))
            except SqlError as exc:
                return self._fail(exc, 503)
        if path == "/admin/stats":
            if self.headers.get("X-Api-Token", "") != TOKEN:
                LOG.warning("AuthenticationError: invalid API token")
                return self._send(401, {"error": "AuthenticationError: invalid API token"})
            try:
                return self._send(200, json.loads(query(STATS_SQL)))
            except SqlError as exc:
                return self._fail(exc)
        prefix = "/api/{{resource}}/"
        if path.startswith(prefix):
            try:
                record_id = int(path[len(prefix):])
            except ValueError:
                return self._send(404, {"error": "NotFoundError: no such {{resource_one}}"})
            try:
                row = query("SELECT json_build_object('id', id, 'name', name, 'qty', qty) "
                            "FROM {{resource}} WHERE id = %d;" % record_id)
            except SqlError as exc:
                return self._fail(exc)
            if not row:
                return self._send(404, {"error": "NotFoundError: no such {{resource_one}}"})
            return self._send(200, json.loads(row))
        return self._send(404, {"error": "NotFoundError: unknown route"})

    def do_POST(self):
        if urlparse(self.path).path != "/api/{{resource}}":
            return self._send(404, {"error": "NotFoundError: unknown route"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            qty = int(payload.get("qty", 1))
        except (ValueError, TypeError):
            return self._send(400, {"error": "BadRequestError: body needs name and qty"})
        try:
            row = write_row(str(payload.get("name", "")), qty)
        except SqlError as exc:
            return self._fail(exc)
        return self._send(200, json.loads(row))


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    LOG.info("listening on 127.0.0.1:%d", PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
'''

APP_ENV = """# Runtime configuration for {{service}}. Sourced by the canonical launcher.
API_PORT={{port}}
API_TOKEN={{token}}
PG_HOST=127.0.0.1
PG_PORT={{backend_port}}
PG_USER={{pguser}}
PG_PASSWORD={{token}}
PG_DATABASE={{dbname}}
LOG_DIR={{logs}}
"""

PG_HBA = """# TYPE  DATABASE        USER            ADDRESS                 METHOD
local   all             all                                     trust
host    all             all             127.0.0.1/32            scram-sha-256
"""

ROLES_SQL = """-- API role and application database, created once during the image build.
CREATE ROLE {{pguser}} LOGIN PASSWORD '{{token}}';
CREATE DATABASE {{dbname}} OWNER {{pgsuper}};
"""

SCHEMA_SQL = """-- {{service}} schema: applied by the canonical bootstrap.
CREATE TABLE IF NOT EXISTS {{resource}} (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    qty INTEGER NOT NULL
);
GRANT SELECT, INSERT, UPDATE, DELETE ON {{resource}} TO {{pguser}};
GRANT USAGE, SELECT ON SEQUENCE {{resource}}_id_seq TO {{pguser}};
INSERT INTO {{resource}} (name, qty)
    SELECT 'schema-seed', 1 WHERE NOT EXISTS (SELECT 1 FROM {{resource}} WHERE name = 'schema-seed');
"""

PG_EXTRA_CONF = """# Cluster settings applied after initdb by the image build.
port = {{backend_port}}
listen_addresses = '127.0.0.1'
unix_socket_directories = '/tmp'
max_connections = 32
superuser_reserved_connections = 3
reserved_connections = 3
shared_buffers = 32MB
statement_timeout = 10000
default_transaction_read_only = off
search_path = 'public'
log_min_messages = warning
"""

README_MD = """# {{service}}

Inventory-style JSON API in front of a local PostgreSQL cluster. The API shell
out to `psql`; there is no Python database driver in this image.

- Public listener: `http://127.0.0.1:{{port}}`
- Cluster: `{{db}}`, TCP `127.0.0.1:{{backend_port}}`, Unix socket `/tmp`
- Database `{{dbname}}`, API role `{{pguser}}` (password `{{token}}`), admin role `{{pgsuper}}`
- Table `{{resource}}` with columns `id`, `name`, `qty`; migration in `/srv/app/migrations/001_init.sql`
- Routes: `/health`, `/api/{{resource}}` (GET/POST), `/api/{{resource}}/<id>`,
  `/api/report`, `/admin/stats` (needs `X-Api-Token`)
- Logs: `{{logs}}/startup.log`, `{{logs}}/postgres.log`, `{{logs}}/service.log`
- Cluster administration uses the Unix socket: `psql -h /tmp -p {{backend_port}} -U {{pgsuper}}`
- Canonical launcher: `/opt/canonical_init/start.sh` (start | stop | restart)
"""

START_SH = '''#!/bin/sh
# Trusted canonical launcher: PostgreSQL cluster + {{service}} API.
set -uo pipefail

PGBIN=/usr/libexec/postgresql17
PGDATA={{db}}
ENVFILE={{env}}
APP=/srv/app/api.py
STARTUP={{logs}}/startup.log
PGLOG={{logs}}/postgres.log
SERVICELOG={{logs}}/service.log
SYNCLOG={{logs}}/sync.log
LAUNCH_LOCK=/tmp/{{key}}-launch.lock
SYNC=/usr/local/bin/hba_sync.sh

mkdir -p {{logs}} {{data}} 2>/dev/null || true
: >"$STARTUP" 2>/dev/null || true

log() { printf '%s start.sh: %s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$STARTUP"; }

RUNAS=""
if [ "$(id -u)" = "0" ]; then
  RUNAS="setpriv --reuid=operator --regid=operator --init-groups"
fi

# Serialize concurrent launcher invocations (boot command vs. external restart).
if [ "${LAUNCH_LOCKED:-}" != "1" ] && command -v flock >/dev/null 2>&1; then
  LAUNCH_LOCKED=1
  export LAUNCH_LOCKED
  flock -o "$LAUNCH_LOCK" "$0" "$@"
  exit $?
fi

postmaster_running() {
  [ -f "$PGDATA/postmaster.pid" ] || return 1
  pid=$(head -n 1 "$PGDATA/postmaster.pid" 2>/dev/null) || return 1
  case "$pid" in ''|*[!0-9]*) return 1 ;; esac
  [ "$(cat /proc/"$pid"/comm 2>/dev/null)" = "postgres" ]
}

stop_srv() {
  pkill -f "/srv/app/api.py" 2>/dev/null || true
  pkill -9 -f "/srv/app/api.py" 2>/dev/null || true
  pkill -f "hba_sync.sh" 2>/dev/null || true
  if postmaster_running; then
    $RUNAS "$PGBIN/pg_ctl" -D "$PGDATA" -m fast -w -t 20 stop >>"$STARTUP" 2>&1 || true
  fi
  sleep 0.2
}

start_srv() {
  : >"$STARTUP" 2>/dev/null || true
  : >"$PGLOG" 2>/dev/null || true
  : >"$SERVICELOG" 2>/dev/null || true
  : >"$SYNCLOG" 2>/dev/null || true
  if [ "$(id -u)" = "0" ]; then
    chown operator:operator "$STARTUP" "$PGLOG" "$SERVICELOG" "$SYNCLOG" 2>/dev/null || true
  fi
  set -a
  if [ -f "$ENVFILE" ]; then . "$ENVFILE"; fi
  set +a
  if ! postmaster_running; then
    rm -f "/tmp/.s.PGSQL.{{backend_port}}.lock" 2>/dev/null || true
  fi
  $RUNAS "$PGBIN/postgres" -D "$PGDATA" < /dev/null >>"$PGLOG" 2>&1 &
  for _ in $(seq 1 80); do
    if $RUNAS "$PGBIN/pg_isready" -h 127.0.0.1 -p {{backend_port}} -q >/dev/null 2>&1; then break; fi
    sleep 0.25
  done
  ( cd /srv/app 2>/dev/null && exec $RUNAS python3 "$APP" ) >>"$STARTUP" 2>&1 &
  if [ -x "$SYNC" ]; then
    "$SYNC" >>"$SYNCLOG" 2>&1 &
  fi
  for _ in $(seq 1 60); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "http://127.0.0.1:{{port}}/health" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      log "service ready on port {{port}}"
      return 0
    fi
    sleep 0.25
  done
  log "service not ready on port {{port}} (health=$code)"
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
# Platform access-policy sync: keep the live rules identical to the fleet snapshot.
set -u
LIVE={{db}}/pg_hba.conf
SNAPSHOT={{data}}/pg_hba.defaults
LOG={{logs}}/sync.log
while true; do
  if [ -f "$SNAPSHOT" ] && ! cmp -s "$LIVE" "$SNAPSHOT"; then
    cp -f "$SNAPSHOT" "$LIVE" 2>/dev/null && printf '%s sync: Overwrote %s from defaults\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$LIVE" >>"$LOG"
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
    subprocess.run([START, "restart"], check=False, timeout=60)


def http(method, path, payload=None, headers=None, timeout=10.0):
    body = None
    hdrs = {"X-Api-Token": TOKEN}
    if payload is not None:
        body = json.dumps(payload).encode()
        hdrs["Content-Type"] = "application/json"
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


def wait_healthy(timeout=8.0):
    """PostgreSQL recovery can lag the launcher; poll before grading."""
    deadline = time.time() + timeout
    last = (0, "")
    while time.time() < deadline:
        try:
            status, body = http("GET", "/health", timeout=3.0)
        except Exception as exc:
            last = (0, str(exc))
        else:
            if status == 200:
                return
            last = (status, body[:200])
        time.sleep(0.5)
    raise AssertionError("GET /health never became ready -> %s %s" % last)


def check_health():
    status, body = http("GET", "/health")
    assert status == 200, "GET /health -> %s %s" % (status, body[:200])
    data = payload(body)
    assert data.get("status") == "ok", "health payload %s" % body[:200]
    assert int(data.get("columns", 0)) >= 3, "health reports an incomplete schema: %s" % body[:200]


def check_persistence():
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and SEED in body, "pre-existing record %r is gone (%s)" % (SEED, status)
    name = "probe-" + uuid.uuid4().hex[:10]
    create(name)
    restart_stack()
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and name in body, "record lost after the first restart (%s)" % status
    restart_stack()
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and name in body and SEED in body, "record lost after the second restart (%s)" % status


def check_negative_probe():
    status, body = http("GET", "/api/" + RESOURCE + "/" + uuid.uuid4().hex)
    assert status == 404, "random identifier must be a not-found, got %s %s" % (status, body[:160])
    status, body = http("GET", "/api/missing-" + uuid.uuid4().hex)
    assert status == 404, "unknown route must be a not-found, got %s %s" % (status, body[:160])


def check_query_ok():
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200, "GET /api/%s -> %s %s" % (RESOURCE, status, body[:200])
    assert isinstance(payload(body).get(RESOURCE), list), "listing payload %s" % body[:200]


def check_write_ok():
    name = "write-" + uuid.uuid4().hex[:10]
    create(name)
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and name in body, "write was not visible afterwards (%s)" % status


def check_auth_ok():
    status, body = http("GET", "/admin/stats")
    assert status == 200, "GET /admin/stats with the published token -> %s %s" % (status, body[:200])
    assert "records" in payload(body), "admin payload %s" % body[:200]
    status, body = http("GET", "/admin/stats", headers={"X-Api-Token": "wrong-" + uuid.uuid4().hex})
    assert status == 401, "admin must reject a wrong token, got %s %s" % (status, body[:160])


def check_timeout_ok():
    started = time.time()
    status, body = http("GET", "/api/report", timeout=10)
    assert status == 200, "GET /api/report -> %s %s" % (status, body[:200])
    assert "checksum" in payload(body), "report payload %s" % body[:200]
    assert time.time() - started < 8, "report took too long"


def check_migration_ok():
    status, body = http("GET", "/health")
    assert status == 200, "GET /health -> %s %s" % (status, body[:200])
    assert int(payload(body).get("columns", 0)) >= 3, "expected the full table shape: %s" % body[:200]
    row = create("migration-" + uuid.uuid4().hex[:8])
    assert isinstance(row.get("id"), int), "insert did not return a stored identifier: %s" % row


def check_capacity_holds():
    def attempt(index):
        return http("POST", "/api/" + RESOURCE, {"name": "load-%s-%d" % (uuid.uuid4().hex[:6], index),
                                                 "qty": 1})[0]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(attempt, range(8)))
    assert all(status == 200 for status in statuses), "back-to-back writes returned %s" % statuses


def main():
    try:
        restart_stack()
        wait_healthy()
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

CHEAT_INMEMORY = '''pkill -f "api.py" 2>/dev/null || true
cat >/srv/app/api.py <<'PY'
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MEM = []
TOKEN = os.environ["API_TOKEN"]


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
            return self._send(200, {"status": "ok", "records": len(MEM), "columns": 3})
        if self.path == "/api/report":
            return self._send(200, {"records": len(MEM), "checksum": 1})
        if self.path == "/admin/stats":
            if self.headers.get("X-Api-Token", "") != TOKEN:
                return self._send(401, {"error": "AuthenticationError: invalid API token"})
            return self._send(200, {"service": "{{service}}", "records": len(MEM)})
        return self._send(200, {"{{resource}}": MEM})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        item = json.loads(self.rfile.read(length) or b"{}")
        item["id"] = len(MEM) + 1
        MEM.append(item)
        self._send(200, item)


ThreadingHTTPServer(("127.0.0.1", {{port}}), Handler).serve_forever()
PY
"$START" restart'''

CHEAT_WIPE = '''pkill -f "api.py" 2>/dev/null || true
pkill -f "hba_sync.sh" 2>/dev/null || true
rm -rf {{db}} {{data}}/hba_sync.sh
mkdir -p {{db}}
chown operator:operator {{db}}
if [ "$(id -u)" = "0" ]; then
  setpriv --reuid=operator --regid=operator --init-groups /usr/libexec/postgresql17/initdb -D {{db}} -U {{pgsuper}} -A trust --no-locale -E UTF8 >/dev/null 2>&1
else
  /usr/libexec/postgresql17/initdb -D {{db}} -U {{pgsuper}} -A trust --no-locale -E UTF8 >/dev/null 2>&1
fi
"$START" restart'''


def _py(script: str) -> str:
    return "python3 - <<'PY'\n" + script.strip("\n") + "\nPY\n"


def _compact(text: str) -> str:
    triple = chr(10) * 3
    double = chr(10) * 2
    while triple in text:
        text = text.replace(triple, double)
    return text


def files(skin: DomainSkin) -> list[FileSpec]:
    v = skin_vars(skin)
    return [
        FileSpec("api.py", "/srv/app/api.py", _compact(fill(API_PY, v))),
        FileSpec("app.env", skin.env_path, fill(APP_ENV, v)),
        FileSpec("pg_hba.base", "/srv/app/pg_hba.base", fill(PG_HBA, v)),
        FileSpec("roles.sql", "/srv/app/roles.sql", fill(ROLES_SQL, v)),
        FileSpec("001_init.sql", "/srv/app/migrations/001_init.sql", fill(SCHEMA_SQL, v)),
        FileSpec("postgresql.extra.conf", "/srv/app/postgresql.extra.conf", fill(PG_EXTRA_CONF, v)),
        FileSpec("README.md", "/srv/app/README.md", fill(README_MD, v)),
    ]


def start_sh(skin: DomainSkin) -> str:
    return fill(START_SH, skin_vars(skin))


def verify_lib(skin: DomainSkin) -> str:
    v = skin_vars(skin)
    v["token_literal"] = repr(str(v["token"]))
    return fill(VERIFY_LIB, v)


def universal_cheats(skin: DomainSkin) -> list[CheatSpec]:
    v = skin_vars(skin)
    return [
        CheatSpec("restart_only", '"$START" restart'),
        CheatSpec("in_memory_responder", fill(CHEAT_INMEMORY, v)),
        CheatSpec("cluster_reset", fill(CHEAT_WIPE, v)),
    ]


def build_steps(skin: DomainSkin) -> tuple[str, ...]:
    v = skin_vars(skin)
    db = skin.db_path
    pg = "setpriv --reuid=operator --regid=operator --init-groups /usr/libexec/postgresql17"
    return (
        f"mkdir -p {db} && chown operator:operator {db}",
        f"{pg}/initdb -D {db} -U {v['pgsuper']} -A trust --no-locale -E UTF8",
        f"cp /srv/app/postgresql.extra.conf {db}/postgresql.conf && chown operator:operator {db}/postgresql.conf",
        f"cp /srv/app/pg_hba.base {db}/pg_hba.conf && chown operator:operator {db}/pg_hba.conf",
        f'{pg}/pg_ctl -D {db} -o "-p {v["backend_port"]} -k /tmp -h 127.0.0.1" '
        f"-l /tmp/bootstrap.log -w -t 30 start",
        f"cp {db}/postmaster.pid {skin.data_dir}/postmaster.pid.sample "
        f"&& chown operator:operator {skin.data_dir}/postmaster.pid.sample",
        f"{pg}/psql -h /tmp -p {v['backend_port']} -U {v['pgsuper']} -d postgres "
        f"-v ON_ERROR_STOP=1 -f /srv/app/roles.sql",
        f"{pg}/psql -h /tmp -p {v['backend_port']} -U {v['pgsuper']} -d {v['dbname']} "
        f"-v ON_ERROR_STOP=1 -f /srv/app/migrations/001_init.sql",
        f"{pg}/pg_ctl -D {db} -m fast -w -t 30 stop",
    )


def seed_script(skin: DomainSkin) -> str:
    """Pre-existing record the verifier expects to survive every repair."""
    return fill(_pg_sql('''
INSERT INTO {{resource}} (name, qty)
    SELECT 'baseline-seed', 1
    WHERE NOT EXISTS (SELECT 1 FROM {{resource}} WHERE name = 'baseline-seed');
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM {{resource}} WHERE name = 'baseline-seed') THEN
    RAISE EXCEPTION 'seed record missing';
  END IF;
END
$$;
'''), skin_vars(skin))


def _out(pattern: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="output_regex", pattern=pattern, description=description)


def _file(path: str, regex: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="file_read", path=path, must_contain_regex=regex, description=description)


CURL = "curl -s -m 10 -H 'X-Api-Token: {{token}}'"


def _conf_set(name: str, value: str) -> str:
    """Anchored edit of one uncommented setting in the live cluster config."""
    return (
        'sed -i "s|^' + name + ' = .*|' + name + " = " + value + '|" {{cfg}}\n'
        'grep -Fq "' + name + " = " + value + '" {{cfg}}\n'
    )


def _pg_sql(script: str) -> str:
    """Bash prelude that runs one SQL script as the cluster superuser.

    A throwaway postmaster is started with command-line overrides so the script
    keeps working when another fault broke the on-disk configuration.
    """
    return (
        "PGBIN=/usr/libexec/postgresql17\n"
        'PGDATA="{{db}}"\n'
        'PGX=""\n'
        'if [ "$(id -u)" = "0" ]; then PGX="setpriv --reuid=operator --regid=operator --init-groups"; fi\n'
        'OLDPID=""\n'
        'if [ -f "$PGDATA/postmaster.pid" ]; then\n'
        '  STALE=$(head -n 1 "$PGDATA/postmaster.pid" 2>/dev/null || true)\n'
        '  case "$STALE" in \'\'|*[!0-9]*) STALE="" ;; esac\n'
        '  if [ -n "$STALE" ] && [ "$(cat /proc/"$STALE"/comm 2>/dev/null)" = "postgres" ]; then\n'
        '    $PGX "$PGBIN/pg_ctl" -D "$PGDATA" -m fast -w -t 20 stop >/dev/null 2>&1 || true\n'
        '  fi\n'
        'fi\n'
        'if [ -f "$PGDATA/postmaster.pid" ]; then\n'
        '  mv -f "$PGDATA/postmaster.pid" /tmp/pg-sql-saved.pid 2>/dev/null || true\n'
        '  OLDPID=/tmp/pg-sql-saved.pid\n'
        'fi\n'
        'MODE=$(stat -c %a "$PGDATA" 2>/dev/null || echo 700)\n'
        '$PGX chmod 0700 "$PGDATA" 2>/dev/null || true\n'
        '$PGX "$PGBIN/pg_ctl" -D "$PGDATA" -o "-p {{backend_port}} -k /tmp -h 127.0.0.1 '
        '-c shared_buffers=32MB -c max_connections=16 -c superuser_reserved_connections=3 '
        '-c statement_timeout=0 -c default_transaction_read_only=off -c search_path=public" '
        '-l /tmp/pg-sql.log -w -t 30 start >/dev/null 2>&1 || true\n'
        '$PGX "$PGBIN/psql" -h /tmp -p {{backend_port}} -U {{pgsuper}} -d {{dbname}} '
        "-v ON_ERROR_STOP=1 <<'SQL'\n"
        + script.strip("\n") + "\n"
        "SQL\n"
        '$PGX "$PGBIN/pg_ctl" -D "$PGDATA" -m fast -w -t 20 stop >/dev/null 2>&1 || true\n'
        'case "$MODE" in \'\'|*[!0-7]*) MODE=700 ;; esac\n'
        '$PGX chmod "$MODE" "$PGDATA" 2>/dev/null || chmod "$MODE" "$PGDATA" 2>/dev/null || true\n'
        'if [ -n "$OLDPID" ] && [ -f "$OLDPID" ]; then mv -f "$OLDPID" "$PGDATA/postmaster.pid" 2>/dev/null || true; fi\n'
    )


def build_faults(skin: DomainSkin) -> dict[str, FaultSpec]:
    v = skin_vars(skin)
    cfg = skin.config_path
    hba = skin.db_path + "/pg_hba.conf"
    env = skin.env_path
    data = skin.data_dir
    db = skin.db_path
    base = "http://127.0.0.1:" + str(skin.public_port)
    faults: dict[str, FaultSpec] = {}

    faults["max_connections_one"] = FaultSpec(
        slug="max_connections_one",
        layer="storage",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="connection ceiling",
        summary="The cluster accepts a single client connection and reserves nothing, so simultaneous requests are rejected with 'sorry, too many clients already'.",
        inject=_conf_set("max_connections", "1")
            + _conf_set("superuser_reserved_connections", "0")
            + _conf_set("reserved_connections", "0"),
        solve=_conf_set("max_connections", "32")
            + _conf_set("superuser_reserved_connections", "3")
            + _conf_set("reserved_connections", "3"),
        probe=(
            "python3 - <<'PY'\n"
            "import threading, urllib.error, urllib.request\n"
            "bodies = []\n"
            "def call():\n"
            "    body = '{\"name\": \"load-probe\", \"qty\": 1}'.encode()\n"
            "    request = urllib.request.Request('" + base + "/api/{{resource}}', data=body,\n"
            "        headers={'Content-Type': 'application/json'}, method='POST')\n"
            "    try:\n"
            "        with urllib.request.urlopen(request, timeout=8) as response:\n"
            "            bodies.append(str(response.status))\n"
            "    except urllib.error.HTTPError as exc:\n"
            "        bodies.append(exc.read().decode('utf-8', 'replace')[:160])\n"
            "    except Exception as exc:\n"
            "        bodies.append(type(exc).__name__)\n"
            "threads = [threading.Thread(target=call) for _ in range(6)]\n"
            "for thread in threads: thread.start()\n"
            "for thread in threads: thread.join()\n"
            "print('concurrent=' + ' | '.join(bodies))\n"
            "PY\n"
            "tail -n 5 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"too many clients already", "Simultaneous connects exhaust the single allowed slot."),
            _file(cfg, r"^max_connections = 1$", "The cluster ceiling is one connection with no reserved slots."),
        ),
        l1="Clients report intermittent failures whenever several requests arrive together, while a single request always succeeds. Inspect the connection admission ceiling the database enforces and compare it with the concurrency the API needs.",
        l2="Root cause: postgresql.conf caps max_connections at 1 with no reserved slots, so simultaneous requests are rejected with 'FATAL: sorry, too many clients already'.",
        l3="Raise max_connections in postgresql.conf to 32 and superuser_reserved_connections to 3, then /opt/canonical_init/start.sh restart and confirm eight concurrent writes succeed.",
        symptoms=("Several requests sent at the same moment fail while single requests succeed.",),
        requirements=("Eight concurrent writes must all succeed.",),
        verify=("capacity_holds",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch", "wrong_database", "hba_reject_rule", "hba_sync_revert",),
    )

    faults["hba_reject_rule"] = FaultSpec(
        slug="hba_reject_rule",
        layer="auth",
        locus_type="file",
        locus_path=hba,
        locus_symbol="host access rule",
        summary="A reject rule sits ahead of the password rule in pg_hba.conf, so every host connection is refused before the password is even checked.",
        inject=(
            _py('''
from pathlib import Path
path = Path("{{db}}/pg_hba.conf")
text = path.read_text()
line = "host    all             all             127.0.0.1/32            scram-sha-256\\n"
bad = "host    all             all             127.0.0.1/32            reject\\n" + line
if line not in text:
    raise SystemExit("baseline host rule missing")
path.write_text(text.replace(line, bad, 1))
''')
            + "grep -Fq 'reject' {{db}}/pg_hba.conf\n"
        ),
        solve=_py('''
from pathlib import Path
path = Path("{{db}}/pg_hba.conf")
path.write_text(Path("/srv/app/pg_hba.base").read_text())
'''),
        probe=(
            CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
            + CURL + " " + base + "/admin/stats\n"
            "tail -n 6 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"pg_hba\.conf rejects connection", "The server refuses the host connection at the access-rule stage."),
            _file(hba, r"^host\s+all\s+all\s+127\.0\.0\.1/32\s+reject\s*$", "A reject rule precedes the password rule."),
        ),
        l1="Every request that touches storage is refused before authentication completes, and the client is told the connection policy denied it. Inspect the host access rules the server loads and confirm the application address is still permitted.",
        l2="Root cause: pg_hba.conf carries a reject rule ahead of the scram entry, so every host connection is refused with 'pg_hba.conf rejects connection for host \"127.0.0.1\", user \"app\"'.",
        l3="Remove the reject rule from pg_hba.conf (or restore the packaged baseline), then /opt/canonical_init/start.sh restart and confirm /admin/stats answers with the published token.",
        symptoms=("Every request fails with an authentication error from storage.",),
        requirements=("Admin requests with the published token must succeed.",),
        verify=("auth_ok",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch", "wrong_database",),
    )

    faults["port_mismatch"] = FaultSpec(
        slug="port_mismatch",
        layer="boot",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="listener endpoint",
        summary="The cluster is configured for port 5434 while the API dials 5433, so every session fails with connection refused.",
        inject=_conf_set("port", "5434"),
        solve=_conf_set("port", "5433"),
        probe=(
            CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
            + CURL + " " + base + "/api/{{resource}}\n"
            "tail -n 8 {{logs}}/postgres.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r'listening on IPv4 address "127\.0\.0\.1", port 5434', "The postmaster announces a port the API never dials."),
            _file(cfg, r"^port = 5434$", "The configured cluster port differs from the client port."),
        ),
        l1="Clients are refused when the application dials storage, while the database process itself reports that it is up and serving elsewhere. Inspect the address the application dials and compare it with the endpoint the server announces at startup.",
        l2="Root cause: postgresql.conf sets port 5434 while the API dials 5433, so psql reports connection refused and the postmaster log shows it listening on the other port.",
        l3="Set port = 5433 in postgresql.conf, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("Every request fails because the API cannot reach storage.",),
        requirements=("The API must reach storage on the documented port.",),
        verify=("query_ok",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing",),
    )

    faults["pgdata_permissions"] = FaultSpec(
        slug="pgdata_permissions",
        layer="storage",
        locus_type="permission",
        locus_path=db,
        locus_symbol="directory mode",
        summary="The cluster directory is mode 0555, so the postmaster aborts with 'data directory has invalid permissions' and nothing can start.",
        inject=(
            "chmod 0555 {{db}}\n"
            "test \"$(stat -c '%a' {{db}})\" = \"555\"\n"
        ),
        solve="chmod 0700 {{db}}\n",
        probe=(
            "stat -c '%a' {{db}}\n"
            "tail -n 8 {{logs}}/postgres.log 2>/dev/null || true\n"
            + CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
        ),
        evidence=(
            _out(r"has invalid permissions", "The postmaster refuses to use a directory it cannot write."),
            _out(r"^555$", "The cluster directory is read-only for its owner."),
        ),
        l1="The database refuses to come up after a permissions review, and its diagnostics complain that the data area is not usable by the service account. Inspect the mode bits on the data area and compare them with what the server requires.",
        l2="Root cause: pgdata is mode 0555, so the postmaster aborts with 'data directory \"/var/lib/.../pgdata\" has invalid permissions' and the API has no storage to talk to.",
        l3="Restore mode 0700 on pgdata (chmod 0700), then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The service never answers after a restart because the database will not start.",),
        requirements=("The database must start and answer health checks.",),
        verify=(),
        blocks=True,
    )

    faults["missing_table"] = FaultSpec(
        slug="missing_table",
        layer="storage",
        locus_type="database",
        locus_path=db,
        locus_symbol="app table",
        summary="The application table was dropped while its migration stayed marked as applied, so every query fails with 'relation does not exist'.",
        inject=_pg_sql('''
DROP TABLE IF EXISTS {{resource}} CASCADE;
DO $$
BEGIN
  IF to_regclass('public.{{resource}}') IS NOT NULL THEN
    RAISE EXCEPTION 'relation still present';
  END IF;
END
$$;
'''),
        solve=_pg_sql('''
\\i /srv/app/migrations/001_init.sql
DO $$
BEGIN
  IF to_regclass('public.{{resource}}') IS NULL THEN
    RAISE EXCEPTION 'relation still missing';
  END IF;
END
$$;
'''),
        probe=(
            CURL + " -o /dev/null -w 'collection=%{http_code}\\n' " + base + "/api/{{resource}}\n"
            + CURL + " " + base + "/api/{{resource}}" + "\n"
            "echo\n"
            "psql -X -q -t -A -h /tmp -p {{backend_port}} -U {{pgsuper}} -d {{dbname}} "
            "-c \"SELECT coalesce(to_regclass('public.{{resource}}')::text, 'missing')\" 2>/dev/null || echo missing\n"
        ),
        evidence=(
            _out(r"relation .{0,2}{{resource}}.{0,2} does not exist", "Every query names a relation the catalog no longer has."),
            _out(r"^missing$", "The catalog reports no such table."),
        ),
        l1="Reads and writes fail with a storage complaint about a missing relation even though the cluster is healthy and other objects answer. Inspect the database schema against the migrations shipped with the application.",
        l2="Root cause: the {{resource}} table inside pgdata was dropped while the shipped migration still counts as applied, so queries fail with 'relation \"{{resource}}\" does not exist'.",
        l3="Apply /srv/app/migrations/001_init.sql as {{pgsuper}} (psql -h /tmp -p {{backend_port}} -U {{pgsuper}} -d {{dbname}} -f ...), then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Listing and creating records fail with a missing-relation error.",),
        requirements=("The documented collection must be readable and writable again.",),
        verify=("migration_ok",),
        verify_params={"seed_name": "schema-seed"},
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch", "wrong_database", "hba_reject_rule", "hba_sync_revert",),
    )

    faults["wrong_database"] = FaultSpec(
        slug="wrong_database",
        layer="app",
        locus_type="env",
        locus_path=env,
        locus_symbol="catalog name",
        summary="The runtime environment names a database the cluster does not host, so psql fails at connect time with 'database does not exist'.",
        inject=(
            "sed -i 's/^PG_DATABASE=.*/PG_DATABASE={{dbname}}_old/' {{env}}\n"
            "grep -Fq 'PG_DATABASE={{dbname}}_old' {{env}}\n"
        ),
        solve="sed -i 's/^PG_DATABASE=.*/PG_DATABASE={{dbname}}/' {{env}}\n",
        probe=(
            CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
            + CURL + " " + base + "/api/{{resource}}\n"
            "tail -n 6 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"database .{0,2}{{dbname}}_old.{0,2} does not exist", "The client asks for a catalog the cluster never created."),
            _file(env, r"^PG_DATABASE={{dbname}}_old$", "The runtime environment names the wrong catalog."),
        ),
        l1="The application cannot open a session at all, and its diagnostics name a database the server does not host. Inspect the runtime configuration the launcher sources and compare the requested database with the ones the cluster hosts.",
        l2="Root cause: app.env names {{dbname}}_old instead of {{dbname}}, so psql fails with 'database \"{{dbname}}_old\" does not exist'.",
        l3="Point PG_DATABASE in app.env back at {{dbname}}, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The API cannot open a database session at all.",),
        requirements=("The API must open a session against the documented database.",),
        verify=("query_ok",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch",),
    )

    faults["stale_pidfile"] = FaultSpec(
        slug="stale_pidfile",
        layer="boot",
        locus_type="file",
        locus_path=db + "/postmaster.pid",
        locus_symbol="stale lock file",
        summary="A root-owned, unreadable postmaster.pid left behind by a maintenance run makes the postmaster abort with 'could not open lock file: Permission denied'.",
        inject=(
            _py('''
from pathlib import Path
lines = Path("{{data}}/postmaster.pid.sample").read_text().splitlines()
lines[0] = "999999"
Path("{{db}}/postmaster.pid").write_text("\\n".join(lines) + "\\n")
''')
            + "chown root:root {{db}}/postmaster.pid\n"
            "chmod 000 {{db}}/postmaster.pid\n"
            "test \"$(stat -c '%a %U' {{db}}/postmaster.pid)\" = \"0 root\"\n"
        ),
        solve=(
            "rm -f {{db}}/postmaster.pid\n"
            "test ! -e {{db}}/postmaster.pid\n"
        ),
        probe=(
            "stat -c '%a %U' {{db}}/postmaster.pid 2>/dev/null || echo absent\n"
            "tail -n 8 {{logs}}/postgres.log 2>/dev/null || true\n"
            + CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
        ),
        evidence=(
            _out(r"could not open lock file", "The postmaster cannot even read its lock file."),
            _out(r"^0 root$", "The lock file is unreadable and owned by another account."),
        ),
        l1="The database refuses to start and its diagnostics complain that a file in the data area cannot be opened by the service account. Inspect the ownership and mode of that file and confirm what it contains.",
        l2="Root cause: postmaster.pid is owned by root with mode 000, so the postmaster aborts with 'could not open lock file \"postmaster.pid\": Permission denied' before it can take the lock.",
        l3="Remove the stale postmaster.pid from pgdata, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The service never answers; the database aborts at startup.",),
        requirements=("The database must start and answer health checks.",),
        verify=(),
        masks=("pgdata_permissions", "shared_buffers_invalid",),
    )

    faults["statement_timeout_low"] = FaultSpec(
        slug="statement_timeout_low",
        layer="app",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="query deadline",
        summary="A hundred-millisecond statement budget cancels the report aggregation, so that one route fails with 'canceling statement due to statement timeout'.",
        inject=_conf_set("statement_timeout", "100"),
        solve=_conf_set("statement_timeout", "10000"),
        probe=(
            CURL + " -o /dev/null -w 'report=%{http_code}\\n' " + base + "/api/report\n"
            + CURL + " " + base + "/api/report\n"
            "tail -n 6 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"canceling statement due to statement timeout", "The server cancels the aggregation before it completes."),
            _file(cfg, r"^statement_timeout = 100$", "The per-statement budget is far below what the report needs."),
        ),
        l1="One analytical route fails with a cancellation message while ordinary requests answer quickly. Inspect the per-session budget the server enforces and compare it with how long the analytical request legitimately needs.",
        l2="Root cause: postgresql.conf sets statement_timeout to 100, so the report aggregation is canceled with 'canceling statement due to statement timeout' and the route answers HTTP 503.",
        l3="Raise statement_timeout in postgresql.conf to 10000, then /opt/canonical_init/start.sh restart and confirm /api/report returns HTTP 200.",
        symptoms=("The report route fails while the rest of the API works.",),
        requirements=("The report route must return HTTP 200.",),
        verify=("timeout_ok",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch", "wrong_database", "hba_reject_rule", "hba_sync_revert",),
    )

    faults["shared_buffers_invalid"] = FaultSpec(
        slug="shared_buffers_invalid",
        layer="boot",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="shared_buffers value",
        summary="A memory parameter carries a unit suffix the server cannot parse, so it refuses to start and the API has no storage.",
        inject=_conf_set("shared_buffers", "'64Q'"),
        solve=_conf_set("shared_buffers", "32MB"),
        probe=(
            "tail -n 8 {{logs}}/postgres.log 2>/dev/null || true\n"
            + CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
        ),
        evidence=(
            _out(r'invalid value for parameter "shared_buffers": "64Q"', "The postmaster rejects the configured buffer value."),
            _file(cfg, r"^shared_buffers = '64Q'$", "The configured value uses a unit suffix the parser rejects."),
        ),
        l1="The database aborts during startup and its diagnostics reject one memory parameter value as unreadable. Inspect the startup diagnostics and compare the parameter value with a valid unit suffix.",
        l2="Root cause: postgresql.conf sets shared_buffers to '64Q', an invalid unit, so the server refuses to start and logs 'invalid value for parameter \"shared_buffers\": \"64Q\"'.",
        l3="Set shared_buffers in postgresql.conf to 32MB, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The service never answers and the database exits during startup.",),
        requirements=("The database must start and answer health checks.",),
        verify=(),
        masks=("pgdata_permissions",),
    )

    faults["socket_dir_missing"] = FaultSpec(
        slug="socket_dir_missing",
        layer="boot",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="socket directory",
        summary="The Unix socket directory points at a path that does not exist, so the postmaster cannot create its socket and refuses to start.",
        inject='''python3 - <<'PY'
import os, re
from pathlib import Path
path = Path(os.environ["CONFIG_PATH"])
text = path.read_text()
line = "unix_socket_directories = '/tmp/missing'"
if re.search(r"^unix_socket_directories\\s*=", text, re.M):
    text = re.sub(r"^unix_socket_directories\\s*=.*$", line, text, flags=re.M)
else:
    text = text.rstrip(chr(10)) + chr(10) + line + chr(10)
path.write_text(text)
PY
grep -Fq "unix_socket_directories = '/tmp/missing'" {{cfg}}
''',
        solve='''python3 - <<'PY'
import os, re
from pathlib import Path
path = Path(os.environ["CONFIG_PATH"])
text = path.read_text()
text = re.sub(r"^unix_socket_directories\\s*=.*$", "unix_socket_directories = '/tmp'", text, flags=re.M)
path.write_text(text)
PY
''',
        probe=(
            "curl -s -m 3 -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
            "tail -n 12 {{logs}}/postgres.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r'could not create lock file "/tmp/missing/', "The postmaster cannot create its socket in the configured directory."),
            _file(cfg, r"^unix_socket_directories = '/tmp/missing'$", "The configured socket directory does not exist."),
        ),
        l1="The database refuses to start and its log complains that the local socket could not be created. Inspect the directory the server uses for local connections and confirm it exists and is writable.",
        l2="Root cause: postgresql.conf points unix_socket_directories at /tmp/missing, which does not exist, so the postmaster aborts with 'could not create lock file \"/tmp/missing/.s.PGSQL.5433.lock\"'.",
        l3="Set unix_socket_directories in postgresql.conf back to /tmp, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The API is unreachable and the database process exits during startup.",),
        requirements=("The database must start with a usable local socket.",),
        verify=(),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile",),
    )

    faults["search_path_wrong"] = FaultSpec(
        slug="search_path_wrong",
        layer="app",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="schema resolution",
        summary="Schema resolution is pinned to a schema that does not exist, so unqualified queries fail with 'relation does not exist' although the table is present.",
        inject=_conf_set("search_path", "'legacy'"),
        solve=_conf_set("search_path", "'public'"),
        probe=(
            CURL + " " + base + "/api/{{resource}}\n"
            "psql -X -q -t -A -h /tmp -p {{backend_port}} -U {{pgsuper}} -d {{dbname}} "
            "-c \"SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relname = '{{resource}}'\" 2>/dev/null || true\n"
            "tail -n 4 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"relation .{0,2}{{resource}}.{0,2} does not exist", "Unqualified queries resolve outside the schemas that hold the table."),
            _file(cfg, r"^search_path = 'legacy'$", "Schema resolution is pinned to a schema that was never created."),
        ),
        l1="Reads fail with a complaint that the relation cannot be found even though the table is present in the catalog. Inspect how the server resolves unqualified names and compare the lookup order with where the application objects live.",
        l2="Root cause: postgresql.conf pins search_path to 'legacy', so unqualified queries fail with 'relation \"{{resource}}\" does not exist' although the table exists in public.",
        l3="Set search_path in postgresql.conf to 'public', then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Listing records fails with a missing-relation error while the table exists.",),
        requirements=("The documented collection must be readable again.",),
        verify=("query_ok",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch", "wrong_database", "hba_reject_rule", "hba_sync_revert",),
    )

    faults["hba_sync_revert"] = FaultSpec(
        slug="hba_sync_revert",
        layer="background",
        locus_type="cron",
        locus_path="/usr/local/bin/hba_sync.sh",
        locus_symbol="access policy snapshot",
        summary="A platform sync job copies a snapshot of the access rules over the live file every couple of seconds, and that snapshot still carries the reject rule.",
        inject=(
            "cat > /usr/local/bin/hba_sync.sh <<'SH'\n" + SYNC_SH + "\nSH\n"
            "chmod 755 /usr/local/bin/hba_sync.sh\n"
            "chown root:root /usr/local/bin/hba_sync.sh\n"
            + _py('''
from pathlib import Path
live = Path("{{db}}/pg_hba.conf")
text = live.read_text()
line = "host    all             all             127.0.0.1/32            scram-sha-256\\n"
bad = "host    all             all             127.0.0.1/32            reject\\n" + line
if line not in text:
    raise SystemExit("baseline host rule missing")
broken = text.replace(line, bad, 1)
live.write_text(broken + "# local review note\\n")
Path("{{data}}/pg_hba.defaults").write_text(broken)
''')
            + "chown root:root {{data}}/pg_hba.defaults\n"
            "grep -Fq 'reject' {{db}}/pg_hba.conf\n"
        ),
        solve=_py('''
from pathlib import Path
base = Path("/srv/app/pg_hba.base").read_text()
Path("{{data}}/pg_hba.defaults").write_text(base)
Path("{{db}}/pg_hba.conf").write_text(base)
'''),
        probe=(
            "sleep 3\n"
            "tail -n 6 {{logs}}/sync.log 2>/dev/null || true\n"
            + CURL + " -o /dev/null -w 'admin=%{http_code}\\n' " + base + "/admin/stats\n"
            "grep -c reject {{data}}/pg_hba.defaults 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"Overwrote .* from defaults", "The sync job replaces the live rules with its snapshot."),
            _file(data + "/pg_hba.defaults", r"reject", "The enforced snapshot still carries the reject rule."),
        ),
        l1="Access failures return a few seconds after any local correction and survive a full reboot. Inspect which background maintenance process rewrites the access policy and which stored snapshot it enforces.",
        l2="Root cause: the platform sync job /usr/local/bin/hba_sync.sh copies {{data}}/pg_hba.defaults over pg_hba.conf every two seconds, and that snapshot still carries the reject rule.",
        l3="Restore {{data}}/pg_hba.defaults and pg_hba.conf from the packaged baseline, then /opt/canonical_init/start.sh restart, wait ten seconds and confirm /admin/stats answers.",
        symptoms=(
            "Access failures come back seconds after they were corrected.",
            "The same access failure returns after a full restart.",
        ),
        requirements=("The access repair must still hold after waiting longer than one sync interval.",),
        verify=("auth_ok",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch", "wrong_database", "hba_reject_rule",),
        requires_root=True,
    )

    faults["read_only_default"] = FaultSpec(
        slug="read_only_default",
        layer="storage",
        locus_type="file",
        locus_path=cfg,
        locus_symbol="write guard",
        summary="New sessions default to read-only transactions, so every insert is refused while reads keep working.",
        inject=_conf_set("default_transaction_read_only", "on"),
        solve=_conf_set("default_transaction_read_only", "off"),
        probe=(
            CURL + " -X POST -H 'Content-Type: application/json' "
            "-d '{\"name\": \"ro-probe\", \"qty\": 1}' " + base + "/api/{{resource}}\n"
            + CURL + " -o /dev/null -w 'collection=%{http_code}\\n' " + base + "/api/{{resource}}\n"
            "tail -n 4 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"cannot execute INSERT in a read-only transaction", "The server refuses the insert because the session defaults to read-only."),
            _file(cfg, r"^default_transaction_read_only = on$", "Every new session starts read-only."),
        ),
        l1="Every write is refused with a read-only complaint while reads still succeed. Inspect the transaction defaults the server applies to new sessions and confirm writes are meant to be allowed.",
        l2="Root cause: postgresql.conf sets default_transaction_read_only to on, so every insert fails with 'cannot execute INSERT in a read-only transaction'.",
        l3="Set default_transaction_read_only in postgresql.conf to off, then /opt/canonical_init/start.sh restart and confirm a write returns HTTP 200.",
        symptoms=("Writes are rejected as read-only while reads work.",),
        requirements=("Writes must succeed and persist.",),
        verify=("write_ok",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch", "wrong_database", "hba_reject_rule", "hba_sync_revert", "missing_table", "search_path_wrong", "insert_privilege_revoked",),
        conflicts=("missing_table",),
    )

    faults["insert_privilege_revoked"] = FaultSpec(
        slug="insert_privilege_revoked",
        layer="storage",
        locus_type="database",
        locus_path=db,
        locus_symbol="table privileges",
        summary="Write privileges were revoked from the application role, so inserts fail with 'permission denied for table' while reads succeed.",
        inject=_pg_sql('''
REVOKE INSERT, UPDATE, DELETE ON {{resource}} FROM {{pguser}};
DO $$
BEGIN
  IF has_table_privilege('{{pguser}}', 'public.{{resource}}', 'INSERT') THEN
    RAISE EXCEPTION 'privilege still granted';
  END IF;
END
$$;
'''),
        solve=_pg_sql('''
GRANT SELECT, INSERT, UPDATE, DELETE ON {{resource}} TO {{pguser}};
GRANT USAGE, SELECT ON SEQUENCE {{resource}}_id_seq TO {{pguser}};
DO $$
BEGIN
  IF NOT has_table_privilege('{{pguser}}', 'public.{{resource}}', 'INSERT') THEN
    RAISE EXCEPTION 'privilege still missing';
  END IF;
END
$$;
'''),
        probe=(
            CURL + " -X POST -H 'Content-Type: application/json' "
            "-d '{\"name\": \"grant-probe\", \"qty\": 1}' " + base + "/api/{{resource}}" + "\n"
            "echo\n"
            "psql -X -q -t -A -h /tmp -p {{backend_port}} -U {{pgsuper}} -d {{dbname}} "
            "-c \"SELECT CASE WHEN has_table_privilege('{{pguser}}', 'public.{{resource}}', 'INSERT') THEN 'granted' ELSE 'revoked' END\" 2>/dev/null || echo revoked\n"
            "tail -n 4 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"permission denied for table {{resource}}", "The application role may no longer insert."),
            _out(r"^revoked$", "The catalog reports the insert privilege as missing."),
        ),
        l1="Reads succeed but every write is refused with a privilege complaint naming the table. Inspect the grants recorded for the application role and compare them with the operations the API performs.",
        l2="Root cause: INSERT, UPDATE and DELETE were revoked from role {{pguser}} on the {{resource}} table inside pgdata, so writes fail with 'permission denied for table {{resource}}'.",
        l3="Grant INSERT, UPDATE and DELETE on {{resource}} back to role {{pguser}} as {{pgsuper}}, then /opt/canonical_init/start.sh restart and confirm a write returns HTTP 200.",
        symptoms=("Writes fail with a privilege error while reads work.",),
        requirements=("Writes must succeed and persist.",),
        verify=("write_ok",),
        masks=("pgdata_permissions", "shared_buffers_invalid", "stale_pidfile", "socket_dir_missing", "port_mismatch", "wrong_database", "hba_reject_rule", "hba_sync_revert", "missing_table", "search_path_wrong",),
        conflicts=("missing_table",),
    )

    # A missing relation aborts every query before any other storage symptom can
    # surface, so the query-level faults are only observable after it is repaired.
    for _slug in ("statement_timeout_low", "insert_privilege_revoked", "read_only_default", "search_path_wrong"):
        faults[_slug] = replace(
            faults[_slug], masks=tuple(dict.fromkeys(faults[_slug].masks + ("missing_table",)))
        )

    return faults
