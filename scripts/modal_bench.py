#!/usr/bin/env python3
"""Modal A100-40GB Benchmark & Real Qwen3-4B EGPD Trainer Smoke Test.

Runs on Modal (`gpu="A100-40GB"`) with a persistent HuggingFace cache volume
(`opssmith-hf-cache`) so Qwen/Qwen3-4B is downloaded only once and reused.

Measures:
  1. vLLM inference throughput (batch sizes 1, 8, 16) on Qwen/Qwen3-4B.
  2. LoRA (r=16, all-linear, bf16, grad checkpointing) VRAM & step time at 4096 and 8192 tokens.
  3. End-to-end EGPD teacher-grouped forward + student backward step on real Qwen/Qwen3-4B weights.

Usage:
  modal run scripts/modal_bench.py
"""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

import modal

APP_NAME = "opssmith-eg-bench"
MODEL_ID = "Qwen/Qwen3-4B"
HF_CACHE_DIR = "/cache/hf"

app = modal.App(APP_NAME)
hf_volume = modal.Volume.from_name("opssmith-hf-cache", create_if_missing=True)

ROOT_DIR = Path(__file__).resolve().parent.parent

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "vllm>=0.8.5",
        "transformers>=4.51.0,<5.0.0",
        "accelerate>=1.5.0",
        "peft>=0.15.0",
        "huggingface_hub>=0.30.0",
    )
    .env({
        "HF_HOME": HF_CACHE_DIR,
        "TOKENIZERS_PARALLELISM": "false",
        "VLLM_USE_FLASHINFER_SAMPLER": "0",
    })
    .add_local_dir(str(ROOT_DIR / "trainer"), remote_path="/root/opssmith/trainer")
    .add_local_dir(str(ROOT_DIR / "evidence_env"), remote_path="/root/opssmith/evidence_env")
)


