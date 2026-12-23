"""Token-ID-exact multi-turn trajectory structures for RLVR / EGPD training."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any


@dataclass
class TokenTurn:
    """Single assistant turn with exact rollout token IDs and logprobs."""
    turn_idx: int
    # Exact token IDs of the assistant response (including <think>...</think> and <bash>...)
    assistant_token_ids: list[int]
    # Per-token logprob from the rollout engine (vLLM processed_logprobs) aligned 1:1 with assistant_token_ids
    rollout_logprobs: list[float]
    # Exact token IDs of the tool observation (user message) appended after this turn, if any
    obs_token_ids: list[int] = field(default_factory=list)
    # Raw parsed command + output for auditability and EvidenceTracker
    command: str = ""
    stdout: str = ""
    stderr: str = ""
    # Causal evidence state BEFORE this turn was generated
    unlocked_faults: list[str] = field(default_factory=list)
    # Teacher context signature string (used to group turns into <= |F|+1 forward passes)
    teacher_context: str = ""
    # True if this turn edited a fault locus before its evidence was observed
    is_guess_turn: bool = False
    # True if generation hit max_new_tokens (finish_reason == "length")
    is_truncated: bool = False
    # False if no <bash>...</bash> command and no <done/> marker were produced
    has_valid_cmd: bool = True


@dataclass
class RolloutTrajectory:
    """Complete multi-turn episode with token-ID fidelity."""
    task_id: str
    stack: str
    group_id: str
    rollout_idx: int
    # Initial system + user prompt token IDs (masked out of loss)
    prompt_token_ids: list[int]
    # System-only prefix token count (so teacher scoring can swap system prompt cleanly)
    system_text: str
    user_text: str
    turns: list[TokenTurn]
    reward: float                       # Sparse clean-room verifier reward in {0.0, 1.0}
    passed: bool
    used_psp_hint: bool = False
    metrics: dict[str, Any] = field(default_factory=dict)
    elapsed_sec: float = 0.0

    def flatten_student_tokens(self) -> tuple[list[int], list[int], list[float], list[int]]:
        """Flatten trajectory into aligned 1D arrays without re-tokenizing assistant text.

        Returns:
            input_ids: full sequence of token IDs [L]
            asst_mask: 1 for assistant-generated tokens, 0 for prompt/tool obs [L]
            rollout_logprobs: aligned rollout logprobs (0.0 where asst_mask == 0) [L]
            guess_mask: 1 for assistant tokens belonging to a premature-guess turn [L]
        """
        input_ids: list[int] = list(self.prompt_token_ids)
        asst_mask: list[int] = [0] * len(self.prompt_token_ids)
        rollout_lps: list[float] = [0.0] * len(self.prompt_token_ids)
        guess_mask: list[int] = [0] * len(self.prompt_token_ids)

        for turn in self.turns:
            n_asst = len(turn.assistant_token_ids)
            if len(turn.rollout_logprobs) != n_asst:
                raise ValueError(
                    f"Turn {turn.turn_idx} token/logprob mismatch: "
                    f"{n_asst} tokens vs {len(turn.rollout_logprobs)} logprobs"
                )
            input_ids.extend(turn.assistant_token_ids)
            asst_mask.extend([1] * n_asst)
            rollout_lps.extend(turn.rollout_logprobs)
            guess_mask.extend([1 if turn.is_guess_turn else 0] * n_asst)

            if turn.obs_token_ids:
                n_obs = len(turn.obs_token_ids)
                input_ids.extend(turn.obs_token_ids)
                asst_mask.extend([0] * n_obs)
                rollout_lps.extend([0.0] * n_obs)
                guess_mask.extend([0] * n_obs)

        return input_ids, asst_mask, rollout_lps, guess_mask

    def flatten_skip_distill_mask(self) -> list[int]:
        """Return 1 for assistant tokens on truncated or malformed (<NO_CMD>) turns."""
        skip_mask: list[int] = [0] * len(self.prompt_token_ids)
        for turn in self.turns:
            n_asst = len(turn.assistant_token_ids)
            should_skip = bool(turn.is_truncated or not turn.has_valid_cmd)
            skip_mask.extend([1 if should_skip else 0] * n_asst)
            if turn.obs_token_ids:
                skip_mask.extend([0] * len(turn.obs_token_ids))
        return skip_mask

    def flatten_token_weights(
        self,
        think_end_token_id: int | None,
        think_weight: float = 0.7,
        action_weight: float = 2.0,
    ) -> list[float]:
        """Return per-token distillation weights emphasizing post-</think> action tokens.

        Tokens up to and including `</think>` receive `think_weight`, while visible
        action tokens (`<bash>...</bash>`, `<done/>`) after `</think>` receive
        `action_weight`. Prompt and observation tokens receive 0.0.
        """
        weights: list[float] = [0.0] * len(self.prompt_token_ids)
        for turn in self.turns:
            toks = turn.assistant_token_ids
            if think_end_token_id is not None and think_end_token_id >= 0:
                try:
                    end_idx = toks.index(think_end_token_id)
                except ValueError:
                    end_idx = -1
                if end_idx >= 0:
                    weights.extend([think_weight] * (end_idx + 1))
                    weights.extend([action_weight] * (len(toks) - end_idx - 1))
                else:
                    # No </think> seen (e.g. non-thinking turn or truncated): neutral weight
                    weights.extend([1.0] * len(toks))
            else:
                weights.extend([1.0] * len(toks))
            if turn.obs_token_ids:
                weights.extend([0.0] * len(turn.obs_token_ids))
        return weights

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RolloutTrajectory":
        turns = [TokenTurn(**t) for t in data["turns"]]
        d = dict(data)
        d["turns"] = turns
        return cls(**d)


def save_trajectories_jsonl(trajs: list[RolloutTrajectory], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        for traj in trajs:
            f.write(traj.to_json() + "\n")


def load_trajectories_jsonl(path: str | Path) -> list[RolloutTrajectory]:
    out: list[RolloutTrajectory] = []
    with Path(path).open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(RolloutTrajectory.from_dict(json.loads(line)))
    return out
