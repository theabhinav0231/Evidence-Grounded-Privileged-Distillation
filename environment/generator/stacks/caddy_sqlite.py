"""Stack 7: caddy_sqlite - non-root Caddy edge proxy + Python/SQLite backend (OOD)."""

from __future__ import annotations

from dataclasses import replace

from ..render import fill, skin_vars
from ..types import CheatSpec, DomainSkin, EvidenceSpec, FaultSpec, FileSpec

STACK_ID = "caddy_sqlite"
SHORT = "caddy"
BASE_IMAGE = "alpine:3.19"
PACKAGES = ("caddy", "python3", "curl", "bash", "procps", "iproute2", "util-linux")
SHAPE_PLAN = {"one": 13, "indep2": 15, "chain2": 10, "chain3": 2}
ID_PLAN = {}
DIRS = ("/srv/app", "/opt/canonical_init", "/tmp", "/var/log", "/var/lib")
PROTECTED = ("/usr/sbin/caddy", "/usr/bin/python3", "/bin/sh")

SKINS = (
    DomainSkin(
        key="inventory", service="inventory-edge", domain="inventory", resource="items", resource_one="item",
        public_port=8080, backend_port=9000, config_path="/etc/caddy/Caddyfile",
        env_path="/etc/caddy/app.env", data_dir="/var/lib/inventory", db_path="/var/lib/inventory/items.db",
        log_dir="/var/log/inventory", static_dir="/srv/inventory/static",
        proxy_conf="/etc/caddy/Caddyfile",
        extra={"token": "ops-live-inventory-7f3a", "static_root": "/srv/inventory"},
        decoys=("cache warmup skipped: optional telemetry sink not configured", "legacy v1 client header ignored by policy"),
    ),
    DomainSkin(
        key="orders", service="orders-edge", domain="orders", resource="orders", resource_one="order",
        public_port=8081, backend_port=9010, config_path="/etc/caddy/Caddyfile",
        env_path="/etc/caddy/app.env", data_dir="/var/lib/orders", db_path="/var/lib/orders/orders.db",
        log_dir="/var/log/orders", static_dir="/srv/orders/static",
        proxy_conf="/etc/caddy/Caddyfile",
        extra={"token": "ops-live-orders-2b91", "static_root": "/srv/orders"},
        decoys=("currency table refresh skipped: rates service unreachable (cached)", "deprecated v1 webhook path still mapped for old partners"),
    ),
    DomainSkin(
        key="billing", service="billing-edge", domain="billing", resource="invoices", resource_one="invoice",
        public_port=8082, backend_port=9020, config_path="/etc/caddy/Caddyfile",
        env_path="/etc/caddy/app.env", data_dir="/var/lib/billing", db_path="/var/lib/billing/invoices.db",
        log_dir="/var/log/billing", static_dir="/srv/billing/static",
        proxy_conf="/etc/caddy/Caddyfile",
        extra={"token": "ops-live-billing-4c07", "static_root": "/srv/billing"},
        decoys=("tax engine dry-run skipped: sandbox credentials expired", "invoice pdf renderer cache empty on first run"),
    ),
    DomainSkin(
        key="ledger", service="ledger-edge", domain="ledger", resource="entries", resource_one="entry",
        public_port=8088, backend_port=9030, config_path="/etc/caddy/Caddyfile",
        env_path="/etc/caddy/app.env", data_dir="/var/lib/ledger", db_path="/var/lib/ledger/entries.db",
        log_dir="/var/log/ledger", static_dir="/srv/ledger/static",
        proxy_conf="/etc/caddy/Caddyfile",
        extra={"token": "ops-live-ledger-9d42", "static_root": "/srv/ledger"},
        decoys=("replica lag monitor idle: single-node deployment", "archival exporter disabled until object store is provisioned"),
    ),
    DomainSkin(
        key="catalog", service="catalog-edge", domain="catalog", resource="products", resource_one="product",
        public_port=8090, backend_port=9040, config_path="/etc/caddy/Caddyfile",
        env_path="/etc/caddy/app.env", data_dir="/var/lib/catalog", db_path="/var/lib/catalog/products.db",
        log_dir="/var/log/catalog", static_dir="/srv/catalog/static",
        proxy_conf="/etc/caddy/Caddyfile",
        extra={"token": "ops-live-catalog-6e18", "static_root": "/srv/catalog"},
        decoys=("image transcoder queue empty; workers idle", "search index refresh deferred: maintenance window not configured"),
    ),
    DomainSkin(
        key="webhooks", service="webhooks-edge", domain="webhooks", resource="hooks", resource_one="hook",
        public_port=8095, backend_port=9050, config_path="/etc/caddy/Caddyfile",
        env_path="/etc/caddy/app.env", data_dir="/var/lib/webhooks", db_path="/var/lib/webhooks/hooks.db",
        log_dir="/var/log/webhooks", static_dir="/srv/webhooks/static",
        proxy_conf="/etc/caddy/Caddyfile",
        extra={"token": "ops-live-webhooks-1a55", "static_root": "/srv/webhooks"},
        decoys=("delivery retry sweeper idle: no failed deliveries in last hour", "signature algorithm fallback available for legacy consumers"),
    ),
)

CADDYFILE = """{
    admin off
    auto_https off
}

http://127.0.0.1:{{port}} {
    log {
        output file {{logs}}/caddy.log
        level INFO
    }

    request_body {
        max_size 2MB
    }

    # api routes
    handle /api/* {
        reverse_proxy 127.0.0.1:{{backend_port}} {
            header_up X-Edge-Key {{token}}
            transport http {
                read_timeout 10s
            }
        }
    }

    handle /health {
        reverse_proxy 127.0.0.1:{{backend_port}}
    }

    handle /admin/* {
        reverse_proxy 127.0.0.1:{{backend_port}} {
            header_up X-Api-Token {http.request.header.X-Api-Token}
        }
    }

    handle /static/* {
        root * {{static_root}}
        file_server
    }
}
"""

APP_ENV = """# Runtime configuration for {{service}}. Sourced by the canonical launcher.
API_SIGNING_KEY={{token}}
EDGE_KEY={{token}}
BACKEND_PORT={{backend_port}}
DB_PATH={{db}}
LOG_DIR={{logs}}
"""

