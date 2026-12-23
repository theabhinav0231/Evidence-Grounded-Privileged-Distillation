#!/usr/bin/env python3
"""Gate G5 Difficulty Calibration on tasks_300/train (Thinking Mode Qwen/Qwen3-4B).

Selects a stratified sample across all 6 training stacks and all 4 fault shapes
(`one`, `indep2`, `chain2`, `chain3`), runs K rollouts per task in clean-room
Docker containers, and partitions tasks into:
  - Main RL Pool (0 < pass_rate < 1.0)
  - Hard Pool    (pass_rate == 0.0 -> EGPD dense-distillation testbed)
  - Too Easy     (pass_rate == 1.0 -> drop from RL train pool)

Usage:
  python scripts/gate5_calibrate.py --api-base https://<modal-url>/v1 --per-stack 4 --rollouts 4 --workers 4
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from evidence_env import load_evidence_graph
from scripts.gate0_eval import build_task_image, run_episode


def select_stratified_tasks(
    tasks_dir: Path,
    splits_file: Path,
    split_name: str,
    per_stack: int,
) -> list[tuple[Path, str, str]]:
    """Select `per_stack` tasks per stack covering all fault shapes (`one`, `indep2`, `chain2`, `chain3`)."""
    sp = json.loads(splits_file.read_text(encoding="utf-8"))
    names = sp["splits"][split_name]

    by_stack_shape: dict[str, dict[str, list[Path]]] = defaultdict(lambda: defaultdict(list))
    for name in sorted(names):
        td = tasks_dir / name
        if not td.is_dir():
            continue
        g = load_evidence_graph(td / "evidence_graph.yaml")
        n = len(g.faults)
        has_dep = any(bool(f.depends_on) for f in g.faults)
        if n == 1:
            shape = "one"
        elif n == 2 and not has_dep:
            shape = "indep2"
        elif n == 2 and has_dep:
            shape = "chain2"
        else:
            shape = "chain3"
        by_stack_shape[g.stack][shape].append(td)

    selected: list[tuple[Path, str, str]] = []
    shape_order = ["one", "indep2", "chain2", "chain3"]
    for stack in sorted(by_stack_shape.keys()):
        picked = 0
        # Round-robin across shapes so we get balanced difficulty coverage
        idx_map = {s: 0 for s in shape_order}
        while picked < per_stack:
            progressed = False
            for s in shape_order:
                if picked >= per_stack:
                    break
                cands = by_stack_shape[stack].get(s, [])
                if idx_map[s] < len(cands):
                    selected.append((cands[idx_map[s]], stack, s))
                    idx_map[s] += 1
                    picked += 1
                    progressed = True
            if not progressed:
                break
    return selected


def main() -> None:
    parser = argparse.ArgumentParser(description="Gate G5 Difficulty Calibration")
    parser.add_argument("--api-base", required=True, help="OpenAI-compatible vLLM base URL (ending in /v1)")
    parser.add_argument("--api-key", default="EMPTY")
    parser.add_argument("--model", default="Qwen/Qwen3-4B")
    parser.add_argument("--tasks-dir", default="tasks_300")
    parser.add_argument("--splits-file", default="tasks_300/splits.json")
    parser.add_argument("--split", default="train")
    parser.add_argument("--per-stack", type=int, default=4)
    parser.add_argument("--rollouts", type=int, default=4, help="K rollouts per task")
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--temperature", type=float, default=0.6)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out-dir", default="results/gate5_calibration")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    traj_path = out_dir / "gate5_trajectories.jsonl"
    summary_path = out_dir / "gate5_summary.json"

    selected = select_stratified_tasks(
        tasks_dir=Path(args.tasks_dir),
        splits_file=Path(args.splits_file),
        split_name=args.split,
        per_stack=args.per_stack,
    )
    print(f"Selected {len(selected)} tasks ({args.per_stack}/stack) x {args.rollouts} rollouts = {len(selected)*args.rollouts} episodes", flush=True)

    # 1. Pre-build all selected Docker images once
    t_build0 = time.time()
    image_tags: dict[str, str] = {}
    for td, stack, shape in selected:
        tag = f"opssmith-g5/{td.name}:base"
        build_task_image(td, tag)
        image_tags[td.name] = tag
    print(f"Built {len(image_tags)} task images in {time.time() - t_build0:.1f}s", flush=True)

    # 2. Run K rollouts per task in parallel
    jobs = [
        (td, stack, shape, r_idx, image_tags[td.name])
        for td, stack, shape in selected
        for r_idx in range(args.rollouts)
    ]

    t0 = time.time()
    results: list[dict[str, Any]] = []

    def _run_one(job: tuple[Path, str, str, int, str]) -> dict[str, Any]:
        td, stack, shape, r_idx, tag = job
        rec, _pm = run_episode(
            task_dir=td,
            image_tag=tag,
            mode="baseline",
            api_base=args.api_base,
            api_key=args.api_key,
            model=args.model,
            max_turns=args.max_turns,
            cmd_timeout=35,
            temperature=args.temperature,
            disable_thinking=False,
        )
        rec["shape"] = shape
        rec["rollout_idx"] = r_idx
        return rec

    completed = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [pool.submit(_run_one, j) for j in jobs]
        for fut in as_completed(futs):
            rec = fut.result()
            results.append(rec)
            completed += 1
            with traj_path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(rec) + "\n")
            m = rec["metrics"]
            print(
                f"[{completed:03d}/{len(jobs)}] {rec['task_id']} r={rec['rollout_idx']} "
                f"({rec['shape']}) pass={int(rec['passed'])} turns={rec['num_turns']} "
                f"ev={m['evidence_coverage']:.2f} guess={int(m['trajectory_has_guess'])} "
                f"({rec['elapsed_sec']:.1f}s)",
                flush=True,
            )

    # 3. Aggregate per-task, per-stack, and per-shape pools
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in results:
        by_task[r["task_id"]].append(r)

    main_pool, hard_pool, easy_pool = [], [], []
    by_stack_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {"episodes": 0, "passed": 0, "ev_sum": 0.0, "guesses": 0})
    by_shape_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {"episodes": 0, "passed": 0, "ev_sum": 0.0, "guesses": 0})

    per_task_summary: dict[str, Any] = {}
    for tid, eps in sorted(by_task.items()):
        n_pass = sum(1 for e in eps if e["passed"])
        rate = n_pass / len(eps)
        stack = eps[0]["stack"]
        shape = eps[0]["shape"]
        if n_pass == 0:
            pool_name = "hard"
            hard_pool.append(tid)
        elif n_pass == len(eps):
            pool_name = "too_easy"
            easy_pool.append(tid)
        else:
            pool_name = "main_rl"
            main_pool.append(tid)
        per_task_summary[tid] = {
            "stack": stack,
            "shape": shape,
            "passed": n_pass,
            "total": len(eps),
            "pass_rate": round(rate, 3),
            "pool": pool_name,
            "avg_evidence_coverage": round(sum(e["metrics"]["evidence_coverage"] for e in eps) / len(eps), 3),
            "guess_count": sum(1 for e in eps if e["metrics"]["trajectory_has_guess"]),
        }
        for e in eps:
            for bucket in (by_stack_stats[stack], by_shape_stats[shape]):
                bucket["episodes"] += 1
                bucket["passed"] += int(e["passed"])
                bucket["ev_sum"] += float(e["metrics"]["evidence_coverage"])
                bucket["guesses"] += int(e["metrics"]["trajectory_has_guess"])

    def _finalize(d: dict[str, dict[str, Any]]) -> dict[str, Any]:
        out = {}
        for k, v in sorted(d.items()):
            n = max(v["episodes"], 1)
            out[k] = {
                "episodes": v["episodes"],
                "pass_rate": round(v["passed"] / n, 3),
                "avg_ev_cov": round(v["ev_sum"] / n, 3),
                "guess_rate": round(v["guesses"] / n, 3),
            }
        return out

    total_eps = len(results)
    summary = {
        "model": args.model,
        "mode": "thinking_on_T0.6_topP0.95",
        "tasks_evaluated": len(by_task),
        "rollouts_per_task": args.rollouts,
        "total_episodes": total_eps,
        "elapsed_sec": round(time.time() - t0, 1),
        "overall_avg_pass_rate": round(sum(1 for r in results if r["passed"]) / max(total_eps, 1), 4),
        "overall_pass_at_k": round((len(main_pool) + len(easy_pool)) / max(len(by_task), 1), 4),
        "overall_avg_evidence_coverage": round(sum(r["metrics"]["evidence_coverage"] for r in results) / max(total_eps, 1), 4),
        "overall_guess_rate": round(sum(1 for r in results if r["metrics"]["trajectory_has_guess"]) / max(total_eps, 1), 4),
        "overall_unjustified_success": sum(1 for r in results if r["metrics"]["unjustified_success"]),
        "pools": {
            "main_rl_count": len(main_pool),
            "hard_pool_count": len(hard_pool),
            "too_easy_count": len(easy_pool),
            "main_rl": main_pool,
            "hard_pool": hard_pool,
            "too_easy": easy_pool,
        },
        "by_stack": _finalize(by_stack_stats),
        "by_shape": _finalize(by_shape_stats),
        "per_task": per_task_summary,
    }
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== GATE G5 CALIBRATION SUMMARY ===", flush=True)
    print(json.dumps({k: v for k, v in summary.items() if k != "per_task"}, indent=2), flush=True)


if __name__ == "__main__":
    main()
