"""Configuration and annealing schedules for OpsSmith-EG RLVR + EGPD training."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Literal

TrainMode = Literal["gspo", "opsd", "psp", "egpd"]


@dataclass
class TrainConfig:
    mode: TrainMode = "egpd"
    model_name: str = "Qwen/Qwen3-4B"
    vllm_url: str = "http://127.0.0.1:8000/v1"

    # Dataset & rollout sampling
    tasks_dir: str = "tasks_300"
    splits_file: str = "tasks_300/splits.json"
    split_name: str = "train"
    tasks_per_step: int = 4
    group_size: int = 8                 # G rollouts per task (8 gives ~2x mixed RL groups vs 4)
    max_turns: int = 14                 # Raised from 10->14 (13/80 s59 tasks hit ev_cov=1.0 then ran out of turns)
    max_seq_len: int = 16384
    max_new_tokens_per_turn: int = 2048
    max_new_tokens_turn0: int = 4096    # Eliminated 75% -> 0% Turn-0 truncation on t8b probe
    temperature: float = 0.6            # Thinking mode default
    top_p: float = 0.95
    enable_thinking: bool = True
    rollout_workers: int = 32
    stratified_sampling: bool = True    # Mix 1-fault/learning-zone + multi-fault tasks in every batch

    # Optimization & LoRA
    total_steps: int = 100
    lr: float = 1.5e-5
    min_lr_ratio: float = 0.1           # Cosine LR decay floor (0.1 * lr)
    weight_decay: float = 0.01
    warmup_steps: int = 5
    max_grad_norm: float = 1.0
    grad_accum_steps: int = 4
    lora_r: int = 16
    lora_alpha: int = 32
    lora_dropout: float = 0.0
    adaptive_grad_ckpt_max_len: int = 4500   # On >=70GB GPUs, disable grad ckpt only for short seqs <=4.5k (~32GB peak); auto-enables above or on OOM

    # GSPO v2 (DAPO Clip-Higher + Dr.GRPO + Verified Evidence Fallback on 0/G groups)
    gspo_clip_eps: float = 0.2
    gspo_clip_eps_high: float = 0.28    # DAPO asymmetric Clip-Higher to preserve exploration on A > 0
    tis_clip: float = 2.0               # Truncated Importance Sampling upper bound C
    adv_eps: float = 1e-6
    adv_std_floor: float = 0.25         # Dr.GRPO std floor prevents 1/8 outlier gradient spikes
    reward_mode: Literal["binary", "evidence_fallback"] = "evidence_fallback"
    fallback_gspo_scale: float = 0.5    # Scale factor for verified evidence-progress RL on 0/G all-fail steps
    decouple_fallback_gspo: bool = True # Normalize binary and fallback GSPO pools separately so binary is never diluted
    fallback_gspo_scale_with_binary: float = 0.30  # Fallback weight alongside binary groups while lambda > 0
    fallback_gspo_scale_pure_rl: float = 0.15      # Fallback weight alongside binary groups once lambda == 0
    unjustified_success_reward_scale: float = 1.0  # Discount R=1 -> scale on unjustified_success (e.g. 0.5)

    # EGPD v2 (Causal Evidence Gating + SDAR soft-negative + OPDVR sign gate + action focus + adaptive lambda)
    lambda_init: float = 0.30           # Initial distillation weight
    lambda_floor: float = 0.15          # Hold-down floor until sustained binary GSPO triggers one-way graduation
    lambda_anneal_start_frac: float = 0.45
    lambda_anneal_end_frac: float = 0.85
    min_binary_gspo_for_anneal: float = 0.20  # Hold lambda >= lambda_floor until rolling binary GSPO >= threshold
    lambda_max_hold_frac: float = 1.0   # Optional hard ceiling (<1.0) forcing graduation latch by this training fraction
    lambda_glide_steps: int = 20        # Smooth cosine glide steps from graduated_lambda -> 0.0 after graduation
    lambda_graduation_patience: int = 3 # Consecutive steps meeting binary GSPO criterion before permanent graduation
    beta_success: float = 0.2           # Down-weight distillation on R=1 trajectories
    delta_clip: float = 2.0             # Clip per-token teacher-student logprob diff
    neg_adv_scale: float = 0.35         # SDAR-style soft attenuation of negative teacher rejections (1.0 = v1)
    opdvr_sign_gate: bool = True        # OPDVR: never apply negative teacher penalties to passing (R=1) trajectories
    action_token_weight: float = 2.0    # Up-weight post-</think> action (<bash>/<done/>) tokens in distillation
    think_token_weight: float = 0.7     # Down-weight <think> prose tokens to stop verbosity drift
    revealed_level: str = "L3"
    unrevealed_level: str = "L1"        # L1 for full EGPD, L0 for ablation
    mask_guess_turns: bool = True       # Zero out distillation on premature-guess turns
    mask_invalid_or_truncated_turns: bool = True  # Zero out distillation on truncated or <NO_CMD> turns
    min_avg_tok_per_turn: float = 80.0  # Collapse guard threshold (concise <think> ~150-350 tok/turn; true collapse <50)
    max_empty_cmd_rate: float = 0.30    # Collapse guard threshold for <NO_CMD> fraction
    collapse_patience: int = 2          # Consecutive bad steps before early stop
    psp_gamma: float = 0.5              # Pass-rate threshold for PSP hint injection

    # Output & logging
    output_dir: str = "results/train_run"
    save_every: int = 5
    seed: int = 42
    wandb_project: str = "opssmith-eg"
    wandb_run_name: str | None = None
    wandb_run_id: str | None = None     # Existing W&B run ID to resume/continue the same graph
    wandb_resume: str | None = None     # "allow", "must", "auto", or None
    wandb_fork_from: str | None = None  # e.g. "injdp41z?_step=64" to branch a new graph without overwriting
    wandb_mode: str = "auto"            # "online", "offline", "disabled", or "auto"


def lambda_schedule(
    step: int,
    cfg: TrainConfig,
    recent_pass_rate: float | None = None,
    recent_binary_gspo_frac: float | None = None,
    prev_lambda: float | None = None,
    graduated_step: int | None = None,
    graduated_lambda: float | None = None,
) -> float:
    """Monotonic 3-phase adaptive cosine anneal of distillation weight lambda(s) -> 0.

    Phase 1 (Bootstrap): Holds `lambda_init` until `lambda_anneal_start_frac`, then cosine-decays.
    Phase 2 (Hold Latch): If `cfg.lambda_floor > 0` and binary RLVR is not yet firing consistently,
        holds `lambda` smoothly at `lambda_floor` (never jumping upward).
    Phase 3 (One-Way Graduation Glide): Once `graduated_step` is latched, smoothly cosine-glides
        from `graduated_lambda` -> 0.0 over `cfg.lambda_glide_steps`, then stays at 0.0 permanently.

    Whenever `prev_lambda` is supplied, enforces strict monotonicity `lambda_t <= prev_lambda`
    so a noisy batch can never cause a discontinuous upward jump into a warmed-up Adam optimizer.
    """
    if cfg.mode in ("gspo", "psp"):
        return 0.0
    if cfg.total_steps <= 1:
        lam = cfg.lambda_init
        return min(lam, prev_lambda) if prev_lambda is not None else lam

    if graduated_step is not None:
        start_lam = (
            float(graduated_lambda)
            if graduated_lambda is not None
            else (cfg.lambda_floor if cfg.lambda_floor > 0.0 else cfg.lambda_init)
        )
        glide_steps = max(int(cfg.lambda_glide_steps), 1)
        elapsed = max(step - graduated_step, 0)
        if elapsed >= glide_steps:
            lam = 0.0
        else:
            progress = elapsed / float(glide_steps)
            lam = start_lam * 0.5 * (1.0 + math.cos(math.pi * progress))
    else:
        frac = step / max(cfg.total_steps - 1, 1)
        if frac <= cfg.lambda_anneal_start_frac:
            lam = cfg.lambda_init
        elif frac >= cfg.lambda_anneal_end_frac:
            lam = 0.0
        else:
            span = max(cfg.lambda_anneal_end_frac - cfg.lambda_anneal_start_frac, 1e-8)
            progress = (frac - cfg.lambda_anneal_start_frac) / span
            lam = cfg.lambda_init * 0.5 * (1.0 + math.cos(math.pi * progress))

        if cfg.mode == "egpd" and cfg.lambda_floor > 0.0:
            if prev_lambda is not None:
                # Stateful 3-phase mode: hold smoothly at lambda_floor until one-way graduation
                # is latched (the final `min(lam, prev_lambda)` guarantees no upward jump if
                # prev_lambda is already below lambda_floor, e.g. on pure-RL resume).
                lam = max(lam, cfg.lambda_floor)
            elif recent_binary_gspo_frac is not None:
                pr_low = recent_pass_rate is None or recent_pass_rate < 0.15
                if recent_binary_gspo_frac < cfg.min_binary_gspo_for_anneal and pr_low:
                    lam = max(lam, cfg.lambda_floor)
            elif recent_pass_rate is not None and recent_pass_rate < 0.05:
                lam = max(lam, cfg.lambda_floor)

    if prev_lambda is not None:
        lam = min(lam, float(prev_lambda))
    return max(lam, 0.0)


def update_lambda_graduation_state(
    step: int,
    cfg: TrainConfig,
    recent_pass_rate: float | None,
    recent_binary_gspo_frac: float | None,
    prev_lambda: float | None,
    graduated_step: int | None,
    graduated_lambda: float | None,
    gspo_ready_streak: int,
) -> tuple[int | None, float | None, int]:
    """Update one-way graduation latch once binary GSPO is sustained past anneal start.

    Returns `(graduated_step, graduated_lambda, gspo_ready_streak)`.
    """
    if cfg.mode != "egpd" or graduated_step is not None:
        return graduated_step, graduated_lambda, gspo_ready_streak
    if cfg.total_steps <= 1:
        return graduated_step, graduated_lambda, gspo_ready_streak

    frac = step / max(cfg.total_steps - 1, 1)
    if frac < cfg.lambda_anneal_start_frac:
        return None, None, 0

    gspo_ready = (
        (recent_binary_gspo_frac is not None and recent_binary_gspo_frac >= cfg.min_binary_gspo_for_anneal)
        or (recent_pass_rate is not None and recent_pass_rate >= 0.15)
    )
    if gspo_ready:
        gspo_ready_streak += 1
    else:
        gspo_ready_streak = 0

    # Optional hard cap guarantees transition to pure RL even if binary GSPO hovers just below threshold
    if cfg.lambda_max_hold_frac < 1.0 and frac >= cfg.lambda_max_hold_frac:
        cur_lam = lambda_schedule(
            step,
            cfg,
            recent_pass_rate=recent_pass_rate,
            recent_binary_gspo_frac=recent_binary_gspo_frac,
            prev_lambda=prev_lambda,
        )
        return step, cur_lam, gspo_ready_streak

    patience = max(int(cfg.lambda_graduation_patience), 1)
    if gspo_ready_streak >= patience:
        cur_lam = lambda_schedule(
            step,
            cfg,
            recent_pass_rate=recent_pass_rate,
            recent_binary_gspo_frac=recent_binary_gspo_frac,
            prev_lambda=prev_lambda,
        )
        # Only latch once lambda has decayed into (or below) the hold band, or at/past anneal_end_frac
        if cfg.lambda_floor <= 0.0 or cur_lam <= cfg.lambda_floor + 1e-9 or frac >= cfg.lambda_anneal_end_frac:
            return step, cur_lam, gspo_ready_streak

    return None, None, gspo_ready_streak
