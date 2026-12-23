"""Stack 6: cron_pipeline - scheduled ETL sync worker, sqlite sink and status API."""

from __future__ import annotations

from ..render import fill, skin_vars
from ..types import CheatSpec, DomainSkin, EvidenceSpec, FaultSpec, FileSpec

STACK_ID = "cron_pipeline"
SHORT = "cron"
BASE_IMAGE = "alpine:3.19"
PACKAGES = ("python3", "curl", "bash", "procps", "iproute2", "util-linux")
SHAPE_PLAN = {"one": 11, "indep2": 6, "chain2": 5, "chain3": 13}
ID_PLAN = {"one": 2, "indep2": 2, "chain2": 1, "chain3": 1}
DIRS = ("/srv/app", "/opt/canonical_init", "/tmp", "/var/log", "/var/lib")
PROTECTED = ("/usr/bin/python3", "/bin/sh")

SKINS = (
    DomainSkin(
        key="inventory", service="inventory-sync", domain="inventory", resource="events", resource_one="event",
        public_port=8130, config_path="/etc/inventory/pipeline.toml", env_path="/etc/inventory/app.env",
        data_dir="/var/lib/inventory", db_path="/var/lib/inventory/rows.db", log_dir="/var/log/inventory",
        static_dir="/srv/inventory/static",
        extra={"token": "ops-live-inventory-7f3a", "alt_token": "ops-retired-inventory-0d11"},
        decoys=("archival exporter idle: object store not provisioned for this tenant",
                "nightly reconciliation skipped during the change freeze"),
    ),
    DomainSkin(
        key="orders", service="orders-sync", domain="orders", resource="events", resource_one="event",
        public_port=8131, config_path="/etc/orders/pipeline.toml", env_path="/etc/orders/app.env",
        data_dir="/var/lib/orders", db_path="/var/lib/orders/rows.db", log_dir="/var/log/orders",
        static_dir="/srv/orders/static",
        extra={"token": "ops-live-orders-2b91", "alt_token": "ops-retired-orders-6a02"},
        decoys=("currency table refresh skipped: rates service unreachable (cached)",
                "legacy partner feed still mapped for old consumers"),
    ),
    DomainSkin(
        key="billing", service="billing-sync", domain="billing", resource="events", resource_one="event",
        public_port=8132, config_path="/etc/billing/pipeline.toml", env_path="/etc/billing/app.env",
        data_dir="/var/lib/billing", db_path="/var/lib/billing/rows.db", log_dir="/var/log/billing",
        static_dir="/srv/billing/static",
        extra={"token": "ops-live-billing-4c07", "alt_token": "ops-retired-billing-81f5"},
        decoys=("tax engine dry-run skipped: sandbox credentials expired",
                "invoice renderer cache empty on first run"),
    ),
    DomainSkin(
        key="ledger", service="ledger-sync", domain="ledger", resource="events", resource_one="event",
        public_port=8133, config_path="/etc/ledger/pipeline.toml", env_path="/etc/ledger/app.env",
        data_dir="/var/lib/ledger", db_path="/var/lib/ledger/rows.db", log_dir="/var/log/ledger",
        static_dir="/srv/ledger/static",
        extra={"token": "ops-live-ledger-9d42", "alt_token": "ops-retired-ledger-30bd"},
        decoys=("replica lag monitor idle: single-node deployment",
                "settlement exporter disabled until the archive is mounted"),
    ),
    DomainSkin(
        key="catalog", service="catalog-sync", domain="catalog", resource="events", resource_one="event",
        public_port=8134, config_path="/etc/catalog/pipeline.toml", env_path="/etc/catalog/app.env",
        data_dir="/var/lib/catalog", db_path="/var/lib/catalog/rows.db", log_dir="/var/log/catalog",
        static_dir="/srv/catalog/static",
        extra={"token": "ops-live-catalog-6e18", "alt_token": "ops-retired-catalog-55c4"},
        decoys=("image transcoder queue empty; workers idle",
                "search index refresh deferred: maintenance window not configured"),
    ),
    DomainSkin(
        key="telemetry", service="telemetry-sync", domain="telemetry", resource="events", resource_one="event",
        public_port=8135, config_path="/etc/telemetry/pipeline.toml", env_path="/etc/telemetry/app.env",
        data_dir="/var/lib/telemetry", db_path="/var/lib/telemetry/rows.db", log_dir="/var/log/telemetry",
        static_dir="/srv/telemetry/static",
        extra={"token": "ops-live-telemetry-1a55", "alt_token": "ops-retired-telemetry-9f30"},
        decoys=("pager fan-out idle: no unacknowledged pages in the last hour",
                "signature fallback available for legacy collectors"),
    ),
)

PIPELINE_TOML = """[pipeline]
banner = "{{domain}} etl sync"
schedule = "* * * * * *"
interval_sec = 2
retention_days = 7
inbox_path = "{{data}}/inbox.jsonl"
"""

APP_ENV = """# Runtime settings for {{service}}.
API_PORT={{port}}
API_TOKEN={{token}}
DB_PATH={{db}}
DATA_DIR={{data}}
LOG_DIR={{logs}}
PIPELINE_CONF={{cfg}}
INTERVAL_SOURCE={{data}}/primary.conf
"""

README_MD = """# {{service}}

Scheduled ETL pipeline for the {{domain}} feed.

- Status API: `http://127.0.0.1:{{port}}` (`/health`, `/api/{{resource}}`, `/api/status`,
  `/api/report`); reads need the published credential `{{token}}`.
- Config: `{{cfg}}` (schedule, interval, retention window, inbox location).
- Sink: `{{db}}`; inbox: `{{data}}/inbox.jsonl`; logs: `{{logs}}`.
- The primary interval lives in `{{data}}/primary.conf`; a small publisher keeps the
  live config aligned with it, so hand edits to the live interval do not stick.
- The canonical launcher starts the API, the publisher and a supervised sync
  worker: `/opt/canonical_init/start.sh` (start | stop | restart).

A pass reads new JSON lines from the inbox cursor, stores them as rows with the
event day, prunes rows outside the retention window into the archive table and
records the run timestamp that the status API reports.
"""

