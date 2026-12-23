#!/usr/bin/env python3
"""Daytona GPU Sandbox launcher & lifecycle manager for OpsSmith-EG training.

Designed specifically for ephemeral GPU sandboxes (no pause/resume, per-second billing,
possible preemption):
  - Sets auto_stop_interval=0 so long runs never idle-kill.
  - Sets ttl_minutes (default 540 = 9h) as a hard billing circuit breaker.
  - Injects secrets strictly from local env / ~/.cache/huggingface/token / ~/_netrc
    (never hardcoded, never printed).
  - Pulls the latest code bundle (opssmith_bundle.tar.gz) from Hugging Face Hub.
  - Starts scripts/colab_train_runner.py DETACHED with nohup so local disconnects
    never kill the run.
  - Supports --status, --logs, --stop-train (SIGTERM -> graceful HF flush), and
    --delete (immediate sandbox teardown to stop billing).

Prerequisites (run once locally):
  pip install "daytona[v0-sdk]>=2,<3"
  set DAYTONA_API_KEY=... (in env; script will NOT launch without --launch)

Examples:
  # Dry-run config check (safe, spends $0)
  python scripts/daytona_train_launcher.py --dry-run

  # Launch main EGPD resume (+60 steps at 4096/2048) on RTX PRO 6000
  python scripts/daytona_train_launcher.py --launch --gpu rtx_pro_6000 --save-every 5

  # Monitor / tail logs / graceful stop / delete
  python scripts/daytona_train_launcher.py --status <sandbox_id>
  python scripts/daytona_train_launcher.py --logs <sandbox_id> --tail 80
  python scripts/daytona_train_launcher.py --stop-train <sandbox_id>
  python scripts/daytona_train_launcher.py --delete <sandbox_id>
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import shlex
import sys
import time
from typing import Any

DEFAULT_IMAGE = "pytorch/pytorch:2.11.0-cuda12.8-cudnn9-runtime"
BUNDLE_REPO = "abhinav0231/opssmith-eg-code"
BUNDLE_FILE = "opssmith_bundle.tar.gz"
STATE_FILE = Path("results/daytona_last_sandbox.json")


def _read_hf_token() -> str:
    val = os.environ.get("HF_TOKEN", "").strip()
    if val:
        return val
    tok_path = Path.home() / ".cache" / "huggingface" / "token"
    if tok_path.exists():
        return tok_path.read_text(encoding="utf-8").strip()
    return ""


def _read_wandb_key() -> str:
    val = os.environ.get("WANDB_API_KEY", "").strip()
    if val:
        return val
    for name in ("_netrc", ".netrc"):
        p = Path.home() / name
        if p.exists():
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            for i, line in enumerate(lines):
                if "forge.coreweave.com" in line or "wandb.ai" in line:
                    for j in range(i, min(i + 5, len(lines))):
                        if lines[j].strip().startswith("password "):
                            return lines[j].strip().split(None, 1)[1].strip()
    return ""


def _read_modal_profile(profile: str) -> tuple[str, str]:
    """Read token_id/token_secret from ~/.modal.toml for the given profile (never logs values)."""
    toml_path = Path.home() / ".modal.toml"
    if not toml_path.exists():
        return "", ""
    tid, tsec = "", ""
    in_section = False
    for raw in toml_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_section = (line[1:-1].strip() == profile)
            continue
        if in_section and "=" in line:
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k == "token_id":
                tid = v
            elif k == "token_secret":
                tsec = v
    return tid, tsec


def _collect_secrets(modal_profile: str = "") -> dict[str, str]:
    mid = os.environ.get("MODAL_TOKEN_ID", "").strip()
    msec = os.environ.get("MODAL_TOKEN_SECRET", "").strip()
    if (not mid or not msec) and modal_profile:
        mid, msec = _read_modal_profile(modal_profile)
    secrets = {
        "HF_TOKEN": _read_hf_token(),
        "WANDB_API_KEY": _read_wandb_key(),
        "WANDB_BASE_URL": os.environ.get("WANDB_BASE_URL", "https://api.forge.coreweave.com"),
        "MODAL_TOKEN_ID": mid,
        "MODAL_TOKEN_SECRET": msec,
    }
    for key in ("HF_TOKEN", "WANDB_API_KEY", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"):
        if not secrets[key]:
            secrets[key] = getpass.getpass(f"Enter {key} (hidden): ").strip()
        if not secrets[key]:
            raise SystemExit(f"Missing required secret: {key}")
    return secrets


def _load_daytona_client() -> Any:
    if not os.environ.get("DAYTONA_API_KEY", "").strip():
        raise SystemExit(
            "DAYTONA_API_KEY is not set. Export it in your shell before running."
        )
    try:
        from daytona import Daytona
    except ImportError as exc:
        raise SystemExit(
            'Daytona SDK not installed. Run: pip install "daytona[v0-sdk]>=2,<3"'
        ) from exc
    return Daytona()


def _resolve_gpu_types(choice: str) -> list[Any]:
    from daytona.v0 import GpuType

    mapping = {
        "rtx_pro_6000": [GpuType.RTX_PRO_6000],
        "h100": [GpuType.H100],
        "rtx_pro_6000_or_h100": [GpuType.RTX_PRO_6000, GpuType.H100],
        "h100_or_rtx_pro_6000": [GpuType.H100, GpuType.RTX_PRO_6000],
    }
    return mapping[choice]


def _build_train_cmd(args: argparse.Namespace) -> str:
    cmd = [
        "python3", "-u", "scripts/colab_train_runner.py",
        "--mode", args.mode,
        "--model", args.model,
        "--steps", str(args.steps),
        "--start-step", str(args.start_step),
        "--tasks-per-step", str(args.tasks_per_step),
        "--group-size", str(args.group_size),
        "--max-turns", str(args.max_turns),
        "--max-seq-len", str(args.max_seq_len),
        "--max-new-tokens", str(args.max_new_tokens),
        "--max-new-tokens-turn0", str(args.max_new_tokens_turn0),
        "--gpu-mem-util", str(args.gpu_mem_util),
        "--rollout-workers", str(args.rollout_workers),
        "--lr", str(args.lr),
        "--lambda-init", str(args.lambda_init),
        "--lambda-floor", str(args.lambda_floor),
        "--save-every", str(args.save_every),
        "--wandb-project", args.wandb_project,
        "--wandb-name", args.wandb_name,
        "--hf-repo", ("" if args.hf_repo.lower() == "none" else args.hf_repo),
        "--seed", str(args.seed),
    ]
    if args.teacher_model:
        cmd += ["--teacher-model", args.teacher_model]
    if args.resume_from_hf:
        cmd += ["--resume-from-hf", args.resume_from_hf]
    return " ".join(shlex.quote(c) for c in cmd)


def _exec(sandbox: Any, cmd: str, check: bool = True) -> str:
    res = sandbox.process.exec(cmd)
    out = getattr(res, "result", "") or ""
    code = getattr(res, "exit_code", 0)
    if check and code not in (0, None):
        raise RuntimeError(f"Sandbox command failed (exit={code}): {cmd}\n{out[-1200:]}")
    return out


def _save_state(sandbox_id: str, gpu_type: str, args: argparse.Namespace) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "sandbox_id": sandbox_id,
        "gpu_type": gpu_type,
        "created_at_unix": int(time.time()),
        "ttl_minutes": args.ttl_minutes,
        "wandb_name": args.wandb_name,
        "hf_repo": args.hf_repo,
        "start_step": args.start_step,
        "steps": args.steps,
    }
    STATE_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def cmd_launch(args: argparse.Namespace) -> None:
    train_cmd = _build_train_cmd(args)
    if args.dry_run:
        print("=== DRY RUN (no sandbox created, $0 spent) ===")
        print(f"Image:            {args.image}")
        print(f"GPU preference:   {args.gpu} ({'spot/preemptible' if args.spot else 'on-demand'})")
        print(f"Modal profile:    {args.modal_profile}")
        print(f"Resources:        cpu={args.cpu}, memory={args.memory} GiB, disk={args.disk} GiB")
        print(f"Lifecycle:        auto_stop_interval=0, ttl_minutes={args.ttl_minutes}")
        print(f"Bundle source:    hf://datasets/{BUNDLE_REPO}/{BUNDLE_FILE}")
        print(f"Train command:\n  {train_cmd}")
        return

    secrets = _collect_secrets(args.modal_profile)
    daytona = _load_daytona_client()
    from daytona.v0 import CreateSandboxFromImageParams, Resources

    gpu_types = _resolve_gpu_types(args.gpu)
    tier = "spot/preemptible" if args.spot else "on-demand"
    print(f"[daytona] Creating GPU sandbox ({args.gpu}, {tier}, ttl={args.ttl_minutes}m)...", flush=True)
    sandbox = daytona.v0.create(
        CreateSandboxFromImageParams(
            image=args.image,
            env_vars={
                **secrets,
                "PYTHONUNBUFFERED": "1",
                "VLLM_USE_FLASHINFER_SAMPLER": "0",
                "HF_HOME": "/workspace/hf_cache",
                **({"TORCH_CUDA_ARCH_LIST": "12.0"} if args.gpu == "rtx_pro_6000" else {}),
            },
            auto_stop_interval=0,
            auto_delete_interval=0,
            ttl_minutes=args.ttl_minutes,
            spot=args.spot if args.spot else None,
            resources=Resources(
                cpu=args.cpu,
                memory=args.memory,
                disk=args.disk,
                gpu=1,
                gpu_type=gpu_types,
            ),
        )
    )
    assigned_gpu = str(getattr(sandbox, "gpu_type", args.gpu))
    _save_state(sandbox.id, assigned_gpu, args)
    print(f"[daytona] Created sandbox: id={sandbox.id} gpu={assigned_gpu}", flush=True)

    try:
        print("[setup] Checking GPU / RAM / disk...", flush=True)
        print(_exec(sandbox, "nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv,noheader; free -h; df -h /workspace || df -h /"))

        print("[setup] Installing dependencies (no -q so progress isn't silently buffered)...", flush=True)
        _exec(
            sandbox,
            "mkdir -p /workspace/opssmith /workspace/hf_cache && "
            "pip install --progress-bar off --upgrade pip && "
            "pip install --progress-bar off vllm peft transformers accelerate safetensors "
            "huggingface_hub wandb modal pyyaml",
        )

        print("[preflight] Verifying Blackwell sm_120 / CUDA bf16 / vLLM import...", flush=True)
        print(_exec(
            sandbox,
            "python3 -c \""
            "import torch, vllm; "
            "archs = torch.cuda.get_arch_list(); "
            "cap = torch.cuda.get_device_capability(0); "
            "x = torch.randn(512, 512, device='cuda', dtype=torch.bfloat16); "
            "_ = (x @ x).sum().item(); "
            "print(f'OK torch={torch.__version__} vllm={vllm.__version__} cap={cap} archs={archs}')\"",
        ))

        print(f"[setup] Downloading bundle from hf://datasets/{BUNDLE_REPO}/{BUNDLE_FILE}...", flush=True)
        _exec(
            sandbox,
            "python3 -c \""
            "import tarfile; "
            "from huggingface_hub import hf_hub_download; "
            f"p = hf_hub_download('{BUNDLE_REPO}', '{BUNDLE_FILE}', repo_type='dataset'); "
            "tarfile.open(p).extractall('/workspace/opssmith'); "
            "print('Extracted bundle to /workspace/opssmith')\"",
        )

        print("[launch] Starting detached training job with nohup...", flush=True)
        launch_sh = (
            "cd /workspace/opssmith && "
            f"nohup {train_cmd} > /workspace/train.log 2>&1 < /dev/null & "
            "echo $! > /workspace/train.pid && "
            "sleep 2 && "
            "ps -p $(cat /workspace/train.pid) -o pid,cmd"
        )
        print(_exec(sandbox, launch_sh))
        print("\n=== RUNNING DETACHED ===")
        print(f"Sandbox ID:   {sandbox.id}  (saved to {STATE_FILE})")
        print(f"Hard TTL:     {args.ttl_minutes} min (auto-deletes even if your PC sleeps)")
        print(f"Status:       python scripts/daytona_train_launcher.py --status {sandbox.id}")
        print(f"Logs:         python scripts/daytona_train_launcher.py --logs {sandbox.id}")
        print(f"Graceful stop:python scripts/daytona_train_launcher.py --stop-train {sandbox.id}")
        print(f"Delete:       python scripts/daytona_train_launcher.py --delete {sandbox.id}")

        if args.wait:
            _wait_for_finish(daytona, sandbox, args.auto_delete)
    except BaseException:
        print(f"[warn] Setup failed; sandbox {sandbox.id} is STILL BILLING until deleted.", flush=True)
        if args.auto_delete:
            print(f"[cleanup] --auto-delete set: deleting {sandbox.id}...", flush=True)
            daytona.v0.delete(sandbox)
        raise


def _wait_for_finish(daytona: Any, sandbox: Any, auto_delete: bool) -> None:
    print(f"[wait] Polling sandbox {sandbox.id} every 60s (Ctrl+C detaches, keeps training alive)...", flush=True)
    try:
        while True:
            alive = _exec(
                sandbox,
                "PID=$(cat /workspace/train.pid 2>/dev/null || echo ''); "
                "if [ -n \"$PID\" ] && kill -0 \"$PID\" 2>/dev/null; then echo ALIVE; else echo DONE; fi",
                check=False,
            ).strip()
            tail = _exec(sandbox, "tail -n 3 /workspace/train.log 2>/dev/null || true", check=False).strip()
            print(f"[{time.strftime('%H:%M:%S')}] state={alive} | {tail.replace(chr(10), ' // ')[:220]}", flush=True)
            if alive == "DONE":
                print("[wait] Training process exited.", flush=True)
                break
            time.sleep(60)
    finally:
        if auto_delete:
            print(f"[cleanup] Deleting sandbox {sandbox.id} to stop billing...", flush=True)
            daytona.v0.delete(sandbox)
        else:
            print(f"[note] Sandbox {sandbox.id} is still running. Delete it with --delete {sandbox.id}", flush=True)


def _get_sandbox(daytona: Any, sandbox_id: str) -> Any:
    if hasattr(daytona, "get"):
        return daytona.get(sandbox_id)
    return daytona.v0.get(sandbox_id)


def main() -> None:
    p = argparse.ArgumentParser(description="Daytona GPU Sandbox launcher for OpsSmith-EG")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Print config and train command without creating a sandbox")
    mode.add_argument("--launch", action="store_true", help="Create GPU sandbox and start detached training")
    mode.add_argument("--status", metavar="SANDBOX_ID", help="Show GPU, PID, disk, and recent log lines")
    mode.add_argument("--logs", metavar="SANDBOX_ID", help="Show tail of /workspace/train.log")
    mode.add_argument("--stop-train", metavar="SANDBOX_ID", help="Send SIGTERM so trainer flushes checkpoint to HF and exits")
    mode.add_argument("--delete", metavar="SANDBOX_ID", help="Delete sandbox immediately to stop billing")

    # Sandbox config (64 GiB host RAM required: vLLM sleep + 4B PyTorch + 8B teacher + OS ≈ 38 GiB)
    p.add_argument("--gpu", choices=["rtx_pro_6000", "h100", "rtx_pro_6000_or_h100", "h100_or_rtx_pro_6000"], default="rtx_pro_6000")
    p.add_argument("--spot", action="store_true", help="Request preemptible/spot GPU ($1.95/h vs $3.39/h for RTX PRO 6000)")
    p.add_argument("--modal-profile", default="abhinav0231gamer", help="Profile in ~/.modal.toml for rollout sandboxes")
    p.add_argument("--cpu", type=int, default=12)
    p.add_argument("--memory", type=int, default=64, help="RAM in GiB (>=48 recommended for 4B+8B+vLLM sleep)")
    p.add_argument("--disk", type=int, default=80, help="Disk in GiB")
    p.add_argument("--ttl-minutes", type=int, default=540, help="Hard wall-clock TTL circuit breaker (default 9h)")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument("--wait", action="store_true", help="Poll until training finishes")
    p.add_argument("--auto-delete", action="store_true", help="Delete sandbox when --wait finishes or setup fails")
    p.add_argument("--tail", type=int, default=60)

    # Training defaults (tuned for RTX PRO 6000 96GB: zero truncation + high GPU utilization)
    p.add_argument("--mode", choices=["gspo", "opsd", "psp", "egpd"], default="egpd")
    p.add_argument("--model", default="Qwen/Qwen3-4B")
    p.add_argument("--teacher-model", default="Qwen/Qwen3-8B")
    p.add_argument("--tasks-per-step", type=int, default=4)
    p.add_argument("--group-size", type=int, default=8, help="8 gives +82% more active GSPO groups vs G=4 at p=5%")
    p.add_argument("--max-turns", type=int, default=10)
    p.add_argument("--max-seq-len", type=int, default=16384)
    p.add_argument("--max-new-tokens", type=int, default=2048)
    p.add_argument("--max-new-tokens-turn0", type=int, default=4096)
    p.add_argument("--gpu-mem-util", type=float, default=0.88)
    p.add_argument("--rollout-workers", type=int, default=32)
    p.add_argument("--lr", type=float, default=1e-5)
    p.add_argument("--lambda-init", type=float, default=0.25)
    p.add_argument("--lambda-floor", type=float, default=0.05)
    p.add_argument("--save-every", type=int, default=5, help="Push HF checkpoint every N steps (safe for sandboxes)")
    p.add_argument("--steps", type=int, default=100)
    p.add_argument("--start-step", type=int, default=40)
    p.add_argument("--resume-from-hf", default="abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b")
    p.add_argument("--hf-repo", default="abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b")
    p.add_argument("--wandb-project", default="opssmith-eg")
    p.add_argument("--wandb-name", default="egpd_t8b_resume_s40_100_4k2k")
    p.add_argument("--seed", type=int, default=42)

    args = p.parse_args()
    if args.dry_run or args.launch:
        cmd_launch(args)
        return

    daytona = _load_daytona_client()
    sid = args.status or args.logs or args.stop_train or args.delete
    sb = _get_sandbox(daytona, sid)

    if args.status:
        print(_exec(
            sb,
            "echo '=== PROCESS ==='; "
            "PID=$(cat /workspace/train.pid 2>/dev/null || echo ''); "
            "if [ -n \"$PID\" ] && kill -0 \"$PID\" 2>/dev/null; then ps -p \"$PID\" -o pid,etime,cmd; else echo 'NOT RUNNING'; fi; "
            "echo '=== GPU ==='; nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total --format=csv,noheader; "
            "echo '=== DISK ==='; df -h /workspace || df -h /; "
            "echo '=== LOG TAIL ==='; tail -n 30 /workspace/train.log 2>/dev/null || echo '(no log yet)'",
            check=False,
        ))
    elif args.logs:
        print(_exec(sb, f"tail -n {int(args.tail)} /workspace/train.log 2>/dev/null || echo '(no log yet)'", check=False))
    elif args.stop_train:
        print(_exec(
            sb,
            "PID=$(cat /workspace/train.pid 2>/dev/null || echo ''); "
            "if [ -n \"$PID\" ] && kill -0 \"$PID\" 2>/dev/null; then kill -TERM \"$PID\" && echo \"Sent SIGTERM to $PID\"; else echo 'NOT RUNNING'; fi",
            check=False,
        ))
    elif args.delete:
        daytona.v0.delete(sb)
        print(f"[daytona] Deleted sandbox {sid}. Billing stopped.")


if __name__ == "__main__":
    main()
