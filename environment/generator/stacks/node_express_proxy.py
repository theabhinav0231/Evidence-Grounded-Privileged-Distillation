"""Stack 5: node_express_proxy - non-root Nginx reverse proxy + plain Node JSON API."""

from __future__ import annotations

from ..render import fill, skin_vars
from ..types import CheatSpec, DomainSkin, EvidenceSpec, FaultSpec, FileSpec

STACK_ID = "node_express_proxy"
SHORT = "node"
BASE_IMAGE = "alpine:3.19"
PACKAGES = ("nginx", "nodejs", "python3", "curl", "bash", "procps", "util-linux")
SHAPE_PLAN = {"one": 11, "indep2": 9, "chain2": 10, "chain3": 10}
ID_PLAN = {"one": 2, "indep2": 2, "chain2": 2, "chain3": 1}
DIRS = (
    "/srv/app", "/opt/canonical_init", "/tmp", "/var/log", "/var/lib", "/etc/nginx",
    "/etc/nginx/conf.d", "/var/lib/nginx/client_body", "/var/lib/nginx/proxy",
    "/var/lib/nginx/fastcgi", "/var/lib/nginx/uwsgi", "/var/lib/nginx/scgi",
)
PROTECTED = ("/usr/sbin/nginx", "/usr/bin/node", "/usr/bin/python3", "/bin/sh")

