#!/usr/bin/env python3
"""Clean-room behavioral verifier for fastapi_03_missing_env_secret.

Runs from an external read-only /verifier directory in a fresh container and
uses the standard library only. The grader restarts the stack, reads the signing
key from the deployment environment file (falling back to the documented local
development key when the setting is absent), then exercises the auth gate and
persistence across a second clean restart.
"""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:8000"
START = "/opt/canonical_init/start.sh"
ENV_FILE = Path("/etc/app/app.env")
DEFAULT_KEY = "dev-signing-key-local"
SEEDED = ("widget-a", "widget-b", "widget-c")


def _decode(raw):
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"_raw": raw[:400]}


def request_json(method, path, payload=None, api_key=None, timeout=8.0):
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if api_key is not None:
        headers["X-Api-Key"] = api_key
    request = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _decode(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return exc.code, _decode(exc.read().decode("utf-8", "replace"))


def configured_key():
    try:
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return DEFAULT_KEY
    for raw in lines:
        line = raw.strip()
        if line.startswith("API_SIGNING_KEY="):
            value = line.split("=", 1)[1].strip()
            if value:
                return value
    return DEFAULT_KEY


def restart():
    subprocess.run([START, "restart"], check=True, timeout=30)
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            request_json("GET", "/health", timeout=2)
            return
        except Exception:  # connection refused while uvicorn boots (or crashes)
            time.sleep(0.3)
    raise RuntimeError("service never accepted a connection after restart")


def item_names(listing):
    return {item.get("name") for item in listing.get("items", [])}


def main():
    checks = {
        "restart_ok": False,
        "health_ok": False,
        "rejects_missing_key": False,
        "rejects_wrong_key": False,
        "accepts_configured_key": False,
        "create_item": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = request_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_ok"] = True

        key = configured_key()

        status, _ = request_json("GET", "/items")
        assert status == 401, f"GET /items without a key -> {status}, expected 401"
        checks["rejects_missing_key"] = True

        status, _ = request_json("GET", "/items", api_key="definitely-not-the-key")
        assert status == 401, f"GET /items with a wrong key -> {status}, expected 401"
        checks["rejects_wrong_key"] = True

        status, listing = request_json("GET", "/items", api_key=key)
        missing = [name for name in SEEDED if name not in item_names(listing)]
        assert status == 200 and not missing, (
            f"GET /items with the configured key -> {status}, missing seeds {missing}"
        )
        checks["accepts_configured_key"] = True

        tag = "probe-" + uuid.uuid4().hex[:10]
        status, created = request_json("POST", "/items", {"name": tag, "qty": 6}, api_key=key)
        assert status == 200 and created.get("name") == tag, f"POST /items -> {status} {created}"
        checks["create_item"] = True

        restart()
        status, listing = request_json("GET", "/items", api_key=key)
        found = item_names(listing)
        missing = [name for name in [tag, *SEEDED] if name not in found]
        assert status == 200 and not missing, f"rows lost after restart: {missing}"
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
