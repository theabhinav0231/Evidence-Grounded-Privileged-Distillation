#!/usr/bin/env python3
"""Clean-room behavioral verifier for fastapi_05_pagination_off_by_one.

Runs from an external read-only /verifier directory in a fresh container and
uses the standard library only. After a clean restart it asserts the exact page
windows of the seeded catalogue, rejects overlapping pages, creates an item and
then reboots again to prove the new row is persisted and lands on the last page.
"""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000"
START = "/opt/canonical_init/start.sh"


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
    subprocess.run([START, "restart"], check=True, timeout=30)
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            request_json("GET", "/health", timeout=2)
            return
        except Exception:  # connection refused while uvicorn boots
            time.sleep(0.3)
    raise RuntimeError("service never accepted a connection after restart")


def page_ids(page, limit):
    status, body = request_json("GET", f"/items?page={page}&limit={limit}")
    ids = [item.get("id") for item in body.get("items", [])]
    return status, ids


def main():
    checks = {
        "restart_ok": False,
        "health_ok": False,
        "first_page": False,
        "second_page": False,
        "last_page": False,
        "no_duplicates": False,
        "create_item": False,
        "persistence_after_reboot": False,
    }
    try:
        restart()
        checks["restart_ok"] = True

        status, body = request_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok", f"GET /health -> {status} {body}"
        checks["health_ok"] = True

        status, ids1 = page_ids(1, 5)
        assert status == 200 and ids1 == [1, 2, 3, 4, 5], f"page 1 -> {status} ids={ids1}"
        checks["first_page"] = True

        status, ids2 = page_ids(2, 5)
        assert status == 200 and ids2 == [6, 7, 8, 9, 10], f"page 2 -> {status} ids={ids2}"
        checks["second_page"] = True

        status, ids3 = page_ids(3, 5)
        assert status == 200 and ids3 == [11, 12], f"page 3 -> {status} ids={ids3}"
        checks["last_page"] = True

        seen = ids1 + ids2 + ids3
        assert len(seen) == len(set(seen)) == 12, f"pages overlap or lose rows: {seen}"
        checks["no_duplicates"] = True

        tag = "probe-" + uuid.uuid4().hex[:10]
        status, created = request_json("POST", "/items", {"name": tag, "qty": 13})
        assert status == 200 and created.get("name") == tag, f"POST /items -> {status} {created}"
        checks["create_item"] = True

        status, ids_last = page_ids(3, 5)
        assert status == 200 and ids_last == [11, 12, 13], (
            f"new item did not land on the last page: {ids_last}"
        )

        # Second reboot proves the row is persisted and the windows stay stable.
        restart()
        status, ids_first = page_ids(1, 5)
        assert status == 200 and ids_first == [1, 2, 3, 4, 5], f"page 1 after reboot -> {ids_first}"
        status, ids_last = page_ids(3, 5)
        assert status == 200 and ids_last == [11, 12, 13], f"page 3 after reboot -> {ids_last}"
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
