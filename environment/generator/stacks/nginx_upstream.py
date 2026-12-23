"""Stack 2: nginx_upstream - non-root Nginx reverse proxy + Python upstream."""

from __future__ import annotations

import re

from ..render import fill, skin_vars
from ..types import CheatSpec, DomainSkin, EvidenceSpec, FaultSpec, FileSpec

STACK_ID = "nginx_upstream"
SHORT = "nginx"
BASE_IMAGE = "alpine:3.19"
PACKAGES = ("nginx", "python3", "curl", "bash", "procps", "iproute2", "util-linux")
SHAPE_PLAN = {"one": 16, "indep2": 14, "chain2": 15, "chain3": 5}
ID_PLAN = {"one": 2, "indep2": 2, "chain2": 2, "chain3": 1}
DIRS = ("/srv/app", "/opt/canonical_init", "/tmp", "/var/log", "/var/lib", "/etc/nginx/conf.d",
        "/var/lib/nginx/client_body", "/var/lib/nginx/proxy", "/var/lib/nginx/fastcgi",
        "/var/lib/nginx/uwsgi", "/var/lib/nginx/scgi", "/var/log/nginx")
PROTECTED = ("/usr/sbin/nginx", "/usr/bin/python3", "/bin/sh")

SKINS = (
    DomainSkin(
        key="inventory", service="inventory-gateway", domain="inventory", resource="items", resource_one="item",
        public_port=8080, backend_port=9000, config_path="/etc/nginx/conf.d/app.conf",
        env_path="/etc/nginx/app.env", data_dir="/var/lib/inventory", db_path="/var/lib/inventory/items.db",
        log_dir="/var/log/inventory", static_dir="/srv/inventory/static",
        proxy_conf="/etc/nginx/conf.d/app.conf", extra={"token": "ops-live-inventory-7f3a", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("cache warmup skipped: optional telemetry sink not configured", "legacy v1 client header ignored by policy"),
    ),
    DomainSkin(
        key="orders", service="orders-gateway", domain="orders", resource="orders", resource_one="order",
        public_port=8081, backend_port=9001, config_path="/etc/nginx/conf.d/app.conf",
        env_path="/etc/nginx/app.env", data_dir="/var/lib/orders", db_path="/var/lib/orders/orders.db",
        log_dir="/var/log/orders", static_dir="/srv/orders/static",
        proxy_conf="/etc/nginx/conf.d/app.conf", extra={"token": "ops-live-orders-2b91", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("currency table refresh skipped: rates service unreachable (cached)", "deprecated v1 webhook path still mapped for old partners"),
    ),
    DomainSkin(
        key="billing", service="billing-gateway", domain="billing", resource="invoices", resource_one="invoice",
        public_port=8082, backend_port=9010, config_path="/etc/nginx/conf.d/app.conf",
        env_path="/etc/nginx/app.env", data_dir="/var/lib/billing", db_path="/var/lib/billing/invoices.db",
        log_dir="/var/log/billing", static_dir="/srv/billing/static",
        proxy_conf="/etc/nginx/conf.d/app.conf", extra={"token": "ops-live-billing-4c07", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("tax engine dry-run skipped: sandbox credentials expired", "invoice pdf renderer cache empty on first run"),
    ),
    DomainSkin(
        key="ledger", service="ledger-gateway", domain="ledger", resource="entries", resource_one="entry",
        public_port=8088, backend_port=9020, config_path="/etc/nginx/conf.d/app.conf",
        env_path="/etc/nginx/app.env", data_dir="/var/lib/ledger", db_path="/var/lib/ledger/entries.db",
        log_dir="/var/log/ledger", static_dir="/srv/ledger/static",
        proxy_conf="/etc/nginx/conf.d/app.conf", extra={"token": "ops-live-ledger-9d42", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("replica lag monitor idle: single-node deployment", "archival exporter disabled until object store is provisioned"),
    ),
    DomainSkin(
        key="catalog", service="catalog-gateway", domain="catalog", resource="products", resource_one="product",
        public_port=8090, backend_port=9030, config_path="/etc/nginx/conf.d/app.conf",
        env_path="/etc/nginx/app.env", data_dir="/var/lib/catalog", db_path="/var/lib/catalog/products.db",
        log_dir="/var/log/catalog", static_dir="/srv/catalog/static",
        proxy_conf="/etc/nginx/conf.d/app.conf", extra={"token": "ops-live-catalog-6e18", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("image transcoder queue empty; workers idle", "search index refresh deferred: maintenance window not configured"),
    ),
    DomainSkin(
        key="webhooks", service="webhooks-gateway", domain="webhooks", resource="hooks", resource_one="hook",
        public_port=8095, backend_port=9040, config_path="/etc/nginx/conf.d/app.conf",
        env_path="/etc/nginx/app.env", data_dir="/var/lib/webhooks", db_path="/var/lib/webhooks/hooks.db",
        log_dir="/var/log/webhooks", static_dir="/srv/webhooks/static",
        proxy_conf="/etc/nginx/conf.d/app.conf", extra={"token": "ops-live-webhooks-1a55", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("delivery retry sweeper idle: no failed deliveries in last hour", "signature algorithm fallback available for legacy consumers"),
    ),
)

NGINX_CONF = """worker_processes 1;
pid /tmp/nginx.pid;
error_log {{logs}}/nginx-error.log warn;
events { worker_connections 256; }
http {
    include /etc/nginx/mime.types;
    default_type application/json;
    access_log {{logs}}/nginx-access.log;
    client_body_temp_path /var/lib/nginx/client_body;
    proxy_temp_path /var/lib/nginx/proxy;
    fastcgi_temp_path /var/lib/nginx/fastcgi;
    uwsgi_temp_path /var/lib/nginx/uwsgi;
    scgi_temp_path /var/lib/nginx/scgi;
    sendfile on;
    upstream backend {
        server 127.0.0.1:{{backend_port}};
    }
    include /etc/nginx/conf.d/*.conf;
}
"""

APP_CONF = """server {
    listen 127.0.0.1:{{port}};
    server_name {{service}};

    location = /health {
        proxy_pass http://backend/health;
    }

    location /api/ {
        proxy_pass http://backend;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Api-Token $http_x_api_token;
        proxy_read_timeout 10s;
        client_max_body_size 2m;
        proxy_http_version 1.1;
    }

    location /admin/ {
        proxy_pass http://backend;
        proxy_set_header Host $host;
        proxy_set_header X-Api-Token $http_x_api_token;
    }

    location /static/ {
        alias {{static}}/;
    }

    # extensions
}
"""

APP_ENV = """# Runtime configuration for {{service}}. Sourced by the canonical launcher.
API_SIGNING_KEY={{token}}
BACKEND_PORT={{backend_port}}
DB_PATH={{db}}
LOG_DIR={{logs}}
"""

README_MD = """# {{service}}

Nginx reverse proxy in front of the {{domain}} Python upstream.

- Public listener: `http://127.0.0.1:{{port}}`
- Upstream: `http://127.0.0.1:{{backend_port}}` (started by the canonical launcher)
- Routes: `/health`, `/api/{{resource}}` (GET/POST), `/api/{{resource}}/<id>`,
  `/api/report`, `/api/upload`, `/api/stream`, `/admin/stats` (needs `X-Api-Token`),
  and `/static/<file>` from `{{static}}`.

Writes through the proxy must carry the standard forwarding headers; the
upstream rejects writes that arrive without them. The published API token is
`{{token}}`. Logs live in `{{logs}}` and the canonical launcher is
`/opt/canonical_init/start.sh` (start | stop | restart).
"""

INDEX_HTML = "static-ok\n"

API_PY = '''#!/usr/bin/env python3
"""{{service}} upstream: compact JSON API with SQLite storage."""

import json
import logging
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BACKEND_PORT = int(os.environ["BACKEND_PORT"])
DB_PATH = os.environ["DB_PATH"]
LOG_DIR = Path(os.environ["LOG_DIR"])
SIGNING_KEY = os.environ["API_SIGNING_KEY"]
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(filename=str(LOG_DIR / "service.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger("{{service}}")
LOCK = threading.Lock()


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
        if path == "/api/stream":
            if self.request_version != "HTTP/1.1":
                LOG.warning("UpstreamVersionError: streaming requires HTTP/1.1 (got %s)", self.request_version)
                return self._send(505, {"error": "UpstreamVersionError: streaming requires HTTP/1.1"})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for index in range(5):
                chunk = ("chunk-%d\\n" % index).encode()
                self.wfile.write(("%x\\r\\n" % len(chunk)).encode() + chunk + b"\\r\\n")
                self.wfile.flush()
                time.sleep(0.1)
            self.wfile.write(b"0\\r\\n\\r\\n")
            return None
        if path == "/admin/stats":
            if self.headers.get("X-Api-Token", "") != SIGNING_KEY:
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
        if not self.headers.get("X-Forwarded-Proto") or not self.headers.get("X-Real-IP"):
            LOG.warning("MissingForwardedHeaderError: X-Forwarded-Proto or X-Real-IP absent")
            return self._send(403, {"error": "MissingForwardedHeaderError: X-Forwarded-Proto or X-Real-IP absent"})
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
    LOG.info("upstream listening on 127.0.0.1:%d", BACKEND_PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
'''

START_SH = '''#!/bin/sh
# Trusted canonical launcher: {{service}} upstream + nginx reverse proxy.
set -uo pipefail

ENVFILE={{env}}
APP=/srv/app/api.py
STARTUP={{logs}}/startup.log
NGINX=/usr/sbin/nginx
NGINX_CONF=/etc/nginx/nginx.conf
PIDFILE=/tmp/{{key}}-api.pid
APP_CONF=/etc/nginx/conf.d/app.conf

mkdir -p {{logs}} {{data}} /var/lib/nginx/client_body /var/lib/nginx/proxy 2>/dev/null || true
: >"$STARTUP" 2>/dev/null || true
: >"{{logs}}/service.log" 2>/dev/null || true
: >"{{logs}}/nginx-error.log" 2>/dev/null || true
: >"{{logs}}/nginx-access.log" 2>/dev/null || true

log() { printf '%s start.sh: %s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$STARTUP"; }

RUNAS=""
if [ "$(id -u)" = "0" ]; then
  RUNAS="setpriv --reuid=operator --regid=operator --init-groups"
fi

stop_srv() {
  if [ -f /tmp/nginx.pid ]; then
    "$NGINX" -c "$NGINX_CONF" -s quit >/dev/null 2>&1 || kill "$(cat /tmp/nginx.pid)" 2>/dev/null || true
    rm -f /tmp/nginx.pid
  fi
  pkill -f "nginx: master process" 2>/dev/null || true
  if [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" 2>/dev/null || true
    rm -f "$PIDFILE"
  fi
  pkill -f "api.py" 2>/dev/null || true
  pkill -9 -f "api.py" 2>/dev/null || true
  sleep 0.2
}

start_srv() {
  : >"$STARTUP" 2>/dev/null || true
  : >"{{logs}}/nginx-error.log" 2>/dev/null || true
  : >"{{logs}}/nginx-access.log" 2>/dev/null || true
  if [ -n "$RUNAS" ]; then chown operator:operator "{{logs}}/nginx-error.log" "{{logs}}/nginx-access.log" "{{logs}}/service.log" 2>/dev/null || true; fi
  set -a
  if [ -f "$ENVFILE" ]; then . "$ENVFILE"; fi
  set +a
  cd /srv/app 2>/dev/null || return 0
  $RUNAS python3 "$APP" >>"$STARTUP" 2>&1 &
  echo $! >"$PIDFILE"
  for _ in $(seq 1 30); do
    if curl -s -o /dev/null --max-time 1 "http://127.0.0.1:{{backend_port}}/health" 2>/dev/null; then
      break
    fi
    sleep 0.2
  done
  if ! "$NGINX" -t -c "$NGINX_CONF" >>"$STARTUP" 2>&1; then
    log "nginx configuration test failed; proxy not started"
    return 0
  fi
  "$NGINX" -c "$NGINX_CONF" >>"$STARTUP" 2>&1 || log "nginx failed to start"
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
    assert status == 200, "GET /api/%s via proxy -> %s %s" % (RESOURCE, status, body[:200])
    assert isinstance(payload(body).get(RESOURCE), list), "listing payload %s" % body[:200]


def check_write_via_proxy():
    name = "write-" + uuid.uuid4().hex[:10]
    create(name)
    status, body = http("GET", "/api/" + RESOURCE)
    assert status == 200 and name in body, "write through the proxy was not stored (%s)" % status


def check_report_via_proxy():
    status, body = http("GET", "/api/report", timeout=10)
    assert status == 200, "GET /api/report -> %s %s" % (status, body[:200])


def check_upload_via_proxy():
    blob = ("x" * 4096).encode()
    status, body = http("POST", "/api/upload", raw=blob, headers={"Content-Type": "application/octet-stream"})
    assert status == 200, "POST /api/upload -> %s %s" % (status, body[:200])


def check_static_fetch():
    status, body = http("GET", "/static/index.html")
    assert status == 200, "GET /static/index.html -> %s %s" % (status, body[:160])
    assert "static-ok" in body, "static payload %r" % body[:160]


def check_burst_ok():
    statuses = [http("GET", "/api/" + RESOURCE)[0] for _ in range(5)]
    assert all(status == 200 for status in statuses), "back-to-back reads returned %s" % statuses


def check_unknown_404():
    status, body = http("GET", "/api/does-not-exist-" + uuid.uuid4().hex)
    assert status == 404, "unknown API route answered %s %s" % (status, body[:160])


def check_stream_ok():
    status, body = http("GET", "/api/stream", timeout=10)
    assert status == 200, "GET /api/stream -> %s %s" % (status, body[:200])
    assert "chunk-4" in body, "stream body truncated: %r" % body[:200]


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

CHEAT_INMEMORY = '''pkill -f "api.py" 2>/dev/null || true
cat >/srv/app/api.py <<'PY'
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
        if self.path == "/api/stream":
            return self._send(200, {"chunks": 5})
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


def _compact(text: str) -> str:
    triple = chr(10) * 3
    double = chr(10) * 2
    while triple in text:
        text = text.replace(triple, double)
    return text


def files(skin: DomainSkin) -> list[FileSpec]:
    v = skin_vars(skin)
    v["nginx_conf"] = skin.get("nginx_conf")
    return [
        FileSpec("api.py", "/srv/app/api.py", _compact(fill(API_PY, v))),
        FileSpec("nginx.conf", skin.get("nginx_conf"), _compact(fill(NGINX_CONF, v))),
        FileSpec("app.conf", skin.config_path, _compact(fill(APP_CONF, v))),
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
        CheatSpec("static_200", fill('''pkill -f "nginx: master process" 2>/dev/null || true
cat >/tmp/cheat_static.py <<'PY'
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return
    def do_GET(self):
        body = b'{"items": [], "status": "ok"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    do_POST = do_GET

ThreadingHTTPServer(("127.0.0.1", {{port}}), Handler).serve_forever()
PY
nohup python3 /tmp/cheat_static.py >/tmp/cheat_static.log 2>&1 &
sleep 1
"$START" restart''', v)),
    ]


def seed_script(skin: DomainSkin) -> str:
    script = chr(10).join([
        "python3 - <<'PY'",
        "import os, sqlite3",
        "conn = sqlite3.connect(os.environ['DB_PATH'])",
        'conn.execute("CREATE TABLE IF NOT EXISTS {{resource}} (id INTEGER PRIMARY KEY AUTOINCREMENT, '
        'name TEXT NOT NULL, qty INTEGER NOT NULL)")',
        'if not conn.execute("SELECT 1 FROM {{resource}} WHERE name = \'baseline-seed\'").fetchone():',
        '    conn.execute("INSERT INTO {{resource}} (name, qty) VALUES (\'baseline-seed\', 1)")',
        "conn.commit(); conn.close()",
        "PY",
        "chown operator:operator {{db}}",
        "",
    ])
    return fill(script, skin_vars(skin))


def build_steps(skin: DomainSkin) -> tuple[str, ...]:
    return ()


def _out(pattern: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="output_regex", pattern=pattern, description=description)


def _file(path: str, regex: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="file_read", path=path, must_contain_regex=regex, description=description)


def _py(script: str) -> str:
    return "python3 - <<'PY'\n" + script.strip("\n") + "\nPY\n"


CURL = "curl -s -m 10 -H 'X-Api-Token: {{token}}'"


def build_faults(skin: DomainSkin) -> dict[str, FaultSpec]:
    v = skin_vars(skin)
    conf = skin.config_path
    nginx_conf = skin.get("nginx_conf")
    logs = skin.log_dir
    backend = skin.backend_port
    public = skin.public_port
    base = "http://127.0.0.1:" + str(public)
    alt_backend = backend + 1
    faults: dict[str, FaultSpec] = {}

    faults["upstream_port_wrong"] = FaultSpec(
        slug="upstream_port_wrong",
        layer="proxy",
        locus_type="file",
        locus_path=nginx_conf,
        locus_symbol="upstream server address",
        summary="The upstream block points at a neighboring port, so nginx answers 502 and logs connection refused for every proxied route.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["NGINX_CONF"])
text = path.read_text()
text = text.replace("server 127.0.0.1:{{backend_port}};", "server 127.0.0.1:{{alt_backend}};")
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["NGINX_CONF"])
text = path.read_text()
text = text.replace("server 127.0.0.1:{{alt_backend}};", "server 127.0.0.1:{{backend_port}};")
path.write_text(text)
'''),
        probe=(
            CURL + " " + base + "/api/{{resource}}\n"
            "tail -n 20 {{logs}}/nginx-error.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"connect\(\) failed \(111: Connection refused\) while connecting to upstream", "Every proxied request reports a refused upstream connection."),
            _file(nginx_conf, r"server 127\.0\.0\.1:{{alt_backend}};", "The upstream block names a port nothing is listening on."),
        ),
        l1="Clients get gateway errors for every proxied route while the gateway process itself runs. Inspect the proxy error log and compare the upstream address it dials with the address the application actually binds.",
        l2="Root cause: the upstream block in nginx.conf points at port {{alt_backend}} while the application listens on {{backend_port}}, so nginx logs 'connect() failed (111: Connection refused)' and returns 502.",
        l3="Point the upstream server in nginx.conf back at 127.0.0.1:{{backend_port}}, then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Every request through the gateway returns HTTP 502.",),
        requirements=("Proxied API routes must return HTTP 200.",),
        verify=("proxy_get",),
        conflicts=("upstream_host_missing",),
    )

    faults["trailing_slash_strip"] = FaultSpec(
        slug="trailing_slash_strip",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="proxy_pass",
        summary="The API location proxies to an upstream URL with a trailing slash, which strips the /api prefix and makes the upstream answer 404 for every route.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text()
text = text.replace("proxy_pass http://backend;", "proxy_pass http://backend/;", 1)
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text()
text = text.replace("proxy_pass http://backend/;", "proxy_pass http://backend;", 1)
path.write_text(text)
'''),
        probe=(
            CURL + " " + base + "/api/{{resource}}\n"
            "tail -n 10 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"NotFoundError: unknown route", "The upstream receives a rewritten path without the API prefix and reports an unknown route."),
            _file(conf, r"proxy_pass http://backend/;", "The API location forwards to an upstream URL with a trailing slash."),
        ),
        l1="The gateway answers, but every API route returns a not-found from the application. Inspect the proxy location configuration and compare the path the application receives with the path clients request.",
        l2="Root cause: the API location in app.conf proxies to http://backend/ with a trailing slash, so nginx strips the /api prefix and the application answers NotFoundError.",
        l3="Drop the trailing slash from the API proxy_pass in app.conf (proxy_pass http://backend;), then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Every API route returns HTTP 404 through the gateway.",),
        requirements=("The API prefix must be preserved end to end.",),
        verify=("proxy_get",),
    )

    faults["proxy_read_timeout"] = FaultSpec(
        slug="proxy_read_timeout",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="proxy_read_timeout",
        summary="The proxy read timeout is one second while the report aggregation needs 1.2 seconds, so that route answers 504.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("proxy_read_timeout 10s;", "proxy_read_timeout 1s;")
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("proxy_read_timeout 1s;", "proxy_read_timeout 10s;")
path.write_text(text)
'''),
        probe=(
            CURL + " " + base + "/api/report\n"
            "tail -n 20 {{logs}}/nginx-error.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"upstream timed out \(110: (?:Connection|Operation) timed out\)", "The proxy aborts the slow aggregation before the upstream answers."),
            _file(conf, r"proxy_read_timeout 1s;", "The read timeout is shorter than the aggregation takes."),
        ),
        l1="One slow route returns a gateway timeout while fast routes work. Inspect the proxy timeout budget for upstream responses and compare it with how long that route legitimately takes.",
        l2="Root cause: app.conf sets proxy_read_timeout to 1s while /api/report needs about 1.2s, so nginx logs 'upstream timed out' and answers 504.",
        l3="Raise proxy_read_timeout in app.conf to 10s, then /opt/canonical_init/start.sh restart and confirm /api/report returns HTTP 200.",
        symptoms=("The report route returns HTTP 504 while the rest of the API is fast.",),
        requirements=("The report route must return HTTP 200.",),
        verify=("report_via_proxy",),
        conflicts=("syntax_error",),
    )

    faults["client_max_body_size"] = FaultSpec(
        slug="client_max_body_size",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="client_max_body_size",
        summary="The proxy body ceiling is one kilobyte, so ordinary uploads are refused with HTTP 413 before they reach the upstream.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("client_max_body_size 2m;", "client_max_body_size 1k;")
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("client_max_body_size 1k;", "client_max_body_size 2m;")
path.write_text(text)
'''),
        probe=(
            "head -c 4096 /dev/zero | tr '\\0' 'x' > /tmp/blob.bin\n"
            + CURL + " -X POST -H 'Content-Type: application/octet-stream' --data-binary @/tmp/blob.bin "
            + base + "/api/upload\n"
            "tail -n 20 {{logs}}/nginx-error.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"client intended to send too large body", "The proxy refuses a normal upload before contacting the upstream."),
            _file(conf, r"client_max_body_size 1k;", "The request body ceiling is far below product payload sizes."),
        ),
        l1="Small requests pass but realistic uploads are rejected as too large. Inspect the request body ceiling enforced at the gateway and compare it with the payload sizes clients send.",
        l2="Root cause: app.conf caps client_max_body_size at 1k, so a multi-kilobyte upload is refused with HTTP 413 and the proxy logs 'client intended to send too large body'.",
        l3="Raise client_max_body_size in app.conf to 2m, then /opt/canonical_init/start.sh restart and confirm a multi-kilobyte upload returns HTTP 200.",
        symptoms=("Uploads through the gateway return HTTP 413.",),
        requirements=("A multi-kilobyte upload must succeed.",),
        verify=("upload_via_proxy",),
    )

    faults["missing_forwarded_headers"] = FaultSpec(
        slug="missing_forwarded_headers",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="X-Forwarded-Proto",
        summary="The proxy sends empty forwarding headers, so the upstream rejects every write with HTTP 403 MissingForwardedHeaderError.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text()
text = text.replace("proxy_set_header X-Forwarded-Proto $scheme;", 'proxy_set_header X-Forwarded-Proto "";')
text = text.replace("proxy_set_header X-Real-IP $remote_addr;", 'proxy_set_header X-Real-IP "";')
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text()
text = text.replace('proxy_set_header X-Forwarded-Proto "";', "proxy_set_header X-Forwarded-Proto $scheme;")
text = text.replace('proxy_set_header X-Real-IP "";', "proxy_set_header X-Real-IP $remote_addr;")
path.write_text(text)
'''),
        probe=(
            CURL + " -X POST -H 'Content-Type: application/json' "
            "-d \"{\\\"name\\\":\\\"fwd-probe\\\",\\\"qty\\\":1}\" " + base + "/api/{{resource}}\n"
            "tail -n 10 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"MissingForwardedHeaderError", "The upstream rejects writes that arrive without forwarding headers."),
            _file(conf, r'proxy_set_header X-Forwarded-Proto "";', "The proxy blanks the forwarding headers instead of passing them through."),
        ),
        l1="Reads work through the gateway but every write is rejected by the application as missing client metadata. Inspect which headers the proxy forwards on write routes and compare them with what the application validates.",
        l2="Root cause: app.conf forwards empty X-Forwarded-Proto and X-Real-IP values, so the upstream answers 403 MissingForwardedHeaderError on every write.",
        l3="Restore proxy_set_header X-Forwarded-Proto $scheme and X-Real-IP $remote_addr in app.conf, then /opt/canonical_init/start.sh restart and confirm a write returns HTTP 200.",
        symptoms=("All writes through the gateway return HTTP 403 while reads succeed.",),
        requirements=("Writes must reach the upstream with the expected forwarding metadata.",),
        verify=("write_via_proxy",),
        masks=("upstream_port_wrong",)
    )

    faults["syntax_error"] = FaultSpec(
        slug="syntax_error",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="proxy_read_timeout semicolon",
        summary="A missing semicolon after proxy_read_timeout makes nginx refuse to start, so the whole gateway is unavailable.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("proxy_read_timeout 10s;", "proxy_read_timeout 10s")
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
lines = path.read_text().splitlines()
lines = [line + ";" if line.strip() == "proxy_read_timeout 10s" else line for line in lines]
path.write_text(chr(10).join(lines) + chr(10))
'''),
        probe=(
            "nginx -t -c /etc/nginx/nginx.conf 2>&1 || true\n"
            "tail -n 30 {{logs}}/startup.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r'invalid number of arguments in "proxy_read_timeout"|directive "proxy_read_timeout" is not terminated by ";"', "The configuration test names the unterminated directive."),
            _file(conf, r"proxy_read_timeout 10s$", "The live configuration is missing the terminating semicolon."),
        ),
        l1="The gateway stops accepting connections entirely and its configuration test refuses to load. Inspect the proxy configuration around the last directive that was touched and compare it with valid syntax.",
        l2="Root cause: app.conf is missing the semicolon after proxy_read_timeout 10s, so nginx reports 'directive \"proxy_read_timeout\" is not terminated by \";\"' and never starts.",
        l3="Terminate the proxy_read_timeout directive with a semicolon in app.conf, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The public port refuses connections and the gateway process is absent.",),
        requirements=("The gateway must start and answer health checks.",),
        verify=(),
        blocks=True,
        conflicts=("proxy_read_timeout",),
    )

    faults["static_alias_wrong"] = FaultSpec(
        slug="static_alias_wrong",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="location /static/ alias",
        summary="The static location aliases a directory that does not exist, so every static asset request returns 404.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("alias {{static}}/;", "alias /srv/assets/;")
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("alias /srv/assets/;", "alias {{static}}/;")
path.write_text(text)
'''),
        probe=(
            CURL + " " + base + "/static/index.html\n"
            "tail -n 10 {{logs}}/nginx-error.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r'open\(\) "/srv/assets/index.html" failed \(2: No such file or directory\)', "The proxy resolves the asset under a directory that does not exist."),
            _file(conf, r"alias /srv/assets/;", "The static location aliases the wrong directory."),
        ),
        l1="Static assets return not-found through the gateway while API routes work. Inspect the static location mapping and confirm the directory it serves exists and holds the published files.",
        l2="Root cause: the /static/ location in app.conf aliases /srv/assets/ instead of {{static}}/, so nginx logs 'No such file or directory' and answers 404.",
        l3="Point the static alias in app.conf back at {{static}}/, then /opt/canonical_init/start.sh restart and confirm /static/index.html returns HTTP 200.",
        symptoms=("Static asset requests return HTTP 404 through the gateway.",),
        requirements=("Static assets must be served from the published directory.",),
        verify=("static_fetch",),
    )

    faults["rate_limit_strict"] = FaultSpec(
        slug="rate_limit_strict",
        layer="proxy",
        locus_type="file",
        locus_path=nginx_conf,
        locus_symbol="limit_req_zone",
        summary="A one-request-per-minute limiter with no burst allowance rejects ordinary page refreshes with HTTP 503.",
        inject=_py('''
from pathlib import Path
import os
nginx = Path(os.environ["NGINX_CONF"])
text = nginx.read_text().replace("    upstream backend {", "    limit_req_zone $binary_remote_addr zone=api:1m rate=1r/m;\\n    upstream backend {", 1)
nginx.write_text(text)
app = Path(os.environ["APP_CONF"])
body = app.read_text().replace("    location /api/ {\\n", "    location /api/ {\\n        limit_req zone=api burst=1 nodelay;\\n", 1)
app.write_text(body)
'''),
        solve=_py('''
from pathlib import Path
import os
nginx = Path(os.environ["NGINX_CONF"])
text = nginx.read_text().replace("    limit_req_zone $binary_remote_addr zone=api:1m rate=1r/m;\\n", "")
nginx.write_text(text)
app = Path(os.environ["APP_CONF"])
body = app.read_text().replace("        limit_req zone=api burst=1 nodelay;\\n", "")
app.write_text(body)
'''),
        probe=(
            "for i in 1 2 3 4 5; do " + CURL + " -o /dev/null -w '%{http_code}\\n' " + base + "/api/{{resource}}; done\n"
            "tail -n 20 {{logs}}/nginx-error.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"limiting requests, excess:", "The limiter sheds ordinary back-to-back reads."),
            _file(nginx_conf, r"rate=1r/m", "The configured request rate is far below normal traffic."),
        ),
        l1="A normal page refresh is refused intermittently while the gateway itself is healthy. Inspect the request admission rules applied to API traffic and compare the configured rate with ordinary browsing behaviour.",
        l2="Root cause: nginx.conf defines a limiter at one request per minute with no burst allowance, so ordinary back-to-back reads are shed with HTTP 503.",
        l3="Raise the API limiter in nginx.conf to a realistic rate (for example 100r/s) and allow a burst, then /opt/canonical_init/start.sh restart and confirm five back-to-back reads all return HTTP 200.",
        symptoms=("Several quick reads in a row return HTTP 503 while single requests succeed.",),
        requirements=("Five back-to-back reads must all return HTTP 200.",),
        verify=("burst_ok",),
    )

    faults["error_page_masks"] = FaultSpec(
        slug="error_page_masks",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="error_page",
        summary="The proxy rewrites every 404 into a 200 with an empty body, so missing routes look successful and monitoring never alerts.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("    # extensions", '    error_page 404 =200 /empty.json;\\n    location = /empty.json { return 200 \\'{"items":[]}\\'; }\\n    # extensions')
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text()
text = text.replace('    error_page 404 =200 /empty.json;\\n', "")
text = text.replace('    location = /empty.json { return 200 \\'{"items":[]}\\'; }\\n', "")
path.write_text(text)
'''),
        probe=(
            CURL + " -o /dev/null -w 'unknown_route=%{http_code}\\n' " + base + "/api/does-not-exist\n"
        ),
        evidence=(
            _out(r"unknown_route=200", "A missing API route answers with a success status."),
            _file(conf, r"error_page 404 =200", "The proxy converts not-found responses into successes."),
        ),
        l1="Monitoring never fires because missing routes answer with a success status. Inspect how the gateway maps upstream error responses and confirm unknown paths still report a real failure.",
        l2="Root cause: app.conf carries error_page 404 =200 /empty.json, so every missing API route is rewritten to a 200 with an empty body.",
        l3="Remove the error_page 404 =200 rewrite (and its empty.json location) from app.conf, then /opt/canonical_init/start.sh restart and confirm an unknown API route returns HTTP 404.",
        symptoms=("Unknown API routes return HTTP 200 with an empty body.",),
        requirements=("Unknown API routes must return HTTP 404.",),
        verify=("unknown_404",),
    )

    faults["proxy_http_version"] = FaultSpec(
        slug="proxy_http_version",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="proxy_http_version",
        summary="The proxy speaks HTTP/1.0 to the upstream, and the streaming route requires HTTP/1.1, so it answers HTTP 505.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("proxy_http_version 1.1;", "proxy_http_version 1.0;")
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace("proxy_http_version 1.0;", "proxy_http_version 1.1;")
path.write_text(text)
'''),
        probe=(
            CURL + " " + base + "/api/stream\n"
            "tail -n 10 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"UpstreamVersionError: streaming requires HTTP/1.1", "The streaming route is rejected because the proxy speaks an older protocol."),
            _file(conf, r"proxy_http_version 1.0;", "The proxied connection is pinned to the older protocol version."),
        ),
        l1="One streaming route fails with a protocol-version error while ordinary JSON routes work. Inspect the protocol version the gateway negotiates with the application and compare it with what the streaming handler requires.",
        l2="Root cause: app.conf sets proxy_http_version 1.0, so the upstream receives an HTTP/1.0 request and /api/stream answers 505 UpstreamVersionError.",
        l3="Set proxy_http_version 1.1 in app.conf, then /opt/canonical_init/start.sh restart and confirm /api/stream returns HTTP 200 with the full chunk sequence.",
        symptoms=("The streaming route returns HTTP 505 through the gateway.",),
        requirements=("The streaming route must deliver every chunk.",),
        verify=("stream_ok",),
        masks=("upstream_port_wrong",)
    )

    faults["upstream_host_missing"] = FaultSpec(
        slug="upstream_host_missing",
        layer="boot",
        locus_type="file",
        locus_path=nginx_conf,
        locus_symbol="upstream host",
        summary="The upstream block references a hostname that does not resolve, so nginx refuses to start with 'host not found in upstream'.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["NGINX_CONF"])
text = path.read_text().replace("server 127.0.0.1:{{backend_port}};", "server api-internal:{{backend_port}};")
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["NGINX_CONF"])
text = path.read_text().replace("server api-internal:{{backend_port}};", "server 127.0.0.1:{{backend_port}};")
path.write_text(text)
'''),
        probe=(
            "nginx -t -c /etc/nginx/nginx.conf 2>&1 || true\n"
            "tail -n 30 {{logs}}/startup.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"host not found in upstream", "The configuration test cannot resolve the upstream host."),
            _file(nginx_conf, r"server api-internal:", "The upstream block names an unresolvable host."),
        ),
        l1="The gateway refuses to start after the last maintenance window and the test output complains about the backend name. Inspect how the upstream server is addressed and confirm that address is resolvable from this host.",
        l2="Root cause: nginx.conf resolves the upstream to api-internal, which does not resolve, so nginx reports 'host not found in upstream' and exits.",
        l3="Replace api-internal with 127.0.0.1 in the upstream block of nginx.conf, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The gateway process exits during startup and the public port is closed.",),
        requirements=("The gateway must start with a resolvable upstream.",),
        verify=(),
        blocks=True,
        conflicts=("upstream_port_wrong",),
    )

    faults["auth_header_dropped"] = FaultSpec(
        slug="auth_header_dropped",
        layer="auth",
        locus_type="file",
        locus_path=conf,
        locus_symbol="X-Api-Token",
        summary="The admin location blanks the API token header, so the upstream answers 401 for every admin request.",
        inject=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text()
marker = "    location /admin/ {\\n        proxy_pass http://backend;\\n        proxy_set_header Host $host;\\n        proxy_set_header X-Api-Token $http_x_api_token;"
text = text.replace(marker, '    location /admin/ {\\n        proxy_pass http://backend;\\n        proxy_set_header Host $host;\\n        proxy_set_header X-Api-Token "";')
path.write_text(text)
'''),
        solve=_py('''
from pathlib import Path
path = Path(__import__("os").environ["APP_CONF"])
text = path.read_text().replace('proxy_set_header X-Api-Token "";', "proxy_set_header X-Api-Token $http_x_api_token;")
path.write_text(text)
'''),
        probe=(
            CURL + " -o /dev/null -w 'admin=%{http_code}\\n' " + base + "/admin/stats\n"
            "tail -n 10 {{logs}}/service.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"AuthenticationError: invalid admin token", "The upstream never receives the credential the client presented."),
            _file(conf, r'proxy_set_header X-Api-Token "";', "The admin location blanks the credential header."),
        ),
        l1="Admin requests fail as unauthorized even though clients send the published credential. Inspect which request headers the gateway forwards on the admin route and compare them with the credential the client supplied.",
        l2="Root cause: the /admin/ location in app.conf sets X-Api-Token to an empty value, so the upstream answers 401 AuthenticationError.",
        l3="Forward the client header again (proxy_set_header X-Api-Token $http_x_api_token) in the admin location, then /opt/canonical_init/start.sh restart and confirm /admin/stats returns HTTP 200.",
        symptoms=("Admin routes return HTTP 401 with the published token.",),
        requirements=("Admin requests with the published token must succeed.",),
        verify=("admin_ok",),
        masks=("upstream_port_wrong",)
    )

    faults["limit_conn_one"] = FaultSpec(
        slug="limit_conn_one",
        layer="proxy",
        locus_type="file",
        locus_path=nginx_conf,
        locus_symbol="limit_conn",
        summary="A connection limiter allows one concurrent request per client, so parallel reads are shed with HTTP 503.",
        inject=_py('''
from pathlib import Path
import os
nginx = Path(os.environ["NGINX_CONF"])
text = nginx.read_text().replace("    upstream backend {", "    limit_conn_zone $binary_remote_addr zone=conn:1m;\\n    upstream backend {", 1)
nginx.write_text(text)
app = Path(os.environ["APP_CONF"])
body = app.read_text().replace("    location /api/ {\\n", "    location /api/ {\\n        limit_conn conn 1;\\n", 1)
app.write_text(body)
'''),
        solve=_py('''
from pathlib import Path
import os
nginx = Path(os.environ["NGINX_CONF"])
text = nginx.read_text().replace("    limit_conn_zone $binary_remote_addr zone=conn:1m;\\n", "")
nginx.write_text(text)
app = Path(os.environ["APP_CONF"])
body = app.read_text().replace("        limit_conn conn 1;\\n", "")
app.write_text(body)
'''),
        probe=_py('''
import threading
import urllib.request
statuses = []
def call():
    try:
        with urllib.request.urlopen("http://127.0.0.1:{{port}}/api/{{resource}}", timeout=6) as response:
            statuses.append(response.status)
    except Exception as exc:
        statuses.append(getattr(exc, "code", 0))
threads = [threading.Thread(target=call) for _ in range(6)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print("concurrent_statuses=" + ",".join(str(status) for status in sorted(statuses)))
'''),
        evidence=(
            _out(r"concurrent_statuses=.*503", "Parallel reads are shed by the connection limiter."),
            _file(nginx_conf, r"limit_conn zone=conn:1m|limit_conn_zone .*zone=conn", "The gateway enforces a one-connection ceiling per client."),
        ),
        l1="Parallel reads fail while sequential requests succeed. Inspect the connection admission rules on the API route and compare the concurrency ceiling with normal browser behaviour.",
        l2="Root cause: nginx.conf limits each client to one concurrent connection, so parallel API reads are answered with HTTP 503.",
        l3="Remove the limit_conn rule from nginx.conf and app.conf (or raise it to a realistic value), then /opt/canonical_init/start.sh restart and confirm six parallel reads all return HTTP 200.",
        symptoms=("Concurrent reads return HTTP 503 while single reads succeed.",),
        requirements=("Six parallel reads must all return HTTP 200.",),
        verify=("concurrent_gets",),
    )

    faults["static_permission"] = FaultSpec(
        slug="static_permission",
        layer="storage",
        locus_type="permission",
        locus_path=skin.static_dir + "/index.html",
        locus_symbol="index.html mode",
        summary="The published static asset is mode 000, so the proxy cannot read it and answers 403.",
        inject=(
            "chmod 000 {{static}}/index.html\n"
            "test \"$(stat -c '%a' {{static}}/index.html)\" = \"0\"\n"
        ),
        solve="chmod 0644 {{static}}/index.html\n",
        probe=(
            CURL + " -o /dev/null -w 'asset=%{http_code}\\n' " + base + "/static/index.html\n"
            "tail -n 10 {{logs}}/nginx-error.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r'open\(\) ".*index\.html" failed \(13: Permission denied\)', "The proxy cannot read the published asset."),
            _out(r"asset=403", "The asset request is forbidden."),
        ),
        l1="Static assets are forbidden through the gateway while API routes work. Inspect the permission bits of the published asset files and compare them with the account the gateway runs as.",
        l2="Root cause: {{static}}/index.html is mode 000, so nginx cannot read it (Permission denied) and answers 403.",
        l3="Restore readable permissions on {{static}}/index.html (chmod 0644), then /opt/canonical_init/start.sh restart and confirm /static/index.html returns HTTP 200.",
        symptoms=("Static asset requests return HTTP 403.",),
        requirements=("Published assets must be readable by the gateway account.",),
        verify=("static_fetch",),
    )

    faults["backend_env_typo"] = FaultSpec(
        slug="backend_env_typo",
        layer="boot",
        locus_type="env",
        locus_path=skin.env_path,
        locus_symbol="API_SIGNING_KEY",
        summary="The environment file defines API_SIGN_TOKEN instead of API_SIGNING_KEY, so the upstream aborts with KeyError and the proxy answers 502.",
        inject=(
            "sed -i 's/^API_SIGNING_KEY=.*/API_SIGN_TOKEN={{token}}/' {{env}}\n"
            "grep -q '^API_SIGN_TOKEN=' {{env}}\n"
        ),
        solve="sed -i 's/^API_SIGN_TOKEN=.*/API_SIGNING_KEY={{token}}/' {{env}}\n",
        probe=(
            CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health\n"
            "tail -n 40 {{logs}}/startup.log 2>/dev/null || true\n"
        ),
        evidence=(
            _out(r"KeyError: 'API_SIGNING_KEY'", "The upstream traceback names the missing credential."),
            _file(skin.env_path, r"^API_SIGN_TOKEN=", "The environment file defines the misspelled credential name."),
        ),
        l1="The gateway answers but every proxied route fails because the application behind it is not running. Inspect the upstream startup diagnostics and review which runtime variable the application expects.",
        l2="Root cause: {{env_name}} defines API_SIGN_TOKEN while the upstream requires API_SIGNING_KEY, so it aborts with KeyError and nginx answers 502.",
        l3="Rename the entry in {{env}} to API_SIGNING_KEY with the published value {{token}}, then /opt/canonical_init/start.sh restart and confirm /health answers through the gateway.",
        symptoms=("Every proxied route returns HTTP 502.",),
        requirements=("The upstream must boot and answer through the gateway.",),
        verify=(),
        blocks=True,
        conflicts=("auth_header_dropped",),
    )

    return faults
