"""Context-grouped forward-only teacher logprob scorer for EGPD and ungated OPSD.

Per PLAN.md §3.3:
  - Teacher context c_t is placed in the system prompt (never mid-trajectory).
  - Turns sharing identical c_t are grouped so at most |F| + 1 <= 4 forward-only
    prefill passes are executed per trajectory (no backward pass, no KV-cache
    assumptions across distinct c_t).
  - Assistant token IDs are NEVER re-tokenized from text: we replace only the
    initial system+user prefix tokens with the teacher-prefixed prompt tokens
    and append the exact rollout assistant + observation token IDs.
"""

from __future__ import annotations

from typing import Callable
import torch
import torch.nn.functional as F

from .trajectory import RolloutTrajectory


def gathered_logprobs_from_logits(
    logits: torch.Tensor,
    input_ids: torch.Tensor,
    chunk_size: int = 1024,
) -> torch.Tensor:
    """Compute per-token log P(x_i | x_<i) aligned to input_ids positions [1..L-1].

    Chunks `log_softmax` along the sequence dimension so long sequences (16k-20k tokens
    with Qwen3's 151,936 vocab) use ~1.2 GB peak instead of ~20-25 GB for full fp32 cast.
    Mathematically identical to unchunked fp32 log_softmax.

    Args:
        logits: [1, L, V] or [B, L, V]
        input_ids: [1, L] or [B, L]
        chunk_size: tokens per log_softmax chunk
    Returns:
        logprobs: [B, L] where position 0 is 0.0 and position i is log P(input_ids[:, i] | <i).
    """
    shift_logits = logits[:, :-1, :]
    shift_labels = input_ids[:, 1:]
    seq_len = shift_logits.size(1)
    if seq_len <= chunk_size:
        log_probs = F.log_softmax(shift_logits.float(), dim=-1)
        gathered = torch.gather(log_probs, dim=-1, index=shift_labels.unsqueeze(-1)).squeeze(-1)
    else:
        parts = []
        for start in range(0, seq_len, chunk_size):
            end = min(start + chunk_size, seq_len)
            lp_chunk = F.log_softmax(shift_logits[:, start:end, :].float(), dim=-1)
            lbl_chunk = shift_labels[:, start:end].unsqueeze(-1)
            parts.append(torch.gather(lp_chunk, dim=-1, index=lbl_chunk).squeeze(-1))
        gathered = torch.cat(parts, dim=-1)
    zeros = torch.zeros((input_ids.size(0), 1), dtype=gathered.dtype, device=gathered.device)
    return torch.cat([zeros, gathered], dim=-1)


def build_teacher_prompt_ids(
    tokenizer: Any,
    base_system_text: str,
    teacher_context: str,
    user_text: str,
    enable_thinking: bool = True,
) -> list[int]:
    """Render system(+teacher_context) + user prompt into token IDs using the chat template."""
    sys_content = base_system_text
    if teacher_context:
        sys_content = f"{base_system_text}\n\n{teacher_context}"
    messages = [
        {"role": "system", "content": sys_content},
        {"role": "user", "content": user_text},
    ]
    try:
        ids = tokenizer.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=True,
            enable_thinking=enable_thinking,
        )
    except TypeError:
        ids = tokenizer.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=True,
        )
    if hasattr(ids, "input_ids"):
        ids = ids.input_ids
    elif isinstance(ids, dict) and "input_ids" in ids:
        ids = ids["input_ids"]
    if hasattr(ids, "tolist"):
        ids = ids.tolist()
    if isinstance(ids, list) and ids and isinstance(ids[0], list):
        ids = ids[0]
    return [int(x) for x in ids]


