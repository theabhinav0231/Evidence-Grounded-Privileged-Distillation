# Evidence-Grounded Privileged Distillation (EGPD) & OpsSmith-EG

Code, environment factory, evaluation harnesses, and full experimental report for **OpsSmith-EG** (a 300-task containerized multi-turn Linux/SRE RL benchmark with deterministic evidence graphs) and **EGPD** (**Evidence-Grounded Privileged Distillation**).

- **Hugging Face Dataset (300 tasks, Parquet):** [`abhinav0231/opssmith-eg`](https://huggingface.co/datasets/abhinav0231/opssmith-eg)
- **Latest Model — EGPD v3 (`Qwen3-4B` LoRA, `8×8`, `step_0039`):** [`abhinav0231/opssmith-eg-qwen3-4b-egpd-v3-8x8`](https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-v3-8x8)
- **Pilot Model — EGPD v2 (`Qwen3-4B` LoRA, `step_0049`):** [`abhinav0231/opssmith-eg-qwen3-4b-egpd-v2`](https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-v2)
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
- **Decoupled Binary / Evidence-Fallback GSPO (EGPD v3):** Mixed pass/fail groups receive full `1.0×` undiluted binary RL gradients, while all-fail groups fall back to verifiable `evidence_coverage` (`eff_fb_weight: 0.30 → 0.15` in pure RL) alongside a 3-phase strictly monotonic λ graduation schedule (`λ → 0.000` locked permanently).

---

## Latest Results: Checkpoint Frontier & EGPD v3 (`step_0039`, Pre-Pure-RL)

### 1. OpsSmith-EG Held-Out Checkpoint Frontier (`n = 80`: `40 id_test` + `40 ood_test` unseen `caddy_sqlite`)

![OpsSmith-EG Checkpoint Frontier: Held-Out Pass Rate & Evidence Coverage vs. Training Steps](assets/egpd_checkpoint_frontier.png)

*Figure 1: Held-out **Justified Pass Rate** and **Evidence Coverage (`ev_cov`)** vs. training steps across all 6 evaluated checkpoints (`n = 80`, exact-parity local Docker, `max_turns=14`, `4k/2k`, Thinking ON). **EGPD v3 `s39`** sets a new sample-efficiency frontier — achieving `6.25%` justified pass (`5/80`, `7.5%` `id_test`) and `58.1%` `ev_cov` (`77.5%` OOD) in less than half the steps of `v2 s84`, before even entering pure RL at Step 41.*

![EGPD v3 80-Task Held-Out Evaluation](assets/egpd_v3_heldout_eval.png)

| Model | Overall Pass | Justified Pass | `id_test` / `ood_test` Pass | Multi-fault (`chain2`) | `ev_cov` (ID / OOD) | Fix Conversion (`pass \| ev=1.0`) | `guess` / `unj` | `empty_cmd` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Base `Qwen/Qwen3-4B` | `2.50%` (`2/80`) | `2.50%` (`2/80`) | `2.5%` / `2.5%` | `0%` | `38.1%` (`17.5%` / `58.8%`) | `7.1%` (`2/28`) | `15.0%` / `0.0%` | `17.92%` |
| EGPD v2 (`step_0044`) | `5.00%` (`4/80`) | `3.75%` (`3/80`) | `5.0%` / `5.0%` | `0%` | `63.3%` (**`49.2%`** / `77.5%`) | `8.7%` (`4/46`) | `7.50%` / `1.25%` | `5.17%` |
| EGPD v2 (`step_0049`) | `5.00%` (`4/80`) | `5.00%` (`4/80`) | `5.0%` / `5.0%` | `0%` | **`65.6%`** (`48.8%` / `82.5%`) | `8.7%` (`4/46`) | **`6.25%`** / `0.0%` | `5.60%` |
| EGPD v2 (`step_0084`) | **`6.25%` (`5/80`)** | `5.00%` (`4/80`) | `5.0%` / **`7.5%`** | **`5.0%` (`1/20`)** | `56.7%` (`38.3%` / `75.0%`) | `10.5%` (`4/38`) | `10.0%` / `1.25%` | `2.86%` |
| EGPD v2 (`step_0099`) | `2.50%` (`2/80`) | `2.50%` (`2/80`) | `2.5%` / `2.5%` | `0%` | `59.0%` (`34.2%` / **`83.8%`**) | — | `8.75%` / `0.0%` | `5.68%` |
| **EGPD v3 (`step_0039`)** | **`6.25%` (`5/80`)** | **`6.25%` (`5/80`)** | **`7.5%`** / `5.0%` | `0%` | `58.1%` (`38.8%` / `77.5%`) | **`12.8%` (`5/39`)** | `13.75%` / **`0.0%`** | **`1.89%`** |

### 2. EGPD v3 Training Dynamics (`8×8` Batch, Steps `0 → 39`)

![EGPD v3 Training Dynamics](assets/egpd_v3_training_curve.png)

*Figure 2: EGPD v3 (`8×8 = 64` trajectories/step, `2,560` rollouts across `s00–s39`, W&B `q8fw3546`). **(a)** Training `evidence_coverage` and `justified_pass` rise cleanly through cold-start, cosine decay, and post-graduation glide (latching permanently at `s29`). **(b)** Binary RL fires on **38/40 steps (95%)** while monotonic `λ(s)` glides smoothly to `0.008` at `s39` (`λ = 0.000` locked at `s41`).*

### 3. External Public Benchmarks (`InterCode-Bash`, `AgentBench-OS`, `google/IFEval` — `step_0049`)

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
├── REPORT.md                    # Complete technical report (EGPD v1 -> v2 -> Stage-2 -> v3 -> External)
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
├── trainer/                     # EGPD v3 training engine (decoupled GSPO, OPDVR, SDAR, DAPO, monotonic λ)
├── scripts/                     # Training runners (Prime/Colab/Modal) & evaluation harnesses
└── tests/                       # Unit tests for evidence tracker & trainer losses (26 passing)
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
  --tasks-dir ./tasks_300 \
  --splits-file environment/splits.json \
  --splits id_test ood_test \
  --model egpd_v3_s39 \
  --api-base http://127.0.0.1:8000/v1 \
  --max-turns 14 \
  --sandbox docker \
  --workers 16 \
  --out-dir ./results/eval_egpd_v3_s39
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