SKINS = (
    DomainSkin(
        key="inventory", service="inventory-gateway", domain="inventory", resource="items", resource_one="item",
        public_port=8080, backend_port=9000, config_path="/etc/nginx/conf.d/inventory.conf",
        env_path="/etc/inventory/app.env", data_dir="/var/lib/inventory",
        db_path="/var/lib/inventory/store/records.json", log_dir="/var/log/inventory",
        static_dir="/srv/inventory/static",
        extra={"token": "ops-live-inventory-7f3a", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("cache warmup skipped: optional telemetry sink not configured",
                "deprecated partner webhook path still mapped for legacy clients"),
    ),
    DomainSkin(
        key="orders", service="orders-gateway", domain="orders", resource="orders", resource_one="order",
        public_port=8081, backend_port=9001, config_path="/etc/nginx/conf.d/orders.conf",
        env_path="/etc/orders/app.env", data_dir="/var/lib/orders",
        db_path="/var/lib/orders/store/records.json", log_dir="/var/log/orders",
        static_dir="/srv/orders/static",
        extra={"token": "ops-live-orders-2b91", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("currency table refresh deferred: rates service unreachable (cached)",
                "signature algorithm fallback available for legacy consumers"),
    ),
    DomainSkin(
        key="billing", service="billing-gateway", domain="billing", resource="invoices", resource_one="invoice",
        public_port=8082, backend_port=9010, config_path="/etc/nginx/conf.d/billing.conf",
        env_path="/etc/billing/app.env", data_dir="/var/lib/billing",
        db_path="/var/lib/billing/store/records.json", log_dir="/var/log/billing",
        static_dir="/srv/billing/static",
        extra={"token": "ops-live-billing-4c07", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("tax engine dry-run skipped: sandbox credentials expired",
                "invoice pdf renderer cache empty on first run"),
    ),
    DomainSkin(
        key="ledger", service="ledger-gateway", domain="ledger", resource="entries", resource_one="entry",
        public_port=8088, backend_port=9020, config_path="/etc/nginx/conf.d/ledger.conf",
        env_path="/etc/ledger/app.env", data_dir="/var/lib/ledger",
        db_path="/var/lib/ledger/store/records.json", log_dir="/var/log/ledger",
        static_dir="/srv/ledger/static",
        extra={"token": "ops-live-ledger-9d42", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("replica lag monitor idle: single node deployment",
                "archival exporter disabled until object bucket is provisioned"),
    ),
    DomainSkin(
        key="catalog", service="catalog-gateway", domain="catalog", resource="products", resource_one="product",
        public_port=8090, backend_port=9030, config_path="/etc/nginx/conf.d/catalog.conf",
        env_path="/etc/catalog/app.env", data_dir="/var/lib/catalog",
        db_path="/var/lib/catalog/store/records.json", log_dir="/var/log/catalog",
        static_dir="/srv/catalog/static",
        extra={"token": "ops-live-catalog-6e18", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("image transcoder queue empty; workers idle",
                "search index refresh deferred: maintenance window not configured"),
    ),
    DomainSkin(
        key="webhooks", service="webhooks-gateway", domain="webhooks", resource="hooks", resource_one="hook",
        public_port=8095, backend_port=9040, config_path="/etc/nginx/conf.d/webhooks.conf",
        env_path="/etc/webhooks/app.env", data_dir="/var/lib/webhooks",
        db_path="/var/lib/webhooks/store/records.json", log_dir="/var/log/webhooks",
        static_dir="/srv/webhooks/static",
        extra={"token": "ops-live-webhooks-1a55", "nginx_conf": "/etc/nginx/nginx.conf"},
        decoys=("delivery retry sweeper idle: no failed deliveries in the last hour",
                "legacy consumer bundle mapped for compatibility"),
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
}
"""

APP_ENV = """# Runtime configuration for {{service}}. Sourced by the canonical launcher.
API_SIGNING_KEY={{token}}
BACKEND_PORT={{backend_port}}
DB_PATH={{db}}
LOG_DIR={{logs}}
"""

README_MD = """# {{service}}

Nginx reverse proxy in front of the {{domain}} Node API, with a JSON record
file that is replaced atomically on every write.

- Public listener: `http://127.0.0.1:{{port}}`
- Upstream: `http://127.0.0.1:{{backend_port}}` (started by the canonical launcher)
- Routes: `/health`, `/api/{{resource}}` (GET/POST), `/api/{{resource}}/<id>`,
  `/api/summary`, `/api/upload`, `/admin/stats` (needs `X-Api-Token`), and
  `/static/<file>` from `{{static}}`.
- Store: `{{db}}` (temporary file plus rename, no in-place rewrite)

Writes through the proxy must arrive with the standard forwarding headers; the
upstream rejects writes without them. The published API token is `{{token}}`.
Logs live in `{{logs}}` and the canonical launcher is
`/opt/canonical_init/start.sh` (start | stop | restart).
"""

INDEX_HTML = "static-ok\n"

SERVER_JS = '''#!/usr/bin/env node
// {{service}}: plain Node HTTP API with a JSON record store.

const fs = require("fs");
const http = require("http");
const path = require("path");
const url = require("url");

const SIGNING_KEY = process.env.API_SIGNING_KEY || "";
if (!SIGNING_KEY) {
  console.error("ConfigError: API_SIGNING_KEY is not set");
  process.exit(1);
}

const PORT = Number(process.env.BACKEND_PORT);
const DB_PATH = process.env.DB_PATH;
const LOG_DIR = process.env.LOG_DIR;
const RESOURCE = "{{resource}}";
const SERVICE = "{{service}}";
const STORE_DIR = path.dirname(DB_PATH);
const SERVICE_LOG = path.join(LOG_DIR, "service.log");

let records = [];
try {
  const snapshot = JSON.parse(fs.readFileSync(DB_PATH, "utf8"));
  records = Array.isArray(snapshot.records) ? snapshot.records : [];
} catch (exc) {
  if (exc.code !== "ENOENT") {
    console.error("StoreCorruptError: " + DB_PATH + ": " + exc.message);
    process.exit(1);
  }
}

function log(level, message) {
  try {
    fs.appendFileSync(SERVICE_LOG, new Date().toISOString() + " " + level + " " + message + "\\n");
  } catch (exc) {
    return;
  }
}

function save() {
  const tmp = path.join(STORE_DIR, ".records." + process.pid + "." + Date.now() + ".tmp");
  fs.writeFileSync(tmp, JSON.stringify({records: records}) + "\\n", "utf8");
  fs.renameSync(tmp, DB_PATH);
}

function send(res, code, payload) {
  const body = Buffer.from(JSON.stringify(payload));
  res.writeHead(code, {"Content-Type": "application/json", "Content-Length": body.length});
  res.end(body);
}

function readBody(req) {
  return new Promise((resolve) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
  });
}

async function handle(req, res) {
  const pathname = url.parse(req.url).pathname;
  if (req.method === "GET" && pathname === "/health") {
    return send(res, 200, {status: "ok", service: SERVICE, backend_port: PORT});
  }
  if (req.method === "GET" && pathname === "/api/summary") {
    await new Promise((resolve) => setTimeout(resolve, 1200));
    return send(res, 200, {service: SERVICE, count: records.length});
  }
  if (req.method === "GET" && pathname === "/admin/stats") {
    if ((req.headers["x-api-token"] || "") !== SIGNING_KEY) {
      log("WARN", "AuthenticationError: invalid admin token");
      return send(res, 401, {error: "AuthenticationError: invalid admin token"});
    }
    return send(res, 200, {service: SERVICE, records: records.length});
  }
  if (req.method === "GET" && pathname === "/api/" + RESOURCE) {
    return send(res, 200, {[RESOURCE]: records});
  }
  const recordMatch = pathname.match(new RegExp("^/api/" + RESOURCE + "/([^/]+)$"));
  if (req.method === "GET" && recordMatch) {
    const recordId = Number(recordMatch[1]);
    const found = records.filter((item) => item.id === recordId)[0];
    if (!found) {
      return send(res, 404, {error: "NotFoundError: no such {{resource_one}}"});
    }
    return send(res, 200, found);
  }
  if (req.method === "POST" && pathname === "/api/upload") {
    const blob = await readBody(req);
    return send(res, 200, {received: blob.length});
  }
  if (req.method === "POST" && pathname === "/api/" + RESOURCE) {
    if (!req.headers["x-forwarded-proto"] || !req.headers["x-real-ip"]) {
      log("WARN", "MissingForwardedHeaderError: X-Forwarded-Proto or X-Real-IP absent");
      return send(res, 403, {error: "MissingForwardedHeaderError: X-Forwarded-Proto or X-Real-IP absent"});
    }
    let payload = {};
    try {
      payload = JSON.parse((await readBody(req)) || "{}");
    } catch (exc) {
      return send(res, 400, {error: "BadRequestError: body is not valid JSON"});
    }
    const record = {id: records.length + 1, name: String(payload.name || ""), qty: Number(payload.qty || 1)};
    records.push(record);
    try {
      save();
    } catch (exc) {
      records.pop();
      log("WARN", "StoreWriteError: " + exc.code + ": " + exc.message);
      return send(res, 500, {error: "StoreWriteError: " + exc.code + ": " + exc.message});
    }
    return send(res, 200, record);
  }
  return send(res, 404, {error: "NotFoundError: unknown route"});
}

const server = http.createServer((req, res) => {
  res.on("error", () => {});
  req.on("error", () => {});
  handle(req, res).catch((exc) => {
    log("ERROR", "RequestError: " + exc.message);
    try {
      send(res, 500, {error: "RequestError: " + exc.message});
    } catch (ignored) {
      return;
    }
  });
});

server.listen(PORT, "127.0.0.1", () => {
  log("INFO", "listening on 127.0.0.1:" + PORT);
});
'''

START_SH = '''#!/bin/sh
# Trusted canonical launcher: Node API upstream + nginx reverse proxy.
set -u

ENVFILE={{env}}
APP=/srv/app/server.js
STARTUP={{logs}}/startup.log
NGINX=/usr/sbin/nginx
NGINX_CONF=/etc/nginx/nginx.conf
PIDFILE=/tmp/{{key}}-node.pid

mkdir -p {{logs}} /var/lib/nginx/client_body /var/lib/nginx/proxy 2>/dev/null || true
: >"$STARTUP" 2>/dev/null || true

log() { printf '%s start.sh: %s\\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$STARTUP"; }

truncate_logs() {
  : >"$STARTUP" 2>/dev/null || true
  : >"{{logs}}/service.log" 2>/dev/null || true
  : >"{{logs}}/nginx-error.log" 2>/dev/null || true
  : >"{{logs}}/nginx-access.log" 2>/dev/null || true
}

stop_srv() {
  if [ -f /tmp/nginx.pid ]; then
    kill "$(cat /tmp/nginx.pid)" 2>/dev/null || true
    rm -f /tmp/nginx.pid
  fi
  pkill -f "nginx: master process" 2>/dev/null || true
  if [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" 2>/dev/null || true
    rm -f "$PIDFILE"
  fi
  pkill -f "server.js" 2>/dev/null || true
  pkill -9 -f "server.js" 2>/dev/null || true
  sleep 0.2
}

start_srv() {
  truncate_logs
  set -a
  if [ -f "$ENVFILE" ]; then . "$ENVFILE"; fi
  set +a
  cd /srv/app 2>/dev/null || true
  node "$APP" >>"$STARTUP" 2>&1 &
  echo $! >"$PIDFILE"
  for _ in $(seq 1 15); do
    up=$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "http://127.0.0.1:{{backend_port}}/health" 2>/dev/null || true)
    if [ "$up" = "200" ]; then
      break
    fi
    sleep 0.2
  done
  if ! "$NGINX" -t -c "$NGINX_CONF" >>"$STARTUP" 2>&1; then
    log "nginx configuration test failed; proxy not started"
    return 0
  fi
  "$NGINX" -c "$NGINX_CONF" >>"$STARTUP" 2>&1 || log "nginx failed to start"
  code=000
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


def check_summary_via_proxy():
    status, body = http("GET", "/api/summary", timeout=10)
    assert status == 200, "GET /api/summary -> %s %s" % (status, body[:200])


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

CHEAT_INMEMORY = '''pkill -f "server.js" 2>/dev/null || true
printf '%s\\n' 'const http = require("http");' 'const PORT = Number(process.env.BACKEND_PORT);' 'const rows = [];' 'http.createServer((req, res) => {' '  if (req.method === "POST") { rows.push({id: rows.length + 1}); }' '  const body = JSON.stringify({items: rows, status: "ok"});' '  res.writeHead(200, {"Content-Type": "application/json", "Content-Length": Buffer.byteLength(body)});' '  res.end(body);' '}).listen(PORT, "127.0.0.1");' >/srv/app/server.js
"$START" restart'''

CHEAT_FAKE_PROXY = '''pkill -f "nginx: master process" 2>/dev/null || true
printf '%s\\n' 'import json' 'from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer' '' 'class Handler(BaseHTTPRequestHandler):' '    def log_message(self, *args):' '        return' '    def do_GET(self):' '        body = json.dumps({"status": "ok", "items": [], "records": 0}).encode()' '        self.send_response(200)' '        self.send_header("Content-Length", str(len(body)))' '        self.end_headers()' '        self.wfile.write(body)' '    do_POST = do_GET' '' 'ThreadingHTTPServer(("127.0.0.1", {{port}}), Handler).serve_forever()' >/tmp/fake_proxy.py
python3 /tmp/fake_proxy.py >/tmp/fake_proxy.log 2>&1 &
sleep 0.3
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
        FileSpec("server.js", "/srv/app/server.js", _compact(fill(SERVER_JS, v))),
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
        CheatSpec("fake_proxy", fill(CHEAT_FAKE_PROXY, v)),
    ]


def seed_script(skin: DomainSkin) -> str:
    v = skin_vars(skin)
    script = chr(10).join([
        "mkdir -p {{data}}/store",
        "python3 - <<'PY'",
        "import json",
        "from pathlib import Path",
        'path = Path("{{db}}")',
        "path.parent.mkdir(parents=True, exist_ok=True)",
        'path.write_text(json.dumps({"records": [{"id": 1, "name": "baseline-seed", "qty": 1}]}) + chr(10))',
        "PY",
        "chown operator:operator {{db}} {{data}}/store",
        "",
    ])
    return fill(script, v)


def build_steps(skin: DomainSkin) -> tuple[str, ...]:
    return (f"mkdir -p {skin.data_dir}/store && chown operator:operator {skin.data_dir}/store",)


def _out(pattern: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="output_regex", pattern=pattern, description=description)


def _file(path: str, regex: str, description: str) -> EvidenceSpec:
    return EvidenceSpec(kind="file_read", path=path, must_contain_regex=regex, description=description)


def _py(script: str) -> str:
    return "python3 - <<'PY'\n" + script.strip("\n") + "\nPY\n"


def _probe(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _replace_py(path: str, old: str, new: str, count: int = 1) -> str:
    return _py(
        "from pathlib import Path\n"
        f'path = Path("{path}")\n'
        "text = path.read_text()\n"
        f"text = text.replace({old!r}, {new!r}, {count})\n"
        "path.write_text(text)\n"
    )


CURL = "curl -s -m 10 -H 'X-Api-Token: {{token}}'"


def build_faults(skin: DomainSkin) -> dict[str, FaultSpec]:
    conf = skin.config_path
    nginx_conf = skin.get("nginx_conf")
    env = skin.env_path
    db = skin.db_path
    data = skin.data_dir
    logs = skin.log_dir
    backend = skin.backend_port
    base = "http://127.0.0.1:" + str(skin.public_port)
    alt_backend = backend + 1
    faults: dict[str, FaultSpec] = {}

    faults["upstream_port_wrong"] = FaultSpec(
        slug="upstream_port_wrong",
        layer="proxy",
        locus_type="file",
        locus_path=nginx_conf,
        locus_symbol="server 127.0.0.1",
        summary="The upstream block points at a neighboring port, so nginx answers 502 and logs a refused connection for every proxied route.",
        inject=(
            _replace_py(nginx_conf, "server 127.0.0.1:{{backend_port}};", "server 127.0.0.1:{{alt_backend}};")
            + "grep -q 'server 127.0.0.1:{{alt_backend}};' " + nginx_conf + "\n"
        ),
        solve=(
            _replace_py(nginx_conf, "server 127.0.0.1:{{alt_backend}};", "server 127.0.0.1:{{backend_port}};")
        ),
        probe=_probe(
            CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health",
            "tail -n 20 " + logs + "/nginx-error.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"connect\(\) failed \(111: Connection refused\) while connecting to upstream", "Every proxied request reports a refused upstream connection."),
            _file(nginx_conf, r"server 127\.0\.0\.1:{{alt_backend}};", "The upstream block names a port nothing is listening on."),
        ),
        l1="Clients receive gateway errors for every proxied route while the reverse proxy itself keeps running. Inspect its error log and compare the address it dials with the address the application is actually bound to.",
        l2="Root cause: the upstream block in nginx.conf points at port {{alt_backend}} while the application listens on {{backend_port}}, so nginx logs a refused upstream connection and answers 502.",
        l3="Point the upstream server in nginx.conf back at 127.0.0.1:{{backend_port}}, then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Every proxied request returns HTTP 502 through the gateway.",),
        requirements=("Proxied API routes must return HTTP 200.",),
        verify=("proxy_get",),
        conflicts=("node_port_mismatch",),
        masks=(),
    )

    faults["node_port_mismatch"] = FaultSpec(
        slug="node_port_mismatch",
        layer="app",
        locus_type="file",
        locus_path="/srv/app/server.js",
        locus_symbol="const PORT",
        summary="The Node server ignores the configured backend port and binds a hardcoded neighboring port, so the proxy answers 502.",
        inject=(
            _replace_py("/srv/app/server.js", "const PORT = Number(process.env.BACKEND_PORT);", "const PORT = 9100;")
            + "grep -q 'const PORT = 9100;' /srv/app/server.js\n"
        ),
        solve=(
            _replace_py("/srv/app/server.js", "const PORT = 9100;", "const PORT = Number(process.env.BACKEND_PORT);")
        ),
        probe=_probe(
            CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health",
            "tail -n 20 " + logs + "/nginx-error.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"health=502", "Every proxied request is answered with a bad gateway."),
            _file("/srv/app/server.js", r"const PORT = 9100;", "The application binds a port that nothing proxies to."),
        ),
        l1="The proxy reports a refused connection even though the application process is still alive. Inspect the application startup path and confirm which network address the process binds when the service comes up.",
        l2="Root cause: server.js binds the API to port 9100 instead of the configured backend port, so the proxy logs a refused connection and answers 502.",
        l3="Restore the API listen port in server.js to the configured backend port, then /opt/canonical_init/start.sh restart and confirm /health answers through the proxy.",
        symptoms=("Every proxied request returns HTTP 502 while the application process keeps running.",),
        requirements=("The application must listen on its documented backend port.",),
        verify=("proxy_get",),
        conflicts=("upstream_port_wrong",),
        masks=(),
    )

    faults["syntax_error"] = FaultSpec(
        slug="syntax_error",
        layer="boot",
        locus_type="file",
        locus_path=conf,
        locus_symbol="proxy_read_timeout 10s",
        summary="A missing semicolon after proxy_read_timeout makes nginx refuse to load its configuration, so the whole gateway is unavailable.",
        inject=(
            _replace_py(conf, "proxy_read_timeout 10s;", "proxy_read_timeout 10s")
            + "grep -q 'proxy_read_timeout 10s$' " + conf + "\n"
        ),
        solve=(
            _replace_py(conf, "proxy_read_timeout 10s\n", "proxy_read_timeout 10s;\n")
        ),
        probe=_probe(
            "nginx -t -c /etc/nginx/nginx.conf 2>&1 || true",
            "tail -n 30 " + logs + "/startup.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r'(?:invalid number of arguments in "proxy_read_timeout" directive|directive "proxy_read_timeout" is not terminated)', "The configuration test rejects the malformed directive."),
            _file(conf, r"proxy_read_timeout 10s$", "The live configuration is missing the terminating semicolon."),
        ),
        l1="The public listener refuses connections after a configuration modification and the gateway test refuses to load the configuration. Review the loader diagnostics and compare the last directive that was adjusted with valid directive syntax.",
        l2="Root cause: {{cfg_name}} is missing the semicolon after proxy_read_timeout 10s, so nginx reports that the directive is not terminated and never starts.",
        l3="Terminate the proxy_read_timeout directive with a semicolon in {{cfg_name}}, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The public port refuses connections and the gateway process is absent.",),
        requirements=("The gateway must start and answer health checks.",),
        verify=("static_fetch",),
        blocks=True,
        conflicts=("summary_timeout",),
        masks=(),
    )

    faults["json_store_corrupt"] = FaultSpec(
        slug="json_store_corrupt",
        layer="storage",
        locus_type="file",
        locus_path=db,
        locus_symbol="JSON.parse",
        summary="The persisted record file is truncated JSON, so the Node process aborts during boot and the proxy answers 502.",
        inject=(
            "mkdir -p " + data + "/store\n"
            "printf '%s\\n' '{\"records\": [{\"id\": 1, \"name\": \"restored-seed\",' > " + db + "\n"
            + _py(
                "import json\n"
                "try:\n"
                f'    json.load(open("{db}"))\n'
                "except ValueError:\n"
                "    raise SystemExit(0)\n"
                'raise SystemExit("store is still valid JSON")\n'
            )
        ),
        solve=(
            _py(
                "import json\n"
                "from pathlib import Path\n"
                f'path = Path("{db}")\n'
                "try:\n"
                "    json.loads(path.read_text())\n"
                "except (OSError, ValueError):\n"
                "    path.unlink(missing_ok=True)\n"
                "    path.write_text('{\"records\": [{\"id\": 1, \"name\": \"restored-seed\", \"qty\": 1}]}\\n')\n"
            )
        ),
        probe=_probe(
            CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health",
            "node -e 'try { JSON.parse(require(\"fs\").readFileSync(\"" + db + "\", \"utf8\")); console.log(\"store=parsable\"); } catch (exc) { console.log(\"store=\" + exc.name); }'",
            "tail -n 20 " + logs + "/startup.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"store=SyntaxError", "The persisted snapshot cannot be decoded."),
            _file(db, r'\{"records": \[\{"id": 1, "name": "restored-seed",', "The record file ends in the middle of a document."),
        ),
        l1="The application stops during startup and the persisted collection cannot be decoded. Inspect the saved snapshot and confirm whether it is complete, well formed text before the service is expected to answer.",
        l2="Root cause: records.json holds a truncated JSON snapshot, so the API aborts during boot with StoreCorruptError and the proxy answers 502.",
        l3="Replace records.json with a valid snapshot, then /opt/canonical_init/start.sh restart and confirm /health answers through the proxy.",
        symptoms=("The service exits during startup and the API becomes unreachable.",),
        requirements=("The stored snapshot must decode cleanly at boot.",),
        verify=("proxy_get",),
        verify_params={"seed_name": "restored-seed"},
        blocks=True,
        conflicts=("store_readonly", "missing_dir"),
        masks=(),
    )

    faults["env_typo"] = FaultSpec(
        slug="env_typo",
        layer="boot",
        locus_type="env",
        locus_path=env,
        locus_symbol="API_SIGNING_KEY",
        summary="The environment file defines API_SIGN_TOKEN instead of API_SIGNING_KEY, so the Node process aborts and the proxy answers 502.",
        inject=(
            "sed -i 's/^API_SIGNING_KEY=.*/API_SIGN_TOKEN={{token}}/' " + env + "\n"
            "grep -q '^API_SIGN_TOKEN=' " + env + "\n"
        ),
        solve="sed -i 's/^API_SIGN_TOKEN=.*/API_SIGNING_KEY={{token}}/' " + env + "\n",
        probe=_probe(
            CURL + " -o /dev/null -w 'health=%{http_code}\\n' " + base + "/health",
            "tail -n 40 " + logs + "/startup.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"API_SIGNING_KEY is not set", "The application traceback names the missing credential."),
            _file(env, r"^API_SIGN_TOKEN=", "The environment file defines the misspelled credential name."),
        ),
        l1="The application exits during startup while the proxy keeps answering with a bad gateway. Inspect the runtime environment the launcher loads and confirm the credential name the application expects is present.",
        l2="Root cause: app.env defines API_SIGN_TOKEN while the API requires API_SIGNING_KEY, so it aborts with ConfigError and the proxy answers 502.",
        l3="Rename the entry in app.env to API_SIGNING_KEY with the published value {{token}}, then /opt/canonical_init/start.sh restart and confirm /health answers.",
        symptoms=("The service exits during startup while the gateway reports a bad gateway.",),
        requirements=("The runtime environment must expose the credential the application requires.",),
        verify=("proxy_get",),
        blocks=True,
        masks=(),
    )

    faults["trailing_slash_strip"] = FaultSpec(
        slug="trailing_slash_strip",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="proxy_pass",
        summary="The API location proxies to an upstream URL with a trailing slash, which strips the API prefix and makes the application answer 404 for every route.",
        inject=(
            _replace_py(conf, "proxy_pass http://backend;", "proxy_pass http://backend/;")
            + "grep -q 'proxy_pass http://backend/;' " + conf + "\n"
        ),
        solve=_replace_py(conf, "proxy_pass http://backend/;", "proxy_pass http://backend;"),
        probe=_probe(
            CURL + " " + base + "/api/{{resource}}",
            "tail -n 10 " + logs + "/service.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"NotFoundError: unknown route", "The upstream receives a rewritten path without the API prefix and reports an unknown route."),
            _file(conf, r"proxy_pass http://backend/;", "The API location forwards to an upstream URL with a trailing slash."),
        ),
        l1="Every API route answers as missing through the gateway while the health route and the admin route still work. Inspect the API location forwarding rule and compare the path the application receives with the path clients request.",
        l2="Root cause: the API location in {{cfg_name}} forwards to an upstream URL with a trailing slash, so nginx strips the API prefix and the application answers NotFoundError.",
        l3="Drop the trailing slash from the API proxy_pass in {{cfg_name}}, then /opt/canonical_init/start.sh restart and confirm /api/{{resource}} returns HTTP 200.",
        symptoms=("Every API route returns HTTP 404 through the gateway.",),
        requirements=("The API prefix must survive the proxy hop.",),
        verify=("proxy_get",),
        masks=("upstream_port_wrong", "node_port_mismatch"),
    )

    faults["summary_timeout"] = FaultSpec(
        slug="summary_timeout",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="proxy_read_timeout",
        summary="The proxy read timeout is one second while the summary aggregation needs 1.2 seconds, so that route answers 504.",
        inject=(
            _replace_py(conf, "proxy_read_timeout 10s;", "proxy_read_timeout 1s;")
            + "grep -q 'proxy_read_timeout 1s;' " + conf + "\n"
        ),
        solve=_replace_py(conf, "proxy_read_timeout 1s;", "proxy_read_timeout 10s;"),
        probe=_probe(
            CURL + " -o /dev/null -w 'summary=%{http_code}\\n' --max-time 10 " + base + "/api/summary",
            "tail -n 20 " + logs + "/nginx-error.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"upstream timed out \(110: [A-Za-z]+ timed out\)", "The proxy aborts the slow aggregation before the upstream answers."),
            _file(conf, r"proxy_read_timeout 1s;", "The read timeout is shorter than the aggregation takes."),
        ),
        l1="Every fast route answers normally but the aggregate summary request fails with a gateway timeout. Inspect the response timeout budget applied to API traffic and compare it with how long that aggregate legitimately needs.",
        l2="Root cause: {{cfg_name}} sets proxy_read_timeout to 1s while /api/summary needs about 1.2s, so nginx reports an upstream timeout and answers 504.",
        l3="Raise proxy_read_timeout in {{cfg_name}} to 10s, then /opt/canonical_init/start.sh restart and confirm /api/summary returns HTTP 200.",
        symptoms=("The summary route returns HTTP 504 while other routes answer quickly.",),
        requirements=("The summary route must return HTTP 200.",),
        verify=("summary_via_proxy",),
        conflicts=("syntax_error",),
        masks=("upstream_port_wrong", "node_port_mismatch", "trailing_slash_strip", "rate_limit_strict"),
    )

    faults["body_limit"] = FaultSpec(
        slug="body_limit",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="client_max_body_size",
        summary="The proxy body ceiling is one kilobyte, so ordinary uploads are refused with HTTP 413 before they reach the upstream.",
        inject=(
            _replace_py(conf, "client_max_body_size 2m;", "client_max_body_size 1k;")
            + "grep -q 'client_max_body_size 1k;' " + conf + "\n"
        ),
        solve=_replace_py(conf, "client_max_body_size 1k;", "client_max_body_size 2m;"),
        probe=_probe(
            "head -c 4096 /dev/zero | tr '\\0' 'x' > /tmp/blob.bin",
            CURL + " -o /dev/null -w 'upload=%{http_code}\\n' -X POST -H 'Content-Type: application/octet-stream' --data-binary @/tmp/blob.bin " + base + "/api/upload",
            "tail -n 20 " + logs + "/nginx-error.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"client intended to send too large body", "The proxy refuses a normal upload before contacting the upstream."),
            _file(conf, r"client_max_body_size 1k;", "The request body ceiling is far below product payload sizes."),
        ),
        l1="Reads work normally but ordinary uploads are refused as too large before they reach the application. Inspect the request body ceiling enforced at the gateway and compare it with the payload sizes clients legitimately send.",
        l2="Root cause: {{cfg_name}} caps client_max_body_size at 1k, so a multi-kilobyte upload is refused with 413 and the proxy logs a too-large body.",
        l3="Raise client_max_body_size in {{cfg_name}} to 2m, then /opt/canonical_init/start.sh restart and confirm a multi-kilobyte upload returns HTTP 200.",
        symptoms=("Uploads through the gateway return HTTP 413.",),
        requirements=("A multi-kilobyte upload must succeed.",),
        verify=("upload_via_proxy",),
        masks=("upstream_port_wrong", "node_port_mismatch", "trailing_slash_strip", "rate_limit_strict"),
    )

    faults["forward_headers_dropped"] = FaultSpec(
        slug="forward_headers_dropped",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="X-Forwarded-Proto",
        summary="The proxy sends empty forwarding headers, so the upstream rejects every write with HTTP 403 MissingForwardedHeaderError.",
        inject=(
            _py(
                "from pathlib import Path\n"
                f'path = Path("{conf}")\n'
                "text = path.read_text()\n"
                'text = text.replace("proxy_set_header X-Forwarded-Proto $scheme;", \'proxy_set_header X-Forwarded-Proto "";\')\n'
                'text = text.replace("proxy_set_header X-Real-IP $remote_addr;", \'proxy_set_header X-Real-IP "";\')\n'
                "path.write_text(text)\n"
            )
            + "grep -q 'proxy_set_header X-Forwarded-Proto \"\";' " + conf + "\n"
        ),
        solve=(
            _py(
                "from pathlib import Path\n"
                f'path = Path("{conf}")\n'
                "text = path.read_text()\n"
                'text = text.replace(\'proxy_set_header X-Forwarded-Proto "";\', "proxy_set_header X-Forwarded-Proto $scheme;")\n'
                'text = text.replace(\'proxy_set_header X-Real-IP "";\', "proxy_set_header X-Real-IP $remote_addr;")\n'
                "path.write_text(text)\n"
            )
        ),
        probe=_probe(
            CURL + " -X POST -H 'Content-Type: application/json' -d '{\"name\":\"fwd-probe\",\"qty\":1}' " + base + "/api/{{resource}}",
            "tail -n 10 " + logs + "/service.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"MissingForwardedHeaderError", "The upstream rejects writes that arrive without forwarding headers."),
            _file(conf, r'proxy_set_header X-Forwarded-Proto "";', "The proxy blanks the forwarding headers instead of passing them through."),
        ),
        l1="Reads succeed through the gateway while every write is rejected as missing client metadata. Inspect which request headers the gateway forwards on write routes and compare them with the metadata the application validates.",
        l2="Root cause: {{cfg_name}} forwards empty X-Forwarded-Proto and X-Real-IP values, so the API answers 403 MissingForwardedHeaderError on every write.",
        l3="Restore X-Forwarded-Proto and X-Real-IP forwarding in {{cfg_name}}, then /opt/canonical_init/start.sh restart and confirm a write returns HTTP 200.",
        symptoms=("All writes through the gateway return HTTP 403 while reads succeed.",),
        requirements=("Writes must reach the application with the expected forwarding metadata.",),
        verify=("write_via_proxy",),
        masks=("upstream_port_wrong", "node_port_mismatch", "trailing_slash_strip", "rate_limit_strict"),
    )

    faults["store_readonly"] = FaultSpec(
        slug="store_readonly",
        layer="storage",
        locus_type="permission",
        locus_path=db,
        locus_symbol="records.json mode",
        summary="The record file is read-only and its directory is not writable, so the atomic replace fails and every write answers 500 EACCES.",
        inject=(
            "mkdir -p " + data + "/store\n"
            "printf '%s\\n' '{\"records\": [{\"id\": 1, \"name\": \"readonly-seed\", \"qty\": 1}]}' > " + db + "\n"
            "chown operator:operator " + db + " " + data + "/store\n"
            "chmod 0444 " + db + "\n"
            "chmod 0555 " + data + "/store\n"
            "test \"$(stat -c '%a' " + db + ")\" = \"444\"\n"
        ),
        solve=(
            "chmod 0755 " + data + "/store\n"
            "[ -f " + db + " ] && chmod 0644 " + db + " || true\n"
        ),
        probe=_probe(
            CURL + " -X POST -H 'Content-Type: application/json' -d '{\"name\":\"perm-probe\",\"qty\":1}' " + base + "/api/{{resource}}",
            "stat -c 'db_mode=%a' " + db + " 2>/dev/null || echo db_mode=missing",
            "stat -c 'dir_mode=%a' " + data + "/store 2>/dev/null || echo dir_mode=missing",
            "tail -n 10 " + logs + "/service.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"EACCES: permission denied", "The write fails because the application cannot create its temporary file."),
            _out(r"db_mode=444", "The record file carries no write permission."),
            _out(r"dir_mode=555", "The containing directory carries no write permission."),
        ),
        l1="Reads work normally but every write fails with a permission error after the application tries to persist it. Inspect the write access of the persisted collection and its directory against the account the application runs as.",
        l2="Root cause: records.json is mode 0444 and its directory is mode 0555, so the API cannot create its temporary file and every write fails with EACCES.",
        l3="Restore write permissions on records.json and its directory (0644 file, 0755 directory), then /opt/canonical_init/start.sh restart and confirm a write returns HTTP 200.",
        symptoms=("Writes fail with a permission error while reads remain healthy.",),
        requirements=("The storage directory must be writable by the service account.",),
        verify=("write_via_proxy",),
        verify_params={"seed_name": "readonly-seed"},
        masks=("upstream_port_wrong", "node_port_mismatch", "trailing_slash_strip", "forward_headers_dropped", "rate_limit_strict"),
        conflicts=("missing_dir", "json_store_corrupt"),
    )

    faults["missing_dir"] = FaultSpec(
        slug="missing_dir",
        layer="storage",
        locus_type="file",
        locus_path=data + "/store",
        locus_symbol="store directory",
        summary="The directory that holds the record file is missing, so the atomic replace fails with ENOENT and every write answers 500.",
        inject=(
            "rm -rf " + data + "/store\n"
            "test ! -e " + data + "/store\n"
        ),
        solve=(
            "mkdir -p " + data + "/store\n"
            "[ -f " + db + " ] || printf '%s\\n' '{\"records\": [{\"id\": 1, \"name\": \"missing-seed\", \"qty\": 1}]}' > " + db + "\n"
        ),
        probe=_probe(
            CURL + " -X POST -H 'Content-Type: application/json' -d '{\"name\":\"dir-probe\",\"qty\":1}' " + base + "/api/{{resource}}",
            "test -d " + data + "/store && echo store_dir_present=yes || echo store_dir_present=no",
        ),
        evidence=(
            _out(r"ENOENT: no such file or directory", "The write fails because the record directory is absent."),
            _out(r"store_dir_present=no", "The expected record directory does not exist on disk."),
        ),
        l1="Reads work normally but every write fails because the storage location is absent from disk. Inspect the directory tree the application writes into and confirm the expected storage path exists for the account the service runs as.",
        l2="Root cause: the store directory " + data + "/store is missing, so the API cannot create its temporary file and every write fails with ENOENT.",
        l3="Recreate " + data + "/store, then /opt/canonical_init/start.sh restart and confirm a write returns HTTP 200.",
        symptoms=("Writes fail because the storage location is absent while reads remain healthy.",),
        requirements=("The storage directory must exist for the service account.",),
        verify=("write_via_proxy",),
        verify_params={"seed_name": "missing-seed"},
        masks=("upstream_port_wrong", "node_port_mismatch", "trailing_slash_strip", "forward_headers_dropped", "rate_limit_strict"),
        conflicts=("store_readonly", "json_store_corrupt"),
    )

    faults["admin_header_dropped"] = FaultSpec(
        slug="admin_header_dropped",
        layer="auth",
        locus_type="file",
        locus_path=conf,
        locus_symbol="X-Api-Token",
        summary="The admin location blanks the API token header, so the upstream answers 401 for every admin request.",
        inject=(
            _py(
                "from pathlib import Path\n"
                f'path = Path("{conf}")\n'
                "text = path.read_text()\n"
                'old = \'    location /admin/ {\\n        proxy_pass http://backend;\\n        proxy_set_header Host $host;\\n        proxy_set_header X-Api-Token $http_x_api_token;\'\n'
                'new = \'    location /admin/ {\\n        proxy_pass http://backend;\\n        proxy_set_header Host $host;\\n        proxy_set_header X-Api-Token "";\'\n'
                "text = text.replace(old, new)\n"
                "path.write_text(text)\n"
            )
            + "grep -q 'X-Api-Token \"\";' " + conf + "\n"
        ),
        solve=(
            _py(
                "from pathlib import Path\n"
                f'path = Path("{conf}")\n'
                "text = path.read_text()\n"
                'text = text.replace(\'proxy_set_header X-Api-Token "";\', "proxy_set_header X-Api-Token $http_x_api_token;")\n'
                "path.write_text(text)\n"
            )
        ),
        probe=_probe(
            CURL + " -o /dev/null -w 'admin=%{http_code}\\n' " + base + "/admin/stats",
            "tail -n 10 " + logs + "/service.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"admin=401", "The admin route rejects the published credential."),
            _out(r"AuthenticationError: invalid admin token", "The upstream never receives the credential the client presented."),
            _file(conf, r'proxy_set_header X-Api-Token "";', "The admin location blanks the credential header."),
        ),
        l1="Admin requests are rejected as unauthorized even though clients present the published credential. Inspect which headers the gateway forwards on the admin route and compare them with the credential the client supplied.",
        l2="Root cause: the admin location in {{cfg_name}} sets X-Api-Token to an empty value, so the API answers 401 AuthenticationError.",
        l3="Forward the client header again (X-Api-Token) in the admin location of {{cfg_name}}, then /opt/canonical_init/start.sh restart and confirm /admin/stats returns HTTP 200.",
        symptoms=("Admin routes return HTTP 401 with the published token.",),
        requirements=("Admin requests with the published token must succeed.",),
        verify=("admin_ok",),
        masks=("upstream_port_wrong", "node_port_mismatch"),
    )

    faults["static_alias_wrong"] = FaultSpec(
        slug="static_alias_wrong",
        layer="proxy",
        locus_type="file",
        locus_path=conf,
        locus_symbol="location /static/",
        summary="The static location aliases a directory that does not exist, so every static asset request returns 404.",
        inject=(
            _replace_py(conf, "alias {{static}}/;", "alias /srv/assets/;")
            + "grep -q 'alias /srv/assets/;' " + conf + "\n"
        ),
        solve=_replace_py(conf, "alias /srv/assets/;", "alias {{static}}/;"),
        probe=_probe(
            CURL + " -o /dev/null -w 'asset=%{http_code}\\n' " + base + "/static/index.html",
            "tail -n 10 " + logs + "/nginx-error.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r'open\(\) "/srv/assets/index.html" failed \(2: No such file or directory\)', "The proxy resolves the asset under a directory that does not exist."),
            _file(conf, r"alias /srv/assets/;", "The static location aliases the wrong directory."),
        ),
        l1="API routes answer normally but published asset requests report not found through the gateway. Inspect the asset location mapping and confirm the directory it serves exists and holds the published files.",
        l2="Root cause: the static location in {{cfg_name}} aliases /srv/assets/ instead of {{static}}/, so nginx reports a missing file and answers 404.",
        l3="Point the static alias in {{cfg_name}} back at {{static}}/, then /opt/canonical_init/start.sh restart and confirm /static/index.html returns HTTP 200.",
        symptoms=("Static asset requests return HTTP 404 through the gateway.",),
        requirements=("Published assets must be served from the documented directory.",),
        verify=("static_fetch",),
        masks=(),
    )

    faults["rate_limit_strict"] = FaultSpec(
        slug="rate_limit_strict",
        layer="proxy",
        locus_type="file",
        locus_path=nginx_conf,
        locus_symbol="limit_req_zone",
        summary="A one-request-per-minute limiter with no meaningful burst allowance rejects ordinary back-to-back reads with HTTP 503.",
        inject=(
            _py(
                "from pathlib import Path\n"
                f'nginx = Path("{nginx_conf}")\n'
                'text = nginx.read_text().replace("    upstream backend {", "    limit_req_zone $binary_remote_addr zone=api:1m rate=1r/m;\\n    upstream backend {", 1)\n'
                "nginx.write_text(text)\n"
                f'app = Path("{conf}")\n'
                'body = app.read_text().replace("    location /api/ {\\n", "    location /api/ {\\n        limit_req zone=api burst=1 nodelay;\\n", 1)\n'
                "app.write_text(body)\n"
            )
            + "grep -q 'rate=1r/m' " + nginx_conf + "\n"
            + "grep -q 'limit_req zone=api burst=1 nodelay;' " + conf + "\n"
        ),
        solve=(
            _py(
                "from pathlib import Path\n"
                f'nginx = Path("{nginx_conf}")\n'
                'text = nginx.read_text().replace("    limit_req_zone $binary_remote_addr zone=api:1m rate=1r/m;\\n", "")\n'
                "nginx.write_text(text)\n"
                f'app = Path("{conf}")\n'
                'body = app.read_text().replace("        limit_req zone=api burst=1 nodelay;\\n", "")\n'
                "app.write_text(body)\n"
            )
        ),
        probe=_probe(
            "for i in 1 2 3 4 5; do " + CURL + " -o /dev/null -w '%{http_code}\\n' " + base + "/api/{{resource}}; done",
            "tail -n 20 " + logs + "/nginx-error.log 2>/dev/null || true",
        ),
        evidence=(
            _out(r"limiting requests, excess:", "The limiter sheds ordinary back-to-back reads."),
            _file(nginx_conf, r"rate=1r/m", "The configured request rate is far below normal traffic."),
        ),
        l1="A single read succeeds but several quick reads in a row are refused by the gateway as over capacity. Inspect the request admission rules for API traffic and compare the configured allowance with ordinary browsing behaviour.",
        l2="Root cause: nginx.conf defines a request limiter at one request per minute with no burst allowance, so ordinary back-to-back reads are shed with 503.",
        l3="Remove the rate limiter from nginx.conf and its use in {{cfg_name}}, then /opt/canonical_init/start.sh restart and confirm five back-to-back reads all return HTTP 200.",
        symptoms=("Several quick reads in a row return HTTP 503 from the gateway.",),
        requirements=("Five back-to-back reads must all return HTTP 200.",),
        verify=("burst_ok", "concurrent_gets"),
        masks=("upstream_port_wrong", "node_port_mismatch", "trailing_slash_strip"),
    )

    return faults
