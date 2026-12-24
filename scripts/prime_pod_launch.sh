#!/usr/bin/env bash
# Single-command bootstrap + launch for EGPD v2 training on a Prime Intellect 1x 80GB+ GPU Pod/Sandbox
# (A100 80GB / H100 80GB / RTX PRO 6000 96GB) using LOCAL Docker ($0 Modal sandbox cost!).
#
# Usage on the Prime GPU Pod/Sandbox:
#   export HF_TOKEN="hf_..."
#   export WANDB_API_KEY="..."   # optional (runs offline if omitted)
#   curl -fsSL https://raw.githubusercontent.com/theabhinav0231/Evidence-Grounded-Privileged-Distillation/main/scripts/prime_pod_launch.sh | bash
#
# Override defaults via env vars:
#   STEPS=100            # total step index (default 100 -> runs steps 50..99 = 50 new steps)
#   START_STEP=50        # resume index (default 50, resuming from step_0049)
#   RESUME_FROM_HF="abhinav0231/opssmith-eg-qwen3-4b-egpd-v2"
#   HF_REPO="abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-100s"
#   WANDB_ID="injdp41z"  # continues the original Stage-1 W&B graph from s49 (set "" for a new run)
#   WANDB_NAME="egpd_v2_t8b_60steps_fresh_s42"
#   WANDB_BASE_URL="https://api.forge.coreweave.com"
#   PREBUILD_IMAGES=1    # pre-build all train-split Docker images in parallel before training
#   MODE="egpd"          # egpd | gspo | opsd

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/theabhinav0231/Evidence-Grounded-Privileged-Distillation.git}"
WORKDIR="${WORKDIR:-$HOME/opssmith-eg}"
CACHE_DIR="${CACHE_DIR:-/cache}"
MODE="${MODE:-egpd}"
START_STEP="${START_STEP:-0}"
STEPS="${STEPS:-70}"
TASKS_PER_STEP="${TASKS_PER_STEP:-8}"
GROUP_SIZE="${GROUP_SIZE:-8}"
LR="${LR:-1.5e-5}"
MIN_LR_RATIO="${MIN_LR_RATIO:-0.15}"
WARMUP_STEPS="${WARMUP_STEPS:-4}"
LAMBDA_INIT="${LAMBDA_INIT:-0.30}"
LAMBDA_FLOOR="${LAMBDA_FLOOR:-0.12}"
LAMBDA_ANNEAL_START_FRAC="${LAMBDA_ANNEAL_START_FRAC:-0.25}"
LAMBDA_ANNEAL_END_FRAC="${LAMBDA_ANNEAL_END_FRAC:-0.55}"
MIN_BINARY_GSPO_FOR_ANNEAL="${MIN_BINARY_GSPO_FOR_ANNEAL:-0.15}"
LAMBDA_MAX_HOLD_FRAC="${LAMBDA_MAX_HOLD_FRAC:-0.48}"
LAMBDA_GLIDE_STEPS="${LAMBDA_GLIDE_STEPS:-12}"
LAMBDA_GRADUATION_PATIENCE="${LAMBDA_GRADUATION_PATIENCE:-3}"
FALLBACK_GSPO_SCALE="${FALLBACK_GSPO_SCALE:-0.50}"
FALLBACK_GSPO_SCALE_WITH_BINARY="${FALLBACK_GSPO_SCALE_WITH_BINARY:-0.30}"
FALLBACK_GSPO_SCALE_PURE_RL="${FALLBACK_GSPO_SCALE_PURE_RL:-0.15}"
UNJUSTIFIED_REWARD_SCALE="${UNJUSTIFIED_REWARD_SCALE:-0.5}"
ACTION_WEIGHT="${ACTION_WEIGHT:-2.0}"
THINK_WEIGHT="${THINK_WEIGHT:-0.7}"
NEG_ADV_SCALE="${NEG_ADV_SCALE:-0.35}"
CLIP_EPS_HIGH="${CLIP_EPS_HIGH:-0.28}"
NO_PREFETCH="${NO_PREFETCH:-1}"
RESUME_FROM_HF="${RESUME_FROM_HF-}"
RESUME_SUBDIR="${RESUME_SUBDIR-}"
HF_REPO="${HF_REPO:-abhinav0231/opssmith-eg-qwen3-4b-egpd-v3-8x8}"
WANDB_ID="${WANDB_ID-}"
WANDB_RESUME="${WANDB_RESUME:-allow}"
WANDB_FORK_FROM="${WANDB_FORK_FROM-}"
WANDB_NAME="${WANDB_NAME:-egpd_v3_t8b_8x8_70steps_fresh_s42}"
WANDB_BASE_URL="${WANDB_BASE_URL:-https://api.forge.coreweave.com}"
SEED="${SEED:-42}"
WORKERS="${WORKERS:-32}"
PREBUILD_IMAGES="${PREBUILD_IMAGES:-1}"
PREBUILD_WORKERS="${PREBUILD_WORKERS:-8}"

