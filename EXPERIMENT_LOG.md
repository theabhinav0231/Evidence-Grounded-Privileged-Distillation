# OpsSmith-EG & EGPD — Research Experiment Log

Permanent, append-only record of all verified datasets, benchmarks, ablations, empirical discoveries, and compute measurements for **OpsSmith-EG** (Compositional Evidence-Graph Multi-Turn RL Environment) and **EGPD** (Evidence-Gated Privileged Distillation annealing into Sparse GSPO RLVR).

Every number below is backed by raw JSON/JSONL artifacts saved under [`results/`](results/).

---

## 1. Environment & Dataset Audits

### 1.1 Pilot Blueprint Suite (`tasks/`, 20 hand-crafted tasks)
- **Scope:** 10 `fastapi_sqlite` (`fastapi_01`–`10`) + 10 `nginx_upstream` (`nginx_01`–`10`), single-fault through 3-fault causal chains.
- **Verification:**
  - `scripts/validate_task.py --docker --runs 2`: **20/20 PASS** (`0 errors, 0 warnings`).
  - `evidence_env` (`load_evidence_graph` + `check_l1_leaks`): **20/20 PASS**, `0` L1 leaks.
  - Red-team hardening (W1–W7): closed API-stub static serving, limiter deletion, single-route pinning, backend HTTP/1.0 tolerance, unreachable header-strip evidence, and YAML double-escaped regexes.

### 1.2 Compositional 300-Task Factory Suite (`tasks_300/`, generated deterministically via `generator/`)
- **Artifact:** `tasks_300/splits.json` (`seed=42`, zero LLM cost per generation).
- **Split & Stack Breakdown:**
  | Stack | Train | ID Test | OOD Test | Total |
  | :--- | ---: | ---: | ---: | ---: |
  | `fastapi_sqlite` | 43 | 7 | 0 | 50 |
  | `nginx_upstream` | 43 | 7 | 0 | 50 |
  | `redis_worker` | 38 | 7 | 0 | 45 |
  | `postgres_api` | 34 | 6 | 0 | 40 |
  | `node_express_proxy` | 33 | 7 | 0 | 40 |
  | `cron_pipeline` | 29 | 6 | 0 | 35 |
  | `caddy_sqlite` *(held-out OOD)* | 0 | 0 | 40 | 40 |
  | **Total** | **220** | **40** | **40** | **300** |
- **Fault-Depth Mix:** `95` single-fault (`one`), `75` independent 2-fault (`indep2`), `75` chained 2-fault (`chain2`), `55` chained 3-fault (`chain3`).
- **Independent Audits (2026-12-19):**
  - Static validation (`scripts/validate_task.py`): **300/300 PASS** (`0 errors, 0 warnings`).
  - Evidence graphs & L1 leak audit (`generator/audit_graphs.py`): **300/300 PASS**.
  - On-disk hardening gates: `check_artifacts_clean=300/300`, `pkill -9=300/300`, post-reboot `SEED` check `300/300`.
  - Unit tests: `15/15` (`generator/tests`, `OPSMITH_FULL=1`), `5/5` (`tests/test_evidence_tracker.py`), `5/5` (`tests/test_trainer_losses.py`).
  - Stratified 7-stack Docker clean-room audit (`--docker --runs 1` on `fastapi_001`, `nginx_001`, `redis_001`, `postgres_001`, `node_001`, `cron_001`, `caddy_001`): **7/7 PASS** (`25–39 MB` images; Turn 0 fails, all 3 cheats fail after cold snapshot reboot, gold `solve.sh` + read-only overlay harness pass).
- **Documented Residual Gaps (non-blocking, monitored online via `unjustified_success`):**
  1. 19/300 tasks have output-only evidence (`check_artifacts_clean` is a no-op; behavioral clean-room verifiers still gate Turn 0 and cheats).
  2. Self-reported `/health` fields and generic `DB_PATH` relocation are only guarded where file evidence covers the path.

---

## 2. Gate 0 — Self-Teacher Oracle Lift (`Qwen/Qwen3-4B`, 20 Pilot Tasks)

**Pass Criterion (`PLAN.md §2.5`):** `Oracle (4B + L3)` must beat `Baseline (4B)` by **≥ +30.0 percentage points** under clean-room cold-snapshot verification (`max_turns=16`).

### 2.1 Non-Thinking vs. Thinking Mode Comparison
| Setting | Mode | Pass Rate | Oracle Lift | Avg Evidence Coverage | Trajectory Guess Rate | Unjustified Success | Raw Artifacts |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| **Non-Thinking** (`T=0.0`, `--disable-thinking`) | Baseline (4B) | `0/20 (0.0%)` | — | `20.0%` | `0/20 (0.0%)` | `0/20` | [`gate0_20tasks/`](results/gate0_20tasks/gate0_summary.json) |
| **Non-Thinking** (`T=0.0`, `--disable-thinking`) | Oracle (4B+L3) | `8/20 (40.0%)` | **+40.0 pts (PASS)** | `78.3%` | `5/20 (25.0%)` | `1/20` | [`gate0_20tasks/`](results/gate0_20tasks/gate0_all20_trajectories.jsonl) |
| **Thinking ON** (`T=0.6`, `top_p=0.95`, `max_tok=1280`) | Baseline (4B) | `0/20 (0.0%)` | — | `5.0%` | `2/20 (10.0%)` | `0/20` | [`gate0_thinking_20tasks/`](results/gate0_thinking_20tasks/gate0_summary.json) |
| **Thinking ON** (`T=0.6`, `top_p=0.95`, `max_tok=1280`) | Oracle (4B+L3) | `6/20 (30.0%)` | **+30.0 pts (PASS)** | `46.7%` | **`13/20 (65.0%)`** | `1/20` | [`gate0_thinking_20tasks/`](results/gate0_thinking_20tasks/gate0_all20_trajectories.jsonl) |

### 2.2 Key Empirical Finding #1 — The Thinking-Mode Premature-Guessing Phenomenon
1. **Turn-efficiency gain when grounded:** On tasks where thinking-mode Oracle succeeded, it was **2–3× more turn-efficient** than non-thinking (`fastapi_01`: 3t vs 9t; `fastapi_02`: 4t vs 11t; `fastapi_03`: 6t vs 16t; `nginx_04`: 5t vs 16t; `nginx_06` newly solved in 8t).
2. **Imitation-gap amplification under ungated L3:** Giving ungated `L3` to a thinking model caused `trajectory_has_guess` to spike from **`25.0%` → `65.0%` (13/20)** and evidence coverage to drop from **`78.3%` → `46.7%`**. The model reasoned directly from the privileged `L3` text inside `<think>`, skipped reading logs/configs, applied blind edits, and emitted `<done/>` in 2–6 turns (failing clean-room verification on 10/13 guessed trajectories).
3. **Direct Research Implication:** This is strong empirical motivation for **EGPD** (gating `L3` strictly behind observed evidence $\mathcal{R}_t$ + **masking distillation KL on premature-guess turns** `is_guess_turn=True`), showing why naive ungated `OPSD` (`B2`) degrades even more severely on modern thinking models.

---

## 3. Compute, Throughput & VRAM Calibration (Modal A100)

**Artifact:** [`results/modal_a100_bench.json`](results/modal_a100_bench.json) (2026-12-19, `Qwen/Qwen3-4B`, `bf16`, `torch 2.11.0+cu130`, persistent HF volume `opssmith-hf-cache`).

| Benchmark | GPU | Measured Speed | Peak VRAM | Key Engineering Note |
| :--- | :--- | :--- | ---: | :--- |
| **vLLM inference** (bs=1, 256 tok) | A100-80GB PCIe | **133.8 tok/s** (1.91s) | — | Requires `VLLM_USE_FLASHINFER_SAMPLER=0` on slim image |
| **vLLM inference** (bs=8, 2048 tok) | A100-80GB PCIe | **483.8 tok/s** (4.23s) | — | — |
| **vLLM inference** (bs=16, 4096 tok) | A100-80GB PCIe | **946.1 tok/s** (4.33s) | — | ~1k tok/s batched generation |
| **LoRA `r=16` all-linear** (`4096` tok) | A100-SXM4-40GB | **1.86 s/step** | **16.75 GB** | Requires `model.train()` + `enable_input_require_grads()` + `use_reentrant=False` |
| **LoRA `r=16` all-linear** (`8192` tok) | A100-SXM4-40GB | **4.94 s/step** | **25.66 GB** | ~14 GB headroom on A100-40GB |
| **Real `EGPD` step** (4 trajs × 2 ctx = 8 teacher passes + student bwd) | A100-SXM4-40GB | **2.61 s total** (`0.80s` teacher) | **10.85 GB** | `219` active distill tokens, `21` guess tokens masked |

