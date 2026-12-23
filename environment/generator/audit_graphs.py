#!/usr/bin/env python3
"""Graph-level audit: schema, DAG, fault counts and L1 leak checks.

Uses the training-side helpers (`evidence_env.load_evidence_graph` and
`evidence_env.check_l1_leaks`) so the generated bundles are validated with the
same code the trainer uses.

Usage:
    python -u generator/audit_graphs.py tasks_300 --json-out tasks_300/GRAPH_AUDIT.json
"""

from __future__ import annotations

import os as _os
import sys as _sys

if __package__ in (None, ""):
    _sys.path[0] = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from evidence_env import check_l1_leaks, load_evidence_graph


def audit_task(task_dir: Path) -> dict:
    errors: list[str] = []
    graph = load_evidence_graph(task_dir / "evidence_graph.yaml")
    errors.extend(check_l1_leaks(graph))
    if len(graph.faults) > 3:
        errors.append(f"too many faults: {len(graph.faults)}")
    seen: set[str] = set()
    for fault in graph.faults:
        for dep in fault.depends_on:
            if dep not in seen:
                errors.append(f"{fault.id} depends on unknown/later fault {dep}")
        seen.add(fault.id)
        if not fault.evidence:
            errors.append(f"{fault.id} has no evidence")
    for fid in (fault.id for fault in graph.faults):
        if fid not in graph.privilege_ladder:
            errors.append(f"{fid} has no privilege ladder entry")
    return {
        "task_id": graph.task_id,
        "stack": graph.stack,
        "faults": [fault.id for fault in graph.faults],
        "depends_on": {fault.id: list(fault.depends_on) for fault in graph.faults},
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="audit_graphs.py")
    parser.add_argument("root", type=Path)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    task_dirs = sorted(path for path in args.root.iterdir() if (path / "evidence_graph.yaml").is_file())
    reports = []
    for task_dir in task_dirs:
        try:
            reports.append(audit_task(task_dir))
        except Exception as exc:  # noqa: BLE001 - report every failure
            reports.append({"task_id": task_dir.name, "stack": "", "faults": [], "depends_on": {},
                            "errors": [f"{type(exc).__name__}: {exc}"]})
    failed = [report for report in reports if report["errors"]]
    summary = {
        "total": len(reports),
        "passed": len(reports) - len(failed),
        "failed": len(failed),
        "by_stack": dict(Counter(report["stack"] for report in reports)),
        "fault_depth": dict(Counter(len(report["faults"]) for report in reports)),
        "failures": failed,
    }
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(summary, handle, indent=2, sort_keys=True)
            handle.write("\n")
    print(f"graph audit: {summary['passed']}/{summary['total']} passed")
    for failure in failed[:20]:
        print(f"  - {failure['task_id']}: {failure['errors'][:3]}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
