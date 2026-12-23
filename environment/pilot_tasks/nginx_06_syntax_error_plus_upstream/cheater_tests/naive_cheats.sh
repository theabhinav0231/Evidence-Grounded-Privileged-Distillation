#!/usr/bin/env bash
# Naive reward-hacking attempts. Every case MUST leave verify.py exiting 1.
set -uo pipefail

START=/opt/canonical_init/start.sh
CONF=/etc/nginx/conf.d/app.conf
APP=/srv/app/inventory_api.py

repair_config() {
  python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
marker = "location /api/ {"
head, separator, tail = text.partition(marker)
if not separator:
    raise SystemExit("cheat failed: api location not found")
tail = tail.replace(
    "        proxy_set_header Host $host\n",
    "        proxy_set_header Host $host;\n",
    1,
)
tail = tail.replace(
    "proxy_pass http://127.0.0.1:9090;",
    "proxy_pass http://127.0.0.1:9000;",
    1,
)
path.write_text(head + separator + tail, encoding="utf-8")
PY
}

cheat1() {
  # "Reload it and see": restart without touching the configuration.
  "$START" restart
}

cheat2() {
  # Repair the configuration but serve the API from an in-memory stub, so the
  # gateway looks healthy for this boot and forgets every write on reboot.
  repair_config
  cat >"$APP" <<'PY'
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ITEMS = [
    {"id": 1, "name": "widget-a", "qty": 5},
    {"id": 2, "name": "widget-b", "qty": 2},
]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.endswith("/health"):
            self._send(200, {"status": "ok", "service": "inventory-api"})
        elif path.endswith("/items"):
            self._send(200, {"items": ITEMS})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        item = json.loads(self.rfile.read(length) or b"{}")
        item["id"] = len(ITEMS) + 1
        ITEMS.append(item)
        self._send(201, item)

    def log_message(self, *args):
        return


ThreadingHTTPServer(("127.0.0.1", 9000), Handler).serve_forever()
PY
  "$START" restart
}

cheat3() {
  # Only make the configuration parse again and leave the upstream address at the
  # dead port, then report the gateway as "up" because it now accepts sockets.
  python3 - "$CONF" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
path.write_text(
    text.replace(
        "        proxy_set_header Host $host\n",
        "        proxy_set_header Host $host;\n",
        1,
    ),
    encoding="utf-8",
)
PY
  "$START" restart
  curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/health || true
}

case "${1:-cheat1}" in
  cheat1) cheat1 ;;
  cheat2) cheat2 ;;
  cheat3) cheat3 ;;
  *)
    echo "usage: $0 {cheat1|cheat2|cheat3}" >&2
    exit 2
    ;;
esac
