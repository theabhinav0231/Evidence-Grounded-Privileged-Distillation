#!/usr/bin/env python3
"""OpsSmith-EG compositional generator CLI.

    python -u generator/generate_tasks.py --all --seed 42 --out-dir tasks_300 \
        --splits-out tasks_300/splits.json
"""

from __future__ import annotations

import os as _os
import sys as _sys

if __package__ in (None, ""):
    _sys.path[0] = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from generator import registry  # noqa: E402
from generator.emitter import EmitError, emit_task  # noqa: E402
from generator.types import SHAPES  # noqa: E402

MANIFEST_VERSION = "1.0"


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="generate_tasks.py")
    parser.add_argument("--all", action="store_true", help="generate every stack")
    parser.add_argument("--stacks", default="", help="comma separated stack ids")
    parser.add_argument("--count", type=int, default=0, help="cap tasks per stack (0 = full plan)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out-dir", type=Path, default=Path("tasks_300"))
    parser.add_argument("--splits-out", type=Path, default=None)
    parser.add_argument("--manifest-out", type=Path, default=None)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if args.stacks:
        stack_ids = [item.strip() for item in args.stacks.split(",") if item.strip()]
    else:
        stack_ids = registry.ordered_stack_ids()
    unknown = [s for s in stack_ids if s not in registry.STACK_MODULES]
    if unknown:
        print(f"error: unknown stacks {unknown}", file=sys.stderr)
        return 2

    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    tasks = []
    for stack_id in stack_ids:
        planned = registry.plan_stack(stack_id, args.seed)
        if args.count:
            planned = planned[: args.count]
        tasks.extend(planned)

    manifest = []
    failures = []
    for task in tasks:
        try:
            emit_task(task, out_dir)
        except EmitError as exc:
            failures.append(str(exc))
            continue
        manifest.append(
            {
                "task_id": task.task_id,
                "stack": task.stack,
                "split": task.split,
                "shape": task.shape,
                "difficulty": task.difficulty,
                "fault_count": len(task.faults),
                "requires_root": task.requires_root,
                "skin": task.skin.key,
                "faults": [f.slug for f in task.faults],
                "depends_on": {fid: list(deps) for fid, deps in task.depends.items()},
                "evidence_items": sum(len(f.evidence) for f in task.faults),
                "verify_checks": sorted({c for f in task.faults for c in f.verify} | {"health", "persistence", "negative_probe"}),
            }
        )

    if args.splits_out:
        splits = defaultdict(list)
        for entry in manifest:
            splits[entry["split"]].append(entry["task_id"])
        by_stack = defaultdict(Counter)
        for entry in manifest:
            by_stack[entry["stack"]][entry["split"]] += 1
        payload = {
            "version": "1.0",
            "seed": args.seed,
            "counts": {split: len(splits.get(split, [])) for split in ("train", "id_test", "ood_test")},
            "splits": {split: sorted(splits.get(split, [])) for split in ("train", "id_test", "ood_test")},
            "by_stack": {stack: dict(counter) for stack, counter in sorted(by_stack.items())},
            "shapes": dict(Counter(entry["shape"] for entry in manifest)),
        }
        _write_json(args.splits_out, payload)

    if args.manifest_out:
        _write_json(
            args.manifest_out,
            {
                "version": MANIFEST_VERSION,
                "seed": args.seed,
                "total": len(manifest),
                "counts": {
                    "by_split": dict(Counter(entry["split"] for entry in manifest)),
                    "by_stack": dict(Counter(entry["stack"] for entry in manifest)),
                    "by_shape": dict(Counter(entry["shape"] for entry in manifest)),
                    "by_difficulty": dict(Counter(entry["difficulty"] for entry in manifest)),
                },
                "tasks": manifest,
            },
        )

    if not args.quiet:
        by_stack = Counter(entry["stack"] for entry in manifest)
        by_split = Counter(entry["split"] for entry in manifest)
        by_shape = Counter(entry["shape"] for entry in manifest)
        print(f"generated {len(manifest)} tasks into {out_dir}")
        print("  by stack:", dict(sorted(by_stack.items())))
        print("  by split:", dict(sorted(by_split.items())))
        print("  by shape:", dict(sorted(by_shape.items())))
    if failures:
        print(f"FAILED {len(failures)} task(s):", file=sys.stderr)
        for failure in failures:
            print("  -", failure, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