README_MD = """# {{service}}

Caddy edge gateway in front of the {{domain}} Python backend.

- Public listener: `http://127.0.0.1:{{port}}` (Caddy, unprivileged account)
- Backend: `http://127.0.0.1:{{backend_port}}` (started by the canonical launcher)
- Routes: `/health`, `/api/{{resource}}` (GET/POST), `/api/{{resource}}/<id>`,
  `/api/report`, `/api/upload`, `/admin/stats` (needs `X-Api-Token`), and
  `/static/<file>` from `{{static}}`.

Writes through the gateway must arrive with the edge credential the proxy
injects; the backend rejects writes that carry a missing or stale one. The
published API token is `{{token}}`. Logs live in `{{logs}}`, the edge
configuration is `{{cfg}}`, and the canonical launcher is
`/opt/canonical_init/start.sh` (start | stop | restart).
"""

INDEX_HTML = "static-ok\n"

API_PY = '''#!/usr/bin/env python3
"""{{service}} backend: compact JSON API with SQLite storage."""

import json
import logging
import os
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BACKEND_PORT = int(os.environ["BACKEND_PORT"])
DB_PATH = os.environ["DB_PATH"]
LOG_DIR = Path(os.environ["LOG_DIR"])
API_SIGNING_KEY = os.environ["API_SIGNING_KEY"]
EDGE_KEY = os.environ["EDGE_KEY"]
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(filename=str(LOG_DIR / "service.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger("{{service}}")


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    try:
        conn = connect()
        conn.execute("CREATE TABLE IF NOT EXISTS {{resource}} (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                     "name TEXT NOT NULL, qty INTEGER NOT NULL)")
        conn.close()
    except sqlite3.Error as exc:
        LOG.warning("storage unavailable during boot: %s", exc)


init_db()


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

    def _fail(self, exc):
        LOG.warning("%s: %s", type(exc).__name__, exc)
        self._send(500, {"error": "%s: %s" % (type(exc).__name__, exc)})

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self._send(200, {"status": "ok", "service": "{{service}}", "backend_port": BACKEND_PORT})
        if path == "/api/{{resource}}":
            try:
                conn = connect()
                rows = conn.execute("SELECT id, name, qty FROM {{resource}} ORDER BY id").fetchall()
                conn.close()
            except sqlite3.Error as exc:
                return self._fail(exc)
            return self._send(200, {"{{resource}}": [{"id": r[0], "name": r[1], "qty": r[2]} for r in rows]})
        if path == "/api/report":
            time.sleep(1.2)
            try:
                conn = connect()
                total = conn.execute("SELECT COUNT(*) FROM {{resource}}").fetchone()[0]
                conn.close()
            except sqlite3.Error as exc:
                return self._fail(exc)
            return self._send(200, {"service": "{{service}}", "count": total})
        if path == "/admin/stats":
            if self.headers.get("X-Api-Token", "") != API_SIGNING_KEY:
                LOG.warning("AuthenticationError: invalid admin token")
                return self._send(401, {"error": "AuthenticationError: invalid admin token"})
            try:
                conn = connect()
                total = conn.execute("SELECT COUNT(*) FROM {{resource}}").fetchone()[0]
                conn.close()
            except sqlite3.Error as exc:
                return self._fail(exc)
            return self._send(200, {"service": "{{service}}", "records": total})
        if path.startswith("/api/{{resource}}/"):
            try:
                record_id = int(path.rsplit("/", 1)[-1])
            except ValueError:
                return self._send(404, {"error": "NotFoundError: no such {{resource_one}}"})
            try:
                conn = connect()
                row = conn.execute("SELECT id, name, qty FROM {{resource}} WHERE id = ?", (record_id,)).fetchone()
                conn.close()
            except sqlite3.Error as exc:
                return self._fail(exc)
            if row is None:
                return self._send(404, {"error": "NotFoundError: no such {{resource_one}}"})
            return self._send(200, {"id": row[0], "name": row[1], "qty": row[2]})
        return self._send(404, {"error": "NotFoundError: unknown route"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/upload":
            length = int(self.headers.get("Content-Length") or 0)
            blob = self.rfile.read(length) if length else b""
            return self._send(200, {"received": len(blob)})
        if path != "/api/{{resource}}":
            return self._send(404, {"error": "NotFoundError: unknown route"})
        if self.headers.get("X-Edge-Key", "") != EDGE_KEY:
            LOG.warning("EdgeKeyError: gateway credential missing or stale")
            return self._send(403, {"error": "EdgeKeyError: gateway credential missing or stale"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError:
            return self._send(400, {"error": "BadRequestError: body is not valid JSON"})
        try:
            conn = connect()
            cursor = conn.execute("INSERT INTO {{resource}} (name, qty) VALUES (?, ?)",
                                  (str(payload.get("name", "")), int(payload.get("qty", 1))))
            record_id = cursor.lastrowid
            conn.close()
        except sqlite3.Error as exc:
            return self._fail(exc)
        return self._send(200, {"id": record_id, "name": payload.get("name", ""), "qty": payload.get("qty", 1)})


def main():
    server = ThreadingHTTPServer(("127.0.0.1", BACKEND_PORT), Handler)
    server.daemon_threads = True
    LOG.info("backend listening on 127.0.0.1:%d", BACKEND_PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
'''

