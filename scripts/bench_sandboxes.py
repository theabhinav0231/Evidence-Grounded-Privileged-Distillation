#!/usr/bin/env python3
"""Week-0 Sandbox Concurrency & Clean-Room Latency Benchmark (Local Docker, Daytona, Modal).

Measures:
  - Container/sandbox boot latency (p50, p95, total wall time)
  - Multi-turn bash exec latency
  - Clean-room cold-snapshot / reboot overhead

Usage:
  python scripts/bench_sandboxes.py --backend docker --concurrency 6
  python scripts/bench_sandboxes.py --backend modal  --concurrency 24
  python scripts/bench_sandboxes.py --backend daytona --concurrency 6
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import statistics
import subprocess
import time
from typing import Any
import uuid


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 3)


def _bench_docker_one(image: str) -> dict[str, float]:
    name = f"bench-{uuid.uuid4().hex[:8]}"
    snap = f"bench-snap-{uuid.uuid4().hex[:8]}"
    try:
        t0 = time.perf_counter()
        subprocess.run(["docker", "run", "-d", "--name", name, image, "sleep", "120"], check=True, capture_output=True)
        boot_s = time.perf_counter() - t0

        t1 = time.perf_counter()
        for i in range(5):
            subprocess.run(["docker", "exec", name, "sh", "-c", f"echo turn-{i} > /tmp/t{i}"], check=True, capture_output=True)
        exec5_s = time.perf_counter() - t1

        t2 = time.perf_counter()
        subprocess.run(["docker", "commit", name, snap], check=True, capture_output=True)
        subprocess.run(["docker", "run", "--rm", snap, "cat", "/tmp/t4"], check=True, capture_output=True)
        cold_verify_s = time.perf_counter() - t2

        return {"boot_s": boot_s, "exec5_s": exec5_s, "cold_verify_s": cold_verify_s}
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        subprocess.run(["docker", "rmi", "-f", snap], capture_output=True)


def _bench_modal_one(image_name: str) -> dict[str, float]:
    import modal

    app = modal.App.lookup("opssmith-sandbox-bench", create_if_missing=True)
    img = modal.Image.from_registry(image_name)

    t0 = time.perf_counter()
    sb = modal.Sandbox.create("sleep", "120", app=app, image=img, timeout=180)
    boot_s = time.perf_counter() - t0
    try:
        t1 = time.perf_counter()
        for i in range(5):
            proc = sb.exec("sh", "-c", f"echo turn-{i} > /tmp/t{i}")
            proc.wait()
        exec5_s = time.perf_counter() - t1

        t2 = time.perf_counter()
        snap_img = sb.snapshot_filesystem(timeout=60)
        sb_verify = modal.Sandbox.create("cat", "/tmp/t4", app=app, image=snap_img, timeout=60)
        sb_verify.wait()
        cold_verify_s = time.perf_counter() - t2
        return {"boot_s": boot_s, "exec5_s": exec5_s, "cold_verify_s": cold_verify_s}
    finally:
        sb.terminate()


def _bench_daytona_one() -> dict[str, float]:
    from daytona import Daytona, DaytonaConfig

    api_key = os.environ.get("DAYTONA_API_KEY")
    if not api_key:
        raise RuntimeError("Set DAYTONA_API_KEY environment variable before benchmarking Daytona.")
    daytona = Daytona(DaytonaConfig(api_key=api_key))

    t0 = time.perf_counter()
    sandbox = daytona.create()
    boot_s = time.perf_counter() - t0
    try:
        t1 = time.perf_counter()
        for i in range(5):
            sandbox.process.exec(f"echo turn-{i} > /tmp/t{i}")
        exec5_s = time.perf_counter() - t1
        return {"boot_s": boot_s, "exec5_s": exec5_s, "cold_verify_s": 0.0}
    finally:
        daytona.delete(sandbox)


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark sandbox boot + exec + cold-snapshot latency.")
    parser.add_argument("--backend", choices=["docker", "modal", "daytona"], default="docker")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--image", type=str, default="python:3.11-slim")
    args = parser.parse_args()

    if args.backend == "daytona" and args.concurrency > 6:
        print("Warning: Daytona free tier caps concurrent sandboxes at 6; clamping to 6.")
        args.concurrency = 6

    def worker(_: int) -> dict[str, float]:
        if args.backend == "docker":
            return _bench_docker_one(args.image)
        if args.backend == "modal":
            return _bench_modal_one(args.image)
        return _bench_daytona_one()

    t_wall0 = time.perf_counter()
    rows: list[dict[str, float]] = []
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futs = [pool.submit(worker, i) for i in range(args.concurrency)]
        for fut in as_completed(futs):
            try:
                rows.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))

    wall_s = round(time.perf_counter() - t_wall0, 2)
    summary: dict[str, Any] = {
        "backend": args.backend,
        "concurrency": args.concurrency,
        "succeeded": len(rows),
        "failed": len(errors),
        "total_wall_s": wall_s,
    }
    for key in ("boot_s", "exec5_s", "cold_verify_s"):
        vals = [r[key] for r in rows]
        if vals:
            summary[key] = {
                "mean": round(statistics.mean(vals), 3),
                "p50": _pct(vals, 50),
                "p95": _pct(vals, 95),
            }
    if errors:
        summary["sample_errors"] = errors[:3]

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