# Use persistent /cache volume for HF models & materialized tasks when mounted
if [ -d "$CACHE_DIR" ] && [ -w "$CACHE_DIR" ]; then
  export HF_HOME="${HF_HOME:-$CACHE_DIR/hf}"
  TASKS_DIR="${TASKS_DIR:-$CACHE_DIR/tasks_300}"
  mkdir -p "$HF_HOME" "$TASKS_DIR"
else
  TASKS_DIR="${TASKS_DIR:-$WORKDIR/tasks_300}"
fi

echo "=== [1/6] Checking GPU & Local Docker ==="
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader

if ! command -v docker >/dev/null 2>&1 || ! command -v gcc >/dev/null 2>&1; then
  echo "Installing system packages (docker.io, build-essential, git, curl)..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq && apt-get install -y -qq docker.io build-essential git curl >/dev/null
fi

if ! docker info >/dev/null 2>&1; then
  echo "Starting dockerd in background..."
  mkdir -p /var/log /var/run
  nohup dockerd --storage-driver=overlay2 >/var/log/dockerd.log 2>&1 &
  for _ in $(seq 1 30); do
    if docker info >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
fi

docker info --format "Docker Engine: {{.ServerVersion}} (Driver: {{.Driver}})" || {
  echo "ERROR: Docker daemon failed to start. Check /var/log/dockerd.log" >&2
  tail -n 30 /var/log/dockerd.log >&2 || true
  exit 1
}

echo "=== [2/6] Cloning / updating repository ==="
if ! command -v git >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq && apt-get install -y -qq git curl >/dev/null
fi
if [ -d "$WORKDIR/.git" ]; then
  git -C "$WORKDIR" pull --ff-only
else
  git clone --depth 1 "$REPO_URL" "$WORKDIR"
fi
cd "$WORKDIR"

echo "=== [3/6] Installing Python dependencies & editable repo package ==="
export PIP_BREAK_SYSTEM_PACKAGES=1
python3 -m pip install -q --upgrade pip
if ! python3 -c "import vllm" >/dev/null 2>&1; then
  python3 -m pip install -q "vllm>=0.8.5"
fi
python3 -m pip install -q \
  "jinja2>=3.1.6" \
  "accelerate>=1.5.0" \
  "peft>=0.15.0" \
  "safetensors>=0.4.5" \
  "huggingface_hub>=0.30.0" \
  "Brotli>=1.2.0" \
  "datasets>=2.18.0" \
  "wandb>=0.19.0" \
  "pyyaml>=6.0"
python3 -m pip install -q --no-deps -e "$WORKDIR"

echo "=== [4/6] Materializing 300 OpsSmith-EG tasks into $TASKS_DIR ==="
if [ ! -d "$TASKS_DIR/caddy_001_body_limit_tiny" ]; then
  python3 environment/materialize.py --out-dir "$TASKS_DIR" --split all
else
  echo "$TASKS_DIR already present; skipping materialization."
fi
cp -f "$WORKDIR/environment/splits.json" "$TASKS_DIR/splits.json"

echo "=== [5/6] Pre-building & caching train-split Docker images (workers=$PREBUILD_WORKERS) ==="
if [ "$PREBUILD_IMAGES" = "1" ]; then
  TASKS_DIR="$TASKS_DIR" PREBUILD_WORKERS="$PREBUILD_WORKERS" python3 - <<'PY'
import json, os, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from trainer.docker_sandbox import LocalDockerSandboxManager

tasks_dir = Path(os.environ["TASKS_DIR"])
workers = int(os.environ.get("PREBUILD_WORKERS", "8"))
splits = json.loads((tasks_dir / "splits.json").read_text(encoding="utf-8"))
train_names = splits["splits"]["train"]
task_dirs = [tasks_dir / n for n in train_names if (tasks_dir / n).is_dir()]

mgr = LocalDockerSandboxManager()
t0 = time.time()

# Warm one image per stack sequentially first so shared base layers (python/ubuntu/apt) pull once cleanly
seen_stacks = set()
seed_dirs = []
rest_dirs = []
for td in task_dirs:
    prefix = td.name.split("_")[0]
    if prefix not in seen_stacks:
        seen_stacks.add(prefix)
        seed_dirs.append(td)
    else:
        rest_dirs.append(td)

print(f"[prebuild] Warming {len(seed_dirs)} base stack images first...", flush=True)
failed = []
for td in seed_dirs:
    try:
        mgr.get_task_image(td)
    except Exception as e:
        failed.append((td.name, str(e)[:120]))

