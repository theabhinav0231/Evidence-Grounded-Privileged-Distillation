#!/usr/bin/env python3
"""Clean-room behavioral verifier for nginx_09_upstream_keepalive_and_http11.

Runs from an external read-only /verifier directory inside a fresh container and
uses the standard library only. It restarts the stack from disk, then proves the
gateway is up, that the live feed is really streamed (first bytes early, every
tick present), and that the feed request actually reached the application as
HTTP/1.1 - so rewriting the backend to tolerate a downgraded proxy does not pass
as a repair.
"""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:8080"
START = "/opt/canonical_init/start.sh"
UPSTREAM_LOG = Path("/var/log/app/api.log")
SEEDED = ("widget-a", "widget-b")
FEED_SECONDS = 1.6
FIRST_BYTE_BUDGET = 1.1


def _decode(raw):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"_raw": raw[:200]}


def fetch(path, timeout=8.0):
    request = urllib.request.Request(BASE + path, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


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
    """Reboot the API and the proxy from disk through the canonical launcher."""
    subprocess.run([START, "restart"], check=True, timeout=30)
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            fetch("/health", timeout=2)
            return
        except Exception:  # connection refused while nginx boots
            time.sleep(0.3)
    raise RuntimeError("gateway never accepted a connection after restart")


def item_names(listing):
    return {item.get("name") for item in listing.get("items", [])}


def upstream_log():
    if not UPSTREAM_LOG.exists():
        return ""
    return UPSTREAM_LOG.read_text(encoding="utf-8", errors="replace")


def stream_probe():
    """Return (status, first-byte delay, total time, decoded body)."""
    request = urllib.request.Request(BASE + "/api/stream", method="GET")
    started = time.time()
    try:
        response = urllib.request.urlopen(request, timeout=20)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return exc.code, time.time() - started, time.time() - started, body
    with response:
        first = response.read(1)
        if not first:
            return response.status, time.time() - started, time.time() - started, ""
        first_delay = time.time() - started
        rest = response.read().decode("utf-8", "replace")
        return response.status, first_delay, time.time() - started, first.decode() + rest


def main():
    checks = {
        "restart_ok": False,
        "health_via_proxy": False,
        "items_via_proxy": False,
        "stream_served": False,
        "stream_incremental": False,
        "upstream_speaks_http11": False,
        "unknown_route_404": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = fetch("/health")
        assert status == 200 and "ok" in body, f"GET /health -> {status} {body[:120]}"
        checks["health_via_proxy"] = True

        status, listing = request_json("GET", "/api/items")
        names = item_names(listing)
        missing = [seed for seed in SEEDED if seed not in names]
        assert status == 200 and not missing, f"GET /api/items -> {status}, missing {missing}"
        checks["items_via_proxy"] = True

        status, first_delay, total, feed = stream_probe()
        assert status == 200, f"GET /api/stream -> {status} {feed[:200]}"
        assert "tick-0" in feed and "tick-4" in feed, (
            f"the live feed did not deliver its events: {feed[:300]}"
        )
        checks["stream_served"] = True

        assert first_delay <= FIRST_BYTE_BUDGET, (
            f"the first stream bytes arrived after {first_delay:.2f}s of a {total:.2f}s feed; "
            "the feed is not being delivered incrementally"
        )
        assert total >= FEED_SECONDS, (
            f"the feed finished in {total:.2f}s, too fast for the real five-tick workload"
        )
        checks["stream_incremental"] = True

        # The feed must reach the application over HTTP/1.1; tolerating a downgraded
        # proxy inside the application is not a repair of the proxy.
        log_text = upstream_log()
        assert '"GET /api/stream HTTP/1.1"' in log_text, (
            "the feed request reached the application without HTTP/1.1; the proxy is still "
            "downgrading the upstream protocol"
        )
        checks["upstream_speaks_http11"] = True

        missing_path = f"/api/missing-{uuid.uuid4().hex[:10]}"
        status, body = fetch(missing_path)
        assert status == 404, f"unknown API route -> {status} {body[:120]}, expected 404"
        checks["unknown_route_404"] = True

        name = "probe-" + uuid.uuid4().hex[:10]
        status, created = request_json("POST", "/api/items", {"name": name, "qty": 4})
        assert status in (200, 201) and created.get("name") == name, (
            f"POST /api/items -> {status} {created}"
        )

        # Second reboot proves the write reached the on-disk store.
        restart()
        status, listing = request_json("GET", "/api/items")
        assert status == 200 and name in item_names(listing), (
            f"item '{name}' is gone after restart (GET /api/items -> {status})"
        )
        status, _, _, feed = stream_probe()
        assert status == 200 and "tick-4" in feed, "the live feed broke after the restart"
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
