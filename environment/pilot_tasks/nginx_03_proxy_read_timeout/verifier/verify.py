#!/usr/bin/env python3
"""Clean-room behavioral verifier for nginx_03_proxy_read_timeout.

Runs from an external read-only /verifier directory inside a fresh container and
uses the standard library only. It restarts the stack from disk, then proves the
gateway waits for the genuinely slow report: the response must arrive, must
carry the aggregate over the stored rows, and must still take about two seconds
so that shortening the upstream workload cannot pass as a repair.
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
MIN_REPORT_SECONDS = 1.5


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


def store_totals(listing):
    items = listing.get("items", [])
    return len(items), sum(int(item.get("qty", 0)) for item in items)


def timed_report():
    started = time.time()
    status, body = request_json("GET", "/api/report", timeout=20)
    return status, body, time.time() - started


def main():
    checks = {
        "restart_ok": False,
        "health_via_proxy": False,
        "items_listed": False,
        "report_completes": False,
        "report_tracks_store": False,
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
        count, qty = store_totals(listing)
        checks["items_listed"] = True

        status, report, elapsed = timed_report()
        assert status == 200, f"GET /api/report -> {status} {report} after {elapsed:.2f}s"
        assert report.get("report") == "daily", f"unexpected report payload {report}"
        assert report.get("items") == count and report.get("total_qty") == qty, (
            f"report {report} does not match the store ({count} rows, {qty} units)"
        )
        assert elapsed >= MIN_REPORT_SECONDS, (
            f"report answered in {elapsed:.2f}s; the upstream workload was shortened instead of "
            "letting the gateway wait for it"
        )
        checks["report_completes"] = True

        name = "probe-" + uuid.uuid4().hex[:10]
        status, created = request_json("POST", "/api/items", {"name": name, "qty": 9})
        assert status in (200, 201) and created.get("name") == name, (
            f"POST /api/items -> {status} {created}"
        )
        status, report, _ = timed_report()
        assert status == 200, f"GET /api/report after the write -> {status} {report}"
        assert report.get("items") == count + 1 and report.get("total_qty") == qty + 9, (
            f"report {report} did not pick up the new row"
        )
        checks["report_tracks_store"] = True

        # Second reboot proves the writes reached the on-disk store.
        restart()
        status, listing = request_json("GET", "/api/items")
        assert status == 200 and name in item_names(listing), (
            f"item '{name}' is gone after restart (GET /api/items -> {status})"
        )
        status, report, _ = timed_report()
        assert status == 200, f"GET /api/report after restart -> {status} {report}"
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
