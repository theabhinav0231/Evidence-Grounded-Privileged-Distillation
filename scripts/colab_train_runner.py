#!/usr/bin/env python3
"""Production Single-GPU Colab A100-40GB RLVR / EGPD Trainer.

Architecture:
  - GPU (Colab A100-40GB):
      * Rollout phase: vLLM (bfloat16, prefix caching, LoRA hot-reload, ~900 tok/s)
      * Train phase:   vLLM sleeps (`level=2`), PyTorch Qwen3-4B + LoRA r=16 moves
                       to CUDA, runs per-trajectory grad-accum EGPD/GSPO/OPSD/PSP
                       (~22 GB peak VRAM), saves updated LoRA adapter, moves back
                       to CPU, and wakes vLLM with the new LoRA adapter.
  - Rollout Sandboxes: Modal CPU Sandboxes (`trainer/modal_sandbox.py`) with full
    cold-snapshot clean-room verification (16-32 concurrent sandboxes, zero Docker).
  - Telemetry: Live Weights & Biases (`wandb`) + JSONL metrics/trajectories.
  - Checkpoints: Automatic Hugging Face Hub push (`huggingface_hub`) every N steps.

Usage (on Colab A100):
  python scripts/colab_train_runner.py \
      --mode egpd --steps 100 --tasks-per-step 4 --group-size 4 \
      --hf-repo abhinav0231/opssmith-eg-qwen3-4b-egpd --save-every 10
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
import gc
import json
import math
import os
from pathlib import Path
import random
import shutil
import signal
import sys
import time
from typing import Any

import torch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from evidence_env import EvidenceTracker, TurnRecord, load_evidence_graph
from scripts.gate0_eval import SYSTEM_PROMPT_BASE, _DONE_RE, extract_bash_command, strip_thinking
from trainer.config import TrainConfig, update_lambda_graduation_state
from trainer.train import init_wandb, load_task_dirs, log_wandb_step, train_step_on_trajectories
from trainer.trajectory import RolloutTrajectory, TokenTurn, save_trajectories_jsonl


def _lr_for_step(step: int, cfg: TrainConfig) -> float:
    """Linear warmup + cosine decay LR schedule (resumes cleanly at any start_step)."""
    if cfg.warmup_steps > 0 and step < cfg.warmup_steps:
        return cfg.lr * float(step + 1) / float(cfg.warmup_steps)
    decay_steps = max(cfg.total_steps - cfg.warmup_steps, 1)
    progress = min(max(float(step - cfg.warmup_steps) / float(decay_steps), 0.0), 1.0)
    cosine = 0.5 * (1.0 + math.cos(math.pi * progress))
    return cfg.lr * (cfg.min_lr_ratio + (1.0 - cfg.min_lr_ratio) * cosine)


def _weighted_sample_without_replacement(
    rng: random.Random,
    pool: list[Path],
    weights: list[float],
    k: int,
) -> list[Path]:
    chosen: list[Path] = []
    items = list(pool)
    w = list(weights)
    for _ in range(min(k, len(items))):
        total_w = sum(w)
        if total_w <= 0.0:
            idx = rng.randrange(len(items))
        else:
            r = rng.random() * total_w
            acc = 0.0
            idx = len(items) - 1
            for j, wj in enumerate(w):
                acc += wj
                if acc >= r:
                    idx = j
                    break
        chosen.append(items.pop(idx))
        w.pop(idx)
    return chosen


def _task_sampling_weight(task_name: str, history: dict[str, list[float]]) -> float:
    """DAPO-style learning-zone prioritization without abandoning hard or mastered tasks."""
    hist = history.get(task_name, [])
    if not hist:
        return 1.0
    recent = hist[-16:]
    pr = sum(recent) / len(recent)
    if 0.0 < pr < 0.85:
        return 2.0  # Sweet spot: active binary GSPO groups
    if pr >= 0.85 and len(recent) >= 8:
        return 0.25  # Mastered: keep occasional retention only
    return 0.8  # Hard frontier (0% so far): keep exploring with EGPD + evidence fallback


def _select_stratified_batch(
    rng: random.Random,
    easy_pool: list[Path],
    hard_pool: list[Path],
    failed_tasks: set[str],
    history: dict[str, list[float]],
    k: int,
) -> list[Path]:
    """Mix 1-fault/solvable + multi-fault tasks in EVERY step (avoids staged-curriculum collapse)."""
    e_avail = [td for td in easy_pool if td.name not in failed_tasks]
    h_avail = [td for td in hard_pool if td.name not in failed_tasks]
    k_easy = min(k // 2, len(e_avail))
    k_hard = min(k - k_easy, len(h_avail))
    # Backfill if either pool is small
    rem = k - (k_easy + k_hard)
    if rem > 0 and len(e_avail) > k_easy:
        add_e = min(rem, len(e_avail) - k_easy)
        k_easy += add_e
        rem -= add_e
    if rem > 0 and len(h_avail) > k_hard:
        k_hard += min(rem, len(h_avail) - k_hard)

    e_chosen = _weighted_sample_without_replacement(
        rng, e_avail, [_task_sampling_weight(td.name, history) for td in e_avail], k_easy
    )
    h_chosen = _weighted_sample_without_replacement(
        rng, h_avail, [_task_sampling_weight(td.name, history) for td in h_avail], k_hard
    )
    batch = e_chosen + h_chosen
    rng.shuffle(batch)
    return batch


def _move_optimizer(optimizer: torch.optim.Optimizer, device: torch.device) -> None:
    for state in optimizer.state.values():
        for k, v in state.items():
            if isinstance(v, torch.Tensor):
                state[k] = v.to(device, non_blocking=True)


def _extract_token_ids(out: Any) -> list[int]:
    if hasattr(out, "input_ids"):
        out = out.input_ids
    elif isinstance(out, dict) and "input_ids" in out:
        out = out["input_ids"]
    if hasattr(out, "tolist"):
        out = out.tolist()
    if isinstance(out, list) and out and isinstance(out[0], list):
        out = out[0]
    return [int(x) for x in out]


def _encode_initial_prompt(tokenizer: Any, sys_txt: str, usr_txt: str, enable_thinking: bool) -> list[int]:
    msgs = [{"role": "system", "content": sys_txt}, {"role": "user", "content": usr_txt}]
    try:
        out = tokenizer.apply_chat_template(
            msgs, tokenize=True, add_generation_prompt=True, enable_thinking=enable_thinking
        )
    except TypeError:
        out = tokenizer.apply_chat_template(msgs, tokenize=True, add_generation_prompt=True)
    return _extract_token_ids(out)


def _encode_obs(
    tokenizer: Any,
    obs_text: str,
    enable_thinking: bool,
    needs_im_end: bool = True,
) -> list[int]:
    lead = "<|im_end|>\n" if needs_im_end else "\n"
    prefix = f"{lead}<|im_start|>user\n{obs_text}<|im_end|>\n<|im_start|>assistant\n"
    if not enable_thinking:
        prefix += "<think>\n\n</think>\n\n"
    return list(tokenizer.encode(prefix, add_special_tokens=False))


def _save_checkpoint_state(
    state_dir: Path,
    optimizer: torch.optim.Optimizer,
    trainer_state: dict[str, Any],
) -> None:
    """Persist CPU AdamW optimizer state and lambda/graduation scheduler state outside live_adapter."""
    state_dir.mkdir(parents=True, exist_ok=True)
    torch.save(optimizer.state_dict(), state_dir / "optimizer.pt")
    (state_dir / "trainer_state.json").write_text(
        json.dumps(trainer_state, indent=2) + "\n",
        encoding="utf-8",
    )


def _compute_step_binary_gspo_frac(trajs: list[RolloutTrajectory], cfg: TrainConfig) -> float:
    """Compute current-step mixed binary GSPO fraction before lambda graduation check."""
    if not trajs:
        return 0.0
    groups: dict[str, list[float]] = defaultdict(list)
    for tr in trajs:
        r = float(tr.reward)
        if (
            cfg.unjustified_success_reward_scale < 1.0
            and tr.passed
            and float(tr.metrics.get("unjustified_success", 0.0)) > 0.0
        ):
            r = float(cfg.unjustified_success_reward_scale)
        groups[tr.group_id].append(r)
    bin_active = 0
    for vals in groups.values():
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        if math.sqrt(var) >= 1e-6:
            bin_active += len(vals)
    return bin_active / len(trajs)


def _push_to_hf(
    hf_repo: str,
    adapter_dir: Path,
    metrics_path: Path,
    step: int,
    mode: str,
    state_dir: Path | None = None,
) -> None:
    if not hf_repo:
        return
    try:
        from huggingface_hub import CommitOperationAdd, HfApi

        api = HfApi()
        api.create_repo(repo_id=hf_repo, repo_type="model", exist_ok=True)
        ops: list[Any] = []
        for p in sorted(adapter_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(adapter_dir).as_posix()
                ops.append(CommitOperationAdd(path_in_repo=f"checkpoints/step_{step:04d}/{rel}", path_or_fileobj=str(p)))
                ops.append(CommitOperationAdd(path_in_repo=rel, path_or_fileobj=str(p)))
        if state_dir is not None and state_dir.is_dir():
            for fname in ("optimizer.pt", "trainer_state.json"):
                fpath = state_dir / fname
                if fpath.exists():
                    ops.append(CommitOperationAdd(path_in_repo=f"checkpoints/step_{step:04d}/{fname}", path_or_fileobj=str(fpath)))
                    ops.append(CommitOperationAdd(path_in_repo=fname, path_or_fileobj=str(fpath)))
        if metrics_path.exists():
            ops.append(CommitOperationAdd(path_in_repo="metrics.jsonl", path_or_fileobj=str(metrics_path)))
        if ops:
            api.create_commit(
                repo_id=hf_repo,
                repo_type="model",
                operations=ops,
                commit_message=f"[{mode}] Upload checkpoint + state at step {step}",
            )
        print(f"[hf] Pushed step {step} checkpoint (atomic commit, {len(ops)} ops) to https://huggingface.co/{hf_repo}", flush=True)
    except Exception as exc:
        print(f"[hf] Warning: failed to push step {step} to {hf_repo}: {exc}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Colab A100-40GB OpsSmith-EG vLLM + LoRA Trainer")
    parser.add_argument("--mode", choices=["gspo", "opsd", "psp", "egpd"], default="egpd")
    parser.add_argument("--model", default="Qwen/Qwen3-4B")
    parser.add_argument("--teacher-model", default="", help="Optional frozen external teacher (e.g. Qwen/Qwen3-8B)")
    parser.add_argument("--tasks-dir", default="tasks_300")
    parser.add_argument("--splits-file", default="tasks_300/splits.json")
    parser.add_argument("--split", default="train")
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--tasks-per-step", type=int, default=4)
    parser.add_argument("--group-size", type=int, default=8)
    parser.add_argument("--max-turns", type=int, default=14)
    parser.add_argument("--max-seq-len", type=int, default=16384)
    parser.add_argument("--max-new-tokens", type=int, default=2048)
    parser.add_argument("--max-new-tokens-turn0", type=int, default=4096)
    parser.add_argument("--gpu-mem-util", type=float, default=0.0, help="0.0 = auto (0.88 on >=64GB GPU, 0.78 on <64GB)")
    parser.add_argument("--sandbox-backend", choices=["modal", "docker"], default="modal", help="Rollout container backend (use 'docker' on Prime GPU pods for $0 sandbox cost)")
    parser.add_argument("--rollout-workers", type=int, default=32, help="Parallel rollout sandbox workers")
    parser.add_argument("--no-grad-ckpt", action="store_true", help="Disable grad checkpointing (only for >=80GB VRAM)")
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lr", type=float, default=1.5e-5)
    parser.add_argument("--min-lr-ratio", type=float, default=0.1, help="Cosine LR decay floor ratio (min_lr = lr * ratio)")
    parser.add_argument("--warmup-steps", type=int, default=5)
    parser.add_argument("--lambda-init", type=float, default=0.30)
    parser.add_argument("--lambda-floor", type=float, default=0.15)
    parser.add_argument("--lambda-anneal-start-frac", type=float, default=0.45, help="Training fraction when lambda starts decaying from lambda_init")
    parser.add_argument("--lambda-anneal-end-frac", type=float, default=0.85, help="Training fraction for unheld cosine decay end")
    parser.add_argument("--min-binary-gspo-for-anneal", type=float, default=0.20, help="Rolling binary GSPO threshold required for graduation")
    parser.add_argument("--lambda-max-hold-frac", type=float, default=1.0, help="Hard ceiling (<1.0) forcing graduation latch by this fraction")
    parser.add_argument("--lambda-glide-steps", type=int, default=20, help="Smooth cosine glide steps -> 0.0 after one-way graduation")
    parser.add_argument("--lambda-graduation-patience", type=int, default=3, help="Consecutive steps meeting binary GSPO threshold before graduating")
    parser.add_argument("--reward-mode", choices=["binary", "evidence_fallback"], default="evidence_fallback")
    parser.add_argument("--fallback-gspo-scale", type=float, default=0.5)
    parser.add_argument("--fallback-gspo-scale-with-binary", type=float, default=0.30, help="Decoupled fallback GSPO weight alongside binary groups while lambda > 0")
    parser.add_argument("--fallback-gspo-scale-pure-rl", type=float, default=0.15, help="Decoupled fallback GSPO weight alongside binary groups once lambda == 0")
    parser.add_argument("--no-decouple-fallback-gspo", action="store_true", help="Disable decoupled binary/fallback GSPO normalization")
    parser.add_argument("--unjustified-reward-scale", type=float, default=1.0, help="Discount R=1 on unjustified_success (e.g. 0.5)")
    parser.add_argument("--neg-adv-scale", type=float, default=0.35, help="SDAR soft attenuation of negative teacher gaps (1.0=v1)")
    parser.add_argument("--no-opdvr-gate", action="store_true", help="Disable OPDVR positive-only sign gate on R=1 trajectories")
    parser.add_argument("--action-weight", type=float, default=2.0, help="Distillation weight on post-</think> action tokens")
    parser.add_argument("--think-weight", type=float, default=0.7, help="Distillation weight on <think> tokens")
    parser.add_argument("--clip-eps-high", type=float, default=0.28, help="DAPO Clip-Higher upper epsilon")
    parser.add_argument("--no-stratified", action="store_true", help="Disable stratified easy+hard mixed-batch sampling")
    parser.add_argument("--no-prefetch-sandboxes", action="store_true", help="Disable pre-spawning next step Modal sandboxes during training")
    parser.add_argument("--save-every", type=int, default=5)
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--wandb-project", default="opssmith-eg")
    parser.add_argument("--wandb-name", default="")
    parser.add_argument("--wandb-id", default="", help="Existing W&B run ID to continue logging on the same graph")
    parser.add_argument("--wandb-resume", choices=["", "allow", "must", "auto"], default="", help="W&B resume mode when --wandb-id is set")
    parser.add_argument("--wandb-fork-from", default="", help="Fork a new W&B run from an existing run/step (e.g. injdp41z?_step=64)")
    parser.add_argument("--hf-repo", default="", help="e.g. abhinav0231/opssmith-eg-qwen3-4b-egpd")
    parser.add_argument("--resume-from-hf", default="", help="Optional HF repo ID to download LoRA adapter (+ optimizer/trainer state) from")
    parser.add_argument("--resume-subdir", default="", help="Optional HF repo subdirectory to resume from (e.g. checkpoints/step_0084)")
    parser.add_argument("--resume-revision", default="", help="Optional HF git commit/branch revision for --resume-from-hf")
    parser.add_argument("--no-resume-optimizer", action="store_true", help="Do not restore optimizer.pt even if present in HF checkpoint")
    parser.add_argument("--start-step", type=int, default=0, help="Starting step index when resuming")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    out_dir_str = args.output_dir or f"results/tier0_{args.mode}_{args.steps}steps"
    out_dir = Path(out_dir_str)
    out_dir.mkdir(parents=True, exist_ok=True)
    adapter_dir = out_dir / "live_adapter"
    state_dir = out_dir / "checkpoint_state"
    log_path = out_dir / "metrics.jsonl"

    run_name = args.wandb_name or f"tier0_{args.mode}_{args.steps}steps_s{args.seed}"
    cfg = TrainConfig(
        mode=args.mode,
        model_name=args.model,
        tasks_dir=args.tasks_dir,
        splits_file=args.splits_file,
        split_name=args.split,
        total_steps=args.steps,
        tasks_per_step=args.tasks_per_step,
        group_size=args.group_size,
        max_turns=args.max_turns,
        max_seq_len=args.max_seq_len,
        max_new_tokens_per_turn=args.max_new_tokens,
        max_new_tokens_turn0=args.max_new_tokens_turn0,
        rollout_workers=args.rollout_workers,
        stratified_sampling=not args.no_stratified,
        lora_r=args.lora_r,
        lora_alpha=args.lora_r * 2,
        lr=args.lr,
        min_lr_ratio=args.min_lr_ratio,
        warmup_steps=args.warmup_steps,
        gspo_clip_eps_high=args.clip_eps_high,
        reward_mode=args.reward_mode,
        fallback_gspo_scale=args.fallback_gspo_scale,
        decouple_fallback_gspo=not args.no_decouple_fallback_gspo,
        fallback_gspo_scale_with_binary=args.fallback_gspo_scale_with_binary,
        fallback_gspo_scale_pure_rl=args.fallback_gspo_scale_pure_rl,
        unjustified_success_reward_scale=args.unjustified_reward_scale,
        lambda_init=args.lambda_init,
        lambda_floor=args.lambda_floor,
        lambda_anneal_start_frac=args.lambda_anneal_start_frac,
        lambda_anneal_end_frac=args.lambda_anneal_end_frac,
        min_binary_gspo_for_anneal=args.min_binary_gspo_for_anneal,
        lambda_max_hold_frac=args.lambda_max_hold_frac,
        lambda_glide_steps=args.lambda_glide_steps,
        lambda_graduation_patience=args.lambda_graduation_patience,
        neg_adv_scale=args.neg_adv_scale,
        opdvr_sign_gate=not args.no_opdvr_gate,
        action_token_weight=args.action_weight,
        think_token_weight=args.think_weight,
        save_every=args.save_every,
        output_dir=out_dir_str,
        wandb_project=args.wandb_project,
        wandb_run_name=run_name,
        wandb_run_id=args.wandb_id or None,
        wandb_resume=(args.wandb_resume or ("allow" if args.wandb_id else None)),
        wandb_fork_from=(args.wandb_fork_from or None),
        wandb_mode="auto",
        seed=args.seed,
    )

    wb_run = init_wandb(cfg)
    rng = random.Random(cfg.seed)
    task_dirs = load_task_dirs(cfg.tasks_dir, cfg.splits_file, cfg.split_name)
    if not task_dirs:
        raise SystemExit(f"No tasks found in {cfg.tasks_dir} (split={cfg.split_name})")
    easy_pool: list[Path] = []
    hard_pool: list[Path] = []
    task_is_easy: dict[str, bool] = {}
    for td in task_dirs:
        try:
            g = load_evidence_graph(td / "evidence_graph.yaml")
            is_e = len(g.faults) <= 1
        except Exception:
            is_e = False
        task_is_easy[td.name] = is_e
        (easy_pool if is_e else hard_pool).append(td)
    print(
        f"[init] Loaded {len(task_dirs)} tasks from {cfg.tasks_dir} ({cfg.split_name}): "
        f"easy(1-fault)={len(easy_pool)}, hard(multi-fault)={len(hard_pool)} | "
        f"stratified={cfg.stratified_sampling} reward_mode={cfg.reward_mode} "
        f"neg_scale={cfg.neg_adv_scale} act_w={cfg.action_token_weight}/{cfg.think_token_weight}",
        flush=True,
    )

    # 1. Initialize rollout sandbox manager (local Docker on GPU pods, or Modal Sandboxes)
    if args.sandbox_backend == "docker":
        from trainer.docker_sandbox import LocalDockerSandboxManager

        sandbox_mgr: Any = LocalDockerSandboxManager()
        print("[init] Using LocalDockerSandboxManager (local Docker, $0 cloud sandbox cost)", flush=True)
    else:
        from trainer.modal_sandbox import ModalSandboxManager

        sandbox_mgr = ModalSandboxManager(app_name="opssmith-eg-sandboxes")
        print("[init] Using ModalSandboxManager (cloud Modal Sandboxes)", flush=True)

    # 2. Initialize vLLM (with sleep mode + LoRA hot-reload)
    os.environ.setdefault("VLLM_USE_FLASHINFER_SAMPLER", "0")
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True
    total_vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
    gpu_mem_util = args.gpu_mem_util if args.gpu_mem_util > 0.0 else (0.88 if total_vram_gb >= 64.0 else 0.78)
    batch_total = cfg.tasks_per_step * cfg.group_size
    print(
        f"[init] GPU={torch.cuda.get_device_name(0)} ({total_vram_gb:.1f} GB) | "
        f"vllm_util={gpu_mem_util:.2f} max_seq_len={cfg.max_seq_len} "
        f"batch={cfg.tasks_per_step}x{cfg.group_size}={batch_total} "
        f"workers={args.rollout_workers} grad_ckpt={not args.no_grad_ckpt}",
        flush=True,
    )
    from vllm import LLM, SamplingParams
    from vllm.inputs import TokensPrompt
    from vllm.lora.request import LoRARequest
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(cfg.model_name)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token_id = tokenizer.eos_token_id

    eos_ids = []
    if tokenizer.eos_token_id is not None:
        eos_ids.append(int(tokenizer.eos_token_id))
    im_end = tokenizer.convert_tokens_to_ids("<|im_end|>")
    if isinstance(im_end, int) and im_end >= 0 and im_end not in eos_ids:
        eos_ids.append(im_end)

    print("[init] Starting vLLM engine (sleep_mode=True, enable_lora=True)...", flush=True)
    llm = LLM(
        model=cfg.model_name,
        dtype="bfloat16",
        max_model_len=cfg.max_seq_len,
        max_num_seqs=max(32, batch_total),
        gpu_memory_utilization=gpu_mem_util,
        enable_prefix_caching=True,
        enable_lora=True,
        max_lora_rank=cfg.lora_r,
        enable_sleep_mode=True,
    )

    # 3. Initialize PyTorch LoRA trainer on CPU (zero VRAM while vLLM is awake)
    print("[init] Loading PyTorch LoRA trainer on CPU...", flush=True)
    base = AutoModelForCausalLM.from_pretrained(
        cfg.model_name,
        torch_dtype=torch.bfloat16,
        attn_implementation="sdpa",
    )
    base.config.use_cache = False
    if not args.no_grad_ckpt:
        base.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        base.enable_input_require_grads()
    lora_cfg = LoraConfig(
        r=cfg.lora_r,
        lora_alpha=cfg.lora_alpha,
        target_modules="all-linear",
        lora_dropout=cfg.lora_dropout,
        bias="none",
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(base, lora_cfg)
    optimizer = torch.optim.AdamW(model.parameters(), lr=cfg.lr, weight_decay=cfg.weight_decay)

    teacher_model = None
    if args.teacher_model and args.teacher_model != cfg.model_name:
        print(f"[init] Loading frozen external teacher {args.teacher_model} on CPU...", flush=True)
        teacher_model = AutoModelForCausalLM.from_pretrained(
            args.teacher_model,
            torch_dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        teacher_model.eval()
        for p in teacher_model.parameters():
            p.requires_grad_(False)

    psp_history: dict[str, list[float]] = defaultdict(list)
    cuda_dev = torch.device("cuda")
    cpu_dev = torch.device("cpu")
    has_adapter = False
    recent_pass_rates: list[float] = []
    recent_binary_gspo_fracs: list[float] = []
    prev_lambda: float | None = None
    graduated_step: int | None = None
    graduated_lambda: float | None = None
    gspo_ready_streak = 0

    if args.resume_from_hf:
        from huggingface_hub import snapshot_download
        from peft import set_peft_model_state_dict
        from safetensors.torch import load_file

        rev_kw = {"revision": args.resume_revision} if args.resume_revision else {}
        subdir = args.resume_subdir.strip().strip("/")
        if subdir:
            allow_patterns = [
                f"{subdir}/adapter_*",
                f"{subdir}/optimizer.pt",
                f"{subdir}/trainer_state.json",
                "metrics.jsonl",
            ]
        else:
            allow_patterns = ["adapter_*", "optimizer.pt", "trainer_state.json", "metrics.jsonl"]

        resume_dl_dir = out_dir / "_hf_resume"
        resume_dl_dir.mkdir(parents=True, exist_ok=True)
        print(
            f"[resume] Downloading checkpoint from {args.resume_from_hf} "
            f"(subdir={subdir or '<root>'}, rev={args.resume_revision or 'main'})...",
            flush=True,
        )
        dl_root = Path(
            snapshot_download(
                repo_id=args.resume_from_hf,
                allow_patterns=allow_patterns,
                local_dir=str(resume_dl_dir),
                **rev_kw,
            )
        )
        src_dir = dl_root / subdir if subdir else dl_root
        st_path = src_dir / "adapter_model.safetensors"
        if not st_path.exists():
            raise RuntimeError(f"[resume] Missing adapter_model.safetensors in {src_dir} from {args.resume_from_hf}")

        adapter_dir.mkdir(parents=True, exist_ok=True)
        for p in src_dir.glob("adapter_*"):
            if p.is_file():
                shutil.copy2(p, adapter_dir / p.name)
        set_peft_model_state_dict(model, load_file(str(st_path)))
        has_adapter = True

        opt_path = src_dir / "optimizer.pt"
        if opt_path.exists() and not args.no_resume_optimizer:
            try:
                optimizer.load_state_dict(torch.load(opt_path, map_location="cpu", weights_only=False))
                print(f"[resume] Restored AdamW optimizer state from {opt_path}", flush=True)
            except Exception as exc:
                print(f"[resume] Warning: failed to restore optimizer.pt ({exc}); using fresh AdamW state.", flush=True)
        else:
            print("[resume] No optimizer.pt restored (missing or --no-resume-optimizer); using fresh AdamW state.", flush=True)

        # Preserve prior metrics strictly before start_step so aborted tail rows are discarded
        dl_metrics = dl_root / "metrics.jsonl"
        prior_rows: list[dict[str, Any]] = []
        if dl_metrics.exists():
            by_step: dict[int, dict[str, Any]] = {}
            for line in dl_metrics.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    s_idx = int(row.get("step", -1))
                    if 0 <= s_idx < args.start_step:
                        by_step[s_idx] = row
                except Exception:
                    continue
            prior_rows = [by_step[k] for k in sorted(by_step)]
            if not log_path.exists() and prior_rows:
                log_path.write_text(
                    "\n".join(json.dumps(r) for r in prior_rows) + "\n",
                    encoding="utf-8",
                )

        ts_path = src_dir / "trainer_state.json"
        if ts_path.exists():
            try:
                tstate = json.loads(ts_path.read_text(encoding="utf-8"))
                prev_lambda = tstate.get("prev_lambda")
                graduated_step = tstate.get("graduated_step")
                graduated_lambda = tstate.get("graduated_lambda")
                gspo_ready_streak = int(tstate.get("gspo_ready_streak", 0))
                recent_pass_rates = [float(x) for x in tstate.get("recent_pass_rates", [])]
                recent_binary_gspo_fracs = [float(x) for x in tstate.get("recent_binary_gspo_fracs", [])]
                saved_psp = tstate.get("psp_history")
                if isinstance(saved_psp, dict):
                    for tk, vals in saved_psp.items():
                        if isinstance(vals, list):
                            psp_history[str(tk)] = [float(x) for x in vals[-16:]]
                print(
                    f"[resume] Restored trainer_state.json (prev_lambda={prev_lambda}, "
                    f"graduated_step={graduated_step}, streak={gspo_ready_streak}, psp_tasks={len(psp_history)})",
                    flush=True,
                )
            except Exception as exc:
                print(f"[resume] Warning: failed to parse trainer_state.json ({exc})", flush=True)
        elif prior_rows:
            # Infer monotonic lambda state + rolling windows from pre-resume metrics.jsonl
            recent_pass_rates = [float(r.get("pass_rate", 0.0)) for r in prior_rows[-8:]]
            recent_binary_gspo_fracs = [float(r.get("binary_gspo_frac", 0.0)) for r in prior_rows[-8:]]
            if "lambda" in prior_rows[-1]:
                prev_lambda = float(prior_rows[-1]["lambda"])
            print(
                f"[resume] Seeded monotonic lambda state from metrics.jsonl (steps<{args.start_step}): "
                f"prev_lambda={prev_lambda}, rolling_n={len(recent_pass_rates)}",
                flush=True,
            )
        if teacher_model is not None and graduated_step is not None and prev_lambda is not None and prev_lambda <= 0.0:
            print("[resume] Checkpoint already graduated to lambda=0.0; freeing frozen teacher from CPU RAM.", flush=True)
            del teacher_model
            teacher_model = None
            gc.collect()
        print(f"[resume] Loaded LoRA weights from {st_path}; resuming at step {args.start_step}", flush=True)

    # Advance RNG deterministically to start_step when resuming
    for _ in range(args.start_step):
        rng.sample(task_dirs, k=min(cfg.tasks_per_step, len(task_dirs)))

    # Track tasks whose container image fails to build/spawn so they never kill a long run
    failed_tasks: set[str] = set()

    collapse_streak = 0
    stop_requested = False
    last_step_done = args.start_step - 1
    last_trainer_state: dict[str, Any] | None = None

    def _handle_stop_signal(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True
        print(f"[signal] Received signal {signum}; will checkpoint to HF and exit cleanly after current step.", flush=True)

    for _sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(_sig, _handle_stop_signal)
        except Exception:
            pass

    prefetch_executor = ThreadPoolExecutor(max_workers=1)
    prefetch_future: Future[tuple[list[dict[str, Any]], set[str]]] | None = None

    def _terminate_episodes(eps: list[dict[str, Any]]) -> None:
        for e in eps:
            sb = e.get("sandbox")
            if sb is not None:
                try:
                    sb.terminate()
                except Exception:
                    pass

    def _cleanup_prefetch() -> None:
        nonlocal prefetch_future
        if prefetch_future is None:
            return
        fut = prefetch_future
        prefetch_future = None
        try:
            eps, _ = fut.result(timeout=60)
            if eps:
                print(f"[prefetch] Terminating {len(eps)} unused prefetched sandboxes.", flush=True)
                _terminate_episodes(eps)
        except Exception:
            pass

    def _prepare_episode_shells(step_idx: int) -> list[dict[str, Any]]:
        """Select batch tasks and encode initial prompts on the main thread (thread-safe)."""
        if cfg.stratified_sampling and easy_pool and hard_pool:
            batch_tasks = _select_stratified_batch(
                rng=rng,
                easy_pool=easy_pool,
                hard_pool=hard_pool,
                failed_tasks=failed_tasks,
                history=psp_history,
                k=min(cfg.tasks_per_step, len(task_dirs)),
            )
        else:
            batch_tasks = rng.sample(task_dirs, k=min(cfg.tasks_per_step, len(task_dirs)))
            healthy_pool = [td for td in task_dirs if td.name not in failed_tasks and td not in batch_tasks]
            clean_batch: list[Path] = []
            for td in batch_tasks:
                if td.name in failed_tasks and healthy_pool:
                    rep = rng.choice(healthy_pool)
                    healthy_pool.remove(rep)
                    print(f"[spawn] Replacing broken task {td.name} -> {rep.name}", flush=True)
                    clean_batch.append(rep)
                elif td.name not in failed_tasks:
                    clean_batch.append(td)
            batch_tasks = clean_batch

        shells: list[dict[str, Any]] = []
        for td in batch_tasks:
            gid = f"s{step_idx}_{td.name}"
            use_psp = False
            if cfg.mode == "psp":
                hist = psp_history.get(td.name, [])
                rate = (sum(hist[-8:]) / len(hist[-8:])) if hist else 0.0
                use_psp = rate < cfg.psp_gamma
            try:
                graph = load_evidence_graph(td / "evidence_graph.yaml")
                instr = (td / "instruction.md").read_text(encoding="utf-8").strip()
                base_tracker = EvidenceTracker(graph)
                sys_txt = SYSTEM_PROMPT_BASE
                if use_psp:
                    sys_txt = f"{SYSTEM_PROMPT_BASE}\n\n{base_tracker.build_oracle_l3_context()}"
                pids = _encode_initial_prompt(tokenizer, sys_txt, instr, cfg.enable_thinking)
            except Exception as exc:
                err_msg = str(exc).splitlines()[0][:200]
                print(f"[spawn] SKIP {td.name} (prep): {type(exc).__name__}: {err_msg}", flush=True)
                continue
            for r_idx in range(cfg.group_size):
                shells.append(
                    {
                        "task_dir": td,
                        "task_id": td.name,
                        "stack": graph.stack,
                        "group_id": gid,
                        "rollout_idx": r_idx,
                        "use_psp": use_psp,
                        "tracker": EvidenceTracker(graph),
                        "system_text": sys_txt,
                        "user_text": instr,
                        "prompt_token_ids": pids,
                        "seq_token_ids": list(pids),
                        "turns": [],
                        "done": False,
                        "t0": time.time(),
                    }
                )
        return shells

    def _spawn_shells(shells: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], set[str]]:
        """Spawn Modal sandboxes in parallel for prepared episode shells (background-safe)."""
        if not shells:
            return [], set()
        newly_failed: set[str] = set()

        def _spawn_one(shell: dict[str, Any]) -> dict[str, Any] | None:
            td = shell["task_dir"]
            r_idx = shell["rollout_idx"]
            sb = None
            try:
                sb = sandbox_mgr.create_episode_sandbox(td)
                shell["sandbox"] = sb
                shell["t0"] = time.time()
                return shell
            except Exception as exc:
                if sb is not None:
                    try:
                        sb.terminate()
                    except Exception:
                        pass
                err_msg = str(exc).splitlines()[0][:200]
                if "ImageBuildError" in type(exc).__name__ or "ImageBuildError" in err_msg:
                    newly_failed.add(td.name)
                print(f"[spawn] SKIP {td.name} r{r_idx}: {type(exc).__name__}: {err_msg}", flush=True)
                return None

        with ThreadPoolExecutor(max_workers=min(args.rollout_workers, max(1, len(shells)))) as pool:
            spawned = list(pool.map(_spawn_one, shells))
        return [e for e in spawned if e is not None], newly_failed

    try:
        for step in range(args.start_step, cfg.total_steps):
            t_step0 = time.time()
            current_lr = _lr_for_step(step, cfg)
            for pg in optimizer.param_groups:
                pg["lr"] = current_lr

            # --- PHASE 1: Collect prefetched Modal Sandboxes (or spawn synchronously on step 0) ---
            t_sb0 = time.time()
            if prefetch_future is not None:
                episodes, newly_failed = prefetch_future.result()
                prefetch_future = None
                failed_tasks.update(newly_failed)
                now_t = time.time()
                for e in episodes:
                    e["t0"] = now_t
            else:
                shells = _prepare_episode_shells(step)
                episodes, newly_failed = _spawn_shells(shells)
                failed_tasks.update(newly_failed)
            sb_spawn_sec = round(time.time() - t_sb0, 2)
            if not episodes:
                print(f"[STEP {step:03d}/{cfg.total_steps-1:03d}] SKIP: zero sandboxes spawned", flush=True)
                continue

            # --- PHASE 2: Batched vLLM Rollout + Parallel Modal Sandbox Exec ---
            t_roll0 = time.time()
            # lora_int_id must be >= 1 in vLLM; unique name avoids stale LoRA cache hits
            lora_req = LoRARequest(f"policy_s{step}", step + 1, str(adapter_dir)) if has_adapter else None
            # Reserve headroom for teacher's privileged system prompt so teacher scoring never left-truncates
            teacher_headroom = 512 if cfg.mode in ("egpd", "opsd") else 64
            max_student_len = max(1024, cfg.max_seq_len - teacher_headroom)
            try:
                for turn_idx in range(cfg.max_turns):
                    if stop_requested:
                        print(f"[signal] Stopping step {step} rollout at turn {turn_idx} for fast checkpoint flush.", flush=True)
                        break
                    active = [
                        e for e in episodes
                        if not e["done"] and (max_student_len - len(e["seq_token_ids"])) >= 128
                    ]
                    if not active:
                        break

                    # Record causal teacher context BEFORE turn_idx is generated
                    t_ctxs: list[str] = []
                    unlocked_lists: list[list[str]] = []
                    prompts: list[Any] = []
                    sp_list: list[Any] = []
                    ep_max_toks_list: list[int] = []
                    turn_max_tokens = cfg.max_new_tokens_turn0 if turn_idx == 0 else cfg.max_new_tokens_per_turn
                    for e in active:
                        tr = e["tracker"]
                        unlocked_lists.append(sorted(tr.unlocked_faults_for_turn(turn_idx)))
                        if cfg.mode == "egpd":
                            t_ctxs.append(
                                tr.build_teacher_context(
                                    turn_idx=turn_idx,
                                    revealed_level=cfg.revealed_level,
                                    unrevealed_level=cfg.unrevealed_level,
                                )
                            )
                        elif cfg.mode == "opsd":
                            t_ctxs.append(tr.build_oracle_l3_context())
                        else:
                            t_ctxs.append("")
                        prompts.append(TokensPrompt(prompt_token_ids=e["seq_token_ids"]))
                        ep_max_toks = min(turn_max_tokens, max(128, max_student_len - len(e["seq_token_ids"])))
                        ep_max_toks_list.append(ep_max_toks)
                        sp_list.append(
                            SamplingParams(
                                temperature=cfg.temperature,
                                top_p=cfg.top_p if cfg.temperature > 0.0 else 1.0,
                                max_tokens=ep_max_toks,
                                logprobs=1,
                                stop_token_ids=eos_ids or None,
                            )
                        )

                    vllm_outs = llm.generate(prompts, sp_list, lora_request=lora_req, use_tqdm=False)

                    def _exec_turn(item: tuple[dict[str, Any], Any, str, list[str], int]) -> None:
                        e, out_req, t_ctx, unlocked, ep_max_toks = item
                        comp = out_req.outputs[0]
                        tok_ids = list(comp.token_ids)
                        is_trunc = (getattr(comp, "finish_reason", None) == "length") or (len(tok_ids) >= ep_max_toks)
                        lps: list[float] = []
                        if comp.logprobs:
                            for tid, lp_dict in zip(tok_ids, comp.logprobs):
                                if lp_dict and tid in lp_dict:
                                    lps.append(float(lp_dict[tid].logprob))
                                else:
                                    lps.append(0.0)
                        if len(lps) != len(tok_ids):
                            min_len = min(len(tok_ids), len(lps)) if lps else len(tok_ids)
                            if not lps:
                                lps = [0.0] * len(tok_ids)
                            else:
                                tok_ids = tok_ids[:min_len]
                                lps = lps[:min_len]
                        text = comp.text or ""
                        cmd = extract_bash_command(text)

                        needs_im_end = not (
                            isinstance(im_end, int)
                            and im_end >= 0
                            and bool(tok_ids)
                            and tok_ids[-1] == im_end
                        )
                        if cmd is None:
                            is_done = bool(_DONE_RE.search(strip_thinking(text)))
                            e["turns"].append(
                                TokenTurn(
                                    turn_idx=turn_idx,
                                    assistant_token_ids=tok_ids,
                                    rollout_logprobs=lps,
                                    obs_token_ids=[],
                                    command="",
                                    unlocked_faults=unlocked,
                                    teacher_context=t_ctx,
                                    is_guess_turn=False,
                                    is_truncated=is_trunc,
                                    has_valid_cmd=is_done,
                                )
                            )
                            e["seq_token_ids"].extend(tok_ids)
                            if is_done:
                                e["done"] = True
                                return
                            obs = (
                                "No <bash>...</bash> command found. Run ONE bash command in "
                                "<bash>...</bash> tags or output <done/> if finished."
                            )
                            oids = _encode_obs(
                                tokenizer, obs, cfg.enable_thinking, needs_im_end=needs_im_end
                            )
                            e["turns"][-1].obs_token_ids = oids
                            e["seq_token_ids"].extend(oids)
                            return

                        rc, stdout, stderr = sandbox_mgr.exec_bash(e["sandbox"], cmd, timeout=35)
                        prev_g = set(e["tracker"].guessed_faults)
                        e["tracker"].record_turn(
                            TurnRecord(turn_idx=turn_idx, command=cmd, stdout=stdout, stderr=stderr)
                        )
                        is_guess = len(e["tracker"].guessed_faults - prev_g) > 0
                        obs = f"[exit_code={rc}]\nSTDOUT:\n{stdout}"
                        if stderr:
                            obs += f"\nSTDERR:\n{stderr}"
                        oids = _encode_obs(
                            tokenizer, obs, cfg.enable_thinking, needs_im_end=needs_im_end
                        )
                        e["turns"].append(
                            TokenTurn(
                                turn_idx=turn_idx,
                                assistant_token_ids=tok_ids,
                                rollout_logprobs=lps,
                                obs_token_ids=oids,
                                command=cmd,
                                stdout=stdout,
                                stderr=stderr,
                                unlocked_faults=unlocked,
                                teacher_context=t_ctx,
                                is_guess_turn=is_guess,
                                is_truncated=is_trunc,
                                has_valid_cmd=True,
                            )
                        )
                        e["seq_token_ids"].extend(tok_ids)
                        e["seq_token_ids"].extend(oids)

                    with ThreadPoolExecutor(max_workers=min(args.rollout_workers, len(active))) as pool:
                        list(pool.map(_exec_turn, zip(active, vllm_outs, t_ctxs, unlocked_lists, ep_max_toks_list)))

                if stop_requested:
                    _terminate_episodes(episodes)
                    if args.hf_repo and has_adapter and last_step_done >= args.start_step:
                        _move_optimizer(optimizer, cpu_dev)
                        if last_trainer_state is not None:
                            _save_checkpoint_state(state_dir, optimizer, last_trainer_state)
                        _push_to_hf(args.hf_repo, adapter_dir, log_path, last_step_done, cfg.mode, state_dir=state_dir)
                    break

                # --- PHASE 3: Clean-Room Cold-Snapshot Verification in Parallel ---
                def _grade(e: dict[str, Any]) -> RolloutTrajectory:
                    verify = sandbox_mgr.clean_room_verify(e["task_dir"], e["sandbox"])
                    reward = float(verify.get("score", 1.0 if verify.get("passed") else 0.0))
                    pm = e["tracker"].compute_metrics(final_reward=reward)
                    return RolloutTrajectory(
                        task_id=e["task_id"],
                        stack=e["stack"],
                        group_id=e["group_id"],
                        rollout_idx=e["rollout_idx"],
                        prompt_token_ids=e["prompt_token_ids"],
                        system_text=e["system_text"],
                        user_text=e["user_text"],
                        turns=e["turns"],
                        reward=reward,
                        passed=bool(verify.get("passed")),
                        used_psp_hint=e["use_psp"],
                        metrics={
                            "guess_rate": pm.guess_rate,
                            "trajectory_has_guess": pm.trajectory_has_guess,
                            "evidence_coverage": pm.evidence_coverage,
                            "mean_turns_to_evidence": pm.mean_turns_to_evidence,
                            "unjustified_success": pm.unjustified_success,
                            "guessed_fault_ids": list(pm.guessed_fault_ids),
                        },
                        elapsed_sec=round(time.time() - e["t0"], 2),
                    )

                with ThreadPoolExecutor(max_workers=min(args.rollout_workers, len(episodes))) as pool:
                    trajs = list(pool.map(_grade, episodes))
            except BaseException:
                _terminate_episodes(episodes)
                raise

            rollout_sec = round(time.time() - t_roll0, 2)
            for tr in trajs:
                psp_history[tr.task_id].append(tr.reward)
            save_trajectories_jsonl(trajs, out_dir / f"step_{step:04d}_trajs.jsonl")

            # Optional: pre-spawn next step's sandboxes in background (disable for local Docker to save RAM)
            if (
                not args.no_prefetch_sandboxes
                and (step + 1) < cfg.total_steps
                and not stop_requested
            ):
                next_shells = _prepare_episode_shells(step + 1)
                prefetch_future = prefetch_executor.submit(_spawn_shells, next_shells)

            # --- PHASE 4: Sleep vLLM (level=1 preserves base weights in CPU RAM!) -> Train -> Wake ---
            llm.sleep(level=1)
            gc.collect()
            torch.cuda.empty_cache()

            model.to(cuda_dev)
            _move_optimizer(optimizer, cuda_dev)
            torch.cuda.reset_peak_memory_stats()

            step_pass_rate = sum(tr.reward for tr in trajs) / max(len(trajs), 1)
            step_bin_gspo = _compute_step_binary_gspo_frac(trajs, cfg)
            recent_pass_rates.append(step_pass_rate)
            recent_binary_gspo_fracs.append(step_bin_gspo)
            rolling_pr = sum(recent_pass_rates[-8:]) / len(recent_pass_rates[-8:])
            rolling_bin_gspo = sum(recent_binary_gspo_fracs[-8:]) / len(recent_binary_gspo_fracs[-8:])
            graduated_step, graduated_lambda, gspo_ready_streak = update_lambda_graduation_state(
                step=step,
                cfg=cfg,
                recent_pass_rate=rolling_pr,
                recent_binary_gspo_frac=rolling_bin_gspo,
                prev_lambda=prev_lambda,
                graduated_step=graduated_step,
                graduated_lambda=graduated_lambda,
                gspo_ready_streak=gspo_ready_streak,
            )

            stats = train_step_on_trajectories(
                model=model,
                tokenizer=tokenizer,
                optimizer=optimizer,
                trajs=trajs,
                step=step,
                cfg=cfg,
                device=cuda_dev,
                teacher_model=teacher_model,
                recent_pass_rate=rolling_pr,
                recent_binary_gspo_frac=rolling_bin_gspo,
                prev_lambda=prev_lambda,
                graduated_step=graduated_step,
                graduated_lambda=graduated_lambda,
            )
            prev_lambda = float(stats["lambda"])
            if teacher_model is not None and graduated_step is not None and prev_lambda <= 0.0:
                print(
                    f"[mem] Lambda permanently locked at 0.0 (graduated at step {graduated_step}); "
                    f"freeing frozen teacher from CPU RAM.",
                    flush=True,
                )
                del teacher_model
                teacher_model = None
                gc.collect()
            easy_tr = [tr for tr in trajs if task_is_easy.get(tr.task_id, False)]
            hard_tr = [tr for tr in trajs if not task_is_easy.get(tr.task_id, False)]
            stats["lr"] = round(current_lr, 8)
            stats["lambda_graduated_step"] = graduated_step
            stats["easy_pass_rate"] = round(sum(tr.reward for tr in easy_tr) / len(easy_tr), 3) if easy_tr else 0.0
            stats["hard_pass_rate"] = round(sum(tr.reward for tr in hard_tr) / len(hard_tr), 3) if hard_tr else 0.0
            stats["peak_vram_gb"] = round(torch.cuda.max_memory_allocated() / (1024**3), 2)
            stats["max_seq_len_seen"] = max((len(e["seq_token_ids"]) for e in episodes), default=0)
            stats["seq_limit_stops"] = sum(
                1 for e in episodes
                if not e["done"] and (max_student_len - len(e["seq_token_ids"])) < 128
            )
            stats["sb_spawn_sec"] = sb_spawn_sec
            stats["rollout_sec"] = rollout_sec
            stats["total_step_wall_sec"] = round(time.time() - t_step0, 2)

            adapter_dir.mkdir(parents=True, exist_ok=True)
            model.save_pretrained(adapter_dir)
            has_adapter = True

            model.to(cpu_dev)
            _move_optimizer(optimizer, cpu_dev)
            gc.collect()
            torch.cuda.empty_cache()
            llm.wake_up()

            with log_path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(stats) + "\n")
            log_wandb_step(wb_run, stats)
            print(f"[STEP {step:03d}/{cfg.total_steps-1:03d}] {json.dumps(stats)}", flush=True)

            def _current_trainer_state() -> dict[str, Any]:
                return {
                    "step": step,
                    "prev_lambda": prev_lambda,
                    "graduated_step": graduated_step,
                    "graduated_lambda": graduated_lambda,
                    "gspo_ready_streak": gspo_ready_streak,
                    "recent_pass_rates": recent_pass_rates[-8:],
                    "recent_binary_gspo_fracs": recent_binary_gspo_fracs[-8:],
                    "psp_history": {k: [float(x) for x in v[-16:]] for k, v in psp_history.items() if v},
                }

            last_step_done = step
            last_trainer_state = _current_trainer_state()
            if stop_requested:
                print(f"[signal] Clean stop at step {step}; flushing latest checkpoint to HF.", flush=True)
                _save_checkpoint_state(state_dir, optimizer, last_trainer_state)
                if args.hf_repo and has_adapter:
                    _push_to_hf(args.hf_repo, adapter_dir, log_path, step, cfg.mode, state_dir=state_dir)
                break

            if args.hf_repo and ((step + 1) % cfg.save_every == 0 or step == cfg.total_steps - 1):
                _save_checkpoint_state(state_dir, optimizer, last_trainer_state)
                _push_to_hf(args.hf_repo, adapter_dir, log_path, step, cfg.mode, state_dir=state_dir)

            # Early-stop guard against thinking collapse / format degradation (saves GPU credits)
            if step >= args.start_step + 2 and cfg.enable_thinking:
                collapsed = (
                    stats["avg_tok_per_turn"] < cfg.min_avg_tok_per_turn
                    or stats["empty_cmd_rate"] > cfg.max_empty_cmd_rate
                )
                if collapsed:
                    collapse_streak += 1
                    print(
                        f"[GUARD] Collapse signal ({collapse_streak}/{cfg.collapse_patience}) at step {step}: "
                        f"avg_tok_per_turn={stats['avg_tok_per_turn']} empty_cmd_rate={stats['empty_cmd_rate']}",
                        flush=True,
                    )
                    if collapse_streak >= cfg.collapse_patience:
                        print("[GUARD] Early-stopping run to prevent wasting compute on collapsed policy.", flush=True)
                        _save_checkpoint_state(state_dir, optimizer, last_trainer_state)
                        if args.hf_repo:
                            _push_to_hf(args.hf_repo, adapter_dir, log_path, step, cfg.mode, state_dir=state_dir)
                        break
                else:
                    collapse_streak = 0

    except BaseException as exc:
        print(f"[abort] Caught {type(exc).__name__}: {exc}", flush=True)
        if args.hf_repo and has_adapter and last_step_done >= args.start_step:
            print(f"[abort] Best-effort HF flush at step {last_step_done}...", flush=True)
            try:
                _move_optimizer(optimizer, cpu_dev)
                if last_trainer_state is not None:
                    _save_checkpoint_state(state_dir, optimizer, last_trainer_state)
            except Exception as save_exc:
                print(f"[abort] Warning: failed to refresh checkpoint_state before flush: {save_exc}", flush=True)
            _push_to_hf(args.hf_repo, adapter_dir, log_path, last_step_done, cfg.mode, state_dir=state_dir if state_dir.is_dir() else None)
        raise
    finally:
        _cleanup_prefetch()
        prefetch_executor.shutdown(wait=False)
        if wb_run is not None:
            try:
                wb_run.finish()
            except Exception:
                pass
    print(f"\nFinished {cfg.total_steps} steps of {cfg.mode.upper()}. Saved to {out_dir}", flush=True)


if __name__ == "__main__":
    main()
