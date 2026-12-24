#!/usr/bin/env python3
"""Main single-GPU LoRA training harness for OpsSmith-EG (GSPO / OPSD / PSP / EGPD).

Supports:
  - `--mode gspo`  (B1: pure sparse outcome-only GSPO)
  - `--mode opsd`  (B2: GSPO + ungated L3 self-distillation)
  - `--mode psp`   (B3: Privileged Self-Practice with pass-rate annealing gate)
  - `--mode egpd`  (E:  Evidence-Gated Privileged Distillation + guess-turn masking + cosine annealing to sparse GSPO)
  - `--dry-run`    (synthetic end-to-end forward/backward smoke test without GPU/Docker)
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict
import gc
import json
import os
from pathlib import Path
import random
import sys
import time
from typing import Any

import torch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from trainer.config import TrainConfig, lambda_schedule
from trainer.losses import compute_combined_loss
from trainer.teacher import gathered_logprobs_from_logits, score_trajectory_teacher_logprobs
from trainer.trajectory import RolloutTrajectory, TokenTurn, save_trajectories_jsonl


def load_task_dirs(tasks_dir: str, splits_file: str | None, split_name: str) -> list[Path]:
    root = Path(tasks_dir)
    if splits_file and Path(splits_file).exists():
        sp = json.loads(Path(splits_file).read_text(encoding="utf-8"))
        names = sp["splits"][split_name]
        return [root / n for n in names if (root / n).is_dir()]
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "task.toml").exists())


def pad_and_stack_trajectories(
    trajs: list[RolloutTrajectory],
    pad_token_id: int,
    max_seq_len: int,
    device: torch.device,
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, list[str]]:
    """Pad variable-length trajectories to [B, T_max] tensors on `device`."""
    seqs, masks, old_lps, guesses = [], [], [], []
    for tr in trajs:
        ids, m, lps, g = tr.flatten_student_tokens()
        seqs.append(ids[:max_seq_len])
        masks.append(m[:max_seq_len])
        old_lps.append(lps[:max_seq_len])
        guesses.append(g[:max_seq_len])

    max_len = max(len(s) for s in seqs)
    B = len(seqs)

    input_ids = torch.full((B, max_len), pad_token_id, dtype=torch.long, device=device)
    asst_mask = torch.zeros((B, max_len), dtype=torch.long, device=device)
    logp_old = torch.zeros((B, max_len), dtype=torch.float32, device=device)
    guess_mask = torch.zeros((B, max_len), dtype=torch.long, device=device)

    for i in range(B):
        L = len(seqs[i])
        input_ids[i, :L] = torch.tensor(seqs[i], dtype=torch.long, device=device)
        asst_mask[i, :L] = torch.tensor(masks[i], dtype=torch.long, device=device)
        logp_old[i, :L] = torch.tensor(old_lps[i], dtype=torch.float32, device=device)
        guess_mask[i, :L] = torch.tensor(guesses[i], dtype=torch.long, device=device)

    rewards = torch.tensor([tr.reward for tr in trajs], dtype=torch.float32, device=device)
    group_ids = [tr.group_id for tr in trajs]
    return input_ids, asst_mask, logp_old, guess_mask, rewards, group_ids


def train_step_on_trajectories(
    model: torch.nn.Module,
    tokenizer: Any,
    optimizer: torch.optim.Optimizer,
    trajs: list[RolloutTrajectory],
    step: int,
    cfg: TrainConfig,
    device: torch.device,
    prompt_builder: Any = None,
    teacher_model: torch.nn.Module | None = None,
    recent_pass_rate: float | None = None,
    recent_binary_gspo_frac: float | None = None,
    prev_lambda: float | None = None,
    graduated_step: int | None = None,
    graduated_lambda: float | None = None,
) -> dict[str, Any]:
    """Run teacher scoring (if lambda > 0) + student LoRA forward/backward step."""
    t0 = time.time()
    lam = lambda_schedule(
        step,
        cfg,
        recent_pass_rate=recent_pass_rate,
        recent_binary_gspo_frac=recent_binary_gspo_frac,
        prev_lambda=prev_lambda,
        graduated_step=graduated_step,
        graduated_lambda=graduated_lambda,
    )
    pad_id = getattr(tokenizer, "pad_token_id", None) or 0

    input_ids, asst_mask, logp_old, guess_mask, rewards, group_ids = pad_and_stack_trajectories(
        trajs=trajs,
        pad_token_id=pad_id,
        max_seq_len=cfg.max_seq_len,
        device=device,
    )
    B_pad, T_pad = input_ids.shape
    skip_mask = torch.zeros((B_pad, T_pad), dtype=torch.long, device=device)
    if cfg.mask_invalid_or_truncated_turns:
        for i, tr in enumerate(trajs):
            sm = tr.flatten_skip_distill_mask()[:cfg.max_seq_len]
            if sm:
                skip_mask[i, : len(sm)] = torch.tensor(sm, dtype=torch.long, device=device)

    # Action-vs-thinking token weights (EGPD v2)
    think_end_id: int | None = None
    if cfg.mode == "egpd" and tokenizer is not None and hasattr(tokenizer, "convert_tokens_to_ids"):
        tid = tokenizer.convert_tokens_to_ids("</think>")
        if isinstance(tid, int) and tid >= 0:
            think_end_id = tid
    token_weights_mat: torch.Tensor | None = None
    if cfg.mode == "egpd" and (cfg.action_token_weight != 1.0 or cfg.think_token_weight != 1.0):
        token_weights_mat = torch.ones((B_pad, T_pad), dtype=torch.float32, device=device)
        for i, tr in enumerate(trajs):
            tw = tr.flatten_token_weights(
                think_end_token_id=think_end_id,
                think_weight=cfg.think_token_weight,
                action_weight=cfg.action_token_weight,
            )[:cfg.max_seq_len]
            if tw:
                token_weights_mat[i, : len(tw)] = torch.tensor(tw, dtype=torch.float32, device=device)

    # 1. Teacher forward-only logprobs (grouped into <= |F|+1 passes per trajectory)
    #    On <64 GB GPUs (e.g. A100-40GB), swap student out to CPU and teacher onto GPU.
    #    On >=64 GB GPUs (e.g. H100-80GB / RTX PRO 6000-96GB), keep both resident with zero swap!
    t_teacher0 = time.time()
    total_teacher_passes = 0
    if lam > 0.0:
        B, T = input_ids.shape
        logp_teacher = torch.zeros((B, T), dtype=torch.float32, device=device)
        teacher_valid_mask = torch.zeros((B, T), dtype=torch.bool, device=device)
        scoring_model = teacher_model if teacher_model is not None else model
        external_teacher = teacher_model is not None
        high_vram = (
            device.type == "cuda"
            and torch.cuda.get_device_properties(device).total_memory >= 64 * 1024**3
        )
        swap_models = external_teacher and not high_vram
        moved_teacher = False
        if swap_models:
            model.to(torch.device("cpu"))
            if device.type == "cuda":
                torch.cuda.empty_cache()
            scoring_model.to(device)
            moved_teacher = True
        elif external_teacher and next(scoring_model.parameters()).device != device:
            scoring_model.to(device)
            moved_teacher = True
        try:
            for i, tr in enumerate(trajs):
                t_lps, t_valid, n_passes = score_trajectory_teacher_logprobs(
                    model=scoring_model,
                    tokenizer=tokenizer,
                    traj=tr,
                    device=device,
                    max_seq_len=cfg.max_seq_len,
                    enable_thinking=cfg.enable_thinking,
                    prompt_builder=prompt_builder,
                    return_valid_mask=True,
                )
                L = min(T, t_lps.numel())
                logp_teacher[i, :L] = t_lps[:L]
                teacher_valid_mask[i, :L] = t_valid[:L]
                total_teacher_passes += n_passes
        finally:
            if swap_models:
                scoring_model.to(torch.device("cpu"))
                if device.type == "cuda":
                    torch.cuda.empty_cache()
                model.to(device)
            elif moved_teacher:
                scoring_model.to(torch.device("cpu"))
                if device.type == "cuda":
                    torch.cuda.empty_cache()
    else:
        logp_teacher = None
        teacher_valid_mask = None
    teacher_sec = round(time.time() - t_teacher0, 2)

    # 2. Student forward + backward with TRUE per-trajectory gradient accumulation
    #    (keeps peak VRAM ~14-28 GB regardless of batch size B=4, 16, or 64!)
    from trainer.losses import (
        compute_egpd_distill_loss,
        compute_gspo_advantages,
        compute_gspo_loss,
        compute_hybrid_gspo_advantages,
    )

    model.train()
    optimizer.zero_grad(set_to_none=True)

    # Verified causal evidence-progress + anti-guess + anti-truncation fallback scores (ONLY used on 0/G all-fail groups in EGPD v2)
    fb_vals: list[float] = []
    for tr in trajs:
        ev = float(tr.metrics.get("evidence_coverage", 0.0))
        gr = float(tr.metrics.get("guess_rate", 0.0))
        n_t = max(len(tr.turns), 1)
        emp_frac = sum(1 for t in tr.turns if not t.has_valid_cmd) / n_t
        t0_tr = 1.0 if (tr.turns and tr.turns[0].is_truncated) else 0.0
        fb_vals.append(
            max(-0.25, min(0.25, 0.25 * ev * (1.0 - gr) - 0.08 * gr - 0.15 * emp_frac - 0.10 * t0_tr))
        )
    fallback_scores = torch.tensor(fb_vals, dtype=torch.float32, device=device)

    # Optionally discount R=1 on unjustified_success (passes without prior root-cause evidence)
    # so pure binary RLVR prefers evidence-backed fixes over blind-fix shortcuts.
    gspo_rewards = rewards
    distill_rewards = rewards
    if cfg.unjustified_success_reward_scale < 1.0:
        gspo_rewards = rewards.clone()
        distill_rewards = rewards.clone()
        for i, tr in enumerate(trajs):
            if tr.passed and float(tr.metrics.get("unjustified_success", 0.0)) > 0.0:
                gspo_rewards[i] = float(cfg.unjustified_success_reward_scale)
                # Do not let lucky blind guesses bypass negative teacher correction via opdvr_sign_gate
                distill_rewards[i] = 0.0

    use_decoupled_fb = bool(
        cfg.mode == "egpd"
        and cfg.reward_mode == "evidence_fallback"
        and cfg.decouple_fallback_gspo
    )
    if cfg.mode == "egpd" and cfg.reward_mode == "evidence_fallback":
        # When decoupling binary and fallback pools, compute unit-scale fallback advantages here
        # and apply the exact pool weight during per-trajectory loss accumulation (no double-scaling).
        adv_fb_scale = (1.0 if cfg.fallback_gspo_scale > 0.0 else 0.0) if use_decoupled_fb else cfg.fallback_gspo_scale
        advantages, active_mask, binary_mask, fallback_mask = compute_hybrid_gspo_advantages(
            binary_rewards=gspo_rewards,
            fallback_scores=fallback_scores,
            group_ids=group_ids,
            eps=cfg.adv_eps,
            std_floor=cfg.adv_std_floor,
            fallback_scale=adv_fb_scale,
        )
    else:
        advantages, active_mask = compute_gspo_advantages(
            gspo_rewards, group_ids, eps=cfg.adv_eps, std_floor=cfg.adv_std_floor
        )
        binary_mask = active_mask
        fallback_mask = torch.zeros_like(active_mask)

    active_gspo_count = float(active_mask.float().sum().item())
    binary_gspo_count = float(binary_mask.float().sum().item())
    fallback_gspo_count = float(fallback_mask.float().sum().item())
    active_gspo_frac = float(active_mask.float().mean().item())
    binary_gspo_frac = float(binary_mask.float().mean().item())
    fallback_gspo_frac = float(fallback_mask.float().mean().item())
    if use_decoupled_fb:
        if binary_gspo_count > 0.0:
            eff_fb_weight = cfg.fallback_gspo_scale_pure_rl if lam <= 0.0 else cfg.fallback_gspo_scale_with_binary
        else:
            eff_fb_weight = cfg.fallback_gspo_scale
    else:
        eff_fb_weight = cfg.fallback_gspo_scale

    B = input_ids.size(0)
    # Count trajectories with at least one valid distill token for exact batch mean
    if lam > 0.0 and logp_teacher is not None:
        distill_skip = skip_mask.clone() if cfg.mask_invalid_or_truncated_turns else torch.zeros_like(skip_mask)
        if teacher_valid_mask is not None:
            # Never distill on tokens unscored by the teacher (e.g. left-truncated beyond max_seq_len)
            distill_skip = torch.maximum(distill_skip, (~teacher_valid_mask).long())
        eff_mask = asst_mask.float() * (1.0 - guess_mask.float()) if (cfg.mode == "egpd" and cfg.mask_guess_turns) else asst_mask.float()
        eff_mask = eff_mask * (1.0 - distill_skip.float())
        distill_denom = max(float((eff_mask.sum(dim=-1) > 0).float().sum().item()), 1.0)
    else:
        distill_skip = None
        distill_denom = 1.0

    gspo_loss_acc = 0.0
    distill_loss_acc = 0.0
    total_loss_acc = 0.0
    active_distill_tokens = 0
    masked_guess_tokens = 0
    masked_invalid_tokens = 0
    kl_sum = 0.0
    tis_sum = 0.0
    asst_tok_total = 0.0
    any_backward = False

    # Adaptive per-trajectory gradient checkpointing on >=70GB GPUs (e.g. A100-80GB / H100 / RTX PRO 6000):
    # Skip recomputation on normal-length trajectories (<=11k tok, ~35-52 GB peak) and auto-enable
    # on very long trajectories (>11k tok) or if CUDA OOM ever triggers.
    gc_target = model.get_base_model() if hasattr(model, "get_base_model") else model
    can_toggle_gc = (
        hasattr(gc_target, "gradient_checkpointing_disable")
        and hasattr(gc_target, "gradient_checkpointing_enable")
    )
    orig_gc_enabled = bool(getattr(gc_target, "is_gradient_checkpointing", False))
    allow_adaptive_gc = (
        can_toggle_gc
        and orig_gc_enabled
        and cfg.adaptive_grad_ckpt_max_len > 0
        and device.type == "cuda"
        and torch.cuda.get_device_properties(device).total_memory >= 70 * 1024**3
    )

    def _set_gc(enable: bool) -> None:
        if not can_toggle_gc:
            return
        if enable:
            gc_target.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        else:
            gc_target.gradient_checkpointing_disable()

    try:
      for i in range(B):
        # Trim trailing padding for trajectory i to save compute & VRAM
        seq_len_i = min(len(trajs[i].flatten_student_tokens()[0]), cfg.max_seq_len)
        ids_i = input_ids[i : i + 1, :seq_len_i]
        mask_i = asst_mask[i : i + 1, :seq_len_i]
        old_i = logp_old[i : i + 1, :seq_len_i]
        guess_i = guess_mask[i : i + 1, :seq_len_i]
        skip_i = skip_mask[i : i + 1, :seq_len_i]
        tw_i = token_weights_mat[i : i + 1, :seq_len_i] if token_weights_mat is not None else None
        rew_i = distill_rewards[i : i + 1]

        use_gc_i = (not allow_adaptive_gc) or (seq_len_i > cfg.adaptive_grad_ckpt_max_len)
        if allow_adaptive_gc:
            _set_gc(use_gc_i)

        def _run_traj_fwd_bwd() -> tuple[float, float, float, int, int, int, float, float, float, bool]:
            out = model(input_ids=ids_i, use_cache=False)
            lp_i = gathered_logprobs_from_logits(out.logits, ids_i)

            loss_i = (lp_i * 0.0).sum()
            g_acc_i = 0.0
            d_acc_i = 0.0
            act_toks_i = 0
            m_guess_i = 0
            m_inv_i = 0

            if active_mask[i].item() and active_gspo_count > 0.0:
                g_loss_i, _ = compute_gspo_loss(
                    logp_new=lp_i,
                    logp_old=old_i,
                    asst_mask=mask_i,
                    advantages=advantages[i : i + 1],
                    active_mask=active_mask[i : i + 1],
                    clip_eps=cfg.gspo_clip_eps,
                    tis_clip=cfg.tis_clip,
                    clip_eps_high=cfg.gspo_clip_eps_high,
                )
                if use_decoupled_fb:
                    if binary_mask[i].item() and binary_gspo_count > 0.0:
                        scaled_g = g_loss_i / binary_gspo_count
                    elif fallback_mask[i].item() and fallback_gspo_count > 0.0:
                        scaled_g = (eff_fb_weight * g_loss_i) / fallback_gspo_count
                    else:
                        scaled_g = g_loss_i * 0.0
                else:
                    scaled_g = g_loss_i / active_gspo_count
                loss_i = loss_i + scaled_g
                g_acc_i = float(scaled_g.detach().item())

            if lam > 0.0 and logp_teacher is not None:
                t_i = logp_teacher[i : i + 1, :seq_len_i]
                d_skip_i = distill_skip[i : i + 1, :seq_len_i] if distill_skip is not None else None
                if cfg.mask_invalid_or_truncated_turns:
                    g_keep = (1.0 - guess_i.float()) if (cfg.mode == "egpd" and cfg.mask_guess_turns) else torch.ones_like(mask_i, dtype=torch.float32)
                    m_inv_i = int((mask_i.float() * g_keep * skip_i.float()).sum().item())
                d_loss_i, act_toks_i, m_guess_i = compute_egpd_distill_loss(
                    logp_new=lp_i,
                    logp_old=old_i,
                    logp_teacher=t_i,
                    asst_mask=mask_i,
                    guess_mask=guess_i,
                    rewards=rew_i,
                    beta_success=cfg.beta_success,
                    delta_clip=cfg.delta_clip,
                    tis_clip=cfg.tis_clip,
                    mask_guess_turns=(cfg.mode == "egpd" and cfg.mask_guess_turns),
                    skip_mask=d_skip_i,
                    neg_adv_scale=(cfg.neg_adv_scale if cfg.mode == "egpd" else 1.0),
                    opdvr_sign_gate=(cfg.opdvr_sign_gate if cfg.mode == "egpd" else False),
                    token_weights=tw_i,
                )
                if act_toks_i > 0:
                    scaled_d = d_loss_i / distill_denom
                    loss_i = loss_i + lam * scaled_d
                    d_acc_i = float(scaled_d.detach().item())

            tot_acc_i = float(loss_i.detach().item())
            with torch.no_grad():
                mf = mask_i.float()
                cnt_i = float(mf.sum().item())
                kl_i = float(((old_i - lp_i) * mf).sum().item())
                ratios = torch.exp((lp_i - old_i).clamp(-10.0, 10.0))
                tis_i = float((torch.clamp(ratios, max=cfg.tis_clip) * mf).sum().item())

            has_grad_signal_i = bool(active_mask[i].item() and active_gspo_count > 0.0) or bool(
                lam > 0.0 and logp_teacher is not None and act_toks_i > 0
            )
            did_bwd = False
            if loss_i.requires_grad and has_grad_signal_i:
                loss_i.backward()
                did_bwd = True

            del out, lp_i, loss_i
            return g_acc_i, d_acc_i, tot_acc_i, act_toks_i, m_guess_i, m_inv_i, cnt_i, kl_i, tis_i, did_bwd

        oom_retry = False
        try:
            g_acc_i, d_acc_i, tot_acc_i, act_toks_i, m_guess_i, m_inv_i, cnt_i, kl_i, tis_i, did_bwd = _run_traj_fwd_bwd()
        except torch.cuda.OutOfMemoryError:
            if not use_gc_i and can_toggle_gc:
                oom_retry = True
            else:
                raise
        if oom_retry:
            # Retry OUTSIDE except so Python releases the failed traceback frame & autograd graph first!
            gc.collect()
            torch.cuda.empty_cache()
            _set_gc(True)
            g_acc_i, d_acc_i, tot_acc_i, act_toks_i, m_guess_i, m_inv_i, cnt_i, kl_i, tis_i, did_bwd = _run_traj_fwd_bwd()

        gspo_loss_acc += g_acc_i
        distill_loss_acc += d_acc_i
        total_loss_acc += tot_acc_i
        active_distill_tokens += act_toks_i
        masked_guess_tokens += m_guess_i
        masked_invalid_tokens += m_inv_i
        asst_tok_total += cnt_i
        kl_sum += kl_i
        tis_sum += tis_i
        if did_bwd:
            any_backward = True
    finally:
        if allow_adaptive_gc:
            _set_gc(orig_gc_enabled)

    if any_backward:
        torch.nn.utils.clip_grad_norm_(model.parameters(), cfg.max_grad_norm)
        optimizer.step()

    denom_tok = max(asst_tok_total, 1.0)
    rollout_kl = kl_sum / denom_tok
    mean_tis_ratio = tis_sum / denom_tok

    pass_rate = float(rewards.mean().item())
    guess_rate = sum(1 for tr in trajs if tr.metrics.get("trajectory_has_guess")) / max(len(trajs), 1)
    ev_cov = sum(float(tr.metrics.get("evidence_coverage", 0.0)) for tr in trajs) / max(len(trajs), 1)
    unj_succ = sum(1 for tr in trajs if tr.metrics.get("unjustified_success")) / max(len(trajs), 1)

    total_turns = sum(len(tr.turns) for tr in trajs)
    total_asst_toks = sum(len(t.assistant_token_ids) for tr in trajs for t in tr.turns)
    empty_cmd_turns = sum(1 for tr in trajs for t in tr.turns if not t.has_valid_cmd)
    trunc_turns = sum(1 for tr in trajs for t in tr.turns if t.is_truncated)
    t0_trunc = sum(1 for tr in trajs if tr.turns and tr.turns[0].is_truncated)

    return {
        "step": step,
        "mode": cfg.mode,
        "lambda": round(lam, 4),
        "total_loss": round(total_loss_acc, 5),
        "gspo_loss": round(gspo_loss_acc, 5),
        "distill_loss": round(distill_loss_acc, 5),
        "rollout_kl": round(rollout_kl, 5),
        "mean_tis_ratio": round(mean_tis_ratio, 4),
        "active_gspo_frac": round(active_gspo_frac, 3),
        "binary_gspo_frac": round(binary_gspo_frac, 3),
        "fallback_gspo_frac": round(fallback_gspo_frac, 3),
        "eff_fallback_weight": round(eff_fb_weight, 3),
        "mean_fallback_score": round(float(fallback_scores.mean().item()), 4),
        "active_distill_tokens": active_distill_tokens,
        "masked_guess_tokens": masked_guess_tokens,
        "masked_invalid_tokens": masked_invalid_tokens,
        "teacher_passes": total_teacher_passes,
        "teacher_sec": teacher_sec,
        "pass_rate": round(pass_rate, 3),
        "guess_rate": round(guess_rate, 3),
        "evidence_coverage": round(ev_cov, 3),
        "unjustified_success": round(unj_succ, 3),
        "avg_tok_per_turn": round(total_asst_toks / max(total_turns, 1), 1),
        "empty_cmd_rate": round(empty_cmd_turns / max(total_turns, 1), 3),
        "trunc_rate": round(trunc_turns / max(total_turns, 1), 3),
        "t0_trunc_rate": round(t0_trunc / max(len(trajs), 1), 3),
        "skipped_noop_step": 0 if any_backward else 1,
        "step_sec": round(time.time() - t0, 2),
    }


def run_dry_run(cfg: TrainConfig) -> None:
    """Synthetic CPU smoke test verifying the entire EGPD/GSPO/OPSD/PSP training loop."""
    from tests.test_trainer_losses import _DummyCausalLM

    torch.manual_seed(cfg.seed)
    device = torch.device("cpu")
    model = _DummyCausalLM(vocab_size=64, hidden=32).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3)

    def fake_prompt(sys_t: str, ctx: str, usr_t: str) -> list[int]:
        return [1, 2, 3, 4] if not ctx else [1, 2, 3, 4, 20, 21]

    trajs = [
        RolloutTrajectory(
            task_id="demo_task",
            stack="fastapi_sqlite",
            group_id="s0_demo_task",
            rollout_idx=i,
            prompt_token_ids=[1, 2, 3, 4],
            system_text="sys",
            user_text="usr",
            turns=[
                TokenTurn(0, [5, 6, 7], [-2.0, -2.0, -2.0], [8, 9], teacher_context="L1", is_guess_turn=(i == 0)),
                TokenTurn(1, [10, 11], [-2.0, -2.0], [], teacher_context="L3", is_guess_turn=False),
            ],
            reward=1.0 if i == 3 else 0.0,
            passed=(i == 3),
            metrics={"trajectory_has_guess": i == 0, "evidence_coverage": 1.0 if i > 0 else 0.0, "unjustified_success": False},
        )
        for i in range(4)
    ]

    for step in range(3):
        stats = train_step_on_trajectories(
            model=model,
            tokenizer=None,
            optimizer=optimizer,
            trajs=trajs,
            step=step,
            cfg=cfg,
            device=device,
            prompt_builder=fake_prompt,
        )
        print(json.dumps(stats), flush=True)


def init_wandb(cfg: TrainConfig) -> Any:
    """Initialize W&B logging with graceful auto offline fallback if no API key is present."""
    if cfg.wandb_mode == "disabled":
        return None
    try:
        import wandb
    except ImportError:
        print("[wandb] package not installed; skipping W&B logging.", flush=True)
        return None

    mode = cfg.wandb_mode
    if mode == "auto":
        has_key = bool(os.environ.get("WANDB_API_KEY")) or (Path.home() / ".netrc").exists()
        mode = "online" if has_key else "offline"

    run_name = cfg.wandb_run_name or f"{cfg.mode}_{Path(cfg.output_dir).name}"
    init_kwargs: dict[str, Any] = {
        "project": cfg.wandb_project,
        "name": run_name,
        "mode": mode,
        "dir": str(Path(cfg.output_dir)),
    }
    resuming = bool(cfg.wandb_run_id)
    forking = bool(cfg.wandb_fork_from) and not resuming
    if resuming:
        init_kwargs["id"] = cfg.wandb_run_id
        init_kwargs["resume"] = cfg.wandb_resume or "allow"
    elif forking:
        init_kwargs["fork_from"] = cfg.wandb_fork_from
        init_kwargs["config"] = asdict(cfg)
    else:
        init_kwargs["config"] = asdict(cfg)

    try:
        run = wandb.init(**init_kwargs)
    except Exception as exc:
        if forking:
            print(f"[wandb] Warning: fork_from={cfg.wandb_fork_from!r} unsupported ({exc}); falling back to fresh run.", flush=True)
            init_kwargs.pop("fork_from", None)
            os.environ.pop("WANDB_FORK_FROM", None)
            run = wandb.init(**init_kwargs)
        else:
            raise
    if resuming and run is not None:
        try:
            run.config.update(asdict(cfg), allow_val_change=True)
        except Exception as exc:
            print(f"[wandb] Warning: could not update config on resumed run: {exc}", flush=True)
    print(
        f"[wandb] initialized (mode={mode}, project={cfg.wandb_project}, "
        f"run={run_name}, id={getattr(run, 'id', None)}, resume={init_kwargs.get('resume')}, "
        f"fork_from={init_kwargs.get('fork_from')})",
        flush=True,
    )
    return run


def log_wandb_step(run: Any, stats: dict[str, Any]) -> None:
    if run is None:
        return
    run.log(
        {
            "train/total_loss": stats["total_loss"],
            "train/gspo_loss": stats["gspo_loss"],
            "train/distill_loss": stats["distill_loss"],
            "train/lambda": stats["lambda"],
            "train/rollout_kl": stats["rollout_kl"],
            "train/mean_tis_ratio": stats["mean_tis_ratio"],
            "train/active_gspo_frac": stats["active_gspo_frac"],
            "train/binary_gspo_frac": stats.get("binary_gspo_frac", stats["active_gspo_frac"]),
            "train/fallback_gspo_frac": stats.get("fallback_gspo_frac", 0.0),
            "train/eff_fallback_weight": stats.get("eff_fallback_weight", 0.0),
            "train/mean_fallback_score": stats.get("mean_fallback_score", 0.0),
            "train/active_distill_tokens": stats["active_distill_tokens"],
            "train/masked_guess_tokens": stats["masked_guess_tokens"],
            "train/masked_invalid_tokens": stats.get("masked_invalid_tokens", 0),
            "train/lr": stats.get("lr", 0.0),
            "process/pass_rate": stats["pass_rate"],
            "process/easy_pass_rate": stats.get("easy_pass_rate", 0.0),
            "process/hard_pass_rate": stats.get("hard_pass_rate", 0.0),
            "process/guess_rate": stats["guess_rate"],
            "process/evidence_coverage": stats["evidence_coverage"],
            "process/unjustified_success": stats["unjustified_success"],
            "process/empty_cmd_rate": stats.get("empty_cmd_rate", 0.0),
            "process/trunc_rate": stats.get("trunc_rate", 0.0),
            "process/t0_trunc_rate": stats.get("t0_trunc_rate", 0.0),
            "process/avg_tok_per_turn": stats.get("avg_tok_per_turn", 0.0),
            "perf/teacher_passes": stats["teacher_passes"],
            "perf/teacher_sec": stats["teacher_sec"],
            "perf/step_sec": stats["step_sec"],
            "perf/rollout_sec": stats.get("rollout_sec", 0.0),
            "perf/total_step_wall_sec": stats.get("total_step_wall_sec", 0.0),
            "perf/peak_vram_gb": stats.get("peak_vram_gb", 0.0),
        },
        step=stats["step"],
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="OpsSmith-EG RLVR / EGPD Single-GPU Trainer")
    parser.add_argument("--mode", choices=["gspo", "opsd", "psp", "egpd"], default="egpd")
    parser.add_argument("--model", default="Qwen/Qwen3-4B")
    parser.add_argument("--vllm-url", default="http://127.0.0.1:8000/v1")
    parser.add_argument("--tasks-dir", default="tasks_300")
    parser.add_argument("--splits-file", default="tasks_300/splits.json")
    parser.add_argument("--split", default="train")
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--tasks-per-step", type=int, default=4)
    parser.add_argument("--group-size", type=int, default=4)
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lr", type=float, default=2e-5)
    parser.add_argument("--lambda-init", type=float, default=0.5)
    parser.add_argument("--output-dir", default="results/train_run")
    parser.add_argument("--wandb-project", default="opssmith-eg")
    parser.add_argument("--wandb-name", default=None)
    parser.add_argument("--wandb-mode", choices=["auto", "online", "offline", "disabled"], default="auto")
    parser.add_argument("--dry-run", action="store_true", help="Run synthetic CPU smoke test")
    args = parser.parse_args()

    cfg = TrainConfig(
        mode=args.mode,
        model_name=args.model,
        vllm_url=args.vllm_url,
        tasks_dir=args.tasks_dir,
        splits_file=args.splits_file,
        split_name=args.split,
        total_steps=args.steps,
        tasks_per_step=args.tasks_per_step,
        group_size=args.group_size,
        max_turns=args.max_turns,
        rollout_workers=args.workers,
        lora_r=args.lora_r,
        lora_alpha=args.lora_r * 2,
        lr=args.lr,
        lambda_init=args.lambda_init,
        output_dir=args.output_dir,
        wandb_project=args.wandb_project,
        wandb_run_name=args.wandb_name,
        wandb_mode=args.wandb_mode,
    )

    if args.dry_run:
        run_dry_run(cfg)
        return

    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from trainer.rollout import collect_step_rollouts

    out_dir = Path(cfg.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "metrics.jsonl"
    wb_run = init_wandb(cfg)

    rng = random.Random(cfg.seed)
    task_dirs = load_task_dirs(cfg.tasks_dir, cfg.splits_file, cfg.split_name)
    if not task_dirs:
        raise SystemExit(f"No tasks found in {cfg.tasks_dir} (split={cfg.split_name})")

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    tokenizer = AutoTokenizer.from_pretrained(cfg.model_name)
    base = AutoModelForCausalLM.from_pretrained(
        cfg.model_name,
        torch_dtype=torch.bfloat16 if device.type == "cuda" else torch.float32,
        device_map="auto" if device.type == "cuda" else None,
        attn_implementation="sdpa",
    )
    base.config.use_cache = False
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

    psp_history: dict[str, list[float]] = defaultdict(list)

    for step in range(cfg.total_steps):
        batch_tasks = rng.sample(task_dirs, k=min(cfg.tasks_per_step, len(task_dirs)))
        psp_rates = {k: sum(v[-8:]) / len(v[-8:]) for k, v in psp_history.items() if v}

        trajs = collect_step_rollouts(
            task_dirs=batch_tasks,
            step=step,
            cfg=cfg,
            tokenizer=tokenizer,
            psp_pass_rates=psp_rates,
        )
        for tr in trajs:
            psp_history[tr.task_id].append(tr.reward)

        save_trajectories_jsonl(trajs, out_dir / f"step_{step:04d}_trajs.jsonl")
        stats = train_step_on_trajectories(
            model=model,
            tokenizer=tokenizer,
            optimizer=optimizer,
            trajs=trajs,
            step=step,
            cfg=cfg,
            device=device,
        )
        with log_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(stats) + "\n")
        log_wandb_step(wb_run, stats)
        print(json.dumps(stats), flush=True)

        if (step + 1) % cfg.save_every == 0 or step == cfg.total_steps - 1:
            ckpt = out_dir / f"ckpt_step_{step:04d}"
            model.save_pretrained(ckpt)


if __name__ == "__main__":
    main()