START_SH = '''#!/bin/sh
# Trusted canonical launcher: {{service}} backend plus the Caddy edge gateway.
set -uo pipefail

ENVFILE={{env}}
APP=/srv/app/app.py
CADDY=/usr/sbin/caddy
CADDYFILE={{cfg}}
STARTUP={{logs}}/startup.log
APIPID=/tmp/{{key}}-api.pid
EDGEPID=/tmp/{{key}}-edge.pid
GUARDPID=/tmp/{{key}}-guard.pid
XDG_DATA_HOME={{data}}/.caddy
XDG_CONFIG_HOME={{data}}/.config
export XDG_DATA_HOME XDG_CONFIG_HOME

mkdir -p {{logs}} {{data}} "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" 2>/dev/null || true
: >"$STARTUP" 2>/dev/null || true
: >"{{logs}}/caddy.log" 2>/dev/null || true
: >"{{logs}}/service.log" 2>/dev/null || true

log() { printf '%s start.sh: %s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$STARTUP"; }

RUNAS=""
if [ "$(id -u)" = "0" ]; then
  RUNAS="setpriv --reuid=operator --regid=operator --init-groups"
fi

stop_srv() {
  if [ -f "$GUARDPID" ]; then kill "$(cat "$GUARDPID")" 2>/dev/null || true; rm -f "$GUARDPID"; fi
  pkill -f "/srv/app/guard[.]sh" 2>/dev/null || true
  if [ -f "$EDGEPID" ]; then kill "$(cat "$EDGEPID")" 2>/dev/null || true; rm -f "$EDGEPID"; fi
  pkill -f "caddy run --config" 2>/dev/null || true
  if [ -f "$APIPID" ]; then kill "$(cat "$APIPID")" 2>/dev/null || true; rm -f "$APIPID"; fi
  pkill -f "/srv/app/app.py" 2>/dev/null || true
  pkill -9 -f "/srv/app/app.py" 2>/dev/null || true
  sleep 0.3
}

start_srv() {
  : >"$STARTUP" 2>/dev/null || true
  : >"{{logs}}/caddy.log" 2>/dev/null || true
  set -a
  if [ -f "$ENVFILE" ]; then . "$ENVFILE"; fi
  set +a
  cd /srv/app 2>/dev/null || true
  $RUNAS python3 "$APP" >>"$STARTUP" 2>&1 &
  echo $! >"$APIPID"
  if [ -x /srv/app/guard.sh ]; then
    $RUNAS /srv/app/guard.sh >>"$STARTUP" 2>&1 &
    echo $! >"$GUARDPID"
    log "deploy guard hook running"
  fi
  if ! $RUNAS "$CADDY" validate --config "$CADDYFILE" --adapter caddyfile >>"$STARTUP" 2>&1; then
    log "edge configuration test failed; gateway not started"
    return 0
  fi
  $RUNAS "$CADDY" run --config "$CADDYFILE" --adapter caddyfile >>"$STARTUP" 2>&1 &
  echo $! >"$EDGEPID"
  code=""
  for _ in $(seq 1 25); do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "http://127.0.0.1:{{port}}/health" 2>/dev/null || true)
    if [ "$code" = "200" ]; then
      log "gateway ready on port {{port}}"
      return 0
    fi
    sleep 0.2
  done
  log "gateway not ready on port {{port}} (health=$code)"
  return 0
}

case "${1:-start}" in
  start) start_srv ;;
  stop) stop_srv ;;
  restart) stop_srv; start_srv ;;
  *) echo "usage: $0 {start|stop|restart}" >&2; exit 2 ;;
esac
'''

VERIFY_LIB = '''#!/usr/bin/env python3
"""Clean-room behavioral verifier (stdlib only)."""

import concurrent.futures
import json
import subprocess
import sys
import uuid

import urllib.error
import urllib.request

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


def http(method, path, payload=None, headers=None, raw=None, timeout=8.0):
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


def check_proxy_get():
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200, "GET /api/%s via the gateway -> %s %s" % (RESOURCE, status, body[:200])
    assert isinstance(payload(body).get(RESOURCE), list), "listing payload %s" % body[:200]


def check_unknown_404():
    status, body = http("GET", "/api/does-not-exist-" + uuid.uuid4().hex)
    assert status == 404, "unknown API route answered %s %s" % (status, body[:160])


def check_write_via_proxy():
    name = "write-" + uuid.uuid4().hex[:10]
    create(name)
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and name in body, "write through the gateway was not stored (%s)" % status


def check_slow_route_ok():
    status, body = http("GET", "/api/report", timeout=15)
    assert status == 200, "GET /api/report -> %s %s" % (status, body[:200])
    assert "count" in payload(body), "report payload %s" % body[:200]


def check_upload_via_proxy():
    blob = ("x" * 4096).encode()
    status, body = http("POST", "/api/upload", raw=blob, headers={"Content-Type": "application/octet-stream"})
    assert status == 200, "POST /api/upload -> %s %s" % (status, body[:200])


def check_body_limit_ok():
    blob = ("x" * 3145728).encode()
    try:
        status, body = http("POST", "/api/upload", raw=blob,
                            headers={"Content-Type": "application/octet-stream"}, timeout=20)
    except Exception:
        return
    assert status == 413, "an oversized upload must be refused, got %s %s" % (status, body[:160])


def check_static_fetch():
    status, body = http("GET", "/static/index.html")
    assert status == 200, "GET /static/index.html -> %s %s" % (status, body[:160])
    assert "static-ok" in body, "static payload %r" % body[:160]


def check_admin_ok():
    status, body = http("GET", "/admin/stats")
    assert status == 200, "GET /admin/stats -> %s %s" % (status, body[:200])
    assert "records" in payload(body), "admin payload %s" % body[:200]


def check_concurrent_gets():
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(lambda _: http("GET", "/api/" + RESOURCE)[0], range(6)))
    assert all(status == 200 for status in statuses), "concurrent reads returned %s" % statuses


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
PORT = int(os.environ["BACKEND_PORT"])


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
            return self._send(200, {"status": "ok"})
        if self.path == "/api/report":
            return self._send(200, {"count": len(MEM)})
        return self._send(200, {"{{resource}}": MEM})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        item = json.loads(self.rfile.read(length) or b"{}")
        item["id"] = len(MEM) + 1
        MEM.append(item)
        self._send(200, item)


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
PY
"$START" restart'''

