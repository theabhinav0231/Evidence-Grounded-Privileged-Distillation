#!/usr/bin/env python3
"""Clean-room behavioral verifier for nginx_07_static_root_perm_and_alias.

Runs from an external read-only /verifier directory inside a fresh container and
uses the standard library only. It restarts the stack from disk, proves the
deployed home page and stylesheet are readable by the worker account and are
served byte-for-byte by the gateway itself (with the application process
stopped, so a proxy stub cannot stand in for static serving), that an unknown
asset still 404s, and that API writes survive a second restart.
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
INDEX = Path("/srv/static/index.html")
STYLESHEET = Path("/srv/static/theme.css")
SEEDED = ("widget-a", "widget-b")


def _decode(raw):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"_raw": raw[:400]}


def fetch_bytes(path, timeout=8.0):
    request = urllib.request.Request(BASE + path, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def fetch(path, timeout=8.0):
    status, body = fetch_bytes(path, timeout=timeout)
    return status, body.decode("utf-8", "replace")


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


def stop_api():
    """Stop the application process so only the gateway can answer static files."""
    subprocess.run(["pkill", "-f", "inventory_api.py"], check=False, timeout=15)
    deadline = time.time() + 8
    while time.time() < deadline:
        try:
            urllib.request.urlopen("http://127.0.0.1:9000/health", timeout=1)
        except Exception:
            return  # nothing answers on the application port any more
        time.sleep(0.3)
    raise RuntimeError("the application process did not stop for the static probe")


def item_names(listing):
    return {item.get("name") for item in listing.get("items", [])}


def main():
    checks = {
        "restart_ok": False,
        "deployed_files_readable": False,
        "home_page_served_by_gateway": False,
        "stylesheet_served_by_gateway": False,
        "unknown_asset_404": False,
        "api_still_healthy": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        # The worker account must be able to read the deployed bundle itself.
        try:
            home = INDEX.read_bytes()
            style = STYLESHEET.read_bytes()
        except OSError as exc:
            raise AssertionError(
                f"the deployed bundle is not readable by the service account: {exc}"
            ) from exc
        assert home.strip() and style.strip(), "the deployed bundle is empty"
        checks["deployed_files_readable"] = True

        # Static serving must not depend on the application process.
        stop_api()

        status, body = fetch_bytes("/")
        assert status == 200, f"GET / with the API stopped -> {status} {body[:200]!r}"
        assert body == home, (
            "GET / did not return the deployed home page document byte-for-byte; "
            "the site must be served from the deployed bundle by the gateway"
        )
        checks["home_page_served_by_gateway"] = True

        status, body = fetch_bytes("/static/theme.css")
        assert status == 200, f"GET /static/theme.css with the API stopped -> {status}"
        assert body == style, (
            "GET /static/theme.css did not return the deployed stylesheet byte-for-byte"
        )
        checks["stylesheet_served_by_gateway"] = True

        missing = f"/static/missing-{uuid.uuid4().hex[:10]}.css"
        status, _ = fetch_bytes(missing)
        assert status == 404, f"unknown asset {missing} -> {status}, expected 404"
        checks["unknown_asset_404"] = True

        # Bring the whole stack back and prove API traffic still works.
        restart()

        status, body = fetch("/health")
        assert status == 200 and "ok" in body, f"GET /health -> {status} {body[:120]}"
        status, listing = request_json("GET", "/api/items")
        names = item_names(listing)
        seeded_missing = [seed for seed in SEEDED if seed not in names]
        assert status == 200 and not seeded_missing, (
            f"GET /api/items -> {status}, missing {seeded_missing}"
        )
        checks["api_still_healthy"] = True

        name = "probe-" + uuid.uuid4().hex[:10]
        status, created = request_json("POST", "/api/items", {"name": name, "qty": 8})
        assert status in (200, 201) and created.get("name") == name, (
            f"POST /api/items -> {status} {created}"
        )

        # Second reboot proves the write reached the on-disk store.
        restart()
        status, listing = request_json("GET", "/api/items")
        assert status == 200 and name in item_names(listing), (
            f"item '{name}' is gone after restart (GET /api/items -> {status})"
        )
        status, body = fetch_bytes("/static/theme.css")
        assert status == 200 and body == style, (
            f"the stylesheet is not served byte-for-byte after restart ({status})"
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