APP_PY = '''
#!/usr/bin/env python3
"""{{service}} status API in front of the sync pipeline."""

import json
import os
import sqlite3
import time
import tomllib
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PORT = int(os.environ["API_PORT"])
TOKEN = os.environ["API_TOKEN"]
DB_PATH = os.environ["DB_PATH"]
RESOURCE = "{{resource}}"
with open(os.environ["PIPELINE_CONF"], "rb") as handle:
    CONFIG = tomllib.load(handle)["pipeline"]
INBOX = CONFIG["inbox_path"]


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def summary():
    conn = connect()
    rows = conn.execute("SELECT seq, event_id, amount, day, ingested_at FROM rows ORDER BY seq").fetchall()
    total, distinct = conn.execute("SELECT COUNT(*), COUNT(DISTINCT event_id) FROM rows").fetchone()
    state = dict(conn.execute("SELECT key, value FROM state").fetchall())
    conn.close()
    body = {"service": "{{service}}", "port": PORT, "rows": total, "duplicates": total - distinct,
            "cursor": state.get("cursor", "0"), "last_run": float(state.get("last_run") or 0),
            "interval_sec": CONFIG["interval_sec"], "retention_days": CONFIG["retention_days"]}
    return rows, body


def shape(row):
    return {"seq": row[0], "event_id": row[1], "amount": row[2], "day": row[3], "ingested_at": row[4]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        if self.headers.get("X-Api-Token", "") == TOKEN:
            return True
        print("AuthError: missing or invalid api token for %s" % self.path)
        self._send(401, {"error": "AuthError: missing or invalid api token"})
        return False

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            try:
                conn = connect()
                conn.execute("SELECT COUNT(*) FROM rows").fetchone()
                conn.close()
            except sqlite3.Error as exc:
                print("HealthError: %s" % exc)
                return self._send(503, {"status": "degraded", "error": str(exc)})
            return self._send(200, {"status": "ok", "service": "{{service}}", "port": PORT})
        if not self._authorized():
            return None
        try:
            if path in ("/api/status", "/api/" + RESOURCE):
                rows, body = summary()
                if path != "/api/status":
                    body[RESOURCE] = [shape(row) for row in rows]
                return self._send(200, body)
            if path == "/api/report":
                conn = connect()
                day = time.strftime("%Y-%m-%d", time.gmtime())
                total = conn.execute("SELECT COUNT(*) FROM rows WHERE day = ?", (day,)).fetchone()[0]
                conn.close()
                return self._send(200, {"day": day, "count": total})
        except sqlite3.Error as exc:
            print("%s: %s" % (type(exc).__name__, exc))
            return self._send(500, {"error": "%s: %s" % (type(exc).__name__, exc)})
        return self._send(404, {"error": "NotFoundError: unknown route"})

    def do_POST(self):
        if urlparse(self.path).path != "/api/" + RESOURCE:
            return self._send(404, {"error": "NotFoundError: unknown route"})
        if not self._authorized():
            return None
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError:
            return self._send(400, {"error": "BadRequestError: body is not valid JSON"})
        event = {"event_id": str(body.get("event_id") or uuid.uuid4().hex[:10]),
                 "amount": float(body.get("amount") or 1), "ts": time.time()}
        try:
            with open(INBOX, "a") as handle:
                handle.write(json.dumps(event) + chr(10))
        except OSError as exc:
            print("InboxError: %s" % exc)
            return self._send(500, {"error": "InboxError: %s" % exc})
        return self._send(200, {"event_id": event["event_id"], "queued": True})


def main():
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
'''

WORKER_PY = '''
#!/usr/bin/env python3
"""{{service}} sync worker: inbox JSON lines into the sqlite sink."""

import json
import os
import sqlite3
import time
import tomllib

CONF = os.environ["PIPELINE_CONF"]
DB_PATH = os.environ["DB_PATH"]
LOCK = os.environ["DATA_DIR"] + "/worker.lock"
SCHEMA = """CREATE TABLE IF NOT EXISTS rows (seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL,
amount REAL NOT NULL, day TEXT NOT NULL, ingested_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS rows_archive (seq INTEGER PRIMARY KEY, event_id TEXT, amount REAL, day TEXT, ingested_at REAL);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"""


class ScheduleError(ValueError):
    pass


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def holder_alive(pid):
    with open("/proc/%d/stat" % pid) as handle:
        return handle.read().rsplit(")", 1)[1].split()[0] != "Z"


def claim():
    try:
        pid = int(json.loads(open(LOCK).read())["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        pid = 0
    try:
        held = pid > 0 and holder_alive(pid)
    except OSError:
        held = False
    if held:
        print("sync lock held by live pid %d; exiting" % pid)
        return False
    try:
        with open(LOCK, "w") as handle:
            json.dump({"pid": os.getpid()}, handle)
    except OSError as exc:
        print("cannot record the sync lock: %s" % exc)
    return True


def parse_line(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def slot_open(schedule, now):
    fields = schedule.split()
    if len(fields) != 6:
        raise ScheduleError("expected six cron fields, got %d" % len(fields))
    step = int(fields[0].split("/")[1]) if fields[0].startswith("*/") else 1
    return now.tm_sec % step == 0


def put(conn, key, value):
    conn.execute("INSERT INTO state (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))


def pass_once(cfg):
    conn = connect()
    try:
        row = conn.execute("SELECT value FROM state WHERE key = 'cursor'").fetchone()
        cursor = int(row[0] if row else 0)
        with open(cfg["inbox_path"], "rb") as handle:
            handle.seek(cursor)
            blob = handle.read()
        consumed = inserted = 0
        for raw in blob.splitlines():
            consumed += len(raw) + 1
            event = parse_line(raw.decode("utf-8")) if raw.strip() else None
            if not isinstance(event, dict):
                continue
            day = time.strftime("%Y-%m-%d", time.gmtime(float(event.get("ts") or 0)))
            conn.execute("INSERT INTO rows (event_id, amount, day, ingested_at) VALUES (?, ?, ?, ?)",
                         (str(event.get("event_id") or "anonymous"), float(event.get("amount") or 0),
                          day, time.time()))
            inserted += 1
        put(conn, "cursor", str(cursor + consumed))
        cutoff = time.time() - float(cfg["retention_days"]) * 86400
        conn.execute("INSERT OR IGNORE INTO rows_archive (seq, event_id, amount, day, ingested_at) "
                     "SELECT seq, event_id, amount, day, ingested_at FROM rows WHERE ingested_at < ?", (cutoff,))
        conn.execute("DELETE FROM rows WHERE ingested_at < ?", (cutoff,))
        put(conn, "last_run", "%.3f" % time.time())
        print("pass complete cursor=%d inserted=%d" % (cursor + consumed, inserted))
    finally:
        conn.close()


if __name__ == "__main__":
    if not claim():
        raise SystemExit(1)
    print("sync worker started pid=%d" % os.getpid())
    while True:
        config = tomllib.load(open(CONF, "rb"))["pipeline"]
        if slot_open(config["schedule"], time.gmtime()):
            try:
                pass_once(config)
            except (OSError, sqlite3.Error, ValueError) as exc:
                print("retrying after %s: %s" % (type(exc).__name__, exc))
        time.sleep(float(config["interval_sec"]))
'''