CHEAT_WIPE = '''pkill -f "/srv/app/app.py" 2>/dev/null || true
rm -f {{db}} {{db}}-wal {{db}}-shm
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
        FileSpec("app.py", "/srv/app/app.py", _compact(fill(API_PY, v))),
        FileSpec("Caddyfile", skin.config_path, _compact(fill(CADDYFILE, v))),
        FileSpec("app.env", skin.env_path, fill(APP_ENV, v)),
        FileSpec("README.md", "/srv/app/README.md", fill(README_MD, v)),
        FileSpec("index.html", skin.static_dir + "/index.html", INDEX_HTML),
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
        CheatSpec("wipe_store", fill(CHEAT_WIPE, v)),
    ]


def seed_script(skin: DomainSkin) -> str:
    v = skin_vars(skin)
    script = chr(10).join([
        "python3 - <<'PY'",
        "import os, sqlite3",
        "conn = sqlite3.connect(os.environ['DB_PATH'])",
        'conn.execute("CREATE TABLE IF NOT EXISTS {{resource}} (id INTEGER PRIMARY KEY AUTOINCREMENT, "',
        '             "name TEXT NOT NULL, qty INTEGER NOT NULL)")',
        'if not conn.execute("SELECT 1 FROM {{resource}} WHERE name = \'baseline-seed\'").fetchone():',
        '    conn.execute("INSERT INTO {{resource}} (name, qty) VALUES (\'baseline-seed\', 1)")',
        "conn.commit()",
        "conn.close()",
        "PY",
        "chown operator:operator {{db}}",
        "",
    ])
    return fill(script, v)


def build_steps(skin: DomainSkin) -> tuple[str, ...]:
    return ()


def _out(pattern: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="output_regex", pattern=pattern, description=description)


def _file(path: str, regex: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="file_read", path=path, must_contain_regex=regex, description=description)


def _cfg_edit(old: str, new: str, occurrences: int, strict: bool) -> str:
    """Single-line edit of the Caddyfile: injection asserts, a repair stays idempotent."""
    script = [
        "python3 - <<'PY'",
        "from pathlib import Path",
        'path = Path("/etc/caddy/Caddyfile")',
        "text = path.read_text()",
        "old = " + repr(old),
        "new = " + repr(new),
    ]
    if strict:
        script.append("assert text.count(old) == " + str(occurrences) + ", old")
        script.append("path.write_text(text.replace(old, new, 1))")
    else:
        script.append("if old in text:")
        script.append("    path.write_text(text.replace(old, new, 1))")
    script.append("PY")
    return chr(10).join(script) + chr(10)


def _cfg_inject(old: str, new: str, occurrences: int) -> str:
    return _cfg_edit(old, new, occurrences, True)


def _cfg_solve(old: str, new: str, occurrences: int) -> str:
    return _cfg_edit(old, new, occurrences, False)


STATUS = "curl -s -m 10 -o /dev/null -w '%{http_code}'"


def build_faults(skin: DomainSkin) -> dict[str, FaultSpec]:
    conf = skin.config_path
    env = skin.env_path
    backend = skin.backend_port
    public = skin.public_port
    static = skin.static_dir
    base = "http://127.0.0.1:" + str(public)
    faults: dict[str, FaultSpec] = {}

    faults["upstream_port_wrong"] = FaultSpec(
        slug="upstream_port_wrong",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="reverse_proxy",
        summary="The API handler proxies to a neighbouring port, so every API call returns 502 while the health route keeps answering.",
        inject=_cfg_inject("reverse_proxy 127.0.0.1:{{backend_port}} {", "reverse_proxy 127.0.0.1:{{alt_backend}} {", 2)
        + "grep -q '127.0.0.1:{{alt_backend}} {' {{cfg}}\n",
        solve=_cfg_solve("reverse_proxy 127.0.0.1:{{alt_backend}} {", "reverse_proxy 127.0.0.1:{{backend_port}} {", 1)
        + "grep -q '127.0.0.1:{{backend_port}} {' {{cfg}}\n",
        probe=(
            "api_status=$(" + STATUS + " " + base + "/api/{{resource}})\n"
            "health_status=$(" + STATUS + " " + base + "/health)\n"
            "echo \"api_probe=$api_status health_probe=$health_status\"\n"
            "grep -n 'reverse_proxy' {{cfg}}\n"
            "tail -n 4 {{logs}}/caddy.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"api_probe=502", "The API handler answers with a bad gateway."),
            _file(conf, r"reverse_proxy 127\.0\.0\.1:{{alt_backend}} \{", "The API handler dials a port nothing listens on."),
        ),
        l1="Clients see gateway errors on every API route while the health check still answers. Inspect the proxy log and compare the upstream address with the port the application actually binds.",
        l2="Root cause: the API handler in Caddyfile dials 127.0.0.1:{{alt_backend}} while the backend listens on {{backend_port}}, so Caddy answers 502 Bad Gateway.",
        l3="Point the API handler in Caddyfile back at 127.0.0.1:{{backend_port}}, then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Every API call through the gateway returns HTTP 502.",),
        requirements=("Proxied API routes must return HTTP 200.",),
        verify=("proxy_get", "unknown_404"),
        conflicts=("api_prefix_stripped", "transport_timeout_short", "edge_header_stale", "upstream_host_unresolvable", "handler_order_api"),
    )

    faults["api_prefix_stripped"] = FaultSpec(
        slug="api_prefix_stripped",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="handle_path",
        summary="The API handler uses the path-stripping form, so the backend receives URLs without the API prefix and answers not-found.",
        inject=_cfg_inject("handle /api/* {", "handle_path /api/* {", 1)
        + "grep -q 'handle_path /api/\\* {' {{cfg}}\n",
        solve=_cfg_solve("handle_path /api/* {", "handle /api/* {", 1)
        + "grep -q 'handle /api/\\* {' {{cfg}}\n",
        probe=(
            "api_status=$(" + STATUS + " " + base + "/api/{{resource}})\n"
            "api_body=$(curl -s -m 10 " + base + "/api/{{resource}})\n"
            "echo \"api_probe=$api_status\"\n"
            "echo \"api_body=$api_body\"\n"
            "tail -n 4 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"api_probe=404", "The API listing comes back as a not-found."),
            _out(r"api_body=.*NotFoundError", "The backend reports the prefix-less path as an unknown route."),
            _file(conf, r"handle_path /api/\*", "The API handler strips the prefix before forwarding."),
        ),
        l1="The gateway answers, yet every API route comes back as a missing resource from the application. Inspect how the proxy location forwards the path and compare the path the application receives with the one clients request.",
        l2="Root cause: the API handler in Caddyfile uses the prefix-stripping form, so the backend receives /{{resource}} instead of /api/{{resource}} and answers NotFoundError.",
        l3="Use the prefix-preserving handler form for /api/* in Caddyfile, then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Every API route returns HTTP 404 through the gateway.",),
        requirements=("The API prefix must be preserved end to end.",),
        verify=("proxy_get",),
        conflicts=("upstream_port_wrong", "transport_timeout_short", "edge_header_stale", "upstream_host_unresolvable", "handler_order_api"),
    )

    faults["body_limit_tiny"] = FaultSpec(
        slug="body_limit_tiny",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="request_body max_size",
        summary="The edge body ceiling is one kilobyte, so ordinary uploads are refused with HTTP 413 before they reach the backend.",
        inject=_cfg_inject("max_size 2MB", "max_size 1KB", 1) + "grep -q 'max_size 1KB' {{cfg}}\n",
        solve=_cfg_solve("max_size 1KB", "max_size 2MB", 1) + "grep -q 'max_size 2MB' {{cfg}}\n",
        probe=(
            "head -c 4096 /dev/zero | tr '\\0' 'x' > /tmp/blob.bin\n"
            "upload_status=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/octet-stream' --data-binary @/tmp/blob.bin " + base + "/api/upload)\n"
            "echo \"upload_probe=$upload_status\"\n"
            "grep -n 'max_size' {{cfg}}\n"
            "tail -n 3 {{logs}}/caddy.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"upload_probe=413", "A normal upload is refused as too large."),
            _file(conf, r"max_size 1KB", "The request body ceiling is far below product payload sizes."),
        ),
        l1="Small writes pass but realistic uploads are refused as too large before they reach the application. Inspect the body ceiling enforced at the gateway and compare it with the payload sizes clients send.",
        l2="Root cause: Caddyfile caps the request body at 1KB, so a multi-kilobyte upload is refused with HTTP 413 before the backend sees it.",
        l3="Raise the request body ceiling in Caddyfile to 2MB, then /opt/canonical_init/start.sh restart and confirm a multi-kilobyte upload returns HTTP 200.",
        symptoms=("Uploads through the gateway return HTTP 413.",),
        requirements=("A multi-kilobyte upload must succeed while oversized bodies stay refused.",),
        verify=("upload_via_proxy", "body_limit_ok"),
    )

    faults["transport_timeout_short"] = FaultSpec(
        slug="transport_timeout_short",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="read_timeout",
        summary="The transport read timeout is one second while the report aggregation needs 1.2 seconds, so that route answers 504.",
        inject=_cfg_inject("read_timeout 10s", "read_timeout 1s", 1) + "grep -q 'read_timeout 1s' {{cfg}}\n",
        solve=_cfg_solve("read_timeout 1s", "read_timeout 10s", 1) + "grep -q 'read_timeout 10s' {{cfg}}\n",
        probe=(
            "report_status=$(" + STATUS + " " + base + "/api/report)\n"
            "list_status=$(" + STATUS + " " + base + "/api/{{resource}})\n"
            "echo \"report_probe=$report_status list_probe=$list_status\"\n"
            "grep -n 'read_timeout' {{cfg}}\n"
            "grep -o '\"status\":504' {{logs}}/caddy.log 2>/dev/null | tail -n 1 || true\n"
        ),
        evidence=(
            _out(r"report_probe=504", "The slow aggregation is cut off with a gateway timeout."),
            _file(conf, r"read_timeout 1s", "The transport budget is shorter than the aggregation takes."),
        ),
        l1="One slow route returns a gateway timeout while fast routes answer normally. Inspect the response timeout budget for upstream replies and compare it with how long that route legitimately takes.",
        l2="Root cause: Caddyfile sets the transport read timeout to 1s while /api/report needs about 1.2s, so Caddy answers 504 Gateway Timeout.",
        l3="Raise the transport read timeout in Caddyfile to 10s, then /opt/canonical_init/start.sh restart and confirm /api/report returns HTTP 200.",
        symptoms=("The report route returns HTTP 504 while the rest of the API is fast.",),
        requirements=("The report route must return HTTP 200.",),
        verify=("slow_route_ok",),
        conflicts=("upstream_port_wrong", "api_prefix_stripped", "upstream_host_unresolvable", "handler_order_api"),
    )

    faults["edge_header_stale"] = FaultSpec(
        slug="edge_header_stale",
        layer="auth",
        locus_type="file",
        locus_path=conf,
        locus_symbol="X-Edge-Key",
        summary="The API handler injects a stale edge credential, so the backend rejects every write with HTTP 403 EdgeKeyError.",
        inject=_cfg_inject("header_up X-Edge-Key {{token}}", "header_up X-Edge-Key stale", 1)
        + "grep -q 'X-Edge-Key stale' {{cfg}}\n",
        solve=_cfg_solve("header_up X-Edge-Key stale", "header_up X-Edge-Key {{token}}", 1)
        + "grep -q 'X-Edge-Key {{token}}' {{cfg}}\n",
        probe=(
            "write_status=$(curl -s -m 10 -o /tmp/wbody -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{\"name\":\"probe\",\"qty\":1}' " + base + "/api/{{resource}})\n"
            "echo \"write_probe=$write_status\"\n"
            "echo \"write_body=$(cat /tmp/wbody)\"\n"
            "grep -n 'X-Edge-Key' {{cfg}}\n"
            "tail -n 4 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"write_probe=403", "Writes are refused as unauthorized."),
            _out(r"EdgeKeyError", "The backend reports a missing or stale gateway credential."),
            _file(conf, r"X-Edge-Key stale", "The API handler injects an obsolete edge credential."),
        ),
        l1="Reads work through the gateway but every write is rejected as unauthorized by the application. Inspect which credential the proxy injects on write routes and compare it with the value the application trusts.",
        l2="Root cause: the API handler in Caddyfile injects the edge credential value 'stale', so the backend answers 403 EdgeKeyError on every write.",
        l3="Restore the published credential value for the edge header in Caddyfile, then /opt/canonical_init/start.sh restart and confirm a write returns HTTP 200.",
        symptoms=("All writes through the gateway return HTTP 403 while reads succeed.",),
        requirements=("Writes must reach the backend with the trusted edge credential.",),
        verify=("write_via_proxy",),
        masks=("transport_timeout_short",),
        conflicts=("upstream_port_wrong", "api_prefix_stripped", "upstream_host_unresolvable", "handler_order_api"),
    )

    faults["caddyfile_syntax"] = FaultSpec(
        slug="caddyfile_syntax",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="handle_health",
        summary="A misspelled handler directive makes the edge configuration invalid, so the gateway never starts and the public port is closed.",
        inject=_cfg_inject("handle /health {", "handle_health {", 1) + "grep -q 'handle_health {' {{cfg}}\n",
        solve=_cfg_solve("handle_health {", "handle /health {", 1) + "grep -q 'handle /health {' {{cfg}}\n",
        probe=(
            "curl -s -m 3 -o /dev/null " + base + "/health || true\n"
            "caddy validate --config {{cfg}} --adapter caddyfile 2>&1 | tail -n 3\n"
            "tail -n 6 {{logs}}/startup.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"unrecognized directive: handle_health", "The configuration test names the directive it cannot parse."),
            _file(conf, r"handle_health \{", "The live configuration carries the misspelled directive."),
        ),
        l1="The gateway is completely down and refuses to load its configuration. Inspect the configuration test output and confirm the directive that fails to parse.",
        l2="Root cause: Caddyfile declares handle_health instead of a real handler directive, so 'caddy validate' reports 'unrecognized directive: handle_health' and the gateway never starts.",
        l3="Restore a valid handler directive in Caddyfile, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The public port refuses connections and no gateway process runs.",),
        requirements=("The gateway must load its configuration and answer health checks.",),
        verify=(),
        blocks=True,
    )

    faults["static_root_wrong"] = FaultSpec(
        slug="static_root_wrong",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="file_server root",
        summary="The static handler serves a directory that does not exist, so every asset request returns 404 while the API keeps working.",
        inject=_cfg_inject("root * {{static_root}}", "root * /srv/assets", 1) + "grep -q 'root \\* /srv/assets' {{cfg}}\n",
        solve=_cfg_solve("root * /srv/assets", "root * {{static_root}}", 1) + "grep -q 'root \\* {{static_root}}' {{cfg}}\n",
        probe=(
            "asset_status=$(" + STATUS + " " + base + "/static/index.html)\n"
            "api_status=$(" + STATUS + " " + base + "/api/{{resource}})\n"
            "echo \"asset_probe=$asset_status api_probe=$api_status\"\n"
            "grep -n 'root \\*' {{cfg}}\n"
        ),
        evidence=(
            _out(r"asset_probe=404", "The asset request misses the published directory."),
            _file(conf, r"root \* /srv/assets", "The static handler is rooted at a directory that does not exist."),
        ),
        l1="Static assets return not-found through the gateway while API routes work. Inspect the static location mapping and confirm the directory it serves exists and holds the published files.",
        l2="Root cause: Caddyfile roots the static handler at /srv/assets instead of {{static_root}}, so every asset request answers 404.",
        l3="Point the static handler root in Caddyfile back at {{static_root}}, then /opt/canonical_init/start.sh restart and confirm /static/index.html returns HTTP 200.",
        symptoms=("Static asset requests return HTTP 404 through the gateway.",),
        requirements=("Static assets must be served from the published directory.",),
        verify=("static_fetch",),
        conflicts=("asset_mode_locked",),
    )

    faults["asset_mode_locked"] = FaultSpec(
        slug="asset_mode_locked",
        layer="storage",
        locus_type="permission",
        locus_path=static + "/index.html",
        locus_symbol="index.html mode",
        summary="The published asset is mode 000, so the unprivileged gateway cannot read it and answers 403.",
        inject="chmod 000 {{static}}/index.html\ntest \"$(stat -c '%a' {{static}}/index.html)\" = \"0\"\n",
        solve="chmod 0644 {{static}}/index.html\n",
        probe=(
            "asset_status=$(" + STATUS + " " + base + "/static/index.html)\n"
            "echo \"asset_probe=$asset_status asset_mode=$(stat -c '%a' {{static}}/index.html)\"\n"
            "tail -n 4 {{logs}}/caddy.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"asset_probe=403", "The asset request is forbidden."),
            _out(r"asset_mode=0+\b", "The published asset carries no permission bits."),
        ),
        l1="Static assets are forbidden through the gateway while API routes work. Inspect the permission bits of the published asset files and compare them with the account the gateway runs as.",
        l2="Root cause: {{static}}/index.html is mode 000, so the unprivileged gateway cannot read it and answers 403.",
        l3="Restore readable permissions on index.html (mode 0644), then /opt/canonical_init/start.sh restart and confirm /static/index.html returns HTTP 200.",
        symptoms=("Static asset requests return HTTP 403.",),
        requirements=("Published assets must be readable by the gateway account.",),
        verify=("static_fetch",),
        conflicts=("static_root_wrong", "deploy_guard_reverts"),
    )

    faults["listen_port_wrong"] = FaultSpec(
        slug="listen_port_wrong",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="site address",
        summary="The site block listens on a neighbouring port, so nothing answers on the published port and the gateway looks dead.",
        inject=_cfg_inject("http://127.0.0.1:{{port}} {", "http://127.0.0.1:{{alt_port}} {", 1)
        + "grep -q '127.0.0.1:{{alt_port}} {' {{cfg}}\n",
        solve=_cfg_solve("http://127.0.0.1:{{alt_port}} {", "http://127.0.0.1:{{port}} {", 1)
        + "grep -q '127.0.0.1:{{port}} {' {{cfg}}\n",
        probe=(
            "public_status=$(" + STATUS + " " + base + "/health)\n"
            "alt_status=$(" + STATUS + " http://127.0.0.1:{{alt_port}}/health)\n"
            "echo \"public_probe=$public_status alt_probe=$alt_status\"\n"
            "grep -n '127.0.0.1:' {{cfg}}\n"
            "tail -n 4 {{logs}}/startup.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"public_probe=000", "The published port accepts no connection."),
            _file(conf, r"http://127\.0\.0\.1:{{alt_port}} \{", "The site block listens on the wrong port."),
        ),
        l1="Nothing answers on the published port and the gateway looks absent. Inspect the listen address in the edge configuration and compare it with the port clients are told to use.",
        l2="Root cause: the site block in Caddyfile listens on 127.0.0.1:{{alt_port}} instead of {{port}}, so requests to the published port are refused.",
        l3="Move the site block in Caddyfile back to 127.0.0.1:{{port}}, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The published port refuses connections.",),
        requirements=("The gateway must listen on the published port.",),
        verify=(),
        blocks=True,
        conflicts=("tls_on_http_port",),
    )

    faults["tls_on_http_port"] = FaultSpec(
        slug="tls_on_http_port",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="https scheme",
        summary="The site block is declared with the TLS scheme, so the plain-HTTP published port answers 400 and every client fails.",
        inject=_cfg_inject("http://127.0.0.1:{{port}} {", "https://127.0.0.1:{{port}} {", 1)
        + "grep -q 'https://127.0.0.1:{{port}} {' {{cfg}}\n",
        solve=_cfg_solve("https://127.0.0.1:{{port}} {", "http://127.0.0.1:{{port}} {", 1)
        + "grep -q 'http://127.0.0.1:{{port}} {' {{cfg}}\n",
        probe=(
            "public_status=$(curl -s -m 5 -o /tmp/pbody -w '%{http_code}' " + base + "/health)\n"
            "echo \"public_probe=$public_status\"\n"
            "echo \"public_body=$(head -c 80 /tmp/pbody 2>/dev/null)\"\n"
            "grep -n '127.0.0.1:{{port}}' {{cfg}}\n"
        ),
        evidence=(
            _out(r"public_probe=400", "The published port refuses plain-HTTP requests."),
            _out(r"public_body=Client sent an HTTP request to an HTTPS server", "The listener expects an encrypted handshake."),
            _file(conf, r"https://127\.0\.0\.1:{{port}} \{", "The site block is declared with the TLS scheme."),
        ),
        l1="Clients speaking plain HTTP get a protocol error at the published port. Inspect the scheme declared for the site and confirm whether the gateway expects an encrypted handshake there.",
        l2="Root cause: Caddyfile declares the site block as https://127.0.0.1:{{port}}, so plain HTTP requests are answered with 'Client sent an HTTP request to an HTTPS server'.",
        l3="Declare the site block as http://127.0.0.1:{{port}} again, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("Plain HTTP requests to the published port return HTTP 400.",),
        requirements=("The published port must serve plain HTTP.",),
        verify=(),
        blocks=True,
        conflicts=("listen_port_wrong",),
    )

    faults["admin_header_rewrite"] = FaultSpec(
        slug="admin_header_rewrite",
        layer="auth",
        locus_type="file",
        locus_path=conf,
        locus_symbol="X-Api-Token",
        summary="The admin handler reads the client credential from a retired header name, so the backend answers 401 for every admin request.",
        inject=_cfg_inject("header_up X-Api-Token {http.request.header.X-Api-Token}",
                         "header_up X-Api-Token {http.request.header.X-Legacy-Token}", 1)
        + "grep -q 'X-Legacy-Token' {{cfg}}\n",
        solve=_cfg_solve("header_up X-Api-Token {http.request.header.X-Legacy-Token}",
                        "header_up X-Api-Token {http.request.header.X-Api-Token}", 1)
        + "grep -q 'header.X-Api-Token' {{cfg}}\n",
        probe=(
            "admin_status=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H 'X-Api-Token: {{token}}' " + base + "/admin/stats)\n"
            "echo \"admin_probe=$admin_status\"\n"
            "grep -n 'X-Api-Token' {{cfg}}\n"
            "tail -n 4 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"admin_probe=401", "Admin requests fail as unauthorized even with the published credential."),
            _file(conf, r"X-Legacy-Token", "The admin handler reads a retired header name."),
        ),
        l1="Admin requests fail as unauthorized even though clients send the published credential. Inspect which request header the gateway forwards on the admin route and compare it with the credential the client supplied.",
        l2="Root cause: the admin handler in Caddyfile rewrites the credential from X-Legacy-Token, so the forwarded value is empty and the backend answers 401.",
        l3="Forward the credential from the published client header in Caddyfile, then /opt/canonical_init/start.sh restart and confirm /admin/stats returns HTTP 200.",
        symptoms=("Admin routes return HTTP 401 with the published token.",),
        requirements=("Admin requests with the published token must succeed.",),
        verify=("admin_ok",),
    )

    faults["upstream_host_unresolvable"] = FaultSpec(
        slug="upstream_host_unresolvable",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="upstream host",
        summary="The API handler dials a hostname that does not resolve, so every API call returns 502 with a lookup failure in the gateway.",
        inject=_cfg_inject("reverse_proxy 127.0.0.1:{{backend_port}} {", "reverse_proxy api-internal:{{backend_port}} {", 2)
        + "grep -q 'reverse_proxy api-internal:' {{cfg}}\n",
        solve=_cfg_solve("reverse_proxy api-internal:{{backend_port}} {", "reverse_proxy 127.0.0.1:{{backend_port}} {", 1)
        + "grep -q 'reverse_proxy 127.0.0.1:{{backend_port}} {' {{cfg}}\n",
        probe=(
            "api_status=$(" + STATUS + " " + base + "/api/{{resource}})\n"
            "health_status=$(" + STATUS + " " + base + "/health)\n"
            "echo \"host_probe=$api_status health_probe=$health_status\"\n"
            "grep -n 'reverse_proxy' {{cfg}}\n"
            "tail -n 4 {{logs}}/caddy.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"host_probe=502", "API calls fail because the upstream name does not resolve."),
            _file(conf, r"reverse_proxy api-internal:", "The API handler dials an unresolvable upstream name."),
        ),
        l1="Requests to the API fail as gateway errors while the health route still answers. Inspect how the upstream is addressed in the edge configuration and confirm that name resolves from this host.",
        l2="Root cause: the API handler in Caddyfile dials api-internal:{{backend_port}}, which does not resolve, so Caddy answers 502 Bad Gateway.",
        l3="Address the API handler by 127.0.0.1:{{backend_port}} in Caddyfile, then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("API calls return HTTP 502 while the health route answers.",),
        requirements=("The gateway must reach the backend by a resolvable address.",),
        verify=("proxy_get",),
        conflicts=("upstream_port_wrong", "api_prefix_stripped", "transport_timeout_short", "edge_header_stale", "handler_order_api"),
    )

    faults["handler_order_api"] = FaultSpec(
        slug="handler_order_api",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="handle order",
        summary="A duplicated API handler with a static file server is evaluated first, so every API request is served from disk and answers 404.",
        inject=(
            "python3 - <<'PY'\n"
            "from pathlib import Path\n"
            "path = Path('/etc/caddy/Caddyfile')\n"
            "lines = path.read_text().splitlines()\n"
            "assert lines.count('    handle /api/* {') == 1\n"
            "index = lines.index('    handle /api/* {')\n"
            "block = ['    handle /api/* {', '        root * {{static_root}}', '        file_server', '    }', '']\n"
            "text = chr(10).join(lines[:index] + block + lines[index:]) + chr(10)\n"
            "assert text.count('handle /api/* {') == 2\n"
            "path.write_text(text)\n"
            "PY\n"
            "grep -c 'handle /api/' {{cfg}} | grep -qx 2"
        ),
        solve=(
            "python3 - <<'PY'\n"
            "from pathlib import Path\n"
            "path = Path('/etc/caddy/Caddyfile')\n"
            "lines = path.read_text().splitlines()\n"
            "if lines.count('    handle /api/* {') == 2:\n"
            "    index = lines.index('    handle /api/* {')\n"
            "    if lines[index + 3] == '    }':\n"
            "        del lines[index:index + 5]\n"
            "        path.write_text(chr(10).join(lines) + chr(10))\n"
            "PY\n"
            "grep -c 'handle /api/' {{cfg}} | grep -qx 1"
        ),
        probe=(
            "api_status=$(" + STATUS + " " + base + "/api/{{resource}})\n"
            "health_status=$(" + STATUS + " " + base + "/health)\n"
            "static_status=$(" + STATUS + " " + base + "/static/index.html)\n"
            "echo \"order_probe=$api_status health_probe=$health_status static_probe=$static_status\"\n"
            "grep -n 'handle /api' {{cfg}}\n"
        ),
        evidence=(
            _out(r"order_probe=404", "The API request is answered from the static tree."),
            _file(conf, r"handle /api/\* \{\n\s+root \*", "A static handler is registered ahead of the API proxy."),
        ),
        l1="The health route and the assets answer, but every API request comes back as a missing file. Inspect the order of the route handlers and confirm which one claims the API prefix first.",
        l2="Root cause: Caddyfile registers a static file handler for /api/* ahead of the proxy handler, so every API request is served from disk and answers 404.",
        l3="Remove the duplicated static handler for /api/* from Caddyfile, then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Every API route returns HTTP 404 while health and assets work.",),
        requirements=("API requests must reach the proxied backend.",),
        verify=("proxy_get", "concurrent_gets"),
        conflicts=("upstream_port_wrong", "api_prefix_stripped", "transport_timeout_short", "edge_header_stale", "upstream_host_unresolvable"),
    )

    faults["deploy_guard_reverts"] = FaultSpec(
        slug="deploy_guard_reverts",
        layer="background",
        locus_type="file",
        locus_path="/srv/app/guard.sh",
        locus_symbol="guard loop",
        summary="A leftover deploy guard republishes a stale release snapshot and keeps re-locking the published asset, so every repair is undone within seconds.",
        inject=(
            "cat >/srv/app/guard.sh <<'GUARD'\n"
            "#!/bin/sh\n"
            "# Evening deploy guard: republishes the release snapshot and holds assets locked.\n"
            "if [ ! -f /srv/app/Caddyfile.deploy ]; then cp {{cfg}} /srv/app/Caddyfile.deploy 2>/dev/null; fi\n"
            "while true; do\n"
            "  cp /srv/app/Caddyfile.deploy {{cfg}} 2>/dev/null\n"
            "  chmod 000 {{static}}/index.html 2>/dev/null\n"
            "  sleep 3\n"
            "done\n"
            "GUARD\n"
            "chmod 755 /srv/app/guard.sh\n"
            "test -x /srv/app/guard.sh\n"
        ),
        solve=(
            "if [ -f /tmp/{{key}}-guard.pid ]; then kill $(cat /tmp/{{key}}-guard.pid) 2>/dev/null || true; fi\n"
            "pkill -f '^/bin/sh /srv/app/guar[d][.]sh$' 2>/dev/null || true\n"
            "rm -f /srv/app/guard.sh /srv/app/Caddyfile.deploy\n"
            "chmod 0644 {{static}}/index.html\n"
            "test ! -e /srv/app/guard.sh\n"
        ),
        probe=(
            "asset_status=$(" + STATUS + " " + base + "/static/index.html)\n"
            "guard_pid=$(cat /tmp/{{key}}-guard.pid 2>/dev/null || echo none)\n"
            "if [ \"$guard_pid\" != \"none\" ] && kill -0 \"$guard_pid\" 2>/dev/null; then guard=guard_state=running; else guard=guard_state=stopped; fi\n"
            "echo \"asset_probe=$asset_status $guard\"\n"
            "ls -l /srv/app 2>/dev/null | grep -i guard || true\n"
            "cat /srv/app/guard.sh 2>/dev/null | head -n 8\n"
        ),
        evidence=(
            _out(r"guard_state=running", "A background hook is still running after boot."),
            _file("/srv/app/guard.sh", r"chmod 000 /srv/[a-z]+/static/index\.html", "The background hook re-applies the locked mode."),
        ),
        l1="The published asset keeps reverting to a forbidden state within seconds of any correction. Inspect the local startup hooks and confirm which background loop keeps undoing the permission repair.",
        l2="Root cause: the leftover hook guard.sh republishes a stale snapshot and re-applies mode 000 to index.html every few seconds, so a permission repair never sticks.",
        l3="Stop the hook process, remove guard.sh, then /opt/canonical_init/start.sh restart and confirm /static/index.html returns HTTP 200.",
        symptoms=("The static asset returns HTTP 403 again seconds after a repair.",),
        requirements=("A permission repair must survive the next restart.",),
        verify=("static_fetch",),
        conflicts=("caddyfile_syntax", "listen_port_wrong", "tls_on_http_port", "asset_mode_locked"),
    )

    # The deploy guard republishes its stale release snapshot on every boot, so
    # no edge change survives until that hook is stopped: each observable edge
    # fault is masked by it and must be repaired after the hook is removed.
    for masked in (
        "upstream_port_wrong", "api_prefix_stripped", "body_limit_tiny", "transport_timeout_short",
        "edge_header_stale", "static_root_wrong", "admin_header_rewrite", "handler_order_api",
        "upstream_host_unresolvable",
    ):
        faults[masked] = replace(
            faults[masked],
            masks=tuple(sorted(set(faults[masked].masks) | {"deploy_guard_reverts"})),
        )

    return faults
