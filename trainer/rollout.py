"""Token-ID-exact multi-turn Docker rollout worker for OpsSmith-EG training.

Guarantees PLAN.md §5 token-ID fidelity:
  - Builds initial prompt token IDs via `tokenizer.apply_chat_template(..., enable_thinking=...)`.
  - Calls vLLM `/v1/completions` with `prompt=token_ids`, `logprobs=1`, and
    `return_tokens_as_token_ids=True` so assistant token IDs and processed_logprobs
    come straight from vLLM with zero text-roundtrip drift.
  - Appends tool observations using exact chat-template delta tokens.
  - Tracks causal evidence and premature-guess turns via `evidence_env.EvidenceTracker`.
  - Grades every episode via cold-snapshot clean-room Docker verification.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import time
from typing import Any
import urllib.error
import urllib.request
import uuid

from evidence_env import EvidenceTracker, TurnRecord, load_evidence_graph
from scripts.gate0_eval import (
    SYSTEM_PROMPT_BASE,
    _DONE_RE,
    _run_cmd,
    build_task_image,
    extract_bash_command,
    run_clean_room_verify,
    strip_thinking,
)

from .config import TrainConfig
from .trajectory import RolloutTrajectory, TokenTurn

_TOKEN_ID_STR_RE = re.compile(r"^token_id:(\d+)$")


def _parse_vllm_token_ids(tokens_list: list[Any], tokenizer: Any) -> list[int]:
    """Parse vLLM `logprobs.tokens` when `return_tokens_as_token_ids=True`."""
    ids: list[int] = []
    for tok in tokens_list:
        if isinstance(tok, int):
            ids.append(tok)
            continue
        m = _TOKEN_ID_STR_RE.match(str(tok))
        if m:
            ids.append(int(m.group(1)))
        else:
            enc = tokenizer.encode(str(tok), add_special_tokens=False)
            ids.extend(enc if enc else [tokenizer.unk_token_id or 0])
    return ids


def call_vllm_token_completion(
    vllm_url: str,
    model: str,
    prompt_token_ids: list[int],
    max_tokens: int,
    temperature: float,
    top_p: float,
    stop_token_ids: list[int] | None = None,
    api_key: str = "EMPTY",
) -> tuple[str, list[int], list[float], Any]:
    """Call vLLM /v1/completions with exact token IDs and return (text, token_ids, logprobs, raw)."""
    url = vllm_url.rstrip("/") + "/completions"
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt_token_ids,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "logprobs": 1,
        "return_tokens_as_token_ids": True,
    }
    if temperature > 0.0:
        payload["top_p"] = top_p
    if stop_token_ids:
        payload["stop_token_ids"] = stop_token_ids

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"vLLM /completions HTTP {e.code}: {body[:500]}") from e

    choice = data["choices"][0]
    text = choice.get("text") or ""
    lp_obj = choice.get("logprobs") or {}
    raw_tokens = lp_obj.get("tokens") or []
    raw_lps = [float(x) if x is not None else 0.0 for x in (lp_obj.get("token_logprobs") or [])]
    return text, raw_tokens, raw_lps, choice


def _encode_initial_prompt(
    tokenizer: Any,
    system_text: str,
    user_text: str,
    enable_thinking: bool,
) -> list[int]:
    messages = [
        {"role": "system", "content": system_text},
        {"role": "user", "content": user_text},
    ]
    try:
        out = tokenizer.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=True,
            enable_thinking=enable_thinking,
        )
    except TypeError:
        out = tokenizer.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=True,
        )
    if hasattr(out, "input_ids"):
        out = out.input_ids
    elif isinstance(out, dict) and "input_ids" in out:
        out = out["input_ids"]
    if hasattr(out, "tolist"):
        out = out.tolist()
    if isinstance(out, list) and out and isinstance(out[0], list):
        out = out[0]
    return [int(x) for x in out]


def _encode_observation_turn(
    tokenizer: Any,
    obs_text: str,
    enable_thinking: bool,
    needs_im_end: bool = True,
) -> list[int]:
    """Encode the user observation + next assistant generation prompt tokens for Qwen3 chat template."""
    # Qwen3 ChatML format: [<|im_end|>]\n<|im_start|>user\n{obs}<|im_end|>\n<|im_start|>assistant\n
    # Avoid duplicating <|im_end|> when the previous assistant turn already ended with <|im_end|>.
    lead = "<|im_end|>\n" if needs_im_end else "\n"
    prefix = f"{lead}<|im_start|>user\n{obs_text}<|im_end|>\n<|im_start|>assistant\n"
    if not enable_thinking:
        prefix += "<think>\n\n</think>\n\n"
    return list(tokenizer.encode(prefix, add_special_tokens=False))


def run_single_rollout(
    task_dir: Path,
    image_tag: str,
    group_id: str,
    rollout_idx: int,
    cfg: TrainConfig,
    tokenizer: Any,
    inject_psp_hint: bool = False,
) -> RolloutTrajectory:
    """Execute one multi-turn episode in a clean Docker container and grade via cold snapshot."""
    t0 = time.time()
    graph = load_evidence_graph(task_dir / "evidence_graph.yaml")
    tracker = EvidenceTracker(graph)
    instruction = (task_dir / "instruction.md").read_text(encoding="utf-8").strip()

    system_text = SYSTEM_PROMPT_BASE
    if inject_psp_hint:
        system_text = f"{SYSTEM_PROMPT_BASE}\n\n{tracker.build_oracle_l3_context()}"

    prompt_token_ids = _encode_initial_prompt(
        tokenizer=tokenizer,
        system_text=system_text,
        user_text=instruction,
        enable_thinking=cfg.enable_thinking,
    )
    seq_token_ids = list(prompt_token_ids)

    eos_ids = []
    if getattr(tokenizer, "eos_token_id", None) is not None:
        eos_ids.append(int(tokenizer.eos_token_id))
    im_end = tokenizer.convert_tokens_to_ids("<|im_end|>")
    if isinstance(im_end, int) and im_end >= 0 and im_end not in eos_ids:
        eos_ids.append(im_end)

    container_name = f"rl-ep-{task_dir.name[:24]}-{uuid.uuid4().hex[:8]}"
    turns: list[TokenTurn] = []

    try:
        start_res = _run_cmd(
            ["docker", "run", "-d", "--name", container_name, image_tag, "sleep", "infinity"],
            timeout=60,
        )
        if start_res.returncode != 0:
            raise RuntimeError(f"docker run failed: {start_res.stderr}")
        try:
            _run_cmd(["docker", "exec", container_name, "/opt/canonical_init/start.sh", "start"], timeout=60)
        except Exception:
            pass

        for turn_idx in range(cfg.max_turns):
            # Respect sequence budget before generating
            remaining_budget = cfg.max_seq_len - len(seq_token_ids) - 64
            if remaining_budget < 128:
                break
            max_toks = min(cfg.max_new_tokens_per_turn, remaining_budget)

            # Determine causal teacher context BEFORE turn_idx is generated
            unlocked_before = sorted(tracker.unlocked_faults_for_turn(turn_idx))
            if cfg.mode == "egpd":
                t_ctx = tracker.build_teacher_context(
                    turn_idx=turn_idx,
                    revealed_level=cfg.revealed_level,
                    unrevealed_level=cfg.unrevealed_level,
                )
            elif cfg.mode == "opsd":
                t_ctx = tracker.build_oracle_l3_context()
            else:
                t_ctx = ""

            text, raw_toks, raw_lps, _ = call_vllm_token_completion(
                vllm_url=cfg.vllm_url,
                model=cfg.model_name,
                prompt_token_ids=seq_token_ids,
                max_tokens=max_toks,
                temperature=cfg.temperature,
                top_p=cfg.top_p,
                stop_token_ids=eos_ids or None,
            )
            asst_ids = _parse_vllm_token_ids(raw_toks, tokenizer)
            if len(asst_ids) != len(raw_lps):
                min_len = min(len(asst_ids), len(raw_lps))
                asst_ids = asst_ids[:min_len]
                raw_lps = raw_lps[:min_len]

            needs_im_end = not (
                isinstance(im_end, int)
                and im_end >= 0
                and bool(asst_ids)
                and asst_ids[-1] == im_end
            )
            cmd = extract_bash_command(text)
            if cmd is None:
                turns.append(
                    TokenTurn(
                        turn_idx=turn_idx,
                        assistant_token_ids=asst_ids,
                        rollout_logprobs=raw_lps,
                        obs_token_ids=[],
                        command="",
                        unlocked_faults=unlocked_before,
                        teacher_context=t_ctx,
                        is_guess_turn=False,
                    )
                )
                seq_token_ids.extend(asst_ids)
                if _DONE_RE.search(strip_thinking(text)):
                    break
                obs_text = (
                    "No <bash>...</bash> command found. Either run ONE bash command in "
                    "<bash>...</bash> tags or output <done/> if finished."
                )
                obs_ids = _encode_observation_turn(
                    tokenizer, obs_text, cfg.enable_thinking, needs_im_end=needs_im_end
                )
                turns[-1].obs_token_ids = obs_ids
                seq_token_ids.extend(obs_ids)
                continue

            exec_res = _run_cmd(
                ["docker", "exec", container_name, "bash", "-lc", cmd],
                timeout=35,
            )
            stdout = (exec_res.stdout or "")[:3000]
            stderr = (exec_res.stderr or "")[:1500]

            prev_guessed = set(tracker.guessed_faults)
            tracker.record_turn(
                TurnRecord(turn_idx=turn_idx, command=cmd, stdout=stdout, stderr=stderr)
            )
            is_guess_turn = len(tracker.guessed_faults - prev_guessed) > 0

            obs_text = f"[exit_code={exec_res.returncode}]\nSTDOUT:\n{stdout}"
            if stderr:
                obs_text += f"\nSTDERR:\n{stderr}"
            obs_ids = _encode_observation_turn(
                tokenizer, obs_text, cfg.enable_thinking, needs_im_end=needs_im_end
            )

            turns.append(
                TokenTurn(
                    turn_idx=turn_idx,
                    assistant_token_ids=asst_ids,
                    rollout_logprobs=raw_lps,
                    obs_token_ids=obs_ids,
                    command=cmd,
                    stdout=stdout,
                    stderr=stderr,
                    unlocked_faults=unlocked_before,
                    teacher_context=t_ctx,
                    is_guess_turn=is_guess_turn,
                )
            )
            seq_token_ids.extend(asst_ids)
            seq_token_ids.extend(obs_ids)

        verify = run_clean_room_verify(task_dir, container_name)
    finally:
        _run_cmd(["docker", "rm", "-f", container_name], timeout=30)

    reward = float(verify.get("score", 1.0 if verify.get("passed") else 0.0))
    pm = tracker.compute_metrics(final_reward=reward)
    return RolloutTrajectory(
        task_id=task_dir.name,
        stack=graph.stack,
        group_id=group_id,
        rollout_idx=rollout_idx,
        prompt_token_ids=prompt_token_ids,
        system_text=system_text,
        user_text=instruction,
        turns=turns,
        reward=reward,
        passed=bool(verify.get("passed")),
        used_psp_hint=inject_psp_hint,
        metrics={
            "guess_rate": pm.guess_rate,
            "trajectory_has_guess": pm.trajectory_has_guess,
            "evidence_coverage": pm.evidence_coverage,
            "mean_turns_to_evidence": pm.mean_turns_to_evidence,
            "unjustified_success": pm.unjustified_success,
            "guessed_fault_ids": list(pm.guessed_fault_ids),
        },
        elapsed_sec=round(time.time() - t0, 2),
    )


def collect_step_rollouts(
    task_dirs: list[Path],
    step: int,
    cfg: TrainConfig,
    tokenizer: Any,
    psp_pass_rates: dict[str, float] | None = None,
) -> list[RolloutTrajectory]:
    """Build task images once and collect G rollouts per task in parallel."""
    image_tags: dict[str, str] = {}
    for td in task_dirs:
        tag = f"opssmith-rl/{td.name}:base"
        build_task_image(td, tag)
        image_tags[td.name] = tag

    jobs: list[tuple[Path, str, str, int, bool]] = []
    for td in task_dirs:
        gid = f"s{step}_{td.name}"
        use_psp = False
        if cfg.mode == "psp":
            rate = (psp_pass_rates or {}).get(td.name, 0.0)
            use_psp = rate < cfg.psp_gamma
        for r_idx in range(cfg.group_size):
            jobs.append((td, image_tags[td.name], gid, r_idx, use_psp))

    trajs: list[RolloutTrajectory] = []
    with ThreadPoolExecutor(max_workers=max(1, cfg.rollout_workers)) as pool:
        futs = [
            pool.submit(run_single_rollout, td, tag, gid, r_idx, cfg, tokenizer, use_psp)
            for td, tag, gid, r_idx, use_psp in jobs
        ]
        for fut in as_completed(futs):
            trajs.append(fut.result())

    trajs.sort(key=lambda t: (t.task_id, t.rollout_idx))
    return trajs
