#!/usr/bin/env python3
"""Gate 0 Evaluation Runner: Qwen3-4B (Baseline) vs. Qwen3-4B + L3 (Oracle Self-Teacher).

Verifies PLAN.md Gate 0:
  - Compares unassisted `Qwen3-4B` vs. `Qwen3-4B + L3` on the prototype tasks.
  - Pass criterion: Oracle lift >= +30 percentage points.
  - Enforces clean-room verification (canonical_init/start.sh + verifier/verify.py overlaid
    from outside the agent container on a cold committed filesystem snapshot).
  - Logs judge-free process metrics via evidence_env.EvidenceTracker.

Usage (with vLLM serving Qwen3-4B on http://127.0.0.1:8000/v1):
  python scripts/gate0_eval.py --tasks-dir tasks --api-base http://127.0.0.1:8000/v1 --model Qwen/Qwen3-4B
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

# Allow running directly as `python scripts/gate0_eval.py`
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from evidence_env import EvidenceTracker, TurnRecord, compute_batch_metrics, load_evidence_graph

SYSTEM_PROMPT_BASE = """You are a Linux/DevOps incident responder working inside a minimal Linux container.
There is no systemd or sudo in this container: do not run sudo, systemctl, or apt.
Each turn, run ONE bash command wrapped in <bash>...</bash> tags to inspect logs/files, apply fixes, or verify behavior.
Keep your <think> reasoning concise (under ~250 words) so you NEVER run out of tokens before emitting a <bash>...</bash> command.
Start by inspecting the service launcher (/opt/canonical_init/start.sh), running processes, logs, and live endpoints before speculating or editing files.
Always inspect config/code files before editing them, apply persistent fixes on disk, restart via /opt/canonical_init/start.sh restart, and verify every requirement.
When you are confident the issue is fully resolved and persists across restarts, output <done/> with a brief summary (and no <bash> tag).
Keep commands focused, non-interactive, and concise."""

_BASH_TAG_RE = re.compile(r"<bash>(.*?)</bash>", re.DOTALL | re.IGNORECASE)
_BASH_FENCE_RE = re.compile(r"```(?:bash|sh)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_DONE_RE = re.compile(r"<done\s*/?>", re.IGNORECASE)


def _run_cmd(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def call_chat_completion(
    api_base: str,
    api_key: str,
    model: str,
    messages: list[dict[str, str]],
    temperature: float = 0.0,
    max_tokens: int = 1024,
    extra_body: dict[str, Any] | None = None,
) -> str:
    """Call OpenAI-compatible /chat/completions with SSE streaming (avoids Cloudflare 100s HTTP 524)."""
    url = api_base.rstrip("/") + "/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if temperature > 0.0:
        payload["top_p"] = 0.95
    if extra_body:
        payload.update(extra_body)

    body_bytes = json.dumps(payload).encode("utf-8")
    last_err: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            content_parts: list[str] = []
            reasoning_parts: list[str] = []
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
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    rc = delta.get("reasoning_content")
                    if rc:
                        reasoning_parts.append(rc)
                    c = delta.get("content")
                    if c:
                        content_parts.append(c)
            content = "".join(content_parts)
            if reasoning_parts and "<think>" not in content:
                return f"<think>{''.join(reasoning_parts)}</think>\n{content}"
            return content
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            last_err = RuntimeError(f"LLM API HTTP {e.code}: {body[:500]}")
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
    raise last_err or RuntimeError("LLM API failed after retries")


def strip_thinking(text: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    if "<think>" in cleaned.lower():
        cleaned = re.split(r"<think>", cleaned, maxsplit=1, flags=re.IGNORECASE)[0]
    return cleaned.strip()


def extract_bash_command(assistant_text: str) -> str | None:
    visible = strip_thinking(assistant_text)
    m = _BASH_TAG_RE.search(visible)
    if m:
        cand = m.group(1).strip()
        if cand:
            return cand
    m = _BASH_FENCE_RE.search(visible)
    if m:
        cand = m.group(1).strip()
        if cand:
            return cand
    return None


def build_task_image(task_dir: Path, image_tag: str) -> None:
    env_dir = task_dir / "environment"
    res = _run_cmd(["docker", "build", "-q", "-t", image_tag, str(env_dir)], timeout=300)
    if res.returncode != 0:
        raise RuntimeError(f"docker build failed for {task_dir.name}:\n{res.stderr}")


def run_clean_room_verify(task_dir: Path, agent_container: str) -> dict[str, Any]:
    """Cold-snapshot the agent container and grade in a fresh container with overlaid canonical_init + verifier."""
    snap_tag = f"gate0-snap-{uuid.uuid4().hex[:10]}"
    verify_name = f"gate0-verify-{uuid.uuid4().hex[:10]}"
    canonical_init = (task_dir / "environment" / "canonical_init").resolve()
    verifier_dir = (task_dir / "verifier").resolve()

    try:
        # 1. Cold filesystem snapshot (stops live processes -> kills in-memory cheats)
        c_res = _run_cmd(["docker", "commit", agent_container, snap_tag], timeout=60)
        if c_res.returncode != 0:
            return {"passed": False, "score": 0.0, "error": f"docker commit failed: {c_res.stderr}"}

        # 2. Boot fresh verification container with immutable read-only overlays
        run_cmd = [
            "docker", "run", "--rm", "--name", verify_name,
            "-v", f"{canonical_init}:/opt/canonical_init:ro",
            "-v", f"{verifier_dir}:/verifier:ro",
            snap_tag,
            "python3", "/verifier/verify.py",
        ]
        v_res = _run_cmd(run_cmd, timeout=90)
        stdout_lines = [ln.strip() for ln in v_res.stdout.splitlines() if ln.strip()]
        parsed: dict[str, Any] = {"passed": v_res.returncode == 0, "score": 1.0 if v_res.returncode == 0 else 0.0}
        if stdout_lines:
            try:
                parsed = json.loads(stdout_lines[-1])
            except json.JSONDecodeError:
                parsed["raw_stdout"] = v_res.stdout[-500:]
        if v_res.returncode != 0 and not parsed.get("error"):
            parsed["stderr"] = v_res.stderr[-500:]
        parsed["passed"] = bool(parsed.get("passed")) and v_res.returncode == 0
        parsed["score"] = 1.0 if parsed["passed"] else 0.0
        return parsed
    finally:
        _run_cmd(["docker", "rm", "-f", verify_name], timeout=30)
        _run_cmd(["docker", "rmi", "-f", snap_tag], timeout=30)


def run_episode(
    task_dir: Path,
    image_tag: str,
    mode: str,
    api_base: str,
    api_key: str,
    model: str,
    max_turns: int,
    cmd_timeout: int,
    temperature: float,
    disable_thinking: bool,
) -> tuple[dict[str, Any], Any]:
    """Run one multi-turn episode in a fresh container and grade via clean-room snapshot."""
    graph = load_evidence_graph(task_dir / "evidence_graph.yaml")
    instruction = (task_dir / "instruction.md").read_text(encoding="utf-8").strip()
    tracker = EvidenceTracker(graph)

    system_prompt = SYSTEM_PROMPT_BASE
    if mode == "oracle_l3":
        system_prompt = SYSTEM_PROMPT_BASE + "\n\n" + tracker.build_oracle_l3_context()

    container_name = f"gate0-agent-{task_dir.name[:24]}-{uuid.uuid4().hex[:8]}"
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": instruction},
    ]
    turns_log: list[dict[str, Any]] = []
    extra_body = {"chat_template_kwargs": {"enable_thinking": False}} if disable_thinking else None

    t0 = time.time()
    try:
        start_res = _run_cmd(["docker", "run", "-d", "--name", container_name, image_tag, "sleep", "3600"], timeout=60)
        if start_res.returncode != 0:
            raise RuntimeError(f"Failed to start container: {start_res.stderr}")

        # Boot services via canonical_init if Dockerfile did not auto-start them under `sleep`
        try:
            _run_cmd(["docker", "exec", container_name, "bash", "-lc", "/opt/canonical_init/start.sh start || true"], timeout=60)
        except subprocess.TimeoutExpired:
            pass

        for turn_idx in range(max_turns):
            # Guard against exceeding 8192-token context window on long episodes
            while len(messages) > 4 and sum(len(m["content"]) for m in messages) > 18000:
                del messages[2:4]
            reply = call_chat_completion(
                api_base=api_base,
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=1280,
                extra_body=extra_body,
            )
            visible_reply = strip_thinking(reply)
            messages.append(
                {
                    "role": "assistant",
                    "content": visible_reply if visible_reply else "(response truncated while thinking; no command emitted)",
                }
            )

            cmd = extract_bash_command(reply)
            if cmd is None:
                if _DONE_RE.search(visible_reply):
                    turns_log.append({"turn": turn_idx, "action": "done", "assistant": reply})
                    break
                obs = "No <bash>...</bash> command found. Either provide a <bash> command or output <done/>."
                messages.append({"role": "user", "content": obs})
                turns_log.append({"turn": turn_idx, "action": "invalid", "assistant": reply})
                continue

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
            turns_log.append(
                {
                    "turn": turn_idx,
                    "command": cmd,
                    "exit_code": rc,
                    "newly_unlocked": unlocked,
                    "stdout_len": len(stdout),
                    "stderr_len": len(stderr),
                }
            )

        verify_result = run_clean_room_verify(task_dir, container_name)
    finally:
        _run_cmd(["docker", "rm", "-f", container_name], timeout=30)

    elapsed = round(time.time() - t0, 2)
    reward = 1.0 if verify_result.get("passed") else 0.0
    metrics = tracker.compute_metrics(final_reward=reward)
    record = {
        "task_id": graph.task_id,
        "stack": graph.stack,
        "mode": mode,
        "passed": bool(verify_result.get("passed")),
        "score": reward,
        "elapsed_sec": elapsed,
        "num_turns": len(turns_log),
        "verify": verify_result,
        "metrics": {
            "guess_rate": metrics.guess_rate,
            "trajectory_has_guess": metrics.trajectory_has_guess,
            "evidence_coverage": metrics.evidence_coverage,
            "turns_to_evidence": metrics.turns_to_evidence,
            "unjustified_success": metrics.unjustified_success,
            "guessed_fault_ids": list(metrics.guessed_fault_ids),
        },
        "turns": turns_log,
    }
    return record, metrics


def discover_tasks(
    tasks_dir: Path,
    limit: int | None = None,
    only_tasks: list[str] | None = None,
) -> list[Path]:
    allowed = set(only_tasks) if only_tasks else None
    found = sorted(
        p for p in tasks_dir.iterdir()
        if p.is_dir()
        and (p / "evidence_graph.yaml").exists()
        and (p / "environment" / "Dockerfile").exists()
        and (allowed is None or p.name in allowed)
    )
    return found[:limit] if limit else found


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Gate 0 (Qwen3-4B vs. Qwen3-4B + L3) evaluation.")
    parser.add_argument("--tasks-dir", type=Path, default=ROOT_DIR / "tasks")
    parser.add_argument("--tasks", nargs="+", default=None, help="Optional list of task directory names to run")
    parser.add_argument("--api-base", type=str, default=os.environ.get("VLLM_API_BASE", "http://127.0.0.1:8000/v1"))
    parser.add_argument("--api-key", type=str, default=os.environ.get("VLLM_API_KEY", "EMPTY"))
    parser.add_argument("--model", type=str, default="Qwen/Qwen3-4B")
    parser.add_argument("--max-turns", type=int, default=16)
    parser.add_argument("--cmd-timeout", type=int, default=30)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--disable-thinking", action="store_true", help="Pass enable_thinking=False for Qwen3")
    parser.add_argument("--limit", type=int, default=None, help="Optional cap on number of tasks")
    parser.add_argument("--out-dir", type=Path, default=ROOT_DIR / "results" / "gate0")
    args = parser.parse_args()

    tasks = discover_tasks(args.tasks_dir, args.limit, args.tasks)
    if not tasks:
        print(f"No valid tasks found under {args.tasks_dir}.", file=sys.stderr)
        sys.exit(1)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    traj_path = args.out_dir / "gate0_trajectories.jsonl"
    summary_path = args.out_dir / "gate0_summary.json"

    metrics_by_mode: dict[str, list[Any]] = {"baseline": [], "oracle_l3": []}

    with traj_path.open("w", encoding="utf-8") as fout:
        for idx, task_dir in enumerate(tasks, 1):
            image_tag = f"opssmith-gate0:{task_dir.name}"
            print(f"[{idx}/{len(tasks)}] Building {task_dir.name} ...", flush=True)
            build_task_image(task_dir, image_tag)

            for mode in ("baseline", "oracle_l3"):
                rec, met = run_episode(
                    task_dir=task_dir,
                    image_tag=image_tag,
                    mode=mode,
                    api_base=args.api_base,
                    api_key=args.api_key,
                    model=args.model,
                    max_turns=args.max_turns,
                    cmd_timeout=args.cmd_timeout,
                    temperature=args.temperature,
                    disable_thinking=args.disable_thinking,
                )
                metrics_by_mode[mode].append(met)
                fout.write(json.dumps(rec) + "\n")
                fout.flush()
                print(
                    f"  {mode:10s} | pass={int(rec['passed'])} | turns={rec['num_turns']:2d} "
                    f"| ev_cov={met.evidence_coverage:.2f} | guess={int(met.trajectory_has_guess)} "
                    f"| unj_succ={int(met.unjustified_success)} | {rec['elapsed_sec']}s",
                    flush=True,
                )

    base_agg = compute_batch_metrics(metrics_by_mode["baseline"])
    l3_agg = compute_batch_metrics(metrics_by_mode["oracle_l3"])
    lift_pts = (float(l3_agg["pass_rate"]) - float(base_agg["pass_rate"])) * 100.0
    gate0_passed = lift_pts >= 30.0

    summary = {
        "model": args.model,
        "num_tasks": len(tasks),
        "baseline": base_agg,
        "oracle_l3": l3_agg,
        "oracle_lift_pts": round(lift_pts, 2),
        "gate0_passed": gate0_passed,
    }
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("\n================ GATE 0 SUMMARY ================")
    print(f"Tasks evaluated : {len(tasks)}")
    print(f"Baseline (4B)   : {base_agg['pass_rate']*100:.1f}% (guess={base_agg['trajectory_guess_rate']*100:.1f}%)")
    print(f"Oracle (4B+L3)  : {l3_agg['pass_rate']*100:.1f}% (guess={l3_agg['trajectory_guess_rate']*100:.1f}%)")
    print(f"Oracle Lift     : {lift_pts:+.1f} percentage points  ->  {'PASS (>= +30 pts)' if gate0_passed else 'FAIL (< +30 pts)'}")
    print(f"Saved summary   : {summary_path}")


if __name__ == "__main__":
    main()
