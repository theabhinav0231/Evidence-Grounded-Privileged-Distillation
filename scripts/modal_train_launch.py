#!/usr/bin/env python3
"""Production Modal A100-40GB Launcher for OpsSmith-EG Multi-Turn RL Training.

Runs `scripts/colab_train_runner.py` (vLLM bfloat16 + sleep(level=1) + CPU-offloaded
PyTorch LoRA trainer + 16-wide Modal Sandboxes + live W&B + HF Hub checkpointing)
directly on a Modal A100-40GB with persistent HF cache & checkpoint volumes.

Usage:
  modal run --detach scripts/modal_train_launch.py --mode egpd --steps 60 --save-every 5 \
      --hf-repo abhinav0231/opssmith-eg-qwen3-4b-egpd --wandb-name tier0_egpd_4b_60steps_s42
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

import modal

APP_NAME = "opssmith-eg-train"
HF_CACHE_DIR = "/cache/hf"
CKPT_DIR = "/checkpoints"

app = modal.App(APP_NAME)
hf_volume = modal.Volume.from_name("opssmith-hf-cache", create_if_missing=True)
ckpt_volume = modal.Volume.from_name("opssmith-checkpoints", create_if_missing=True)

ROOT_DIR = Path(__file__).resolve().parent.parent


def _load_local_credentials() -> dict[str, str]:
    """Read local W&B, HF, and Modal credentials on the host (never stored in repo)."""
    creds: dict[str, str] = {}
    home = Path.home()

    # 1. Hugging Face token
    hf_tok = os.environ.get("HF_TOKEN", "").strip()
    if not hf_tok:
        p = home / ".cache" / "huggingface" / "token"
        if p.exists():
            hf_tok = p.read_text(encoding="utf-8").strip()
    if hf_tok:
        creds["HF_TOKEN"] = hf_tok

    # 2. Weights & Biases API key (from env or _netrc / .netrc via stdlib netrc)
    wb_key = os.environ.get("WANDB_API_KEY", "").strip()
    wb_base_url = os.environ.get("WANDB_BASE_URL", "").strip()
    if not wb_key:
        import netrc

        for fname in ("_netrc", ".netrc"):
            p = home / fname
            if p.exists():
                try:
                    n = netrc.netrc(str(p))
                    for host in ("api.wandb.ai", "api.forge.coreweave.com"):
                        if host in n.hosts and n.hosts[host][2]:
                            wb_key = n.hosts[host][2].strip()
                            if host != "api.wandb.ai" and not wb_base_url:
                                wb_base_url = f"https://{host}"
                            break
                except Exception:
                    pass
                if wb_key:
                    break
    if wb_key:
        creds["WANDB_API_KEY"] = wb_key
    if wb_base_url:
        creds["WANDB_BASE_URL"] = wb_base_url

    # 3. Modal token (for spawning Modal Sandboxes from inside the Modal GPU container)
    m_id = os.environ.get("MODAL_TOKEN_ID", "").strip()
    m_sec = os.environ.get("MODAL_TOKEN_SECRET", "").strip()
    if not (m_id and m_sec):
        mtoml = home / ".modal.toml"
        if mtoml.exists():
            txt = mtoml.read_text(encoding="utf-8", errors="replace")
            # Parse active profile (or first profile with token_id/token_secret)
            blocks = re.split(r"(?m)^\[([^\]]+)\]\s*$", txt)
            chosen: tuple[str, str] | None = None
            for i in range(1, len(blocks), 2):
                body = blocks[i + 1]
                tid = re.search(r'token_id\s*=\s*"([^"]+)"', body)
                tsec = re.search(r'token_secret\s*=\s*"([^"]+)"', body)
                if tid and tsec:
                    if re.search(r"active\s*=\s*true", body):
                        chosen = (tid.group(1), tsec.group(1))
                        break
                    if chosen is None:
                        chosen = (tid.group(1), tsec.group(1))
            if chosen:
                m_id, m_sec = chosen
    if m_id and m_sec:
        creds["MODAL_TOKEN_ID"] = m_id
        creds["MODAL_TOKEN_SECRET"] = m_sec

    return creds


runtime_secrets = [
    modal.Secret.from_dict(_load_local_credentials() if modal.is_local() else {})
]

# Reuse exact base pip layer from scripts/modal_bench.py for instant layer cache hit
image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "vllm>=0.8.5",
        "transformers>=4.51.0,<5.0.0",
        "accelerate>=1.5.0",
        "peft>=0.15.0",
        "huggingface_hub>=0.30.0",
    )
    .pip_install("wandb>=0.19.0", "pyyaml>=6.0", "modal>=1.0.0")
    .env({
        "HF_HOME": HF_CACHE_DIR,
        "TOKENIZERS_PARALLELISM": "false",
        "VLLM_USE_FLASHINFER_SAMPLER": "0",
        "PYTHONUNBUFFERED": "1",
    })
    .add_local_dir(str(ROOT_DIR / "trainer"), remote_path="/root/opssmith/trainer")
    .add_local_dir(str(ROOT_DIR / "evidence_env"), remote_path="/root/opssmith/evidence_env")
    .add_local_dir(str(ROOT_DIR / "scripts"), remote_path="/root/opssmith/scripts")
    .add_local_dir(str(ROOT_DIR / "tasks_300"), remote_path="/root/opssmith/tasks_300")
)


@app.function(
    image=image,
    gpu="A100-40GB",
    cpu=4.0,
    memory=32768,
    volumes={HF_CACHE_DIR: hf_volume, CKPT_DIR: ckpt_volume},
    secrets=runtime_secrets,
    timeout=21600,
)
def run_training(
    mode: str = "egpd",
    model: str = "Qwen/Qwen3-4B",
    teacher_model: str = "",
    steps: int = 60,
    tasks_per_step: int = 4,
    group_size: int = 4,
    max_turns: int = 10,
    max_new_tokens: int = 1536,
    max_new_tokens_turn0: int = 2048,
    lora_r: int = 16,
    lr: float = 1e-5,
    lambda_init: float = 0.25,
    lambda_floor: float = 0.05,
    save_every: int = 5,
    hf_repo: str = "abhinav0231/opssmith-eg-qwen3-4b-egpd",
    resume_from_hf: str = "",
    start_step: int = 0,
    wandb_project: str = "opssmith-eg",
    wandb_name: str = "",
    seed: int = 42,
) -> dict:
    run_name = wandb_name or f"tier0_{mode}_{steps}steps_s{seed}"
    out_dir = f"{CKPT_DIR}/{run_name}"

    # Verify secrets present (print booleans only, never values)
    print(
        f"[modal-train] Launching {run_name} on A100-40GB | "
        f"HF_TOKEN={bool(os.environ.get('HF_TOKEN'))} "
        f"WANDB_API_KEY={bool(os.environ.get('WANDB_API_KEY'))} "
        f"MODAL_TOKEN_ID={bool(os.environ.get('MODAL_TOKEN_ID'))}",
        flush=True,
    )

    cmd = [
        sys.executable,
        "-u",
        "scripts/colab_train_runner.py",
        "--mode", mode,
        "--model", model,
        "--steps", str(steps),
        "--tasks-per-step", str(tasks_per_step),
        "--group-size", str(group_size),
        "--max-turns", str(max_turns),
        "--max-new-tokens", str(max_new_tokens),
        "--max-new-tokens-turn0", str(max_new_tokens_turn0),
        "--lora-r", str(lora_r),
        "--lr", str(lr),
        "--lambda-init", str(lambda_init),
        "--lambda-floor", str(lambda_floor),
        "--save-every", str(save_every),
        "--output-dir", out_dir,
        "--wandb-project", wandb_project,
        "--wandb-name", run_name,
        "--seed", str(seed),
    ]
    if teacher_model:
        cmd += ["--teacher-model", teacher_model]
    if hf_repo:
        cmd += ["--hf-repo", hf_repo]
    if resume_from_hf:
        cmd += ["--resume-from-hf", resume_from_hf, "--start-step", str(start_step)]

    try:
        proc = subprocess.run(cmd, cwd="/root/opssmith")
        rc = proc.returncode
    finally:
        hf_volume.commit()
        ckpt_volume.commit()

    if rc != 0:
        raise RuntimeError(f"colab_train_runner.py exited with code {rc}")
    return {"status": "ok", "run_name": run_name, "out_dir": out_dir, "steps": steps}


@app.local_entrypoint()
def main(
    mode: str = "egpd",
    model: str = "Qwen/Qwen3-4B",
    teacher_model: str = "",
    steps: int = 60,
    tasks_per_step: int = 4,
    group_size: int = 4,
    max_turns: int = 10,
    max_new_tokens: int = 1536,
    max_new_tokens_turn0: int = 2048,
    lora_r: int = 16,
    lr: float = 1e-5,
    lambda_init: float = 0.25,
    lambda_floor: float = 0.05,
    save_every: int = 5,
    hf_repo: str = "abhinav0231/opssmith-eg-qwen3-4b-egpd",
    resume_from_hf: str = "",
    start_step: int = 0,
    wandb_project: str = "opssmith-eg",
    wandb_name: str = "",
    seed: int = 42,
) -> None:
    res = run_training.remote(
        mode=mode,
        model=model,
        teacher_model=teacher_model,
        steps=steps,
        tasks_per_step=tasks_per_step,
        group_size=group_size,
        max_turns=max_turns,
        max_new_tokens=max_new_tokens,
        max_new_tokens_turn0=max_new_tokens_turn0,
        lora_r=lora_r,
        lr=lr,
        lambda_init=lambda_init,
        lambda_floor=lambda_floor,
        save_every=save_every,
        hf_repo=hf_repo,
        resume_from_hf=resume_from_hf,
        start_step=start_step,
        wandb_project=wandb_project,
        wandb_name=wandb_name,
        seed=seed,
    )
    print(f"[modal-train] Complete: {res}", flush=True)
