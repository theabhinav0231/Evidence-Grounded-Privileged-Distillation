#!/usr/bin/env python3
"""Clean-room behavioral verifier for nginx_10_split_routing_auth_header_plus_backend_bug.

Runs from an external read-only /verifier directory inside a fresh container and
uses the standard library only. It restarts the stack from disk, reads the admin
token the deployment exports, then proves the console works end to end: stats
that match the store, refusals for missing and wrong tokens, public API traffic,
and persistence across a second restart.
"""

import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:8080"
START = "/opt/canonical_init/start.sh"
ENV_FILE = Path("/etc/app/app.env")
SEEDED = ("widget-a", "widget-b")


def _decode(raw):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"_raw": raw[:300]}


def call(path, token=None, method="GET", payload=None, timeout=8.0):
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["X-Api-Token"] = token
    request = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _decode(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return exc.code, _decode(exc.read().decode("utf-8", "replace"))


def admin_token():
    """Read the token the deployment exports, whichever name the app now uses."""
    if not ENV_FILE.exists():
        raise RuntimeError(f"{ENV_FILE} is missing")
    values = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$", line)
        if match:
            values[match.group(1)] = match.group(2).strip().strip('"').strip("'")
    for name in ("API_ADMIN_TOKEN", "ADMIN_API_TOKEN"):
        if values.get(name):
            return values[name]
    raise RuntimeError("no admin token is exported by the deployment environment file")


def restart():
    """Reboot the API and the proxy from disk through the canonical launcher."""
    subprocess.run([START, "restart"], check=True, timeout=30)
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            call("/health", timeout=2)
            return
        except Exception:  # connection refused while nginx boots
            time.sleep(0.3)
    raise RuntimeError("gateway never accepted a connection after restart")


def main():
    checks = {
        "restart_ok": False,
        "health_via_proxy": False,
        "public_api_ok": False,
        "unknown_route_404": False,
        "admin_requires_token": False,
        "admin_rejects_wrong_token": False,
        "admin_stats_live": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = call("/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_via_proxy"] = True

        status, listing = call("/api/items")
        names = {item.get("name") for item in listing.get("items", [])}
        missing = [seed for seed in SEEDED if seed not in names]
        assert status == 200 and not missing, f"GET /api/items -> {status}, missing {missing}"
        checks["public_api_ok"] = True

        missing_path = f"/api/missing-{uuid.uuid4().hex[:10]}"
        status, body = call(missing_path)
        assert status == 404, f"unknown API route -> {status} {body[:120]}, expected 404"
        checks["unknown_route_404"] = True

        status, body = call("/admin/stats")
        assert status == 401, f"GET /admin/stats without a token -> {status} {body}"
        checks["admin_requires_token"] = True

        status, body = call("/admin/stats", token="not-the-token")
        assert status == 401, f"GET /admin/stats with a wrong token -> {status} {body}"
        checks["admin_rejects_wrong_token"] = True

        token = admin_token()
        status, stats = call("/admin/stats", token=token)
        assert status == 200, f"GET /admin/stats with the configured token -> {status} {stats}"
        items = listing.get("items", [])
        expected_qty = sum(int(entry.get("qty", 0)) for entry in items)
        assert stats.get("items") == len(items) and stats.get("total_qty") == expected_qty, (
            f"console statistics {stats} do not match the store ({len(items)} rows, {expected_qty} units)"
        )
        checks["admin_stats_live"] = True

        name = "probe-" + uuid.uuid4().hex[:10]
        status, created = call("/api/items", method="POST", payload={"name": name, "qty": 6})
        assert status in (200, 201) and created.get("name") == name, (
            f"POST /api/items -> {status} {created}"
        )

        # Second reboot proves the write reached the on-disk store.
        restart()
        status, listing = call("/api/items")
        names = {item.get("name") for item in listing.get("items", [])}
        assert status == 200 and name in names, f"item '{name}' is gone after restart ({status})"
        status, stats = call("/admin/stats", token=admin_token())
        assert status == 200 and stats.get("items") == len(names), (
            f"console statistics after restart -> {status} {stats}"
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