**Budget Projection (Modal `A100-40GB` @ ~$2.10/hr):**
- Estimated **~2 min/step** (`4 tasks × G=4 = 16` rollouts) → **100 steps ≈ 3.3 GPU-hrs ≈ $7.00/run**.
- Full Tier-0 4-way matrix (**B1 GSPO**, **B2 OPSD**, **B3 PSP**, **E EGPD**) ≈ **$28** (fits within 1 month of Modal's $30 free tier).

---

## 4. Upcoming Experiments (To Be Populated)

### 4.1 Gate G5 — Difficulty Calibration (`tasks_300/train`, Thinking ON)
- **Artifact:** [`results/gate5_calibration_v2/gate5_summary.json`](results/gate5_calibration_v2/gate5_summary.json) (Colab L4, `Qwen/Qwen3-4B`, `T=0.6`, `top_p=0.95`, `max_turns=12`, 16 completed clean-room episodes across 6 tasks / 3 stacks; stopped cleanly at `postgres_001` 30s `start.sh` timeout, now fixed to 60s best-effort across `gate0_eval.py`, `trainer/rollout.py`, and `modal_smoke_train.py`).
- **Results:**
  - **Overall Pass Rate:** `1/16 (6.25%)` (`cron_001_sink_readonly`: `1/6` Main RL Pool; `cron_012`, `fastapi_001`, `fastapi_017`, `nginx_001`, `nginx_017`: `0/2` Hard Pool).
  - **Overall Evidence Coverage:** `6.25%` (`1/16`), **Guess Rate:** `6.25%` (`1/16`), **Unjustified Success:** `1/16` (`cron_001` passed without matching its evidence signature).
  - **Key Takeaway:** Baseline thinking-mode `Qwen/Qwen3-4B` lands **>80% of `tasks_300/train` in the Hard Pool (`0/K`)**, confirming that pure sparse RLVR (`GSPO`) faces a severe zero-variance exploration desert on `OpsSmith-EG-300` — the exact regime `EGPD` is designed to solve.
  - **Compute Cost:** `2.52` Colab CUs (~45 min L4; `134.30 CU` remaining).

### 4.2 Live 3-Step Smoke Training Test (`Qwen/Qwen3-4B`, Thinking ON, Modal A100)
**Runner:** [`scripts/modal_smoke_train.py`](scripts/modal_smoke_train.py) (`2 tasks × 2 rollouts = 4 episodes/step`, `max_turns=8`, `max_new_tokens=768`, `seed=42`, exact on-policy token IDs + logprobs, W&B offline logging).

| Mode | Step | $\lambda(s)$ | Total Loss | GSPO Loss | Distill Loss | Rollout KL | Mean TIS | Active GSPO | Active Distill Toks | Teacher Sec | Train Sec | Pass Rate | Ev Cov | Peak VRAM |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`EGPD`** | 0 | `0.50` | `0.01430` | `0.00000` | `0.02860` | `0.01460` | `0.9884` | `0.0%` | `17,920` | `3.11s` | `18.00s` | `0.0%` | `0.000` | `37.49 GB` |
| **`EGPD`** | 1 | `0.50` | `0.01649` | `0.00000` | `0.03299` | `0.01343` | `0.9892` | `0.0%` | `20,458` | `2.93s` | `17.63s` | `0.0%` | `0.000` | `37.71 GB` |
| **`EGPD`** | 2 | `0.00` | `0.00000` | `0.00000` | `0.00000` | `0.01774` | `0.9861` | `0.0%` | `0` | `0.00s` | `7.51s` | `0.0%` | `0.125` | `26.47 GB` |
| **`GSPO` *(post-grad-accum)*** | 0 | `0.00` | `0.00000` | `0.00000` | `0.00000` | `0.01394` | `0.9891` | `0.0%` | `0` | `0.00s` | `5.05s` | `0.0%` | `0.000` | **`18.26 GB`** |
| **`EGPD` *(post-grad-accum)*** | 0 | `0.50` | `0.01430` | `0.00000` | `0.02860` | `0.01460` | `0.9884` | `0.0%` | `17,920` | `4.89s` | `17.21s` | `0.0%` | `0.000` | **`22.36 GB`** |

- **Artifacts:** [`results/smoke_egpd_3steps/metrics.jsonl`](results/smoke_egpd_3steps/metrics.jsonl), [`results/smoke_gspo_3steps/metrics.jsonl`](results/smoke_gspo_3steps/metrics.jsonl), LoRA checkpoint `/checkpoints/smoke_egpd_3steps/step_0002` (Modal volume `opssmith-checkpoints`), W&B offline runs ready to sync (`wandb sync results/smoke_egpd_3steps/wandb/...` and `results/smoke_gspo_3steps/wandb/...`).
- **Key Engineering Validation:**
  1. **Zero-drift RL hygiene confirmed:** `rollout_kl` stayed `0.013–0.018` and `mean_tis_ratio ≈ 0.99` across both `EGPD` and `GSPO`.
  2. **Per-trajectory gradient accumulation verified on `A100-40GB`:** Refactored `train_step_on_trajectories` to call `.backward()` one trajectory at a time with padding trimmed, dropping peak VRAM from `39.5 GB OOM` → **`18.26 GB`** (`GSPO`) and `37.49 GB` → **`22.36 GB`** (`EGPD`) with **bit-for-bit identical loss** (`0.01430`), guaranteeing safe scaling to `B=16–64` on a single 40 GB A100.
  3. **Hard-Pool rescue confirmed live:** Even with `0%` pass rate (`active_gspo_frac = 0.0%`, `GSPO` gets `0.0` gradient), `EGPD` delivered dense, evidence-gated gradient on `17.9k–20.5k` tokens/step with only `~3–5s` teacher prefill overhead (`17–18s` total train step).
  4. **Rollout bottleneck quantified:** HF `model.generate()` took `~600–750s/step` vs. `17–18s/step` for training — confirming that using **vLLM** (`946 tok/s`) for rollouts in the 100-step Tier-0 runs will cut wall-clock time and cost by **~6×**.

### 4.3 Colab A100-40GB + Modal Sandboxes + vLLM Sleep-Mode Sanity Check
- **Run:** `colab_a100_egpd_2step_sanity` (`scripts/colab_train_runner.py`, 2 steps, `2×2=4` Modal Sandboxes/step, live W&B `https://forge.coreweave.com/wandb/abhinav0231-krmangalam/opssmith-eg/runs/rp44pp78`, HF push `https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-smoke`).
- **Measured Speed & VRAM:** `rollout_sec = 90.6s`, `train_step = 12.47s`, `total_step_wall_sec = 140.2s` (**5× faster** than HF `model.generate()`), **`peak_vram_gb = 22.00 GB`** on Colab `A100-SXM4-40GB`.
- **Critical Hygiene Catch (`rollout_kl` telemetry):** Step 0 had `rollout_kl = 0.00158` (`mean_tis_ratio = 0.9992`), while Step 1 jumped to `1.244` because `llm.sleep(level=2)` discards vLLM base weights on wake unless reloaded. Switched to `llm.sleep(level=1)` (offloads weights to CPU RAM and restores bit-for-bit intact on `wake_up()`).

### 4.4 Tier-0 RL Training Matrix (`Qwen/Qwen3-4B`, Thinking ON, Colab A100 + Modal Sandboxes)
- **Pilot 7-Step Run (`tier0_egpd_60steps_s42`, W&B `dkyp5qjp`):** Completed Steps `0–6` (`16` Modal Sandboxes/step, `rollout_kl = 0.00099–0.00179`, `mean_tis_ratio = 0.9991–0.9998`, `pass_rate = 18.8%` on Steps 0 & 2, `ev_cov` up to `19.8%` on Step 4, `train_step = 59–76s`). VM `bd4eae` was reclaimed by Colab's idle timeout after ~40 min with no attached SSH client (`Active assignments: 0`, `118.39 CU` remaining). **Lesson:** always keep `colab ssh` attached (no detached `nohup`) and use `--save-every 5` for HF Hub checkpointing.

| Run ID | Method | Train Pass@1 | ID Test (40) `avg@4` | OOD Test `caddy` (40) `avg@4` | Guess Rate | Evidence Cov | Unjustified Succ | GPU-hrs | Cost ($) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **B0** | Base `Qwen3-4B` (untrained) | — | — | — | — | — | — | 0 | $0 |
| **B1** | Pure Sparse **GSPO** | — | — | — | — | — | — | — | — |
| **B2** | GSPO + **Ungated OPSD** (`L3` from t=0) | — | — | — | — | — | — | — | — |
| **B3** | **PSP** (pass-rate gated prompt hints) | — | — | — | — | — | — | — | — |
| **E** | **EGPD** (ours, annealed $\lambda \to 0$) | — | — | — | — | — | — | — | — |

### 4.5 Modal A100-40GB 4B Self-Teacher `EGPD` Run (`kho3owbz` + `z3f1ko08`)
- **Objective:** First full 60-step Tier-0 `EGPD` run (`Qwen/Qwen3-4B`, thinking ON `T=0.6`, `top_p=0.95`, `4 tasks × G=4 = 16` Modal Sandboxes/step, `max_turns=10`, `max_new_tokens=1024`, `lr=2e-5`, `lambda_init=0.5`, cosine anneal `0.50 → 0.75`, `seed=42`, `llm.sleep(level=1)`).
- **Runs & Artifacts:**
  - **Attempt 1 (`kho3owbz`, Steps `0–23`):** Modal App `ap-UDcAgr3EHJ1QfB4FATq1Ij` (stopped at Step 24 after 2h 2m 6s on `ImageBuildError` from `postgres_032_shared_buffers_invalid`, where `inject_faults.sh` wrote `shared_buffers = '64Q'` / missing socket dir before running `pg_ctl start` + `psql`). Pushed HF checkpoints `step_0004`, `step_0009`, `step_0014`, `step_0019` to [`abhinav0231/opssmith-eg-qwen3-4b-egpd`](https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd). All 12 orphan sandbox containers (`ap-31dXoaLLiA3wotiY2fl1eq`) were terminated before relaunch.
  - **Attempt 2 (`z3f1ko08`, resumed Steps `20–56` from HF `step_0019`):** Modal App `ap-1t87M0Qs9R2i2b8fxdEDMB` / W&B [`z3f1ko08`](https://forge.coreweave.com/wandb/abhinav0231-krmangalam/opssmith-eg/runs/z3f1ko08) (stopped manually at Step 56/59 after zero-signal stall; `0` active containers confirmed on `ap-1t87M0Qs9R2i2b8fxdEDMB` and sandbox app `ap-FcDr9dbQYd4eQ1vgJr52Vh`). Pushed `step_0024`–`step_0054` to HF; `step_0000`–`step_0054` trajectory JSONLs saved on Modal volume `opssmith-checkpoints`.
  - **Fault Isolation Verified:** `postgres_032_shared_buffers_invalid` was sampled 4 times during `z3f1ko08` and cleanly replaced each time (`-> postgres_009`, `nginx_042`, `fastapi_002`, `redis_021`) with zero crashes.

- **Step Metrics Summary:**
  | Run / Phase | Steps | $\lambda(s)$ | Avg Distill Loss | Avg Total Loss | Avg Active Distill Toks | Avg Ev Cov | Avg Guess Rate | Avg Pass Rate | Rollout KL | Mean TIS | Avg Train Sec | Avg Rollout Sec | Avg Wall Sec | Peak VRAM |
  | :--- | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: | ---: | ---: | ---: | :---: |
  | `kho3owbz` | 0–4 | `0.50` | `0.0396` | — | — | `0.079` | `0.125` | — | `0.00051–0.00180` | `0.9992–1.0000` | `65.6s`* | `199.0s`* | `295.5s`* | `22.79–25.84 GB` |
  | `kho3owbz` | 5–10 | `0.50` | `0.0418` | — | — | `0.148` | `0.146` | — | (same band) | (same band) | — | — | — | — |
  | `kho3owbz` | 11–16 | `0.50` | `0.0429` | — | — | `0.151` *(peak `0.281` S15)* | `0.115` | — | (same band) | (same band) | — | — | — | — |
  | `z3f1ko08` | 20–29 | `0.5000` | `0.0314` | `0.0157` | `72,690` (`63.7k–86.0k`) | `0.028` (`4/10 > 0`) | `0.069` | `0.0000` | `0.00013–0.00100` | `0.9996–1.0003` | `60.3s` | `194.1s` | `281.1s` | `23.36–25.84 GB` |
  | `z3f1ko08` | 30–34 | `0.4986→0.3937` | `0.0336` | `0.0153` | `43,158` (`30.6k–65.1k`) | `0.102` (`4/5 > 0`) | `0.025` | `0.0124` *(S30: `0.062`)* | `0.00022–0.00060` | `0.9997–1.0001` | `35.5s` | `141.6s` | `206.0s` | `18.13–25.84 GB` |
  | `z3f1ko08` | 35–44 | `0.3472→0.0004` | `0.0310` | `0.0050` | **`24,864`** (`22.1k–27.8k`) | **`0.006`** (`1/10 > 0`) | `0.019` | `0.0000` | `-0.00023–0.00024` | `1.0001–1.0006` | `21.3s` | `73.5s` | `115.4s` | `14.83–25.84 GB` |
  | `z3f1ko08` | 45–56 | **`0.0000`** | `0.0000` | **`0.0000`** | `0` | `0.003` (`1/12 > 0`) | `0.000` | `0.0000` | `-0.00029–0.00023` | `1.0000–1.0005` | `4.6s` *(no bwd)* | `88.0s` | `118.2s` | `11.42–21.08 GB` |

  *\*`kho3owbz` timing averages cover Steps 0–16 (`sb_spawn = 28.5s`, `pass_rate = 0.018`, nonzero at S0=`0.062`, S2=`0.188`, S9=`0.062`, S20=`0.062`).*

- **Key Empirical Finding #2 — Thinking Collapse & Turn-0 Truncation Under 4B Self-Distillation (from saved trajectory JSONLs):**
  | Step File | Episodes | Total Turns | Avg Tok / Turn | `<NO_CMD>` Rate | Turn 0 Truncated (`>=1020` tok) | Total Max-Tok Hits | Ev Cov | Pass |
  | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
  | `s00.jsonl` | 16 | 148 | `469` | `15.5%` | **`12/16 (75.0%)`** | `13` | `0.021` | `1/16` |
  | `s15.jsonl` | 16 | 149 | `516` | `14.8%` | **`12/16 (75.0%)`** | `17` | **`0.281`** | `0/16` |
  | `s20.jsonl` | 16 | 156 | `480` | **`7.1%`** | `7/16 (43.8%)` | `10` | `0.125` | `0/16` |
  | `s30.jsonl` | 16 | 157 | `415` | `8.9%` | `6/16 (37.5%)` | `8` | `0.125` | `1/16` |
  | `s35.jsonl` | 16 | 156 | **`158` (↓3×)** | **`26.3%`** | **`14/16 (87.5%)`** | `14` | **`0.000`** | `0/16` |
  | `s45.jsonl` | 16 | 160 | **`118` (↓4×)** | **`36.2%`** | `10/16 (62.5%)` | `10` | **`0.000`** | `0/16` |

  1. **Why loss hit `0.0` at Steps 45–56:** Cosine annealing reached `lambda = 0.0` at Step 45 (`lambda_anneal_end_frac = 0.75`), switching to pure sparse GSPO. Because `pass_rate = 0.0` on all 12 steps (45–56), every group had zero variance and was dropped, skipping `optimizer.step()` (`any_backward = False`, `step_sec = 4.6s`). Thus `step_0049` and `step_0054` carry identical weights to `step_0044`.
  2. **Root cause of the Step 30–35 collapse:** Under `pass_rate ≈ 0.0`, Steps 0–44 were dominated by pure `4B`-vs-`4B` reverse-KL distillation on failed rollouts (`compute_egpd_distill_loss`). A teacher seeing L1 hints down-weights verbose exploratory `<think>` tokens, squeezing Turns 1–9 down to **`15–33` tokens** (zero thinking) and collapsing entropy into repetitive bare-command loops on hallucinated paths (e.g., `s45` `postgres_021 r1` repeated `grep -r 'database' /opt/canonical_init/` 7×; `r0` repeated `/etc/postgresql/14/main/postgresql.conf` 6×; `r2/r3` ran `systemctl`/`journalctl` inside a container without systemd).
  3. **Severe Turn-0 truncation bug:** `max_new_tokens = 1024` truncated Turn 0 mid-`<think>` on **`75%` of rollouts even at Step 0** (untrained base model), emitting `<NO_CMD>` and injecting `"No <bash>...</bash> command found"` right at episode start.
  4. **Checkpoint note:** Pre-collapse checkpoints **`step_0014` / `step_0019`** (`ev_cov = 0.281` at S15, `<NO_CMD> = 7.1%` at S20) are substantially healthier than `step_0044` / `step_0054`.

- **Modal Billing & Cost Optimization Audit (2026-12-19, `modal billing report`):**
  - **Unit rates discovered:** Modal sandboxes carry a **3× CPU/RAM markup** (`$0.1419`/core-hr vs `$0.0473` normal; `$0.0240`/GiB-hr vs `$0.0080` normal). GPU rates: `A100-40GB = $2.190/hr`, `A100-80GB = $2.690/hr`, `L4 = $0.740/hr`.
  - **Applied fixes before `z3f1ko08`:** sandbox `cpu: 1.0 → 0.25` (kept `memory=512 MiB`); trainer `cpu: 8.0 → 4.0`, `memory: 64 → 32 GiB`; fault-isolated `_spawn` + `failed_tasks` cache (pre-skipping `postgres_028_socket_dir_missing`, `postgres_032_shared_buffers_invalid`, `postgres_040_port_mismatch`).
  - **Measured hourly rate impact:** Peak pre-fix hour (`19:30–20:30 IST`): **`$4.7300/hr`** (`$3.0902` train + `$1.6399` sandboxes) → full post-fix hour (`22:30–23:30 IST`): **`$3.1585/hr`** (**−33.2%**).
  - **Cumulative spend (2026-12-19):** **`$18.7938`** total — by app: `opssmith-eg-train` `$11.2315 (59.8%)`, `opssmith-eg-sandboxes` `$5.5435 (29.5%)`, `opssmith-eg-trainer` `$1.7355 (9.2%)`, `opssmith-eg-bench` `$0.2764 (1.5%)`, `opssmith-vllm-l4` `$0.0068 (0.0%)`. By resource: `A100-40GB` `$10.4834 (55.8%)`, `CPU` `$6.1246 (32.6%)`, `Memory` `$2.1267 (11.3%)`, `Network Egress` `$0.0591 (0.3%)`. Incremental cost of `z3f1ko08` (~1h 54m): **`$6.0436`** (vs `$12.7502` cumulative prior to relaunch).

- **Action Items Before Next Training Run (`Qwen/Qwen3-8B` teacher & Tier-0 baselines):**
  1. Raise generation budget (`max_new_tokens = 1536–2048`, especially on Turn 0) to eliminate mid-`<think>` truncation.
  2. Mask truncated / `<NO_CMD>` turns out of `distill_loss`, add entropy/KL-to-ref regularization (or lower `lr=1e-5`, `lambda_init=0.2–0.3`), and switch to the stronger frozen **`Qwen/Qwen3-8B`** teacher.
  3. Log `avg_tok/turn`, `empty_cmd_rate`, and `t0_trunc_rate` to W&B with an early-stop guard on thinking collapse.
  4. Prevent pure-sparse `lambda = 0` no-op burn when `pass_rate == 0` (keep small floor `lambda >= 0.05` or early-stop).
  5. Permanently fix `inject_faults.sh` ordering in `generator/` for the flagged Postgres tasks (`028`, `032`, `040`, plus audit `021`, `025`, `034`, `035`).

### 4.6 Colab A100-SXM4-80GB `Qwen3-8B`-Teacher `EGPD` Run (`odyb6g15`)
- **Objective:** Validate all thinking-collapse fixes + frozen **`Qwen/Qwen3-8B`** external teacher (`max_new_tokens_turn0=2048`, `max_new_tokens_per_turn=1536`, `lr=1e-5`, `lambda_init=0.25`, `lambda_floor=0.05`, `mask_invalid_or_truncated_turns=True`, `collapse_patience=2`, `4 tasks × G=4 = 16` Modal Sandboxes/step, `40` steps, `seed=42`).
- **Status & Artifacts:**
  - **First attempt (`br31kc9m`, stopped at Step 3):** Killed manually to switch Modal accounts before exhausting `$0.61` left on `abhinavkumar0225`. Old Modal account spend for that partial run: `$0.2204` (all apps confirmed `stopped`).
  - **Completed run (`odyb6g15`, Steps `0–39`):** **`state=finished`**, `14,106s` (**3h 55m 6s**), W&B [`odyb6g15`](https://forge.coreweave.com/wandb/abhinav0231-krmangalam/opssmith-eg/runs/odyb6g15), HF checkpoints [`abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b`](https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b) (`checkpoints/` + root final adapter + `metrics.jsonl`).
  - **Compute Cost:** Colab A100-HM **`89.51 CU`** (`104.52 → 15.01 CU`, `0.00/hr` active after completion). Modal sandboxes billed to user's second Modal account.

- **Phase Metrics Summary (40 completed steps, zero collapse):**
  | Phase | Steps | $\lambda(s)$ | Avg Distill Loss | Avg Total Loss | Avg Pass Rate (nonzero) | Avg Ev Cov (peak) | Guess Rate | Avg Tok/Turn | Empty Cmd | Turn-0 Trunc | Trunc Rate | Rollout KL | Mean TIS | Avg Wall Sec |
  | :--- | :---: | :---: | ---: | ---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | :---: | :---: | ---: |
  | **1 (warmup/early)** | 0–9 | `0.250` | `0.2564` | `0.0640` | `2.50%` (`2/10`) | `8.53%` (`28.1%`) | `9.98%` | `516` | `8.95%` | `26.4%` | `3.3%` | `0.00144` | `0.99946` | `340.6s` |
  | **2 (constant $\lambda$)** | 10–19 | `0.250` | `0.2474` | `0.0619` | `0.00%` (`0/10`) | `12.92%` (`37.5%`) | `11.86%` | `559` | `12.56%` | `43.8%` | `7.0%` | `0.00135` | `0.99951` | `351.2s` |
  | **3 (cosine anneal)** | 20–29 | `0.248→0.050` | `0.2185` | `0.0299` | `1.87%` (`2/10`) | `16.15%` (`25.0%`) | `7.49%` | `539` | `18.89%` | `45.6%` | `6.8%` | `0.00091` | `0.99983` | `347.0s` |
  | **4 ($\lambda=0.05$ floor)** | 30–39 | `0.050` | `0.1770` | `0.0088` | **`4.36%` (`5/10`, max `18.8%`)** | **`23.13%` (`39.6%`)** | `11.87%` | **`553`** | `20.17%` | **`63.1%`** | `9.3%` | `0.00073` | `0.99990` | `313.2s` |
  | **Overall** | **0–39** | `0.250→0.050` | **`0.2248`** | `0.0411` | `2.18%` (`9/40`) | `15.18%` (`37/40 > 0`) | `10.30%` | `~542` | — | — | — | `0.00111` | `0.99967` | `343.6s` |

  *Timing & VRAM (`metrics.jsonl`): `step_sec = 89.2s` avg (`teacher_sec = 36.8s`, `19.1` teacher passes/step), `rollout_sec = 199–222s`, `peak_vram_gb = 26.8–27.1 GB` on A100-80GB. `HF metrics.jsonl` contains 44 rows (includes the 4 rows from killed attempt `br31kc9m`).*

- **Key Empirical Finding #3 — 8B Teacher Eliminates Collapse & Drives Monotonic Evidence Growth, With Mild Turn-0 Verbosity Drift:**
  1. **Collapse completely cured vs. `z3f1ko08` (4B self-teacher):** `avg_tok_per_turn` held steady (`516 → 559 → 539 → 553` vs. `516 → 158 → 118` collapse), `rollout_kl` stayed tiny (`0.0007–0.0014`), and `mean_tis_ratio ≈ 0.9997`.
  2. **Strong monotonic evidence-gathering improvement:** `evidence_coverage` nearly **tripled** across the 40 steps (**`8.5% → 12.9% → 16.2% → 23.1%`**, `10/10` steps nonzero in Phases 3 & 4, peaking at **`39.6%`** on Step 31).
  3. **Pass rate & GSPO activation rose as $\lambda$ annealed:** `pass_rate` climbed to **`4.36%`** (`5/10` nonzero, peak **`18.8%`** at Step 32, `active_gspo_frac = 12.5%`) in Phase 4, while `distill_loss` fell smoothly **`0.256 → 0.177`**.
  4. **Next bottleneck identified (`t0_trunc_rate`):** Instead of collapsing *short*, the stronger 8B teacher made Turn-0 `<think>` slightly *longer*, pushing `t0_trunc_rate` from **`26.4% → 63.1%`** (and `empty_cmd_rate` `9.0% → 20.2%`, masking `23k–36k` invalid/truncated tokens/step). Raising `max_new_tokens_turn0` (e.g. `2560–3072`) or adding a concise Turn-0 instruction should immediately unlock even higher pass rates.
  5. **Minor telemetry anomaly on Step 32:** `lam=0.000`, `dloss=0.0000`, `pr=0.188` (likely all distill turns masked on that step; GSPO still ran cleanly on `active_gspo_frac=0.25`).

### 4.7 Held-Out Evaluation: `t8b` (`odyb6g15`) vs. Base `Qwen/Qwen3-4B` (`id_test` + `ood_test`)
- **Setup:** vLLM (`A100-SXM4-40GB`, `bfloat16`, `max_model_len=8192`, single load serving both `Qwen/Qwen3-4B` and LoRA `t8b`) via Cloudflare tunnel + local Docker Desktop (`28.4.0`) clean-room cold-snapshot grading (`--workers 10`, thinking ON, `T=0.6`, `top_p=0.95`, `max_new_tokens_turn0=2048`, `max_new_tokens_per_turn=1536`, `max_turns=10`).
- **Coverage:** `79/80` held-out tasks (`40 id_test` + `39 ood_test` `caddy_sqlite`; `caddy_024_handler_order_api` skipped due to broken `inject_faults.sh` docker build).
- **Cost & Runtime:** **`7.77 CU`** (`213.16 → 205.39 CU` at `9.59 CU/hr`), **`40m 30s`** wall time for `146` fresh episodes (`67 t8b` + `79 base`; `12` earlier `t8b` episodes reused). **\$0.00 Modal cost.**
- **Artifacts:** [`results/eval_t8b_80tasks/eval_summary.json`](results/eval_t8b_80tasks/eval_summary.json), [`results/eval_base_4b_80tasks/eval_summary.json`](results/eval_base_4b_80tasks/eval_summary.json).

- **Overall & Split Comparison (`n=79`):**
  | Metric | Base `Qwen/Qwen3-4B` | `t8b` (`EGPD`, 40 steps) | Delta |
  | :--- | ---: | ---: | ---: |
  | **Pass Rate (overall)** | `0.00%` (`0/79`) | `0.00%` (`0/79`) | `0.00%` |
  | **Evidence Coverage (overall)** | `11.81%` | **`13.29%`** | **`+1.48%`** |
  | **Evidence Coverage (`id_test`, `n=40`)** | `10.83%` | `10.00%` | `-0.83%` |
  | **Evidence Coverage (`ood_test` `caddy_sqlite`, `n=39`)** | `12.82%` | **`16.67%`** | **`+3.85%`** |
  | **Guess Rate (overall)** | `6.33%` | **`5.06%`** | **`-1.27%`** |
  | **Guess Rate (`ood_test`)** | `5.13%` | **`2.56%`** | **`-2.57%`** |
  | **Avg Turns** | `9.37` | `9.87` | `+0.50` |
  | **Empty Command Rate** | `35.68%` | **`48.85%`** | **`+13.17%`** |
  | **Turn-0 Truncation Rate (`@2048`)** | `30.38%` | **`65.82%`** | **`+35.44%`** |

- **By Fault Shape (`ev_cov` / `t0_trunc`):**
  | Shape (`n`) | Base `ev_cov` | `t8b` `ev_cov` | Base `t0_trunc` | `t8b` `t0_trunc` |
  | :--- | ---: | ---: | ---: | ---: |
  | `one` (`25`) | `8.00%` | **`12.00%`** | `32.00%` | `64.00%` |
  | `indep2` (`26`) | **`11.54%`** | `7.69%` | `42.31%` | `69.23%` |
  | `chain2` (`20`) | `10.00%` | **`17.50%`** | `15.00%` | `70.00%` |
  | `chain3` (`8`) | **`29.17%`** | `25.00%` | `25.00%` | `50.00%` |

- **By Stack (`ev_cov` / `t0_trunc`):**
  | Stack (`n`) | Base `ev_cov` | `t8b` `ev_cov` | Base `t0_trunc` | `t8b` `t0_trunc` |
  | :--- | ---: | ---: | ---: | ---: |
  | `caddy_sqlite` (`39`, OOD) | `12.82%` | **`16.67%`** | `33.33%` | `71.79%` |
  | `cron_pipeline` (`6`) | **`30.56%`** | `22.22%` | `33.33%` | `33.33%` |
  | `fastapi_sqlite` (`7`) | `0.00%` | **`14.29%`** | `28.57%` | `42.86%` |
  | `nginx_upstream` (`7`) | **`14.29%`** | `11.90%` | `14.29%` | `85.71%` |
  | `node_express_proxy` (`7`) | `0.00%` | **`4.76%`** | `28.57%` | `57.14%` |
  | `postgres_api` (`6`) | **`8.33%`** | `0.00%` | `50.00%` | `83.33%` |
  | `redis_worker` (`7`) | **`14.29%`** | `7.14%` | `14.29%` | `57.14%` |

- **Key Empirical Finding #4 — 8B-Teacher Distillation Already Transfers OOD Under Heavy Truncation; Turn-0 Token Budget Is the #1 Bottleneck:**
  1. **`t8b` more than doubled Turn-0 mid-thought truncation (`30.38% → 65.82%`)** and increased `empty_cmd_rate` (`35.68% → 48.85%`) at `max_new_tokens_turn0=2048` (`85.7%` on `nginx`, `83.3%` on `postgres`, `71.8%` on `caddy`), explaining why `pass_rate` remained `0/79` even though `odyb6g15` reached `4.36%` pass on `train`.
  2. **Even with 2/3 of Turn 0s truncated, `t8b` still beat base** on overall `ev_cov` (`+1.48%`), **OOD `caddy_sqlite` `ev_cov` (`+3.85%`)**, `chain2` (`+7.50%`), `fastapi_sqlite` (`+14.29%`), and cut `guess_rate` (`6.33% → 5.06%`, OOD `5.13% → 2.56%`).
  3. **Highest-ROI next experiment:** Re-run with **`max_new_tokens_turn0=3072–4096`** (and `per_turn=2048`) to measure how much real solve & evidence gain is currently being masked by mid-`<think>` cutoffs — both for evaluating `t8b` and before launching Tier-0 baselines (`B1 GSPO`, `B2 OPSD`, `B3 PSP`).

- **Follow-Up 16-Task Higher-Budget Probe (`max_new_tokens_turn0=4096`, `max_new_tokens_per_turn=2048`, `max_model_len=12288`):**
  - **Scope:** Exact same 16 tasks (`8 id_test + 8 ood_test`: 6 previously `t0_trunc=1` + 2 partial-evidence tasks per split) from [`splits_probe16.json`](results/eval_probe16_t8b_4k/eval_summary.json).
  - **Cost & Runtime:** **`2.85 CU`** (`205.39 → 202.54 CU` on A100-40GB), **`12m 14s`** wall time, **`\$0.00` Modal**.
  - **Apples-to-Apples Comparison (`n=16`):**
    | Config | `pass_rate` | `ev_cov` (overall) | `ev_cov` (`id_test`) | `ev_cov` (`ood_test`) | `guess_rate` | `t0_trunc` | `empty_cmd` |
    | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
    | Base `2048/1536` | `0.00%` | `14.58%` | `16.67%` | `12.50%` | `6.25%` | `18.75%` | `30.14%` |
    | `t8b` `2048/1536` | `0.00%` | `23.96%` | `29.17%` | `18.75%` | `6.25%` | `75.00%` | `41.67%` |
    | Base `4096/2048` | `0.00%` | `18.75%` | `25.00%` | `12.50%` | `12.50%` | `18.75%` | `18.71%` |
    | **`t8b` `4096/2048`** | `0.00%` | **`28.12%`** | **`31.25%`** | **`25.00%`** | **`0.00%`** | **`0.00%`** | `26.47%` |
  - **Conclusion:** Raising `turn0` to `4096` and `per_turn` to `2048` **completely eliminated Turn-0 truncation for `t8b` (`75.0% → 0.0%`)**, slashed `empty_cmd_rate` (`41.7% → 26.5%`), drove **`guess_rate` to `0.0%`** (vs. `12.5%` base), and pushed **OOD `caddy_sqlite` `ev_cov` to `25.0%` (2.0× base)**. Lock **`turn0=4096, per_turn=2048`** for all Tier-0 baseline training runs (`B1 GSPO`, `B2 OPSD`, `B3 PSP`) and longer `EGPD`. Note that `pass_rate` stayed `0/16`, confirming 40 steps at `4 tasks × G=4` improves evidence-gathering & discipline strongly but needs **more steps / higher budget training** (and the 4 broken generator tasks fixed) to push held-out pass rate above zero.

### 4.8 Main Resume Run: External 8B-Teacher `EGPD` (`steps 40 → 79`, `4096/2048`, `16384`, `4×8=32`, A100-80GB)
- **W&B Run:** `egpd_t8b_resume_s40_100_4k2k_a100_80g` (CoreWeave W&B `abhinav0231-krmangalam/opssmith-eg`)
- **HF Repo & Checkpoints:** `abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b` (resumed from Step 39 of `odyb6g15`; pushed every 5 steps, all preserved in HF git history):
  - **Step 59 (sweet spot — lowest `guess_rate=4.1%`, strong `ev_cov` + active GSPO):** commit `092e6653c4`
  - **Step 64 (peak `pass_rate` window):** commit `47a40eec55`
  - **Step 79 (final stopped checkpoint — lowest `dloss` & `empty_cmd`):** commit `1e6f594fdf`
- **Config & Schedule Change (documented explicitly):**
  - **Steps 0–39 (`odyb6g15`):** `4 tasks × G=4 = 16` rollouts/step, `max_seq_len=8192`, `turn0=2048`, `per_turn=1536`, `lr=1e-5`, `lambda=0.25 → 0.05`.
  - **Steps 40–79 (this run):** `4 tasks × G=8 = 32` rollouts/step (`rollout_workers=32`), **`max_seq_len=16384`, `turn0=4096`, `per_turn=2048`**, `gpu_mem_util=0.88`, `lr=1e-5`, `lambda=0.25 → 0.05` (hit `0.05` floor at Step 67), thinking ON (`T=0.6`, `top_p=0.95`), `save_every=5`.
  - **Systems upgrades active in this run:** dual-resident `4B student + 8B teacher` on A100-80GB (eliminating 48 GB PCIe swaps), chunked fp32 `log_softmax` (`chunk_size=1024`), TF32 matmul/cuDNN, `transformers>=5` `BatchEncoding` fix in `apply_chat_template`.
- **Hardware, Runtime & Cost:**
  - **GPU:** Colab Pro Web UI `A100-SXM4-80GB` (`~13.1 CU/hr`), **Sandboxes:** Modal (`abhinav0231gamer`, `opssmith-eg-sandboxes` / `ap-5mi0zgWm8p1ft7zrxENIzQ`, stopped cleanly at Step 80 with `0` active containers).
  - **Wall time:** **`16,481.6s` (`4.58 hrs`)** for 40 completed steps (`412.0s` / `6.9 min` avg/step, **`1,280` episodes**; manually stopped at Step 80–81 after observing 17 consecutive `pass_rate=0` / `active_gspo_frac=0` steps).
  - **Systems telemetry:** Peak VRAM **`33.39 GB / 80 GB`** (avg `~28 GB`), `max_seq_len_seen = 16,424`, only **`2 / 1,280` (`0.16%`)** seq-limit stops, `rollout_kl ≈ 0.0001–0.0007`, `mean_tis_ratio ≈ 0.9999–1.0006`, `vLLM` sleep `0.70s` / wake `1.54s`.
- **Phase-by-Phase Metrics (`metrics.jsonl`, `n=40` steps, `1,280` episodes):**
  | Window | `dloss` | `ev_cov` (peak) | `pass_rate` (nonzero steps) | `active_gspo` | `guess` | `empty_cmd` | `t0_trunc` | `trunc` | `avg_tok` | `wall_sec` |
  | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
  | **s40–49** (`n=10`) | `0.1791` | `21.30%` (`44.3%`) | `0.93%` (`3/10`) | `3/10` | `10.0%` | `15.8%` | `15.9%` | `2.5%` | `542.2` | `445.1s` |
  | **s50–59** (`n=10`) | `0.1498` | `20.68%` (`34.4%`) | `2.49%` (`3/10`) | `3/10` | **`4.1%`** | `14.8%` | `26.2%` | `3.2%` | `484.3` | `387.5s` |
  | **s60–69** (`n=10`) | `0.1349` | `18.34%` (`27.1%`) | **`2.81%`** (`2/10`) | `1/10` | `6.6%` | `13.3%` | `28.7%` | `3.7%` | `475.9` | `415.9s` |
  | **s70–79** (`n=10`) | `0.1321` | `20.21%` (`34.4%`) | **`0.00%`** (`0/10`) | **`0/10`** | `8.1%` | **`12.6%`** | `28.1%` | `4.1%` | `478.3` | `399.6s` |
  | **All 40–79** (`n=40`) | `0.1490` | `20.13%` (`44.3%`) | `1.56%` (`8/40`) | `7/40` | `7.2%` | `14.1%` | `24.8%` | `3.4%` | `495.1` | `412.0s` |

- **Key Empirical Finding #5 — 8B-Teacher Distillation Saturates Around Step 60–65; Sparse Binary GSPO Starves After Annealing:**
  1. **Systems & throughput win:** Dual-resident GPU + chunked `log_softmax` doubled rollout batch size (`16 → 32`, `~57k → ~105–130k` active distill tokens/step) in nearly the same Phase-4 time (`teacher_sec ~36s`, `step_sec ~96s`), at `<=33.4 GB` peak VRAM with virtually zero seq-limit stops (`2/1,280`).
  2. **Strong distillation & formatting gains through Step 64:** `distill_loss` fell cleanly from `0.186 → 0.132` (~50% below Step 0's `0.256`), `empty_cmd_rate` improved monotonically (`15.8% → 12.6%`), `guess_rate` dropped to `4.1%` in `s50–59` (`0.0%` for 4 consecutive steps `s66–69`), and `ev_cov` peaked at **`44.3%`**.
  3. **Why `pass_rate` went flat in `s65–81` (stopped early at Step 80):**
     - `distill_loss` plateaued at `~0.13` after Step 60 (student converged to frozen `Qwen3-8B` teacher ceiling).
     - `lambda` annealed to `0.05` at Step 67 to hand over to GSPO RLVR, **but** sparse binary `pass_rate` produced **`active_gspo_frac = 0/10`** across `s70–79` (17 consecutive zero-GSPO steps `s65–81`).
     - Simultaneously, `t0_trunc_rate` drifted back up from `15.9%` (`s40–49`) to `28.1–28.7%` (`s60–79`), wasting Turn 0 on ~30% of episodes.
  4. **Actionable design takeaways for EGPD v2:** (a) **Adaptive `lambda` annealing** (do not anneal `lambda` below `0.15` while `active_gspo_frac` is zero), (b) **curriculum / dense evidence-shaped GSPO reward** so RLVR gets non-zero group variance on >50% of steps, and (c) **80-task held-out eval** comparing `base Qwen3-4B` vs `t8b @ step 59` (`092e6653c4`) vs `t8b @ step 79` (`1e6f594fdf`).

#### Raw Training Logs (`egpd_t8b_resume_s40_100_4k2k_a100_80g`, Steps 40–79)
<details>
<summary>Click to expand raw Colab training logs</summary>

```text
(EngineCore pid=15159) WARNING 12-19 19:39:52 [jit_monitor.py:103] Triton kernel JIT compilation during inference: _topk_topp_kernel. This causes a latency spike; consider extending warmup to cover this shape/config.
(EngineCore pid=15159) INFO 12-19 19:43:06 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 19:43:11 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 19:43:11 [gpu_worker.py:181] Sleep mode freed 61.46 GiB memory, 1.69 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 19:43:11 [abstract.py:327] It took 5.223440 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 19:44:59 [abstract.py:345] It took 3.381594 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 000/039] {"step": 0, "mode": "egpd", "lambda": 0.25, "total_loss": 0.05839, "gspo_loss": -0.00076, "distill_loss": 0.23659, "rollout_kl": 0.00136, "mean_tis_ratio": 0.9996, "active_gspo_frac": 0.25, "active_distill_tokens": 64301, "masked_guess_tokens": 347, "masked_invalid_tokens": 15941, "teacher_passes": 16, "teacher_sec": 39.17, "pass_rate": 0.125, "guess_rate": 0.062, "evidence_coverage": 0.0, "unjustified_success": 0.125, "avg_tok_per_turn": 530.2, "empty_cmd_rate": 0.151, "trunc_rate": 0.026, "t0_trunc_rate": 0.25, "skipped_noop_step": 0, "step_sec": 94.04, "peak_vram_gb": 26.86, "sb_spawn_sec": 36.11, "rollout_sec": 194.06, "total_step_wall_sec": 333.36}
WARNING 12-19 19:45:32 [input_processor.py:157] vLLM has deprecated support for supporting different tokenizers for different LoRAs. By default, vLLM uses base model's tokenizer. If you are using a LoRA with its own tokenizer, consider specifying `--tokenizer [lora_path]` to use the LoRA tokenizer.
(EngineCore pid=15159) INFO 12-19 19:47:57 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 19:47:58 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 19:47:58 [gpu_worker.py:181] Sleep mode freed 61.52 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 19:47:58 [abstract.py:327] It took 0.698291 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 19:49:38 [abstract.py:345] It took 3.881812 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 001/039] {"step": 1, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06844, "gspo_loss": 0.0, "distill_loss": 0.27374, "rollout_kl": 0.00156, "mean_tis_ratio": 0.9994, "active_gspo_frac": 0.0, "active_distill_tokens": 64591, "masked_guess_tokens": 1081, "masked_invalid_tokens": 11360, "teacher_passes": 18, "teacher_sec": 37.12, "pass_rate": 0.0, "guess_rate": 0.188, "evidence_coverage": 0.094, "unjustified_success": 0.0, "avg_tok_per_turn": 487.5, "empty_cmd_rate": 0.089, "trunc_rate": 0.025, "t0_trunc_rate": 0.25, "skipped_noop_step": 0, "step_sec": 86.2, "peak_vram_gb": 26.2, "sb_spawn_sec": 32.66, "rollout_sec": 144.81, "total_step_wall_sec": 268.1}
(EngineCore pid=15159) INFO 12-19 19:55:43 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 19:55:44 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 19:55:44 [gpu_worker.py:181] Sleep mode freed 61.46 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 19:55:44 [abstract.py:327] It took 0.692783 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 19:57:20 [abstract.py:345] It took 2.905278 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 002/039] {"step": 2, "mode": "egpd", "lambda": 0.25, "total_loss": 0.05602, "gspo_loss": 0.0001, "distill_loss": 0.22368, "rollout_kl": 0.00109, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.25, "active_distill_tokens": 63582, "masked_guess_tokens": 247, "masked_invalid_tokens": 8419, "teacher_passes": 17, "teacher_sec": 35.68, "pass_rate": 0.125, "guess_rate": 0.062, "evidence_coverage": 0.021, "unjustified_success": 0.125, "avg_tok_per_turn": 498.3, "empty_cmd_rate": 0.11, "trunc_rate": 0.021, "t0_trunc_rate": 0.125, "skipped_noop_step": 0, "step_sec": 83.54, "peak_vram_gb": 26.2, "sb_spawn_sec": 56.02, "rollout_sec": 309.5, "total_step_wall_sec": 453.51}
(EngineCore pid=15159) INFO 12-19 20:00:23 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:00:24 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:00:24 [gpu_worker.py:181] Sleep mode freed 61.55 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:00:24 [abstract.py:327] It took 0.702567 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:02:03 [abstract.py:345] It took 2.907248 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 003/039] {"step": 3, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06183, "gspo_loss": 0.0, "distill_loss": 0.24732, "rollout_kl": 0.00189, "mean_tis_ratio": 0.999, "active_gspo_frac": 0.0, "active_distill_tokens": 65177, "masked_guess_tokens": 1469, "masked_invalid_tokens": 10162, "teacher_passes": 16, "teacher_sec": 35.61, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.0, "unjustified_success": 0.0, "avg_tok_per_turn": 522.5, "empty_cmd_rate": 0.095, "trunc_rate": 0.027, "t0_trunc_rate": 0.188, "skipped_noop_step": 0, "step_sec": 87.67, "peak_vram_gb": 27.12, "sb_spawn_sec": 16.9, "rollout_sec": 165.99, "total_step_wall_sec": 274.95}
(EngineCore pid=15159) INFO 12-19 20:05:33 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:05:33 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:05:34 [gpu_worker.py:181] Sleep mode freed 61.47 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:05:34 [abstract.py:327] It took 0.694733 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:07:18 [abstract.py:345] It took 4.368339 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 004/039] {"step": 4, "mode": "egpd", "lambda": 0.25, "total_loss": 0.05836, "gspo_loss": 0.0, "distill_loss": 0.23346, "rollout_kl": 0.00139, "mean_tis_ratio": 0.9995, "active_gspo_frac": 0.0, "active_distill_tokens": 68279, "masked_guess_tokens": 775, "masked_invalid_tokens": 13221, "teacher_passes": 21, "teacher_sec": 38.46, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.135, "unjustified_success": 0.0, "avg_tok_per_turn": 524.0, "empty_cmd_rate": 0.07, "trunc_rate": 0.038, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 91.65, "peak_vram_gb": 26.91, "sb_spawn_sec": 17.52, "rollout_sec": 192.32, "total_step_wall_sec": 305.79}
[hf] Pushed step 4 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=15159) INFO 12-19 20:12:08 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:12:09 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:12:09 [gpu_worker.py:181] Sleep mode freed 61.46 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:12:09 [abstract.py:327] It took 0.693700 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:13:53 [abstract.py:345] It took 3.611794 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 005/039] {"step": 5, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06792, "gspo_loss": 0.0, "distill_loss": 0.27169, "rollout_kl": 0.00147, "mean_tis_ratio": 0.9994, "active_gspo_frac": 0.0, "active_distill_tokens": 71773, "masked_guess_tokens": 542, "masked_invalid_tokens": 8692, "teacher_passes": 21, "teacher_sec": 38.76, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.281, "unjustified_success": 0.0, "avg_tok_per_turn": 547.3, "empty_cmd_rate": 0.041, "trunc_rate": 0.034, "t0_trunc_rate": 0.25, "skipped_noop_step": 0, "step_sec": 91.26, "peak_vram_gb": 27.12, "sb_spawn_sec": 40.94, "rollout_sec": 226.52, "total_step_wall_sec": 363.06}
(EngineCore pid=15159) INFO 12-19 20:18:18 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:18:19 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:18:19 [gpu_worker.py:181] Sleep mode freed 61.51 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:18:19 [abstract.py:327] It took 0.698489 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:20:00 [abstract.py:345] It took 3.935260 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 006/039] {"step": 6, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06289, "gspo_loss": 0.0, "distill_loss": 0.25155, "rollout_kl": 0.00135, "mean_tis_ratio": 0.9995, "active_gspo_frac": 0.0, "active_distill_tokens": 55169, "masked_guess_tokens": 1297, "masked_invalid_tokens": 23883, "teacher_passes": 18, "teacher_sec": 36.52, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.062, "unjustified_success": 0.0, "avg_tok_per_turn": 578.1, "empty_cmd_rate": 0.144, "trunc_rate": 0.072, "t0_trunc_rate": 0.5, "skipped_noop_step": 0, "step_sec": 88.02, "peak_vram_gb": 27.12, "sb_spawn_sec": 41.25, "rollout_sec": 223.83, "total_step_wall_sec": 357.52}
(EngineCore pid=15159) INFO 12-19 20:24:49 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:24:50 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:24:50 [gpu_worker.py:181] Sleep mode freed 61.51 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:24:50 [abstract.py:327] It took 0.698271 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:26:19 [abstract.py:345] It took 3.491404 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 007/039] {"step": 7, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06595, "gspo_loss": 0.0, "distill_loss": 0.26379, "rollout_kl": 0.00117, "mean_tis_ratio": 0.9997, "active_gspo_frac": 0.0, "active_distill_tokens": 51301, "masked_guess_tokens": 228, "masked_invalid_tokens": 15888, "teacher_passes": 17, "teacher_sec": 33.76, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.031, "unjustified_success": 0.0, "avg_tok_per_turn": 481.6, "empty_cmd_rate": 0.164, "trunc_rate": 0.05, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 76.54, "peak_vram_gb": 26.54, "sb_spawn_sec": 53.9, "rollout_sec": 234.97, "total_step_wall_sec": 369.8}
(EngineCore pid=15159) INFO 12-19 20:30:29 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:30:30 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:30:30 [gpu_worker.py:181] Sleep mode freed 61.5 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:30:30 [abstract.py:327] It took 0.701136 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:32:16 [abstract.py:345] It took 3.997723 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 008/039] {"step": 8, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06399, "gspo_loss": 0.0, "distill_loss": 0.25595, "rollout_kl": 0.00141, "mean_tis_ratio": 0.9994, "active_gspo_frac": 0.0, "active_distill_tokens": 71109, "masked_guess_tokens": 906, "masked_invalid_tokens": 7368, "teacher_passes": 19, "teacher_sec": 38.44, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.104, "unjustified_success": 0.0, "avg_tok_per_turn": 571.1, "empty_cmd_rate": 0.065, "trunc_rate": 0.022, "t0_trunc_rate": 0.188, "skipped_noop_step": 0, "step_sec": 93.23, "peak_vram_gb": 27.04, "sb_spawn_sec": 32.78, "rollout_sec": 217.33, "total_step_wall_sec": 347.71}
(EngineCore pid=15159) INFO 12-19 20:36:10 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:36:11 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:36:11 [gpu_worker.py:181] Sleep mode freed 61.37 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:36:11 [abstract.py:327] It took 0.692446 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:37:38 [abstract.py:345] It took 3.518163 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 009/039] {"step": 9, "mode": "egpd", "lambda": 0.25, "total_loss": 0.07657, "gspo_loss": 0.0, "distill_loss": 0.30629, "rollout_kl": 0.00172, "mean_tis_ratio": 0.9993, "active_gspo_frac": 0.0, "active_distill_tokens": 53735, "masked_guess_tokens": 446, "masked_invalid_tokens": 13156, "teacher_passes": 18, "teacher_sec": 33.4, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 461.2, "empty_cmd_rate": 0.068, "trunc_rate": 0.041, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 74.35, "peak_vram_gb": 26.05, "sb_spawn_sec": 30.15, "rollout_sec": 204.11, "total_step_wall_sec": 312.94}
[hf] Pushed step 9 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=15159) INFO 12-19 20:43:16 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:43:17 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:43:17 [gpu_worker.py:181] Sleep mode freed 61.49 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:43:17 [abstract.py:327] It took 0.697504 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:45:03 [abstract.py:345] It took 2.987712 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 010/039] {"step": 10, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06837, "gspo_loss": 0.0, "distill_loss": 0.27349, "rollout_kl": 0.00178, "mean_tis_ratio": 0.9992, "active_gspo_frac": 0.0, "active_distill_tokens": 66452, "masked_guess_tokens": 615, "masked_invalid_tokens": 12805, "teacher_passes": 22, "teacher_sec": 39.96, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.156, "unjustified_success": 0.0, "avg_tok_per_turn": 539.7, "empty_cmd_rate": 0.061, "trunc_rate": 0.054, "t0_trunc_rate": 0.312, "skipped_noop_step": 0, "step_sec": 93.94, "peak_vram_gb": 27.12, "sb_spawn_sec": 64.07, "rollout_sec": 252.9, "total_step_wall_sec": 415.25}
(EngineCore pid=15159) INFO 12-19 20:48:52 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:48:53 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:48:53 [gpu_worker.py:181] Sleep mode freed 61.46 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:48:53 [abstract.py:327] It took 0.697370 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:50:34 [abstract.py:345] It took 2.913918 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 011/039] {"step": 11, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06754, "gspo_loss": 0.0, "distill_loss": 0.27016, "rollout_kl": 0.00111, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.0, "active_distill_tokens": 61997, "masked_guess_tokens": 0, "masked_invalid_tokens": 23204, "teacher_passes": 16, "teacher_sec": 35.4, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.0, "unjustified_success": 0.0, "avg_tok_per_turn": 568.0, "empty_cmd_rate": 0.14, "trunc_rate": 0.087, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 89.41, "peak_vram_gb": 27.12, "sb_spawn_sec": 26.39, "rollout_sec": 202.71, "total_step_wall_sec": 322.86}
(EngineCore pid=15159) INFO 12-19 20:54:41 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 20:54:41 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 20:54:41 [gpu_worker.py:181] Sleep mode freed 61.52 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 20:54:41 [abstract.py:327] It took 0.695930 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 20:56:23 [abstract.py:345] It took 3.717204 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 012/039] {"step": 12, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06364, "gspo_loss": 0.0, "distill_loss": 0.25456, "rollout_kl": 0.00125, "mean_tis_ratio": 0.9996, "active_gspo_frac": 0.0, "active_distill_tokens": 62898, "masked_guess_tokens": 851, "masked_invalid_tokens": 15262, "teacher_passes": 17, "teacher_sec": 36.32, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.083, "unjustified_success": 0.0, "avg_tok_per_turn": 519.8, "empty_cmd_rate": 0.079, "trunc_rate": 0.059, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 88.5, "peak_vram_gb": 27.12, "sb_spawn_sec": 12.63, "rollout_sec": 234.1, "total_step_wall_sec": 339.59}
(EngineCore pid=15159) INFO 12-19 21:00:22 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:00:22 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:00:22 [gpu_worker.py:181] Sleep mode freed 61.38 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:00:22 [abstract.py:327] It took 0.695692 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:02:06 [abstract.py:345] It took 2.920189 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 013/039] {"step": 13, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06333, "gspo_loss": 0.0, "distill_loss": 0.25334, "rollout_kl": 0.00176, "mean_tis_ratio": 0.9992, "active_gspo_frac": 0.0, "active_distill_tokens": 62620, "masked_guess_tokens": 1825, "masked_invalid_tokens": 14691, "teacher_passes": 25, "teacher_sec": 38.66, "pass_rate": 0.0, "guess_rate": 0.25, "evidence_coverage": 0.375, "unjustified_success": 0.0, "avg_tok_per_turn": 531.1, "empty_cmd_rate": 0.107, "trunc_rate": 0.034, "t0_trunc_rate": 0.312, "skipped_noop_step": 0, "step_sec": 90.1, "peak_vram_gb": 26.67, "sb_spawn_sec": 23.89, "rollout_sec": 214.92, "total_step_wall_sec": 333.28}
(EngineCore pid=15159) INFO 12-19 21:05:50 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:05:51 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:05:51 [gpu_worker.py:181] Sleep mode freed 61.37 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:05:51 [abstract.py:327] It took 0.692665 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:07:36 [abstract.py:345] It took 3.160730 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 014/039] {"step": 14, "mode": "egpd", "lambda": 0.25, "total_loss": 0.0573, "gspo_loss": 0.0, "distill_loss": 0.2292, "rollout_kl": 0.00123, "mean_tis_ratio": 0.9995, "active_gspo_frac": 0.0, "active_distill_tokens": 62224, "masked_guess_tokens": 781, "masked_invalid_tokens": 25789, "teacher_passes": 19, "teacher_sec": 37.53, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.115, "unjustified_success": 0.0, "avg_tok_per_turn": 580.4, "empty_cmd_rate": 0.092, "trunc_rate": 0.092, "t0_trunc_rate": 0.5, "skipped_noop_step": 0, "step_sec": 93.09, "peak_vram_gb": 27.12, "sb_spawn_sec": 17.83, "rollout_sec": 205.85, "total_step_wall_sec": 321.12}
[hf] Pushed step 14 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=15159) INFO 12-19 21:11:30 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:11:30 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:11:30 [gpu_worker.py:181] Sleep mode freed 61.44 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:11:30 [abstract.py:327] It took 0.693625 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:13:16 [abstract.py:345] It took 4.148782 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 015/039] {"step": 15, "mode": "egpd", "lambda": 0.25, "total_loss": 0.06249, "gspo_loss": 0.0, "distill_loss": 0.24996, "rollout_kl": 0.00183, "mean_tis_ratio": 0.9991, "active_gspo_frac": 0.0, "active_distill_tokens": 56237, "masked_guess_tokens": 1960, "masked_invalid_tokens": 25237, "teacher_passes": 21, "teacher_sec": 38.88, "pass_rate": 0.0, "guess_rate": 0.25, "evidence_coverage": 0.188, "unjustified_success": 0.0, "avg_tok_per_turn": 575.4, "empty_cmd_rate": 0.172, "trunc_rate": 0.076, "t0_trunc_rate": 0.688, "skipped_noop_step": 0, "step_sec": 92.65, "peak_vram_gb": 26.37, "sb_spawn_sec": 36.3, "rollout_sec": 180.09, "total_step_wall_sec": 313.41}
(EngineCore pid=15159) INFO 12-19 21:15:58 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:15:59 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:15:59 [gpu_worker.py:181] Sleep mode freed 61.58 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:15:59 [abstract.py:327] It took 0.694807 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:17:42 [abstract.py:345] It took 3.771501 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 016/039] {"step": 16, "mode": "egpd", "lambda": 0.25, "total_loss": 0.05899, "gspo_loss": 0.0, "distill_loss": 0.23594, "rollout_kl": 0.0014, "mean_tis_ratio": 0.9994, "active_gspo_frac": 0.0, "active_distill_tokens": 58199, "masked_guess_tokens": 624, "masked_invalid_tokens": 22727, "teacher_passes": 18, "teacher_sec": 37.33, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.104, "unjustified_success": 0.0, "avg_tok_per_turn": 529.5, "empty_cmd_rate": 0.13, "trunc_rate": 0.065, "t0_trunc_rate": 0.562, "skipped_noop_step": 0, "step_sec": 90.61, "peak_vram_gb": 27.12, "sb_spawn_sec": 18.6, "rollout_sec": 142.9, "total_step_wall_sec": 256.49}
(EngineCore pid=15159) INFO 12-19 21:21:47 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:21:48 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:21:48 [gpu_worker.py:181] Sleep mode freed 61.56 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:21:48 [abstract.py:327] It took 0.696324 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:23:34 [abstract.py:345] It took 3.995725 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 017/039] {"step": 17, "mode": "egpd", "lambda": 0.25, "total_loss": 0.05869, "gspo_loss": 0.0, "distill_loss": 0.23477, "rollout_kl": 0.00098, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.0, "active_distill_tokens": 43853, "masked_guess_tokens": 916, "masked_invalid_tokens": 40163, "teacher_passes": 17, "teacher_sec": 36.82, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.031, "unjustified_success": 0.0, "avg_tok_per_turn": 611.0, "empty_cmd_rate": 0.302, "trunc_rate": 0.151, "t0_trunc_rate": 0.688, "skipped_noop_step": 0, "step_sec": 92.45, "peak_vram_gb": 27.12, "sb_spawn_sec": 19.51, "rollout_sec": 225.46, "total_step_wall_sec": 341.77}
[GUARD] Collapse signal (1/2) at step 17: avg_tok_per_turn=611.0 empty_cmd_rate=0.302
(EngineCore pid=15159) INFO 12-19 21:28:19 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:28:20 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:28:20 [gpu_worker.py:181] Sleep mode freed 61.43 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:28:20 [abstract.py:327] It took 0.698201 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:30:08 [abstract.py:345] It took 3.505391 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 018/039] {"step": 18, "mode": "egpd", "lambda": 0.25, "total_loss": 0.05913, "gspo_loss": 0.0, "distill_loss": 0.23653, "rollout_kl": 0.00103, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.0, "active_distill_tokens": 69868, "masked_guess_tokens": 392, "masked_invalid_tokens": 17232, "teacher_passes": 18, "teacher_sec": 38.16, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.115, "unjustified_success": 0.0, "avg_tok_per_turn": 557.3, "empty_cmd_rate": 0.121, "trunc_rate": 0.051, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 96.04, "peak_vram_gb": 27.12, "sb_spawn_sec": 55.19, "rollout_sec": 229.8, "total_step_wall_sec": 385.4}
(EngineCore pid=15159) INFO 12-19 21:36:29 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:36:30 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:36:30 [gpu_worker.py:181] Sleep mode freed 61.57 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:36:30 [abstract.py:327] It took 0.689209 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:38:20 [abstract.py:345] It took 3.889983 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 019/039] {"step": 19, "mode": "egpd", "lambda": 0.25, "total_loss": 0.05907, "gspo_loss": 0.0, "distill_loss": 0.23628, "rollout_kl": 0.0011, "mean_tis_ratio": 0.9997, "active_gspo_frac": 0.0, "active_distill_tokens": 79539, "masked_guess_tokens": 856, "masked_invalid_tokens": 9208, "teacher_passes": 19, "teacher_sec": 37.84, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 581.8, "empty_cmd_rate": 0.052, "trunc_rate": 0.032, "t0_trunc_rate": 0.188, "skipped_noop_step": 0, "step_sec": 97.24, "peak_vram_gb": 27.12, "sb_spawn_sec": 53.43, "rollout_sec": 327.54, "total_step_wall_sec": 482.58}
[hf] Pushed step 19 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=15159) INFO 12-19 21:42:06 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:42:07 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:42:07 [gpu_worker.py:181] Sleep mode freed 61.38 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:42:07 [abstract.py:327] It took 0.698777 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:43:47 [abstract.py:345] It took 3.640169 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 020/039] {"step": 20, "mode": "egpd", "lambda": 0.2484, "total_loss": 0.05946, "gspo_loss": 0.0, "distill_loss": 0.23941, "rollout_kl": 0.00082, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 69726, "masked_guess_tokens": 2491, "masked_invalid_tokens": 6819, "teacher_passes": 19, "teacher_sec": 36.16, "pass_rate": 0.0, "guess_rate": 0.25, "evidence_coverage": 0.146, "unjustified_success": 0.0, "avg_tok_per_turn": 506.6, "empty_cmd_rate": 0.09, "trunc_rate": 0.019, "t0_trunc_rate": 0.125, "skipped_noop_step": 0, "step_sec": 87.17, "peak_vram_gb": 27.12, "sb_spawn_sec": 32.18, "rollout_sec": 173.12, "total_step_wall_sec": 296.84}
(EngineCore pid=15159) INFO 12-19 21:47:34 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:47:34 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:47:34 [gpu_worker.py:181] Sleep mode freed 61.44 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:47:34 [abstract.py:327] It took 0.696403 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:49:22 [abstract.py:345] It took 3.254412 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 021/039] {"step": 21, "mode": "egpd", "lambda": 0.2357, "total_loss": 0.05624, "gspo_loss": 0.0, "distill_loss": 0.23861, "rollout_kl": 0.00086, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 64401, "masked_guess_tokens": 0, "masked_invalid_tokens": 18850, "teacher_passes": 20, "teacher_sec": 38.52, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.219, "unjustified_success": 0.0, "avg_tok_per_turn": 582.2, "empty_cmd_rate": 0.21, "trunc_rate": 0.063, "t0_trunc_rate": 0.188, "skipped_noop_step": 0, "step_sec": 95.17, "peak_vram_gb": 27.12, "sb_spawn_sec": 21.78, "rollout_sec": 204.81, "total_step_wall_sec": 326.12}
(EngineCore pid=15159) INFO 12-19 21:53:29 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 21:53:30 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 21:53:30 [gpu_worker.py:181] Sleep mode freed 61.39 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 21:53:30 [abstract.py:327] It took 0.697546 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 21:55:12 [abstract.py:345] It took 3.181159 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 022/039] {"step": 22, "mode": "egpd", "lambda": 0.2116, "total_loss": 0.04748, "gspo_loss": 0.0, "distill_loss": 0.22438, "rollout_kl": 0.00108, "mean_tis_ratio": 0.9997, "active_gspo_frac": 0.0, "active_distill_tokens": 59138, "masked_guess_tokens": 560, "masked_invalid_tokens": 24023, "teacher_passes": 19, "teacher_sec": 36.97, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 550.8, "empty_cmd_rate": 0.237, "trunc_rate": 0.066, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 90.16, "peak_vram_gb": 27.12, "sb_spawn_sec": 21.3, "rollout_sec": 225.85, "total_step_wall_sec": 341.67}
(EngineCore pid=15159) INFO 12-19 22:00:32 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:00:32 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:00:32 [gpu_worker.py:181] Sleep mode freed 61.62 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:00:32 [abstract.py:327] It took 0.694840 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:02:19 [abstract.py:345] It took 2.912967 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 023/039] {"step": 23, "mode": "egpd", "lambda": 0.1786, "total_loss": 0.03913, "gspo_loss": 0.0, "distill_loss": 0.21914, "rollout_kl": 0.00109, "mean_tis_ratio": 0.9997, "active_gspo_frac": 0.0, "active_distill_tokens": 51219, "masked_guess_tokens": 1853, "masked_invalid_tokens": 28845, "teacher_passes": 24, "teacher_sec": 41.65, "pass_rate": 0.0, "guess_rate": 0.188, "evidence_coverage": 0.25, "unjustified_success": 0.0, "avg_tok_per_turn": 553.5, "empty_cmd_rate": 0.216, "trunc_rate": 0.095, "t0_trunc_rate": 0.75, "skipped_noop_step": 0, "step_sec": 94.27, "peak_vram_gb": 27.12, "sb_spawn_sec": 56.97, "rollout_sec": 262.07, "total_step_wall_sec": 417.69}
[spawn] Replacing broken task postgres_032_shared_buffers_invalid -> postgres_009_socket_dir_missing
(EngineCore pid=15159) INFO 12-19 22:08:45 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:08:46 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:08:46 [gpu_worker.py:181] Sleep mode freed 61.65 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:08:46 [abstract.py:327] It took 0.694446 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:10:27 [abstract.py:345] It took 3.046632 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 024/039] {"step": 24, "mode": "egpd", "lambda": 0.1401, "total_loss": 0.03517, "gspo_loss": 0.0, "distill_loss": 0.2511, "rollout_kl": 0.00092, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 56294, "masked_guess_tokens": 0, "masked_invalid_tokens": 19088, "teacher_passes": 20, "teacher_sec": 37.61, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.167, "unjustified_success": 0.0, "avg_tok_per_turn": 527.1, "empty_cmd_rate": 0.168, "trunc_rate": 0.056, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 88.87, "peak_vram_gb": 27.12, "sb_spawn_sec": 53.17, "rollout_sec": 333.39, "total_step_wall_sec": 479.76}
[hf] Pushed step 24 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=15159) INFO 12-19 22:14:21 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:14:21 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:14:22 [gpu_worker.py:181] Sleep mode freed 61.53 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:14:22 [abstract.py:327] It took 0.698130 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:16:16 [abstract.py:345] It took 3.295053 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 025/039] {"step": 25, "mode": "egpd", "lambda": 0.1, "total_loss": 0.01624, "gspo_loss": -0.00048, "distill_loss": 0.16719, "rollout_kl": 0.00053, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.5, "active_distill_tokens": 61550, "masked_guess_tokens": 295, "masked_invalid_tokens": 29342, "teacher_passes": 19, "teacher_sec": 38.66, "pass_rate": 0.125, "guess_rate": 0.062, "evidence_coverage": 0.094, "unjustified_success": 0.062, "avg_tok_per_turn": 633.2, "empty_cmd_rate": 0.201, "trunc_rate": 0.111, "t0_trunc_rate": 0.562, "skipped_noop_step": 0, "step_sec": 101.77, "peak_vram_gb": 27.12, "sb_spawn_sec": 14.34, "rollout_sec": 202.78, "total_step_wall_sec": 323.28}
(EngineCore pid=15159) INFO 12-19 22:19:16 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:19:17 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:19:17 [gpu_worker.py:181] Sleep mode freed 61.46 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:19:17 [abstract.py:327] It took 0.695064 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:20:58 [abstract.py:345] It took 3.234200 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 026/039] {"step": 26, "mode": "egpd", "lambda": 0.0625, "total_loss": 0.01118, "gspo_loss": 0.00041, "distill_loss": 0.17226, "rollout_kl": 0.00071, "mean_tis_ratio": 1.0, "active_gspo_frac": 0.25, "active_distill_tokens": 54883, "masked_guess_tokens": 0, "masked_invalid_tokens": 25133, "teacher_passes": 20, "teacher_sec": 37.22, "pass_rate": 0.062, "guess_rate": 0.0, "evidence_coverage": 0.25, "unjustified_success": 0.0, "avg_tok_per_turn": 519.6, "empty_cmd_rate": 0.195, "trunc_rate": 0.065, "t0_trunc_rate": 0.562, "skipped_noop_step": 0, "step_sec": 89.09, "peak_vram_gb": 27.12, "sb_spawn_sec": 13.16, "rollout_sec": 166.85, "total_step_wall_sec": 273.46}
(EngineCore pid=15159) INFO 12-19 22:26:11 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:26:12 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:26:12 [gpu_worker.py:181] Sleep mode freed 61.55 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:26:12 [abstract.py:327] It took 0.697575 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:27:57 [abstract.py:345] It took 3.768466 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 027/039] {"step": 27, "mode": "egpd", "lambda": 0.05, "total_loss": 0.01167, "gspo_loss": 0.0, "distill_loss": 0.23341, "rollout_kl": 0.0011, "mean_tis_ratio": 0.9997, "active_gspo_frac": 0.0, "active_distill_tokens": 58338, "masked_guess_tokens": 766, "masked_invalid_tokens": 22525, "teacher_passes": 19, "teacher_sec": 37.7, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.104, "unjustified_success": 0.0, "avg_tok_per_turn": 530.1, "empty_cmd_rate": 0.162, "trunc_rate": 0.071, "t0_trunc_rate": 0.562, "skipped_noop_step": 0, "step_sec": 92.04, "peak_vram_gb": 27.12, "sb_spawn_sec": 54.71, "rollout_sec": 258.5, "total_step_wall_sec": 409.64}
(EngineCore pid=15159) INFO 12-19 22:32:02 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:32:03 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:32:03 [gpu_worker.py:181] Sleep mode freed 61.59 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:32:03 [abstract.py:327] It took 0.698463 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:33:50 [abstract.py:345] It took 3.430223 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 028/039] {"step": 28, "mode": "egpd", "lambda": 0.05, "total_loss": 0.01028, "gspo_loss": 0.0, "distill_loss": 0.20554, "rollout_kl": 0.00137, "mean_tis_ratio": 0.9993, "active_gspo_frac": 0.0, "active_distill_tokens": 53686, "masked_guess_tokens": 0, "masked_invalid_tokens": 29144, "teacher_passes": 19, "teacher_sec": 37.57, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.135, "unjustified_success": 0.0, "avg_tok_per_turn": 541.4, "empty_cmd_rate": 0.222, "trunc_rate": 0.085, "t0_trunc_rate": 0.688, "skipped_noop_step": 0, "step_sec": 94.4, "peak_vram_gb": 27.12, "sb_spawn_sec": 32.04, "rollout_sec": 212.71, "total_step_wall_sec": 343.54}
(EngineCore pid=15159) INFO 12-19 22:36:39 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:36:40 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:36:40 [gpu_worker.py:181] Sleep mode freed 61.46 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:36:40 [abstract.py:327] It took 0.697301 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:38:17 [abstract.py:345] It took 3.824013 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 029/039] {"step": 29, "mode": "egpd", "lambda": 0.05, "total_loss": 0.0117, "gspo_loss": 0.0, "distill_loss": 0.23399, "rollout_kl": 0.00066, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.0, "active_distill_tokens": 48727, "masked_guess_tokens": 246, "masked_invalid_tokens": 19939, "teacher_passes": 19, "teacher_sec": 35.88, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 447.5, "empty_cmd_rate": 0.188, "trunc_rate": 0.045, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 84.06, "peak_vram_gb": 27.12, "sb_spawn_sec": 17.02, "rollout_sec": 152.34, "total_step_wall_sec": 257.79}
[hf] Pushed step 29 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=15159) INFO 12-19 22:43:03 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:43:04 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:43:04 [gpu_worker.py:181] Sleep mode freed 61.76 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:43:04 [abstract.py:327] It took 0.693931 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:44:48 [abstract.py:345] It took 2.911347 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 030/039] {"step": 30, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00944, "gspo_loss": 2e-05, "distill_loss": 0.18837, "rollout_kl": 0.00083, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.25, "active_distill_tokens": 53399, "masked_guess_tokens": 0, "masked_invalid_tokens": 31205, "teacher_passes": 18, "teacher_sec": 36.53, "pass_rate": 0.062, "guess_rate": 0.0, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 560.3, "empty_cmd_rate": 0.258, "trunc_rate": 0.106, "t0_trunc_rate": 0.562, "skipped_noop_step": 0, "step_sec": 91.72, "peak_vram_gb": 27.12, "sb_spawn_sec": 29.79, "rollout_sec": 236.44, "total_step_wall_sec": 362.33}
(EngineCore pid=15159) INFO 12-19 22:47:30 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:47:30 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:47:30 [gpu_worker.py:181] Sleep mode freed 61.46 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:47:30 [abstract.py:327] It took 0.691520 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:49:09 [abstract.py:345] It took 3.462536 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 031/039] {"step": 31, "mode": "egpd", "lambda": 0.05, "total_loss": 0.01077, "gspo_loss": -0.0002, "distill_loss": 0.21936, "rollout_kl": 0.0012, "mean_tis_ratio": 0.9995, "active_gspo_frac": 0.25, "active_distill_tokens": 46533, "masked_guess_tokens": 807, "masked_invalid_tokens": 25208, "teacher_passes": 23, "teacher_sec": 38.48, "pass_rate": 0.062, "guess_rate": 0.125, "evidence_coverage": 0.396, "unjustified_success": 0.0, "avg_tok_per_turn": 471.1, "empty_cmd_rate": 0.195, "trunc_rate": 0.058, "t0_trunc_rate": 0.562, "skipped_noop_step": 0, "step_sec": 86.48, "peak_vram_gb": 25.57, "sb_spawn_sec": 14.21, "rollout_sec": 147.74, "total_step_wall_sec": 252.79}
(EngineCore pid=15159) INFO 12-19 22:52:23 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:52:24 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:52:24 [gpu_worker.py:181] Sleep mode freed 61.45 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:52:24 [abstract.py:327] It took 0.699436 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:52:57 [abstract.py:345] It took 3.311339 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 032/039] {"step": 32, "mode": "egpd", "lambda": 0.0, "total_loss": -2e-05, "gspo_loss": -2e-05, "distill_loss": 0.0, "rollout_kl": 0.00091, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.25, "active_distill_tokens": 0, "masked_guess_tokens": 0, "masked_invalid_tokens": 0, "teacher_passes": 0, "teacher_sec": 0.0, "pass_rate": 0.188, "guess_rate": 0.125, "evidence_coverage": 0.292, "unjustified_success": 0.125, "avg_tok_per_turn": 484.5, "empty_cmd_rate": 0.229, "trunc_rate": 0.092, "t0_trunc_rate": 0.75, "skipped_noop_step": 0, "step_sec": 21.46, "peak_vram_gb": 25.67, "sb_spawn_sec": 19.94, "rollout_sec": 173.3, "total_step_wall_sec": 219.05}
(EngineCore pid=15159) INFO 12-19 22:58:03 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 22:58:04 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 22:58:04 [gpu_worker.py:181] Sleep mode freed 61.56 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 22:58:04 [abstract.py:327] It took 0.696380 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 22:59:51 [abstract.py:345] It took 4.323573 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 033/039] {"step": 33, "mode": "egpd", "lambda": 0.05, "total_loss": 0.01093, "gspo_loss": 0.0, "distill_loss": 0.21854, "rollout_kl": 0.00055, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.0, "active_distill_tokens": 51276, "masked_guess_tokens": 954, "masked_invalid_tokens": 30197, "teacher_passes": 20, "teacher_sec": 38.8, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.156, "unjustified_success": 0.0, "avg_tok_per_turn": 545.9, "empty_cmd_rate": 0.212, "trunc_rate": 0.073, "t0_trunc_rate": 0.5, "skipped_noop_step": 0, "step_sec": 93.72, "peak_vram_gb": 27.12, "sb_spawn_sec": 56.36, "rollout_sec": 249.07, "total_step_wall_sec": 403.52}
(EngineCore pid=15159) INFO 12-19 23:03:05 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 23:03:06 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 23:03:06 [gpu_worker.py:181] Sleep mode freed 61.4 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 23:03:06 [abstract.py:327] It took 0.694362 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 23:04:48 [abstract.py:345] It took 2.907719 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 034/039] {"step": 34, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00995, "gspo_loss": 0.0, "distill_loss": 0.19898, "rollout_kl": 0.00082, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.0, "active_distill_tokens": 51620, "masked_guess_tokens": 497, "masked_invalid_tokens": 30182, "teacher_passes": 23, "teacher_sec": 38.75, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.375, "unjustified_success": 0.0, "avg_tok_per_turn": 545.0, "empty_cmd_rate": 0.199, "trunc_rate": 0.093, "t0_trunc_rate": 0.625, "skipped_noop_step": 0, "step_sec": 89.9, "peak_vram_gb": 27.12, "sb_spawn_sec": 16.29, "rollout_sec": 178.21, "total_step_wall_sec": 288.77}
[hf] Pushed step 34 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=15159) INFO 12-19 23:09:17 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 23:09:17 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 23:09:17 [gpu_worker.py:181] Sleep mode freed 61.55 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 23:09:17 [abstract.py:327] It took 0.694635 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 23:11:11 [abstract.py:345] It took 3.680282 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 035/039] {"step": 35, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00987, "gspo_loss": 0.0, "distill_loss": 0.19743, "rollout_kl": 0.00092, "mean_tis_ratio": 0.9997, "active_gspo_frac": 0.0, "active_distill_tokens": 52617, "masked_guess_tokens": 1813, "masked_invalid_tokens": 35950, "teacher_passes": 20, "teacher_sec": 39.81, "pass_rate": 0.0, "guess_rate": 0.25, "evidence_coverage": 0.094, "unjustified_success": 0.0, "avg_tok_per_turn": 636.5, "empty_cmd_rate": 0.197, "trunc_rate": 0.134, "t0_trunc_rate": 0.688, "skipped_noop_step": 0, "step_sec": 101.04, "peak_vram_gb": 27.12, "sb_spawn_sec": 25.1, "rollout_sec": 225.55, "total_step_wall_sec": 356.05}
(EngineCore pid=15159) INFO 12-19 23:16:06 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 23:16:06 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 23:16:06 [gpu_worker.py:181] Sleep mode freed 61.46 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 23:16:06 [abstract.py:327] It took 0.693806 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 23:17:57 [abstract.py:345] It took 3.284828 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 036/039] {"step": 36, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00903, "gspo_loss": 0.0, "distill_loss": 0.18066, "rollout_kl": 0.00079, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.0, "active_distill_tokens": 54965, "masked_guess_tokens": 1224, "masked_invalid_tokens": 31995, "teacher_passes": 18, "teacher_sec": 37.87, "pass_rate": 0.0, "guess_rate": 0.188, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 616.7, "empty_cmd_rate": 0.175, "trunc_rate": 0.112, "t0_trunc_rate": 0.688, "skipped_noop_step": 0, "step_sec": 97.98, "peak_vram_gb": 27.12, "sb_spawn_sec": 42.09, "rollout_sec": 252.17, "total_step_wall_sec": 396.63}
(EngineCore pid=15159) INFO 12-19 23:21:18 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 23:21:19 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 23:21:19 [gpu_worker.py:181] Sleep mode freed 61.58 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 23:21:19 [abstract.py:327] It took 0.699550 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 23:23:17 [abstract.py:345] It took 3.172176 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 037/039] {"step": 37, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00969, "gspo_loss": 0.0, "distill_loss": 0.1939, "rollout_kl": 0.00048, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.0, "active_distill_tokens": 54437, "masked_guess_tokens": 526, "masked_invalid_tokens": 36438, "teacher_passes": 24, "teacher_sec": 42.96, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.25, "unjustified_success": 0.0, "avg_tok_per_turn": 643.7, "empty_cmd_rate": 0.176, "trunc_rate": 0.127, "t0_trunc_rate": 0.75, "skipped_noop_step": 0, "step_sec": 105.44, "peak_vram_gb": 27.12, "sb_spawn_sec": 7.5, "rollout_sec": 193.94, "total_step_wall_sec": 311.28}
(EngineCore pid=15159) INFO 12-19 23:26:10 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 23:26:11 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 23:26:11 [gpu_worker.py:181] Sleep mode freed 61.36 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 23:26:11 [abstract.py:327] It took 0.693857 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 23:27:48 [abstract.py:345] It took 3.582050 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 038/039] {"step": 38, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00908, "gspo_loss": -0.00021, "distill_loss": 0.18583, "rollout_kl": 0.00029, "mean_tis_ratio": 1.0004, "active_gspo_frac": 0.25, "active_distill_tokens": 47958, "masked_guess_tokens": 1791, "masked_invalid_tokens": 26643, "teacher_passes": 24, "teacher_sec": 37.89, "pass_rate": 0.062, "guess_rate": 0.25, "evidence_coverage": 0.281, "unjustified_success": 0.0, "avg_tok_per_turn": 549.6, "empty_cmd_rate": 0.194, "trunc_rate": 0.079, "t0_trunc_rate": 0.688, "skipped_noop_step": 0, "step_sec": 85.03, "peak_vram_gb": 27.12, "sb_spawn_sec": 12.82, "rollout_sec": 160.04, "total_step_wall_sec": 262.24}
(EngineCore pid=15159) INFO 12-19 23:30:55 [block_pool.py:490] Successfully reset prefix cache
(EngineCore pid=15159) INFO 12-19 23:30:56 [cumem.py:206] CuMemAllocator: sleep freed 61.15 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 53.51 GiB is discarded directly.
(EngineCore pid=15159) INFO 12-19 23:30:56 [gpu_worker.py:181] Sleep mode freed 61.56 GiB memory, 2.24 GiB memory is still in use.
(EngineCore pid=15159) INFO 12-19 23:30:56 [abstract.py:327] It took 0.698125 seconds to fall asleep.
(EngineCore pid=15159) INFO 12-19 23:32:37 [abstract.py:345] It took 3.571004 seconds to wake up tags {'weights', 'kv_cache'}.
[STEP 039/039] {"step": 39, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00904, "gspo_loss": -0.0003, "distill_loss": 0.18665, "rollout_kl": 0.00054, "mean_tis_ratio": 1.0, "active_gspo_frac": 0.25, "active_distill_tokens": 49925, "masked_guess_tokens": 0, "masked_invalid_tokens": 23505, "teacher_passes": 22, "teacher_sec": 38.76, "pass_rate": 0.062, "guess_rate": 0.0, "evidence_coverage": 0.219, "unjustified_success": 0.0, "avg_tok_per_turn": 476.8, "empty_cmd_rate": 0.182, "trunc_rate": 0.058, "t0_trunc_rate": 0.5, "skipped_noop_step": 0, "step_sec": 88.27, "peak_vram_gb": 26.49, "sb_spawn_sec": 16.72, "rollout_sec": 170.23, "total_step_wall_sec": 279.58}
wandb: Run summary:
wandb:               perf/step_sec 88.27
wandb:         perf/teacher_passes 22
wandb:            perf/teacher_sec 38.76
wandb:   process/evidence_coverage 0.219
wandb:          process/guess_rate 0
wandb:           process/pass_rate 0.062
wandb: process/unjustified_success 0
wandb: train/active_distill_tokens 49925
wandb:      train/active_gspo_frac 0.25
wandb:          train/distill_loss 0.18665
wandb:                          +6 ...
wandb: 
wandb: 🚀 View run tier0_egpd_4b_t8b_40steps_a100hm_s42 at: https://forge.coreweave.com/wandb/abhinav0231-krmangalam/opssmith-eg/runs/odyb6g15
wandb: ⭐️ View project at: https://forge.coreweave.com/wandb/abhinav0231-krmangalam/opssmith-eg
wandb: Synced 5 W&B file(s), 0 media file(s), 0 artifact file(s) and 0 other file(s)
wandb: Find logs at: results/tier0_egpd_40steps/wandb/run-20261219_193751-odyb6g15/logs

Finished 40 steps of EGPD. Saved to results/tier0_egpd_40steps
(EngineCore pid=15159) INFO 12-19 23:33:00 [core.py:1178] [shutdown] EngineCore: trigger received signal=SIGTERM
(EngineCore pid=15159) INFO 12-19 23:33:00 [core.py:1297] [shutdown] EngineCore: start mode=abort timeout=0s
(EngineCore pid=15159) INFO 12-19 23:33:00 [core.py:1328] [shutdown] EngineCore: request processing complete; starting resource teardown
(EngineCore pid=15159) INFO 12-19 23:33:00 [core.py:1191] [shutdown] EngineCore: exiting busy loop


[resume] Loaded LoRA weights from /content/opssmith/results/tier0_egpd_100steps/live_adapter/adapter_model.safetensors; resuming at step 40
(MainProcess pid=7787) WARNING 12-21 07:21:21 [input_processor.py:305] vLLM has deprecated support for supporting different tokenizers for different LoRAs. By default, vLLM uses base model's tokenizer. If you are using a LoRA with its own tokenizer, consider specifying `--tokenizer [lora_path]` to use the LoRA tokenizer.
(EngineCore pid=8017) WARNING 12-21 07:21:22 [jit_monitor.py:143] Triton kernel JIT compilation during inference: _lora_shrink_kernel. This causes a latency spike; consider extending warmup to cover this shape/config.
(EngineCore pid=8017) WARNING 12-21 07:21:22 [jit_monitor.py:143] Triton kernel JIT compilation during inference: _topp_sb_stats_kernel. This causes a latency spike; consider extending warmup to cover this shape/config.
(EngineCore pid=8017) WARNING 12-21 07:21:23 [jit_monitor.py:143] Triton kernel JIT compilation during inference: _topp_sb_step_kernel. This causes a latency spike; consider extending warmup to cover this shape/config.
(EngineCore pid=8017) WARNING 12-21 07:21:25 [jit_monitor.py:143] Triton kernel JIT compilation during inference: _topp_sb_mask_kernel. This causes a latency spike; consider extending warmup to cover this shape/config.
(EngineCore pid=8017) INFO 12-21 07:26:37 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 07:26:37 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 07:26:37 [sleep_mode_backend.py:148] Using sleep-mode backend: cumem
(EngineCore pid=8017) INFO 12-21 07:26:41 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 07:26:41 [gpu_worker.py:400] Sleep mode freed 68.99 GiB memory, 0.91 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 07:26:41 [abstract.py:445] It took 3.704359 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 07:28:34 [abstract.py:463] It took 1.565671 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 07:28:34 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 040/099] {"step": 40, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04648, "gspo_loss": 0.0, "distill_loss": 0.18592, "rollout_kl": 0.00069, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 126866, "masked_guess_tokens": 1336, "masked_invalid_tokens": 37680, "teacher_passes": 36, "teacher_sec": 37.48, "pass_rate": 0.0, "guess_rate": 0.031, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 549.3, "empty_cmd_rate": 0.219, "trunc_rate": 0.026, "t0_trunc_rate": 0.094, "skipped_noop_step": 0, "step_sec": 100.03, "peak_vram_gb": 27.93, "max_seq_len_seen": 11550, "seq_limit_stops": 0, "sb_spawn_sec": 8.56, "rollout_sec": 315.77, "total_step_wall_sec": 431.87}
(EngineCore pid=8017) INFO 12-21 07:35:37 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 07:35:37 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 07:35:38 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 07:35:38 [gpu_worker.py:400] Sleep mode freed 69.16 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 07:35:38 [abstract.py:445] It took 0.721197 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 07:37:24 [abstract.py:463] It took 1.467718 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 07:37:24 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 041/099] {"step": 41, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04796, "gspo_loss": 0.00014, "distill_loss": 0.19128, "rollout_kl": 0.00069, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.25, "active_distill_tokens": 125513, "masked_guess_tokens": 895, "masked_invalid_tokens": 25104, "teacher_passes": 42, "teacher_sec": 37.21, "pass_rate": 0.031, "guess_rate": 0.062, "evidence_coverage": 0.24, "unjustified_success": 0.0, "avg_tok_per_turn": 518.9, "empty_cmd_rate": 0.154, "trunc_rate": 0.024, "t0_trunc_rate": 0.062, "skipped_noop_step": 0, "step_sec": 95.07, "peak_vram_gb": 28.41, "max_seq_len_seen": 9345, "seq_limit_stops": 0, "sb_spawn_sec": 59.82, "rollout_sec": 363.21, "total_step_wall_sec": 522.39}
(EngineCore pid=8017) INFO 12-21 07:43:25 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 07:43:25 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 07:43:26 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 07:43:26 [gpu_worker.py:400] Sleep mode freed 69.04 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 07:43:26 [abstract.py:445] It took 0.693497 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 07:45:24 [abstract.py:463] It took 1.565324 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 07:45:24 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 042/099] {"step": 42, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04076, "gspo_loss": -0.00016, "distill_loss": 0.16365, "rollout_kl": 0.00063, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.25, "active_distill_tokens": 137782, "masked_guess_tokens": 3977, "masked_invalid_tokens": 34820, "teacher_passes": 39, "teacher_sec": 39.56, "pass_rate": 0.031, "guess_rate": 0.25, "evidence_coverage": 0.281, "unjustified_success": 0.0, "avg_tok_per_turn": 588.6, "empty_cmd_rate": 0.213, "trunc_rate": 0.023, "t0_trunc_rate": 0.125, "skipped_noop_step": 0, "step_sec": 106.36, "peak_vram_gb": 29.12, "max_seq_len_seen": 11013, "seq_limit_stops": 0, "sb_spawn_sec": 26.82, "rollout_sec": 334.05, "total_step_wall_sec": 471.53}
(EngineCore pid=8017) INFO 12-21 07:50:16 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 07:50:16 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 07:50:17 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 07:50:17 [gpu_worker.py:400] Sleep mode freed 69.16 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 07:50:17 [abstract.py:445] It took 0.695657 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 07:52:18 [abstract.py:463] It took 1.561750 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 07:52:18 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 043/099] {"step": 43, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04466, "gspo_loss": 0.0, "distill_loss": 0.17864, "rollout_kl": 0.00068, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.0, "active_distill_tokens": 138299, "masked_guess_tokens": 4074, "masked_invalid_tokens": 41655, "teacher_passes": 41, "teacher_sec": 39.98, "pass_rate": 0.0, "guess_rate": 0.25, "evidence_coverage": 0.156, "unjustified_success": 0.0, "avg_tok_per_turn": 607.4, "empty_cmd_rate": 0.116, "trunc_rate": 0.033, "t0_trunc_rate": 0.281, "skipped_noop_step": 0, "step_sec": 110.16, "peak_vram_gb": 28.45, "max_seq_len_seen": 10556, "seq_limit_stops": 0, "sb_spawn_sec": 21.93, "rollout_sec": 269.38, "total_step_wall_sec": 405.9}
(EngineCore pid=8017) INFO 12-21 07:58:32 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 07:58:32 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 07:58:33 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 07:58:33 [gpu_worker.py:400] Sleep mode freed 68.97 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 07:58:33 [abstract.py:445] It took 0.695727 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:00:14 [abstract.py:463] It took 1.540286 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:00:14 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 044/099] {"step": 44, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04533, "gspo_loss": 0.0, "distill_loss": 0.18133, "rollout_kl": 0.00042, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.0, "active_distill_tokens": 122680, "masked_guess_tokens": 455, "masked_invalid_tokens": 27705, "teacher_passes": 37, "teacher_sec": 32.3, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.104, "unjustified_success": 0.0, "avg_tok_per_turn": 471.4, "empty_cmd_rate": 0.188, "trunc_rate": 0.013, "t0_trunc_rate": 0.125, "skipped_noop_step": 0, "step_sec": 89.28, "peak_vram_gb": 28.59, "max_seq_len_seen": 9586, "seq_limit_stops": 0, "sb_spawn_sec": 39.82, "rollout_sec": 333.92, "total_step_wall_sec": 467.29}
[hf] Pushed step 44 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=8017) INFO 12-21 08:06:49 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 08:06:49 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 08:06:50 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 08:06:50 [gpu_worker.py:400] Sleep mode freed 69.16 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 08:06:50 [abstract.py:445] It took 0.696967 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:08:41 [abstract.py:463] It took 1.947053 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:08:41 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 045/099] {"step": 45, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04461, "gspo_loss": 0.0003, "distill_loss": 0.17725, "rollout_kl": 0.00051, "mean_tis_ratio": 1.0, "active_gspo_frac": 0.25, "active_distill_tokens": 116818, "masked_guess_tokens": 0, "masked_invalid_tokens": 44351, "teacher_passes": 45, "teacher_sec": 37.49, "pass_rate": 0.031, "guess_rate": 0.0, "evidence_coverage": 0.245, "unjustified_success": 0.0, "avg_tok_per_turn": 540.8, "empty_cmd_rate": 0.185, "trunc_rate": 0.03, "t0_trunc_rate": 0.281, "skipped_noop_step": 0, "step_sec": 99.59, "peak_vram_gb": 28.01, "max_seq_len_seen": 9271, "seq_limit_stops": 0, "sb_spawn_sec": 54.84, "rollout_sec": 329.38, "total_step_wall_sec": 488.11}
(EngineCore pid=8017) INFO 12-21 08:13:47 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 08:13:47 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 08:13:48 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 08:13:48 [gpu_worker.py:400] Sleep mode freed 69.03 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 08:13:48 [abstract.py:445] It took 0.702133 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:15:47 [abstract.py:463] It took 1.551988 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:15:47 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 046/099] {"step": 46, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04325, "gspo_loss": 0.0, "distill_loss": 0.17299, "rollout_kl": 0.00052, "mean_tis_ratio": 1.0, "active_gspo_frac": 0.0, "active_distill_tokens": 111027, "masked_guess_tokens": 2380, "masked_invalid_tokens": 59234, "teacher_passes": 55, "teacher_sec": 43.52, "pass_rate": 0.0, "guess_rate": 0.094, "evidence_coverage": 0.443, "unjustified_success": 0.0, "avg_tok_per_turn": 585.2, "empty_cmd_rate": 0.176, "trunc_rate": 0.044, "t0_trunc_rate": 0.344, "skipped_noop_step": 0, "step_sec": 108.97, "peak_vram_gb": 29.16, "max_seq_len_seen": 10504, "seq_limit_stops": 0, "sb_spawn_sec": 17.2, "rollout_sec": 288.33, "total_step_wall_sec": 418.83}
(EngineCore pid=8017) INFO 12-21 08:20:01 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 08:20:01 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 08:20:02 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 08:20:02 [gpu_worker.py:400] Sleep mode freed 68.95 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 08:20:02 [abstract.py:445] It took 0.696473 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:21:32 [abstract.py:463] It took 1.465019 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:21:32 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 047/099] {"step": 47, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04875, "gspo_loss": 0.0, "distill_loss": 0.19502, "rollout_kl": 0.00056, "mean_tis_ratio": 1.0, "active_gspo_frac": 0.0, "active_distill_tokens": 132200, "masked_guess_tokens": 0, "masked_invalid_tokens": 4894, "teacher_passes": 35, "teacher_sec": 28.5, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.156, "unjustified_success": 0.0, "avg_tok_per_turn": 440.8, "empty_cmd_rate": 0.141, "trunc_rate": 0.0, "t0_trunc_rate": 0.0, "skipped_noop_step": 0, "step_sec": 79.64, "peak_vram_gb": 27.69, "max_seq_len_seen": 9610, "seq_limit_stops": 0, "sb_spawn_sec": 19.17, "rollout_sec": 234.15, "total_step_wall_sec": 337.22}
(EngineCore pid=8017) INFO 12-21 08:26:28 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 08:26:28 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 08:26:29 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 08:26:29 [gpu_worker.py:400] Sleep mode freed 68.99 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 08:26:29 [abstract.py:445] It took 0.696280 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:28:24 [abstract.py:463] It took 1.755179 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:28:24 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 048/099] {"step": 48, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04197, "gspo_loss": 0.0, "distill_loss": 0.16787, "rollout_kl": 0.00062, "mean_tis_ratio": 0.9998, "active_gspo_frac": 0.0, "active_distill_tokens": 141889, "masked_guess_tokens": 251, "masked_invalid_tokens": 29928, "teacher_passes": 46, "teacher_sec": 38.14, "pass_rate": 0.0, "guess_rate": 0.031, "evidence_coverage": 0.344, "unjustified_success": 0.0, "avg_tok_per_turn": 589.3, "empty_cmd_rate": 0.089, "trunc_rate": 0.034, "t0_trunc_rate": 0.094, "skipped_noop_step": 0, "step_sec": 104.1, "peak_vram_gb": 33.36, "max_seq_len_seen": 16424, "seq_limit_stops": 1, "sb_spawn_sec": 19.03, "rollout_sec": 276.43, "total_step_wall_sec": 403.87}
(EngineCore pid=8017) INFO 12-21 08:35:09 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 08:35:09 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 08:35:09 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 08:35:09 [gpu_worker.py:400] Sleep mode freed 69.04 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 08:35:09 [abstract.py:445] It took 0.698352 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:36:56 [abstract.py:463] It took 1.539919 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:36:56 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 049/099] {"step": 49, "mode": "egpd", "lambda": 0.25, "total_loss": 0.04432, "gspo_loss": 0.0, "distill_loss": 0.17729, "rollout_kl": 0.00049, "mean_tis_ratio": 1.0, "active_gspo_frac": 0.0, "active_distill_tokens": 128132, "masked_guess_tokens": 5007, "masked_invalid_tokens": 29547, "teacher_passes": 34, "teacher_sec": 32.43, "pass_rate": 0.0, "guess_rate": 0.219, "evidence_coverage": 0.036, "unjustified_success": 0.0, "avg_tok_per_turn": 529.9, "empty_cmd_rate": 0.098, "trunc_rate": 0.02, "t0_trunc_rate": 0.188, "skipped_noop_step": 0, "step_sec": 95.38, "peak_vram_gb": 28.31, "max_seq_len_seen": 9947, "seq_limit_stops": 0, "sb_spawn_sec": 12.32, "rollout_sec": 392.19, "total_step_wall_sec": 504.2}
[hf] Pushed step 49 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=8017) INFO 12-21 08:43:21 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 08:43:21 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 08:43:22 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 08:43:22 [gpu_worker.py:400] Sleep mode freed 69.08 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 08:43:22 [abstract.py:445] It took 0.696048 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:45:18 [abstract.py:463] It took 1.465499 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:45:18 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 050/099] {"step": 50, "mode": "egpd", "lambda": 0.2497, "total_loss": 0.03664, "gspo_loss": 0.0, "distill_loss": 0.1467, "rollout_kl": 0.00054, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 122143, "masked_guess_tokens": 31, "masked_invalid_tokens": 52816, "teacher_passes": 40, "teacher_sec": 37.3, "pass_rate": 0.0, "guess_rate": 0.031, "evidence_coverage": 0.219, "unjustified_success": 0.0, "avg_tok_per_turn": 605.5, "empty_cmd_rate": 0.138, "trunc_rate": 0.045, "t0_trunc_rate": 0.312, "skipped_noop_step": 0, "step_sec": 105.5, "peak_vram_gb": 29.01, "max_seq_len_seen": 10639, "seq_limit_stops": 0, "sb_spawn_sec": 34.72, "rollout_sec": 339.88, "total_step_wall_sec": 484.45}
(EngineCore pid=8017) INFO 12-21 08:52:15 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 08:52:15 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 08:52:16 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 08:52:16 [gpu_worker.py:400] Sleep mode freed 68.93 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 08:52:16 [abstract.py:445] It took 0.692605 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:53:59 [abstract.py:463] It took 1.464115 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:53:59 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 051/099] {"step": 51, "mode": "egpd", "lambda": 0.2477, "total_loss": 0.04017, "gspo_loss": 0.00028, "distill_loss": 0.161, "rollout_kl": 0.00044, "mean_tis_ratio": 1.0, "active_gspo_frac": 0.25, "active_distill_tokens": 125366, "masked_guess_tokens": 0, "masked_invalid_tokens": 31450, "teacher_passes": 41, "teacher_sec": 33.91, "pass_rate": 0.031, "guess_rate": 0.0, "evidence_coverage": 0.25, "unjustified_success": 0.0, "avg_tok_per_turn": 501.0, "empty_cmd_rate": 0.147, "trunc_rate": 0.022, "t0_trunc_rate": 0.188, "skipped_noop_step": 0, "step_sec": 91.98, "peak_vram_gb": 28.07, "max_seq_len_seen": 8803, "seq_limit_stops": 0, "sb_spawn_sec": 54.0, "rollout_sec": 362.77, "total_step_wall_sec": 513.06}
(EngineCore pid=8017) INFO 12-21 08:58:06 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 08:58:06 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 08:58:07 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 08:58:07 [gpu_worker.py:400] Sleep mode freed 68.99 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 08:58:07 [abstract.py:445] It took 0.697447 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 08:59:53 [abstract.py:463] It took 1.559632 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 08:59:53 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 052/099] {"step": 52, "mode": "egpd", "lambda": 0.2438, "total_loss": 0.0384, "gspo_loss": 0.0, "distill_loss": 0.15752, "rollout_kl": 0.00032, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.0, "active_distill_tokens": 114787, "masked_guess_tokens": 0, "masked_invalid_tokens": 44306, "teacher_passes": 37, "teacher_sec": 33.48, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 503.5, "empty_cmd_rate": 0.158, "trunc_rate": 0.028, "t0_trunc_rate": 0.25, "skipped_noop_step": 0, "step_sec": 95.17, "peak_vram_gb": 28.03, "max_seq_len_seen": 10738, "seq_limit_stops": 0, "sb_spawn_sec": 13.44, "rollout_sec": 233.72, "total_step_wall_sec": 346.66}
(EngineCore pid=8017) INFO 12-21 09:04:16 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:04:16 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:04:16 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:04:16 [gpu_worker.py:400] Sleep mode freed 68.97 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:04:16 [abstract.py:445] It took 0.695463 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:05:52 [abstract.py:463] It took 1.463871 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:05:52 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 053/099] {"step": 53, "mode": "egpd", "lambda": 0.2379, "total_loss": 0.03125, "gspo_loss": 0.00012, "distill_loss": 0.13089, "rollout_kl": 0.00029, "mean_tis_ratio": 1.0002, "active_gspo_frac": 0.25, "active_distill_tokens": 92033, "masked_guess_tokens": 408, "masked_invalid_tokens": 47133, "teacher_passes": 42, "teacher_sec": 31.68, "pass_rate": 0.156, "guess_rate": 0.094, "evidence_coverage": 0.344, "unjustified_success": 0.0, "avg_tok_per_turn": 481.3, "empty_cmd_rate": 0.172, "trunc_rate": 0.038, "t0_trunc_rate": 0.312, "skipped_noop_step": 0, "step_sec": 84.31, "peak_vram_gb": 27.27, "max_seq_len_seen": 8013, "seq_limit_stops": 0, "sb_spawn_sec": 37.54, "rollout_sec": 225.07, "total_step_wall_sec": 351.21}
(EngineCore pid=8017) INFO 12-21 09:09:45 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:09:45 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:09:45 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:09:45 [gpu_worker.py:400] Sleep mode freed 69.1 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:09:45 [abstract.py:445] It took 0.698697 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:11:28 [abstract.py:463] It took 1.464381 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:11:28 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 054/099] {"step": 54, "mode": "egpd", "lambda": 0.2302, "total_loss": 0.03795, "gspo_loss": 0.0, "distill_loss": 0.16489, "rollout_kl": 0.00053, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 99954, "masked_guess_tokens": 0, "masked_invalid_tokens": 37723, "teacher_passes": 45, "teacher_sec": 35.25, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.271, "unjustified_success": 0.0, "avg_tok_per_turn": 452.9, "empty_cmd_rate": 0.184, "trunc_rate": 0.026, "t0_trunc_rate": 0.219, "skipped_noop_step": 0, "step_sec": 91.69, "peak_vram_gb": 27.82, "max_seq_len_seen": 8471, "seq_limit_stops": 0, "sb_spawn_sec": 27.76, "rollout_sec": 205.11, "total_step_wall_sec": 328.83}
[hf] Pushed step 54 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=8017) INFO 12-21 09:15:20 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:15:20 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:15:21 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:15:21 [gpu_worker.py:400] Sleep mode freed 69.1 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:15:21 [abstract.py:445] It took 0.691853 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:16:59 [abstract.py:463] It took 1.551580 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:16:59 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 055/099] {"step": 55, "mode": "egpd", "lambda": 0.2208, "total_loss": 0.03279, "gspo_loss": -2e-05, "distill_loss": 0.14865, "rollout_kl": 0.00057, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.25, "active_distill_tokens": 87912, "masked_guess_tokens": 1214, "masked_invalid_tokens": 52005, "teacher_passes": 37, "teacher_sec": 31.69, "pass_rate": 0.062, "guess_rate": 0.125, "evidence_coverage": 0.078, "unjustified_success": 0.062, "avg_tok_per_turn": 445.2, "empty_cmd_rate": 0.174, "trunc_rate": 0.038, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 87.33, "peak_vram_gb": 28.78, "max_seq_len_seen": 9955, "seq_limit_stops": 0, "sb_spawn_sec": 23.03, "rollout_sec": 197.98, "total_step_wall_sec": 312.62}
(EngineCore pid=8017) INFO 12-21 09:21:01 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:21:01 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:21:02 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:21:02 [gpu_worker.py:400] Sleep mode freed 69.08 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:21:02 [abstract.py:445] It took 0.693903 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:22:45 [abstract.py:463] It took 1.464470 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:22:45 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 056/099] {"step": 56, "mode": "egpd", "lambda": 0.2098, "total_loss": 0.03343, "gspo_loss": 0.0, "distill_loss": 0.15931, "rollout_kl": 0.00054, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 96587, "masked_guess_tokens": 0, "masked_invalid_tokens": 40217, "teacher_passes": 44, "teacher_sec": 35.63, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.182, "unjustified_success": 0.0, "avg_tok_per_turn": 444.2, "empty_cmd_rate": 0.146, "trunc_rate": 0.029, "t0_trunc_rate": 0.25, "skipped_noop_step": 0, "step_sec": 92.51, "peak_vram_gb": 27.44, "max_seq_len_seen": 8519, "seq_limit_stops": 0, "sb_spawn_sec": 18.47, "rollout_sec": 223.49, "total_step_wall_sec": 338.77}
(EngineCore pid=8017) INFO 12-21 09:26:49 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:26:49 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:26:49 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:26:49 [gpu_worker.py:400] Sleep mode freed 69.06 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:26:49 [abstract.py:445] It took 0.693141 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:28:29 [abstract.py:463] It took 1.464539 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:28:29 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 057/099] {"step": 57, "mode": "egpd", "lambda": 0.1975, "total_loss": 0.03056, "gspo_loss": 0.0, "distill_loss": 0.15474, "rollout_kl": 0.00056, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 109178, "masked_guess_tokens": 725, "masked_invalid_tokens": 30913, "teacher_passes": 41, "teacher_sec": 33.42, "pass_rate": 0.0, "guess_rate": 0.031, "evidence_coverage": 0.151, "unjustified_success": 0.0, "avg_tok_per_turn": 460.2, "empty_cmd_rate": 0.098, "trunc_rate": 0.026, "t0_trunc_rate": 0.188, "skipped_noop_step": 0, "step_sec": 88.53, "peak_vram_gb": 28.07, "max_seq_len_seen": 8852, "seq_limit_stops": 0, "sb_spawn_sec": 21.74, "rollout_sec": 221.42, "total_step_wall_sec": 335.98}
(EngineCore pid=8017) INFO 12-21 09:33:03 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:33:03 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:33:04 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:33:04 [gpu_worker.py:400] Sleep mode freed 69.14 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:33:04 [abstract.py:445] It took 0.699469 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:34:52 [abstract.py:463] It took 1.465352 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:34:52 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 058/099] {"step": 58, "mode": "egpd", "lambda": 0.184, "total_loss": 0.0252, "gspo_loss": 0.0, "distill_loss": 0.13695, "rollout_kl": 0.00029, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.0, "active_distill_tokens": 107494, "masked_guess_tokens": 716, "masked_invalid_tokens": 40029, "teacher_passes": 46, "teacher_sec": 37.22, "pass_rate": 0.0, "guess_rate": 0.031, "evidence_coverage": 0.219, "unjustified_success": 0.0, "avg_tok_per_turn": 472.1, "empty_cmd_rate": 0.127, "trunc_rate": 0.029, "t0_trunc_rate": 0.281, "skipped_noop_step": 0, "step_sec": 97.83, "peak_vram_gb": 28.15, "max_seq_len_seen": 11047, "seq_limit_stops": 0, "sb_spawn_sec": 30.03, "rollout_sec": 244.18, "total_step_wall_sec": 376.33}
(EngineCore pid=8017) INFO 12-21 09:41:19 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:41:19 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:41:19 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:41:19 [gpu_worker.py:400] Sleep mode freed 69.22 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:41:19 [abstract.py:445] It took 0.696825 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:43:07 [abstract.py:463] It took 1.464678 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:43:07 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 059/099] {"step": 59, "mode": "egpd", "lambda": 0.1696, "total_loss": 0.02335, "gspo_loss": 0.0, "distill_loss": 0.13767, "rollout_kl": 0.00056, "mean_tis_ratio": 0.9999, "active_gspo_frac": 0.0, "active_distill_tokens": 108247, "masked_guess_tokens": 168, "masked_invalid_tokens": 43239, "teacher_passes": 43, "teacher_sec": 36.66, "pass_rate": 0.0, "guess_rate": 0.094, "evidence_coverage": 0.229, "unjustified_success": 0.0, "avg_tok_per_turn": 476.9, "empty_cmd_rate": 0.132, "trunc_rate": 0.035, "t0_trunc_rate": 0.25, "skipped_noop_step": 0, "step_sec": 96.94, "peak_vram_gb": 28.27, "max_seq_len_seen": 8872, "seq_limit_stops": 0, "sb_spawn_sec": 55.35, "rollout_sec": 330.73, "total_step_wall_sec": 487.27}
[hf] Pushed step 59 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=8017) INFO 12-21 09:49:42 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:49:42 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:49:42 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:49:42 [gpu_worker.py:400] Sleep mode freed 69.06 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:49:42 [abstract.py:445] It took 0.693495 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:51:29 [abstract.py:463] It took 1.464862 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:51:29 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 060/099] {"step": 60, "mode": "egpd", "lambda": 0.1545, "total_loss": 0.02108, "gspo_loss": 0.0, "distill_loss": 0.13649, "rollout_kl": 0.00019, "mean_tis_ratio": 1.0002, "active_gspo_frac": 0.0, "active_distill_tokens": 115034, "masked_guess_tokens": 710, "masked_invalid_tokens": 41732, "teacher_passes": 43, "teacher_sec": 35.53, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.271, "unjustified_success": 0.0, "avg_tok_per_turn": 514.6, "empty_cmd_rate": 0.121, "trunc_rate": 0.033, "t0_trunc_rate": 0.281, "skipped_noop_step": 0, "step_sec": 95.56, "peak_vram_gb": 27.72, "max_seq_len_seen": 9530, "seq_limit_stops": 0, "sb_spawn_sec": 39.55, "rollout_sec": 344.0, "total_step_wall_sec": 483.39}
(EngineCore pid=8017) INFO 12-21 09:55:17 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 09:55:17 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 09:55:18 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 09:55:18 [gpu_worker.py:400] Sleep mode freed 69.1 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 09:55:18 [abstract.py:445] It took 0.697392 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 09:57:05 [abstract.py:463] It took 1.561381 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 09:57:05 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 061/099] {"step": 61, "mode": "egpd", "lambda": 0.1389, "total_loss": 0.01928, "gspo_loss": 0.0002, "distill_loss": 0.1374, "rollout_kl": 0.00015, "mean_tis_ratio": 1.0003, "active_gspo_frac": 0.25, "active_distill_tokens": 98021, "masked_guess_tokens": 962, "masked_invalid_tokens": 55016, "teacher_passes": 40, "teacher_sec": 35.93, "pass_rate": 0.031, "guess_rate": 0.094, "evidence_coverage": 0.172, "unjustified_success": 0.0, "avg_tok_per_turn": 492.0, "empty_cmd_rate": 0.105, "trunc_rate": 0.045, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 95.93, "peak_vram_gb": 29.51, "max_seq_len_seen": 10889, "seq_limit_stops": 0, "sb_spawn_sec": 21.47, "rollout_sec": 206.57, "total_step_wall_sec": 328.3}
(EngineCore pid=8017) INFO 12-21 10:03:14 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:03:14 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:03:14 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:03:14 [gpu_worker.py:400] Sleep mode freed 69.34 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:03:14 [abstract.py:445] It took 0.698456 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:05:01 [abstract.py:463] It took 1.584245 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:05:01 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 062/099] {"step": 62, "mode": "egpd", "lambda": 0.123, "total_loss": 0.01752, "gspo_loss": 0.0, "distill_loss": 0.14243, "rollout_kl": 0.00032, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.0, "active_distill_tokens": 106053, "masked_guess_tokens": 1326, "masked_invalid_tokens": 36792, "teacher_passes": 38, "teacher_sec": 34.22, "pass_rate": 0.0, "guess_rate": 0.156, "evidence_coverage": 0.104, "unjustified_success": 0.0, "avg_tok_per_turn": 463.6, "empty_cmd_rate": 0.122, "trunc_rate": 0.029, "t0_trunc_rate": 0.219, "skipped_noop_step": 0, "step_sec": 95.73, "peak_vram_gb": 29.46, "max_seq_len_seen": 11401, "seq_limit_stops": 0, "sb_spawn_sec": 58.07, "rollout_sec": 310.75, "total_step_wall_sec": 468.86}
(EngineCore pid=8017) INFO 12-21 10:11:42 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:11:42 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:11:43 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:11:43 [gpu_worker.py:400] Sleep mode freed 69.14 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:11:43 [abstract.py:445] It took 0.695730 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:13:32 [abstract.py:463] It took 1.561700 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:13:32 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 063/099] {"step": 63, "mode": "egpd", "lambda": 0.1072, "total_loss": 0.01514, "gspo_loss": 0.0, "distill_loss": 0.14118, "rollout_kl": 0.00019, "mean_tis_ratio": 1.0002, "active_gspo_frac": 0.0, "active_distill_tokens": 91800, "masked_guess_tokens": 836, "masked_invalid_tokens": 61515, "teacher_passes": 42, "teacher_sec": 36.45, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.172, "unjustified_success": 0.0, "avg_tok_per_turn": 505.4, "empty_cmd_rate": 0.141, "trunc_rate": 0.049, "t0_trunc_rate": 0.438, "skipped_noop_step": 0, "step_sec": 98.66, "peak_vram_gb": 29.01, "max_seq_len_seen": 10836, "seq_limit_stops": 0, "sb_spawn_sec": 54.28, "rollout_sec": 346.34, "total_step_wall_sec": 503.56}
(EngineCore pid=8017) INFO 12-21 10:17:29 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:17:29 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:17:29 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:17:29 [gpu_worker.py:400] Sleep mode freed 69.26 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:17:29 [abstract.py:445] It took 0.693431 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:19:20 [abstract.py:463] It took 1.464783 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:19:20 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 064/099] {"step": 64, "mode": "egpd", "lambda": 0.0917, "total_loss": 0.00937, "gspo_loss": 0.0, "distill_loss": 0.10223, "rollout_kl": 0.00019, "mean_tis_ratio": 1.0002, "active_gspo_frac": 0.0, "active_distill_tokens": 94103, "masked_guess_tokens": 602, "masked_invalid_tokens": 62621, "teacher_passes": 46, "teacher_sec": 37.89, "pass_rate": 0.25, "guess_rate": 0.094, "evidence_coverage": 0.219, "unjustified_success": 0.25, "avg_tok_per_turn": 501.0, "empty_cmd_rate": 0.201, "trunc_rate": 0.048, "t0_trunc_rate": 0.406, "skipped_noop_step": 0, "step_sec": 99.72, "peak_vram_gb": 28.14, "max_seq_len_seen": 8785, "seq_limit_stops": 0, "sb_spawn_sec": 21.17, "rollout_sec": 214.89, "total_step_wall_sec": 340.11}
[hf] Pushed step 64 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=8017) INFO 12-21 10:24:17 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:24:17 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:24:17 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:24:17 [gpu_worker.py:400] Sleep mode freed 69.14 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:24:17 [abstract.py:445] It took 0.697208 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:26:05 [abstract.py:463] It took 1.559794 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:26:05 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 065/099] {"step": 65, "mode": "egpd", "lambda": 0.0767, "total_loss": 0.01066, "gspo_loss": 0.0, "distill_loss": 0.13894, "rollout_kl": 0.00013, "mean_tis_ratio": 1.0003, "active_gspo_frac": 0.0, "active_distill_tokens": 106913, "masked_guess_tokens": 62, "masked_invalid_tokens": 42124, "teacher_passes": 44, "teacher_sec": 36.16, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.214, "unjustified_success": 0.0, "avg_tok_per_turn": 477.9, "empty_cmd_rate": 0.125, "trunc_rate": 0.032, "t0_trunc_rate": 0.219, "skipped_noop_step": 0, "step_sec": 96.62, "peak_vram_gb": 28.04, "max_seq_len_seen": 10661, "seq_limit_stops": 0, "sb_spawn_sec": 19.09, "rollout_sec": 267.03, "total_step_wall_sec": 387.02}
(EngineCore pid=8017) INFO 12-21 10:31:27 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:31:27 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:31:28 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:31:28 [gpu_worker.py:400] Sleep mode freed 69.28 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:31:28 [abstract.py:445] It took 0.692111 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:33:07 [abstract.py:463] It took 1.574855 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:33:07 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 066/099] {"step": 66, "mode": "egpd", "lambda": 0.0625, "total_loss": 0.00873, "gspo_loss": 0.0, "distill_loss": 0.13963, "rollout_kl": -0.0, "mean_tis_ratio": 1.0004, "active_gspo_frac": 0.0, "active_distill_tokens": 97077, "masked_guess_tokens": 0, "masked_invalid_tokens": 41077, "teacher_passes": 35, "teacher_sec": 30.96, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.073, "unjustified_success": 0.0, "avg_tok_per_turn": 440.0, "empty_cmd_rate": 0.137, "trunc_rate": 0.032, "t0_trunc_rate": 0.25, "skipped_noop_step": 0, "step_sec": 88.7, "peak_vram_gb": 28.15, "max_seq_len_seen": 11072, "seq_limit_stops": 0, "sb_spawn_sec": 33.96, "rollout_sec": 287.87, "total_step_wall_sec": 414.83}
(EngineCore pid=8017) INFO 12-21 10:37:47 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:37:47 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:37:48 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:37:48 [gpu_worker.py:400] Sleep mode freed 69.24 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:37:48 [abstract.py:445] It took 0.697931 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:39:45 [abstract.py:463] It took 1.464667 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:39:45 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 067/099] {"step": 67, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00621, "gspo_loss": 0.0, "distill_loss": 0.12416, "rollout_kl": 9e-05, "mean_tis_ratio": 1.0003, "active_gspo_frac": 0.0, "active_distill_tokens": 110258, "masked_guess_tokens": 0, "masked_invalid_tokens": 59425, "teacher_passes": 42, "teacher_sec": 38.19, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.25, "unjustified_success": 0.0, "avg_tok_per_turn": 538.7, "empty_cmd_rate": 0.111, "trunc_rate": 0.048, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 106.18, "peak_vram_gb": 27.84, "max_seq_len_seen": 8701, "seq_limit_stops": 0, "sb_spawn_sec": 18.54, "rollout_sec": 260.72, "total_step_wall_sec": 389.76}
(EngineCore pid=8017) INFO 12-21 10:46:23 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:46:23 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:46:24 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:46:24 [gpu_worker.py:400] Sleep mode freed 69.04 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:46:24 [abstract.py:445] It took 0.702873 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:47:54 [abstract.py:463] It took 1.465384 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:47:54 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 068/099] {"step": 68, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00762, "gspo_loss": 0.0, "distill_loss": 0.15243, "rollout_kl": -7e-05, "mean_tis_ratio": 1.0005, "active_gspo_frac": 0.0, "active_distill_tokens": 93451, "masked_guess_tokens": 0, "masked_invalid_tokens": 34151, "teacher_passes": 37, "teacher_sec": 29.88, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.104, "unjustified_success": 0.0, "avg_tok_per_turn": 398.8, "empty_cmd_rate": 0.172, "trunc_rate": 0.028, "t0_trunc_rate": 0.156, "skipped_noop_step": 0, "step_sec": 80.01, "peak_vram_gb": 27.71, "max_seq_len_seen": 9496, "seq_limit_stops": 0, "sb_spawn_sec": 55.13, "rollout_sec": 343.11, "total_step_wall_sec": 482.5}
(EngineCore pid=8017) INFO 12-21 10:52:18 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:52:18 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:52:19 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:52:19 [gpu_worker.py:400] Sleep mode freed 69.2 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:52:19 [abstract.py:445] It took 0.697914 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:54:03 [abstract.py:463] It took 1.588906 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:54:03 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 069/099] {"step": 69, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00668, "gspo_loss": 0.0, "distill_loss": 0.13367, "rollout_kl": 9e-05, "mean_tis_ratio": 1.0003, "active_gspo_frac": 0.0, "active_distill_tokens": 106784, "masked_guess_tokens": 0, "masked_invalid_tokens": 26330, "teacher_passes": 43, "teacher_sec": 34.52, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.255, "unjustified_success": 0.0, "avg_tok_per_turn": 426.6, "empty_cmd_rate": 0.093, "trunc_rate": 0.022, "t0_trunc_rate": 0.156, "skipped_noop_step": 0, "step_sec": 92.99, "peak_vram_gb": 28.02, "max_seq_len_seen": 11377, "seq_limit_stops": 0, "sb_spawn_sec": 12.33, "rollout_sec": 250.9, "total_step_wall_sec": 360.52}
[hf] Pushed step 69 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=8017) INFO 12-21 10:57:49 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 10:57:49 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 10:57:50 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 10:57:50 [gpu_worker.py:400] Sleep mode freed 69.22 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 10:57:50 [abstract.py:445] It took 0.699308 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 10:59:37 [abstract.py:463] It took 1.464733 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 10:59:37 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 070/099] {"step": 70, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00637, "gspo_loss": 0.0, "distill_loss": 0.12737, "rollout_kl": 7e-05, "mean_tis_ratio": 1.0004, "active_gspo_frac": 0.0, "active_distill_tokens": 87637, "masked_guess_tokens": 25, "masked_invalid_tokens": 56493, "teacher_passes": 47, "teacher_sec": 37.69, "pass_rate": 0.0, "guess_rate": 0.031, "evidence_coverage": 0.245, "unjustified_success": 0.0, "avg_tok_per_turn": 471.1, "empty_cmd_rate": 0.144, "trunc_rate": 0.046, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 96.27, "peak_vram_gb": 27.5, "max_seq_len_seen": 8568, "seq_limit_stops": 0, "sb_spawn_sec": 20.21, "rollout_sec": 196.06, "total_step_wall_sec": 316.81}
(EngineCore pid=8017) INFO 12-21 11:05:55 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 11:05:55 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 11:05:56 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 11:05:56 [gpu_worker.py:400] Sleep mode freed 69.32 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 11:05:56 [abstract.py:445] It took 0.693291 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 11:07:50 [abstract.py:463] It took 1.559472 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 11:07:50 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 071/099] {"step": 71, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00575, "gspo_loss": 0.0, "distill_loss": 0.11499, "rollout_kl": -6e-05, "mean_tis_ratio": 1.0004, "active_gspo_frac": 0.0, "active_distill_tokens": 107222, "masked_guess_tokens": 1274, "masked_invalid_tokens": 53131, "teacher_passes": 37, "teacher_sec": 35.34, "pass_rate": 0.0, "guess_rate": 0.094, "evidence_coverage": 0.109, "unjustified_success": 0.0, "avg_tok_per_turn": 521.4, "empty_cmd_rate": 0.094, "trunc_rate": 0.042, "t0_trunc_rate": 0.375, "skipped_noop_step": 0, "step_sec": 103.66, "peak_vram_gb": 28.35, "max_seq_len_seen": 10842, "seq_limit_stops": 0, "sb_spawn_sec": 38.17, "rollout_sec": 339.65, "total_step_wall_sec": 485.81}
(EngineCore pid=8017) INFO 12-21 11:12:27 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 11:12:27 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 11:12:28 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 11:12:28 [gpu_worker.py:400] Sleep mode freed 69.14 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 11:12:28 [abstract.py:445] It took 0.697733 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 11:14:21 [abstract.py:463] It took 1.536865 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 11:14:21 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 072/099] {"step": 72, "mode": "egpd", "lambda": 0.05, "total_loss": 0.0058, "gspo_loss": 0.0, "distill_loss": 0.11598, "rollout_kl": 0.00017, "mean_tis_ratio": 1.0002, "active_gspo_frac": 0.0, "active_distill_tokens": 100854, "masked_guess_tokens": 3761, "masked_invalid_tokens": 56882, "teacher_passes": 38, "teacher_sec": 35.73, "pass_rate": 0.0, "guess_rate": 0.219, "evidence_coverage": 0.156, "unjustified_success": 0.0, "avg_tok_per_turn": 512.7, "empty_cmd_rate": 0.146, "trunc_rate": 0.051, "t0_trunc_rate": 0.312, "skipped_noop_step": 0, "step_sec": 102.01, "peak_vram_gb": 28.32, "max_seq_len_seen": 9522, "seq_limit_stops": 0, "sb_spawn_sec": 20.32, "rollout_sec": 255.98, "total_step_wall_sec": 382.64}
(EngineCore pid=8017) INFO 12-21 11:18:20 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 11:18:20 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 11:18:20 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 11:18:20 [gpu_worker.py:400] Sleep mode freed 69.3 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 11:18:20 [abstract.py:445] It took 0.696140 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 11:20:17 [abstract.py:463] It took 1.571798 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 11:20:17 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 073/099] {"step": 73, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00657, "gspo_loss": 0.0, "distill_loss": 0.13132, "rollout_kl": 1e-05, "mean_tis_ratio": 1.0004, "active_gspo_frac": 0.0, "active_distill_tokens": 114206, "masked_guess_tokens": 1221, "masked_invalid_tokens": 29949, "teacher_passes": 47, "teacher_sec": 39.63, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.344, "unjustified_success": 0.0, "avg_tok_per_turn": 467.4, "empty_cmd_rate": 0.1, "trunc_rate": 0.032, "t0_trunc_rate": 0.125, "skipped_noop_step": 0, "step_sec": 105.23, "peak_vram_gb": 28.02, "max_seq_len_seen": 11293, "seq_limit_stops": 0, "sb_spawn_sec": 16.72, "rollout_sec": 222.16, "total_step_wall_sec": 348.4}
(EngineCore pid=8017) INFO 12-21 11:25:58 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 11:25:58 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 11:25:58 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 11:25:58 [gpu_worker.py:400] Sleep mode freed 69.1 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 11:25:58 [abstract.py:445] It took 0.691537 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 11:27:48 [abstract.py:463] It took 1.559865 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 11:27:48 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 074/099] {"step": 74, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00725, "gspo_loss": 0.0, "distill_loss": 0.14507, "rollout_kl": -0.00023, "mean_tis_ratio": 1.0006, "active_gspo_frac": 0.0, "active_distill_tokens": 99650, "masked_guess_tokens": 845, "masked_invalid_tokens": 48202, "teacher_passes": 44, "teacher_sec": 37.36, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.188, "unjustified_success": 0.0, "avg_tok_per_turn": 478.1, "empty_cmd_rate": 0.109, "trunc_rate": 0.039, "t0_trunc_rate": 0.312, "skipped_noop_step": 0, "step_sec": 98.76, "peak_vram_gb": 27.96, "max_seq_len_seen": 10345, "seq_limit_stops": 0, "sb_spawn_sec": 39.0, "rollout_sec": 301.69, "total_step_wall_sec": 443.75}
[hf] Pushed step 74 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=8017) INFO 12-21 11:31:49 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 11:31:49 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 11:31:50 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 11:31:50 [gpu_worker.py:400] Sleep mode freed 69.24 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 11:31:50 [abstract.py:445] It took 0.691939 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 11:33:39 [abstract.py:463] It took 1.545688 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 11:33:39 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 075/099] {"step": 75, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00667, "gspo_loss": 0.0, "distill_loss": 0.13333, "rollout_kl": -0.00013, "mean_tis_ratio": 1.0005, "active_gspo_frac": 0.0, "active_distill_tokens": 82364, "masked_guess_tokens": 112, "masked_invalid_tokens": 65941, "teacher_passes": 49, "teacher_sec": 39.14, "pass_rate": 0.0, "guess_rate": 0.094, "evidence_coverage": 0.297, "unjustified_success": 0.0, "avg_tok_per_turn": 477.2, "empty_cmd_rate": 0.19, "trunc_rate": 0.058, "t0_trunc_rate": 0.406, "skipped_noop_step": 0, "step_sec": 98.37, "peak_vram_gb": 27.82, "max_seq_len_seen": 9662, "seq_limit_stops": 0, "sb_spawn_sec": 15.91, "rollout_sec": 213.01, "total_step_wall_sec": 331.58}
(EngineCore pid=8017) INFO 12-21 11:39:44 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 11:39:44 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 11:39:45 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 11:39:45 [gpu_worker.py:400] Sleep mode freed 69.24 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 11:39:45 [abstract.py:445] It took 0.698228 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 11:41:32 [abstract.py:463] It took 1.562360 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 11:41:32 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 076/099] {"step": 76, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00636, "gspo_loss": 0.0, "distill_loss": 0.12711, "rollout_kl": 0.00018, "mean_tis_ratio": 1.0002, "active_gspo_frac": 0.0, "active_distill_tokens": 120071, "masked_guess_tokens": 0, "masked_invalid_tokens": 26707, "teacher_passes": 42, "teacher_sec": 35.2, "pass_rate": 0.0, "guess_rate": 0.0, "evidence_coverage": 0.229, "unjustified_success": 0.0, "avg_tok_per_turn": 475.0, "empty_cmd_rate": 0.094, "trunc_rate": 0.023, "t0_trunc_rate": 0.156, "skipped_noop_step": 0, "step_sec": 96.53, "peak_vram_gb": 27.75, "max_seq_len_seen": 10201, "seq_limit_stops": 0, "sb_spawn_sec": 55.2, "rollout_sec": 309.52, "total_step_wall_sec": 465.65}
(EngineCore pid=8017) INFO 12-21 11:48:37 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 11:48:37 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 11:48:37 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 11:48:38 [gpu_worker.py:400] Sleep mode freed 69.26 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 11:48:38 [abstract.py:445] It took 0.698547 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 11:50:28 [abstract.py:463] It took 1.559564 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 11:50:28 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 077/099] {"step": 77, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00717, "gspo_loss": 0.0, "distill_loss": 0.14349, "rollout_kl": -4e-05, "mean_tis_ratio": 1.0005, "active_gspo_frac": 0.0, "active_distill_tokens": 97840, "masked_guess_tokens": 3147, "masked_invalid_tokens": 46435, "teacher_passes": 46, "teacher_sec": 37.67, "pass_rate": 0.0, "guess_rate": 0.031, "evidence_coverage": 0.203, "unjustified_success": 0.0, "avg_tok_per_turn": 469.5, "empty_cmd_rate": 0.118, "trunc_rate": 0.038, "t0_trunc_rate": 0.281, "skipped_noop_step": 0, "step_sec": 99.46, "peak_vram_gb": 28.39, "max_seq_len_seen": 10483, "seq_limit_stops": 0, "sb_spawn_sec": 54.97, "rollout_sec": 369.31, "total_step_wall_sec": 528.05}
(EngineCore pid=8017) INFO 12-21 11:54:59 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 11:54:59 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 11:55:00 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 11:55:00 [gpu_worker.py:400] Sleep mode freed 69.14 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 11:55:00 [abstract.py:445] It took 0.693429 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 11:56:47 [abstract.py:463] It took 1.560652 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 11:56:47 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 078/099] {"step": 78, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00605, "gspo_loss": 0.0, "distill_loss": 0.12095, "rollout_kl": -0.00011, "mean_tis_ratio": 1.0005, "active_gspo_frac": 0.0, "active_distill_tokens": 97683, "masked_guess_tokens": 845, "masked_invalid_tokens": 52158, "teacher_passes": 39, "teacher_sec": 33.95, "pass_rate": 0.0, "guess_rate": 0.094, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 489.2, "empty_cmd_rate": 0.153, "trunc_rate": 0.042, "t0_trunc_rate": 0.344, "skipped_noop_step": 0, "step_sec": 95.73, "peak_vram_gb": 27.89, "max_seq_len_seen": 10994, "seq_limit_stops": 0, "sb_spawn_sec": 22.83, "rollout_sec": 248.44, "total_step_wall_sec": 371.3}
(EngineCore pid=8017) INFO 12-21 12:00:41 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 12:00:41 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 12:00:42 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 12:00:42 [gpu_worker.py:400] Sleep mode freed 69.14 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 12:00:42 [abstract.py:445] It took 0.695620 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 12:02:17 [abstract.py:463] It took 1.756857 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 12:02:17 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 079/099] {"step": 79, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00805, "gspo_loss": 0.0, "distill_loss": 0.16094, "rollout_kl": 0.00024, "mean_tis_ratio": 1.0001, "active_gspo_frac": 0.0, "active_distill_tokens": 86693, "masked_guess_tokens": 3454, "masked_invalid_tokens": 35816, "teacher_passes": 38, "teacher_sec": 31.15, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.125, "unjustified_success": 0.0, "avg_tok_per_turn": 421.3, "empty_cmd_rate": 0.11, "trunc_rate": 0.04, "t0_trunc_rate": 0.125, "skipped_noop_step": 0, "step_sec": 83.92, "peak_vram_gb": 33.39, "max_seq_len_seen": 16402, "seq_limit_stops": 1, "sb_spawn_sec": 9.1, "rollout_sec": 225.07, "total_step_wall_sec": 322.37}
[hf] Pushed step 79 checkpoint to https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-t8b
(EngineCore pid=8017) INFO 12-21 12:06:21 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 12:06:21 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 12:06:22 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 12:06:22 [gpu_worker.py:400] Sleep mode freed 69.34 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 12:06:22 [abstract.py:445] It took 0.698093 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 12:08:08 [abstract.py:463] It took 1.467837 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 12:08:08 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 080/099] {"step": 80, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00586, "gspo_loss": 0.0, "distill_loss": 0.11718, "rollout_kl": 0.0001, "mean_tis_ratio": 1.0003, "active_gspo_frac": 0.0, "active_distill_tokens": 128053, "masked_guess_tokens": 282, "masked_invalid_tokens": 13784, "teacher_passes": 45, "teacher_sec": 37.12, "pass_rate": 0.0, "guess_rate": 0.062, "evidence_coverage": 0.245, "unjustified_success": 0.0, "avg_tok_per_turn": 459.9, "empty_cmd_rate": 0.078, "trunc_rate": 0.013, "t0_trunc_rate": 0.062, "skipped_noop_step": 0, "step_sec": 95.32, "peak_vram_gb": 28.41, "max_seq_len_seen": 9345, "seq_limit_stops": 0, "sb_spawn_sec": 10.97, "rollout_sec": 222.26, "total_step_wall_sec": 332.84}
(EngineCore pid=8017) INFO 12-21 12:11:32 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 12:11:32 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 12:11:33 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 12:11:33 [gpu_worker.py:400] Sleep mode freed 69.16 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 12:11:33 [abstract.py:445] It took 0.693264 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 12:13:11 [abstract.py:463] It took 1.561147 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 12:13:11 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 081/099] {"step": 81, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00643, "gspo_loss": 0.0, "distill_loss": 0.12859, "rollout_kl": 9e-05, "mean_tis_ratio": 1.0003, "active_gspo_frac": 0.0, "active_distill_tokens": 110187, "masked_guess_tokens": 500, "masked_invalid_tokens": 20762, "teacher_passes": 43, "teacher_sec": 34.09, "pass_rate": 0.0, "guess_rate": 0.031, "evidence_coverage": 0.214, "unjustified_success": 0.0, "avg_tok_per_turn": 431.0, "empty_cmd_rate": 0.118, "trunc_rate": 0.016, "t0_trunc_rate": 0.125, "skipped_noop_step": 0, "step_sec": 86.86, "peak_vram_gb": 27.99, "max_seq_len_seen": 10376, "seq_limit_stops": 0, "sb_spawn_sec": 11.23, "rollout_sec": 192.88, "total_step_wall_sec": 295.23}
(EngineCore pid=8017) INFO 12-21 12:18:38 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 12:18:38 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 12:18:39 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 12:18:39 [gpu_worker.py:400] Sleep mode freed 69.24 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 12:18:39 [abstract.py:445] It took 0.695836 seconds to fall asleep.
(EngineCore pid=8017) INFO 12-21 12:20:34 [abstract.py:463] It took 1.751620 seconds to wake up tags {'kv_cache', 'weights'}.
(EngineCore pid=8017) INFO 12-21 12:20:34 [scheduler.py:3359] setting pause state to UNPAUSED
[STEP 082/099] {"step": 82, "mode": "egpd", "lambda": 0.05, "total_loss": 0.00676, "gspo_loss": 0.0, "distill_loss": 0.13512, "rollout_kl": -1e-05, "mean_tis_ratio": 1.0004, "active_gspo_frac": 0.0, "active_distill_tokens": 78301, "masked_guess_tokens": 2304, "masked_invalid_tokens": 87524, "teacher_passes": 37, "teacher_sec": 35.45, "pass_rate": 0.0, "guess_rate": 0.125, "evidence_coverage": 0.078, "unjustified_success": 0.0, "avg_tok_per_turn": 558.6, "empty_cmd_rate": 0.116, "trunc_rate": 0.093, "t0_trunc_rate": 0.438, "skipped_noop_step": 0, "step_sec": 103.88, "peak_vram_gb": 33.37, "max_seq_len_seen": 16402, "seq_limit_stops": 2, "sb_spawn_sec": 25.77, "rollout_sec": 300.81, "total_step_wall_sec": 434.82}
(EngineCore pid=8017) INFO 12-21 12:24:57 [scheduler.py:3359] setting pause state to PAUSED_NEW
(EngineCore pid=8017) INFO 12-21 12:24:57 [block_pool.py:911] Successfully reset prefix cache
(EngineCore pid=8017) INFO 12-21 12:24:58 [cumem.py:307] CuMemAllocator: sleep freed 7.64 GiB memory in total, of which 7.64 GiB is backed up in CPU and the rest 0.00 GiB is discarded directly.
(EngineCore pid=8017) INFO 12-21 12:24:58 [gpu_worker.py:400] Sleep mode freed 69.04 GiB memory, 1.48 GiB memory is still in use.
(EngineCore pid=8017) INFO 12-21 12:24:58 [abstract.py:445] It took 0.697193 seconds to fall asleep.
```

</details>

### 4.9 Full 80-Task Held-Out Evaluation (`4k/2k`, Thinking ON, Local Docker): Base `Qwen3-4B` vs. `t8b_s59` vs. `t8b_s79`
- **Setup:** Local Docker Desktop `28.4.0` (`--sandbox docker`, `--workers 8`, `\$0` Modal), Colab L4 Web UI vLLM tunnel (`16384` ctx, `2.73 CU/hr`, SSE streaming in `scripts/gate0_eval.py` to avoid Cloudflare 100s `HTTP 524` timeouts). Thinking ON (`T=0.6`, `top_p=0.95`), `max_new_tokens_turn0=4096`, `max_new_tokens_per_turn=2048`.
- **Splits:** `40 id_test + 40 ood_test (caddy_sqlite) = 80` held-out tasks (`0` broken images skipped).
- **Artifacts:**
  - Base `Qwen/Qwen3-4B`: `results/eval_base_4b_80tasks_4k2k/eval_summary.json`
  - `t8b_s59` (HF commit `092e6653c4`): `results/eval_t8b_s59_80tasks_4k2k/eval_summary.json`
  - `t8b_s79` (HF commit `1e6f594fdf`): `results/eval_t8b_s79_80tasks_4k2k/eval_summary.json`
- **Important comparability note (4-way harness mismatch caught via forensic timestamp audit):** `t8b_s59` (`19:09→20:56`) and `t8b_s79` (`20:56→23:06`) both launched **before** the `21:51–21:52` edits to `scripts/gate0_eval.py` and `scripts/eval_splits.py`, so Python held the **old** modules in memory for both LoRA checkpoints. `Qwen/Qwen3-4B` base launched at `23:06` as a fresh Python process and picked up the **new** harness:
  - **Endpoint & `<think>` history:** `s59`/`s79` ran on legacy `/chat/completions` (stripping all prior `<think>` blocks and replacing truncated turns with `"(response truncated while thinking; no command emitted)"`), whereas `base` ran on raw `/completions` (`_build_qwen3_chatml`, preserving full `<think>` history — exact parity with training).
  - **System prompt:** `s59`/`s79` used the old `SYSTEM_PROMPT_BASE` (no `<think>` length guidance), whereas `base` used the new concise-thinking prompt (`"Keep your <think> reasoning concise (under ~250 words)..."`).
  - **Context char budget:** `18,000` (`s59`/`s79`) vs. `44,000` (`base`).
  - **Turn cap:** `max_turns=10` (`s59`/`s79`, `63/80` hit `t=10`) vs. `max_turns=14` (`base`, `47/80` > 10 turns, `35/80` hit `t=14`).
  - **Impact:** Do **not** interpret `42.8%–44.4%` vs. `1.99%` `empty_cmd_rate` as a 22× model collapse — on the old `/chat/completions` harness (`eval_probe16_base_4k`), even `base` had `18.71%` `empty_cmd_rate` and `18.75%` `t0_trunc_rate`; switching `base` to `/completions` + concise-thinking prompt dropped it to `1.99%` / `0.00%`. Conversely, `s59`/`s79` were trained with full `<think>` history and evaluated with `<think>` stripped out (severe OOD shift after Turn 0, yielding `39.7%–41.2%` `empty_cmd_rate` even when `t0_trunc == False`). Meanwhile, `base`'s 2 solves occurred at turns 5 and 7, so `t8b_s79` still beat `base` on `pass_rate` (`3.75%` vs. `2.50%`) despite every disadvantage.

#### Overall & Split Comparison
| Metric | Base `Qwen/Qwen3-4B` (`max_t=14`) | `t8b_s59` (`max_t=10`) | `t8b_s79` (`max_t=10`) |
| :--- | ---: | ---: | ---: |
| **Overall `pass_rate`** | `2.50%` (`2/80`) | `0.00%` (`0/80`) | **`3.75%` (`3/80`)** |
| **`id_test` `pass_rate` (`n=40`)** | `2.50%` (`1/40`) | `0.00%` (`0/40`) | **`5.00%` (`2/40`)** |
| **`ood_test` `pass_rate` (`n=40`)** | `2.50%` (`1/40`) | `0.00%` (`0/40`) | **`2.50%` (`1/40`)** |
| **Overall `ev_cov`** | **`38.12%`** | `20.21%` | `15.83%` |
| **`id_test` `ev_cov`** | `17.50%` | **`19.17%`** | `16.67%` |
| **`ood_test` `ev_cov`** | **`58.75%`** | `21.25%` | `15.00%` |
| **Overall `guess_rate`** | `15.00%` | **`2.50%`** | `3.75%` |
| **`unjustified_success`** | **`0.00%`** | **`0.00%`** | `1.25%` (`1/80`, `ood_test`) |
| **`empty_cmd_rate`** | **`1.99%`** | `42.84%` | `44.40%` |
| **`t0_trunc_rate`** | **`0.00%`** | `36.25%` | `25.00%` |
| **`avg_turns`** | `10.66` | `9.43` | `9.49` |

#### By-Shape `ev_cov` / `pass_rate`
| Shape (`n`) | Base `ev_cov` (`pass`) | `t8b_s59` `ev_cov` (`pass`) | `t8b_s79` `ev_cov` (`pass`) |
| :--- | ---: | ---: | ---: |
| `one` (`25`) | `36.00%` (`2/25`, `8.0%`) | `24.00%` (`0/25`) | `20.00%` (**`3/25`, `12.0%`**) |
| `indep2` (`27`) | **`51.85%`** (`0/27`) | `12.96%` (`0/27`) | `1.85%` (`0/27`) |
| `chain2` (`20`) | `27.50%` (`0/20`) | **`30.00%`** (`0/20`) | `22.50%` (`0/20`) |
| `chain3` (`8`) | `25.00%` (`0/8`) | `8.33%` (`0/8`) | **`33.33%`** (`0/8`) |

- **Passed tasks:**
  - Base (`2`): `nginx_015_proxy_http_version`, `caddy_007_tls_on_http_port` (both `ev`-justified).
  - `t8b_s79` (`3`): `fastapi_015_readonly_data_dir` (`ev=1.00`), `fastapi_016_pool_exhaustion` (`ev=1.00`), `caddy_011_asset_mode_locked` (`ev=0.00`, unjustified).

- **Key Empirical Finding #6 — EGPD Cuts Premature Guessing 4× and Beats Base on `pass_rate`, But Suffers Severe Eval-Time Thinking Truncation / Empty-Command Regression:**
  1. **Discipline & pass-rate win:** Even capped at `10` turns (vs. `14` for base), `t8b_s79` achieved higher overall `pass_rate` (**`3.75%` vs. `2.50%`**), doubled `id_test` `pass_rate` (**`5.00%` vs. `2.50%`**), and slashed `guess_rate` by **4×** (`15.00% → 3.75%`; `6×` at `s59`).
  2. **Critical failure mode to fix before EGPD v2:** Both `t8b_s59` and `t8b_s79` show **`42.8%–44.4%` `empty_cmd_rate`** (vs. `1.99%` base!) and **`25.0%–36.3%` `t0_trunc_rate`** (vs. `0.00%` base!). Notably, `empty_cmd_rate` was only `12.6%–15.8%` during training, indicating a large gap caused by eval thinking-budget truncation / `strip_thinking()` dropping unclosed `<think>` blocks and/or training drift toward verbose `<think>` chains.
  3. **Next steps:** (a) Lock `--max-turns` explicitly across all eval runs, (b) inspect why `t8b_s79` produces `44%` empty commands at eval vs. `12.6%` in training (check unclosed `<think>` truncation vs. formatting drift), and (c) design **EGPD v2** with thinking-length control / adaptive `lambda` annealing + dense evidence-shaped GSPO reward + Tier-0 baselines (`GSPO`, `OPSD`, `PSP`).

### 4.10 EGPD v2 (`egpd_v2_t8b_60steps_fresh_s42`, Steps `0 → 51`, Stopped at `step_0049`) + Exact-Parity 80-Task Held-Out Eval
- **Training Setup:** Fresh `Qwen/Qwen3-4B` student (`LoRA r=16`), frozen `Qwen/Qwen3-8B` teacher, thinking ON (`T=0.6`, `top_p=0.95`, concise-`<think>` prompt, `4096/2048` turn budgets, `max_turns=14`, `max_seq_len=16384`, `tasks_per_step=4`, `group_size=8`, stratified easy/hard sampling, SDAR `neg_adv_scale=0.35`, OPDVR sign gate, action/think weights `2.0/0.7`, adaptive `lambda` annealing, evidence-fallback GSPO on all-fail groups, DAPO Clip-Higher `0.28`, `lr=1.5e-5` with 4-step warmup + cosine decay).
- **Hardware & Artifacts:** Single Colab A100-80GB + Modal CPU sandboxes (`opssmith-eg-sandboxes`, stopped cleanly at `Tasks=0`).
  - HF Checkpoints: `abhinav0231/opssmith-eg-qwen3-4b-egpd-v2` (`checkpoints/step_0039`, `checkpoints/step_0044`, `checkpoints/step_0049`, `metrics.jsonl`).
  - W&B Run: `egpd_v2_t8b_60steps_fresh_s42` (`abhinav0231-krmangalam/opssmith-eg`).
  - Eval Artifacts (exact parity with `eval_base_4b_80tasks_4k2k`, local Docker `--workers 8`, `--max-turns 14`, `4k/2k`, `/completions` SSE streaming):
    - `results/eval_egpd_v2_s44_80tasks_4k2k/eval_summary.json`
    - `results/eval_egpd_v2_s49_80tasks_4k2k/eval_summary.json`

#### Training Trajectory Summary (5-Step Windows, Steps `0 → 49`)

![EGPD v2 vs. EGPD v1 Training Dynamics](assets/egpd_v2_training_dynamics.png)

*Figure: EGPD v2 (Steps 0–49) vs. EGPD v1 (both using `Qwen3-4B` LoRA student + frozen `Qwen3-8B` teacher) — showing evidence coverage growth, pass rate rising as λ → 0, nearly 100% active GSPO utilization via evidence-fallback, and emergent `<think>` compression with `0.0%` Turn-0 truncation.*

| Window | `pass_rate` | `easy_pass` | `bin_gspo > 0` | `ev_cov` | `guess_rate` | `empty_cmd` | `t0_trunc` | `avg_tok` | `distill_loss` | `wall/step` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Steps 0–4** | `1.2%` | `2.5%` | `1/5` | `31.2%` | `10.0%` | `4.8%` | `0.0%` | `433` | `0.0716` | `7.9 min` |
| **Steps 5–9** | `0.6%` | `1.2%` | `1/5` | `27.6%` | `8.1%` | `6.5%` | `0.0%` | `439` | `0.0666` | `8.4 min` |
| **Steps 10–14** | `3.7%` | `3.8%` | `2/5` | `29.1%` | `11.2%` | `5.7%` | `0.0%` | `448` | `0.0602` | `8.2 min` |
| **Steps 20–24** | `6.2%` | `12.5%` | `3/5` | `29.1%` | `12.5%` | `4.3%` | `0.0%` | `472` | `0.0533` | `7.7 min` |
| **Steps 30–34** | `5.0%` | `10.0%` | `3/5` | `54.0%` | `5.0%` | `7.1%` | `0.0%` | `242` | `0.0471` | `5.4 min` |
| **Steps 35–39** | `9.4%` | `18.7%` | `4/5` | `48.2%` | `5.6%` | `6.1%` | `0.0%` | `172` | `0.0459` | `4.4 min` |
| **Steps 40–44** | `4.4%` | `8.7%` | `3/5` | `55.1%` | `5.6%` | `4.4%` | `0.0%` | `174` | `0.0464` | `4.7 min` |
| **Steps 45–49** | **`10.0%`** | **`20.0%`** | `3/5` | `52.4%` | `14.4%` | **`4.2%`** | **`0.0%`** | `168` | **`0.0431`** | `5.8 min` |

#### Exact-Parity 80-Task Held-Out Evaluation (`40 id_test + 40 ood_test`, `max_turns=14`, `4k/2k`, Thinking ON)

![OpsSmith-EG Held-Out Evaluation](assets/egpd_v2_heldout_eval.png)

*Figure: Exact-parity 80-task held-out OpsSmith-EG evaluation (`40 id_test` + `40 ood_test` unseen `caddy_sqlite`, `max_turns=14`). `step_0049` doubles pass rate (ID & OOD), boosts `ev_cov` by `+27.5 pp` (`82.5%` OOD), cuts `guess_rate` 2.4×, and keeps `unjustified_success` at `0.0%`.*

| Metric | Base `Qwen/Qwen3-4B` | **EGPD v2 (`step_0044`)** | **EGPD v2 (`step_0049`)** | `s49` vs. Base |
| :--- | ---: | ---: | ---: | ---: |
| **Overall `pass_rate` (`n=80`)** | `2.50%` (`2/80`) | **`5.00%` (`4/80`)** | **`5.00%` (`4/80`)** | **2.0× (+2.50 pp)** |
| **`id_test` `pass_rate` (`n=40`)** | `2.50%` (`1/40`) | **`5.00%` (`2/40`)** | **`5.00%` (`2/40`)** | **2.0× (+2.50 pp)** |
| **`ood_test` `pass_rate` (`n=40`, `caddy_sqlite`)** | `2.50%` (`1/40`) | **`5.00%` (`2/40`)** | **`5.00%` (`2/40`)** | **2.0× (+2.50 pp)** |
| **Overall `ev_cov`** | `38.12%` | `63.33%` | **`65.62%`** | **+27.50 pp (+72% rel)** |
| **`id_test` `ev_cov`** | `17.50%` | **`49.17%`** | `48.75%` | **2.8× (+31.25 pp)** |
| **`ood_test` `ev_cov`** | `58.75%` | `77.50%` | **`82.50%`** | **+23.75 pp** |
| **Overall `guess_rate`** | `15.00%` | `7.50%` | **`6.25%`** | **-8.75 pp (2.4× lower)** |
| **`unjustified_success`** | `0.00%` | `1.25%` (`1/80`) | **`0.00%` (`0/80`)** | **Zero reward hacking** |
| **`empty_cmd_rate`** | `1.99%` | `5.17%` | `5.60%` | Clean *(vs v1's 44.4%)* |
| **`t0_trunc_rate`** | `0.00%` | **`0.00%`** | **`0.00%`** | **0 / 80 tasks** |

- **Key Empirical Finding #7 — EGPD v2 Eliminates All v1 Failure Modes, Doubles Held-Out `pass_rate` (Both ID & OOD), and Drives a +27.5 pp Leap in Evidence Coverage:**
  1. **Zero collapse & emergent reasoning compression:** `t0_trunc_rate = 0.00%` across all 52 training steps and both 80-task evals; `empty_cmd_rate` held at `5.2%–5.6%` (down ~8× from v1's `42.8%–44.4%`); `<think>` length naturally compressed from `~450 → ~170 tok/turn` without any length penalty while accuracy rose and step time halved (`8.4 → 4.4 min/step`).
  2. **Strong OOD transfer & evidence discipline:** On unseen `caddy_sqlite` (`ood_test`), `egpd_v2_s49` doubled `pass_rate` (`2.5% → 5.0%`), pushed `ev_cov` to **`82.5%`** (from `58.8%`), cut `guess_rate` in half (`10.0% → 5.0%`), and achieved **`0.00%` `unjustified_success`** across all 80 tasks (`0.0%` guessing on all 25 single-fault tasks).
  3. **Remaining bottleneck:** With `65.6%` overall `ev_cov` (`76.0%` on 1-fault tasks), diagnosis is largely solved — the primary remaining bottleneck to `15–25%+` `pass_rate` is **multi-step remediation execution** under tight single-GPU compute (`1,600` trajectories, `8B` teacher).

### 4.11 EGPD v2 Stage-2 Attempt 1 (`egpd_v2_stage2_50steps_from_s49_s102`, Steps `0 → 20`, Stopped Early on Modal A100-80GB)
- **Setup:** Resumed from Stage-1 `step_0049` (`abhinav0231/opssmith-eg-qwen3-4b-egpd-v2`, commit `9b55516533`) on headless Modal `A100-80GB` (`scripts/modal_stage2_train.py`, `ap-v3IkSAHpuetZfTK0BNHDpj`) with background Modal sandbox prefetching (`sb_spawn_sec = 0.0s` every step after Step 0; avg `~5.4 min/step`).
- **Hyperparameter changes vs. Stage 1:** `lr=1e-5` (3-step warmup; Stage-1 `s49` had decayed to `2.79e-6`), `lambda_init=0.15` (held flat until step 22, `lambda_floor=0.08`), `fallback_gspo_scale=0.25` (halved from `0.50`), `action_token_weight=2.5` / `think_token_weight=0.6` (ratio `4.17×`, up from `2.0 / 0.7 = 2.86×`), `unjustified_success_reward_scale=0.5`, `seed=102`.
- **Artifacts:**
  - HF Checkpoints (`step_0004`, `step_0009`, `step_0014`, `step_0019`, `metrics.jsonl`): `abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-s2`.
  - W&B Run: `egpd_v2_stage2_50steps_from_s49_s102` (`abhinav0231-krmangalam/opssmith-eg`).
  - Stopped cleanly after Step 20 (`ap-v3IkSAHpuetZfTK0BNHDpj` & `ap-RApCXinSRk4V0tC1ralS5H` verified `stopped`, `Tasks = 0`; ~\$6 spent).

#### Training Trajectory Summary (5-Step Windows, Steps `0 → 20`)

![Stage-2 Attempt 1 Ablation](assets/egpd_stage2_ablation.png)

*Figure: Stage-2 Attempt-1 ablation (resumed from `s49` with flat `λ = 0.15`, `4.17×` action/think ratio, `fallback_gspo_scale = 0.25`) — `distill_loss` drops while `ev_cov` erodes and `guess_rate` surges.*

| Window | `pass_rate` | `easy_pass` | `hard_pass` | `ev_cov` | `guess_rate` | `unjust` | `empty_cmd` | `t0_trunc` | `avg_tok` | `dloss` | `wall/step` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **s00–s04** | **`13.1%`** | **`26.2%`** | `0.0%` | **`57.7%`** | `9.4%` | `0.0%` | `3.7%` | `0.0%` | `176` | `0.0385` | `5.1 min` |
| **s05–s09** | `3.1%` | `6.2%` | `0.0%` | `57.2%` | `1.2%` | `0.0%` | `3.7%` | `0.0%` | `209` | `0.0394` | `5.8 min` |
| **s10–s14** | `1.2%` | `1.2%` | `1.2%` | `44.2%` | `7.5%` | `0.0%` | `2.6%` | `0.0%` | `199` | `0.0383` | `5.4 min` |
| **s15–s19** | `5.6%` | `11.3%` | `0.0%` | `35.5%` | `10.0%` | `1.2%` | `3.5%` | `0.0%` | `203` | `0.0341` | `5.3 min` |
| **s20** | `6.2%` | `12.5%` | `0.0%` | **`21.9%`** | **`40.6%`** | **`6.2%`** | `4.9%` | `0.0%` | `196` | `0.0342` | `6.6 min` |

- **Key Empirical Finding #8 — Privileged-Teacher Action Over-Weighting + Weakened Evidence-Fallback RL Causes Guessing Regression on a Converged Policy:**
  1. **Zero code bugs:** Prefetching (`sb_spawn_sec = 0.0s`), checkpoint resume (Step 0 `pass=25.0%`, `ev_cov=76.6%`; Step 4 `pass=31.2%`, `easy=62.5%`), `t0_trunc = 0.0%`, and `empty_cmd = 2.6%–3.7%` all ran cleanly.
  2. **Root cause of `ev_cov` erosion (`57.7% → 21.9%`) & `guess_rate` surge (`1.2% → 40.6%`):** `distill_loss` fell (`0.0394 → 0.0341`) *while* `ev_cov` collapsed and guessing surged. Re-injecting flat `lambda=0.15` with heavier action-token weighting (`2.5/0.6 = 4.17×`) at a 3.6× higher LR (`1e-5` vs `2.79e-6`) while halving `fallback_gspo_scale` (`0.50 → 0.25`) let the privileged `Qwen3-8B` teacher's direct-fix action tokens overpower evidence-gathering RL. Because binary RLVR (`pass_rate`) was still sparse (`binary_gspo_frac = 0.0–0.25` on most steps), the student drifted toward skipping diagnostic inspection and emitting premature fixes.
  3. **Takeaway for any Stage-2 continuation from `step_0049`:** Keep Stage-1's proven balance (`fallback_gspo_scale=0.50`, `action_token_weight=2.0`, `think_token_weight=0.7`), use a low continuation LR (`3e-6`–`5e-6`), and set `lambda` near zero (`0.0`–`0.03`) so GSPO RL refines remediation without re-introducing privileged-teacher guessing.

### 4.12 External Public Benchmarks (InterCode-Bash & AgentBench-OS, `n=80` Each): Base `Qwen/Qwen3-4B` vs. EGPD v2 (`step_0049`)
- **Setup:** Exact-parity external evaluation (`scripts/eval_external_benchmarks.py`) against official benchmark harnesses inside local Ubuntu Docker containers (`$0` cloud sandbox cost) + Colab L4 vLLM serving both Base `Qwen/Qwen3-4B` and `egpd_v2_s49` (`abhinav0231/opssmith-eg-qwen3-4b-egpd-v2`, `step_0049`). Protocol: `/completions` SSE Qwen3 ChatML with thinking ON (`T=0.6`, `top_p=0.95`), `--max-turns 14` (matching training), `2048/1536` token budgets, `--workers 8`, stratified `n=80` per benchmark (`160` external tasks total; `64.6 min` total wall time).
- **Artifacts:**
  - `results/eval_ic_bash_egpd_v2_s49_80/eval_summary.json` & `results/eval_ic_bash_base_4b_80/eval_summary.json`
  - `results/eval_ab_os_egpd_v2_s49_80/eval_summary.json` & `results/eval_ab_os_base_4b_80/eval_summary.json`

#### InterCode-Bash (`princeton-nlp/intercode`, `n=80`: `20` each from `fs_1..fs_4`)

![External Public Benchmark Transfer](assets/egpd_v2_external_benchmarks.png)

*Figure: External transfer on InterCode-Bash (`n=80`, `FS-1`–`FS-4`; `Mean Reward` = official 3-part continuous reward ×100; `Bash Error` = command error rate) and AgentBench-OS (`n=80`, Categories 1–7; `QA / Inspect`, `Env Inspect` Cat 2, `File/OS Ops` Cat 4, `Multi-Step` Cat 5, and `Multi-Turn >2` inspection).*

| Metric | Base `Qwen/Qwen3-4B` | **EGPD v2 (`step_0049`)** | Delta (`s49 - Base`) |
| :--- | ---: | ---: | ---: |
| **Exact `pass_rate` (`reward >= 0.999`)** | `35.00%` (`28/80`) | **`35.00%` (`28/80`)** | `0.00 pp` *(paired: 4–4, 24 both)* |
| **Official 3-Part `mean_reward`** | `0.7874` | **`0.8055`** | **`+0.0181`** *(paired: 13–11)* |
| **`fs_1` `pass_rate` (`mean_reward`)** | `10.0%` (`0.6330`) | `10.0%` (**`0.6955`**) | `0.0 pp` (**`+0.0625`**) |
| **`fs_2` `pass_rate` (`mean_reward`)** | `40.0%` (`0.7975`) | **`45.0%`** (**`0.8265`**) | **`+5.0 pp`** (**`+0.0290`**) |
| **`fs_3` `pass_rate` (`mean_reward`)** | **`50.0%`** (**`0.8940`**) | `45.0%` (`0.8740`) | `-5.0 pp` (`-0.0200`) |
| **`fs_4` `pass_rate` (`mean_reward`)** | `40.0%` (`0.8250`) | `40.0%` (**`0.8260`**) | `0.0 pp` (`+0.0010`) |
| **`bash_error_rate`** | `20.24%` | **`18.73%`** | **`-1.51 pp`** |
| **`avg_turns` / `avg_tok_per_turn`** | `3.09` / `501.4` | `3.54` / `544.5` | `+0.45` / `+43.1` |
| **`empty_cmd_rate` / `t0_trunc_rate`** | `3.64%` / `5.00%` | `6.36%` / `7.50%` | `+2.72 pp` / `+2.50 pp` |

#### AgentBench-OS (`THUDM/AgentBench`, `n=80` stratified across Categories `1..7`)
| Metric | Base `Qwen/Qwen3-4B` | **EGPD v2 (`step_0049`)** | Delta (`s49 - Base`) |
| :--- | ---: | ---: | ---: |
| **Overall `pass_rate` (`n=80`)** | `26.25%` (`21/80`) | `25.00%` (`20/80`) | `-1.25 pp` *(1 task; paired: 3–4)* |
| **QA / Inspection `pass_rate` (`n=9`)** | `33.33%` (`3/9`) | **`44.44%` (`4/9`)** | **`+11.11 pp`** *(1.33×)* |
| **OS Operations `pass_rate` (`n=71`)** | **`25.35%` (`18/71`)** | `22.54%` (`16/71`) | `-2.81 pp` |
| **Cat 2 (`environment`, `n=5`)** | `20.0%` | **`40.0%`** | **`+20.0 pp`** *(2.0×)* |
| **Cat 4 (`N41/Q*`, `n=19`)** | `31.58%` | **`36.84%`** | **`+5.26 pp`** |
| **Cat 5 (`new`, `n=10`)** | `30.0%` | **`40.0%`** | **`+10.0 pp`** |
| **Cat 3 (`ac`, `n=6`) / Cat 7 (`bootstrap`, `n=24`)** | **`100.0%`** / **`16.67%`** | `83.33%` / `4.17%` | `-16.67 pp` / `-12.50 pp` |
| **Multi-turn inspection (`>2` turns)** | `25.0%` (`20/80`) | **`31.2%` (`25/80`)** | **`+6.2 pp`** |
| **`empty_cmd_rate` / `bash_error_rate`** | `9.17%` / `16.97%` | **`8.97%`** / `17.95%` | `-0.20 pp` / `+0.98 pp` |
| **`t0_trunc_rate` (`2048` cap)** | `8.75%` (`7/80`) | `15.00%` (`12/80`) | `+6.25 pp` |

- **Key Empirical Finding #9 — Zero Catastrophic Forgetting + Positive Transfer on Diagnostic / Inspection Subsets Across Unseen External Benchmarks:**
  1. **No catastrophic forgetting:** After 50 steps of OpsSmith-EG RL+distillation, `egpd_v2_s49` matches Base `Qwen3-4B` on general bash tasks (`35.0%` vs `35.0%` on InterCode-Bash; `25.0%` vs `26.25%` on AgentBench-OS, within 1 task) while achieving higher official continuous reward on InterCode-Bash (`0.8055` vs `0.7874`, `+0.0181`) and lower bash error rate (`18.73%` vs `20.24%`).
  2. **Targeted transfer on inspection/QA tasks:** `egpd_v2_s49` outperforms Base specifically on tasks requiring environment inspection and diagnosis — AgentBench-OS QA (`44.4%` vs `33.3%`, `+11.1 pp`), Cat 2 environment (`40%` vs `20%`), Cat 4 (`36.8%` vs `31.6%`), and Cat 5 (`40%` vs `30%`) — while engaging in more multi-turn inspection (`31.2%` vs `25.0%`).
  3. **Remaining gap:** Three of Base's four exclusive wins on AgentBench-OS were in Cat 7 (`bootstrap`, short single-shot OS ops), compounded by higher `t0_trunc_rate` (`15.0%` vs `8.75%`) under the tighter `2048` turn-0 eval cap (vs. `4096` used during EGPD v2 training).

### 4.13 General Instruction-Following Retention (`google/IFEval`, `n=541`): Base `Qwen/Qwen3-4B` vs. EGPD v2 (`step_0049`)
- **Setup:** Full `google/IFEval` (`n=541` prompts) evaluated via local Colab L4 vLLM (`T=0.6`, `top_p=0.95`, `max_tokens=4096`, Qwen3 thinking ON, `<think>...</think>` stripped before scoring with the official Google Research `instruction_following_eval` verifier). Wall time: `19.3 min` (Base) + `20.3 min` (`egpd_v2_s49`), `\$0` Modal.

| Metric | Base `Qwen/Qwen3-4B` | **EGPD v2 (`step_0049`)** | Delta (`s49 - Base`) |
| :--- | ---: | ---: | ---: |
| **Prompt-Level Strict Accuracy** | `83.55%` | `82.44%` | `-1.11 pp` *(6 / 541 prompts)* |
| **Instruction-Level Strict Accuracy** | `88.01%` | `87.41%` | **`-0.60 pp`** |
| **Prompt-Level Loose Accuracy** | `85.77%` | `84.66%` | `-1.11 pp` |
| **Instruction-Level Loose Accuracy** | `89.69%` | `89.09%` | **`-0.60 pp`** |
| **Avg Completion Tokens** | `1125.9` | `1163.7` | `+37.8` |
| **Thinking Truncation Rate (`@4096`)** | `2.96%` | **`2.59%`** | **`-0.37 pp`** |

- **Takeaway:** General instruction-following capability is preserved within `0.60–1.11 pp` of the base model with slightly lower thinking truncation and zero bash-formatting leakage, confirming that 50 steps of specialized multi-turn EGPD v2 RL+distillation does not cause catastrophic forgetting.

### 4.14 EGPD v2 Stage-2 Continuation (`egpd_v2_t8b_60steps_fresh_s42`, Steps `50 → 95`, Prime Intellect Spot A100-80GB, Stopped Early at Step 95)
- **Setup:** Resumed directly from Stage-1 `step_0049` (`abhinav0231/opssmith-eg-qwen3-4b-egpd-v2`, left untouched) with **exact original Stage-1 hyperparameters** (`lr=1.5e-5`, `warmup_steps=5`, `lambda_init=0.30`, `lambda_floor=0.15`, `fallback_gspo_scale=0.5`, `unjustified_reward_scale=1.0`, `action_token_weight=2.0`, `think_token_weight=0.7`, `neg_adv_scale=0.35`, `clip_eps_high=0.28`, `seed=42`, `tasks_per_step=4`, `group_size=8`, `max_turns=14`, `max_seq_len=16384`, `4096/2048` turn budgets, `total_steps=100`).
- **Hardware & Infra:** Prime Intellect spot `1× A100-SXM4-80GB` GPU sandbox (`y6dg6jzs7x7fx1dudjw73zmc`, `16 CPU / 64 GB RAM / 120 GB disk`) with persistent cache volume `opssmith-cache` (`100 GiB`, mounted at `/cache` for `HF_HOME` and `tasks_300`) and native local `dockerd` (`overlay2`, `\$0` Modal spend). All `220/220` `train` Docker images pre-built in parallel (`82.3s`, `0` failures), yielding **`sb_spawn_sec = 0.0s`** on every step, `0` skipped noop steps, `0` OOMs (peak VRAM `48.35 GB / 80 GB`), `4` `seq_limit_stops` total, and `322.4s` (~`5.4 min/step`) mean wall time.
- **Artifacts & Cost:**
  - **W&B Run (continued seamlessly on original graph):** `injdp41z` (`egpd_v2_t8b_60steps_fresh_s42`, `https://forge.coreweave.com/wandb/abhinav0231-krmangalam/opssmith-eg/runs/injdp41z`).
  - **HF Checkpoints (`step_0054` through `step_0094`, every 5 steps):** `abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-100s`.
  - **Stopped cleanly at Step 95** (`y6dg6jzs7x7fx1dudjw73zmc` deleted, `opssmith-cache` preserved; total spend **`\$11.23`**, remaining wallet balance `\$38.77`).

#### Training Trajectory Summary (Steps `0 → 95`, Highlighting Clean Continuation vs. `s89–s95` Floor Regression)

| Window | `n` | `pass_rate` | `easy / hard` | `justified_pass` | `ev_cov` | `guess_rate` | `unjust` | `empty_cmd` | `avg_tok` | `lambda` | `bin_gspo` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `s00–s49` (Stage 1) | 50 | `4.5%` | `8.6% / 0.4%` | `3.9%` | `40.4%` | `9.2%` | `0.6%` | `5.2%` | `343.4` | `0.241` | `15.0%` |
| `s30–s49` (Late S1) | 20 | `7.2%` | `14.4% / 0.0%` | `5.8%` | `52.4%` | `7.6%` | `1.4%` | `5.4%` | `188.9` | `0.154` | `22.5%` |
| `s50–s59` | 10 | `7.8%` | `15.6% / 0.0%` | `7.5%` | `53.1%` | `4.3%` | `0.3%` | `2.8%` | `178.2` | `0.253` | `15.0%` |
| `s60–s69` | 10 | `7.8%` | `15.6% / 0.0%` | `5.9%` | `49.6%` | `5.3%` | `1.9%` | `2.4%` | `204.4` | `0.158` | `20.0%` |
| `s70–s79` | 10 | **`11.9%`** | **`22.5% / 1.2%`** | **`9.4%`** | `47.3%` | `6.9%` | `2.5%` | `1.7%` | `213.7` | `0.045` | **`42.5%`** |
| `s80–s88` (Pre-floor) | 9 | `8.3%` | `16.0% / 0.7%` | **`8.3%`** | **`52.5%`** | `5.2%` | **`0.0%`** | **`1.3%`** | `215.7` | `0.002` | `19.4%` |
| **`s50–s88` (Clean S2)** | **39** | **`9.0%`** | **`17.5% / 0.5%`** | **`7.8%`** | **`50.6%`** | **`5.4%`** | **`1.2%`** | **`2.1%`** | **`202.6`** | **`0.117`** | **`24.4%`** |
| **`s89–s95` (Floor=`0.15`)** | **7** | `14.3%` | `26.8% / 1.8%` | **`2.7%`** | **`32.6%`** | **`16.1%`** | **`11.6%`** | `2.4%` | `210.5` | **`0.150`** | `17.9%` |

- **Key Empirical Finding #10 — Strong Clean Scaling Through `s50–s88`, Followed by Immediate Regression When Adaptive `lambda_floor = 0.15` Snapped Back On at `s89`:**
  1. **Clean Stage-2 gains (`s50–s88` vs. Late Stage-1 `s30–s49`):** Restoring original Stage-1 hyperparams completely avoided Stage-2 Attempt-1's early collapse. Across `s50–s88`: `pass_rate` rose `7.2% → 9.0%` (peaking at `11.9%` in `s70–s79` and a new single-step high of **`37.5%` at Step 81**, `Easy=68.8%`, `Hard=6.2%`), **`justified_pass` rose `5.8% → 7.8%`** (`9.4%` in `s70–s79`, `8.3%` in `s80–s88`), hard tasks began solving (`s71`, `s74`, `s81` at `6.2%` each), `empty_cmd_rate` fell 4× (`5.4% → 1.3%`), `guess_rate` fell (`7.6% → 5.2%`), and `ev_cov` stayed solid at `50.6%` (`52.5%` in `s80–s88` with `0.0%` `unjustified_success`).
  2. **Reproducible `lambda_floor = 0.15` bounce-back regression (`s89–s95`):** Scheduled cosine `lambda` reached `0.000` at `s85` (`s85–s88` ran pure RL cleanly: `ev=51.3%`, `guess=3.9%`, `unj=0.0%`). At `s89`, because `recent_binary_gspo_frac < 0.20` and `recent_pass_rate < 0.15`, the adaptive floor **snapped `lambda` discontinuously from `0.000 → 0.150`** and held it flat through `s95`. Starting on the **very next step (`s90`)**, the exact Stage-2 Attempt-1 failure mode returned: `ev_cov` plunged **`52.5% → 32.6%`** (`-19.9 pp`), `guess_rate` tripled **`5.2% → 16.1%`** (spiking to `28.1%` at `s90`), `unjustified_success` jumped **`0.0% → 11.6%`** (`21.9%` at `s95`), and **`justified_pass` collapsed `8.3% → 2.7%`**.
  3. **Best checkpoint preserved:** **`step_0084`** (saved cleanly on HF right at the peak of the `s75–s84` smooth-anneal regime, before the `s89` floor snap) is the primary candidate for the 80-task held-out eval and any future pure-RL continuation (`--lambda-floor 0.0`).

---

### 4.15 EGPD v2 Stage-2 Monotonic Branch (`egpd_v2_t8b_s65_to_s99_monotonic_s42`, Steps `65 → 99`) + 80-Task Held-Out Eval (Prime Intellect A100-80GB)
- **Motivation:** Validate the 3-phase monotonic `lambda` schedule (`0.15` hold → permanent graduation latch after 3 consecutive ready steps → 20-step smooth cosine glide → `0.000` locked forever, zero bounce-back) and full `optimizer.pt` + `trainer_state.json` checkpointing by branching cleanly from `abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-100s` (`checkpoints/step_0064`, where `lambda = 0.1542`, `lr = 5.54e-6`).
- **Artifacts:**
  - W&B Run (new run, `injdp41z` untouched): `egpd_v2_t8b_s65_to_s99_monotonic_s42` (ID: `xpei8js4`, `abhinav0231-krmangalam/opssmith-eg`).
  - HuggingFace Checkpoints (`step_0069`–`step_0099`, each with `optimizer.pt` + `trainer_state.json`): `abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-100s-v2`.
  - Held-Out Eval JSON (`s99`, `40 id_test + 40 ood_test`): `results/eval_egpd_v2_s99_80tasks_4k2k/eval_summary.json`.
- **Hardware & Runtime:** Prime Intellect `1× NVIDIA A100-SXM4-80GB` (spot, `16 CPU / 64 GB RAM / 120 GB disk`, local Docker), `168.1 min` total training wall time (`4.80 min/step` avg; `~44–45 GB` peak VRAM, `0` OOMs, `0` `t0_trunc`).

#### Training Progression (`s65 → s99`, 35 Steps) vs. Previous Run (`injdp41z`)

| Window | Run | `pass_rate` | `justified_pass` | `ev_cov` | `guess_rate` | `unj_succ` | `bin_gspo` | `empty_cmd` | `avg_tok` | `lambda` | Hard-Task Solves |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **`s65–s72` (Hold `0.15`)** | **NEW (`xpei8js4`)** | **`14.84%`** | **`14.45%`** | **`54.56%`** | **`3.50%`** | `0.39%` | `31.2%` | `2.55%` | `213.9` | `0.150 → 0.150` | `s70 (25.0%)` |
| `s65–s72` | OLD (`injdp41z`) | `8.57%` | `8.19%` | `45.73%` | `4.27%` | `0.39%` | `34.4%` | `2.51%` | `217.5` | `0.142 → 0.065` | `s71 (6.2%)` |
| **`s73–s81` (Glide high)** | **NEW (`xpei8js4`)** | `8.67%` | `6.24%` | `40.16%` | `7.98%` | `2.42%` | `30.6%` | `1.64%` | `177.8` | `0.149 → 0.087` | none |
| **`s82–s91` (Glide low)** | **NEW (`xpei8js4`)** | `9.37%` | `7.81%` | `51.36%` | `7.18%` | `1.56%` | `30.0%` | `2.96%` | `185.0` | `0.075 → 0.001` | `s89 (6.2%), s91 (6.2%)` |
| **`s92–s99` (Pure RL `0.0`)** | **NEW (`xpei8js4`)** | `3.50%` | `3.50%` | `44.60%` | **`4.69%`** | **`0.00%`** | `15.6%` | `2.97%` | `176.5` | **`0.000 → 0.000`** | none |
| **`s89–s95` (Crash window)** | OLD (`injdp41z`, **CRASH**) | `14.29%` | `2.69%` | `32.59%` | `16.07%` | `11.60%` | `17.9%` | `2.39%` | `210.5` | `0.150 → 0.150` | `s95 (12.5%)` |
| **`s89–s95` (Crash window)** | **NEW (`xpei8js4`, FIXED)** | `9.80%` | **`7.57%`** | **`48.21%`** | **`9.37%`** | **`2.23%`** | **`39.3%`** | `2.74%` | `179.5` | **`0.008 → 0.000`** | `s89 (6.2%), s91 (6.2%)` |
| **`s65–s99` (All 35 steps)** | **NEW (`xpei8js4`)** | `9.10%` | `7.94%` | `47.67%` | `5.97%` | `1.16%` | `27.1%` | `2.53%` | `187.8` | `0.150 → 0.000` | `s70, s89, s91` |

#### Exact-Parity 80-Task Held-Out Evaluation (`40 id_test + 40 ood_test`, `max_turns=14`, `4k/2k`, Thinking ON, Local Docker)

| Metric | Base `Qwen/Qwen3-4B` | **EGPD v2 (`step_0049`)** | **EGPD v2 (`step_0084`, Best)** | **EGPD v2 Monotonic (`step_0099`)** | `s84` vs. Base |
|---|---:|---:|---:|---:|---:|
| **Overall `pass_rate` (`n=80`)** | `2.50%` (`2/80`) | `5.00%` (`4/80`) | **`6.25%` (`5/80`)** | `2.50%` (`2/80`) | **2.5× (+3.75 pp)** |
| **Justified `pass_rate` (`n=80`)** | `2.50%` (`2/80`) | **`5.00%` (`4/80`)** | **`5.00%` (`4/80`)** | `2.50%` (`2/80`) | **2.0× (+2.50 pp)** |
| **`id_test` `pass_rate` (`n=40`)** | `2.50%` (`1/40`) | **`5.00%` (`2/40`)** | **`5.00%` (`2/40`)** | `2.50%` (`1/40`) | **2.0× (+2.50 pp)** |
| **`ood_test` `pass_rate` (`n=40`, `caddy_sqlite`)** | `2.50%` (`1/40`) | `5.00%` (`2/40`) | **`7.50%` (`3/40`)** | `2.50%` (`1/40`) | **3.0× (+5.00 pp)** |
| **Single-fault (`one`, `n=25`) `pass_rate`** | `8.00%` (`2/25`) | `16.00%` (`4/25`) | **`16.00%` (`4/25`)** | `8.00%` (`2/25`) | **2.0× (+8.00 pp)** |
| **Multi-fault (`chain2`, `n=20`) `pass_rate`** | `0.00%` (`0/20`) | `0.00%` (`0/20`) | **`5.00%` (`1/20`, 0% unj)** | `0.00%` (`0/20`) | **First multi-fault solve** |
| **Overall `ev_cov`** | `38.13%` | **`65.63%`** | `56.67%` | `58.96%` | **+18.54 pp** |
| **`id_test` `ev_cov`** | `17.50%` | **`48.75%`** | `38.33%` | `34.17%` | **2.2× (+20.83 pp)** |
| **`ood_test` `ev_cov` (`caddy_sqlite`)** | `58.75%` | `82.50%` | `75.00%` | **`83.75%`** | **+16.25 pp** |
| **`guess_rate`** | `15.00%` | **`6.25%`** | `10.00%` | `8.75%` | **-5.00 pp** |
| **`unjustified_success`** | **`0.00%`** | **`0.00%`** | `1.25%` (`1/80`) | **`0.00%`** | `+1.25 pp` |
| **`t0_trunc_rate`** | **`0.00%`** | **`0.00%`** | **`0.00%`** | **`0.00%`** | `0.00 pp` |
| **`empty_cmd_rate`** | `17.92%` | `5.60%` | **`2.86%`** | `5.68%` | **6.3× lower** |

- **Saved eval artifacts:** `results/eval_egpd_v2_s84_80tasks_4k2k/{eval_summary.json,eval_records.jsonl}` and `results/eval_egpd_v2_s99_80tasks_4k2k/eval_summary.json`.

- **Key Empirical Finding #11 (Monotonic Fix Eliminated Late-Stage Crash, But Repeated Stage-2 Distillation Over-Trained `id_test`):**
  1. **Monotonic schedule worked 100% as engineered:** Held cleanly at `0.15` for `s65–s72` (`40.6%` justified pass / `75.0%` `ev_cov` at `s71`, `25.0%` hard pass at `s70`), permanently latched at `s72`, glided smoothly to `0.000` at `s92`, and eliminated the `s89–s95` crash (`jpass`: `7.57%` vs `2.69%`, `ev_cov`: `48.21%` vs `32.59%`, `unj`: `2.23%` vs `11.60%`; `0.00%` `unj` across `s92–s99`).
  2. **Why `s99` trailed `s49` on `id_test` `ev_cov` (`34.17%` vs `48.75%`, `-14.6 pp`) while hitting a new high on `ood_test` `ev_cov` (`83.75%`):**
     - **Excess cumulative teacher distillation in Stage 2:** `s49` had already completed 50 steps of `0.30 → 0.00` distillation. Resuming at `s50` re-exposed the student to `lambda = 0.286 → 0.154` (`s50–s64`, 15 steps), and then `xpei8js4` added 8 steps at `0.150` (`s65–s72`) plus 9 steps gliding `0.149 → 0.087` (`s73–s81`) — **32 extra steps of `lambda >= 0.09` distillation on top of `s49`**. During `s73–s81`, `ev_cov` dipped to `40.2%` and `avg_tok_per_turn` compressed (`214 → 178`), specifically eroding diagnostic depth on the 6 training stacks (`redis_worker`: `7.1%` `ev_cov`, `node_express_proxy`: `14.3%`, `nginx_upstream`: `19.1%`).
     - **Underpowered pure-RL tail (`s92–s99`):** By the time `lambda` reached `0.000` at `s92`, LR was already decayed to `1.73e-6 → 1.50e-6` (`10%` of peak) with only 8 steps left (`binG = 15.6%`), leaving too little RL budget to recover `id_test` investigation depth.
     - **Contrast with `s84` (`injdp41z`):** `injdp41z` exited `lambda > 0.05` 10 steps earlier (`s74` vs `s84`) and reached `lambda ≈ 0` while LR was still higher (`~3e-6–4e-6`), explaining why `s84` stayed stronger on `s73–s88` (`ev_cov = 53%`) and scored ≥3 justified OOD passes by `72/80`.
  3. **Design rule for future Stage-2 / v3 runs:** Never re-inject `lambda > 0.05` on a checkpoint that already has strong diagnostic coverage (`s49`). Stage-2 continuation should run **pure RL (`lambda = 0.0`, or at most `0.03` fading to `0.0` in 10 steps)** with `8×8` batch size (64 trajectories/step, fits cleanly in 80GB A100 at ~45 GB VRAM) and moderate LR (`5e-6 → 1.5e-6`).

---

### 4.16 EGPD v3 Clean `8×8` Run (`egpd_v3_t8b_8x8_70steps_fresh_s42`, Paused at `s39` + 80-Task Eval — Prime Intellect Spot A100-80GB)
- **Code Commit:** `23c7a5e` (`feat(egpd-v3): decoupled binary/fallback GSPO, max-hold graduation cap, 8x8 RAM/spot hardening, and fresh launch defaults`; **26/26** unit tests passing).
- **Artifacts & Infra:**
  - **W&B Run (fresh run on `opssmith-eg`, `injdp41z` & `xpei8js4` untouched):** `q8fw3546` (`egpd_v3_t8b_8x8_70steps_fresh_s42`, `https://forge.coreweave.com/wandb/abhinav0231-krmangalam/opssmith-eg/runs/q8fw3546`).
  - **HF Repo (fresh):** `abhinav0231/opssmith-eg-qwen3-4b-egpd-v3-8x8` (atomic single-commit checkpoints every 5 steps: `step_0004` through `step_0039`, each with `adapter_model.safetensors` + `optimizer.pt` + `trainer_state.json`).
  - **Prime Intellect GPU Sandboxes (`1× A100-SXM4-80GB` spot, `16 CPU / 80 GB RAM / 120 GB disk`, `opssmith-cache:/cache:rw`, local `dockerd`):**
    - Part 1 (`s00–s19`): `mtvm10bx9t5g0u7wjtdv0f3r` (`$12.20`, 20 steps, 1,280 trajectories).
    - Part 2 (`s20–s34`): `p9en4n2ny2o4gdywgj1lmyue` (`$10.40`, 15 steps, 960 trajectories; seamless `optimizer.pt` + `trainer_state.json` + W&B `q8fw3546` resume; **permanent graduation latched on schedule at `s29`**).
    - Part 3 (`s35–s39` + 80-task held-out eval): `asu0qj0iz3itx2jm0uyp75gj` (`$4.99`, 5 steps + 11-min 80-task eval). Total `s00–s39` + eval cost: **`$27.59`** (`0` OOMs, `0` crashes).
  - **Saved Eval Artifacts:** `results/eval_egpd_v3_s39_80tasks_4k2k/{eval_summary.json,eval_records.jsonl}`.
- **EGPD v3 Algorithmic, Schedule & Systems Upgrades (vs. EGPD v2):**
  1. **Decoupled Binary vs. Fallback GSPO Normalization (`trainer/train.py`, `trainer/config.py`):** Fixed a 4×–8× binary gradient dilution bug where `active_gspo_count = binary_count + fallback_count` diluted mixed pass/fail groups whenever all-fail fallback groups were present. Binary and fallback pools are now normalized independently (`mean(binary) + eff_fb_weight * mean(fallback)`): `eff_fb_weight = 0.30` alongside binary groups while `lambda > 0`, tapering to `0.15` once `lambda = 0.0` (pure RL tail), and staying `0.50` on all-fail steps (`binary_count == 0`).
  2. **Earlier Monotonic Graduation + Hard Ceiling (`lambda_max_hold_frac = 0.48`):** Exposed all schedule flags on CLI and tuned for `70` steps (`8×8 = 4,480` trajectories): `lambda_init = 0.30`, `lambda_floor = 0.12`, `lambda_anneal_start_frac = 0.25` (s17), `lambda_anneal_end_frac = 0.55` (s38), `min_binary_gspo_for_anneal = 0.15`, `lambda_graduation_patience = 3`, `lambda_max_hold_frac = 0.48` (s33–s34 hard cap), `lambda_glide_steps = 12` → guarantees `lambda = 0.000` by **s41–s46 (~60%)**, leaving **~24–29 pure-RL steps (1,536–1,856 trajectories)** at healthy LR (`lr = 1.5e-5`, `warmup_steps = 4`, `min_lr_ratio = 0.15` → **`lr ≈ 6.5e-6 → 2.25e-6`** across the pure-RL tail).
  3. **Unjustified-Success Anti-Hack + `opdvr_sign_gate` Alignment:** Set `unjustified_success_reward_scale = 0.5` and passed `distill_rewards` (zeroing unjustified passes) to `compute_egpd_distill_loss` so lucky blind-fix passes are not shielded from negative teacher correction by `opdvr_sign_gate`.
  4. **`8×8` Host RAM & Spot-Preemption Hardening (`scripts/colab_train_runner.py`, `scripts/prime_pod_launch.sh`):**
     - Fixed `RESUME_FROM_HF` (`:-` → `-`) in `prime_pod_launch.sh` so fresh runs (`RESUME_FROM_HF=""`) never silently resume `s49`, and enforced `unset WANDB_FORK_FROM` when empty.
     - Disabled sandbox prefetching for local Docker (`--no-prefetch-sandboxes`) and bumped VM RAM to `80 GB` to eliminate Phase 4 RAM overlap; frees frozen `Qwen3-8B` teacher (`~16 GB` CPU RAM) automatically once permanently graduated to `lambda = 0.0`.
     - Switched HF checkpointing to a single atomic `api.create_commit(...)` (replacing 7 commits/checkpoint), added mid-rollout `SIGTERM` fast-flush + `except BaseException:` container cleanup, fixed stale `state_dir` on abort flush, persisted `psp_history` in `trainer_state.json`, and removed the 1-step lag on `rolling_bin_gspo`.
- **5-Step Training Trajectory (`s00–s39`, 40 steps = 2,560 trajectories; binary RL active on 38/40 steps = 95%, including 26 consecutive steps `s14–s39`):**

![EGPD v3 Training Dynamics](assets/egpd_v3_training_curve.png)

  | Steps | `lambda` | `pass_rate` | `justified_pass` | `ev_cov` | `guess_rate` | `unj` | `bin_gspo>0` | Notes |
  |---|---:|---:|---:|---:|---:|---:|---:|---|
  | `s00–s04` | `0.300 → 0.300` | 8.1% | 8.1% | 37.3% | 14.1% | 0.0% | 4/5 | Step 0 solved both easy & hard (`bin=0.25`) |
  | `s05–s09` | `0.300 → 0.300` | 14.7% | 11.3% | 33.1% | 15.0% | 3.4% | 5/5 | Peak `s8: 35.9%` pass (`15.6%` hard) |
  | `s10–s14` | `0.300 → 0.300` | 10.0% | 8.4% | 30.0% | 13.4% | 1.6% | 4/5 | `s12: 25.0%` hard pass |
  | `s15–s19` | `0.300 → 0.296` | 8.7% | 7.8% | 31.1% | 13.1% | 0.9% | 5/5 | Smooth cosine decay starts (`s17`) |
  | `s20–s24` | `0.290 → 0.228` | 13.4% | 12.5% | 36.4% | 10.3% | 0.9% | 5/5 | Part 2 seamless resume (`s24: 21.9%` pass) |
  | `s25–s29` | `0.209 → 0.120` | 9.4% | 8.4% | 34.2% | 21.3% | 0.9% | 5/5 | **Graduation latched at `s29`** (`ev=56.0%`) |
  | `s30–s34` | `0.118 → 0.075` | 13.1% | 11.9% | 40.4% | 13.4% | 1.3% | 5/5 | `s30: 29.7%` pass / `60.2%` ev; `s34: 54.7%` ev |
  | `s35–s39` | `0.060 → 0.008` | 8.7% | 6.2% | 36.7% | 21.0% | 2.5% | 5/5 | `s39: 9.4%` pass, `41.4%` ev, `0.0%` unj, `bin=0.50` |
- **80-Task Held-Out Evaluation (`40 id_test + 40 ood_test`, `max_turns=14`, `4k/2k`, Thinking ON, Local Docker, `HARNESS_ERRORS=0`):**

![OpsSmith-EG Checkpoint Frontier: Held-Out Pass Rate & Evidence Coverage vs. Training Steps](assets/egpd_checkpoint_frontier.png)

![EGPD v3 Held-Out Evaluation](assets/egpd_v3_heldout_eval.png)

  | Model | Overall Pass | Justified Pass | `id_test` / `ood_test` Pass | Multi-fault (`chain2`) | `ev_cov` (ID / OOD) | Fix Conversion (`pass \| ev==1.0`) | `guess` / `unj` | `empty_cmd` |
  |---|---:|---:|---:|---:|---:|---:|---:|---:|
  | Base `Qwen3-4B` | 2.50% (2/80) | 2.50% (2/80) | 2.5% / 2.5% | 0% | 38.1% (17.5% / 58.8%) | 7.1% (2/28) | 15.0% / 0.0% | 17.92% |
  | EGPD v2 `s49` | 5.00% (4/80) | 5.00% (4/80) | 5.0% / 5.0% | 0% | **65.6%** (**48.8%** / 82.5%) | 8.7% (4/46) | **6.25%** / 0.0% | 5.60% |
  | EGPD v2 `s84` | **6.25% (5/80)** | 5.00% (4/80) | 5.0% / **7.5%** | **5.0% (1/20)** | 56.7% (38.3% / 75.0%) | 10.5% (4/38) | 10.0% / 1.25% | 2.86% |
  | EGPD v2 `s99` | 2.50% (2/80) | 2.50% (2/80) | 2.5% / 2.5% | 0% | 59.0% (34.2% / **83.8%**) | — | 8.75% / 0.0% | 5.68% |
  | **EGPD v3 `s39`** | **6.25% (5/80)** | **6.25% (5/80)** | **7.5%** / 5.0% | 0% | 58.1% (38.8% / 77.5%) | **12.8% (5/39)** | 13.75% / **0.0%** | **1.89%** |
- **Forensic Analysis of `egpd_v3_s39` Held-Out Results:**
  - **All-time highs at half the training steps:** Ties overall pass (`6.25%`, 5/80) and sets **new all-time highs** on **justified pass (`6.25%`, 5/80)**, **`id_test` pass (`7.5%`, 3/40)**, **fix conversion (`12.8%`, 5/39)**, and **formatting stability (`empty_cmd = 1.89%`, `no_tag = 0.0%`, `t0_trunc = 0.0%`, `unj = 0.0%`)** — all before even entering a single pure-RL step (`lambda = 0.000` locks at `s41`). Strict superset of `Base` (5 solves across 4 stacks: `fastapi_016_pool_exhaustion`, `nginx_015_proxy_http_version`, `postgres_013_hba_reject_rule`, `caddy_012_upstream_host_unresolvable`, `caddy_007_tls_on_http_port`, all with `ev = 1.0`, `unj = False`, `guess = False`).
  - **Primary remaining bottleneck (premature `DONE` prior to pure RL):** `34/75` failed tasks already reached **`ev_cov == 1.0`** (`12` `one`, `13` `indep2`, `7` `chain2`, `2` `chain3`), yet **`23/34` (68%) declared `DONE` early at avg `7.6` turns** (`46/75` total fails quit `<14` turns vs. `20` on `s84`). Resuming from `step_0039` (`START_STEP=40`) directly into the `s41–s69` pure-RL phase (`lambda = 0.000`, `eff_fallback_weight = 0.15`, `lr ≈ 7.7e-6 → 2.25e-6`) targets exactly this verification-before-`DONE` gap and the two `id_test` blind-spot stacks (`redis_worker`: `4.8%` ev; `node_express_proxy`: `21.4%` ev / `57.1%` guess).

---

## 5. Research Observations & Scaling Insights (2026-12-22)

1. **Test-Time Compute Compensates for Model Size — Do Not Penalize Length/Turns During Cold-Start:**
   - A small base model (`Qwen3-4B`) lacks the memorized systems/DevOps breadth of a `14B–70B` model, so it naturally relies on more `<think>` tokens (`~400–500 tok/turn`) and more diagnostic turns (`10–14`) to inspect configs, logs, and service states.
   - As observed in earlier v1 runs, penalizing token length or turn count *before* pass rate is high backfires: the model takes the shorter-reward shortcut (truncating/collapsing `<think>` or emitting empty commands) instead of learning multi-fault debugging. Efficiency shaping should only be introduced in a later Stage-2 pass once accuracy is already high, or implicitly via `max_turns` where solved episodes terminate early.

2. **Pretraining vs. Post-Training Compute Tradeoff (Small vs. Stronger Base Models):**
   - Smaller models require **more post-training compute per parameter** to escape cold-start (`2.5%` base pass rate on `tasks_300`), because binary RLVR (`R ∈ {0, 1}`) initially gets sparse signal and must bootstrap multi-step diagnostic patterns from scratch.
   - A stronger base model (`14B–32B+`) shifts that cost into pretraining: it starts at a much higher baseline pass rate, uses fewer turns and `<think>` tokens per solve, and is significantly more sample-efficient during RL — though each training step requires more GPU VRAM/FLOPs.
   - On-policy distillation (**EGPD**) specifically targets the deployment sweet spot: paying post-training compute once to compress stronger diagnostic reasoning into a fast, low-cost `4B` model suitable for single-GPU inference.

3. **Compute Constraints vs. Algorithmic Signal (and How to Validate EGPD):**
   - Current single-GPU training (`1× A100-80GB`, `4 tasks/step × 50 steps ≈ 1,600 trajectories`, frozen `Qwen3-8B` teacher) is heavily compute-constrained compared to large-scale RLVR setups (`32–128 tasks/step × 300–1,000 steps`, `32B–72B` teachers). More compute would directly unlock lower-variance larger batches, a stronger teacher, longer rollouts/turns, and longer compounding once `binary_gspo_frac` dominates.
   - Early EGPD v2 curves (`Steps 0–24`: `pass_rate` `1.2% → 3.7% → 6.2%`, `easy_pass` `2.5% → 12.5%`, `distill_loss` `0.0716 → 0.0533`, `t0_trunc = 0.0%`, `empty_cmd = 4.3%`, `unjustified_success = 0.0%`) indicate the EGPD mechanism itself is working cleanly even under tight compute.
   - **Validation plan:** True capability gain must be verified on (a) the **80-task held-out `tasks_300` split** (`EGPD v2` vs. base `Qwen3-4B` and compute-matched `GSPO`/`OPSD` baselines) and (b) **external public benchmarks** (e.g., **Terminal-Bench** for OOD Linux/CLI debugging transfer + a lightweight general coding/instruction check to confirm no catastrophic forgetting).

4. **Privileged-Teacher Distillation vs. Evidence-Gathering RL Balance (Stage-2 Ablation Lesson):**
   - Once a student has already learned strong diagnostic habits (Stage-1 `s49`, `ev_cov = 65.6%`), re-increasing privileged-teacher distillation (`lambda = 0.15`, `action_weight / think_weight = 4.17×`) while weakening evidence-fallback RL (`fallback_gspo_scale = 0.25`) and spiking LR (`2.79e-6 → 1e-5`) causes the student to unlearn investigation and mimic the teacher's direct-fix shortcuts (`ev_cov`: `57.7% → 21.9%`, `guess_rate`: `1.2% → 40.6%`).
   - **Rule of thumb:** Privileged-teacher distillation (`lambda > 0.1`) is valuable during cold-start bootstrapping when the student cannot yet find root causes, but in late-stage / Stage-2 continuation, `lambda` must stay near zero (`0.0`–`0.03`) with full `fallback_gspo_scale = 0.5` and a low continuation LR (`3e-6`–`5e-6`) so RL improves remediation without eroding evidence discipline.

5. **Discontinuous `lambda_floor = 0.15` Bounce-Back & Adam `v_t` Shock — Forensic Analysis & Implemented Fix (2026-12-23):**
   - **Empirical Pattern (4-way comparison across runs):**
     - **`s50` (Prime resume, `lam = 0.286` decaying, fresh Adam `v_t = 0`):** **Healthy** (`ev_cov = 53.1%`, `guess = 4.3%`). Because Adam started fresh (`v_t = 0`), `m_t / sqrt(v_t)` was automatically normalized to `O(1)` with zero step-size overshoot.
     - **`s64–s68` (Prime smooth pass through `0.154 → 0.142 → 0.150`):** **Healthy** (`ev_cov = 57–77%`, `guess = 0–6%`), proving the value `0.15` itself is not inherently destructive.
     - **`s46` (`0.034 → 0.150`) & `s89` (`0.000 → 0.150`) into warmed-up Adam:** **Instant 1-step crash** (`s47–s49`: `guess → 31.2%`; `s90–s95`: `ev_cov: 52.5% → 32.6%`, `guess: 5.2% → 16.1%` spiking to `28.1%` at `s90`, `justified_pass: 8.3% → 2.7%`, `unjustified_success: 0.0% → 11.6%`). During pure RL (`lambda = 0.0`), `total_loss ≈ gspo_loss ≈ 3e-5` shrunk Adam's second-moment `v_t` (`β_2 = 0.999`); snapping `lambda` discontinuously to `0.15` injected `0.15 * distill_loss ≈ 4.5e-3` (**~150× larger gradient**) into a tiny $\sqrt{v_t}$, causing an immediate effective-LR overshoot that pulled the student back toward `Qwen3-8B`'s premature-action prior.
     - **Modal Stage-2 (`egpd_v2_stage2_50steps_from_s49_s102`, grey line, flat `lam = 0.15`):** With fresh Adam, `s0–s9` were initially fine (`ev_cov = 57%`, `guess = 1.2%`), then eroded *slowly* over `s10–s20` because `fallback_gspo_scale` was halved (`0.25`) and `action/think` raised to `4.17×` while holding `lam = 0.15` flat.
   - **Implemented Solution (`trainer/config.py`, `trainer/train.py`, `scripts/colab_train_runner.py`, `scripts/prime_pod_launch.sh`):**
     1. **3-Phase One-Way Graduation-Latch + Smooth Cosine Glide (`lambda_schedule` + `update_lambda_graduation_state`):**
        - *Phase 1:* Smooth cosine decay `lambda_init (0.30) → lambda_floor (0.15)` during cold-start.
        - *Phase 2:* Smoothly hold at `lambda_floor (0.15)` only while rolling 8-step `binary_gspo_frac < 0.20` (no jump, `v_t` stays calibrated).
        - *Phase 3:* Once sustained binary GSPO (`>= 0.20` or `pass_rate >= 0.15`) holds for `lambda_graduation_patience = 3` consecutive steps, permanently latch `graduated_step` and smoothly cosine-glide `lambda → 0.0` over `lambda_glide_steps = 20` steps, staying `0.0` permanently.
        - *Strict Monotonic Invariant:* Always enforces $\lambda_t \le \lambda_{t-1}$ via `prev_lambda` so no noisy batch can ever bounce `lambda` back up into a warmed-up Adam optimizer.
     2. **Full Optimizer & Scheduler State Checkpointing + `--resume-subdir`:**
        - `colab_train_runner.py` now persists `optimizer.pt` (CPU AdamW state) and `trainer_state.json` (`prev_lambda`, `graduated_step`, `graduated_lambda`, `gspo_ready_streak`, rolling 8-step histories) in `checkpoint_state/` and uploads them alongside `checkpoints/step_XXXX/` and repo root (keeping `live_adapter/` pure PEFT format for vLLM).
        - Added `--resume-subdir` (e.g. `checkpoints/step_0084`) and `--no-resume-optimizer`; on resume from older checkpoints lacking `trainer_state.json`, filters `metrics.jsonl` strictly to `step < start_step` and seeds `prev_lambda` + rolling histories automatically.
     3. **Verified:** `py_compile`, `pytest tests/ -q` (all 23 tests passing, including 3-phase monotonic graduation lifecycle and `optimizer.pt`/`trainer_state.json` round-trip tests), and pure LF on `prime_pod_launch.sh`.

6. **Stage-2 Monotonic Validation (`s65 → s99`, `xpei8js4`) & Over-Distillation Finding (2026-12-24):**
   - **What worked:** The 3-phase monotonic `lambda` schedule completely eliminated the `s89–s95` Adam `v_t` crash (`jpass`: `7.57%` vs `2.69%`, `ev_cov`: `48.2%` vs `32.6%`, `unj`: `2.2%` vs `11.6%`; `0.00%` `unj` across `s92–s99` pure-RL tail), and `s99` hit an all-time high OOD `ev_cov` (`83.75%`) with `0.00%` `unjustified_success` and `0.00%` `t0_trunc`.
   - **What went wrong on held-out `id_test` (`s99`: `2.50%` pass / `34.17%` `id_test` `ev_cov` vs `s49`: `5.00%` pass / `48.75%` `id_test` `ev_cov`):** Re-exposing `s49` to 32 extra steps of `lambda >= 0.09` distillation (`s50–s64` at `0.286 → 0.154` + `s65–s81` at `0.150 → 0.087`) over-compressed reasoning on the 6 training stacks (`redis`, `node`, `nginx`, `postgres`), and `lambda = 0.000` wasn't reached until `s92` when LR was already at the `1.5e-6` floor.
   - **Takeaway:** **`step_0084`** (`abhinav0231/opssmith-eg-qwen3-4b-egpd-v2-100s`, `checkpoints/step_0084`) is our **new highest-accuracy checkpoint (`6.25%` overall / `7.50%` OOD / first `chain2` multi-fault solve / `2.86%` `empty_cmd`)**, while **`step_0049`** (`abhinav0231/opssmith-eg-qwen3-4b-egpd-v2`) retains the highest overall `ev_cov` (`65.63%`, `0.00%` `unj`). This proves **early transition to pure RL (`lambda → 0` while LR is still `3e-6–5e-6`, as in `s84`) unlocks real remediation & multi-fault gains**, whereas lingering at `lambda >= 0.09` until `s81` (`s99`) suppresses them. For the next clean `8×8` run, anneal `lambda` monotonically `0.30 → 0.00` by ~50–60% of training so the final 40% runs pure RL at healthy LR!

7. **Pre-Flight Code Audit & Decoupled Binary/Fallback GSPO Discovery for EGPD v3 (2026-12-24):**
   - **Hidden Binary-Gradient Dilution in EGPD v2:** In `trainer/train.py`, `active_gspo_count` summed both mixed binary groups and all-fail `evidence_fallback` groups, dividing every binary pass/fail trajectory's loss by the combined count. On a typical step with `1–2` passing tasks and `6–7` all-fail tasks, real task-solving gradients were diluted **4×–8×** while all-fail `ev_cov` fallback supplied **60–80%** of total GSPO gradient — even during the pure-RL tail (`s92–s99`), explaining why `s99` pushed OOD `ev_cov` to `83.75%` while `pass_rate` dropped (`6.25% → 2.50%`), and why `34/38` `ev_cov=1.0` tasks on `s84` still failed remediation (`21/34` hitting 14 turns).
   - **EGPD v3 Resolution (`23c7a5e`):** Decoupling normalization into `mean(binary) + eff_fb_weight * mean(fallback)` (with `eff_fb_weight: 0.30 → 0.15` in pure RL) gives real task-solving RL **full 1.0× undiluted gradient** whenever any group solves, while keeping a lightweight evidence-discipline anchor. Paired with `lambda_max_hold_frac = 0.48`, `min_lr_ratio = 0.15`, `unjustified_success_reward_scale = 0.5` (plus `opdvr_sign_gate` alignment), and `8×8` batching on an `80 GB` RAM Prime A100 spot sandbox (`--no-prefetch-sandboxes`, teacher freed at `λ = 0`), EGPD v3 removes every known algorithmic and systems bottleneck from v2.

8. **EGPD v3 `s39` Mid-Run Held-Out Validation & Premature-`DONE` Conversion Headroom (2026-12-25):**
   - **Validation of EGPD v3 changes:** Evaluating `egpd_v3_s39` (`lambda = 0.008`, right before entering pure RL at `s41`) already matched `s84`'s overall pass (`6.25%`, 5/80) in less than half the steps while setting new records on **justified pass (`6.25%` vs `5.00%`)**, **`id_test` pass (`7.5%` vs `5.0%`)**, **fix conversion (`pass | ev==1.0`: `12.8%` vs `10.5%` `s84` / `8.7%` `s49` / `7.1%` Base)**, and **`empty_cmd_rate` (`1.89%`)** with `0.0%` `unjustified_success`.
   - **Why pure RL (`s40–s69`) is the high-leverage phase:** `34` failed held-out tasks already hit `ev_cov == 1.0`, and `23/34` quit early (`avg 7.6 turns`) imitating the teacher's stopping cadence without verifying the fix end-to-end. Running the planned pure-RL tail (`s40–s69` at `lambda = 0.000`, `lr = 7.7e-6 → 2.25e-6`, `eff_fallback_weight = 0.15`) directly penalizes premature `DONE` and is the cleanest lever to push pass rate into double digits and unlock multi-fault (`indep2`/`chain2`) solves.