@torch.no_grad()
def score_trajectory_teacher_logprobs(
    model: torch.nn.Module,
    tokenizer: Any,
    traj: RolloutTrajectory,
    device: torch.device,
    max_seq_len: int = 8192,
    enable_thinking: bool = True,
    prompt_builder: Callable[[str, str, str], list[int]] | None = None,
    return_valid_mask: bool = False,
) -> tuple[torch.Tensor, int] | tuple[torch.Tensor, torch.Tensor, int]:
    """Compute teacher logprobs aligned 1:1 with `traj.flatten_student_tokens()`.

    Returns:
        teacher_logprobs: [L_student] float32 tensor on `device` (0.0 on non-assistant positions)
        (optional) teacher_valid_mask: [L_student] bool tensor (True only where teacher actually scored)
        num_forward_passes: number of distinct teacher contexts scored (<= |F| + 1)
    """
    student_ids, asst_mask, _, _ = traj.flatten_student_tokens()
    student_len = len(student_ids)
    teacher_lps = torch.zeros(student_len, dtype=torch.float32, device=device)
    teacher_valid = torch.zeros(student_len, dtype=torch.bool, device=device)

    if not traj.turns:
        return (teacher_lps, teacher_valid, 0) if return_valid_mask else (teacher_lps, 0)

    # Precompute student-array start/end spans for each turn's assistant tokens
    # and suffix tokens (everything after prompt_token_ids).
    prompt_len = len(traj.prompt_token_ids)
    suffix_ids = student_ids[prompt_len:]

    turn_spans_in_student: list[tuple[int, int]] = []
    turn_spans_in_suffix: list[tuple[int, int]] = []
    cursor_suffix = 0
    for turn in traj.turns:
        n_asst = len(turn.assistant_token_ids)
        start_s = prompt_len + cursor_suffix
        end_s = start_s + n_asst
        turn_spans_in_student.append((start_s, end_s))
        turn_spans_in_suffix.append((cursor_suffix, cursor_suffix + n_asst))
        cursor_suffix += n_asst + len(turn.obs_token_ids)

    # Group turns by identical teacher_context string -> at most |F| + 1 groups
    context_groups: dict[str, list[int]] = {}
    for i, turn in enumerate(traj.turns):
        context_groups.setdefault(turn.teacher_context, []).append(i)

    was_training = model.training
    model.eval()
    num_passes = 0
    try:
        for ctx_text, turn_indices in context_groups.items():
            if prompt_builder is not None:
                t_prompt_ids = prompt_builder(traj.system_text, ctx_text, traj.user_text)
            else:
                t_prompt_ids = build_teacher_prompt_ids(
                    tokenizer=tokenizer,
                    base_system_text=traj.system_text,
                    teacher_context=ctx_text,
                    user_text=traj.user_text,
                    enable_thinking=enable_thinking,
                )

            # Only need to run forward up to the end of the last turn in this context group
            last_turn_i = max(turn_indices)
            last_suffix_end = turn_spans_in_suffix[last_turn_i][1]
            full_ids = t_prompt_ids + suffix_ids[:last_suffix_end]

            # Truncate from the left only if exceeding max_seq_len (keep suffix intact if possible)
            trim = max(0, len(full_ids) - max_seq_len)
            if trim > 0:
                full_ids = full_ids[trim:]

            input_t = torch.tensor([full_ids], dtype=torch.long, device=device)
            outputs = model(input_ids=input_t, use_cache=False)
            lps = gathered_logprobs_from_logits(outputs.logits, input_t)[0]  # [L_teacher]
            num_passes += 1

            t_prompt_len = len(t_prompt_ids)
            for ti in turn_indices:
                s_start, s_end = turn_spans_in_student[ti]
                suf_start, suf_end = turn_spans_in_suffix[ti]
                t_start = t_prompt_len + suf_start - trim
                t_end = t_prompt_len + suf_end - trim
                if t_end <= 1:
                    continue
                # Never copy dummy position-0 logprob (0.0); require t_start >= 1
                if t_start < 1:
                    offset = 1 - t_start
                    t_start = 1
                    s_start += offset
                length = min(s_end - s_start, t_end - t_start, lps.size(0) - t_start)
                if length > 0:
                    teacher_lps[s_start : s_start + length] = lps[t_start : t_start + length]
                    teacher_valid[s_start : s_start + length] = True
    finally:
        if was_training:
            model.train()

    if return_valid_mask:
        return teacher_lps, teacher_valid, num_passes
    return teacher_lps, num_passes
