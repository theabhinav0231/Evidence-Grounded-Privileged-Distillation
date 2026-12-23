#!/usr/bin/env python3
"""Inventory API with a token-protected operations console.

The public routes under /api/ need no token. The console route /admin/stats
requires an X-Api-Token header that matches the token exported by the service
environment file.
"""

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA_PATH = Path("/var/lib/app/items.json")
LOG_PATH = Path("/var/log/app/api.log")
STORE_LOCK = threading.Lock()
LOG_LOCK = threading.Lock()


def log(message):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n"
    with LOG_LOCK:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line)


def load_items():
    if not DATA_PATH.exists():
        return []
    try:
        return json.loads(DATA_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


def save_items(items):
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = DATA_PATH.with_name(DATA_PATH.name + ".tmp")
    temporary.write_text(json.dumps(items, indent=2), encoding="utf-8")
    os.replace(temporary, DATA_PATH)


class Handler(BaseHTTPRequestHandler):
    server_version = "InventoryAPI/1.0"
    protocol_version = "HTTP/1.1"

    def _send(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _admin_stats(self):
        token = self.headers.get("X-Api-Token")
        if not token:
            if self.headers.get("User-Agent"):
                log("401 Missing X-Api-Token")
            else:
                # No token and no client headers at all: a proxy stripped them.
                log("401 Missing X-Api-Token (client headers stripped)")
            self._send(401, {"error": "Missing X-Api-Token"})
            return
        expected = os.environ.get("API_ADMIN_TOKEN")
        if not expected:
            log("401 Invalid token (no expected token configured)")
            self._send(401, {"error": "Invalid token"})
            return
        if token != expected:
            log("401 Invalid token")
            self._send(401, {"error": "Invalid token"})
            return
        with STORE_LOCK:
            items = load_items()
        self._send(
            200,
            {
                "service": "inventory-api",
                "items": len(items),
                "total_qty": sum(int(entry.get("qty", 0)) for entry in items),
                "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._send(200, {"status": "ok", "service": "inventory-api"})
            return
        if path == "/api/items":
            with STORE_LOCK:
                items = load_items()
            self._send(200, {"items": items})
            return
        if path == "/admin/stats":
            self._admin_stats()
            return
        self._send(404, {"error": "not found", "path": path})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path != "/api/items":
            self._send(404, {"error": "not found", "path": path})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid json"})
            return
        name = payload.get("name")
        qty = payload.get("qty")
        if not isinstance(name, str) or not name.strip() or not isinstance(qty, int):
            self._send(422, {"error": "name (string) and qty (integer) are required"})
            return
        with STORE_LOCK:
            items = load_items()
            item = {
                "id": max((entry.get("id", 0) for entry in items), default=0) + 1,
                "name": name,
                "qty": qty,
            }
            items.append(item)
            save_items(items)
        self._send(201, item)

    def log_message(self, fmt, *args):
        status = args[1] if len(args) > 1 else ""
        log(f'{self.address_string()} "{self.requestline}" {status}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    options = parser.parse_args()

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not DATA_PATH.exists():
        save_items([])

    log(f"inventory-api starting on {options.host}:{options.port}")
    httpd = ThreadingHTTPServer((options.host, options.port), Handler)
    httpd.daemon_threads = True
    log(f"listening on http://{options.host}:{options.port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
