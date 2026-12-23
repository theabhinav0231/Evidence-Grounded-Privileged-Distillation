#!/usr/bin/env python3
"""Colab Pro GPU Throughput, VRAM Headroom & CU/hr Calibration Benchmark.

Run this on Colab L4, G4, A100-40GB, and A100-80GB during the expiring-CU sprint to measure:
  1. Exact GPU hardware & VRAM.
  2. Qwen3-4B vLLM generation throughput (tokens/sec across batch sizes 1, 8, 16).
  3. Single-GPU LoRA (r=16, all-linear) forward+backward memory & step time on 4k/8k sequences.
  4. Wall-clock duration so you can record exact Colab Compute Units consumed per hour.

Example (inside a Colab cell):
  !pip install -q vllm peft transformers accelerate bitsandbytes liger-kernel
  !python scripts/colab_cu_benchmark.py --model Qwen/Qwen3-4B --seq-len 4096 --lora-steps 5
"""

from __future__ import annotations

import argparse
import gc
import json
import time
from typing import Any

import torch


def gpu_info() -> dict[str, Any]:
    if not torch.cuda.is_available():
        return {"cuda_available": False}
    props = torch.cuda.get_device_properties(0)
    return {
        "cuda_available": True,
        "name": props.name,
        "vram_gb": round(props.total_memory / (1024**3), 2),
        "bf16_supported": torch.cuda.is_bf16_supported(),
        "torch_version": torch.__version__,
        "cuda_version": torch.version.cuda,
    }


def bench_vllm_inference(model: str, batch_sizes: list[int], max_tokens: int) -> dict[str, Any]:
    from vllm import LLM, SamplingParams

    t_load0 = time.time()
    llm = LLM(
        model=model,
        dtype="bfloat16",
        gpu_memory_utilization=0.80,
        max_model_len=8192,
        enforce_eager=False,
    )
    load_sec = round(time.time() - t_load0, 2)

    prompt = (
        "You are a Linux SRE debugging a FastAPI + SQLite service returning HTTP 500 under concurrent POST /items. "
        "Explain your first 3 diagnostic bash commands step by step."
    )
    sp = SamplingParams(temperature=0.0, max_tokens=max_tokens)

    results: dict[str, Any] = {"load_sec": load_sec, "batches": {}}
    for bs in batch_sizes:
        prompts = [prompt] * bs
        t0 = time.time()
        outputs = llm.generate(prompts, sp)
        dt = time.time() - t0
        gen_tokens = sum(len(o.outputs[0].token_ids) for o in outputs)
        results["batches"][str(bs)] = {
            "elapsed_sec": round(dt, 2),
            "generated_tokens": gen_tokens,
            "tok_per_sec": round(gen_tokens / max(dt, 1e-6), 1),
        }

    del llm
    gc.collect()
    torch.cuda.empty_cache()
    return results


def bench_lora_train(model: str, seq_len: int, steps: int, rank: int) -> dict[str, Any]:
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM

    torch.cuda.reset_peak_memory_stats()
    t0 = time.time()
    base = AutoModelForCausalLM.from_pretrained(
        model,
        torch_dtype=torch.bfloat16,
        device_map="auto",
        attn_implementation="sdpa",
    )
    base.gradient_checkpointing_enable()
    lora_cfg = LoraConfig(
        r=rank,
        lora_alpha=rank * 2,
        target_modules="all-linear",
        lora_dropout=0.0,
        bias="none",
        task_type="CAUSAL_LM",
    )
    peft_model = get_peft_model(base, lora_cfg)
    peft_model.train()
    opt = torch.optim.AdamW(peft_model.parameters(), lr=2e-5)

    vocab_size = base.config.vocab_size
    step_times: list[float] = []
    for _ in range(steps):
        input_ids = torch.randint(10, vocab_size - 10, (1, seq_len), device="cuda")
        ts = time.time()
        out = peft_model(input_ids=input_ids, labels=input_ids)
        out.loss.backward()
        opt.step()
        opt.zero_grad(set_to_none=True)
        torch.cuda.synchronize()
        step_times.append(round(time.time() - ts, 2))

    peak_gb = round(torch.cuda.max_memory_allocated() / (1024**3), 2)
    total_sec = round(time.time() - t0, 2)

    del peft_model, base, opt
    gc.collect()
    torch.cuda.empty_cache()
    return {
        "seq_len": seq_len,
        "lora_rank": rank,
        "steps": steps,
        "step_times_sec": step_times,
        "mean_step_sec": round(sum(step_times) / max(len(step_times), 1), 2),
        "peak_vram_gb": peak_gb,
        "total_sec": total_sec,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark Qwen3-4B vLLM + LoRA on Colab GPUs.")
    parser.add_argument("--model", type=str, default="Qwen/Qwen3-4B")
    parser.add_argument("--skip-vllm", action="store_true")
    parser.add_argument("--skip-lora", action="store_true")
    parser.add_argument("--seq-len", type=int, default=4096)
    parser.add_argument("--lora-steps", type=int, default=5)
    parser.add_argument("--lora-rank", type=int, default=16)
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--out", type=str, default="colab_bench_result.json")
    args = parser.parse_args()

    t_start = time.time()
    report: dict[str, Any] = {
        "started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t_start)),
        "gpu": gpu_info(),
        "model": args.model,
    }
    print("GPU:", json.dumps(report["gpu"], indent=2), flush=True)

    if not args.skip_vllm:
        print("\n[1/2] Running vLLM inference throughput benchmark...", flush=True)
        report["vllm"] = bench_vllm_inference(args.model, [1, 8, 16], args.max_tokens)
        print(json.dumps(report["vllm"], indent=2), flush=True)

    if not args.skip_lora:
        print("\n[2/2] Running LoRA forward+backward VRAM & step-time benchmark...", flush=True)
        report["lora"] = bench_lora_train(args.model, args.seq_len, args.lora_steps, args.lora_rank)
        print(json.dumps(report["lora"], indent=2), flush=True)

    report["total_wall_sec"] = round(time.time() - t_start, 2)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(f"\nDone in {report['total_wall_sec']}s ({report['total_wall_sec']/60:.2f} min). Saved to {args.out}")
    print("Record Colab Compute Units BEFORE and AFTER to compute exact CU/hr:")
    print("  CU_per_hr = (CU_before - CU_after) / (total_wall_sec / 3600)")


if __name__ == "__main__":
    main()
