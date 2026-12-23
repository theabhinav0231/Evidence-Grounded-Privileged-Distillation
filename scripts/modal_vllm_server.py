#!/usr/bin/env python3
"""Modal L4 OpenAI-Compatible vLLM Server for Qwen/Qwen3-4B (Gate G5 & Evals).

Uses Modal's L4 GPU (~$0.80/hr) and the cached `opssmith-hf-cache` volume so
pure inference / Gate G5 / benchmark evals never burn A100 training budget.
Auto-scales to zero after 3 minutes of inactivity (`scaledown_window=180`).

Deploy:
  modal deploy scripts/modal_vllm_server.py
Stop when done:
  modal app stop opssmith-vllm-l4
"""

from __future__ import annotations

import subprocess
import modal

APP_NAME = "opssmith-vllm-l4"
MODEL_ID = "Qwen/Qwen3-4B"
HF_CACHE_DIR = "/cache/hf"
VLLM_PORT = 8000

app = modal.App(APP_NAME)
hf_volume = modal.Volume.from_name("opssmith-hf-cache", create_if_missing=True)

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "vllm>=0.8.5",
        "transformers>=4.51.0,<5.0.0",
        "huggingface_hub>=0.30.0",
    )
    .env({
        "HF_HOME": HF_CACHE_DIR,
        "TOKENIZERS_PARALLELISM": "false",
        "VLLM_USE_FLASHINFER_SAMPLER": "0",
    })
)


@app.function(
    image=image,
    gpu="L4",
    volumes={HF_CACHE_DIR: hf_volume},
    scaledown_window=180,
    timeout=3600,
    max_containers=1,
)
@modal.concurrent(max_inputs=32)
@modal.web_server(port=VLLM_PORT, startup_timeout=300)
def serve() -> None:
    cmd = [
        "python",
        "-m",
        "vllm.entrypoints.openai.api_server",
        "--model",
        MODEL_ID,
        "--host",
        "0.0.0.0",
        "--port",
        str(VLLM_PORT),
        "--dtype",
        "bfloat16",
        "--max-model-len",
        "8192",
        "--gpu-memory-utilization",
        "0.88",
        "--enable-prefix-caching",
        "--served-model-name",
        MODEL_ID,
    ]
    subprocess.Popen(cmd)
