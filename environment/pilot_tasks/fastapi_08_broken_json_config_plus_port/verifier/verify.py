#!/usr/bin/env python3
"""Clean-room behavioral verifier for fastapi_08_broken_json_config_plus_port.

Runs from an external read-only /verifier directory in a fresh container and
uses the standard library only. Everything goes through the documented port
127.0.0.1:8000, so a service that parses its settings but binds the wrong port
is indistinguishable from a down service: both fail the restart probe.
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
        except Exception:  # connection refused: wrong port, crashed boot, or still starting
            time.sleep(0.3)
    raise RuntimeError("nothing answered on the documented port 127.0.0.1:8000 after restart")


def item_names(listing):
    return {item.get("name") for item in listing.get("items", [])}


def main():
    checks = {
        "restart_ok": False,
        "health_ok": False,
        "write_ok": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = request_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_ok"] = True

        tag = "probe-" + uuid.uuid4().hex[:10]
        status, created = request_json("POST", "/items", {"name": tag, "qty": 5})
        assert status == 200 and created.get("name") == tag, f"POST /items -> {status} {created}"
        checks["write_ok"] = True

        restart()
        status, listing = request_json("GET", "/items")
        found = item_names(listing)
        assert status == 200 and tag in found, f"item '{tag}' is gone after restart"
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
