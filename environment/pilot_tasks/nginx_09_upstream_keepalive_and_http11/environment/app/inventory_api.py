#!/usr/bin/env python3
"""Inventory API with a chunked live feed.

The feed is a server-sent-events style stream: five ticks, 0.4 seconds apart.
It only speaks HTTP/1.1, because it relies on chunked transfer encoding to push
each tick to the client as soon as it is produced.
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
STREAM_TICKS = 5
STREAM_INTERVAL = 0.4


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

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for index in range(STREAM_TICKS):
                payload = f"data: tick-{index}\n\n".encode("utf-8")
                self.wfile.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                self.wfile.flush()
                if index + 1 < STREAM_TICKS:
                    time.sleep(STREAM_INTERVAL)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            log("500 stream client disconnected early")
            return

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
        if path == "/api/stream":
            if self.request_version != "HTTP/1.1":
                log("505 streaming requires HTTP/1.1")
                self._send(505, {"error": "streaming requires HTTP/1.1"})
                return
            self._stream()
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
