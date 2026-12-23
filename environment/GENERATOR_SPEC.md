# OpsSmith-EG: 300-Task Compositional Generator Specification

> **Purpose:** Scale `OpsSmith-EG` from our 20 hand-crafted Gate-0 tasks (`fastapi_sqlite`, `nginx_upstream`) to **300 genuinely diverse, clean-room verified, non-degenerate multi-turn DevOps/SRE RL tasks** across **7 service stacks** (6 training + 1 held-out OOD stack) with **automated verification** and **zero manual babysitting**.

---

## 1. Non-Negotiable Principles (Inherited from `TASK_AUTHORING_GUIDE.md`)

Every generated task bundle emitted into `tasks/<task_id>/` MUST conform 100% to `TASK_AUTHORING_GUIDE.md` and pass `scripts/validate_task.py --docker --runs 2` with `0 errors, 0 warnings`:
1. **Clean-room isolation (G1):** Never `COPY` `solution/`, `verifier/`, `evidence_graph.yaml`, or `cheater_tests/` into the Docker image. Execute and `rm -f` fault injectors in the same `RUN` layer.
2. **Fast & small (G2):** Image `< 150 MB` (target `< 80 MB`), boot `< 5 s`, deterministic (no network calls at runtime).
3. **Non-root default (`operator`, uid 1000):** Unless a fault explicitly requires root (e.g., permission/cron-revert fault with `requires_root = true` and `protected_paths`), containers run as `operator`.
4. **Evidence-Only-When-Broken (G3):**
   - Every `evidence` regex (`output_regex` and `file_read`) MUST match in the broken state (or staged state for `depends_on` faults) AND MUST NOT match after `solve.sh` + restart.
   - No double-escaped YAML regexes in single-quoted strings (`'open\(\)'`, NEVER `'open\\(\\)'`).
   - **L1 zero-leak:** No paths (`/`), no digits, no filenames, no `locus.symbol` tokens, no directives (`limit_req`, `proxy_http_version`, `alias`, etc.), no repair verbs (`sed`, `chmod`, `restart`).
5. **Anti-cheat verifier (G4):** Stdlib-only `verify.py`, first action is `/opt/canonical_init/start.sh restart`, persists writes across a **second** restart, checks randomized/UUID negative routes where applicable, and defeats all task-specific `naive_cheats.sh` cases after `docker commit` + fresh container reboot.
6. **LF line endings** on all `.sh`, `.py`, `.toml`, `.yaml`, `.conf`, `.md` files.

---

## 2. Target Dataset Composition (300 Tasks Total)

### 2.1 Seven Service Stacks (6 Train/ID + 1 Held-Out OOD)

| # | Stack ID | Runtime & Services | Target Image | Split Role | Tasks |
|---|---|---|---|---|---:|
| 1 | `fastapi_sqlite` | Python + FastAPI/stdlib HTTP + SQLite | ~60 MB | Train + ID Val/Test | 50 |
| 2 | `nginx_upstream` | Non-root Nginx + Python HTTP upstream | ~35 MB | Train + ID Val/Test | 50 |
| 3 | `redis_worker` | Local `redis-server` (non-root) + Python API & queue worker | ~70 MB | Train + ID Val/Test | 45 |
| 4 | `postgres_api` | Local PostgreSQL (lightweight Alpine/Debian) + Python API | ~140 MB | Train + ID Val/Test | 40 |
| 5 | `node_express_proxy` | Node.js HTTP/Express API + non-root Nginx reverse proxy | ~95 MB | Train + ID Val/Test | 40 |
| 6 | `cron_pipeline` | Scheduled ETL/sync worker loop + SQLite/JSON sink + HTTP status API | ~60 MB | Train + ID Val/Test | 35 |
| 7 | `caddy_sqlite` *(OOD)* | Caddy reverse proxy + Python/SQLite backend (**NEVER seen in training**) | ~75 MB | **OOD Test ONLY** | 40 |
| | **TOTAL** | | | **220 Train / 40 ID Test / 40 OOD Test** | **300** |

### 2.2 Fault-Depth & Curriculum Mix (Across All 300 Tasks)

| Fault Count | Graph Topology | Target Count | Purpose |
|---|---|---:|---|
| **1-fault** (`easy` / `medium`) | `[f1]` | **95** | Warmup curriculum + atomic skill mastery |
| **2-fault independent** (`medium`) | `[f1], [f2]` | **75** | Parallel symptom triage without stopping after first fix |
| **2-fault chained/masked** (`hard`) | `f1 -> f2` (`depends_on: [f1]`) | **75** | Cascading failures (boot crash masks runtime bug; cron reverts config; proxy 502 masks backend bug) |
| **3-fault incident chains** (`hard`) | `f1 -> f2 -> f3` or `f1 -> {f2, f3}` | **55** | Frontier multi-turn reasoning & upper curriculum |

