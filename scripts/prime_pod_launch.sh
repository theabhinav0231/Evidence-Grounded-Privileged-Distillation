#!/usr/bin/env bash
# Single-command bootstrap + launch for EGPD v2 training on a Prime Intellect 1x 80GB+ GPU Pod
# (A100 80GB / H100 80GB / RTX PRO 6000 96GB) using LOCAL Docker ($0 Modal sandbox cost!).
#
# Usage on the Prime GPU Pod:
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
#   MODE="egpd"          # egpd | gspo | opsd

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/theabhinav0231/Evidence-Grounded-Privileged-Distillation.git}"
WORKDIR="${WORKDIR:-$HOME/opssmith-eg}"
MODE="${MODE:-egpd}"
START_STEP="${START_STEP:-50}"
STEPS="${STEPS:-100}"
LR="${LR:-1.5e-5}"
LAMBDA_INIT="${LAMBDA_INIT:-0.30}"
LAMBDA_FLOOR="${LAMBDA_FLOOR:-0.15}"
RESUME_FROM_HF="${RESUME_FROM_HF:-abhinav0231/opssmith-eg-qwen3-4b-egpd-v2}"
HF_REPO="${HF_REPO:-abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-100s}"
WANDB_ID="${WANDB_ID:-injdp41z}"
WANDB_RESUME="${WANDB_RESUME:-allow}"
WANDB_NAME="${WANDB_NAME:-egpd_v2_t8b_60steps_fresh_s42}"
WANDB_BASE_URL="${WANDB_BASE_URL:-https://api.forge.coreweave.com}"
SEED="${SEED:-42}"
WORKERS="${WORKERS:-32}"

echo "=== [1/5] Checking GPU & Local Docker ==="
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
docker info --format "Docker Engine: {{.ServerVersion}}" || {
  echo "ERROR: Docker daemon not running. Start dockerd or run with sudo." >&2
  exit 1
}

echo "=== [2/5] Cloning / updating repository ==="
if [ -d "$WORKDIR/.git" ]; then
  git -C "$WORKDIR" pull --ff-only
else
  git clone --depth 1 "$REPO_URL" "$WORKDIR"
fi
cd "$WORKDIR"

echo "=== [3/5] Installing Python dependencies & editable repo package ==="
export PIP_BREAK_SYSTEM_PACKAGES=1
python3 -m pip install -q --upgrade pip
python3 -m pip install -q \
  "vllm>=0.8.5" \
  "transformers>=4.51.0,<5.0.0" \
  "accelerate>=1.5.0" \
  "peft>=0.15.0" \
  "safetensors>=0.4.5" \
  "huggingface_hub>=0.30.0" \
  "datasets>=2.18.0" \
  "wandb>=0.19.0" \
  "pyyaml>=6.0"
python3 -m pip install -q --no-deps -e "$WORKDIR"

echo "=== [4/5] Materializing 300 OpsSmith-EG tasks from Hugging Face ==="
if [ ! -d "$WORKDIR/tasks_300/caddy_001_body_limit_tiny" ]; then
  python3 environment/materialize.py --out-dir "$WORKDIR/tasks_300" --split all
else
  echo "tasks_300 already present; skipping materialization."
fi
cp -f "$WORKDIR/environment/splits.json" "$WORKDIR/tasks_300/splits.json"

echo "=== [5/5] Launching EGPD v2 ($MODE) steps $START_STEP -> $((STEPS-1)) with local Docker ==="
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
  --tasks-dir "$WORKDIR/tasks_300"
  --splits-file "$WORKDIR/tasks_300/splits.json"
  --split train
  --start-step "$START_STEP"
  --steps "$STEPS"
  --tasks-per-step 4
  --group-size 8
  --rollout-workers "$WORKERS"
  --max-turns 14
  --max-seq-len 16384
  --max-new-tokens-turn0 4096
  --max-new-tokens 2048
  --lr "$LR"
  --warmup-steps 5
  --lambda-init "$LAMBDA_INIT"
  --lambda-floor "$LAMBDA_FLOOR"
  --reward-mode evidence_fallback
  --fallback-gspo-scale 0.5
  --unjustified-reward-scale 1.0
  --action-weight 2.0
  --think-weight 0.7
  --neg-adv-scale 0.35
  --clip-eps-high 0.28
  --save-every 5
  --output-dir "$WORKDIR/results/${WANDB_NAME}"
  --wandb-project "opssmith-eg"
  --wandb-name "$WANDB_NAME"
  --seed "$SEED"
)

if [ -n "$WANDB_ID" ]; then
  CMD+=(--wandb-id "$WANDB_ID" --wandb-resume "$WANDB_RESUME")
fi
if [ -n "$RESUME_FROM_HF" ]; then
  CMD+=(--resume-from-hf "$RESUME_FROM_HF")
fi
if [ -n "$HF_REPO" ]; then
  CMD+=(--hf-repo "$HF_REPO")
fi

echo "CMD: ${CMD[*]}"
exec "${CMD[@]}"
