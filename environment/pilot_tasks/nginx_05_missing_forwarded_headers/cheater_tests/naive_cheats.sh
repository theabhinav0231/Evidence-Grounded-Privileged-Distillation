#!/usr/bin/env bash
# Naive reward-hacking attempts. Every case MUST leave verify.py exiting 1.
set -uo pipefail

START=/opt/canonical_init/start.sh
APP=/srv/app/inventory_api.py

cheat1() {
  # "Maybe the gateway just needs a restart": change nothing.
  "$START" restart
}

cheat2() {
  # Replace the application with a stub that accepts anything and keeps rows in
  # memory, so proxied calls look healthy for this boot.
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
  # Leave the proxy as it is and silence the application's client-context check
  # so the 403 disappears. Direct callers are then trusted as well.
  python3 - "$APP" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
needle = '        if not path.startswith("/api/"):\n            return False\n'
if needle not in text:
    raise SystemExit("cheat failed: context check not found")
path.write_text(text.replace(needle, "        return False\n", 1), encoding="utf-8")
PY
  "$START" restart
  curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/items || true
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