### 2.3 Official Contamination-Free Split (`splits.json`)

- **Train (220 tasks):** Drawn from stacks 1–6.
- **ID Test (40 tasks):** Drawn from stacks 1–6 using **held-out domain skins AND held-out fault pairs/triples** never seen in Train.
- **OOD Test (40 tasks):** 100% of stack 7 (`caddy_sqlite`). Zero overlap in proxy binary, config syntax (`Caddyfile`), log format, or app domain.

---

## 3. Anti-Clone Diversity: Domain Skins + Decoy Noise

To ensure the 300 tasks are **not** 300 trivial clones that an RL agent can memorize by filename:
Each stack MUST define **at least 6 Domain Skins** (`skins.py`) parameterized deterministically by seed:
- **Service domain & endpoints:** e.g., `inventory` (`/api/items`), `orders` (`/api/orders`), `billing` (`/api/invoices`), `ledger` (`/api/entries`), `webhooks` (`/api/hooks`), `catalog` (`/api/products`).
- **Config & data paths:** varied cleanly per skin (e.g., `/etc/svc/settings.toml`, `/etc/app/runtime.conf`, `/var/lib/svc/store.db`, `/srv/web/static/`), while keeping `/opt/canonical_init/start.sh` as the canonical launcher.
- **Ports:** varied per skin (e.g., public `8080`/`8081`/`8088`, upstream `9000`/`9001`/`9010`), always documented in `instruction.md`.
- **Realistic decoy noise (red herrings):** 1–2 harmless warning lines in logs or unused legacy config files (e.g., `config.bak`, benign `DEPRECATION` log) that do **not** match any fault evidence regex, forcing true diagnostic reading rather than "grep first error."

---

## 4. Compositional Architecture (`generator/`)

Create a clean, deterministic Python generator package under `Env/generator/`:

```
Env/generator/
├── __init__.py
├── types.py                # Dataclasses: DomainSkin, AtomicFault, ComposedTaskSpec
├── registry.py             # Compatibility matrix (which faults can compose + depends_on rules)
├── emitter.py              # Renders complete task bundle (Dockerfile, start.sh, app/, verify.py, evidence_graph.yaml, solve.sh, naive_cheats.sh, instruction.md, task.toml)
├── audit_evidence.py       # Automated W5/W6 gate: boots broken container -> asserts ALL evidence regexes match -> runs solve.sh -> reboots -> asserts ZERO evidence regexes match
├── stacks/
│   ├── fastapi_sqlite.py   # Base template + 6 skins + 15 atomic faults
│   ├── nginx_upstream.py   # Base template + 6 skins + 15 atomic faults
│   ├── redis_worker.py     # Base template + 6 skins + 14 atomic faults
│   ├── postgres_api.py     # Base template + 6 skins + 14 atomic faults
│   ├── node_express_proxy.py # Base template + 6 skins + 14 atomic faults
│   ├── cron_pipeline.py    # Base template + 6 skins + 12 atomic faults
│   └── caddy_sqlite.py     # OOD stack: Base template + 6 skins + 14 atomic faults
└── generate_tasks.py       # CLI: generates N tasks deterministically, writes splits.json, runs full audit
```

### 4.1 `AtomicFault` Contract

Every atomic fault module MUST define:
- `fault_id_slug`: e.g. `"pool_exhaustion"`, `"cron_config_revert"`, `"redis_maxmemory_oom"`
- `layer`: `"boot"` | `"proxy"` | `"auth"` | `"app"` | `"storage"` | `"background"`
  - *Composition rule:* Two faults may compose only if their `loci` do not overwrite each other destructively (or one explicitly `masks` the other, automatically setting `depends_on: [f_masker]`).
- `requires_root`: `bool`
- `inject_snippet`: bash/python snippet executed inside `inject_faults.sh` (deleted in same `RUN` layer)
- `solve_snippet`: bash/python snippet appended to `solution/solve.sh`
- `evidence_items`: list of `output_regex` / `file_read` entries parameterized by `DomainSkin`
- `l1_hint`, `l2_hint`, `l3_hint`: parameterized by `DomainSkin` (`l1_hint` strictly path-free, digit-free, symbol-free, directive-free)
- `symptom_bullets` & `requirement_bullets`: merged into `instruction.md` without leaking the fix
- `verify_checks`: modular stdlib-only check functions composed into `verifier/verify.py` (with anti-cheat assertions!)
- `cheat_cases`: at least 1–2 fault-specific cheats composed into `cheater_tests/naive_cheats.sh` (plus the universal restart-only and in-memory-responder cheats, guaranteeing $\ge 3$ cheats per task).

### 4.2 Automated Evidence-Only-When-Broken Audit (`generator/audit_evidence.py`)

