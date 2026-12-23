#!/usr/bin/env python3
"""Clean-room behavioral verifier for nginx_08_rate_limit_too_strict_plus_burst.

Runs from an external read-only /verifier directory inside a fresh container and
uses the standard library only. It restarts the stack from disk, then proves
three independent properties: ordinary back-to-back reads are not throttled and
still carry the payload, every unknown route reports a real 404 (not just the
one the ticket names), and an abusive burst is still shed with 503 - so simply
deleting the limiter or pinning a single route does not pass.
"""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

BASE = "http://127.0.0.1:8080"
START = "/opt/canonical_init/start.sh"
SEEDED = ("widget-a", "widget-b")
BURST = 5
ABUSE_REQUESTS = 240
ABUSE_WORKERS = 12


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


def main():
    checks = {
        "restart_ok": False,
        "health_via_proxy": False,
        "burst_not_throttled": False,
        "burst_payload_intact": False,
        "unknown_routes_404": False,
        "abuse_still_shed": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = fetch("/health")
        assert status == 200 and "ok" in body, f"GET /health -> {status} {body[:120]}"
        checks["health_via_proxy"] = True

        statuses = []
        bodies = []
        for _ in range(BURST):
            status, body = fetch("/api/items")
            statuses.append(status)
            bodies.append(body)
        assert all(status == 200 for status in statuses), (
            f"back-to-back GET /api/items returned {statuses}; ordinary traffic must not be "
            "throttled"
        )
        checks["burst_not_throttled"] = True

        for body in bodies:
            payload = _decode(body)
            names = {item.get("name") for item in payload.get("items", [])}
            assert all(seed in names for seed in SEEDED), (
                f"a throttled-looking response with status 200 did not contain the items: {body[:200]}"
            )
        checks["burst_payload_intact"] = True

        # Every unknown route must report a real error, not only the named one.
        unknown_paths = ["/api/does-not-exist", f"/api/missing-{uuid.uuid4().hex[:10]}"]
        for path in unknown_paths:
            status, body = fetch(path)
            assert status == 404, (
                f"unknown API route {path} answered {status} {body[:200]}; failures must stay "
                "visible for every route, not just one"
            )
        checks["unknown_routes_404"] = True

        # Abuse must still be shed: the fix has to keep a limiter in place. The
        # burst is parallel so any realistic rate is exceeded by an abusive client.
        def abusive_call(_index):
            status, _ = fetch("/api/items", timeout=5.0)
            return status

        seen = set()
        with ThreadPoolExecutor(max_workers=ABUSE_WORKERS) as pool:
            for status in pool.map(abusive_call, range(ABUSE_REQUESTS)):
                seen.add(status)
                if status == 503:
                    break
        assert 503 in seen, (
            f"an abusive burst of {ABUSE_REQUESTS} rapid requests was never refused (statuses "
            f"{sorted(seen)}); the gateway must keep shedding load instead of removing the limiter"
        )
        checks["abuse_still_shed"] = True

        # Let the rate bucket refill before the write.
        time.sleep(2.0)

        name = "probe-" + uuid.uuid4().hex[:10]
        request = urllib.request.Request(
            BASE + "/api/items",
            data=json.dumps({"name": name, "qty": 5}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            created = _decode(response.read().decode("utf-8", "replace"))
        assert created.get("name") == name, f"POST /api/items -> {created}"

        # Second reboot proves the write reached the on-disk store.
        restart()
        status, body = fetch("/api/items")
        payload = _decode(body)
        names = {item.get("name") for item in payload.get("items", [])}
        assert status == 200 and name in names, f"item '{name}' is gone after restart ({status})"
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
