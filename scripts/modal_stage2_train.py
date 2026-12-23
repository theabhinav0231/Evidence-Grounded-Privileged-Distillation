#!/usr/bin/env python3
"""Run EGPD v2 Stage-2 (50-step remediation RL) headless on a Modal A100-80GB GPU.

Usage (from Env/ in Windows PowerShell):
    $env:MODAL_PROFILE="abhinav0231gamer"
    modal run --detach scripts/modal_stage2_train.py

Cost estimate: ~3.5 hrs on A100-80GB ($2.69/hr) + 32 CPU sandboxes (~$1.30) ~= $10.50-$11.50 total.
Auto-terminates GPU the instant Step 49 finishes and pushes checkpoints every 5 steps to:
    https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-s2
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tarfile

import modal


def _build_local_secrets() -> modal.Secret:
    """Gather HF_TOKEN, WANDB_API_KEY, and Modal sandbox creds locally without ever printing them."""
    if not modal.is_local():
        return modal.Secret.from_dict({})

    env_dict: dict[str, str] = {}

    # 1. Hugging Face token (env or ~/.cache/huggingface/token)
    hf_tok = os.environ.get("HF_TOKEN", "").strip()
    if not hf_tok:
        tok_file = Path.home() / ".cache" / "huggingface" / "token"
        if tok_file.exists():
            hf_tok = tok_file.read_text(encoding="utf-8").strip()
    if hf_tok:
        env_dict["HF_TOKEN"] = hf_tok

    # 2. W&B API key (env or ~/.netrc)
    wb_key = os.environ.get("WANDB_API_KEY", "").strip()
    if not wb_key:
        for netrc_name in (".netrc", "_netrc"):
            nf = Path.home() / netrc_name
            if nf.exists():
                txt = nf.read_text(encoding="utf-8", errors="ignore")
                lines = [l.strip() for l in txt.splitlines()]
                for i, line in enumerate(lines):
                    if "coreweave.com" in line or "wandb.ai" in line:
                        for j in range(i, min(i + 4, len(lines))):
                            if lines[j].startswith("password "):
                                wb_key = lines[j].split(None, 1)[1].strip()
                                break
                    if wb_key:
                        break
            if wb_key:
                break
    if wb_key:
        env_dict["WANDB_API_KEY"] = wb_key

    # 3. Modal token for spawning CPU sandboxes from inside the A100 GPU container
    m_id = os.environ.get("MODAL_TOKEN_ID", "").strip()
    m_sec = os.environ.get("MODAL_TOKEN_SECRET", "").strip()
    if not (m_id and m_sec):
        modal_toml = Path.home() / ".modal.toml"
        profile = os.environ.get("MODAL_PROFILE", "abhinav0231gamer").strip()
        if modal_toml.exists():
            in_section = False
            for raw in modal_toml.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw.strip()
                if line.startswith("[") and line.endswith("]"):
                    in_section = line[1:-1].strip() == profile
                    continue
                if in_section and "=" in line:
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k == "token_id" and not m_id:
                        m_id = v
                    elif k == "token_secret" and not m_sec:
                        m_sec = v
    if m_id and m_sec:
        env_dict["MODAL_TOKEN_ID"] = m_id
        env_dict["MODAL_TOKEN_SECRET"] = m_sec

    missing = [k for k in ("HF_TOKEN", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET") if k not in env_dict]
    if missing:
        raise RuntimeError(
            f"Missing required local credentials for Modal Stage-2 launch: {missing}. "
            "Set them in your environment (or ~/.cache/huggingface/token & ~/.modal.toml) and retry."
        )
    return modal.Secret.from_dict(env_dict)


app = modal.App("opssmith-eg-stage2-train")

train_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("git", "curl")
    .pip_install(
        "vllm>=0.8.0",
        "peft>=0.14.0",
        "accelerate>=1.0.0",
        "safetensors>=0.4.5",
        "huggingface_hub>=0.28.0",
        "wandb>=0.19.0",
        "pyyaml>=6.0",
        "modal>=0.73.0",
    )
    .env(
        {
            "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
            "VLLM_ALLOW_LONG_MAX_MODEL_LEN": "1",
            "WANDB_BASE_URL": "https://api.forge.coreweave.com",
            "HF_HOME": "/vol/hf_cache",
            "PYTHONUNBUFFERED": "1",
        }
    )
)

hf_vol = modal.Volume.from_name("opssmith-hf-cache", create_if_missing=True)


@app.function(
    image=train_image,
    gpu="A100-80GB",
    cpu=8.0,
    memory=65536,
    timeout=21600,
    volumes={"/vol/hf_cache": hf_vol},
    secrets=[_build_local_secrets()],
)
def run_stage2(
    steps: int = 50,
    lr: float = 1e-5,
    warmup_steps: int = 3,
    lambda_init: float = 0.15,
    lambda_floor: float = 0.08,
    fallback_gspo_scale: float = 0.25,
    unjustified_reward_scale: float = 0.5,
    action_weight: float = 2.5,
    think_weight: float = 0.6,
    seed: int = 102,
    resume_from_hf: str = "abhinav0231/opssmith-eg-qwen3-4b-egpd-v2",
    hf_repo: str = "abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-s2",
    wandb_name: str = "egpd_v2_stage2_50steps_from_s49_s102",
) -> None:
    from huggingface_hub import hf_hub_download

    workdir = Path("/tmp/opssmith")
    workdir.mkdir(parents=True, exist_ok=True)

    print("=== DOWNLOADING OPSSMITH EGPD V2 STAGE-2 BUNDLE ===", flush=True)
    bundle_path = hf_hub_download(
        repo_id="abhinav0231/opssmith-eg-code",
        filename="opssmith_bundle.tar.gz",
        repo_type="dataset",
        force_download=True,
    )
    with tarfile.open(bundle_path, "r:gz") as tf:
        tf.extractall(workdir)
    print(f"Unpacked bundle to {workdir}", flush=True)

    cmd = [
        sys.executable,
        "-u",
        str(workdir / "scripts" / "colab_train_runner.py"),
        "--mode", "egpd",
        "--model", "Qwen/Qwen3-4B",
        "--teacher-model", "Qwen/Qwen3-8B",
        "--resume-from-hf", resume_from_hf,
        "--start-step", "0",
        "--steps", str(steps),
        "--tasks-per-step", "4",
        "--group-size", "8",
        "--rollout-workers", "32",
        "--max-turns", "14",
        "--max-seq-len", "16384",
        "--max-new-tokens-turn0", "4096",
        "--max-new-tokens", "2048",
        "--lr", str(lr),
        "--warmup-steps", str(warmup_steps),
        "--lambda-init", str(lambda_init),
        "--lambda-floor", str(lambda_floor),
        "--reward-mode", "evidence_fallback",
        "--fallback-gspo-scale", str(fallback_gspo_scale),
        "--unjustified-reward-scale", str(unjustified_reward_scale),
        "--action-weight", str(action_weight),
        "--think-weight", str(think_weight),
        "--neg-adv-scale", "0.35",
        "--clip-eps-high", "0.28",
        "--save-every", "5",
        "--output-dir", str(workdir / "results" / "egpd_v2_stage2_50steps"),
        "--wandb-project", "opssmith-eg",
        "--wandb-name", wandb_name,
        "--hf-repo", hf_repo,
        "--seed", str(seed),
    ]
    print("=== LAUNCHING STAGE-2 REMEDIATION RL ON MODAL A100-80GB ===", flush=True)
    print("CMD:", " ".join(cmd), flush=True)

    proc = subprocess.Popen(
        cmd,
        cwd=str(workdir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        print(line, end="", flush=True)
    rc = proc.wait()
    hf_vol.commit()
    print(f"\n=== STAGE-2 TRAINING EXITED WITH CODE {rc} ===", flush=True)
    if rc != 0:
        raise RuntimeError(f"Stage-2 training exited with code {rc}")


@app.local_entrypoint()
def main(steps: int = 50, seed: int = 102) -> None:
    run_stage2.remote(steps=steps, seed=seed)