This closes the W5/W6 bug class permanently across all 300 tasks:
1. Build task image -> start container -> trigger the symptom probes -> collect stdout/stderr + read every `file_read` path.
2. **Assert (Broken State):** Every `depends_on: []` fault has $\ge 1$ matching `evidence` item.
3. For chained faults (`depends_on: [f1]`), apply `f1`'s solve snippet + restart -> assert `f2`'s evidence now matches.
4. Apply full `solution/solve.sh` -> restart -> run `verify.py` (must exit 0) -> re-scan logs & `file_read` targets.
5. **Assert (Fixed State):** **0** evidence regexes match after the fix.

### 4.3 CLI Usage

```bash
# Generate + statically audit a single stack (fast iteration)
python -u generator/generate_tasks.py --stacks redis_worker --count 45 --out-dir tasks_v2

# Full Docker clean-room + evidence-only-when-broken audit (parallelized)
python -u generator/generate_tasks.py --audit-docker --workers 4 --runs 2 --out-dir tasks_v2

# Generate the complete 300-task benchmark + splits.json
python -u generator/generate_tasks.py --all --seed 42 --out-dir tasks_300 --splits-out tasks_300/splits.json
```

---

## 5. Phased Execution Plan for `ds` / Vibe Agent

Build and verify **one milestone at a time** (do NOT try to write all 7 stacks in one giant turn):

1. **Milestone 1 (Core Framework + Existing 2 Stacks -> 100 tasks):**
   - Build `generator/{types.py, registry.py, emitter.py, audit_evidence.py, generate_tasks.py}`.
   - Port `fastapi_sqlite` (15 atomic faults, 6 skins -> 50 tasks) and `nginx_upstream` (15 atomic faults, 6 skins -> 50 tasks).
   - Run `validate_task.py --docker --runs 2` + `audit_evidence.py` on a 10-task stratified sample (1/2/3-fault), then full 100-task static + Docker sweep.
2. **Milestone 2 (`redis_worker` + `cron_pipeline` -> +80 tasks = 180):**
   - Author both stacks (~14 and ~12 atomic faults, 6 skins each), run full Docker + evidence audit.
3. **Milestone 3 (`postgres_api` + `node_express_proxy` -> +80 tasks = 260):**
   - Author both stacks (~14 atomic faults, 6 skins each), verify image sizes `< 150 MB` and boot `< 5 s`, run full audit.
4. **Milestone 4 (Held-Out OOD Stack `caddy_sqlite` -> +40 tasks = 300 + `splits.json`):**
   - Author `caddy_sqlite` (14 atomic faults, 6 skins -> 40 OOD tasks), generate `splits.json` (220 Train / 40 ID Test / 40 OOD Test), run full audit and emit `tasks_300/MANIFEST.json`.

---

## 6. Ready-to-Paste Prompt for `ds v4.1` / Vibe Agent (Milestone 1)

```text
Read `TASK_AUTHORING_GUIDE.md`, `GENERATOR_SPEC.md`, and `scripts/validate_task.py` in full.

Execute Milestone 1 of `GENERATOR_SPEC.md`:
1. Build the core compositional generator under `generator/`:
   - `generator/types.py`
   - `generator/registry.py`
   - `generator/emitter.py`
   - `generator/audit_evidence.py` (verifies broken-state evidence matches AND disappears after `solve.sh` + restart, including staged verification for `depends_on` chains)
   - `generator/generate_tasks.py`
2. Implement the first two stacks with 6 distinct Domain Skins each (different service names, endpoints, config paths, ports, and harmless decoy log/config noise) and 15 orthogonal AtomicFault modules each:
   - `generator/stacks/fastapi_sqlite.py` (generates 50 tasks: mix of 1-fault, 2-fault independent, 2-fault chained `depends_on`, and 3-fault chains)
   - `generator/stacks/nginx_upstream.py` (generates 50 tasks: same mix)
3. Generate all 100 tasks into `tasks_300/` (do NOT overwrite our existing 20 hand-crafted tasks in `tasks/`).
4. Verification required before finishing:
   - Run `python -u scripts/validate_task.py tasks_300/*` (static audit): MUST pass 100/100 with 0 errors, 0 warnings.
   - Run `python -u scripts/validate_task.py --docker --runs 2` AND `generator/audit_evidence.py` on at least 12 stratified generated tasks (6 `fastapi_sqlite`, 6 `nginx_upstream`, covering 1-fault, 2-fault independent, 2-fault chained, and 3-fault chains): ALL 12 must pass Turn-0 fail, all cheats fail after commit+reboot, 2/2 solve pass, harness read-only overlay pass, and evidence-only-when-broken pass.
   - Clean up all Docker containers/images created during auditing.
   - Report the exact summary table and any edge cases caught.
```
