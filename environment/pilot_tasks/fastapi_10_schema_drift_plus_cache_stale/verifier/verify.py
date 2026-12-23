#!/usr/bin/env python3
"""Clean-room behavioral verifier for fastapi_10_schema_drift_plus_cache_stale.

Runs from an external read-only /verifier directory in a fresh container and
uses the standard library only. The sequence is deliberately ordered by
dependency: reads must work (schema), then an update must be visible on the very
next read (cache), then the documented new -> paid -> shipped chain must be
accepted (transition guard). A final reboot proves persistence.
"""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
START = "/opt/canonical_init/start.sh"


def _decode(raw):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"_raw": raw[:400]}


def request_json(method, path, payload=None, timeout=8.0):
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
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


def main():
    checks = {
        "restart_ok": False,
        "health_ok": False,
        "status_readable": False,
        "update_visible_immediately": False,
        "valid_transition_chain": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = request_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_ok"] = True

        status, order = request_json("GET", "/orders/1")
        assert status == 200 and order.get("status") == "new", (
            f"GET /orders/1 -> {status} {order}"
        )
        checks["status_readable"] = True

        status, body = request_json("PATCH", "/orders/1", {"status": "paid"})
        assert status == 200, f"PATCH /orders/1 -> paid answered {status} {body}"

        status, order = request_json("GET", "/orders/1")
        assert status == 200 and order.get("status") == "paid", (
            f"read after update served '{order.get('status')}' instead of 'paid'"
        )
        checks["update_visible_immediately"] = True

        status, body = request_json("PATCH", "/orders/1", {"status": "shipped"})
        assert status == 200, f"PATCH paid -> shipped answered {status} {body}"

        status, order = request_json("GET", "/orders/1")
        assert status == 200 and order.get("status") == "shipped", (
            f"read after shipping served '{order.get('status')}'"
        )
        checks["valid_transition_chain"] = True

        restart()
        status, order = request_json("GET", "/orders/1")
        assert status == 200 and order.get("status") == "shipped", (
            f"status lost after restart: {status} {order}"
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
