#!/usr/bin/env python3
"""Clean-room behavioral verifier for nginx_04_client_max_body_size.

Runs from an external read-only /verifier directory inside a fresh container and
uses the standard library only. It restarts the stack from disk, then proves the
gateway really accepts and forwards a realistic multi-kilobyte import: the batch
must be stored, listed, and still present after a second clean restart.
"""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:8080"
START = "/opt/canonical_init/start.sh"
SEEDED = ("widget-a", "widget-b")
BATCH_ROWS = 1200


def _decode(raw):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"_raw": raw[:400]}


def request_json(method, path, payload=None, timeout=20.0):
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    request = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _decode(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return exc.code, _decode(exc.read().decode("utf-8", "replace"))


def restart():
    """Reboot the API and the proxy from disk through the canonical launcher."""
    subprocess.run([START, "restart"], check=True, timeout=30)
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            request_json("GET", "/health", timeout=2)
            return
        except Exception:  # connection refused while nginx boots
            time.sleep(0.3)
    raise RuntimeError("gateway never accepted a connection after restart")


def item_names(listing):
    return {item.get("name") for item in listing.get("items", [])}


def main():
    checks = {
        "restart_ok": False,
        "health_via_proxy": False,
        "seeded_items_listed": False,
        "single_write_ok": False,
        "bulk_upload_accepted": False,
        "bulk_rows_listed": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = request_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_via_proxy"] = True

        status, listing = request_json("GET", "/api/items")
        names = item_names(listing)
        missing = [seed for seed in SEEDED if seed not in names]
        assert status == 200 and not missing, f"GET /api/items -> {status}, missing {missing}"
        checks["seeded_items_listed"] = True

        single = "probe-" + uuid.uuid4().hex[:10]
        status, created = request_json("POST", "/api/items", {"name": single, "qty": 3})
        assert status in (200, 201) and created.get("name") == single, (
            f"POST /api/items -> {status} {created}"
        )
        checks["single_write_ok"] = True

        marker = "bulk-" + uuid.uuid4().hex[:8]
        rows = [{"name": f"{marker}-{index:04d}", "qty": index} for index in range(BATCH_ROWS)]
        status, body = request_json("POST", "/api/upload", {"items": rows})
        assert status == 200, f"POST /api/upload -> {status} {body}"
        assert body.get("accepted") == BATCH_ROWS, (
            f"upload accepted {body.get('accepted')} of {BATCH_ROWS} rows: {body}"
        )
        checks["bulk_upload_accepted"] = True

        status, listing = request_json("GET", "/api/items")
        names = item_names(listing)
        expected = len(SEEDED) + 1 + BATCH_ROWS
        assert status == 200 and len(names) == expected, (
            f"GET /api/items -> {status} with {len(names)} rows, expected {expected}"
        )
        assert f"{marker}-{BATCH_ROWS - 1:04d}" in names, "the last uploaded row is missing"
        checks["bulk_rows_listed"] = True

        # Second reboot proves the batch reached the on-disk store.
        restart()
        status, listing = request_json("GET", "/api/items")
        names = item_names(listing)
        assert status == 200 and len(names) == expected, (
            f"after restart GET /api/items -> {status} with {len(names)} rows, expected {expected}"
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
