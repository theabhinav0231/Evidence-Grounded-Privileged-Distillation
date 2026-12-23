# OpsSmith-EG (`opssmith-eg`)

**OpsSmith-EG** is a 300-task containerized multi-turn Linux/SRE debugging environment with deterministic, judge-free process supervision and clean-room double-restart verifiers, built for `verifiers v1` and `prime-rl`.

- **Dataset (Hugging Face):** [`abhinav0231/opssmith-eg`](https://huggingface.co/datasets/abhinav0231/opssmith-eg) (`220 train` / `40 id_test` / `40 ood_test`)
- **Code & Technical Report (GitHub):** [`theabhinav0231/Evidence-Grounded-Privileged-Distillation`](https://github.com/theabhinav0231/Evidence-Grounded-Privileged-Distillation)

## Overview

- **7 real-service Linux stacks:** `nginx_flask`, `fastapi_sqlite`, `redis_worker`, `cron_pipeline`, `tls_proxy`, `postgres_api`, plus an unseen Out-of-Distribution stack (`caddy_sqlite`) reserved strictly for `ood_test`.
- **1–3 faults per task**, including causal fault chains (`f1 -> f2 -> f3`), 6 domain skins per stack, and decoy noise.
- **No custom registry images required:** Every task provisions deterministically from official `alpine:3.19` or `alpine:3.21` base images inside `Task.setup()`, working identically on local Docker and Prime Sandboxes.
- **Clean-room double-restart verification:** `verify.py` is never present in the agent container; it is staged at grading time as root and verifies real service health across a full restart cycle.
- **Deterministic process metrics (no LLM judge):** Every rollout records `evidence_coverage`, `guess_rate`, and `unjustified_success` by replaying the trace against the task's audited `evidence_graph.yaml`.

## Quick Start

### Validate tasks locally (no model required)

```bash
# Runs both noop (untouched task must fail) and gold (oracle solve.sh must pass)
vf-validate opssmith-eg --runtime.type docker --taskset.split ood_test --taskset.tasks caddy_001_body_limit_tiny
```

### Run evaluations

```bash
# In-distribution test split (40 tasks)
vf-run opssmith-eg --taskset.split id_test

# Out-of-distribution unseen caddy_sqlite split (40 tasks)
vf-run opssmith-eg --taskset.split ood_test
```

### Dense evidence reward shaping for `prime-rl`

By default (`dense_evidence_weight = 0.0`), the reward is pure binary verified pass (`0.0` or `1.0`). To enable dense partial credit during RL training while keeping `1.0` strictly reserved for full verified passes:

```bash
vf-run opssmith-eg --taskset.split train --taskset.task.dense-evidence-weight 0.25
```

## Configuration Options (`OpsSmithEGConfig`)

| Field | Default | Description |
| --- | --- | --- |
| `repo_id` | `"abhinav0231/opssmith-eg"` | Hugging Face dataset repository |
| `split` | `"train"` | `"train"` (220), `"id_test"` (40), `"ood_test"` (40), or `"all"` (300) |
| `stacks` | `None` | Optional list of stacks to include |
| `tasks` | `None` | Optional list of specific `task_id`s |
| `max_faults` | `None` | Optional cap on fault count (`1`, `2`, or `3`) |
| `task.dense_evidence_weight` | `0.0` | Dense evidence shaping weight (`0.0` = pure binary, `<= 0.95`) |
| `task.verify_timeout_sec` | `120.0` | Timeout for clean-room `verify.py` execution |
