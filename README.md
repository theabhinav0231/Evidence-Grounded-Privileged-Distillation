# Evidence-Grounded Privileged Distillation (EGPD) & OpsSmith-EG

Code, environment factory, evaluation harnesses, and full experimental report for **OpsSmith-EG** (a 300-task containerized multi-turn Linux/SRE RL benchmark with deterministic evidence graphs) and **EGPD** (**Evidence-Grounded Privileged Distillation**).

- **Hugging Face Dataset (300 tasks, Parquet):** [`abhinav0231/opssmith-eg`](https://huggingface.co/datasets/abhinav0231/opssmith-eg)
- **Hugging Face Pilot Model (`Qwen3-4B` LoRA, `step_0049`):** [`abhinav0231/opssmith-eg-qwen3-4b-egpd-v2`](https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-v2)
- **Full Technical Report:** [`REPORT.md`](REPORT.md)
- **Environment Build Guide:** [`environment/ENVIRONMENT.md`](environment/ENVIRONMENT.md)
- **Append-Only Lab Notebook:** [`EXPERIMENT_LOG.md`](EXPERIMENT_LOG.md)

---

## Why EGPD?

Training small language models (`4B`) on long-horizon, multi-turn container debugging hits two opposite walls:

1. **Pure sparse RLVR (GSPO) starves:** Base `Qwen/Qwen3-4B` solves only **2.50%** (`2/80`) of held-out OpsSmith-EG tasks, leaving >80% of training groups with `0/G` passes (zero policy gradient).
2. **Naive privileged distillation (OPSD) teaches blind guessing:** In my Gate-0 diagnostic study, giving a thinking-mode model ungated root-cause hints (`L3`) spiked premature guessing from **25.0% → 65.0%** while dropping evidence coverage from **78.3% → 46.7%**.

**EGPD** resolves both using **verifiable, container-grounded process supervision** (no neural judge):
- **Evidence-Gated Privileged Distillation:** A frozen `Qwen/Qwen3-8B` teacher scores on-policy student rollouts with privileged context (`L1`/`L2`/`L3`) gated strictly by the diagnostic evidence the student has actually uncovered, masking distillation on premature-guess and invalid/truncated turns.
- **Evidence-Fallback GSPO:** On all-fail rollout groups (`0/G` passes), GSPO falls back to verifiable `evidence_coverage` (keeping active batch utilization near 100%), then hands over to pure binary `pass_rate` as solves emerge and λ anneals to `0.0`.

---

## Headline Results (50-Step Single-GPU Pilot, `step_0049`)

![EGPD v2 vs. EGPD v1 Training Dynamics](assets/egpd_v2_training_dynamics.png)

*Figure 1: Training dynamics of EGPD v2 (Steps 0–49) vs. EGPD v1 (both using a `Qwen3-4B` LoRA student and the same frozen `Qwen3-8B` privileged teacher). **(a)** Evidence coverage climbs above 50–60% in v2 vs. roughly 20% in v1. **(b)** Pass rate rises even as adaptive λ anneals from `0.30 → 0.00`. **(c)** Evidence-fallback GSPO keeps active batch utilization near 100% while binary GSPO grows. **(d)** `<think>` length compresses naturally (`450 → 170 tok/turn`) with `0.0%` Turn-0 truncation.*

### 1. OpsSmith-EG Held-Out (`n = 80`: `40 id_test` + `40 ood_test` unseen `caddy_sqlite`)

![OpsSmith-EG Held-Out Evaluation](assets/egpd_v2_heldout_eval.png)

| Metric | Base `Qwen/Qwen3-4B` | **EGPD v2 (`step_0049`)** | Delta |
| :--- | ---: | ---: | ---: |
| **Overall `pass_rate` (`n = 80`)** | `2.50%` (`2/80`) | **`5.00%` (`4/80`)** | **2.0× (+2.50 pp)** |
| `id_test` / `ood_test` `pass_rate` (`n = 40` each) | `2.50%` / `2.50%` | **`5.00%` / `5.00%`** | **2.0× ID & OOD** |
| **Overall Evidence Coverage (`ev_cov`)** | `38.12%` | **`65.62%`** | **+27.50 pp** |
| `id_test` / `ood_test` `ev_cov` | `17.50%` / `58.75%` | **`48.75%` / `82.50%`** | **+31.25 / +23.75 pp** |
| **Premature Guess Rate (`guess_rate`)** | `15.00%` | **`6.25%`** | **2.4× lower** |
| **Unjustified Success** | `0.00%` | **`0.00%`** | Zero reward hacking |

### 2. External Public Benchmarks (`InterCode-Bash`, `AgentBench-OS`, `google/IFEval`)

![External Public Benchmark Transfer](assets/egpd_v2_external_benchmarks.png)

| Benchmark | Metric | Base `Qwen/Qwen3-4B` | **EGPD v2 (`step_0049`)** | Delta |
| :--- | :--- | ---: | ---: | ---: |
| **InterCode-Bash** (`n = 80`) | Exact Pass / Mean Reward | `35.0%` / `0.7874` | **`35.0%` / `0.8055`** | `0.0 pp` / **`+0.0181`** |
| **InterCode-Bash** (`n = 80`) | Bash Error Rate | `20.24%` | **`18.73%`** | **`-1.51 pp`** |
| **AgentBench-OS** (`n = 80`) | Overall / QA-Inspect (`n = 9`) | `26.25%` / `33.33%` | `25.00%` / **`44.44%`** | `-1.25 pp` / **`+11.11 pp`** |
| **AgentBench-OS** (`n = 80`) | Multi-Turn Inspection (`>2` turns) | `25.0%` | **`31.2%`** | **`+6.2 pp`** |
| **google/IFEval** (`n = 541`) | Instruction-Level Strict / Loose | `88.01%` / `89.69%` | `87.41%` / `89.09%` | `-0.60 pp` / `-0.60 pp` |
| **google/IFEval** (`n = 541`) | Thinking Truncation (`@4096`) | `2.96%` | **`2.59%`** | **`-0.37 pp`** |

---

## Repository Structure

```text
├── README.md                    # Project overview & quickstart
├── REPORT.md                    # Complete technical report (EGPD v1 -> v2 -> Stage-2 -> External -> Compute)
├── EXPERIMENT_LOG.md            # Append-only lab notebook with all verified runs & telemetry
├── pyproject.toml               # Editable package config (maps trainer, evidence_env, generator)
├── assets/                      # Publication-grade training & evaluation figures
├── environment/                 # Dedicated OpsSmith-EG environment package
│   ├── ENVIRONMENT.md           # Deep dive: how OpsSmith-EG was designed, built, and audited
│   ├── GENERATOR_SPEC.md        # 300-task compositional generator specification
│   ├── TASK_AUTHORING_GUIDE.md  # Clean-room & anti-cheat task authoring contract
│   ├── evidence_env/            # Evidence graph schema & online tracker (schema.py, tracker.py)
│   ├── generator/               # Deterministic 7-stack compositional task factory
│   ├── pilot_tasks/             # 20 hand-crafted Gate-0 blueprint tasks (fastapi_sqlite & nginx_upstream)
│   ├── validate_task.py         # Static + Docker clean-room & anti-cheat validator
│   ├── materialize.py           # Downloads & unpacks tasks from HF (abhinav0231/opssmith-eg)
│   ├── splits.json              # Official 220 train / 40 id_test / 40 ood_test splits
│   └── MANIFEST.json            # Full 300-task metadata manifest
├── trainer/                     # EGPD v2 training engine (GSPO, OPDVR, SDAR, DAPO, privileged teacher, sandboxes)
├── scripts/                     # Training runners (Colab/Modal) & evaluation harnesses (OpsSmith-EG, InterCode, AgentBench)
└── tests/                       # Unit tests for evidence tracker & trainer losses
```

---

## Quickstart

### 1. Install Editable Package & Run Unit Tests
```bash
pip install -e ".[dev]"
pytest tests/ environment/generator/tests/
```

### 2. Materialize or Regenerate the 300-Task OpsSmith-EG Environment
```bash
# Option A: Unpack directly from Hugging Face (and optionally Docker smoke-test a task)
python environment/materialize.py --split ood_test --task-id caddy_001_body_limit_tiny --out-dir ./tasks_300 --smoke-test
python environment/materialize.py --split all --out-dir ./tasks_300

# Option B: Regenerate all 300 tasks deterministically from source (seed=42)
python environment/generator/generate_tasks.py --all --seed 42 --out-dir ./tasks_300 --splits-out ./tasks_300/splits.json
```

### 3. Evaluate a Model Locally with Docker
```bash
python scripts/eval_splits.py \
  --tasks-root ./tasks_300 \
  --splits-json environment/splits.json \
  --splits id_test ood_test \
  --model egpd_v2_s49 \
  --api-base http://127.0.0.1:8000/v1 \
  --max-turns 14 \
  --sandbox docker \
  --workers 8
```

---

## Citation

```bibtex
@misc{abhinav2026opssmithegpd,
  title  = {OpsSmith-EG & EGPD: Evidence-Grounded Privileged Distillation for Multi-Turn Linux/SRE Debugging},
  author = {Abhinav},
  year   = {2026},
  howpublished = {\url{https://github.com/theabhinav0231/Evidence-Grounded-Privileged-Distillation}}
}
```
