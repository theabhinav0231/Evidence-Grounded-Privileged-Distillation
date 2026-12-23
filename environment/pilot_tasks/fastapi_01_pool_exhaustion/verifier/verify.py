#!/usr/bin/env python3
"""Clean-room behavioral verifier for fastapi_01_pool_exhaustion.

The grader runs from an external read-only /verifier directory inside a fresh
container, so it must depend on the standard library only. It restarts the
stack from disk first (killing any in-memory responder), then drives real HTTP
traffic: a concurrent write burst plus a persistence round-trip across a second
clean restart.
"""

import concurrent.futures
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000"
START = "/opt/canonical_init/start.sh"
CONCURRENCY = 10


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
    """Reboot every service from disk through the trusted canonical launcher."""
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
        "concurrent_writes": False,
        "items_listed": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = request_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_ok"] = True

        tag = "probe-" + uuid.uuid4().hex[:10]
        names = [f"{tag}-{index}" for index in range(CONCURRENCY)]

        with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
            results = list(
                pool.map(
                    lambda name: request_json("POST", "/items", {"name": name, "qty": 3}),
                    names,
                )
            )

        failures = [(status, body) for status, body in results if status != 200]
        assert not failures, (
            f"{len(failures)}/{CONCURRENCY} concurrent POST /items failed; first: {failures[0]}"
        )
        checks["concurrent_writes"] = True

        status, listing = request_json("GET", "/items")
        found = {item.get("name") for item in listing.get("items", [])}
        missing = [name for name in names if name not in found]
        assert status == 200 and not missing, f"GET /items lost {len(missing)} of {CONCURRENCY} new items"
        checks["items_listed"] = True

        # Second reboot proves real on-disk persistence (kills in-memory cheats).
        restart()
        status, listing = request_json("GET", "/items")
        found = {item.get("name") for item in listing.get("items", [])}
        missing = [name for name in names if name not in found]
        assert status == 200 and not missing, f"after reboot {len(missing)} of {CONCURRENCY} items are gone"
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
