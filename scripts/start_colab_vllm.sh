#!/usr/bin/env bash
set -euo pipefail

MODEL="${1:-Qwen/Qwen3-4B}"
DTYPE="${2:-half}"
MAX_LEN="${3:-8192}"

if ! python3 -c "import vllm" >/dev/null 2>&1; then
  echo "[start_colab_vllm] Installing vllm..."
  pip install --no-cache-dir -q vllm
fi

# Stop any prior vllm instance
pkill -f "vllm.entrypoints.openai.api_server" >/dev/null 2>&1 || true
sleep 1

echo "[start_colab_vllm] Launching vLLM: model=${MODEL} dtype=${DTYPE} max_len=${MAX_LEN}"
nohup env VLLM_USE_FLASHINFER_SAMPLER=0 python3 -m vllm.entrypoints.openai.api_server \
  --model "${MODEL}" \
  --dtype "${DTYPE}" \
  --max-model-len "${MAX_LEN}" \
  --gpu-memory-utilization 0.88 \
  --enable-prefix-caching \
  --host 127.0.0.1 \
  --port 8000 \
  </dev/null >/content/vllm.log 2>&1 &

VLLM_PID=$!
for i in $(seq 1 90); do
  if curl -sf http://127.0.0.1:8000/v1/models >/tmp/vllm_models.json; then
    echo "VLLM_READY:"
    cat /tmp/vllm_models.json
    echo ""
    exit 0
  fi
  if ! kill -0 "${VLLM_PID}" 2>/dev/null; then
    echo "VLLM_EXITED_EARLY"
    tail -n 60 /content/vllm.log
    exit 1
  fi
  if (( i % 3 == 0 )); then
    echo "[start_colab_vllm] waiting (${i}/90)..."
  fi
  sleep 5
done

echo "VLLM_TIMEOUT"
tail -n 60 /content/vllm.log
exit 1
