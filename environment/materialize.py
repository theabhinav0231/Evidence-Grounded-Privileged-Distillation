#!/usr/bin/env python3
"""Materialize OpsSmith-EG tasks from Hugging Face into runnable Docker bundles.

Usage:
    # Unpack a single task
    python materialize.py --split ood_test --task-id caddy_001_body_limit_tiny --out-dir ./opssmith_tasks

    # Unpack an entire split (train, id_test, ood_test, or all)
    python materialize.py --split ood_test --out-dir ./opssmith_tasks
    python materialize.py --split all --out-dir ./opssmith_tasks

    # Unpack a single task and run a full Docker smoke test (build -> verify fails -> oracle solve -> verify passes)
    python materialize.py --split ood_test --task-id caddy_001_body_limit_tiny --out-dir ./opssmith_tasks --smoke-test
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping


REPO_ID = "abhinav0231/opssmith-eg"


def _write_lf(path: Path, text: str, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(normalized)
    if executable and os.name != "nt":
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def materialize_row(row: Mapping[str, Any], out_dir: Path) -> Path:
    """Reconstruct a complete, clean-room OpsSmith-EG task directory from a dataset row."""
    task_dir = out_dir / row["task_id"]
    _write_lf(task_dir / "instruction.md", row["instruction"])
    _write_lf(task_dir / "task.toml", row["task_toml"])
    _write_lf(task_dir / "evidence_graph.yaml", row["evidence_graph_yaml"])
    _write_lf(task_dir / "environment" / "Dockerfile", row["dockerfile"])
    _write_lf(task_dir / "environment" / "canonical_init" / "start.sh", row["start_sh"], executable=True)
    _write_lf(task_dir / "environment" / "inject_faults.sh", row["inject_faults_sh"], executable=True)
    _write_lf(task_dir / "verifier" / "verify.py", row["verify_py"], executable=True)
    _write_lf(task_dir / "solution" / "solve.sh", row["solve_sh"], executable=True)
    _write_lf(task_dir / "solution" / "faults.json", row["faults_json"])
    _write_lf(task_dir / "cheater_tests" / "naive_cheats.sh", row["naive_cheats_sh"], executable=True)

    env_files = json.loads(row["environment_files_json"])
    for rel_path, content in env_files.items():
        target = task_dir / "environment" / "app" / rel_path
        _write_lf(target, content, executable=rel_path.endswith(".sh"))

    return task_dir


def run_docker_smoke_test(task_dir: Path, task_id: str) -> None:
    """Build the task image, confirm verify.py fails initially, apply oracle solve.sh, and confirm verify.py passes."""
    image_tag = f"opssmith-smoke-{task_id.lower()}"
    container_name = f"opssmith-smoke-ctr-{task_id.lower()}"

    def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
        print(f"$ {' '.join(cmd)}", flush=True)
        return subprocess.run(cmd, check=check)

    try:
        _run(["docker", "build", "-t", image_tag, str(task_dir / "environment")])
        _run(["docker", "rm", "-f", container_name], check=False)
        _run(["docker", "run", "-d", "--name", container_name, image_tag])

        # Copy verifier in at runtime (clean-room: verifier is never baked into the image)
        _run(["docker", "cp", str(task_dir / "verifier" / "verify.py"), f"{container_name}:/tmp/verify.py"])
        r_broken = _run(["docker", "exec", "-u", "root", container_name, "python3", "/tmp/verify.py"], check=False)
        if r_broken.returncode == 0:
            raise RuntimeError("Expected verify.py to FAIL on the initial broken container, but it passed!")
        print(f"[OK] Initial broken state correctly failed verification (exit {r_broken.returncode}).")

        # Apply oracle solution and re-verify
        _run(["docker", "cp", str(task_dir / "solution" / "solve.sh"), f"{container_name}:/tmp/solve.sh"])
        _run(["docker", "exec", "-u", "root", container_name, "bash", "/tmp/solve.sh"])
        _run(["docker", "exec", "-u", "root", container_name, "python3", "/tmp/verify.py"])
        print(f"[OK] Oracle solve.sh passed verification for {task_id}!")
    finally:
        _run(["docker", "rm", "-f", container_name], check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Materialize OpsSmith-EG tasks from Hugging Face.")
    parser.add_argument("--repo-id", default=REPO_ID, help=f"Hugging Face dataset repo ID (default: {REPO_ID})")
    parser.add_argument(
        "--split",
        default="ood_test",
        choices=["train", "id_test", "ood_test", "all"],
        help="Split to materialize (default: ood_test)",
    )
    parser.add_argument("--task-id", default=None, help="Optional single task_id to materialize")
    parser.add_argument("--out-dir", default="./opssmith_tasks", help="Output directory for task bundles")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Run a Docker smoke test (requires --task-id and local Docker daemon)",
    )
    args = parser.parse_args()

    if args.smoke_test and not args.task_id:
        parser.error("--smoke-test requires --task-id")

    from datasets import load_dataset

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    splits_to_load = ["train", "id_test", "ood_test"] if args.split == "all" else [args.split]
    materialized: list[Path] = []

    for split_name in splits_to_load:
        ds = load_dataset(args.repo_id, split=split_name)
        for row in ds:
            if args.task_id and row["task_id"] != args.task_id:
                continue
            tdir = materialize_row(row, out_dir)
            materialized.append(tdir)

    if not materialized:
        print(f"No matching tasks found (split={args.split}, task_id={args.task_id}).", file=sys.stderr)
        sys.exit(1)

    print(f"Materialized {len(materialized)} task(s) into {out_dir.resolve()}")
    if args.smoke_test:
        run_docker_smoke_test(materialized[0], args.task_id)


if __name__ == "__main__":
    main()
