# OpsSmith-EG Environment: Design, Architecture & How I Built It

**OpsSmith-EG** is a 300-task, clean-room containerized Linux/DevOps incident-remediation environment built specifically to provide **verifiable, non-hackable process supervision** for multi-turn RL and **Evidence-Grounded Privileged Distillation (EGPD)**.

- **Hugging Face Dataset:** [`abhinav0231/opssmith-eg`](https://huggingface.co/datasets/abhinav0231/opssmith-eg)
- **Authoring Contract:** [`TASK_AUTHORING_GUIDE.md`](TASK_AUTHORING_GUIDE.md)
- **Compositional Generator Spec:** [`GENERATOR_SPEC.md`](GENERATOR_SPEC.md)
- **Split & Task Manifests:** [`splits.json`](splits.json), [`MANIFEST.json`](MANIFEST.json)

---

## 1. Motivation: Why Build a New Environment?

Existing shell and software-engineering benchmarks leave two critical gaps for training small (`4B–8B`) multi-turn RL agents:

1. **Binary-only grading starves RL:** On realistic multi-service Linux debugging, a `4B` base model passes `< 5%` of tasks, leaving >80% of rollout groups with `0/G` passes and zero policy gradient.
2. **No verifiable diagnostic supervision:** Adding neural LLM-as-a-Judge rewards invites reward hacking, while ungated privileged hints teach the model to skip reading logs/configs and blindly guess fixes.

OpsSmith-EG solves this by pairing every live Docker container with a **deterministic, audited Evidence Graph (`evidence_graph.yaml`)** that tracks whether the agent actually inspected the broken system state before attempting repairs.

---

## 2. How I Built OpsSmith-EG (Two-Stage Construction)

### Stage 1: Hand-Crafted Pilot Blueprint & Red-Team Hardening (`pilot_tasks/`, 20 Tasks)
Before writing any generator, I hand-crafted **20 pilot tasks** (`10 fastapi_sqlite` + `10 nginx_upstream`) spanning single-fault through 3-fault causal chains, and built an automated validator ([`validate_task.py`](validate_task.py)) that tests every task inside Docker across:
- **Turn-0 failure check:** Fresh broken container MUST fail `verify.py`.
- **Anti-cheat suite (`naive_cheats.sh`):** Every task includes $\ge 3$ task-specific cheats (restart-only, in-memory stub responders, config bypasses) tested after `docker commit` + cold container reboot — ALL cheats must fail `verify.py`.
- **Oracle reproducibility (`--runs 2`):** `solution/solve.sh` must pass `verify.py` 2/2 times under a read-only overlay harness.

During red-teaming of these 20 blueprints, I identified and permanently closed **7 classes of environment exploits/bugs (W1–W7)**:
- **W1–W4 (Verifier hardening):** Defeated in-memory API stubs, rate-limiter deletion cheats, single-route pinning, and HTTP/1.0 backend bypasses by requiring **double-restart persistence** (`/opt/canonical_init/start.sh restart` → write live records → second restart → verify persistence + randomized UUID negative routes).
- **W5–W6 (Evidence-Only-When-Broken):** Found that naive evidence regexes could either never match when broken or still match *after* the fix (giving false credit). Built [`generator/audit_evidence.py`](generator/audit_evidence.py) to assert every evidence matcher triggers in the broken (or staged) state and disappears completely after `solve.sh`.
- **W7 (Zero-Leak L1 Hints):** Automated static lint (`check_l1_leaks` in `evidence_env/schema.py`) guaranteeing `L1` symptom guidance contains zero file paths, digits, config directives, code symbols, or repair verbs.

### Stage 2: Deterministic Compositional Task Factory (`generator/`, 300 Tasks)
Once the 20 blueprints passed 20/20 with 0 errors and 0 warnings, I built a deterministic (`seed = 42`, zero LLM cost) compositional generator under [`generator/`](generator/):

```text
environment/generator/
├── types.py                 # Dataclasses: DomainSkin, AtomicFault, ComposedTaskSpec
├── registry.py              # Fault compatibility matrix & causal depends_on rules
├── emitter.py               # Renders clean-room Dockerfile, start.sh, verify.py, evidence_graph.yaml, solve.sh, naive_cheats.sh
├── audit_evidence.py        # Automated broken-state match + post-fix disappearance Docker audit
├── audit_graphs.py          # Static evidence-graph & L1 zero-leak audit across all 300 tasks
├── generate_tasks.py        # Deterministic CLI generator + contamination-free splits.json emitter
└── stacks/                  # 7 service stacks (6 train/ID + 1 strict held-out OOD stack)
    ├── fastapi_sqlite.py    # 50 tasks (43 train / 7 id_test)
    ├── nginx_upstream.py    # 50 tasks (43 train / 7 id_test)
    ├── redis_worker.py      # 45 tasks (38 train / 7 id_test)
    ├── postgres_api.py      # 40 tasks (34 train / 6 id_test)
    ├── node_express_proxy.py# 40 tasks (33 train / 7 id_test)
    ├── cron_pipeline.py     # 35 tasks (29 train / 6 id_test)
    └── caddy_sqlite.py      # 40 tasks (100% ood_test — NEVER seen in train)
```

#### Anti-Clone Diversity: Domain Skins & Decoy Noise
To prevent an RL agent from memorizing paths or endpoints, every stack implements **6 Domain Skins** (`inventory`, `orders`, `billing`, `ledger`, `webhooks`, `catalog`) that deterministically vary:
- Service names, API routes (`/api/items`, `/api/orders`, `/api/invoices`, etc.), and ports (`8080`/`8081`/`8088`, upstream `9000`/`9001`/`9010`).
- Config, database, and log paths (`/etc/...`, `/var/lib/...`, `/var/log/...`).
- Harmless decoy log warnings and legacy `.bak` config files that do *not* match any fault evidence regex, forcing real diagnostic reading rather than "grep first error."

#### Compositional Fault Topologies
Each stack defines 12–15 orthogonal `AtomicFault` modules across layers (`boot`, `proxy`, `auth`, `app`, `storage`, `background`) composed into 4 topologies:
- **`one` (`easy_med`, 95 tasks):** Single atomic fault.
- **`indep2` (`medium`, 75 tasks):** Two independent faults requiring parallel triage.
- **`chain2` (`hard`, 75 tasks):** Causally masked chain (`f1 -> f2`, e.g., proxy 502 or boot crash masking a backend bug, or cron job reverting config).
- **`chain3` (`hard`, 55 tasks):** 3-fault incident chains (`f1 -> f2 -> f3` or `f1 -> {f2, f3}`).

---

## 3. Anatomy of a Task Bundle & Clean-Room Isolation

Every task directory (`tasks_300/<task_id>/`) has the exact same clean-room layout:

```text
<task_id>/
├── instruction.md                   # Agent-visible incident ticket (symptoms + requirements)
├── task.toml                        # Runtime config (user, workdir, timeouts, protected_paths)
├── evidence_graph.yaml              # Fault DAG, output_regex/file_read matchers, L1/L2/L3 ladder (HIDDEN from agent)
├── environment/
│   ├── Dockerfile                   # Clean-room Alpine/slim image (25-39 MB, <5s boot, non-root `operator` default)
│   ├── canonical_init/start.sh      # Canonical service lifecycle script
│   ├── inject_faults.sh             # Runs at docker build time and `rm -f`s itself in the same RUN layer
│   └── app/                         # Service source code, configs, env files, static assets
├── verifier/
│   └── verify.py                    # Stdlib-only anti-cheat verifier (copied in ONLY at grading time)
├── solution/
│   ├── solve.sh                     # Verified oracle reference fix (NEVER in image)
│   └── faults.json                  # Structured fault metadata, env vars, probes
└── cheater_tests/
    └── naive_cheats.sh              # Regression tests proving naive cheats fail verification
```

---

## 4. Evidence Tracking (`evidence_env/`)

[`evidence_env/tracker.py`](evidence_env/tracker.py) runs online during every rollout turn without leaking anything to the agent:
- Matches each command's stdout/stderr against `output_regex` items and tracks inspected files (`cat`, `sed`, `grep`, `head`, `tail`, `python` reads, etc.) against `file_read` items.
- Computes per-episode **`evidence_coverage`** (fraction of faults with uncovered diagnostic evidence), **`guess_rate`** (whether the agent edited a fault locus or emitted `<done/>` before uncovering its evidence), and **`unjustified_success`** (passing verification with incomplete evidence).
- Supplies the current observed evidence set $\mathcal{R}_t$ to the EGPD teacher so `L2`/`L3` hints for fault $f_i$ are unlocked **only** after the student has observed $f_i$'s diagnostic evidence.

---

## 5. Verification & Audit Summary

All 300 generated tasks passed:
- `validate_task.py` static clean-room audit: **300/300 PASS** (`0 errors, 0 warnings`)
- `generator/audit_graphs.py` (evidence graphs & L1 zero-leak): **300/300 PASS**
- On-disk hardening gates (`check_artifacts_clean`, `pkill -9`, post-reboot `SEED`): **300/300 PASS**
- Stratified 7-stack Docker clean-room + cold-snapshot cheat audit: **7/7 PASS** (`25–39 MB` images)
- Unit tests (`generator/tests/test_core.py`, `tests/test_evidence_tracker.py`): **20/20 PASS**

---

## 6. Usage Commands

```bash
# 1. Materialize tasks directly from Hugging Face (fastest)
python environment/materialize.py --split ood_test --task-id caddy_001_body_limit_tiny --out-dir ./tasks_300 --smoke-test
python environment/materialize.py --split all --out-dir ./tasks_300

# 2. Or regenerate all 300 tasks deterministically from generator/
python environment/generator/generate_tasks.py --all --seed 42 --out-dir ./tasks_300 --splits-out ./tasks_300/splits.json

# 3. Validate any task (static or full Docker clean-room + anti-cheat)
python environment/validate_task.py ./tasks_300/caddy_001_body_limit_tiny
python environment/validate_task.py --docker --runs 2 ./tasks_300/caddy_001_body_limit_tiny
```
