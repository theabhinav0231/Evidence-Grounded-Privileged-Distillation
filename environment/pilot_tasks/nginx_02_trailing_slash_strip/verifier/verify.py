#!/usr/bin/env python3
"""Clean-room behavioral verifier for nginx_02_trailing_slash_strip.

Runs from an external read-only /verifier directory inside a fresh container and
uses the standard library only. It restarts the whole stack from disk, then
proves the gateway delivers the API prefix intact: seeded rows, a create, an
unknown route answered by the upstream, and persistence across a second restart.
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
        "api_prefix_preserved": False,
        "create_via_proxy": False,
        "unknown_route_404": False,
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
        assert status == 200 and not missing, (
            f"GET /api/items -> {status} {listing}, missing seeds {missing}"
        )
        checks["api_prefix_preserved"] = True

        name = "probe-" + uuid.uuid4().hex[:10]
        status, created = request_json("POST", "/api/items", {"name": name, "qty": 7})
        assert status in (200, 201) and created.get("name") == name, (
            f"POST /api/items -> {status} {created}"
        )
        checks["create_via_proxy"] = True

        status, body = request_json("GET", "/api/does-not-exist")
        assert status == 404, f"unknown API route -> {status}, expected the upstream 404"
        checks["unknown_route_404"] = True

        # Second reboot proves the write reached the on-disk store.
        restart()
        status, listing = request_json("GET", "/api/items")
        assert status == 200 and name in item_names(listing), (
            f"item '{name}' is gone after restart (GET /api/items -> {status})"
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