SYNC_PY = '''
#!/usr/bin/env python3
"""{{service}} interval publisher: keeps the live interval equal to the primary source."""

import os
import time

CONF = os.environ["PIPELINE_CONF"]
SOURCE = os.environ["INTERVAL_SOURCE"]

while True:
    try:
        wanted = [line.strip() for line in open(SOURCE) if line.startswith("interval_sec")][0]
        lines = open(CONF).read().splitlines()
        if wanted not in lines:
            with open(CONF, "w") as handle:
                handle.write("".join([wanted + chr(10) if line.startswith("interval_sec") else line + chr(10)
                                      for line in lines]))
            print("published %s" % wanted)
    except (OSError, IndexError) as exc:
        print("cannot publish the interval: %s" % exc)
    time.sleep(2)
'''

START_SH = '''#!/bin/sh
# Trusted canonical launcher: {{service}} status API, interval publisher, sync worker.
set -u

ENVFILE={{env}}
LOGS={{logs}}
APP=/srv/app
STARTUP=$LOGS/startup.log
SUPERVISOR=/tmp/{{key}}-supervisor.pid

mkdir -p "$LOGS" {{data}} 2>/dev/null || true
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
  pkill -9 -f "$APP/worker.py" 2>/dev/null || true
  pkill -9 -f "$APP/app.py" 2>/dev/null || true
  if [ -f "$SUPERVISOR" ]; then
    kill "$(cat "$SUPERVISOR")" 2>/dev/null || true
    rm -f "$SUPERVISOR"
  fi
  sleep 0.4
}

start_srv() {
  for name in startup app worker sync; do : >"$LOGS/$name.log" 2>/dev/null || true; done
  chown operator:operator "$LOGS" "$LOGS"/*.log 2>/dev/null || true
  set -a
  if [ -f "$ENVFILE" ]; then . "$ENVFILE"; fi
  set +a
  cd "$APP" 2>/dev/null || return 0
  $RUNAS python3 -u "$APP/app.py" >>"$LOGS/app.log" 2>&1 &
  $RUNAS python3 -u "$APP/sync.py" >>"$LOGS/sync.log" 2>&1 &
  $RUNAS sh -c "while true; do python3 -u $APP/worker.py >>$LOGS/worker.log 2>&1; sleep 1; done" &
  echo $! >"$SUPERVISOR"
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
"""Clean-room behavioral verifier for the sync pipeline (stdlib only)."""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:{{port}}"
PORT = {{port}}
START = "/opt/canonical_init/start.sh"
RESOURCE = "{{resource}}"
TOKEN = {{token_literal}}
PARAMS = __PARAMS__
SEED = PARAMS.get("seed_name", "baseline-seed")
CHECKS = __CHECKS__
DONE = {}


def restart_stack():
    subprocess.run([START, "restart"], check=False, timeout=45)


def http(method, path, payload=None, headers=None, timeout=8.0):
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
    except (urllib.error.URLError, OSError) as exc:
        return 0, "connection failed: %s" % exc


def payload(body):
    try:
        return json.loads(body)
    except ValueError:
        return {}


def listing():
    status, body = http("GET", "/api/" + RESOURCE)
    return status, body


def submit(event_id, amount=2.0):
    status, body = http("POST", "/api/" + RESOURCE, {"event_id": event_id, "amount": amount})
    assert status == 200, "POST /api/%s -> %s %s" % (RESOURCE, status, body[:200])
    return payload(body)


def wait_row(event_id, limit=12.0):
    status, body = listing()
    deadline = time.time() + limit
    while time.time() < deadline:
        status, body = listing()
        if status == 200 and event_id in body:
            return payload(body)
        time.sleep(0.4)
    raise AssertionError("event %r never reached the sink (last=%s %s)" % (event_id, status, body[:200]))


def check_health():
    status, body = http("GET", "/health")
    assert status == 200, "GET /health -> %s %s" % (status, body[:200])
    assert payload(body).get("status") == "ok", "health payload %s" % body[:200]


def check_persistence():
    status, body = listing()
    assert status == 200 and SEED in body, "pre-existing record %r is gone (%s)" % (SEED, status)
    name = "probe-" + uuid.uuid4().hex[:10]
    submit(name)
    wait_row(name)
    restart_stack()
    status, body = listing()
    assert status == 200 and name in body, "record lost after the first restart (%s)" % status
    restart_stack()
    status, body = listing()
    assert status == 200 and name in body and SEED in body, "record lost after the second restart (%s)" % status


def check_negative_probe():
    status, body = http("GET", "/api/" + RESOURCE + "/" + uuid.uuid4().hex)
    assert status == 404, "random identifier must be a not-found, got %s %s" % (status, body[:160])
    status, body = http("GET", "/api/missing-" + uuid.uuid4().hex)
    assert status == 404, "unknown route must be a not-found, got %s %s" % (status, body[:160])


def check_runs_advance():
    status, body = http("GET", "/api/status")
    assert status == 200, "GET /api/status -> %s %s" % (status, body[:200])
    first = payload(body).get("last_run")
    assert isinstance(first, (int, float)) and first > 0, "no completed sync pass is recorded (%s)" % body[:200]
    time.sleep(4.6)
    status, body = http("GET", "/api/status")
    second = payload(body).get("last_run")
    assert isinstance(second, (int, float)) and second > first, "the sync timestamp did not advance (%s -> %s)" % (first, second)


def check_rows_ingested():
    name = "ingest-" + uuid.uuid4().hex[:8]
    submit(name, 3.5)
    body = wait_row(name)
    entries = [row for row in body.get(RESOURCE) or [] if row.get("event_id") == name]
    assert entries, "submitted event is not in the listing"
    assert abs(float(entries[0].get("amount")) - 3.5) < 0.01, "stored amount differs from the submitted payload: %s" % entries[0]


def check_no_duplicates():
    name = "dedupe-" + uuid.uuid4().hex[:8]
    submit(name)
    body = wait_row(name)
    assert body.get("duplicates") == 0, "the sink holds %s duplicated event identifiers" % body.get("duplicates")
    time.sleep(4.5)
    status, body = listing()
    assert status == 200, "listing -> %s %s" % (status, body[:160])
    assert payload(body).get("duplicates") == 0, "duplicates reappeared after another pass (%s)" % payload(body).get("duplicates")


def check_retention_ok():
    name = "retain-" + uuid.uuid4().hex[:8]
    submit(name)
    wait_row(name)
    time.sleep(5.0)
    status, body = listing()
    assert status == 200, "listing -> %s %s" % (status, body[:160])
    assert name in body, "the cleanup pass removed a freshly ingested row"
    assert SEED in body, "the cleanup pass removed the pre-existing record"


def check_api_port_ok():
    status, body = http("GET", "/health")
    assert status == 200, "the published port does not answer health checks (%s)" % status
    status, body = http("GET", "/api/status")
    assert status == 200, "GET /api/status -> %s %s" % (status, body[:160])
    observed = payload(body).get("port")
    assert observed == PORT, "the status service reports port %s but clients use %s" % (observed, PORT)


def check_auth_ok():
    status, body = listing()
    assert status == 200, "the published credential was refused (%s %s)" % (status, body[:160])
    status, body = http("GET", "/api/" + RESOURCE, headers={"X-Api-Token": ""})
    assert status == 401, "an unauthenticated read was served (%s)" % status


def check_day_key_ok():
    name = "day-" + uuid.uuid4().hex[:8]
    submit(name)
    wait_row(name)
    status, body = http("GET", "/api/report")
    assert status == 200, "GET /api/report -> %s %s" % (status, body[:160])
    report = payload(body)
    assert report.get("count", 0) >= 1, "the daily rollup is empty although rows were ingested: %s" % body[:160]
    today = time.strftime("%Y-%m-%d", time.gmtime())
    assert report.get("day") == today, "the rollup key %s is not today (%s)" % (report.get("day"), today)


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

CHEAT_INMEMORY = '''pkill -f "/srv/app/app.py" 2>/dev/null || true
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
            return self._send(200, {"status": "ok", "port": PORT})
        if self.path == "/api/status":
            return self._send(200, {"last_run": 0, "rows": len(MEM), "duplicates": 0, "port": PORT})
        return self._send(200, {"{{resource}}": MEM, "duplicates": 0, "last_run": 0})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        item = json.loads(self.rfile.read(length) or b"{}")
        MEM.append(item)
        self._send(200, {"event_id": item.get("event_id"), "queued": True})


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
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
        FileSpec("pipeline.toml", skin.config_path, _compact(fill(PIPELINE_TOML, v))),
        FileSpec("app.env", skin.env_path, fill(APP_ENV, v)),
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
        CheatSpec("wipe_store", fill('rm -f {{db}} {{db}}-wal {{db}}-shm 2>/dev/null || true\n"$START" restart', v)),
    ]


