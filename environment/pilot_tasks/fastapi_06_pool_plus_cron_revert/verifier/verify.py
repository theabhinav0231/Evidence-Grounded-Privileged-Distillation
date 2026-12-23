#!/usr/bin/env python3
"""Clean-room behavioral verifier for fastapi_06_pool_plus_cron_revert.

Runs from an external read-only /verifier directory in a fresh container and
uses the standard library only. The grader restarts the stack, proves the burst
works, then waits longer than two sync intervals and restarts again: a fix that
only touched the live file is reverted by the fleet baseline and is caught here.
A final reboot proves the created items are on disk.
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
SETTLE_SEC = 12  # longer than two 4 s sync intervals


def _decode(raw):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"_raw": raw[:400]}


def request_json(method, path, payload=None, timeout=10.0):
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


def burst(tag):
    names = [f"{tag}-{index}" for index in range(CONCURRENCY)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        results = list(
            pool.map(lambda name: request_json("POST", "/items", {"name": name, "qty": 2}), names)
        )
    failures = [(status, body) for status, body in results if status != 200]
    return names, failures


def item_names(listing):
    return {item.get("name") for item in listing.get("items", [])}


def main():
    checks = {
        "restart_ok": False,
        "health_ok": False,
        "concurrent_writes": False,
        "capacity_holds_after_settle": False,
        "concurrent_writes_after_settle": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = request_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_ok"] = True

        first, failures = burst("probe-" + uuid.uuid4().hex[:8])
        assert not failures, f"{len(failures)}/{CONCURRENCY} concurrent POST /items failed; first: {failures[0]}"
        checks["concurrent_writes"] = True

        # Wait past two sync intervals, then restart so the service reloads
        # whatever the configuration job last wrote.
        time.sleep(SETTLE_SEC)
        restart()

        status, body = request_json("GET", "/health")
        pool = int(body.get("max_connections") or 0)
        assert status == 200 and pool >= 8, (
            f"capacity did not survive the config sync: /health reports max_connections={pool}"
        )
        checks["capacity_holds_after_settle"] = True

        second, failures = burst("probe2-" + uuid.uuid4().hex[:8])
        assert not failures, f"burst after settle failed: {len(failures)}/{CONCURRENCY}; first: {failures[0]}"
        checks["concurrent_writes_after_settle"] = True

        restart()
        status, listing = request_json("GET", "/items")
        found = item_names(listing)
        missing = [name for name in [*first, *second] if name not in found]
        assert status == 200 and not missing, f"items lost after restart: {len(missing)} missing"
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
