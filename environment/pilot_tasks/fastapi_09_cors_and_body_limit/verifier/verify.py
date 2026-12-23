#!/usr/bin/env python3
"""Clean-room behavioral verifier for fastapi_09_cors_and_body_limit.

Runs from an external read-only /verifier directory in a fresh container and
uses the standard library only. It exercises both guards independently: a
charset-tagged small batch (media-type handling), a plain small batch, and a
multi-kilobyte batch (payload ceiling). Rows must survive a second reboot.
"""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000"
START = "/opt/canonical_init/start.sh"
SMALL_ITEMS = 3
LARGE_ITEMS = 1200
CHARSET = "application/json; charset=utf-8"


def _decode(raw):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"_raw": raw[:400]}


def request_json(method, path, payload=None, content_type="application/json", timeout=20.0):
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {}
    if body is not None:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _decode(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return exc.code, _decode(exc.read().decode("utf-8", "replace"))


def restart():
    subprocess.run([START, "restart"], check=True, timeout=30)
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            request_json("GET", "/health", timeout=2)
            return
        except Exception:  # connection refused while uvicorn boots
            time.sleep(0.3)
    raise RuntimeError("service never accepted a connection after restart")


def batch(prefix, count):
    return {"items": [{"name": f"{prefix}-{index}", "qty": index} for index in range(count)]}


def main():
    checks = {
        "restart_ok": False,
        "health_ok": False,
        "charset_media_type": False,
        "plain_media_type": False,
        "large_batch": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = request_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_ok"] = True

        tag = uuid.uuid4().hex[:8]

        status, body = request_json(
            "POST", "/batch", batch(f"charset-{tag}", SMALL_ITEMS), content_type=CHARSET
        )
        assert status == 200 and body.get("inserted") == SMALL_ITEMS, (
            f"charset-tagged batch -> {status} {body}"
        )
        checks["charset_media_type"] = True

        status, body = request_json("POST", "/batch", batch(f"plain-{tag}", SMALL_ITEMS))
        assert status == 200 and body.get("inserted") == SMALL_ITEMS, (
            f"plain-media-type batch -> {status} {body}"
        )
        checks["plain_media_type"] = True

        status, body = request_json(
            "POST", "/batch", batch(f"bulk-{tag}", LARGE_ITEMS), content_type=CHARSET
        )
        assert status == 200 and body.get("inserted") == LARGE_ITEMS, (
            f"multi-kilobyte batch -> {status} {body}"
        )
        checks["large_batch"] = True

        expected = SMALL_ITEMS * 2 + LARGE_ITEMS
        restart()
        status, listing = request_json("GET", "/items")
        assert status == 200, f"GET /items -> {status}"
        assert len(listing.get("items", [])) == expected, (
            f"expected {expected} persisted rows, found {len(listing.get('items', []))}"
        )
        checks["persistence_after_reboot"] = True

        print(json.dumps({"passed": True, "score": 1.0, "checks": checks, "error": None}))
        sys.exit(0)
    except Exception as exc:  # noqa: BLE001 - every failure is a graded failure
        print(
            json.dumps(
                {
                    "passed": False,
                    "score": 0.0,
                    "checks": checks,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