@app.function(
    image=image,
    gpu="A100-40GB",
    volumes={HF_CACHE_DIR: hf_volume},
    timeout=1800,
)
def run_benchmark(
    model_id: str = MODEL_ID,
    lora_rank: int = 16,
    skip_vllm: bool = False,
) -> dict[str, Any]:
    import gc
    import sys
    import torch

    sys.path.insert(0, "/root/opssmith")

    t_start = time.time()
    props = torch.cuda.get_device_properties(0)
    report: dict[str, Any] = {
        "model": model_id,
        "gpu": {
            "name": props.name,
            "vram_gb": round(props.total_memory / (1024**3), 2),
            "bf16_supported": torch.cuda.is_bf16_supported(),
            "torch": torch.__version__,
        },
    }
    print("GPU:", json.dumps(report["gpu"]), flush=True)

    # 1. vLLM throughput benchmark
    if not skip_vllm:
        from vllm import LLM, SamplingParams

        print("[1/3] Benchmarking vLLM inference...", flush=True)
        t0 = time.time()
        llm = LLM(
            model=model_id,
            dtype="bfloat16",
            gpu_memory_utilization=0.80,
            max_model_len=8192,
        )
        load_sec = round(time.time() - t0, 2)
        prompt = (
            "You are a Linux SRE debugging a FastAPI + SQLite service returning HTTP 500 under "
            "concurrent POST /items. Explain your first 3 diagnostic bash commands step by step."
        )
        sp = SamplingParams(temperature=0.6, top_p=0.95, max_tokens=256)
        batches: dict[str, Any] = {}
        for bs in (1, 8, 16):
            tb = time.time()
            outs = llm.generate([prompt] * bs, sp)
            dt = time.time() - tb
            gen_toks = sum(len(o.outputs[0].token_ids) for o in outs)
            batches[str(bs)] = {
                "elapsed_sec": round(dt, 2),
                "generated_tokens": gen_toks,
                "tok_per_sec": round(gen_toks / max(dt, 1e-6), 1),
            }
        report["vllm"] = {"load_sec": load_sec, "batches": batches}
        print("vLLM:", json.dumps(report["vllm"]), flush=True)
        del llm
        gc.collect()
        torch.cuda.empty_cache()

    # 2. LoRA forward+backward VRAM & step time at 4k and 8k
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    print("[2/3] Benchmarking LoRA r=16 (4096 & 8192 seq_len)...", flush=True)
    tokenizer = AutoTokenizer.from_pretrained(model_id)
    base = AutoModelForCausalLM.from_pretrained(
        model_id,
        torch_dtype=torch.bfloat16,
        device_map="auto",
        attn_implementation="sdpa",
    )
    base.config.use_cache = False
    base.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    base.enable_input_require_grads()
    lora_cfg = LoraConfig(
        r=lora_rank,
        lora_alpha=lora_rank * 2,
        target_modules="all-linear",
        lora_dropout=0.0,
        bias="none",
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(base, lora_cfg)
    model.train()
    opt = torch.optim.AdamW(model.parameters(), lr=2e-5)

    lora_res: dict[str, Any] = {}
    vocab_size = base.config.vocab_size
    for seq_len in (4096, 8192):
        torch.cuda.reset_peak_memory_stats()
        times: list[float] = []
        for _ in range(3):
            x = torch.randint(10, vocab_size - 10, (1, seq_len), device="cuda")
            ts = time.time()
            out = model(input_ids=x, labels=x, use_cache=False)
            out.loss.backward()
            opt.step()
            opt.zero_grad(set_to_none=True)
            torch.cuda.synchronize()
            times.append(round(time.time() - ts, 2))
        lora_res[str(seq_len)] = {
            "step_times_sec": times,
            "mean_step_sec": round(sum(times) / len(times), 2),
            "peak_vram_gb": round(torch.cuda.max_memory_allocated() / (1024**3), 2),
        }
    report["lora"] = lora_res
    print("LoRA:", json.dumps(report["lora"]), flush=True)

    # 3. Real Qwen3-4B EGPD teacher-grouped + student backward step smoke test
    from trainer.config import TrainConfig
    from trainer.train import train_step_on_trajectories
    from trainer.trajectory import RolloutTrajectory, TokenTurn

    print("[3/3] Running real Qwen3-4B EGPD step (4 trajectories, 2 teacher contexts each)...", flush=True)
    torch.cuda.reset_peak_memory_stats()
    sys_txt = "You are a Linux SRE debugging a broken service."
    usr_txt = "GET /api/items returns HTTP 500. Inspect logs and fix the issue."
    prompt_ids = list(
        tokenizer.apply_chat_template(
            [{"role": "system", "content": sys_txt}, {"role": "user", "content": usr_txt}],
            tokenize=True,
            add_generation_prompt=True,
            enable_thinking=True,
        )
    )
    t0_ids = tokenizer.encode("<think>Let me check logs.</think>\n<bash>cat /var/log/app/error.log</bash>", add_special_tokens=False)
    obs0_ids = tokenizer.encode("<|im_end|>\n<|im_start|>user\nPoolExhaustedError: max_connections=1<|im_end|>\n<|im_start|>assistant\n", add_special_tokens=False)
    t1_ids = tokenizer.encode("<think>max_connections=1 caused it.</think>\n<bash>sed -i 's/max_connections = 1/max_connections = 16/' /etc/app/config.toml</bash>", add_special_tokens=False)

    trajs = [
        RolloutTrajectory(
            task_id="fastapi_001_pool_exhaustion",
            stack="fastapi_sqlite",
            group_id="s0_fastapi_001",
            rollout_idx=i,
            prompt_token_ids=prompt_ids,
            system_text=sys_txt,
            user_text=usr_txt,
            turns=[
                TokenTurn(
                    turn_idx=0,
                    assistant_token_ids=t0_ids,
                    rollout_logprobs=[-1.5] * len(t0_ids),
                    obs_token_ids=obs0_ids,
                    teacher_context="- [f1 | L1] Inspect the application error log to see why concurrent writes fail.",
                    is_guess_turn=(i == 0),
                ),
                TokenTurn(
                    turn_idx=1,
                    assistant_token_ids=t1_ids,
                    rollout_logprobs=[-1.5] * len(t1_ids),
                    obs_token_ids=[],
                    teacher_context="- [f1 | L3] Raise max_connections in /etc/app/config.toml and restart.",
                    is_guess_turn=False,
                ),
            ],
            reward=1.0 if i == 3 else 0.0,
            passed=(i == 3),
            metrics={"trajectory_has_guess": i == 0, "evidence_coverage": 1.0, "unjustified_success": False},
        )
        for i in range(4)
    ]

    cfg = TrainConfig(mode="egpd", model_name=model_id, total_steps=100, lambda_init=0.5)
    egpd_stats = train_step_on_trajectories(
        model=model,
        tokenizer=tokenizer,
        optimizer=opt,
        trajs=trajs,
        step=0,
        cfg=cfg,
        device=torch.device("cuda"),
    )
    egpd_stats["peak_vram_gb"] = round(torch.cuda.max_memory_allocated() / (1024**3), 2)
    report["egpd_smoke"] = egpd_stats
    print("EGPD smoke:", json.dumps(egpd_stats), flush=True)

    # Persist downloaded HF weights to volume
    hf_volume.commit()
    report["total_wall_sec"] = round(time.time() - t_start, 2)
    return report


@app.local_entrypoint()
def main(skip_vllm: bool = False) -> None:
    report = run_benchmark.remote(skip_vllm=skip_vllm)
    out_path = ROOT_DIR / "results" / "modal_a100_bench.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nSaved Modal benchmark report to {out_path}")
    print(json.dumps(report, indent=2))
