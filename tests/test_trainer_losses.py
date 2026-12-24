"""Unit tests for OpsSmith-EG trainer losses, annealing, and teacher context grouping."""

from __future__ import annotations

import unittest
import torch

from trainer.config import TrainConfig, lambda_schedule
from trainer.losses import (
    compute_combined_loss,
    compute_egpd_distill_loss,
    compute_gspo_advantages,
    compute_gspo_loss,
)
from trainer.teacher import score_trajectory_teacher_logprobs
from trainer.trajectory import RolloutTrajectory, TokenTurn


class _DummyCausalLM(torch.nn.Module):
    def __init__(self, vocab_size: int = 32, hidden: int = 16) -> None:
        super().__init__()
        self.emb = torch.nn.Embedding(vocab_size, hidden)
        self.head = torch.nn.Linear(hidden, vocab_size)

    def forward(self, input_ids: torch.Tensor, use_cache: bool = False):
        h = self.emb(input_ids)
        logits = self.head(h)

        class _Out:
            pass

        out = _Out()
        out.logits = logits
        return out


class TestTrainerLosses(unittest.TestCase):
    def test_lambda_cosine_annealing_reaches_zero_in_tail(self) -> None:
        cfg = TrainConfig(
            mode="egpd",
            total_steps=100,
            lambda_init=0.6,
            lambda_anneal_start_frac=0.50,
            lambda_anneal_end_frac=0.75,
        )
        self.assertAlmostEqual(lambda_schedule(0, cfg), 0.6, places=6)
        self.assertAlmostEqual(lambda_schedule(49, cfg), 0.6, places=6)
        mid = lambda_schedule(62, cfg)
        self.assertGreater(mid, 0.0)
        self.assertLess(mid, 0.6)
        self.assertAlmostEqual(lambda_schedule(75, cfg), 0.0, places=6)
        self.assertAlmostEqual(lambda_schedule(99, cfg), 0.0, places=6)

        gspo_cfg = TrainConfig(mode="gspo", total_steps=100, lambda_init=0.6)
        self.assertEqual(lambda_schedule(0, gspo_cfg), 0.0)

    def test_gspo_drops_zero_variance_groups(self) -> None:
        rewards = torch.tensor([0.0, 0.0, 1.0, 0.0, 1.0, 1.0])
        group_ids = ["g0", "g0", "g1", "g1", "g2", "g2"]
        adv, active = compute_gspo_advantages(rewards, group_ids)
        self.assertEqual(active.tolist(), [False, False, True, True, False, False])
        self.assertAlmostEqual(adv[0].item(), 0.0)
        self.assertGreater(adv[2].item(), 0.0)
        self.assertLess(adv[3].item(), 0.0)

    def test_egpd_distill_pushes_student_toward_teacher_and_masks_guesses(self) -> None:
        # 2 trajectories, 4 tokens each; traj 0 failed (R=0), traj 1 succeeded (R=1)
        logp_old = torch.tensor([[-2.0, -2.0, -2.0, -2.0], [-2.0, -2.0, -2.0, -2.0]])
        logp_new = logp_old.clone().detach().requires_grad_(True)
        # Teacher strongly prefers token 0 and 1 (logp_teacher = -0.5 > -2.0)
        logp_teacher = torch.tensor([[-0.5, -0.5, -2.0, -2.0], [-0.5, -0.5, -2.0, -2.0]])
        asst_mask = torch.tensor([[1, 1, 1, 0], [1, 1, 1, 0]])
        # Mark token 1 of traj 0 as a premature guess turn
        guess_mask = torch.tensor([[0, 1, 0, 0], [0, 0, 0, 0]])
        rewards = torch.tensor([0.0, 1.0])

        loss, active_toks, masked_guess = compute_egpd_distill_loss(
            logp_new=logp_new,
            logp_old=logp_old,
            logp_teacher=logp_teacher,
            asst_mask=asst_mask,
            guess_mask=guess_mask,
            rewards=rewards,
            beta_success=0.2,
            delta_clip=2.0,
            tis_clip=2.0,
            mask_guess_turns=True,
        )
        self.assertEqual(active_toks, 5)
        self.assertEqual(masked_guess, 1)

        loss.backward()
        grad = logp_new.grad
        assert grad is not None
        # Minimizing loss must INCREASE logp_new[0, 0] -> negative gradient
        self.assertLess(grad[0, 0].item(), 0.0)
        # Guessed token [0, 1] must have ZERO gradient!
        self.assertAlmostEqual(grad[0, 1].item(), 0.0, places=6)
        # Non-assistant token [0, 3] must have ZERO gradient!
        self.assertAlmostEqual(grad[0, 3].item(), 0.0, places=6)
        # Success trajectory [1, 0] is down-weighted by beta_success=0.2 compared to failed [0, 0]
        self.assertLess(abs(grad[1, 0].item()), abs(grad[0, 0].item()))

    def test_combined_loss_hard_pool_zero_gspo_keeps_egpd_alive(self) -> None:
        # All rewards = 0.0 (Hard Pool!) -> GSPO active_frac = 0, EGPD still has non-zero grad
        logp_old = torch.full((2, 4), -2.0)
        logp_new = logp_old.clone().detach().requires_grad_(True)
        logp_teacher = torch.full((2, 4), -0.5)
        asst_mask = torch.ones((2, 4), dtype=torch.long)
        guess_mask = torch.zeros((2, 4), dtype=torch.long)
        rewards = torch.zeros(2)
        bd = compute_combined_loss(
            logp_new=logp_new,
            logp_old=logp_old,
            logp_teacher=logp_teacher,
            asst_mask=asst_mask,
            guess_mask=guess_mask,
            rewards=rewards,
            group_ids=["t1", "t1"],
            lambda_weight=0.5,
        )
        self.assertEqual(bd.active_gspo_frac, 0.0)
        self.assertGreater(bd.active_distill_tokens, 0)
        bd.total_loss.backward()
        self.assertLess(logp_new.grad.sum().item(), 0.0)

    def test_teacher_context_grouping_bounded_passes_and_alignment(self) -> None:
        torch.manual_seed(0)
        model = _DummyCausalLM(vocab_size=32, hidden=16)
        traj = RolloutTrajectory(
            task_id="demo",
            stack="fastapi_sqlite",
            group_id="g0",
            rollout_idx=0,
            prompt_token_ids=[1, 2, 3],
            system_text="sys",
            user_text="usr",
            turns=[
                TokenTurn(0, [4, 5], [-1.0, -1.0], [6], teacher_context="L1_only"),
                TokenTurn(1, [7, 8, 9], [-1.0, -1.0, -1.0], [10], teacher_context="L1_only"),
                TokenTurn(2, [11, 12], [-1.0, -1.0], [], teacher_context="L3_f1"),
            ],
            reward=0.0,
            passed=False,
        )

        def fake_prompt(sys_t: str, ctx: str, usr_t: str) -> list[int]:
            return [1, 2, 3] if ctx == "L1_only" else [1, 2, 3, 20, 21]

        lps, n_passes = score_trajectory_teacher_logprobs(
            model=model,
            tokenizer=None,
            traj=traj,
            device=torch.device("cpu"),
            prompt_builder=fake_prompt,
        )
        # 3 turns with 2 distinct contexts -> must execute exactly 2 forward passes!
        self.assertEqual(n_passes, 2)
        student_ids, asst_mask, _, _ = traj.flatten_student_tokens()
        self.assertEqual(lps.numel(), len(student_ids))
        # Non-assistant positions must stay 0.0, assistant positions must be negative logprobs
        for i, m in enumerate(asst_mask):
            if m == 0:
                self.assertAlmostEqual(lps[i].item(), 0.0, places=6)
            else:
                self.assertLess(lps[i].item(), 0.0)

    def test_lambda_floor_guards_zero_pass_stall(self) -> None:
        cfg = TrainConfig(
            mode="egpd",
            total_steps=60,
            lambda_init=0.25,
            lambda_floor=0.05,
            lambda_anneal_start_frac=0.50,
            lambda_anneal_end_frac=0.75,
        )
        # Without pass-rate stall signal, tail anneals to 0.0 as before
        self.assertAlmostEqual(lambda_schedule(55, cfg), 0.0, places=6)
        self.assertAlmostEqual(lambda_schedule(55, cfg, recent_pass_rate=0.10), 0.0, places=6)
        # When stalled (pass_rate < 0.05), keep lambda >= lambda_floor
        self.assertAlmostEqual(lambda_schedule(55, cfg, recent_pass_rate=0.0), 0.05, places=6)
        self.assertAlmostEqual(lambda_schedule(55, cfg, recent_pass_rate=0.03), 0.05, places=6)
        # Pure GSPO stays 0.0 even when stalled
        gspo_cfg = TrainConfig(mode="gspo", total_steps=60, lambda_floor=0.05)
        self.assertEqual(lambda_schedule(55, gspo_cfg, recent_pass_rate=0.0), 0.0)

    def test_skip_mask_zeros_truncated_and_invalid_turns(self) -> None:
        logp_old = torch.tensor([[-2.0, -2.0, -2.0, -2.0]])
        logp_new = logp_old.clone().detach().requires_grad_(True)
        logp_teacher = torch.tensor([[-0.5, -0.5, -0.5, -0.5]])
        asst_mask = torch.tensor([[1, 1, 1, 1]])
        guess_mask = torch.tensor([[0, 1, 0, 0]])
        skip_mask = torch.tensor([[0, 0, 1, 0]])
        rewards = torch.tensor([0.0])

        loss, active_toks, masked_guess = compute_egpd_distill_loss(
            logp_new=logp_new,
            logp_old=logp_old,
            logp_teacher=logp_teacher,
            asst_mask=asst_mask,
            guess_mask=guess_mask,
            rewards=rewards,
            mask_guess_turns=True,
            skip_mask=skip_mask,
        )
        # Token 1 masked by guess_mask, token 2 masked by skip_mask -> only tokens 0 and 3 remain
        self.assertEqual(active_toks, 2)
        self.assertEqual(masked_guess, 1)
        loss.backward()
        grad = logp_new.grad
        assert grad is not None
        self.assertLess(grad[0, 0].item(), 0.0)
        self.assertAlmostEqual(grad[0, 1].item(), 0.0, places=6)
        self.assertAlmostEqual(grad[0, 2].item(), 0.0, places=6)
        self.assertLess(grad[0, 3].item(), 0.0)

    def test_flatten_skip_distill_mask_and_backward_compat(self) -> None:
        old_dict = {
            "task_id": "t0",
            "stack": "fastapi_sqlite",
            "group_id": "g0",
            "rollout_idx": 0,
            "prompt_token_ids": [1, 2],
            "system_text": "sys",
            "user_text": "usr",
            "turns": [
                {"turn_idx": 0, "assistant_token_ids": [3, 4], "rollout_logprobs": [-1.0, -1.0], "obs_token_ids": [5]},
            ],
            "reward": 0.0,
            "passed": False,
        }
        tr_old = RolloutTrajectory.from_dict(old_dict)
        self.assertEqual(tr_old.flatten_skip_distill_mask(), [0, 0, 0, 0, 0])

        tr_new = RolloutTrajectory(
            task_id="t1",
            stack="fastapi_sqlite",
            group_id="g1",
            rollout_idx=0,
            prompt_token_ids=[1, 2],
            system_text="sys",
            user_text="usr",
            turns=[
                TokenTurn(0, [3, 4], [-1.0, -1.0], [5], is_truncated=True, has_valid_cmd=False),
                TokenTurn(1, [6, 7], [-1.0, -1.0], [8], is_truncated=False, has_valid_cmd=True),
                TokenTurn(2, [9], [-1.0], [], is_truncated=False, has_valid_cmd=False),
            ],
            reward=0.0,
            passed=False,
        )
        # prompt(2)=0,0 | t0_trunc(2)=1,1 obs(1)=0 | t1_ok(2)=0,0 obs(1)=0 | t2_nocmd(1)=1
        self.assertEqual(tr_new.flatten_skip_distill_mask(), [0, 0, 1, 1, 0, 0, 0, 0, 1])

    def test_hybrid_gspo_pass_dominant_and_evidence_fallback(self) -> None:
        from trainer.losses import compute_hybrid_gspo_advantages

        # g0: all fail (0/2) with different fallback scores -> fallback_mask active
        # g1: mixed binary (1/2) -> PURE binary (binary_mask active, ignores fallback)
        # g2: all pass (2/2) -> inactive (zero variance)
        bin_rew = torch.tensor([0.0, 0.0, 1.0, 0.0, 1.0, 1.0])
        fb = torch.tensor([0.20, -0.10, -0.20, 0.25, 0.0, 0.25])
        gids = ["g0", "g0", "g1", "g1", "g2", "g2"]
        adv, active, bin_m, fb_m = compute_hybrid_gspo_advantages(
            bin_rew, fb, gids, std_floor=0.25, fallback_scale=0.5
        )
        self.assertEqual(active.tolist(), [True, True, True, True, False, False])
        self.assertEqual(bin_m.tolist(), [False, False, True, True, False, False])
        self.assertEqual(fb_m.tolist(), [True, True, False, False, False, False])
        # g0: higher fallback gets positive advantage
        self.assertGreater(adv[0].item(), 0.0)
        self.assertLess(adv[1].item(), 0.0)
        # g1: passing traj[2] MUST get positive advantage even though its fallback score was lower!
        self.assertGreater(adv[2].item(), 0.0)
        self.assertLess(adv[3].item(), 0.0)
        # Pure binary magnitude dominates scaled fallback
        self.assertGreater(abs(adv[2].item()), abs(adv[0].item()))

    def test_sdar_neg_scale_opdvr_gate_and_action_token_weights(self) -> None:
        # Traj 0 failed (R=0): tok 0 pos (+1.0), tok 1 neg (-1.0)
        # Traj 1 passed (R=1): tok 0 pos (+1.0), tok 1 neg (-1.0)
        logp_old = torch.tensor([[-2.0, -2.0], [-2.0, -2.0]])
        logp_new = logp_old.clone().detach().requires_grad_(True)
        logp_teacher = torch.tensor([[-1.0, -3.0], [-1.0, -3.0]])
        asst_mask = torch.tensor([[1, 1], [1, 1]])
        guess_mask = torch.zeros_like(asst_mask)
        rewards = torch.tensor([0.0, 1.0])
        # Token 0 is <think> (0.7), token 1 is <bash> (2.0)
        tw = torch.tensor([[0.7, 2.0], [0.7, 2.0]])

        loss, act, _ = compute_egpd_distill_loss(
            logp_new=logp_new,
            logp_old=logp_old,
            logp_teacher=logp_teacher,
            asst_mask=asst_mask,
            guess_mask=guess_mask,
            rewards=rewards,
            beta_success=0.2,
            neg_adv_scale=0.35,
            opdvr_sign_gate=True,
            token_weights=tw,
        )
        self.assertEqual(act, 4)
        loss.backward()
        g = logp_new.grad
        assert g is not None
        # Traj 0 tok 0 (+1.0) pushed up (neg grad); tok 1 (-1.0 * 0.35) pushed down (pos grad)
        self.assertLess(g[0, 0].item(), 0.0)
        self.assertGreater(g[0, 1].item(), 0.0)
        # OPDVR sign gate: Traj 1 (R=1) tok 1 negative teacher diff MUST be zeroed!
        self.assertAlmostEqual(g[1, 1].item(), 0.0, places=6)
        self.assertLess(g[1, 0].item(), 0.0)

        # Verify flatten_token_weights splits correctly at </think> token ID 99
        tr = RolloutTrajectory(
            task_id="t",
            stack="s",
            group_id="g",
            rollout_idx=0,
            prompt_token_ids=[1, 2],
            system_text="sys",
            user_text="usr",
            turns=[TokenTurn(0, [10, 11, 99, 20, 21], [-1.0] * 5, [30])],
            reward=0.0,
            passed=False,
        )
        w = tr.flatten_token_weights(think_end_token_id=99, think_weight=0.7, action_weight=2.0)
        self.assertEqual(w, [0.0, 0.0, 0.7, 0.7, 0.7, 2.0, 2.0, 0.0])

    def test_dapo_clip_higher_and_adaptive_lambda(self) -> None:
        # With ratio = exp(0.223) ~= 1.25 and A = +1.0:
        # symmetric clip 0.20 clips at 1.20 (zero grad), clip_eps_high=0.28 keeps gradient alive!
        logp_old = torch.tensor([[-2.0, -2.0]])
        logp_new_sym = torch.tensor([[-1.777, -1.777]], requires_grad=True)
        logp_new_hi = torch.tensor([[-1.777, -1.777]], requires_grad=True)
        mask = torch.tensor([[1, 1]])
        adv = torch.tensor([1.0])
        act = torch.tensor([True])

        loss_sym, _ = compute_gspo_loss(logp_new_sym, logp_old, mask, adv, act, clip_eps=0.2)
        loss_sym.backward()
        loss_hi, _ = compute_gspo_loss(logp_new_hi, logp_old, mask, adv, act, clip_eps=0.2, clip_eps_high=0.28)
        loss_hi.backward()
        self.assertAlmostEqual(logp_new_sym.grad.abs().sum().item(), 0.0, places=5)
        self.assertGreater(logp_new_hi.grad.abs().sum().item(), 0.1)

        # Adaptive lambda: holds floor=0.15 when binary GSPO is inactive, anneals to 0.0 when active
        cfg = TrainConfig(
            mode="egpd",
            total_steps=100,
            lambda_init=0.30,
            lambda_floor=0.15,
            lambda_anneal_start_frac=0.45,
            lambda_anneal_end_frac=0.85,
            min_binary_gspo_for_anneal=0.20,
        )
        self.assertAlmostEqual(
            lambda_schedule(90, cfg, recent_pass_rate=0.02, recent_binary_gspo_frac=0.05), 0.15, places=6
        )
        self.assertAlmostEqual(
            lambda_schedule(90, cfg, recent_pass_rate=0.10, recent_binary_gspo_frac=0.35), 0.0, places=6
        )

    def test_stratified_sampler_and_lr_schedule(self) -> None:
        from pathlib import Path
        import random
        from scripts.colab_train_runner import _lr_for_step, _select_stratified_batch

        cfg = TrainConfig(total_steps=100, lr=1.5e-5, warmup_steps=5, min_lr_ratio=0.1)
        self.assertAlmostEqual(_lr_for_step(0, cfg), 0.3e-5, places=10)
        self.assertAlmostEqual(_lr_for_step(4, cfg), 1.5e-5, places=10)
        self.assertAlmostEqual(_lr_for_step(99, cfg), 0.15e-5, places=8)

        easy = [Path(f"easy_{i}") for i in range(6)]
        hard = [Path(f"hard_{i}") for i in range(10)]
        rng = random.Random(42)
        batch = _select_stratified_batch(rng, easy, hard, set(), {}, k=4)
        self.assertEqual(len(batch), 4)
        self.assertEqual(len(set(batch)), 4)
        n_easy = sum(1 for p in batch if p.name.startswith("easy_"))
        n_hard = sum(1 for p in batch if p.name.startswith("hard_"))
        self.assertEqual(n_easy, 2)
        self.assertEqual(n_hard, 2)

    def test_teacher_left_truncation_masks_unscored_tokens(self) -> None:
        torch.manual_seed(0)
        model = _DummyCausalLM(vocab_size=32, hidden=16)
        traj = RolloutTrajectory(
            task_id="demo_trunc",
            stack="fastapi_sqlite",
            group_id="g0",
            rollout_idx=0,
            prompt_token_ids=[1, 2, 3],
            system_text="sys",
            user_text="usr",
            turns=[
                TokenTurn(0, [4, 5, 6], [-1.5, -1.5, -1.5], [7], teacher_context="L1"),
                TokenTurn(1, [8, 9, 10], [-1.5, -1.5, -1.5], [], teacher_context="L1"),
            ],
            reward=0.0,
            passed=False,
        )

        # Teacher prompt has 6 tokens + 7 suffix tokens = 13 > max_seq_len=6 -> trim=7:
        #   T0 tok0 (idx 3) -> t=-1 (trimmed), T0 tok1 (idx 4) -> t=0 (dummy pos-0, MUST be masked!),
        #   T0 tok2 (idx 5) -> t=1 (valid), obs (idx 6) -> non-asst, T1 (idx 7,8,9) -> t=3,4,5 (valid).
        def long_prompt(sys_t: str, ctx: str, usr_t: str) -> list[int]:
            return [1, 2, 3, 20, 21, 22]

        lps, valid, n_passes = score_trajectory_teacher_logprobs(
            model=model,
            tokenizer=None,
            traj=traj,
            device=torch.device("cpu"),
            max_seq_len=6,
            prompt_builder=long_prompt,
            return_valid_mask=True,
        )
        self.assertEqual(n_passes, 1)
        self.assertEqual(valid.tolist(), [False, False, False, False, False, True, False, True, True, True])
        for i in range(lps.numel()):
            if valid[i].item():
                self.assertLess(lps[i].item(), 0.0)
            else:
                self.assertAlmostEqual(lps[i].item(), 0.0, places=6)

        # With max_seq_len=3 -> trim=10: T0 completely trimmed, T1 tok0 (idx 7) lands at dummy pos-0 -> masked!
        lps2, valid2, _ = score_trajectory_teacher_logprobs(
            model=model,
            tokenizer=None,
            traj=traj,
            device=torch.device("cpu"),
            max_seq_len=3,
            prompt_builder=long_prompt,
            return_valid_mask=True,
        )
        self.assertEqual(valid2.tolist(), [False, False, False, False, False, False, False, False, True, True])
        self.assertAlmostEqual(lps2[7].item(), 0.0, places=6)

    def test_train_step_end_to_end_egpd_v2_and_empty_bash_tag(self) -> None:
        from scripts.gate0_eval import extract_bash_command
        from trainer.train import train_step_on_trajectories

        self.assertIsNone(extract_bash_command("<think>hi</think><bash>   \n  </bash>"))
        self.assertEqual(extract_bash_command("<think>hi</think><bash>ls -la</bash>"), "ls -la")

        torch.manual_seed(7)
        model = _DummyCausalLM(vocab_size=64, hidden=16)
        opt = torch.optim.AdamW(model.parameters(), lr=1e-3)
        cfg = TrainConfig(
            mode="egpd",
            total_steps=60,
            reward_mode="evidence_fallback",
            fallback_gspo_scale=0.5,
            neg_adv_scale=0.35,
            opdvr_sign_gate=True,
            action_token_weight=2.0,
            think_token_weight=0.7,
            lambda_init=0.30,
        )

        def fake_prompt(sys_t: str, ctx: str, usr_t: str) -> list[int]:
            return [1, 2, 3, 4] if not ctx else [1, 2, 3, 4, 20, 21]

        # All-fail 0/2 group with ev=0: traj 0 is disciplined (gr=0), traj 1 is blind guesser (gr=1)
        trajs = [
            RolloutTrajectory(
                task_id="t0",
                stack="fastapi_sqlite",
                group_id="s0_t0",
                rollout_idx=0,
                prompt_token_ids=[1, 2, 3, 4],
                system_text="sys",
                user_text="usr",
                turns=[TokenTurn(0, [5, 6, 7], [-2.0, -2.0, -2.0], [8], teacher_context="L1", has_valid_cmd=True)],
                reward=0.0,
                passed=False,
                metrics={"evidence_coverage": 0.0, "guess_rate": 0.0, "trajectory_has_guess": False, "unjustified_success": False},
            ),
            RolloutTrajectory(
                task_id="t0",
                stack="fastapi_sqlite",
                group_id="s0_t0",
                rollout_idx=1,
                prompt_token_ids=[1, 2, 3, 4],
                system_text="sys",
                user_text="usr",
                turns=[TokenTurn(0, [5, 6, 7], [-2.0, -2.0, -2.0], [8], teacher_context="L1", is_guess_turn=True, has_valid_cmd=True)],
                reward=0.0,
                passed=False,
                metrics={"evidence_coverage": 0.0, "guess_rate": 1.0, "trajectory_has_guess": True, "unjustified_success": False},
            ),
        ]
        stats = train_step_on_trajectories(
            model=model,
            tokenizer=None,
            optimizer=opt,
            trajs=trajs,
            step=0,
            cfg=cfg,
            device=torch.device("cpu"),
            prompt_builder=fake_prompt,
        )
        # Fallback GSPO MUST activate because blind guesser (-0.08) != disciplined explorer (0.0)
        self.assertEqual(stats["fallback_gspo_frac"], 1.0)
        self.assertEqual(stats["binary_gspo_frac"], 0.0)
        self.assertEqual(stats["skipped_noop_step"], 0)
        self.assertEqual(stats["masked_guess_tokens"], 3)
        self.assertEqual(stats["active_distill_tokens"], 3)

    def test_stage2_unjustified_success_reward_discount(self) -> None:
        from trainer.train import train_step_on_trajectories

        torch.manual_seed(0)
        model = _DummyCausalLM(vocab_size=32, hidden=16)
        opt = torch.optim.AdamW(model.parameters(), lr=1e-3)
        cfg = TrainConfig(
            mode="egpd",
            total_steps=50,
            max_seq_len=64,
            lambda_init=0.0,
            fallback_gspo_scale=0.25,
            unjustified_success_reward_scale=0.5,
        )
        # Both passed, but r0 is evidence-backed (R=1.0) and r1 is unjustified_success (R=0.5)
        trajs = [
            RolloutTrajectory(
                task_id="t0",
                stack="fastapi_sqlite",
                group_id="s0_t0",
                rollout_idx=0,
                prompt_token_ids=[1, 2, 3, 4],
                system_text="sys",
                user_text="usr",
                turns=[TokenTurn(0, [5, 6, 7], [-2.0, -2.0, -2.0], [8], has_valid_cmd=True)],
                reward=1.0,
                passed=True,
                metrics={"evidence_coverage": 1.0, "guess_rate": 0.0, "unjustified_success": False},
            ),
            RolloutTrajectory(
                task_id="t0",
                stack="fastapi_sqlite",
                group_id="s0_t0",
                rollout_idx=1,
                prompt_token_ids=[1, 2, 3, 4],
                system_text="sys",
                user_text="usr",
                turns=[TokenTurn(0, [5, 6, 7], [-2.0, -2.0, -2.0], [8], is_guess_turn=True, has_valid_cmd=True)],
                reward=1.0,
                passed=True,
                metrics={"evidence_coverage": 0.0, "guess_rate": 1.0, "unjustified_success": True},
            ),
        ]
        stats = train_step_on_trajectories(
            model=model,
            tokenizer=None,
            optimizer=opt,
            trajs=trajs,
            step=0,
            cfg=cfg,
            device=torch.device("cpu"),
        )
        # Binary GSPO activates because justified (1.0) != unjustified (0.5) even when both passed!
        self.assertEqual(stats["binary_gspo_frac"], 1.0)
        self.assertEqual(stats["skipped_noop_step"], 0)

    def test_monotonic_lambda_prevents_upward_bounce_back(self) -> None:
        from trainer.config import update_lambda_graduation_state

        cfg = TrainConfig(
            mode="egpd",
            total_steps=100,
            lambda_init=0.30,
            lambda_floor=0.15,
            lambda_anneal_start_frac=0.45,
            lambda_anneal_end_frac=0.85,
            min_binary_gspo_for_anneal=0.20,
            lambda_glide_steps=20,
            lambda_graduation_patience=3,
        )
        # Strict monotonicity: once prev_lambda is 0.0 (or 0.03), noisy 0% binary GSPO cannot jump it to 0.15
        self.assertAlmostEqual(
            lambda_schedule(89, cfg, recent_pass_rate=0.0, recent_binary_gspo_frac=0.0, prev_lambda=0.0),
            0.0,
            places=8,
        )
        self.assertAlmostEqual(
            lambda_schedule(46, cfg, recent_pass_rate=0.0, recent_binary_gspo_frac=0.0, prev_lambda=0.034),
            0.034,
            places=8,
        )

        # Full 3-phase lifecycle: 0.30 -> hold smoothly at 0.15 -> sustained binary GSPO -> one-way glide to 0.0
        prev_lam: float | None = None
        grad_step: int | None = None
        grad_lam: float | None = None
        streak = 0
        history: list[float] = []
        for s in range(100):
            # Stalled through s69, then sustained binary_gspo >= 0.25 at s70..s74, then drops to 0.0 at s75..s99
            bin_g = 0.25 if 70 <= s <= 74 else 0.0
            pr = 0.10 if 70 <= s <= 74 else 0.0
            grad_step, grad_lam, streak = update_lambda_graduation_state(
                step=s,
                cfg=cfg,
                recent_pass_rate=pr,
                recent_binary_gspo_frac=bin_g,
                prev_lambda=prev_lam,
                graduated_step=grad_step,
                graduated_lambda=grad_lam,
                gspo_ready_streak=streak,
            )
            lam = lambda_schedule(
                s,
                cfg,
                recent_pass_rate=pr,
                recent_binary_gspo_frac=bin_g,
                prev_lambda=prev_lam,
                graduated_step=grad_step,
                graduated_lambda=grad_lam,
            )
            if prev_lam is not None:
                self.assertLessEqual(lam, prev_lam + 1e-12, f"Non-monotonic jump at step {s}: {prev_lam} -> {lam}")
            prev_lam = lam
            history.append(lam)

        # Held at 0.15 during stall (s69), latched at s72 (after 3 steps: s70, s71, s72), smoothly glided to 0.0 by s92
        self.assertAlmostEqual(history[69], 0.15, places=6)
        self.assertEqual(grad_step, 72)
        self.assertAlmostEqual(history[72], 0.15, places=6)
        self.assertGreater(history[82], 0.05)
        self.assertLess(history[82], 0.10)
        self.assertAlmostEqual(history[92], 0.0, places=8)
        # Never bounces back up even with 0% binary GSPO at s93..s99
        for s in range(92, 100):
            self.assertAlmostEqual(history[s], 0.0, places=8)

    def test_checkpoint_state_roundtrip(self) -> None:
        import json
        import tempfile
        from pathlib import Path
        from scripts.colab_train_runner import _save_checkpoint_state

        lin = torch.nn.Linear(4, 2)
        opt = torch.optim.AdamW(lin.parameters(), lr=1e-3)
        loss = lin(torch.ones(2, 4)).sum()
        loss.backward()
        opt.step()

        tstate = {
            "step": 84,
            "prev_lambda": 0.0,
            "graduated_step": 65,
            "graduated_lambda": 0.15,
            "gspo_ready_streak": 3,
            "recent_pass_rates": [0.1, 0.2],
            "recent_binary_gspo_fracs": [0.25, 0.5],
        }
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            _save_checkpoint_state(sd, opt, tstate)
            self.assertTrue((sd / "optimizer.pt").exists())
            self.assertTrue((sd / "trainer_state.json").exists())

            opt2 = torch.optim.AdamW(lin.parameters(), lr=1e-3)
            opt2.load_state_dict(torch.load(sd / "optimizer.pt", map_location="cpu", weights_only=False))
            self.assertEqual(len(opt2.state), len(opt.state))
            loaded_ts = json.loads((sd / "trainer_state.json").read_text(encoding="utf-8"))
            self.assertEqual(loaded_ts, tstate)

    def test_decoupled_fallback_gspo_prevents_binary_dilution_and_tapers_in_pure_rl(self) -> None:
        from trainer.train import train_step_on_trajectories
        from scripts.colab_train_runner import _compute_step_binary_gspo_frac

        def _make_traj(gid: str, r_idx: int, passed: bool, ev: float) -> RolloutTrajectory:
            return RolloutTrajectory(
                task_id=gid,
                stack="fastapi_sqlite",
                group_id=gid,
                rollout_idx=r_idx,
                prompt_token_ids=[1, 2, 3, 4],
                system_text="sys",
                user_text="usr",
                turns=[TokenTurn(0, [5, 6, 7], [-2.0, -2.0, -2.0], [8], has_valid_cmd=True)],
                reward=1.0 if passed else 0.0,
                passed=passed,
                metrics={"evidence_coverage": ev, "guess_rate": 0.0, "unjustified_success": False},
            )

        # 1 binary group (2 trajs) + 3 all-fail fallback groups (6 trajs)
        trajs_mixed = [
            _make_traj("g_bin", 0, True, 1.0),
            _make_traj("g_bin", 1, False, 0.0),
            _make_traj("g_fb1", 0, False, 1.0),
            _make_traj("g_fb1", 1, False, 0.0),
            _make_traj("g_fb2", 0, False, 1.0),
            _make_traj("g_fb2", 1, False, 0.0),
            _make_traj("g_fb3", 0, False, 1.0),
            _make_traj("g_fb3", 1, False, 0.0),
        ]

        # Pure RL (lambda == 0.0): eff_fallback_weight must taper to 0.15 when binary groups exist
        torch.manual_seed(0)
        m1 = _DummyCausalLM(vocab_size=32, hidden=16)
        cfg_pure = TrainConfig(
            mode="egpd", total_steps=70, max_seq_len=64, lambda_init=0.0,
            decouple_fallback_gspo=True, fallback_gspo_scale=0.5,
            fallback_gspo_scale_with_binary=0.30, fallback_gspo_scale_pure_rl=0.15,
        )
        self.assertAlmostEqual(_compute_step_binary_gspo_frac(trajs_mixed, cfg_pure), 0.25, places=6)
        st_pure = train_step_on_trajectories(m1, None, torch.optim.AdamW(m1.parameters(), lr=1e-3), trajs_mixed, 0, cfg_pure, torch.device("cpu"))
        self.assertAlmostEqual(st_pure["binary_gspo_frac"], 0.25, places=3)
        self.assertAlmostEqual(st_pure["fallback_gspo_frac"], 0.75, places=3)
        self.assertAlmostEqual(st_pure["eff_fallback_weight"], 0.15, places=3)

        # While lambda > 0: eff_fallback_weight must be 0.30 when binary groups exist
        torch.manual_seed(0)
        m2 = _DummyCausalLM(vocab_size=32, hidden=16)
        cfg_boot = TrainConfig(
            mode="egpd", total_steps=70, max_seq_len=64, lambda_init=0.30,
            decouple_fallback_gspo=True, fallback_gspo_scale=0.5,
            fallback_gspo_scale_with_binary=0.30, fallback_gspo_scale_pure_rl=0.15,
        )
        st_boot = train_step_on_trajectories(
            m2, None, torch.optim.AdamW(m2.parameters(), lr=1e-3), trajs_mixed, 0, cfg_boot, torch.device("cpu"),
            prompt_builder=lambda s, c, u: [1, 2, 3, 4],
        )
        self.assertAlmostEqual(st_boot["eff_fallback_weight"], 0.30, places=3)

        # All-fail batch (binary_count == 0): eff_fallback_weight stays at full 0.50
        trajs_allfail = trajs_mixed[2:]
        torch.manual_seed(0)
        m3 = _DummyCausalLM(vocab_size=32, hidden=16)
        st_af = train_step_on_trajectories(m3, None, torch.optim.AdamW(m3.parameters(), lr=1e-3), trajs_allfail, 0, cfg_pure, torch.device("cpu"))
        self.assertAlmostEqual(st_af["binary_gspo_frac"], 0.0, places=3)
        self.assertAlmostEqual(st_af["eff_fallback_weight"], 0.50, places=3)

        # Compare binary-only gradient magnitude: decoupled must be 4x stronger than coupled when 1/4 groups are binary
        torch.manual_seed(0)
        m_dec = _DummyCausalLM(vocab_size=32, hidden=16)
        m_cpl = _DummyCausalLM(vocab_size=32, hidden=16)
        m_cpl.load_state_dict(m_dec.state_dict())
        # Give fallback groups tiny non-zero std (>= 1e-4) so they activate with negligible grad
        trajs_bin_only_sig = [
            _make_traj("g_bin", 0, True, 1.0),
            _make_traj("g_bin", 1, False, 0.0),
            _make_traj("g_fb1", 0, False, 0.5),
            _make_traj("g_fb1", 1, False, 0.502),
            _make_traj("g_fb2", 0, False, 0.5),
            _make_traj("g_fb2", 1, False, 0.502),
            _make_traj("g_fb3", 0, False, 0.5),
            _make_traj("g_fb3", 1, False, 0.502),
        ]
        # Zero lr & high grad clip so weights don't move and exact accumulated gradient norm is preserved
        opt_dec = torch.optim.SGD(m_dec.parameters(), lr=0.0)
        opt_cpl = torch.optim.SGD(m_cpl.parameters(), lr=0.0)
        cfg_dec = TrainConfig(mode="egpd", total_steps=70, max_seq_len=64, max_grad_norm=100.0, lambda_init=0.0, decouple_fallback_gspo=True, fallback_gspo_scale_pure_rl=0.0)
        cfg_cpl = TrainConfig(mode="egpd", total_steps=70, max_seq_len=64, max_grad_norm=100.0, lambda_init=0.0, decouple_fallback_gspo=False, fallback_gspo_scale=0.5)
        st_dec = train_step_on_trajectories(m_dec, None, opt_dec, trajs_bin_only_sig, 0, cfg_dec, torch.device("cpu"))
        st_cpl = train_step_on_trajectories(m_cpl, None, opt_cpl, trajs_bin_only_sig, 0, cfg_cpl, torch.device("cpu"))
        self.assertAlmostEqual(st_dec["active_gspo_frac"], 1.0, places=3)
        self.assertAlmostEqual(st_cpl["active_gspo_frac"], 1.0, places=3)
        gn_dec = sum(p.grad.norm().item() for p in m_dec.parameters() if p.grad is not None)
        gn_cpl = sum(p.grad.norm().item() for p in m_cpl.parameters() if p.grad is not None)
        self.assertGreater(gn_dec, 3.0 * gn_cpl)

    def test_lambda_max_hold_frac_forces_monotonic_graduation(self) -> None:
        from trainer.config import update_lambda_graduation_state

        cfg = TrainConfig(
            mode="egpd",
            total_steps=70,
            lambda_init=0.30,
            lambda_floor=0.12,
            lambda_anneal_start_frac=0.25,
            lambda_anneal_end_frac=0.55,
            min_binary_gspo_for_anneal=0.15,
            lambda_max_hold_frac=0.48,
            lambda_glide_steps=12,
            lambda_graduation_patience=3,
        )
        prev_lam: float | None = None
        gstep: int | None = None
        glam: float | None = None
        streak = 0
        history: list[float] = []
        for s in range(70):
            # Binary GSPO stays stalled at 0.05 (< 0.15) the entire run
            gstep, glam, streak = update_lambda_graduation_state(s, cfg, 0.02, 0.05, prev_lam, gstep, glam, streak)
            lam = lambda_schedule(s, cfg, 0.02, 0.05, prev_lam, gstep, glam)
            if prev_lam is not None:
                self.assertLessEqual(lam, prev_lam + 1e-12)
            prev_lam = lam
            history.append(lam)

        # Must force-latch at step 34 (34/69 = 0.493 >= 0.48) and reach 0.0 at step 46
        self.assertEqual(gstep, 34)
        self.assertAlmostEqual(history[34], 0.12, places=6)
        self.assertAlmostEqual(history[46], 0.0, places=8)
        self.assertAlmostEqual(history[69], 0.0, places=8)

    def test_unjustified_success_not_shielded_by_opdvr_sign_gate(self) -> None:
        from trainer.train import train_step_on_trajectories

        # Teacher strongly disagrees with student tokens (logp_teacher < logp_old)
        # With unjustified_success_reward_scale=0.5, unjustified pass gets negative distill grad (not zeroed by OPDVR)
        torch.manual_seed(0)
        m_just = _DummyCausalLM(vocab_size=32, hidden=16)
        m_unj = _DummyCausalLM(vocab_size=32, hidden=16)
        m_unj.load_state_dict(m_just.state_dict())

        def _t(unj: bool) -> list[RolloutTrajectory]:
            return [
                RolloutTrajectory(
                    task_id="t0",
                    stack="fastapi_sqlite",
                    group_id="g0",
                    rollout_idx=0,
                    prompt_token_ids=[1, 2, 3, 4],
                    system_text="sys",
                    user_text="usr",
                    # logp_old = 0.0 > logp_teacher (which is < 0) => adv_d < 0 on all tokens!
                    turns=[TokenTurn(0, [5, 6, 7], [0.0, 0.0, 0.0], [], teacher_context="L3", has_valid_cmd=True)],
                    reward=1.0,
                    passed=True,
                    metrics={"evidence_coverage": 0.0 if unj else 1.0, "guess_rate": 0.0, "unjustified_success": unj},
                )
            ]

        cfg = TrainConfig(
            mode="egpd", total_steps=10, max_seq_len=64, lambda_init=0.30,
            opdvr_sign_gate=True, unjustified_success_reward_scale=0.5,
        )
        st_j = train_step_on_trajectories(
            m_just, None, torch.optim.SGD(m_just.parameters(), lr=0.0), _t(False), 0, cfg, torch.device("cpu"),
            prompt_builder=lambda s, c, u: [1, 2, 3, 4],
        )
        st_u = train_step_on_trajectories(
            m_unj, None, torch.optim.SGD(m_unj.parameters(), lr=0.0), _t(True), 0, cfg, torch.device("cpu"),
            prompt_builder=lambda s, c, u: [1, 2, 3, 4],
        )
        # Justified pass has adv_d clamped to 0 by OPDVR -> distill_loss == 0.0
        self.assertAlmostEqual(st_j["distill_loss"], 0.0, places=6)
        # Unjustified pass is NOT shielded by OPDVR -> positive reverse-KL distill_loss > 0
        self.assertGreater(st_u["distill_loss"], 0.0)


if __name__ == "__main__":
    unittest.main()
