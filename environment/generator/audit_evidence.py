#!/usr/bin/env python3
"""Evidence-only-when-broken audit for OpsSmith-EG task bundles.

For every task this tool:
  1. builds the image and boots it broken,
  2. runs each root fault's probe and asserts *every* evidence regex matches,
  3. applies the declared dependency repairs, restarts, and asserts a masked
     fault's evidence becomes observable (staged/unmasked evidence),
  4. applies solution/solve.sh, restarts, runs verifier/verify.py (must exit 0),
  5. re-runs every probe and reads every file_read target, asserting that ZERO
     evidence regex still matches.

Usage:
    python -u generator/audit_evidence.py tasks_300/foo tasks_300/bar --workers 2
"""

from __future__ import annotations

import os as _os
import sys as _sys

if __package__ in (None, ""):
    _sys.path[0] = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover
    yaml = None


def docker(args: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    if shutil.which("docker") is None:
        raise RuntimeError("docker CLI not found on PATH")
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout,
    )


def tail(text: str, limit: int = 1500) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "..." + text[-limit:]


class TaskAudit:
    def __init__(self, task_dir: Path, keep: bool = False) -> None:
        self.task_dir = task_dir
        self.task_id = task_dir.name
        self.keep = keep
        self.meta = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))
        self.graph = yaml.safe_load((task_dir / "evidence_graph.yaml").read_text(encoding="utf-8"))
        self.manifest = json.loads((task_dir / "solution" / "faults.json").read_text(encoding="utf-8"))
        self.faults = self.manifest["faults"]
        self.env_prefix = " ".join(
            f"export {key}={shlex.quote(str(value))};" for key, value in self.manifest.get("env", {}).items()
        )
        self.user = self.meta["runtime"]["user"]
        self.slug = re.sub(r"[^a-z0-9_.-]", "-", self.task_id.lower())
        self.tag = f"opssmith-audit/{self.slug}:evidence"
        self.container: str | None = None
        self.image_built = False
        self.log_lines: list[str] = []

    # -- plumbing ---------------------------------------------------------
    def log(self, message: str) -> None:
        self.log_lines.append(message)

    def port(self) -> int | None:
        match = re.search(r"http://127\.0\.0\.1:(\d+)", (self.task_dir / "instruction.md").read_text(encoding="utf-8"))
        return int(match.group(1)) if match else None

    def build(self) -> None:
        result = docker(["build", "-t", self.tag, str(self.task_dir / "environment")], timeout=900)
        if result.returncode != 0:
            raise RuntimeError(f"docker build failed: {tail(result.stderr or result.stdout)}")
        self.image_built = True

    def start(self) -> str:
        name = f"opssmith-{self.slug}-ev-{uuid.uuid4().hex[:6]}"
        init_dir = (self.task_dir / "environment" / "canonical_init").resolve()
        result = docker([
            "run", "-d", "--name", name, "--network", "none",
            "-v", f"{init_dir}:/opt/canonical_init:ro", self.tag,
        ], timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"docker run failed: {tail(result.stderr)}")
        self.container = name
        return name

    def exec(self, command: str, timeout: int = 90, user: str | None = None) -> subprocess.CompletedProcess:
        assert self.container
        prefix = ["exec"] + (["-u", user] if user else []) + [self.container, "bash", "-lc", command]
        return docker(prefix, timeout=timeout)

    def wait_ready(self, timeout: float = 10.0) -> bool:
        port = self.port()
        if port is None:
            return False
        waited = 0.0
        while waited < timeout:
            result = self.exec(
                f"curl -s -o /dev/null -w '%{{http_code}}' --max-time 1 http://127.0.0.1:{port}/health",
                timeout=20,
            )
            code = (result.stdout or "").strip()
            if result.returncode == 0 and code and code != "000":
                return True
            time.sleep(0.3)
            waited += 0.3
        return False

    def restart(self) -> None:
        self.exec("/opt/canonical_init/start.sh restart", timeout=150)
        self.wait_ready(8.0)

    def copy_in(self, source: Path, dest: str) -> None:
        assert self.container
        result = docker(["cp", str(source), f"{self.container}:{dest}"], timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"docker cp failed: {tail(result.stderr)}")

    def read_file(self, path: str) -> str:
        result = self.exec(f"cat {path} 2>/dev/null | head -c 20000", timeout=30)
        return result.stdout or ""

    # -- evidence ---------------------------------------------------------
    def run_probe(self, fault: dict) -> tuple[str, dict[str, str]]:
        result = self.exec(f"{self.env_prefix} {fault['probe']}", timeout=120)
        output = (result.stdout or "") + (result.stderr or "")
        files = {}
        for item in fault["evidence"]:
            if item["kind"] == "file_read":
                files[item["path"]] = self.read_file(item["path"])
        return output, files

    def evidence_matches(self, fault: dict, output: str, files: dict[str, str]) -> list[dict]:
        matched = []
        for item in fault["evidence"]:
            if item["kind"] == "output_regex":
                ok = bool(re.search(item["pattern"], output, re.IGNORECASE | re.MULTILINE))
                matched.append({"kind": "output_regex", "pattern": item["pattern"], "matched": ok})
            else:
                content = files.get(item["path"], "")
                ok = bool(re.search(item["must_contain_regex"], content, re.IGNORECASE | re.MULTILINE))
                matched.append({"kind": "file_read", "path": item["path"], "matched": ok})
        return matched

    def apply_repairs(self, index: int, applied: set[int]) -> bool:
        changed = False
        for dep in self.faults[index]["depends_on"]:
            dep_index = int(dep.lstrip("f")) - 1
            if dep_index in applied:
                continue
            if self.apply_repairs(dep_index, applied):
                changed = True
            solve = self.faults[dep_index]["solve"]
            result = self.exec(f"{self.env_prefix} {solve}", timeout=120, user=self.user)
            if result.returncode != 0:
                raise RuntimeError(f"dependency repair {dep} failed: {tail(result.stdout + result.stderr)}")
            applied.add(dep_index)
            changed = True
        return changed

    # -- audit ------------------------------------------------------------
    def run(self) -> dict:
        report: dict = {"task_id": self.task_id, "stack": self.meta["task"]["stack"], "checks": [], "errors": []}
        try:
            self.build()
            self.start()
            self.wait_ready(10.0)
            applied: set[int] = set()
            for index, fault in enumerate(self.faults):
                if self.apply_repairs(index, applied):
                    self.restart()
                output, files = self.run_probe(fault)
                matched = self.evidence_matches(fault, output, files)
                ok = all(entry["matched"] for entry in matched)
                report["checks"].append({"fault": fault["id"], "phase": "broken", "evidence": matched, "ok": ok})
                if not ok:
                    report["errors"].append(
                        f"{fault['id']} broken-state evidence missing: "
                        + json.dumps([m for m in matched if not m["matched"]])
                        + f" probe={tail(output, 400)!r}"
                    )
            self.copy_in(self.task_dir / "solution", "/solution")
            solved = self.exec("bash /solution/solve.sh", timeout=180, user=self.user)
            if solved.returncode != 0:
                report["errors"].append(f"solve.sh failed: {tail(solved.stdout + solved.stderr)}")
            self.restart()
            self.copy_in(self.task_dir / "verifier", "/verifier")
            verify = self.exec("python3 /verifier/verify.py", timeout=int(self.meta["task"]["verify_timeout_sec"]) + 30, user=self.user)
            passed = verify.returncode == 0 and '"passed": true' in (verify.stdout or "")
            report["checks"].append({"phase": "fixed", "verify_exit": verify.returncode, "ok": passed,
                                     "output": tail(verify.stdout or verify.stderr, 400)})
            if not passed:
                report["errors"].append(f"verify.py did not pass after solve: exit {verify.returncode} {tail(verify.stdout or verify.stderr)}")
            for index, fault in enumerate(self.faults):
                output, files = self.run_probe(fault)
                matched = self.evidence_matches(fault, output, files)
                leaked = [entry for entry in matched if entry["matched"]]
                report["checks"].append({"fault": fault["id"], "phase": "fixed", "evidence": matched, "ok": not leaked})
                if leaked:
                    report["errors"].append(f"{fault['id']} evidence still matches after repair: {json.dumps(leaked)}")
        except Exception as exc:  # noqa: BLE001 - report, never crash
            report["errors"].append(f"{type(exc).__name__}: {exc}")
        finally:
            self.cleanup()
        report["ok"] = not report["errors"]
        return report

    def cleanup(self) -> None:
        if self.container:
            docker(["rm", "-f", self.container], timeout=60)
            self.container = None
        if self.image_built and not self.keep:
            docker(["rmi", "-f", self.tag], timeout=180)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="audit_evidence.py")
    parser.add_argument("tasks", nargs="+", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    if yaml is None or tomllib is None:
        print("error: PyYAML and Python 3.11+ (tomllib) are required", file=sys.stderr)
        return 2

    task_dirs = []
    for entry in args.tasks:
        if entry.is_dir():
            task_dirs.append(entry.resolve())
        else:
            print(f"error: {entry} is not a task directory", file=sys.stderr)
            return 2

    workers = max(1, min(2, args.workers))
    started = time.time()

    def run_one(task_dir: Path) -> dict:
        audit = TaskAudit(task_dir, keep=args.keep)
        result = audit.run()
        status = "PASS" if result["ok"] else "FAIL"
        print(f"[{status}] {task_dir.name}", flush=True)
        for error in result["errors"]:
            print(f"    - {error}", flush=True)
        return result

    with ThreadPoolExecutor(max_workers=workers) as pool:
        reports = list(pool.map(run_one, task_dirs))

    passed = sum(1 for report in reports if report["ok"])
    summary = {
        "total": len(reports),
        "passed": passed,
        "failed": len(reports) - passed,
        "workers": workers,
        "duration_sec": round(time.time() - started, 1),
        "reports": reports,
    }
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(summary, handle, indent=2, sort_keys=True)
            handle.write("\n")
    print(f"\nevidence audit: {passed}/{len(reports)} passed in {summary['duration_sec']}s")
    return 0 if passed == len(reports) else 1


if __name__ == "__main__":
    sys.exit(main())
