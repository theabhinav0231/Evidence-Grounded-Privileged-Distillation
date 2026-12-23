"""Core RLVR losses: GSPO (sparse sequence-level) + EGPD (evidence-gated reverse-KL) + TIS."""

from __future__ import annotations

from dataclasses import dataclass
import torch


@dataclass
class LossBreakdown:
    total_loss: torch.Tensor
    gspo_loss: float
    distill_loss: float
    rollout_kl: float
    mean_tis_ratio: float
    active_gspo_frac: float
    active_distill_tokens: int
    masked_guess_tokens: int


def compute_gspo_advantages(
    rewards: torch.Tensor,
    group_ids: list[str],
    eps: float = 1e-6,
    std_floor: float = 0.0,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Compute group-normalized advantages; zero-variance groups get advantage=0 and active=False.

    Args:
        rewards: [B] float tensor
        group_ids: length-B list identifying each task's rollout group
        std_floor: optional Dr.GRPO std floor (e.g. 0.25) to prevent 1/G outlier gradient spikes
    Returns:
        advantages: [B] normalized outcome advantage
        active_mask: [B] bool tensor (False for zero-variance groups)
    """
    advantages = torch.zeros_like(rewards)
    active_mask = torch.zeros(len(group_ids), dtype=torch.bool, device=rewards.device)

    groups: dict[str, list[int]] = {}
    for idx, gid in enumerate(group_ids):
        groups.setdefault(gid, []).append(idx)

    for indices in groups.values():
        idx_t = torch.tensor(indices, dtype=torch.long, device=rewards.device)
        g_rew = rewards[idx_t]
        std = g_rew.std(unbiased=False)
        if std.item() < 1e-6:
            # Dynamic sampling: drop zero-variance groups (all pass or all fail)
            continue
        mean = g_rew.mean()
        denom = max(std.item(), std_floor) + eps
        advantages[idx_t] = (g_rew - mean) / denom
        active_mask[idx_t] = True

    return advantages, active_mask


def compute_hybrid_gspo_advantages(
    binary_rewards: torch.Tensor,
    fallback_scores: torch.Tensor,
    group_ids: list[str],
    eps: float = 1e-6,
    std_floor: float = 0.25,
    fallback_scale: float = 0.5,
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    """Pass-dominant hybrid GSPO advantages with verified evidence-progress fallback.

    - Whenever a group has ANY mixed binary pass/fail outcomes (std(binary_rewards) > 0),
      uses 100% PURE binary outcome rewards (zero reward-shaping interference).
    - ONLY when a group is an all-fail 0/G group (which would otherwise yield 0 gradient),
      activates verified evidence-progress + format-hygiene fallback scores scaled by
      `fallback_scale` (< 1.0) so passing groups always dominate.
    - All-pass G/G groups stay inactive (zero variance).
    """
    advantages = torch.zeros_like(binary_rewards)
    active_mask = torch.zeros(len(group_ids), dtype=torch.bool, device=binary_rewards.device)
    binary_mask = torch.zeros(len(group_ids), dtype=torch.bool, device=binary_rewards.device)
    fallback_mask = torch.zeros(len(group_ids), dtype=torch.bool, device=binary_rewards.device)

    groups: dict[str, list[int]] = {}
    for idx, gid in enumerate(group_ids):
        groups.setdefault(gid, []).append(idx)

    for indices in groups.values():
        idx_t = torch.tensor(indices, dtype=torch.long, device=binary_rewards.device)
        g_bin = binary_rewards[idx_t]
        bin_std = g_bin.std(unbiased=False)
        if bin_std.item() >= 1e-6:
            mean = g_bin.mean()
            denom = max(bin_std.item(), std_floor) + eps
            advantages[idx_t] = (g_bin - mean) / denom
            active_mask[idx_t] = True
            binary_mask[idx_t] = True
        elif g_bin.max().item() < 0.5 and fallback_scale > 0.0:
            # All-fail 0/G group: use causal evidence-progress + overlong-discipline fallback
            g_fb = fallback_scores[idx_t]
            fb_std = g_fb.std(unbiased=False)
            if fb_std.item() >= 1e-4:
                mean = g_fb.mean()
                denom = max(fb_std.item(), 0.10) + eps
                advantages[idx_t] = fallback_scale * ((g_fb - mean) / denom)
                active_mask[idx_t] = True
                fallback_mask[idx_t] = True

    return advantages, active_mask, binary_mask, fallback_mask


def compute_gspo_loss(
    logp_new: torch.Tensor,
    logp_old: torch.Tensor,
    asst_mask: torch.Tensor,
    advantages: torch.Tensor,
    active_mask: torch.Tensor,
    clip_eps: float = 0.2,
    tis_clip: float = 2.0,
    clip_eps_high: float | None = None,
) -> tuple[torch.Tensor, float]:
    """Sequence-level GSPO surrogate loss with DAPO Clip-Higher and TIS stability guard.

    Shapes:
        logp_new, logp_old, asst_mask: [B, T] (aligned on predicted tokens)
        advantages: [B]
        active_mask: [B] bool
    """
    mask_f = asst_mask.float()
    tok_counts = mask_f.sum(dim=-1).clamp(min=1.0)  # [B]

    # Length-normalized sequence log-ratio: (1 / |tau_asst|) * sum(log pi_new - log pi_old)
    log_ratio_tok = (logp_new - logp_old) * mask_f
    seq_log_ratio = log_ratio_tok.sum(dim=-1) / tok_counts
    # Clamp exponent to avoid overflow on extreme divergence
    seq_ratio = torch.exp(seq_log_ratio.clamp(-10.0, 10.0))
    hi_eps = clip_eps_high if clip_eps_high is not None else clip_eps
    seq_ratio_clipped = torch.clamp(seq_ratio, 1.0 - clip_eps, 1.0 + hi_eps)

    # PPO/GSPO pessimistic surrogate
    surr1 = seq_ratio * advantages
    surr2 = seq_ratio_clipped * advantages
    per_seq_obj = torch.minimum(surr1, surr2)

    # TIS cap on sequence ratio (prevents rollout/trainer mismatch blowup)
    tis_weight = torch.clamp(seq_ratio.detach(), max=tis_clip) / seq_ratio.detach().clamp(min=1e-8)
    per_seq_loss = -(per_seq_obj * tis_weight)

    active_f = active_mask.float()
    active_count = active_f.sum()
    if active_count.item() < 1.0:
        return (logp_new * 0.0).sum(), 0.0

    loss = (per_seq_loss * active_f).sum() / active_count
    return loss, float(active_f.mean().item())


def compute_egpd_distill_loss(
    logp_new: torch.Tensor,
    logp_old: torch.Tensor,
    logp_teacher: torch.Tensor,
    asst_mask: torch.Tensor,
    guess_mask: torch.Tensor,
    rewards: torch.Tensor,
    beta_success: float = 0.2,
    delta_clip: float = 2.0,
    tis_clip: float = 2.0,
    mask_guess_turns: bool = True,
    skip_mask: torch.Tensor | None = None,
    neg_adv_scale: float = 1.0,
    opdvr_sign_gate: bool = False,
    token_weights: torch.Tensor | None = None,
) -> tuple[torch.Tensor, int, int]:
    """Evidence-Gated Privileged Distillation (EGPD v2) per-token reverse-KL surrogate.

    Upgrades over v1:
      - SDAR-style asymmetric negative attenuation (`neg_adv_scale < 1.0`): teacher-endorsed
        positive tokens receive full reinforcement while negative style disagreements are
        softly attenuated to prevent thinking/policy distortion.
      - OPDVR outcome-consistent sign gating (`opdvr_sign_gate=True`): passing trajectories
        (`R >= 0.5`) never receive negative teacher penalties (`adv_d >= 0`).
      - Optional `token_weights` emphasizing post-</think> action tokens (`<bash>/<done/>`).
    """
    mask_f = asst_mask.float()
    if mask_guess_turns:
        valid_mask = mask_f * (1.0 - guess_mask.float())
        masked_guess_tokens = int((mask_f * guess_mask.float()).sum().item())
    else:
        valid_mask = mask_f
        masked_guess_tokens = 0
    if skip_mask is not None:
        valid_mask = valid_mask * (1.0 - skip_mask.float())

    active_tokens = int(valid_mask.sum().item())
    if active_tokens == 0:
        return (logp_new * 0.0).sum(), 0, masked_guess_tokens

    # Stop-gradient local reverse-KL advantage with SDAR + OPDVR gating
    with torch.no_grad():
        adv_d = torch.clamp(logp_teacher - logp_old, -delta_clip, delta_clip)
        if neg_adv_scale < 1.0:
            adv_d = torch.where(adv_d < 0.0, adv_d * neg_adv_scale, adv_d)
        if opdvr_sign_gate:
            is_success = (rewards >= 0.5).unsqueeze(-1)
            adv_d = torch.where(is_success, torch.clamp(adv_d, min=0.0), adv_d)
        # Outcome-aware trajectory weight w(tau): [B, 1]
        w_tau = torch.where(
            rewards >= 0.5,
            torch.full_like(rewards, beta_success),
            torch.ones_like(rewards),
        ).unsqueeze(-1)

    # TIS-clipped token importance ratio
    tok_ratio = torch.exp((logp_new - logp_old).clamp(-10.0, 10.0))
    # Differentiable up to tis_clip; stop-gradient clamp above tis_clip
    rho_bar = torch.clamp(tok_ratio, max=tis_clip)

    eff_weights = valid_mask if token_weights is None else (valid_mask * token_weights.float())
    # Per-trajectory weighted mean over active assistant tokens, then batch mean
    weight_sums = eff_weights.sum(dim=-1).clamp(min=1e-6)
    has_toks = (eff_weights.sum(dim=-1) > 0).float()
    per_seq = -(w_tau * rho_bar * adv_d * eff_weights).sum(dim=-1) / weight_sums
    loss = (per_seq * has_toks).sum() / has_toks.sum().clamp(min=1.0)
    return loss, active_tokens, masked_guess_tokens


def compute_combined_loss(
    logp_new: torch.Tensor,
    logp_old: torch.Tensor,
    logp_teacher: torch.Tensor | None,
    asst_mask: torch.Tensor,
    guess_mask: torch.Tensor,
    rewards: torch.Tensor,
    group_ids: list[str],
    lambda_weight: float,
    gspo_clip_eps: float = 0.2,
    tis_clip: float = 2.0,
    beta_success: float = 0.2,
    delta_clip: float = 2.0,
    mask_guess_turns: bool = True,
) -> LossBreakdown:
    """Combine sparse GSPO outcome loss and annealed EGPD distillation loss."""
    advantages, active_mask = compute_gspo_advantages(rewards, group_ids)
    gspo_loss, active_gspo_frac = compute_gspo_loss(
        logp_new=logp_new,
        logp_old=logp_old,
        asst_mask=asst_mask,
        advantages=advantages,
        active_mask=active_mask,
        clip_eps=gspo_clip_eps,
        tis_clip=tis_clip,
    )

    if lambda_weight > 0.0 and logp_teacher is not None:
        distill_loss, active_distill_tokens, masked_guess_tokens = compute_egpd_distill_loss(
            logp_new=logp_new,
            logp_old=logp_old,
            logp_teacher=logp_teacher,
            asst_mask=asst_mask,
            guess_mask=guess_mask,
            rewards=rewards,
            beta_success=beta_success,
            delta_clip=delta_clip,
            tis_clip=tis_clip,
            mask_guess_turns=mask_guess_turns,
        )
        total_loss = gspo_loss + lambda_weight * distill_loss
        distill_val = float(distill_loss.detach().item())
    else:
        total_loss = gspo_loss
        distill_val = 0.0
        active_distill_tokens = 0
        masked_guess_tokens = 0

    with torch.no_grad():
        mask_f = asst_mask.float()
        denom = mask_f.sum().clamp(min=1.0)
        # Approximate rollout-vs-trainer KL: E[logp_old - logp_new] over assistant tokens
        rollout_kl = float(((logp_old - logp_new) * mask_f).sum().item() / denom.item())
        ratios = torch.exp((logp_new - logp_old).clamp(-10.0, 10.0))
        mean_tis = float((torch.clamp(ratios, max=tis_clip) * mask_f).sum().item() / denom.item())

    return LossBreakdown(
        total_loss=total_loss,
        gspo_loss=float(gspo_loss.detach().item()),
        distill_loss=distill_val,
        rollout_kl=rollout_kl,
        mean_tis_ratio=mean_tis,
        active_gspo_frac=active_gspo_frac,
        active_distill_tokens=active_distill_tokens,
        masked_guess_tokens=masked_guess_tokens,
    )
