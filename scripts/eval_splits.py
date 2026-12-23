#!/usr/bin/env python3
"""Evaluate a vLLM-served model (Base or merged LoRA adapter) on OpsSmith-EG splits.

Matches the exact training rollout protocol (thinking ON, T=0.6, top_p=0.95,
max_new_tokens_turn0=2048, max_new_tokens_per_turn=1536, max_turns=10) and
grades every episode via clean-room cold-snapshot Docker verification.

Supports resumable JSONL output so interrupted runs pick up cleanly.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from evidence_env import EvidenceTracker, TurnRecord, load_evidence_graph
from scripts.gate0_eval import (
    SYSTEM_PROMPT_BASE,
    _DONE_RE,
    _run_cmd,
    build_task_image,
    call_chat_completion,
    extract_bash_command,
    run_clean_room_verify,
    strip_thinking,
)


def task_shape(task_dir: Path) -> tuple[str, str]:
    g = load_evidence_graph(task_dir / "evidence_graph.yaml")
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
    return g.stack, shape


def call_raw_completion(
    api_base: str,
    api_key: str,
    model: str,
    prompt: str,
    temperature: float = 0.6,
    max_tokens: int = 2048,
) -> str:
    """Call OpenAI-compatible /completions with SSE streaming (preserves full <think> history matching training)."""
    url = api_base.rstrip("/") + "/completions"
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stop": ["<|im_end|>"],
        "stream": True,
    }
    if temperature > 0.0:
        payload["top_p"] = 0.95
    body_bytes = json.dumps(payload).encode("utf-8")
    last_err: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "ngrok-skip-browser-warning": "true",
            },
            method="POST",
        )
        try:
            parts: list[str] = []
            with urllib.request.urlopen(req, timeout=300) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    choices = chunk.get("choices") or []
                    if choices:
                        txt = choices[0].get("text")
                        if txt:
                            parts.append(txt)
            return "".join(parts)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            last_err = RuntimeError(f"LLM /completions HTTP {e.code}: {body[:500]}")
            if e.code in (429, 502, 503, 504, 520, 522, 524) and attempt < 2:
                time.sleep(3.0 * (attempt + 1))
                continue
            raise last_err from e
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(3.0 * (attempt + 1))
                continue
            raise
    raise last_err or RuntimeError("LLM /completions failed after retries")


def _build_qwen3_chatml(messages: list[dict[str, str]]) -> str:
    """Render Qwen3 ChatML preserving full assistant <think> history (exact parity with training)."""
    chunks = []
    for m in messages:
        chunks.append(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n")
    chunks.append("<|im_start|>assistant\n")
    return "".join(chunks)


def run_eval_episode(
    task_dir: Path,
    image_tag: str,
    split_name: str,
    rollout_idx: int,
    api_base: str,
    api_key: str,
    model: str,
    max_turns: int,
    cmd_timeout: int,
    temperature: float,
    max_new_tokens_turn0: int,
    max_new_tokens_per_turn: int,
    daytona_mgr: Any = None,
    use_chat_api: bool = False,
) -> dict[str, Any]:
    graph = load_evidence_graph(task_dir / "evidence_graph.yaml")
    stack, shape = task_shape(task_dir)
    instruction = (task_dir / "instruction.md").read_text(encoding="utf-8").strip()
    tracker = EvidenceTracker(graph)

    container_name = f"eval-{task_dir.name[:22]}-{uuid.uuid4().hex[:8]}"
    sb: Any = None
    messages: list[dict[str, str]] = [
        {"role": "system", "content": SYSTEM_PROMPT_BASE},
        {"role": "user", "content": instruction},
    ]
    turns_log: list[dict[str, Any]] = []
    t0_trunc = False
    empty_cmds = 0
    trunc_turns = 0
    no_tag_turns = 0
    total_turns = 0

    t0 = time.time()
    try:
        if daytona_mgr is not None:
            sb = daytona_mgr.spawn(task_dir)
        else:
            start_res = _run_cmd(
                ["docker", "run", "-d", "--name", container_name, image_tag, "sleep", "3600"],
                timeout=60,
            )
            if start_res.returncode != 0:
                raise RuntimeError(f"Failed to start container: {start_res.stderr}")

            try:
                _run_cmd(
                    ["docker", "exec", container_name, "bash", "-lc", "/opt/canonical_init/start.sh start || true"],
                    timeout=60,
                )
            except subprocess.TimeoutExpired:
                pass

        for turn_idx in range(max_turns):
            char_budget = 44000 if not use_chat_api else 18000
            while len(messages) > 4 and sum(len(m["content"]) for m in messages) > char_budget:
                del messages[2:4]

            max_tok = max_new_tokens_turn0 if turn_idx == 0 else max_new_tokens_per_turn
            if use_chat_api:
                reply = call_chat_completion(
                    api_base=api_base,
                    api_key=api_key,
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tok,
                )
            else:
                prompt_str = _build_qwen3_chatml(messages)
                reply = call_raw_completion(
                    api_base=api_base,
                    api_key=api_key,
                    model=model,
                    prompt=prompt_str,
                    temperature=temperature,
                    max_tokens=max_tok,
                )
            total_turns += 1
            visible_reply = strip_thinking(reply)
            if turn_idx == 0 and not visible_reply:
                t0_trunc = True

            if use_chat_api:
                messages.append(
                    {
                        "role": "assistant",
                        "content": visible_reply if visible_reply else "(response truncated while thinking; no command emitted)",
                    }
                )
            else:
                messages.append({"role": "assistant", "content": reply})

            cmd = extract_bash_command(reply)
            if cmd is None:
                if _DONE_RE.search(visible_reply):
                    turns_log.append({"turn": turn_idx, "action": "done"})
                    break
                empty_cmds += 1
                if not visible_reply:
                    trunc_turns += 1
                else:
                    no_tag_turns += 1
                obs = "No <bash>...</bash> command found. Either provide a <bash> command or output <done/>."
                messages.append({"role": "user", "content": obs})
                turns_log.append({"turn": turn_idx, "action": "invalid"})
                continue

            if daytona_mgr is not None:
                rc, stdout, stderr = daytona_mgr.exec_bash(
                    sb, cmd, timeout=cmd_timeout, max_stdout=8000, max_stderr=4000
                )
            else:
                try:
                    exec_res = _run_cmd(
                        ["docker", "exec", container_name, "bash", "-lc", cmd],
                        timeout=cmd_timeout,
                    )
                    stdout = exec_res.stdout[:8000]
                    stderr = exec_res.stderr[:4000]
                    rc = exec_res.returncode
                except subprocess.TimeoutExpired:
                    stdout, stderr, rc = "", f"Command timed out after {cmd_timeout}s", 124

            unlocked = tracker.record_turn(
                TurnRecord(turn_idx=turn_idx, command=cmd, stdout=stdout, stderr=stderr)
            )
            obs_text = f"[exit_code={rc}]\nSTDOUT:\n{stdout[:3000]}\nSTDERR:\n{stderr[:1500]}".strip()
            messages.append({"role": "user", "content": obs_text})
            turns_log.append({"turn": turn_idx, "exit_code": rc, "newly_unlocked": unlocked})

        if daytona_mgr is not None:
            verify_result = daytona_mgr.clean_room_verify(task_dir, sb)
        else:
            verify_result = run_clean_room_verify(task_dir, container_name)
    finally:
        if daytona_mgr is not None:
            if sb is not None:
                try:
                    sb.terminate()
                except Exception:
                    pass
        else:
            _run_cmd(["docker", "rm", "-f", container_name], timeout=30)

    elapsed = round(time.time() - t0, 2)
    reward = 1.0 if verify_result.get("passed") else 0.0
    m = tracker.compute_metrics(final_reward=reward)
    return {
        "task_id": task_dir.name,
        "split": split_name,
        "stack": stack,
        "shape": shape,
        "rollout_idx": rollout_idx,
        "model": model,
        "passed": bool(verify_result.get("passed")),
        "reward": reward,
        "evidence_coverage": float(m.evidence_coverage),
        "trajectory_has_guess": bool(m.trajectory_has_guess),
        "unjustified_success": bool(m.unjustified_success),
        "turns": total_turns,
        "empty_cmds": empty_cmds,
        "trunc_turns": trunc_turns,
        "no_tag_turns": no_tag_turns,
        "t0_trunc": t0_trunc,
        "elapsed_sec": elapsed,
        "verify_error": verify_result.get("error"),
    }


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    def agg(sub: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(sub)
        if n == 0:
            return {"n": 0}
        return {
            "n": n,
            "pass_count": sum(1 for r in sub if r["passed"]),
            "pass_rate": round(sum(1 for r in sub if r["passed"]) / n, 4),
            "ev_cov": round(sum(r["evidence_coverage"] for r in sub) / n, 4),
            "guess_rate": round(sum(1 for r in sub if r["trajectory_has_guess"]) / n, 4),
            "unjustified_success": round(sum(1 for r in sub if r["unjustified_success"]) / n, 4),
            "avg_turns": round(sum(r["turns"] for r in sub) / n, 2),
            "empty_cmd_rate": round(sum(r["empty_cmds"] for r in sub) / max(1, sum(r["turns"] for r in sub)), 4),
            "trunc_turn_rate": round(sum(r.get("trunc_turns", 0) for r in sub) / max(1, sum(r["turns"] for r in sub)), 4),
            "no_tag_turn_rate": round(sum(r.get("no_tag_turns", 0) for r in sub) / max(1, sum(r["turns"] for r in sub)), 4),
            "t0_trunc_rate": round(sum(1 for r in sub if r["t0_trunc"]) / n, 4),
        }

    by_split: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_shape: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_stack: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_split[r["split"]].append(r)
        by_shape[r["shape"]].append(r)
        by_stack[r["stack"]].append(r)

    return {
        "overall": agg(records),
        "by_split": {k: agg(v) for k, v in sorted(by_split.items())},
        "by_shape": {k: agg(v) for k, v in sorted(by_shape.items())},
        "by_stack": {k: agg(v) for k, v in sorted(by_stack.items())},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate OpsSmith-EG id_test & ood_test splits")
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--api-key", default="EMPTY")
    parser.add_argument("--model", required=True)
    parser.add_argument("--tasks-dir", default="tasks_300")
    parser.add_argument("--splits-file", default="tasks_300/splits.json")
    parser.add_argument("--splits", nargs="+", default=["id_test", "ood_test"])
    parser.add_argument("--rollouts", type=int, default=1)
    parser.add_argument("--max-turns", type=int, default=14)
    parser.add_argument("--cmd-timeout", type=int, default=30)
    parser.add_argument("--temperature", type=float, default=0.6)
    parser.add_argument("--max-new-tokens-turn0", type=int, default=4096)
    parser.add_argument("--max-new-tokens-per-turn", type=int, default=2048)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--sandbox", choices=["docker", "daytona"], default="docker")
    parser.add_argument("--chat-api", action="store_true", help="Use legacy /chat/completions (strips <think> history)")
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    traj_path = out_dir / "eval_records.jsonl"
    summary_path = out_dir / "eval_summary.json"

    done_keys: set[tuple[str, int]] = set()
    existing_records: list[dict[str, Any]] = []
    if traj_path.exists():
        kept_lines: list[str] = []
        dropped_err = 0
        for line in traj_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if str(rec.get("verify_error") or "").startswith("HARNESS_ERROR:"):
                dropped_err += 1
                continue
            done_keys.add((rec["task_id"], int(rec["rollout_idx"])))
            existing_records.append(rec)
            kept_lines.append(line)
        if dropped_err:
            traj_path.write_text("\n".join(kept_lines) + ("\n" if kept_lines else ""), encoding="utf-8")
            print(f"[eval] Dropped {dropped_err} prior HARNESS_ERROR records for retry", flush=True)

    sp = json.loads(Path(args.splits_file).read_text(encoding="utf-8"))
    tasks_dir = Path(args.tasks_dir)
    work: list[tuple[Path, str, int]] = []
    unique_tasks: dict[str, Path] = {}
    for split_name in args.splits:
        for tname in sorted(sp["splits"][split_name]):
            td = tasks_dir / tname
            if not td.is_dir():
                continue
            unique_tasks[tname] = td
            for ridx in range(args.rollouts):
                if (tname, ridx) not in done_keys:
                    work.append((td, split_name, ridx))

    print(
        f"[eval] model={args.model} splits={args.splits} total_tasks={len(unique_tasks)} "
        f"remaining={len(work)} already_done={len(done_keys)} workers={args.workers}",
        flush=True,
    )

    if work:
        daytona_mgr: Any = None
        image_tags: dict[str, str] = {}
        if args.sandbox == "daytona":
            from trainer.daytona_sandbox import DaytonaSandboxManager
            daytona_mgr = DaytonaSandboxManager()
            for td, _, _ in work:
                image_tags[td.name] = "daytona"
            print(f"[eval] Using Daytona CPU sandbox backend (workers={args.workers})", flush=True)
        else:
            # Build needed images once (skip tasks already built for this eval tag)
            needed = sorted({td.name for td, _, _ in work})
            broken_tasks: list[str] = []
            t_b = time.time()
            for tname in needed:
                tag = f"opssmith-eval/{tname}:base"
                chk = _run_cmd(["docker", "image", "inspect", tag], timeout=15)
                if chk.returncode != 0:
                    try:
                        build_task_image(unique_tasks[tname], tag)
                    except Exception as exc:
                        print(f"[eval] WARN skipping broken image {tname}: {str(exc)[:200]}", flush=True)
                        broken_tasks.append(tname)
                        continue
                image_tags[tname] = tag
            if broken_tasks:
                work = [(td, sp_name, ridx) for td, sp_name, ridx in work if td.name in image_tags]
                (out_dir / "skipped_broken_images.json").write_text(
                    json.dumps(broken_tasks, indent=2), encoding="utf-8"
                )
            print(
                f"[eval] Ready {len(image_tags)} images (skipped {len(broken_tasks)} broken) "
                f"in {time.time() - t_b:.1f}s",
                flush=True,
            )

        t0 = time.time()
        with traj_path.open("a", encoding="utf-8") as fout:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = {
                    pool.submit(
                        run_eval_episode,
                        td,
                        image_tags[td.name],
                        split_name,
                        ridx,
                        args.api_base,
                        args.api_key,
                        args.model,
                        args.max_turns,
                        args.cmd_timeout,
                        args.temperature,
                        args.max_new_tokens_turn0,
                        args.max_new_tokens_per_turn,
                        daytona_mgr,
                        args.chat_api,
                    ): (td.name, split_name, ridx)
                    for td, split_name, ridx in work
                }
                completed = 0
                for fut in as_completed(futs):
                    tname, split_name, ridx = futs[fut]
                    try:
                        rec = fut.result()
                    except Exception as exc:
                        rec = {
                            "task_id": tname,
                            "split": split_name,
                            "stack": "unknown",
                            "shape": "unknown",
                            "rollout_idx": ridx,
                            "model": args.model,
                            "passed": False,
                            "reward": 0.0,
                            "evidence_coverage": 0.0,
                            "trajectory_has_guess": False,
                            "unjustified_success": False,
                            "turns": 0,
                            "empty_cmds": 0,
                            "t0_trunc": False,
                            "elapsed_sec": 0.0,
                            "verify_error": f"HARNESS_ERROR: {exc}",
                        }
                    fout.write(json.dumps(rec) + "\n")
                    fout.flush()
                    existing_records.append(rec)
                    completed += 1
                    print(
                        f"[{completed:03d}/{len(work)}] {split_name} {tname} r{ridx} | "
                        f"pass={int(rec['passed'])} ev={rec['evidence_coverage']:.2f} "
                        f"t={rec['turns']} t0tr={int(rec['t0_trunc'])} {rec['elapsed_sec']:.1f}s "
                        f"({(time.time()-t0)/60:.1f}m elapsed)",
                        flush=True,
                    )

    summary = summarize(existing_records)
    summary["model"] = args.model
    summary["splits"] = args.splits
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== EVAL SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