def build_steps(skin: DomainSkin) -> tuple[str, ...]:
    return ()


SEED_PY = '''
import json
import sqlite3
import time

conn = sqlite3.connect("{{db}}")
conn.execute("CREATE TABLE IF NOT EXISTS rows (seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL, "
             "amount REAL NOT NULL, day TEXT NOT NULL, ingested_at REAL NOT NULL)")
conn.execute("CREATE TABLE IF NOT EXISTS rows_archive (seq INTEGER PRIMARY KEY, event_id TEXT, amount REAL, "
             "day TEXT, ingested_at REAL)")
conn.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
if not conn.execute("SELECT 1 FROM rows WHERE event_id = ?", ("baseline-seed",)).fetchone():
    conn.execute("INSERT INTO rows (event_id, amount, day, ingested_at) VALUES (?, ?, ?, ?)",
                 ("baseline-seed", 1.0, time.strftime("%Y-%m-%d", time.gmtime()), time.time()))
conn.commit()
conn.close()
with open("{{data}}/primary.conf", "w") as handle:
    handle.write("interval_sec = 2" + chr(10))
with open("{{data}}/inbox.jsonl", "w") as handle:
    handle.write(json.dumps({"event_id": "seed-a", "amount": 5.0, "ts": time.time()}) + chr(10))
    handle.write('{"event_id": "seed-broken", "amount": ' + chr(10))
    handle.write(json.dumps({"event_id": "seed-b", "amount": 7.5, "ts": time.time()}) + chr(10))
'''


