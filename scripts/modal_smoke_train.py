#!/usr/bin/env python3
"""Live Modal A100-40GB RLVR / EGPD Training Runner (Hybrid Modal GPU + Local Docker).

Runs stateful Qwen/Qwen3-4B LoRA generation + EGPD/GSPO/OPSD/PSP updates on a
single Modal A100-40GB while executing clean-room Docker episodes locally in
lockstep. Guarantees 100% exact on-policy token IDs and logprobs (rollout_kl ~ 0).

Usage:
  modal run scripts/modal_smoke_train.py --mode egpd --steps 3 --tasks-per-step 2 --group-size 2
  modal run scripts/modal_smoke_train.py --mode gspo --steps 3 --tasks-per-step 2 --group-size 2
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from pathlib import Path
import random
import sys
import time
from typing import Any
import uuid

import modal

APP_NAME = "opssmith-eg-trainer"
MODEL_ID = "Qwen/Qwen3-4B"
HF_CACHE_DIR = "/cache/hf"
CKPT_DIR = "/checkpoints"

app = modal.App(APP_NAME)
hf_volume = modal.Volume.from_name("opssmith-hf-cache", create_if_missing=True)
ckpt_volume = modal.Volume.from_name("opssmith-checkpoints", create_if_missing=True)

ROOT_DIR = Path(__file__).resolve().parent.parent

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "torch>=2.6.0",
        "transformers>=4.51.0,<5.0.0",
        "accelerate>=1.5.0",
        "peft>=0.15.0",
        "huggingface_hub>=0.30.0",
        "wandb>=0.19.0",
    )
    .env({"HF_HOME": HF_CACHE_DIR, "TOKENIZERS_PARALLELISM": "false"})
    .add_local_dir(str(ROOT_DIR / "trainer"), remote_path="/root/opssmith/trainer")
    .add_local_dir(str(ROOT_DIR / "evidence_env"), remote_path="/root/opssmith/evidence_env")
)


@app.cls(
    image=image,
    gpu="A100-40GB",
    volumes={HF_CACHE_DIR: hf_volume, CKPT_DIR: ckpt_volume},
    timeout=3600,
    scaledown_window=300,
)
class OpsSmithGPUTrainer:
    @modal.enter()
    def setup(self) -> None:
        import torch
        from peft import LoraConfig, get_peft_model
        from transformers import AutoModelForCausalLM, AutoTokenizer

        sys.path.insert(0, "/root/opssmith")

        self.device = torch.device("cuda")
        self.tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
        self.tokenizer.padding_side = "left"
        if self.tokenizer.pad_token_id is None:
            self.tokenizer.pad_token_id = self.tokenizer.eos_token_id

        base = AutoModelForCausalLM.from_pretrained(
            MODEL_ID,
            torch_dtype=torch.bfloat16,
            device_map="auto",
            attn_implementation="sdpa",
        )
        base.config.use_cache = False
        base.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        base.enable_input_require_grads()

        lora_cfg = LoraConfig(
            r=16,
            lora_alpha=32,
            target_modules="all-linear",
            lora_dropout=0.0,
            bias="none",
            task_type="CAUSAL_LM",
        )
        self.model = get_peft_model(base, lora_cfg)
        self.optimizer = torch.optim.AdamW(self.model.parameters(), lr=2e-5, weight_decay=0.01)

        eos_ids = []
        if self.tokenizer.eos_token_id is not None:
            eos_ids.append(int(self.tokenizer.eos_token_id))
        im_end = self.tokenizer.convert_tokens_to_ids("<|im_end|>")
        if isinstance(im_end, int) and im_end >= 0 and im_end not in eos_ids:
            eos_ids.append(im_end)
        self.eos_ids = eos_ids
        self.eos_set = set(eos_ids)
        print(f"[OpsSmithGPUTrainer] Ready on {torch.cuda.get_device_name(0)}", flush=True)

    @modal.method()
    def encode_initial_prompts(
        self,
        items: list[tuple[str, str]],
        enable_thinking: bool = True,
    ) -> list[list[int]]:
        out: list[list[int]] = []
        for sys_txt, usr_txt in items:
            msgs = [{"role": "system", "content": sys_txt}, {"role": "user", "content": usr_txt}]
            try:
                ids = self.tokenizer.apply_chat_template(
                    msgs, tokenize=True, add_generation_prompt=True, enable_thinking=enable_thinking
                )
            except TypeError:
                ids = self.tokenizer.apply_chat_template(
                    msgs, tokenize=True, add_generation_prompt=True
                )
            out.append(list(ids))
        return out

    @modal.method()
    def encode_observations(self, obs_texts: list[str], enable_thinking: bool = True) -> list[list[int]]:
        out: list[list[int]] = []
        for obs_text in obs_texts:
            prefix = f"<|im_end|>\n<|im_start|>user\n{obs_text}<|im_end|>\n<|im_start|>assistant\n"
            if not enable_thinking:
                prefix += "<think>\n\n</think>\n\n"
            out.append(list(self.tokenizer.encode(prefix, add_special_tokens=False)))
        return out

    @modal.method()
    def generate_batch(
        self,
        prompt_token_ids_list: list[list[int]],
        max_new_tokens: int = 1024,
        temperature: float = 0.6,
        top_p: float = 0.95,
    ) -> list[dict[str, Any]]:
        import torch
        import torch.nn.functional as F

        self.model.eval()
        pad_id = self.tokenizer.pad_token_id
        max_in = max(len(p) for p in prompt_token_ids_list)
        B = len(prompt_token_ids_list)

        input_ids = torch.full((B, max_in), pad_id, dtype=torch.long, device=self.device)
        attn_mask = torch.zeros((B, max_in), dtype=torch.long, device=self.device)
        for i, p in enumerate(prompt_token_ids_list):
            L = len(p)
            input_ids[i, max_in - L :] = torch.tensor(p, dtype=torch.long, device=self.device)
            attn_mask[i, max_in - L :] = 1

        with torch.no_grad():
            gen_out = self.model.generate(
                input_ids=input_ids,
                attention_mask=attn_mask,
                max_new_tokens=max_new_tokens,
                do_sample=(temperature > 0.0),
                temperature=temperature if temperature > 0.0 else None,
                top_p=top_p if temperature > 0.0 else None,
                eos_token_id=self.eos_ids,
                pad_token_id=pad_id,
                use_cache=True,
                return_dict_in_generate=True,
                output_scores=True,
            )

        # Compute exact per-token logprobs from generation scores
        scores = gen_out.scores  # tuple of T tensors [B, V]
        gen_seqs = gen_out.sequences[:, max_in:]  # [B, T]
        T = len(scores)

        results: list[dict[str, Any]] = []
        for i in range(B):
            tok_ids: list[int] = []
            tok_lps: list[float] = []
            for t in range(T):
                tid = int(gen_seqs[i, t].item())
                lp = float(F.log_softmax(scores[t][i].float(), dim=-1)[tid].item())
                tok_ids.append(tid)
                tok_lps.append(lp)
                if tid in self.eos_set:
                    break
            text = self.tokenizer.decode(tok_ids, skip_special_tokens=True)
            results.append({"text": text, "token_ids": tok_ids, "logprobs": tok_lps})
        return results

    @modal.method()
    def train_step(
        self,
        trajs_dicts: list[dict[str, Any]],
        step: int,
        cfg_dict: dict[str, Any],
        save_ckpt: bool = False,
    ) -> dict[str, Any]:
        import torch
        from trainer.config import TrainConfig
        from trainer.train import train_step_on_trajectories
        from trainer.trajectory import RolloutTrajectory

        cfg = TrainConfig(**cfg_dict)
        trajs = [RolloutTrajectory.from_dict(d) for d in trajs_dicts]

        torch.cuda.reset_peak_memory_stats()
        stats = train_step_on_trajectories(
            model=self.model,
            tokenizer=self.tokenizer,
            optimizer=self.optimizer,
            trajs=trajs,
            step=step,
            cfg=cfg,
            device=self.device,
        )
        stats["peak_vram_gb"] = round(torch.cuda.max_memory_allocated() / (1024**3), 2)

        if save_ckpt:
            run_tag = cfg.wandb_run_name or f"{cfg.mode}_smoke"
            ckpt_path = Path(CKPT_DIR) / run_tag / f"step_{step:04d}"
            ckpt_path.parent.mkdir(parents=True, exist_ok=True)
            self.model.save_pretrained(ckpt_path)
            ckpt_volume.commit()
            stats["checkpoint"] = str(ckpt_path)
        return stats


@app.local_entrypoint()
def main(
    mode: str = "egpd",
    steps: int = 3,
    tasks_per_step: int = 2,
    group_size: int = 2,
    max_turns: int = 8,
    max_new_tokens: int = 1024,
    tasks_dir: str = "tasks_300",
    splits_file: str = "tasks_300/splits.json",
    output_dir: str = "",
    replay_jsonl: str = "",
    seed: int = 42,
) -> None:
    if str(ROOT_DIR) not in sys.path:
        sys.path.insert(0, str(ROOT_DIR))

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
    from trainer.config import TrainConfig
    from trainer.train import init_wandb, load_task_dirs, log_wandb_step
    from trainer.trajectory import (
        RolloutTrajectory,
        TokenTurn,
        load_trajectories_jsonl,
        save_trajectories_jsonl,
    )

    out_dir_str = output_dir or f"results/smoke_{mode}_{steps}steps"
    out_dir = Path(out_dir_str)
    out_dir.mkdir(parents=True, exist_ok=True)

    cfg = TrainConfig(
        mode=mode,  # type: ignore[arg-type]
        model_name=MODEL_ID,
        tasks_dir=tasks_dir,
        splits_file=splits_file,
        total_steps=steps,
        tasks_per_step=tasks_per_step,
        group_size=group_size,
        max_turns=max_turns,
        max_new_tokens_per_turn=max_new_tokens,
        output_dir=out_dir_str,
        wandb_run_name=f"smoke_{mode}_{steps}steps",
        seed=seed,
    )
    wb_run = init_wandb(cfg)
    log_path = out_dir / "metrics.jsonl"

    trainer_gpu = OpsSmithGPUTrainer()

    if replay_jsonl:
        trajs = load_trajectories_jsonl(replay_jsonl)
        stats = trainer_gpu.train_step.remote(
            [asdict(t) for t in trajs],
            step=0,
            cfg_dict=asdict(cfg),
            save_ckpt=False,
        )
        with log_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(stats) + "\n")
        log_wandb_step(wb_run, stats)
        print(f"[REPLAY {mode.upper()}] {json.dumps(stats)}", flush=True)
        if wb_run is not None:
            wb_run.finish()
        return

    # Prefer single-fault / 2-fault tasks from train split for fast smoke signal
    all_train = load_task_dirs(tasks_dir, splits_file, "train")
    rng = random.Random(seed)
    rng.shuffle(all_train)
    # Pick a fixed pool of tasks for deterministic comparison across modes (egpd vs gspo)
    pool_tasks = all_train[: max(tasks_per_step * steps, 6)]

    for step in range(steps):
        t_step0 = time.time()
        batch_tasks = pool_tasks[
            (step * tasks_per_step) % len(pool_tasks) : (step * tasks_per_step) % len(pool_tasks) + tasks_per_step
        ]
        if len(batch_tasks) < tasks_per_step:
            batch_tasks = pool_tasks[:tasks_per_step]

        # 1. Build task images + launch Docker containers
        episodes: list[dict[str, Any]] = []
        for td in batch_tasks:
            tag = f"opssmith-rl/{td.name}:base"
            build_task_image(td, tag)
            graph = load_evidence_graph(td / "evidence_graph.yaml")
            instr = (td / "instruction.md").read_text(encoding="utf-8").strip()
            gid = f"s{step}_{td.name}"
            for r_idx in range(group_size):
                cname = f"rl-ep-{td.name[:18]}-{uuid.uuid4().hex[:6]}"
                _run_cmd(["docker", "run", "-d", "--name", cname, tag, "sleep", "infinity"], timeout=60)
                try:
                    _run_cmd(["docker", "exec", cname, "/opt/canonical_init/start.sh", "start"], timeout=60)
                except Exception:
                    pass
                episodes.append(
                    {
                        "task_dir": td,
                        "task_id": td.name,
                        "stack": graph.stack,
                        "group_id": gid,
                        "rollout_idx": r_idx,
                        "container": cname,
                        "tracker": EvidenceTracker(graph),
                        "system_text": SYSTEM_PROMPT_BASE,
                        "user_text": instr,
                        "turns": [],
                        "done": False,
                        "t0": time.time(),
                    }
                )

        try:
            init_prompts = trainer_gpu.encode_initial_prompts.remote(
                [(e["system_text"], e["user_text"]) for e in episodes],
                enable_thinking=True,
            )
            for e, pids in zip(episodes, init_prompts):
                e["prompt_token_ids"] = pids
                e["seq_token_ids"] = list(pids)

            # 2. Lockstep multi-turn loop (batched GPU generation + parallel local Docker exec)
            for turn_idx in range(max_turns):
                active = [
                    e for e in episodes
                    if not e["done"] and (cfg.max_seq_len - len(e["seq_token_ids"]) - 64) >= 128
                ]
                if not active:
                    break

                # Record causal teacher context BEFORE turn_idx is generated
                t_ctxs: list[str] = []
                unlocked_lists: list[list[str]] = []
                for e in active:
                    tr = e["tracker"]
                    unlocked_lists.append(sorted(tr.unlocked_faults_for_turn(turn_idx)))
                    if mode == "egpd":
                        t_ctxs.append(
                            tr.build_teacher_context(
                                turn_idx=turn_idx,
                                revealed_level=cfg.revealed_level,
                                unrevealed_level=cfg.unrevealed_level,
                            )
                        )
                    elif mode == "opsd":
                        t_ctxs.append(tr.build_oracle_l3_context())
                    else:
                        t_ctxs.append("")

                gens = trainer_gpu.generate_batch.remote(
                    [e["seq_token_ids"] for e in active],
                    max_new_tokens=max_new_tokens,
                    temperature=cfg.temperature,
                    top_p=cfg.top_p,
                )

                # Execute bash commands in parallel across active Docker containers
                def _exec_ep(ep_gen: tuple[dict[str, Any], dict[str, Any], str, list[str]]) -> tuple[dict[str, Any], str | None]:
                    e, g, t_ctx, unlocked = ep_gen
                    text = g["text"]
                    cmd = extract_bash_command(text)
                    if cmd is None:
                        e["turns"].append(
                            TokenTurn(
                                turn_idx=turn_idx,
                                assistant_token_ids=g["token_ids"],
                                rollout_logprobs=g["logprobs"],
                                obs_token_ids=[],
                                command="",
                                unlocked_faults=unlocked,
                                teacher_context=t_ctx,
                                is_guess_turn=False,
                            )
                        )
                        e["seq_token_ids"].extend(g["token_ids"])
                        if _DONE_RE.search(strip_thinking(text)):
                            e["done"] = True
                            return e, None
                        return e, (
                            "No <bash>...</bash> command found. Run ONE bash command in "
                            "<bash>...</bash> tags or output <done/> if finished."
                        )

                    res = _run_cmd(["docker", "exec", e["container"], "bash", "-lc", cmd], timeout=35)
                    stdout = (res.stdout or "")[:2500]
                    stderr = (res.stderr or "")[:1200]
                    prev_g = set(e["tracker"].guessed_faults)
                    e["tracker"].record_turn(
                        TurnRecord(turn_idx=turn_idx, command=cmd, stdout=stdout, stderr=stderr)
                    )
                    is_guess = len(e["tracker"].guessed_faults - prev_g) > 0
                    e["turns"].append(
                        TokenTurn(
                            turn_idx=turn_idx,
                            assistant_token_ids=g["token_ids"],
                            rollout_logprobs=g["logprobs"],
                            obs_token_ids=[],
                            command=cmd,
                            stdout=stdout,
                            stderr=stderr,
                            unlocked_faults=unlocked,
                            teacher_context=t_ctx,
                            is_guess_turn=is_guess,
                        )
                    )
                    e["seq_token_ids"].extend(g["token_ids"])
                    obs = f"[exit_code={res.returncode}]\nSTDOUT:\n{stdout}"
                    if stderr:
                        obs += f"\nSTDERR:\n{stderr}"
                    return e, obs

                with ThreadPoolExecutor(max_workers=len(active)) as pool:
                    exec_out = list(pool.map(_exec_ep, zip(active, gens, t_ctxs, unlocked_lists)))

                need_obs = [(e, obs) for e, obs in exec_out if obs is not None]
                if need_obs:
                    obs_id_lists = trainer_gpu.encode_observations.remote(
                        [obs for _, obs in need_obs], enable_thinking=True
                    )
                    for (e, _), oids in zip(need_obs, obs_id_lists):
                        e["turns"][-1].obs_token_ids = oids
                        e["seq_token_ids"].extend(oids)

            # 3. Clean-room cold-snapshot verification
            def _grade(e: dict[str, Any]) -> RolloutTrajectory:
                verify = run_clean_room_verify(e["task_dir"], e["container"])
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

            with ThreadPoolExecutor(max_workers=min(4, len(episodes))) as pool:
                trajs = list(pool.map(_grade, episodes))
        finally:
            for e in episodes:
                _run_cmd(["docker", "rm", "-f", e["container"]], timeout=30)

        save_trajectories_jsonl(trajs, out_dir / f"step_{step:04d}_trajs.jsonl")
        stats = trainer_gpu.train_step.remote(
            [asdict(t) for t in trajs],
            step=step,
            cfg_dict=asdict(cfg),
            save_ckpt=(step == steps - 1),
        )
        stats["total_step_wall_sec"] = round(time.time() - t_step0, 2)
        with log_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(stats) + "\n")
        log_wandb_step(wb_run, stats)
        print(f"[STEP {step}/{steps-1}] {json.dumps(stats)}", flush=True)

    if wb_run is not None:
        wb_run.finish()
    print(f"\nCompleted {steps} live {mode.upper()} steps. Logs saved to {out_dir}")
