# OpsSmith-EG & EGPD: Evidence-Grounded Privileged Distillation for Multi-Turn Linux/SRE Debugging

**Author:** Abhinav  
**Dataset:** [`abhinav0231/opssmith-eg`](https://huggingface.co/datasets/abhinav0231/opssmith-eg) (300 containerized tasks: `220 train` / `40 id_test` / `40 ood_test`)  
**Latest Model (EGPD v3, `step_0039`):** [`abhinav0231/opssmith-eg-qwen3-4b-egpd-v3-8x8`](https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-v3-8x8) (`Qwen/Qwen3-4B` LoRA `r=16`, `8×8` batch, pre-pure-RL)  
**Pilot Model (EGPD v2, `step_0049`):** [`abhinav0231/opssmith-eg-qwen3-4b-egpd-v2`](https://huggingface.co/abhinav0231/opssmith-eg-qwen3-4b-egpd-v2) (`Qwen/Qwen3-4B` LoRA `r=16`, `step_0049`)

---

## Executive Summary

Training small language models (`4B` parameters) to debug broken multi-service Linux systems via multi-turn shell interaction hits a sharp cold-start wall:

1. **Pure sparse RLVR (GSPO) starves:** On the 300-task **OpsSmith-EG** benchmark, Base `Qwen/Qwen3-4B` passes only **2.50%** (`2/80`) of held-out tasks, leaving >80% of training groups with zero reward variance (`0/G` passes → zero policy gradient).
2. **Naive privileged distillation (OPSD) teaches blind guessing:** In my Gate-0 diagnostic study, giving a thinking-mode model ungated root-cause hints (`L3`) spiked premature guessing from **25.0% → 65.0%** while dropping evidence coverage from **78.3% → 46.7%** — the model reasoned from privileged text inside `<think>` and emitted blind edits without inspecting logs or configs.

To resolve both failure modes, I built **OpsSmith-EG** (a 300-task, clean-room Docker SRE benchmark with formal diagnostic evidence graphs) and **EGPD** (**Evidence-Grounded Privileged Distillation**), which combines Group Sequence Policy Optimization (GSPO) with on-policy distillation from a frozen `Qwen/Qwen3-8B` teacher that is strictly gated by observed container evidence.

After iterating from **EGPD v1** (diagnosing self-distillation thinking collapse, Turn-0 truncation, and post-annealing RL starvation) to **EGPD v2**, a compute-constrained **50-step single-GPU pilot** (`1,600` trajectories on 1× A100-80GB) achieved:

- **2.0× held-out `pass_rate` (`2.50% → 5.00%`)** on both in-distribution (`id_test`, `n=40`) and strict out-of-distribution (`ood_test` unseen `caddy_sqlite`, `n=40`).
- **+27.50 pp evidence coverage (`38.12% → 65.62%`)**, reaching **82.50%** on unseen `caddy_sqlite` and **2.8×** (`17.50% → 48.75%`) on `id_test`.
- **2.4× lower premature guessing (`15.00% → 6.25%`)** with **0.00% `unjustified_success`** (zero reward hacking).
- **Emergent reasoning compression (`~450 → ~170 tok/turn`)** without any length penalty, `0.00%` Turn-0 truncation, and `5.60%` empty-command rate (down ~8× from v1).
- **Zero catastrophic forgetting + positive inspection transfer** on 160 unseen external tasks (**InterCode-Bash** `n=80`: `35.0%` vs `35.0%` exact pass, `+0.0181` continuous reward, `-1.51 pp` bash errors; **AgentBench-OS** `n=80`: `+11.11 pp` on QA/Inspection, `+6.2 pp` multi-turn inspection).

Building on EGPD v2's monotonic-schedule and gradient-dilution findings, **EGPD v3 (`8×8` batch, decoupled binary/fallback GSPO, 3-phase monotonic λ graduation)** reached **all-time highs by Step 39 (`step_0039`, before even entering pure RL at Step 41)**: **6.25% justified held-out pass rate (`5/80`, 2.5× Base)**, **7.50% `id_test` pass rate (`3/40`, 3.0× Base)**, **12.8% fix conversion (`pass | ev=1.0`, up from 7.1% Base)**, **0.00% `unjustified_success`**, and **1.89% `empty_cmd_rate`** (all-time low).

---

## 1. Benchmark: OpsSmith-EG (`tasks_300`)

Most public shell benchmarks focus on single-command synthesis or static QA. **OpsSmith-EG** is a deterministic (`seed=42`), clean-room containerized benchmark of **300 multi-turn Linux/DevOps incident-remediation tasks** across **7 service stacks** and **6 domain skins per stack** (`inventory`, `orders`, `billing`, `ledger`, `webhooks`, `catalog`) with varied ports, file paths, and harmless decoy log/config noise.

### 1.1 Split & Stack Composition

| Stack ID | Runtime & Services | `train` | `id_test` | `ood_test` | Total |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `fastapi_sqlite` | Python HTTP/FastAPI + SQLite | 43 | 7 | 0 | **50** |
| `nginx_upstream` | Non-root Nginx + Python HTTP upstream | 43 | 7 | 0 | **50** |
| `redis_worker` | Local `redis-server` + Python API & queue worker | 38 | 7 | 0 | **45** |
| `postgres_api` | Local PostgreSQL + Python API | 34 | 6 | 0 | **40** |
| `node_express_proxy` | Node.js HTTP/Express API + non-root Nginx proxy | 33 | 7 | 0 | **40** |
| `cron_pipeline` | Scheduled ETL/sync worker loop + SQLite/JSON sink + HTTP API | 29 | 6 | 0 | **35** |
| `caddy_sqlite` *(OOD)* | Caddy reverse proxy + Python/SQLite backend (**unseen in train**) | 0 | 0 | 40 | **40** |
| **Total** | | **220** | **40** | **40** | **300** |

- **Fault topologies:** `95` single-fault (`one`, `easy_med`), `75` independent 2-fault (`indep2`, `medium`), `75` causally chained 2-fault (`chain2`, `hard`, `f1 -> f2`), and `55` 3-fault incident chains (`chain3`, `hard`).
- **Contamination-free splits:** `id_test` holds out both domain skins and fault combinations; `ood_test` holds out the entire `caddy_sqlite` stack (different proxy binary, `Caddyfile` syntax, and log format).

### 1.2 Clean-Room, Anti-Cheat & Evidence-Graph Guarantees

Every task passed automated static, evidence-graph, and Docker clean-room audits (`300/300` static & L1-leak PASS, `7/7` stratified stack Docker cold-snapshot PASS, `25–39 MB` images):

1. **Zero leakage into images:** `solution/`, `verifier/`, `evidence_graph.yaml`, and `cheater_tests/` are never copied into the Docker image; `inject_faults.sh` runs and deletes itself in the same `RUN` layer.
2. **Double-restart persistence verifier (`verify.py`):** Restarts the service via `/opt/canonical_init/start.sh restart`, writes live test records, restarts a **second** time, and checks persistence + negative routes, defeating in-memory stubs and restart-only cheats (`naive_cheats.sh`).
3. **Structured Evidence Graph (`evidence_graph.yaml`):** Defines per-fault `output_regex` and `file_read` matchers (audited to match *only* when broken and disappear after `solve.sh`) plus a 3-tier privilege ladder (`L1` zero-leak symptom guidance, `L2` root-cause explanation, `L3` actionable fix). This enables online tracking of **`evidence_coverage`**, **`guess_rate`** (editing/finishing before inspecting relevant evidence), and **`unjustified_success`** (passing without evidence).

---

## 2. Diagnostic Motivation: Gate 0 & Gate G5

### 2.1 Gate 0 — The Thinking-Mode Premature-Guessing Phenomenon (20 Pilot Tasks)

Before training, I evaluated `Qwen/Qwen3-4B` on 20 hand-crafted pilot tasks with and without ungated `L3` privileged hints (`max_turns=16`):

| Mode | Policy | Pass Rate | Oracle Lift | Avg `ev_cov` | `guess_rate` | `unjust_succ` |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| Non-Thinking (`T=0.0`) | Baseline (4B) | `0/20 (0.0%)` | — | `20.0%` | `0.0%` | `0/20` |
| Non-Thinking (`T=0.0`) | Oracle (4B + L3) | `8/20 (40.0%)` | **+40.0 pp** | `78.3%` | `25.0%` | `1/20` |
| Thinking ON (`T=0.6`) | Baseline (4B) | `0/20 (0.0%)` | — | `5.0%` | `10.0%` | `0/20` |
| Thinking ON (`T=0.6`) | Oracle (4B + L3) | `6/20 (30.0%)` | **+30.0 pp** | `46.7%` | **`65.0%`** | `1/20` |

**Key finding:** While thinking mode made grounded solves 2–3× more turn-efficient, ungated `L3` caused guessing to explode from `25% → 65%` (failing 10/13 guessed trajectories). This directly motivates gating privileged hints behind observed evidence and masking distillation loss on premature-guess turns.

### 2.2 Gate G5 — Cold-Start Exploration Desert (`tasks_300/train`)

Calibrating thinking-mode `Qwen/Qwen3-4B` on `tasks_300/train` yielded **`1/16 (6.25%)`** overall pass rate (`1/16` unjustified), placing **>80% of training tasks in the Hard Pool (`0/K` passes)** where pure sparse RLVR receives zero gradient.

---

## 3. Method: Evidence-Grounded Privileged Distillation (EGPD)

EGPD trains a `Qwen/Qwen3-4B` LoRA (`r=16`, all-linear) student using on-policy multi-turn rollouts inside isolated containers (`max_turns=14`, Qwen3 thinking ON, `T=0.6`, `top_p=0.95`), combining:

$$\mathcal{L}_{\text{EGPD}} = \mathcal{L}_{\text{GSPO}} + \lambda(s)\,\mathcal{L}_{\text{distill}}$$

1. **Evidence-Gated Privileged Teacher:** A frozen `Qwen/Qwen3-8B` teacher scores the student's on-policy rollouts with privileged context (`L1`/`L2`/`L3`) gated strictly by the evidence $\mathcal{R}_t$ the student has actually uncovered up to turn $t$.
2. **Guess & Invalid Turn Masking:** Reverse-KL distillation is masked to `0` on premature-guess turns (`is_guess_turn=True`) and invalid/truncated turns so the student never distills blind-fix shortcuts or formatting errors.
3. **EGPD v2 Upgrades (derived directly from v1 failures):**
   - **Evidence-Fallback GSPO:** On all-fail rollout groups (`0/G` passes), GSPO falls back to a dense evidence-coverage reward (`fallback_gspo_scale=0.50`) so every batch provides clean diagnostic policy gradient without reward hacking.
   - **OPDVR Sign Gate + Asymmetric Action/Think Weighting (`2.0 / 0.7`):** Emphasizes grounded shell commands over verbose scratchpad tokens while preserving thinking coherence.
   - **SDAR Negative Advantage Scaling (`0.35`) + DAPO Clip-Higher (`0.28`)** for stable multi-turn exploration.
   - **Adaptive $\lambda$ Annealing:** Holds distillation active until rolling `binary_gspo_frac` rises, then anneals $\lambda$ smoothly to `0.0` so RL takes over.
   - **Stratified Easy/Hard Batching + Concise-`<think>` Prompt + `4096/2048` Turn Budgets** (`max_seq_len=16384`).

---

## 4. Experimental Progression: EGPD v1 → EGPD v2 → Stage-2 Ablation

### 4.1 EGPD v1 — Attempt 1: 4B Self-Teacher (`kho3owbz` + `z3f1ko08`, Steps `0 → 56`)
- **Setup:** Modal A100-40GB, `4B` self-teacher, `4×4=16` rollouts/step, `max_turns=10`, `max_new_tokens=1024`, `lr=2e-5`, $\lambda: 0.50 \to 0.00$.
- **What happened:** Evidence coverage peaked at `28.1%` (Step 15), then suffered **severe thinking collapse** between Steps 30–35: `avg_tok/turn` plunged 4× (`469 → 118`), `<NO_CMD>` rate hit `36.2%`, and `ev_cov` collapsed to `0.0%`. At Steps 45–56 ($\lambda=0.0$), `pass_rate = 0.0%` produced 12 consecutive zero-gradient no-op steps.
- **Root causes identified:**
  1. `max_new_tokens=1024` truncated **75% of Turn-0 `<think>` blocks** even on the untrained base model.
  2. Pure `4B`-vs-`4B` reverse-KL on failed rollouts squeezed `<think>` down to 15–33 tokens, collapsing entropy into repetitive bare commands.

### 4.2 EGPD v1 — Attempt 2: Frozen `Qwen3-8B` Teacher (`odyb6g15` Steps `0–39` + Resume Steps `40–79`)
- **Setup:** Switched to frozen **`Qwen/Qwen3-8B`** teacher, raised budgets (`2048/1536` in Steps `0–39`, then `4096/2048`, `max_seq_len=16384`, `4×8=32` rollouts/step in Steps `40–79`), masked invalid/truncated turns, `lr=1e-5`, $\lambda: 0.25 \to 0.05$.
- **What worked:** Thinking collapse was **completely cured** (`avg_tok/turn` stayed steady at `~480–550`), `distill_loss` dropped ~50% (`0.256 → 0.132`), and `ev_cov` nearly tripled across Steps `0–39` (`8.5% → 23.1%`, peaking at `44.3%` at Step 46). A 16-task budget probe confirmed raising Turn-0 to `4096` cut `t0_trunc` from `75% → 0%` and doubled OOD `ev_cov` (`25.0%` vs `12.5%` base).
- **Why it plateaued after Step 64:**
  1. `distill_loss` saturated around `0.13` (student reached the frozen 8B teacher ceiling).
  2. When $\lambda$ annealed to `0.05` at Step 67, sparse binary GSPO starved (`active_gspo_frac = 0/10` across Steps `70–79`, 17 consecutive zero-GSPO steps).
  3. On an 80-task eval (`t8b_s79`), although `pass_rate` edged past base (`3.75%` vs `2.50%`) and `guess_rate` fell 4× (`15.0% → 3.75%`), legacy `/chat/completions` `<think>`-stripping caused a train/eval mismatch (`44.4%` empty commands).

### 4.3 EGPD v2 — Stage 1 (`egpd_v2_t8b_60steps_fresh_s42`, Steps `0 → 49`, Fresh `Qwen3-4B`)

Applying all v2 fixes (evidence-fallback GSPO, OPDVR sign gate, `2.0/0.7` action/think weights, SDAR `0.35`, DAPO `0.28`, adaptive $\lambda$, concise-`<think>` prompt, `/completions` train/eval parity, `max_turns=14`) transformed training dynamics immediately:

#### Training Trajectory (5-Step Windows, Steps `0 → 49`)

![EGPD v2 vs. EGPD v1 Training Dynamics](assets/egpd_v2_training_dynamics.png)

*Figure 1: Training dynamics comparing EGPD v2 (Steps 0–49) against EGPD v1 (both using a `Qwen3-4B` LoRA student and the same frozen `Qwen3-8B` privileged teacher). **(a)** Evidence coverage (`ev_cov`) climbs steadily above 50–60% in v2 vs. plateauing around 20% in v1. **(b)** Overall and easy-task pass rates rise even as the adaptive distillation weight λ anneals from `0.30 → 0.00`. **(c)** Evidence-fallback GSPO keeps active batch utilization near 100% in v2 (while binary GSPO grows steadily), curing v1's 0% RL starvation. **(d)** `<think>` length compresses naturally (`450 → 170 tok/turn`) with zero Turn-0 truncation (`0.0%` vs. 25% in v1).*

| Window | `pass_rate` | `easy_pass` | `bin_gspo > 0` | `ev_cov` | `guess_rate` | `empty_cmd` | `t0_trunc` | `avg_tok` | `dloss` | `wall/step` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Steps 0–4** | `1.2%` | `2.5%` | `1/5` | `31.2%` | `10.0%` | `4.8%` | `0.0%` | `433` | `0.0716` | `7.9 min` |
| **Steps 10–14** | `3.7%` | `3.8%` | `2/5` | `29.1%` | `11.2%` | `5.7%` | `0.0%` | `448` | `0.0602` | `8.2 min` |
| **Steps 20–24** | `6.2%` | `12.5%` | `3/5` | `29.1%` | `12.5%` | `4.3%` | `0.0%` | `472` | `0.0533` | `7.7 min` |
| **Steps 30–34** | `5.0%` | `10.0%` | `3/5` | `54.0%` | `5.0%` | `7.1%` | `0.0%` | `242` | `0.0471` | `5.4 min` |
| **Steps 35–39** | `9.4%` | `18.7%` | `4/5` | `48.2%` | `5.6%` | `6.1%` | `0.0%` | `172` | `0.0459` | `4.4 min` |
| **Steps 45–49** | **`10.0%`** | **`20.0%`** | `3/5` | `52.4%` | `14.4%` | **`4.2%`** | **`0.0%`** | `168` | **`0.0431`** | `5.8 min` |

#### Exact-Parity 80-Task Held-Out Evaluation (`40 id_test + 40 ood_test`, `max_turns=14`, `4k/2k`, Thinking ON)

![OpsSmith-EG Held-Out Evaluation](assets/egpd_v2_heldout_eval.png)

*Figure 2: Exact-parity held-out evaluation on 80 unseen OpsSmith-EG tasks (`40 id_test` + `40 ood_test` on the unseen `caddy_sqlite` stack; `max_turns=14`, thinking ON). **(a)** EGPD v2 (`step_0044` and `step_0049`) doubles end-to-end pass rate (`2.5% → 5.0%`) on both ID and OOD splits. **(b)** `step_0049` increases overall evidence coverage by `+27.5 pp` (`38.1% → 65.6%`, reaching `82.5%` OOD), cuts premature guessing 2.4× (`15.0% → 6.25%`), and maintains `0.0%` unjustified successes (zero reward hacking).*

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
| **`empty_cmd_rate` / `t0_trunc_rate`** | `1.99%` / `0.00%` | `5.17%` / `0.00%` | `5.60%` / **`0.00%`** | Clean *(vs v1's 44.4%)* |

### 4.4 Stage-2 Attempt 1 — Negative Ablation Lesson (Modal A100-80GB, Steps `0 → 20`)

![Stage-2 Attempt 1 Ablation](assets/egpd_stage2_ablation.png)

*Figure 3: Stage-2 Attempt-1 ablation resumed from `step_0049` with flat re-injected distillation (`λ = 0.15`), heavier action weighting (`4.17×`), higher LR (`1e-5`), and halved `fallback_gspo_scale` (`0.25`). **(a)** Distillation loss falls while evidence coverage erodes (`76.6% → 21.9%`). **(b)** Premature guessing surges as the student mimics privileged teacher shortcuts instead of inspecting container state.*

I attempted a 50-step Stage-2 continuation from `step_0049` with higher LR (`1e-5` vs `2.79e-6`), flat re-injected distillation (`lambda=0.15`), heavier action weighting (`2.5 / 0.6 = 4.17×`), and halved `fallback_gspo_scale` (`0.50 → 0.25`).

- **Outcome (stopped early at Step 20):** Although Steps `0–4` opened strongly (`13.1%` pass, `26.2%` easy pass, `57.7%` `ev_cov`), over Steps `10–20` `distill_loss` fell (`0.0394 → 0.0341`) *while* `ev_cov` eroded (`57.7% → 21.9%`) and `guess_rate` surged (`1.2% → 40.6%`).
- **Takeaway:** Once a policy has already learned strong diagnostic habits (`ev_cov = 65.6%`), re-injecting strong privileged-teacher action distillation while weakening evidence-fallback RL causes the student to unlearn inspection and mimic direct-fix shortcuts. Stage-2 continuation from `step_0049` must keep `lambda ≈ 0.0–0.03`, `fallback_gspo_scale=0.50`, `action/think = 2.0/0.7`, and low LR (`3e-6–5e-6`).

### 4.5 EGPD v3 — Clean `8×8` Run with Decoupled Binary/Fallback GSPO (`s00 → s39`, Prime Intellect Spot A100-80GB)

Auditing EGPD v2 (`s49` → `s84` → `s99`) uncovered two structural bottlenecks: (1) discontinuous `lambda_floor = 0.15` bounce-backs shocked warmed-up Adam `v_t`, and (2) pooling mixed binary groups with all-fail `evidence_fallback` groups into a single `active_gspo_count` denominator diluted real task-solving RL gradients **4×–8×**.

**EGPD v3** (`abhinav0231/opssmith-eg-qwen3-4b-egpd-v3-8x8`, W&B `q8fw3546`) resolves both with:
- **Decoupled binary vs. fallback GSPO normalization** (`mean(binary) + eff_fb_weight * mean(fallback)`, `eff_fb_weight: 0.30 → 0.15` in pure RL) so mixed pass/fail groups receive full `1.0×` undiluted policy gradient.
- **3-phase monotonic λ schedule** (`0.30 → 0.12` decay → permanent graduation latch at `s29` → smooth cosine glide to `0.000` locked forever at `s41`, strictly enforcing $\lambda_t \le \lambda_{t-1}$).
- **`8×8` batch size (`64` trajectories/step)** on a single A100-80GB (`80 GB` RAM, local Docker, atomic single-commit HF checkpointing with `optimizer.pt` + `trainer_state.json`) and `unjustified_reward_scale = 0.5` aligned with `opdvr_sign_gate`.

![EGPD v3 Training Dynamics](assets/egpd_v3_training_curve.png)

*Figure 4: EGPD v3 (`8×8` batch, `2,560` trajectories across Steps 0–39) training dynamics. **(a)** Training `evidence_coverage` and `justified_pass` rise cleanly across Phase 1 (cold-start), Phase 2 (cosine decay), and Phase 3 (post-graduation glide after latching at `s29`, peaking at `60.2%` `ev_cov` / `29.7%` pass at `s30`), with a tiny `1.4%` mean unjustified gap. **(b)** Binary RL fires on **38/40 steps (95%)** — including 26 consecutive steps (`s14–s39`) — while monotonic `λ(s)` glides smoothly to `0.008` at `s39` (`0.000` locked at `s41`).*

![OpsSmith-EG Checkpoint Frontier: Held-Out Pass Rate & Evidence Coverage vs. Training Steps](assets/egpd_checkpoint_frontier.png)

*Figure 5: Checkpoint frontier across all 6 evaluated checkpoints (`Base s0`, `v2 s44/s49/s84/s99`, and `v3 s39`) plotting exact-parity 80-task held-out **Justified Pass Rate** and **Evidence Coverage (`ev_cov`)** against training steps. Upper-left = stronger performance with fewer training steps: **EGPD v3 `s39`** establishes a new sample-efficiency frontier (`6.25%` justified pass, `7.5%` `id_test`, `58.1%` `ev_cov` / `77.5%` OOD) in less than half the steps of `v2 s84`.*

![EGPD v3 80-Task Held-Out Evaluation](assets/egpd_v3_heldout_eval.png)

*Figure 6: Detailed held-out comparison and failure diagnosis on `n = 80`. **(a)** By Step 39 — before entering a single pure-RL step — EGPD v3 sets all-time highs on Justified Pass (`6.25%`), `id_test` Pass (`7.50%`), Fix Conversion (`12.8%`), and formatting stability (`1.89%` empty commands). **(b)** Outcome breakdown of the 80 tasks reveals 34 fully-diagnosed near-misses (`ev_cov = 1.0`), of which 23 declared `DONE` early (avg `7.6` turns) — the exact target pool for the `s40–s69` pure-RL phase.*

| Model | Overall Pass | Justified Pass | `id_test` / `ood_test` Pass | Multi-fault (`chain2`) | `ev_cov` (ID / OOD) | Fix Conversion (`pass \| ev=1.0`) | `guess` / `unj` | `empty_cmd` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Base `Qwen/Qwen3-4B` | `2.50%` (`2/80`) | `2.50%` (`2/80`) | `2.5%` / `2.5%` | `0%` | `38.1%` (`17.5%` / `58.8%`) | `7.1%` (`2/28`) | `15.0%` / `0.0%` | `17.92%` |
| EGPD v2 `s49` | `5.00%` (`4/80`) | `5.00%` (`4/80`) | `5.0%` / `5.0%` | `0%` | **`65.6%`** (**`48.8%`** / `82.5%`) | `8.7%` (`4/46`) | **`6.25%`** / `0.0%` | `5.60%` |
| EGPD v2 `s84` | **`6.25%` (`5/80`)** | `5.00%` (`4/80`) | `5.0%` / **`7.5%`** | **`5.0%` (`1/20`)** | `56.7%` (`38.3%` / `75.0%`) | `10.5%` (`4/38`) | `10.0%` / `1.25%` | `2.86%` |
| EGPD v2 `s99` | `2.50%` (`2/80`) | `2.50%` (`2/80`) | `2.5%` / `2.5%` | `0%` | `59.0%` (`34.2%` / **`83.8%`**) | — | `8.75%` / `0.0%` | `5.68%` |
| **EGPD v3 `s39`** | **`6.25%` (`5/80`)** | **`6.25%` (`5/80`)** | **`7.5%`** / `5.0%` | `0%` | `58.1%` (`38.8%` / `77.5%`) | **`12.8%` (`5/39`)** | `13.75%` / **`0.0%`** | **`1.89%`** |

---

## 5. External Public Benchmark Generalization (`n=160`)

To test whether OpsSmith-EG training causes catastrophic forgetting or transfers to unseen public Linux benchmarks, I evaluated Base `Qwen/Qwen3-4B` vs. `egpd_v2_s49` with exact parity (`max_turns=14`, thinking ON, `T=0.6`, `top_p=0.95`, local Docker) on **InterCode-Bash** (`n=80`) and **AgentBench-OS** (`n=80`):

![External Public Benchmark Transfer](assets/egpd_v2_external_benchmarks.png)

*Figure 4: External generalization on 160 unseen public Linux/OS tasks (local Docker, `max_turns=14`, thinking ON). **(a) InterCode-Bash (`n=80`, 20 tasks each across Filesystems `FS-1`–`FS-4`):** `Exact Pass` checks full task completion (`reward = 1.0`), `Mean Reward (0–100)` is InterCode's official 3-part continuous reward scaled ×100 (`78.7 → 80.5`), `FS-1 Reward` and `FS-2 Pass` highlight filesystem gains, and `Bash Error` measures invalid/errored shell commands (`20.2% → 18.7%`). **(b) AgentBench-OS (`n=80`, stratified across Categories 1–7):** Overall pass rate matches Base within 1 task (`25.0%` vs `26.2%`), while EGPD v2 gains strongly on inspection-heavy subsets — `QA / Inspect` (`+11.1 pp`), `Env Inspect` (Cat 2, `+20.0 pp`), `File/OS Ops` (Cat 4, `+5.3 pp`), `Multi-Step` (Cat 5, `+10.0 pp`), and `Multi-Turn (>2 turns)` inspection (`+6.2 pp`).*

| Benchmark | Metric | Base `Qwen/Qwen3-4B` | **EGPD v2 (`step_0049`)** | Delta |
| :--- | :--- | ---: | ---: | ---: |
| **InterCode-Bash** (`n=80`) | Exact `pass_rate` (`rew >= 0.999`) | `35.00%` (`28/80`) | **`35.00%` (`28/80`)** | `0.00 pp` *(paired 4–4)* |
| **InterCode-Bash** (`n=80`) | Official 3-Part `mean_reward` | `0.7874` | **`0.8055`** | **`+0.0181`** *(paired 13–11)* |
| **InterCode-Bash** (`n=80`) | `bash_error_rate` | `20.24%` | **`18.73%`** | **`-1.51 pp`** |
| **AgentBench-OS** (`n=80`) | Overall `pass_rate` | `26.25%` (`21/80`) | `25.00%` (`20/80`) | `-1.25 pp` *(1 task)* |
| **AgentBench-OS** (`n=9`) | **QA / Inspection `pass_rate`** | `33.33%` (`3/9`) | **`44.44%` (`4/9`)** | **`+11.11 pp`** *(1.33×)* |
| **AgentBench-OS** (`n=5/19/10`) | Cats 2 / 4 / 5 (env & inspection) | `20%` / `31.6%` / `30%` | **`40%` / `36.8%` / `40%`** | **`+20 / +5.3 / +10 pp`** |
| **AgentBench-OS** (`n=80`) | Multi-turn inspection (`>2` turns) | `25.0%` (`20/80`) | **`31.2%` (`25/80`)** | **`+6.2 pp`** |
| **IFEval** (`n=541`, general) | Instruction-Level Strict / Loose | `88.01%` / `89.69%` | `87.41%` / `89.09%` | `-0.60 pp` / `-0.60 pp` |
| **IFEval** (`n=541`, general) | Prompt-Level Strict / Loose | `83.55%` / `85.77%` | `82.44%` / `84.66%` | `-1.11 pp` / `-1.11 pp` |
| **IFEval** (`n=541`, general) | Thinking Truncation (`@4096`) | `2.96%` | **`2.59%`** | **`-0.37 pp`** |

**Conclusion:** Zero catastrophic forgetting across both general shell/OS tasks and general-domain instruction following (`google/IFEval`, `n=541`, within `0.60 pp` instruction-level accuracy of Base with lower thinking truncation), paired with consistent positive transfer specifically on tasks requiring environment inspection, diagnosis, and valid bash execution.

---

## 6. Research Observations, Systems Engineering & Compute Bottlenecks

### 6.1 Key Research Observations
1. **Test-time compute compensates for model size — do not penalize length during cold-start:** A `4B` model lacks the memorized DevOps breadth of a `32B–70B` model and naturally needs `~400–500` `<think>` tokens and `10–14` turns early on. Penalizing length prematurely causes collapse; once grounded in EGPD v2, `<think>` compressed **emergently** (`450 → 170 tok/turn`) with zero length penalty.
2. **Pretraining vs. post-training compute tradeoff:** Smaller base models require *more* post-training compute per parameter to escape cold-start (`2.5%` base pass rate), whereas larger base models shift that cost into pretraining. EGPD targets the deployment sweet spot: paying post-training compute once to distill stronger diagnostic reasoning into a fast `4B` model.
3. **Privileged distillation vs. RL phase separation:** Privileged distillation (`lambda > 0.1`) is essential during cold-start when binary RLVR is zero-variance, but must hand over cleanly (`lambda → 0`) once diagnostic competence is established so RL can optimize end-to-end remediation without teacher-induced guessing.

### 6.2 Systems Engineering & Compute Bottlenecks
Single-GPU multi-turn RL over live containers exposed several concrete infrastructure bottlenecks that I profiled and optimized:

- **Rollouts dominate wall time (~70–75% of every step):** HF `model.generate()` took `~600–750s/step`; switching to **vLLM (`level=1` sleep mode)** cut rollouts by 5× (`~190–350s/step` for `32` episodes, `0.7s` sleep / `1.5s` wake, `rollout_kl < 0.001`). Note: `sleep(level=2)` silently corrupted base weights (`rollout_kl = 1.24`), caught via live KL telemetry.
- **Per-trajectory gradient accumulation + chunked fp32 `log_softmax`:** Dropped peak VRAM from `39.5 GB OOM` to `22–33 GB` (at `16k` context) with dual-resident `4B student + 8B teacher` on a single A100-80GB.
- **Modal sandbox cost & latency optimization:** Profiling `modal billing report` revealed a 3× CPU/RAM markup on sandboxes; tuning sandbox CPU `1.0 → 0.25` cut hourly burn by **33.2%** (`$4.73 → $3.16/hr`), and adding background sandbox prefetching in Stage-2 drove `sb_spawn_sec` to **`0.0s`** on every step after Step 0.
- **The fundamental compute bottleneck:** This entire pilot ran on **1× A100-80GB for 50 steps (`1,600` trajectories)** with an `8B` teacher — orders of magnitude smaller than production RLVR runs (`32–128` tasks/step × `300–1,000` steps with `32B–72B` teachers). With `65.6%` overall `ev_cov` (`82.5%` OOD), diagnosis is largely solved; scaling end-to-end `pass_rate` from `5%` to `20–30%+` is now primarily compute-gated.

---

## 7. Limitations & Next Steps

This report documents a **50-step single-GPU pilot**. Two compute-gated experiments remain to complete the full scientific study:

1. **Complete the EGPD v3 pure-RL tail (`s40 → s69`):** Resume seamlessly from `step_0039` (`optimizer.pt` + `trainer_state.json` on Hugging Face) into the `λ = 0.000` pure-RL phase (`lr = 7.7e-6 → 2.25e-6`, `eff_fallback_weight = 0.15`) to convert the 34 already-diagnosed (`ev_cov = 1.0`) near-misses into verified multi-fault solves.
2. **Compute-matched baselines on `OpsSmith-EG` (`tasks_300`):** Run `GSPO-only` (`λ = 0`) and `OPSD-only` under the exact same `8×8` 220-task train / 80-task eval protocol to formally establish `EGPD > GSPO` and `EGPD > OPSD`.