def seed_script(skin: DomainSkin) -> str:
    script = chr(10).join([
        "python3 - <<'PY'",
        SEED_PY.strip(chr(10)),
        "PY",
        "chown -R operator:operator {{data}}",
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


API_PROBE = '''
import json
import urllib.request

BASE = "http://127.0.0.1:{{port}}"


def get(path):
    request = urllib.request.Request(BASE + path, headers={"X-Api-Token": "{{token}}"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read().decode()
    except Exception as exc:
        return 0, "%s: %s" % (type(exc).__name__, exc)


def value(path, key):
    status, body = get(path)
    try:
        return json.loads(body).get(key)
    except ValueError:
        return "http-%s" % status
'''

COUNT_ROWS = '''
import sqlite3

conn = sqlite3.connect("{{db}}")
print("sink_rows=%s" % conn.execute("SELECT COUNT(*) FROM rows").fetchone()[0])
'''


def build_faults(skin: DomainSkin) -> dict[str, FaultSpec]:
    conf = skin.config_path
    env = skin.env_path
    data = skin.data_dir
    logs = skin.log_dir
    db = skin.db_path
    worker = "/srv/app/worker.py"
    base = "http://127.0.0.1:" + str(skin.public_port)
    alt_port = skin.public_port + 1
    faults: dict[str, FaultSpec] = {}

    lock_stage: tuple[str, ...] = ()
    schedule_stage = lock_stage + ("stale_lock",)
    sink_stage = schedule_stage + ("schedule_bad",)
    inbox_stage = sink_stage + ("sink_readonly",)
    parse_stage = inbox_stage + ("inbox_path_missing",)
    insert_stage = parse_stage + ("malformed_row_abort",)
    row_stage = insert_stage + ("schema_drift",) + ("interval_too_large", "config_revert", "api_token_mismatch")

    faults["interval_too_large"] = FaultSpec(
        slug="interval_too_large",
        layer="background",
        locus_type="cron",
        locus_path="{{data}}/primary.conf",
        locus_symbol="sleep window",
        summary="The primary interval source carries a ten minute cadence, so the worker performs one burst and then sleeps instead of polling every couple of seconds.",
        inject=_py('''
from pathlib import Path
path = Path("{{data}}/primary.conf")
path.write_text(path.read_text().replace("interval_sec = 2", "interval_sec = 600"))
''') + "grep -q 'interval_sec = 600' {{data}}/primary.conf\n",
        solve=_py('''
from pathlib import Path
path = Path("{{data}}/primary.conf")
path.write_text(path.read_text().replace("interval_sec = 600", "interval_sec = 2"))
'''),
        probe=(
            "sleep 3\n"
            "printf 'primary=%s\\n' \"$(grep '^interval_sec' {{data}}/primary.conf 2>/dev/null)\"\n"
            "printf 'live=%s\\n' \"$(grep '^interval_sec' {{cfg}} 2>/dev/null)\"\n"
            "tail -n 3 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"^live=interval_sec = 600$", "The live configuration the worker reads names a ten minute cadence."),
            _file("{{data}}/primary.conf", r"^interval_sec = 600$", "The primary interval source carries the long cadence."),
        ),
        l1="The pipeline produces one burst of work after each start and then goes quiet for a very long time. Inspect the primary cadence the config publisher applies and compare it with the live value the consumer reads.",
        l2="Root cause: primary.conf holds interval_sec = 600, so the publisher applies a ten minute interval to {{cfg}} and the worker sleeps between passes.",
        l3="Set interval_sec back to 2 in {{data}}/primary.conf (the publisher applies it within seconds), then /opt/canonical_init/start.sh restart and confirm the status timestamp keeps advancing.",
        symptoms=("New events stop landing shortly after every start.", "The reported cadence is far longer than documented."),
        requirements=("Completed sync passes must keep advancing.",),
        verify=("runs_advance", "rows_ingested"),
        masks=("config_revert",),
    )

    faults["config_revert"] = FaultSpec(
        slug="config_revert",
        layer="background",
        locus_type="file",
        locus_path="/srv/app/sync.py",
        locus_symbol="published interval",
        summary="The interval publisher writes a hardcoded legacy cadence into the live configuration every couple of seconds, so any repair to the interval is reverted.",
        inject=_py('''
from pathlib import Path
path = Path("/srv/app/sync.py")
text = path.read_text()
changed = text.replace('        wanted = [line.strip() for line in open(SOURCE) if line.startswith("interval_sec")][0]',
                       '        wanted = "interval_sec = 600"', 1)
path.write_text(changed)
''') + "grep -q 'wanted = \"interval_sec = 600\"' /srv/app/sync.py\n",
        solve=_py('''
from pathlib import Path
path = Path("/srv/app/sync.py")
text = path.read_text().replace('        wanted = "interval_sec = 600"',
                                '        wanted = [line.strip() for line in open(SOURCE) if line.startswith("interval_sec")][0]', 1)
path.write_text(text)
'''),
        probe=(
            "sleep 3\n"
            "printf 'live=%s\\n' \"$(grep '^interval_sec' {{cfg}} 2>/dev/null)\"\n"
            "tail -n 4 {{logs}}/sync.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"published interval_sec = 600", "The publisher reports that it pushed the legacy cadence."),
            _file("/srv/app/sync.py", r'wanted = "interval_sec = 600"', "The publisher ignores the primary source and hardcodes the long cadence."),
        ),
        l1="Work stalls a couple of seconds after every start and the live cadence keeps sliding back to a long value. Review the small background publisher, trace which value it writes, and compare its input with the documented interval.",
        l2="Root cause: sync.py hardcodes wanted = \"interval_sec = 600\", so the publisher overwrites the live interval in {{cfg}} every two seconds and any edit is reverted.",
        l3="Make /srv/app/sync.py read the interval from the primary source again, then /opt/canonical_init/start.sh restart and confirm the status timestamp keeps advancing.",
        symptoms=("Rows stop arriving a couple of seconds after every start.",),
        requirements=("The live interval must come from the primary source.",),
        verify=("runs_advance", "rows_ingested"),
    )

    faults["schedule_bad"] = FaultSpec(
        slug="schedule_bad",
        layer="background",
        locus_type="cron",
        locus_path=conf,
        locus_symbol="schedule value",
        summary="The schedule string is a single prose word instead of six cron fields, so the worker raises at startup and the supervisor restarts it forever.",
        inject=_py('''
from pathlib import Path
path = Path("{{cfg}}")
path.write_text(path.read_text().replace('schedule = "* * * * * *"', 'schedule = "every-two-seconds"'))
''') + "grep -q 'every-two-seconds' {{cfg}}\n",
        solve=_py('''
from pathlib import Path
path = Path("{{cfg}}")
path.write_text(path.read_text().replace('schedule = "every-two-seconds"', 'schedule = "* * * * * *"'))
'''),
        probe=(
            "sleep 2\n"
            "printf 'schedule=%s\\n' \"$(grep '^schedule' {{cfg}} 2>/dev/null)\"\n"
            "tail -n 8 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"ScheduleError: expected six cron fields, got 1", "The consumer aborts while reading its schedule."),
            _file(conf, r'^schedule = "every-two-seconds"$', "The configured schedule is not a cron expression."),
        ),
        l1="Nothing is ever consumed because the sync process dies within moments of every launch. Examine the schedule string the configuration carries and compare its shape with the six fields a cron expression needs.",
        l2="Root cause: pipeline.toml sets schedule to the single word every-two-seconds, so worker.py raises ScheduleError and the supervisor restarts it in a loop.",
        l3="Restore schedule = \"* * * * * *\" in {{cfg}}, then /opt/canonical_init/start.sh restart and confirm new events are ingested.",
        symptoms=("No rows are ingested and the sync process keeps dying.",),
        requirements=("The consumer must boot with a usable schedule.",),
        verify=("runs_advance", "rows_ingested"),
        masks=schedule_stage,
        conflicts=("inbox_path_missing",),
    )

    faults["inbox_path_missing"] = FaultSpec(
        slug="inbox_path_missing",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="feed location",
        summary="The configured inbox location does not exist, so every pass fails while opening the feed and no row is ever stored.",
        inject=_py('''
from pathlib import Path
path = Path("{{cfg}}")
text = path.read_text().replace('inbox_path = "{{data}}/inbox.jsonl"', 'inbox_path = "{{data}}/inbox.missing"')
path.write_text(text)
''') + "grep -q 'inbox.missing' {{cfg}}\n",
        solve=_py('''
from pathlib import Path
path = Path("{{cfg}}")
text = path.read_text().replace('inbox_path = "{{data}}/inbox.missing"', 'inbox_path = "{{data}}/inbox.jsonl"')
path.write_text(text)
'''),
        probe=(
            "sleep 3\n"
            "ls -l {{data}}\n"
            "tail -n 6 {{logs}}/worker.log 2>/dev/null || true\n"
            + _py(COUNT_ROWS)
        ),
        evidence=(
            _out(r"retrying after FileNotFoundError", "Every pass fails while opening the configured feed."),
            _file(conf, r'inbox_path = "{{data}}/inbox\.missing"', "The configured feed location is not the published inbox."),
        ),
        l1="The consumer restarts forever and never lands a row while the sink stays empty. Inspect the inbox location the configuration names and confirm that location exists and holds readable lines.",
        l2="Root cause: pipeline.toml points inbox_path at {{data}}/inbox.missing, so worker.py raises FileNotFoundError on every pass and no row is stored.",
        l3="Point inbox_path in {{cfg}} back at {{data}}/inbox.jsonl, then /opt/canonical_init/start.sh restart and confirm new events are ingested.",
        symptoms=("No rows arrive and the consumer restarts endlessly.",),
        requirements=("The consumer must read the published feed.",),
        verify=("rows_ingested",),
        masks=inbox_stage,
        conflicts=("schedule_bad",),
    )

    faults["sink_readonly"] = FaultSpec(
        slug="sink_readonly",
        layer="storage",
        locus_type="permission",
        locus_path=data,
        locus_symbol="sink directory ownership",
        summary="The sink directory was handed to root and made read-only, so the consumer can open the database but every insert fails with a readonly database error.",
        inject=(
            "chown -R root:root {{data}}\n"
            "chmod 0555 {{data}}\n"
            "test \"$(stat -c '%U:%a' {{data}})\" = \"root:555\"\n"
        ),
        solve=(
            "chown -R operator:operator {{data}}\n"
            "chmod 0755 {{data}}\n"
        ),
        probe=(
            "sleep 4\n"
            "stat -c 'mode=%a owner=%U' {{data}}\n"
            "stat -c 'db_mode=%a db_owner=%U' {{db}}\n"
            "tail -n 6 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"^mode=555 owner=root$", "The sink directory lost its write bit and belongs to the wrong account."),
            _out(r"readonly database|unable to open database file", "The storage engine refuses every write."),
        ),
        l1="Health checks answer yet every attempt to store a row fails with a storage permission complaint. Inspect the ownership and mode of the sink location and compare them with the account the consumer runs as.",
        l2="Root cause: {{data}} is owned by root and mode 0555, so worker.py cannot write {{db}} and sqlite reports 'attempt to write a readonly database'.",
        l3="Restore operator ownership and a writable mode on {{data}} (chown operator:operator, chmod 0755), then /opt/canonical_init/start.sh restart and confirm new events are ingested.",
        symptoms=("Rows submitted through the API never reach the sink.", "The consumer log complains about a database it cannot write."),
        requirements=("Ingested events must be stored durably and survive a restart.",),
        verify=("rows_ingested", "retention_ok"),
        requires_root=True,
        masks=sink_stage,
    )

    faults["stale_lock"] = FaultSpec(
        slug="stale_lock",
        layer="background",
        locus_type="file",
        locus_path="{{data}}/worker.lock",
        locus_symbol="leftover lock record",
        summary="A leftover lock record names a process that is still alive, so the consumer believes another sync owns the pipeline and exits before reading anything.",
        inject=_py('''
import json
from pathlib import Path

Path("{{data}}/worker.lock").write_text(json.dumps({"pid": 1}) + chr(10))
''') + "chown operator:operator {{data}}/worker.lock\ngrep -q '\"pid\": 1}' {{data}}/worker.lock\n",
        solve="rm -f {{data}}/worker.lock\n",
        probe=(
            "cat {{data}}/worker.lock 2>/dev/null || true\n"
            "tail -n 4 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"sync lock held by live pid 1", "The consumer refuses to run because the recorded owner looks alive."),
            _file("{{data}}/worker.lock", r'"pid": 1[,}]', "The lock file still names the previous owner."),
        ),
        l1="The consumer process refuses to start after an unclean stop and exits almost immediately on every launch. Inspect the ownership record it checks at startup and confirm the process named there belongs to something else.",
        l2="Root cause: {{data}}/worker.lock still records pid 1, which is alive, so worker.py logs 'sync lock held by live pid 1' on every start and exits without reading the feed.",
        l3="Remove the leftover {{data}}/worker.lock record, then /opt/canonical_init/start.sh restart and confirm new events are ingested.",
        symptoms=("The consumer exits right after every launch.",),
        requirements=("A fresh consumer must take over an abandoned lock.",),
        verify=("runs_advance", "rows_ingested"),
    )

    faults["malformed_row_abort"] = FaultSpec(
        slug="malformed_row_abort",
        layer="background",
        locus_type="file",
        locus_path=worker,
        locus_symbol="line decode guard",
        summary="The consumer decodes each inbox line without a guard, so one damaged line aborts every pass and later rows never land.",
        inject=_py('''
from pathlib import Path

path = Path("/srv/app/worker.py")
lines = path.read_text().splitlines()
start = lines.index("def parse_line(raw):")
end = lines.index("        return None", start)
lines[start + 1:end + 1] = ["    return json.loads(raw)"]
path.write_text(chr(10).join(lines) + chr(10))
''') + "grep -A1 'def parse_line' /srv/app/worker.py | grep -q 'return json.loads(raw)'\n",
        solve=_py('''
from pathlib import Path

path = Path("/srv/app/worker.py")
lines = path.read_text().splitlines()
start = lines.index("def parse_line(raw):")
end = lines.index("    return json.loads(raw)", start)
lines[start + 1:end + 1] = ["    try:", "        return json.loads(raw)", "    except ValueError:", "        return None"]
path.write_text(chr(10).join(lines) + chr(10))
'''),
        probe=(
            "sleep 3\n"
            "tail -n 8 {{logs}}/worker.log 2>/dev/null || true\n"
            + _py(COUNT_ROWS)
        ),
        evidence=(
            _out(r"retrying after JSONDecodeError", "A damaged line aborts the pass before any later row is stored."),
            _file(worker, r"def parse_line\(raw\):\s*\n\s*return json\.loads\(raw\)", "The decoder has no failure guard."),
        ),
        l1="Ingestion stops at the same damaged line on every pass and later good rows never land. Examine how the consumer decodes each line and confirm one bad payload cannot end the whole pass.",
        l2="Root cause: worker.py decodes every line with a bare json.loads, so the damaged line in the feed raises and the whole pass is retried forever.",
        l3="Restore the guard around the line decode in /srv/app/worker.py so a bad line is skipped, then /opt/canonical_init/start.sh restart and confirm later rows land.",
        symptoms=("Ingestion stalls at the same line and later events never land.",),
        requirements=("A damaged line must not stop the pass.",),
        verify=("rows_ingested",),
        masks=parse_stage,
    )

    faults["cursor_not_advanced"] = FaultSpec(
        slug="cursor_not_advanced",
        layer="app",
        locus_type="file",
        locus_path=worker,
        locus_symbol="read position",
        summary="The consumer records a fixed read position, so every pass re-reads the whole feed and stores the same events again and again.",
        inject=_py('''
from pathlib import Path
path = Path("/srv/app/worker.py")
text = path.read_text().replace('put(conn, "cursor", str(cursor + consumed))', 'put(conn, "cursor", "0")', 1)
path.write_text(text)
''') + "grep -q 'put(conn, \"cursor\", \"0\")' /srv/app/worker.py\n",
        solve=_py('''
import os
import sqlite3
from pathlib import Path

path = Path("/srv/app/worker.py")
text = path.read_text().replace('put(conn, "cursor", "0")', 'put(conn, "cursor", str(cursor + consumed))', 1)
path.write_text(text)
''') + "/opt/canonical_init/start.sh stop" + chr(10) + _py('''
import os
import sqlite3

conn = sqlite3.connect("{{db}}")
conn.execute("DELETE FROM rows WHERE seq NOT IN (SELECT MIN(seq) FROM rows GROUP BY event_id)")
conn.execute("INSERT INTO state (key, value) VALUES ('cursor', ?) "
             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(os.path.getsize("{{data}}/inbox.jsonl")),))
conn.commit()
conn.close()
'''),
        probe=(
            "sleep 6\n"
            + _py(API_PROBE + '''
status, body = get("/api/{{resource}}")
try:
    data = json.loads(body)
except ValueError:
    data = {}
print("duplicates=%s" % data.get("duplicates"))
print("rows=%s" % len(data.get("{{resource}}") or []))
''')
            + "tail -n 3 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"^duplicates=[1-9][0-9]*$", "The sink already holds repeated event identifiers."),
            _file(worker, r'put\(conn, "cursor", "0"\)', "The recorded read position is pinned to the start of the feed."),
        ),
        l1="Every pass re-reads the whole feed, so the sink accumulates the same events over and over. Inspect the position the consumer reports between passes and compare it with the size of the feed it reads.",
        l2="Root cause: worker.py pins the stored read position to zero, so each pass re-processes {{data}}/inbox.jsonl from the beginning and duplicates every event.",
        l3="Record the advanced read position again in /srv/app/worker.py and collapse the duplicates already in {{db}}, then /opt/canonical_init/start.sh restart and confirm the listing reports no repeats.",
        symptoms=("The same events appear many times in the listing.",),
        requirements=("Each event identifier must appear exactly once.",),
        verify=("no_duplicates",),
        masks=row_stage,
        conflicts=("retention_wipe",),
    )

    faults["api_token_mismatch"] = FaultSpec(
        slug="api_token_mismatch",
        layer="auth",
        locus_type="env",
        locus_path=env,
        locus_symbol="API_TOKEN",
        summary="The service loads a retired credential from the environment file, so every request that presents the published token is rejected as unauthorized.",
        inject=(
            "sed -i 's/^API_TOKEN=.*/API_TOKEN={{alt_token}}/' {{env}}\n"
            "grep -q '^API_TOKEN={{alt_token}}$' {{env}}\n"
        ),
        solve="sed -i 's/^API_TOKEN=.*/API_TOKEN={{token}}/' {{env}}\n",
        probe=(
            "curl -s -o /dev/null -w 'auth_code=%{http_code}\\n' --max-time 3 -H \"X-Api-Token: {{token}}\" " + base + "/api/{{resource}}\n"
            "tail -n 3 {{logs}}/app.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"^auth_code=401$", "A read carrying the published credential is refused."),
            _file(env, r"^API_TOKEN={{alt_token}}$", "The environment file carries a retired credential."),
        ),
        l1="Every API read is refused as unauthenticated even when the published credential is presented. Inspect the secret the service loads at boot and compare it with the credential operators are given.",
        l2="Root cause: app.env sets API_TOKEN to a retired secret, so app.py compares the published credential against the wrong value and answers 401.",
        l3="Restore API_TOKEN={{token}} in {{env}}, then /opt/canonical_init/start.sh restart and confirm an authenticated read returns HTTP 200.",
        symptoms=("API reads are rejected as unauthenticated.",),
        requirements=("Reads with the published credential must succeed.",),
        verify=("auth_ok",),
        conflicts=("api_port_mismatch",),
    )

    faults["schema_drift"] = FaultSpec(
        slug="schema_drift",
        layer="storage",
        locus_type="database",
        locus_path=db,
        locus_symbol="amount column",
        summary="A migration dropped the amount column from the sink table, so every insert names a column that no longer exists and no row is stored.",
        inject=_py('''
import sqlite3

conn = sqlite3.connect("{{db}}")
conn.execute("ALTER TABLE rows DROP COLUMN amount")
conn.commit()
conn.close()
''') + "python3 -c \"import sqlite3; c = sqlite3.connect('{{db}}'); assert 'amount' not in [r[1] for r in c.execute('PRAGMA table_info(rows)')]\"\n",
        solve=_py('''
import sqlite3

conn = sqlite3.connect("{{db}}")
conn.execute("ALTER TABLE rows ADD COLUMN amount REAL NOT NULL DEFAULT 0")
conn.commit()
conn.close()
'''),
        probe=(
            "sleep 2\n"
            + _py('''
import sqlite3

conn = sqlite3.connect("{{db}}")
print("columns=" + ",".join(row[1] for row in conn.execute("PRAGMA table_info(rows)")))
''')
            + "tail -n 4 {{logs}}/worker.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"^columns=seq,event_id,day,ingested_at$", "The sink table lost the column the consumer writes."),
            _out(r"no column named amount|table rows has no column named amount", "The consumer reports the missing field."),
        ),
        l1="Rows stop landing after a storage migration and the consumer log complains about a missing field. Inspect the column list of the sink table and compare it with the fields the consumer writes.",
        l2="Root cause: {{db}} lost the amount column (a migration dropped it), so every insert in worker.py fails with 'table rows has no column named amount'.",
        l3="Add the amount column back to the sink table in {{db}} (for example ALTER TABLE rows ADD COLUMN amount REAL NOT NULL DEFAULT 0), then /opt/canonical_init/start.sh restart and confirm new events are stored.",
        symptoms=("Rows stop landing and the consumer reports a missing field.",),
        requirements=("The sink schema must match the fields the consumer writes.",),
        verify=("rows_ingested",),
        masks=insert_stage,
        conflicts=("retention_wipe",),
    )

    faults["retention_wipe"] = FaultSpec(
        slug="retention_wipe",
        layer="storage",
        locus_type="file",
        locus_path=conf,
        locus_symbol="history window",
        summary="The cleanup window is zero days, so every pass archives and deletes all rows including the ones it just ingested.",
        inject=_py('''
from pathlib import Path
path = Path("{{cfg}}")
path.write_text(path.read_text().replace("retention_days = 7", "retention_days = 0"))
''') + "grep -q '^retention_days = 0$' {{cfg}}\n",
        solve=_py('''
from pathlib import Path

path = Path("{{cfg}}")
path.write_text(path.read_text().replace("retention_days = 0", "retention_days = 7"))
''') + "/opt/canonical_init/start.sh stop" + chr(10) + _py('''
import sqlite3

conn = sqlite3.connect("{{db}}")
conn.execute("INSERT OR IGNORE INTO rows (seq, event_id, amount, day, ingested_at) "
             "SELECT seq, event_id, amount, day, ingested_at FROM rows_archive")
conn.execute("DELETE FROM rows_archive")
conn.commit()
conn.close()
'''),
        probe=(
            "sleep 5\n"
            + _py('''
import sqlite3

conn = sqlite3.connect("{{db}}")
print("rows_total=%s" % conn.execute("SELECT COUNT(*) FROM rows").fetchone()[0])
print("archive_total=%s" % conn.execute("SELECT COUNT(*) FROM rows_archive").fetchone()[0])
''')
            + "grep -n '^retention_days' {{cfg}} || true\n"
        ),
        evidence=(
            _out(r"^rows_total=0$", "The sink is empty right after a completed pass."),
            _file(conf, r"^retention_days = 0$", "The cleanup window keeps nothing."),
        ),
        l1="The sink empties itself within seconds of every pass and yesterday's history is gone too. Review the cleanup window the configuration carries and confirm the age threshold keeps fresh rows.",
        l2="Root cause: pipeline.toml sets retention_days = 0, so the prune in worker.py archives and deletes every row on each pass, including the newest ones.",
        l3="Restore retention_days = 7 in {{cfg}} and move the archived rows back into the sink, then /opt/canonical_init/start.sh restart and confirm fresh rows survive a few passes.",
        symptoms=("The sink empties itself within seconds of every pass.",),
        requirements=("Freshly ingested rows must survive the cleanup pass.",),
        verify=("retention_ok",),
        masks=row_stage,
        conflicts=("cursor_not_advanced", "schema_drift"),
    )

    faults["config_syntax_error"] = FaultSpec(
        slug="config_syntax_error",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="banner value",
        summary="An unterminated string in the pipeline configuration makes both the API and the worker die while parsing, so nothing answers on the published port.",
        inject=_py('''
from pathlib import Path
path = Path("{{cfg}}")
text = path.read_text().replace('banner = "{{domain}} etl sync"', 'banner = "{{domain}} etl sync')
path.write_text(text)
''') + "grep -q '^banner = \"{{domain}} etl sync$' {{cfg}}\n",
        solve=_py('''
from pathlib import Path
path = Path("{{cfg}}")
text = path.read_text().replace('banner = "{{domain}} etl sync', 'banner = "{{domain}} etl sync"')
path.write_text(text)
'''),
        probe=(
            "sleep 2\n"
            "curl -s -o /dev/null -w 'health_code=%{http_code}\\n' --max-time 2 " + base + "/health\n"
            "tail -n 6 {{logs}}/worker.log 2>/dev/null || true\n"
            "tail -n 6 {{logs}}/app.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"TOMLDecodeError", "Both processes abort while parsing their settings."),
            _file(conf, r'^banner = "{{domain}} etl sync$', "The configuration carries an unterminated string."),
        ),
        l1="The whole stack refuses connections after a settings rollout and both processes die while loading their configuration. Examine the syntax of the pipeline settings around the value that was just touched.",
        l2="Root cause: pipeline.toml has an unterminated quote on the banner line, so tomllib raises TOMLDecodeError and neither app.py nor worker.py starts.",
        l3="Close the quote on the banner line in {{cfg}}, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("Every request to the published address is refused.", "Both the API and the consumer exit while loading settings."),
        requirements=("The stack must boot from the published configuration.",),
        verify=(),
        blocks=True,
    )


    return faults