print(f"[prebuild] Building remaining {len(rest_dirs)} train images with {workers} workers...", flush=True)
done = len(seed_dirs)
with ThreadPoolExecutor(max_workers=workers) as pool:
    futs = {pool.submit(mgr.get_task_image, td): td.name for td in rest_dirs}
    for fut in as_completed(futs):
        name = futs[fut]
        done += 1
        try:
            fut.result()
        except Exception as e:
            failed.append((name, str(e)[:120]))
        if done % 40 == 0 or done == len(task_dirs):
            print(f"[prebuild] {done}/{len(task_dirs)} cached ({time.time() - t0:.1f}s, failed={len(failed)})", flush=True)

print(f"[prebuild] Complete: {len(task_dirs) - len(failed)}/{len(task_dirs)} train images cached in {time.time() - t0:.1f}s.", flush=True)
if failed:
    print("[prebuild] Failed images:", failed[:5], flush=True)
PY
else
  echo "PREBUILD_IMAGES=0; images will be built lazily on first use."
fi

echo "=== [6/6] Launching EGPD v2 ($MODE) steps $START_STEP -> $((STEPS-1)) with local Docker ==="
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
export VLLM_ALLOW_LONG_MAX_MODEL_LEN="1"
export VLLM_USE_FLASHINFER_SAMPLER="0"
export TOKENIZERS_PARALLELISM="false"
export PYTHONUNBUFFERED="1"
export WANDB_BASE_URL="$WANDB_BASE_URL"

CMD=(
  python3 -u scripts/colab_train_runner.py
  --sandbox-backend docker
  --mode "$MODE"
  --model "Qwen/Qwen3-4B"
  --teacher-model "Qwen/Qwen3-8B"
  --tasks-dir "$TASKS_DIR"
  --splits-file "$TASKS_DIR/splits.json"
  --split train
  --start-step "$START_STEP"
  --steps "$STEPS"
  --tasks-per-step "$TASKS_PER_STEP"
  --group-size "$GROUP_SIZE"
  --rollout-workers "$WORKERS"
  --max-turns 14
  --max-seq-len 16384
  --max-new-tokens-turn0 4096
  --max-new-tokens 2048
  --lr "$LR"
  --min-lr-ratio "$MIN_LR_RATIO"
  --warmup-steps "$WARMUP_STEPS"
  --lambda-init "$LAMBDA_INIT"
  --lambda-floor "$LAMBDA_FLOOR"
  --lambda-anneal-start-frac "$LAMBDA_ANNEAL_START_FRAC"
  --lambda-anneal-end-frac "$LAMBDA_ANNEAL_END_FRAC"
  --min-binary-gspo-for-anneal "$MIN_BINARY_GSPO_FOR_ANNEAL"
  --lambda-max-hold-frac "$LAMBDA_MAX_HOLD_FRAC"
  --lambda-glide-steps "$LAMBDA_GLIDE_STEPS"
  --lambda-graduation-patience "$LAMBDA_GRADUATION_PATIENCE"
  --reward-mode evidence_fallback
  --fallback-gspo-scale "$FALLBACK_GSPO_SCALE"
  --fallback-gspo-scale-with-binary "$FALLBACK_GSPO_SCALE_WITH_BINARY"
  --fallback-gspo-scale-pure-rl "$FALLBACK_GSPO_SCALE_PURE_RL"
  --unjustified-reward-scale "$UNJUSTIFIED_REWARD_SCALE"
  --action-weight "$ACTION_WEIGHT"
  --think-weight "$THINK_WEIGHT"
  --neg-adv-scale "$NEG_ADV_SCALE"
  --clip-eps-high "$CLIP_EPS_HIGH"
  --save-every 5
  --output-dir "$WORKDIR/results/${WANDB_NAME}"
  --wandb-project "opssmith-eg"
  --wandb-name "$WANDB_NAME"
  --seed "$SEED"
)

if [ "$NO_PREFETCH" = "1" ]; then
  CMD+=(--no-prefetch-sandboxes)
fi

if [ -n "$WANDB_FORK_FROM" ]; then
  CMD+=(--wandb-fork-from "$WANDB_FORK_FROM")
else
  unset WANDB_FORK_FROM
  if [ -n "$WANDB_ID" ]; then
    CMD+=(--wandb-id "$WANDB_ID" --wandb-resume "$WANDB_RESUME")
  fi
fi
if [ -n "$RESUME_FROM_HF" ]; then
  CMD+=(--resume-from-hf "$RESUME_FROM_HF")
fi
if [ -n "$RESUME_SUBDIR" ]; then
  CMD+=(--resume-subdir "$RESUME_SUBDIR")
fi
if [ -n "$HF_REPO" ]; then
  CMD+=(--hf-repo "$HF_REPO")
fi

echo "CMD: ${CMD[*]}"
exec "${CMD[@]}"
