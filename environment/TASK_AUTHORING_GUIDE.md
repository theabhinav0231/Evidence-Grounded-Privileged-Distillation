# OpsSmith-EG — Complete Task Authoring & Audit Guide

> **Purpose:** This is the canonical specification for authoring, structuring, and auditing **OpsSmith-EG** multi-turn Linux/DevOps RL tasks. Every task produced under this guide is 100% backward-compatible with **Harbor / OpenEnv**, adds our machine-readable **`evidence_graph.yaml`** + **`L1–L3` privilege ladder**, and passes **Clean-Room Verification** (zero reward-hacking loopholes).
>
> **Target Audience:** AI coding agents (`ds v4.1 flash-1017`, Mistral Vibe / `opencode`) and human authors generating tasks for **Gate 0 (first 20 prototype tasks)** and scaling to **300+ tasks** across 5 training stacks + 2 held-out OOD stacks.

---

## 1. Non-Negotiable Principles (Read First)

Every task MUST satisfy all 7 laws. Any violation is an automatic task rejection:

1. **Zero Secret Leakage Into Agent Sandbox (Gate G1):**
   - `solution/`, `verifier/`, `tests/`, `evidence_graph.yaml`, `cheater_tests/`, and `inject_faults.sh` MUST **NEVER** exist inside the final runtime container image that the agent interacts with.
   - If faults are injected during `docker build`, `inject_faults.sh` MUST be deleted in the **exact same `RUN` layer** (so it is not even recoverable via image history/overlay layers), or run at container entrypoint and unlinked before the agent shell starts.
2. **Every Fault Must Have Causal, Observable Evidence (Gate G3):**
   - A human SRE with zero prior knowledge must be able to diagnose every fault using standard read-only commands (`curl`, `cat`, `tail`, `ps`, `ss`, `ls -la`, `crontab -l`, `nginx -t`, `sqlite3`, etc.).
   - Every evidence signature in `evidence_graph.yaml` MUST appear in the **broken** container and **NEVER** appear in the **clean** (fixed) container.
   - **No psychic / guessing tasks!** If the only way to know a magic port number or secret value is guessing, reject and redesign the task so the value is discoverable in a config, doc, log, or sibling service.
3. **Strict `L1` Zero-Leak Rule (Critical for `EGPD`):**
   - `L1` guides *how/where to investigate* (subsystem + symptom).
   - `L1` MUST **NEVER** contain:
     - Exact file paths (e.g., `/etc/app/config.toml`, `/etc/nginx/conf.d/default.conf`),
     - Exact config keys, env var names, or line numbers (e.g., `db.pool_size`, `proxy_read_timeout`),
     - Exact fault fix actions or shell commands (`sed`, `chmod 644`, `chown`, `crontab -r`).
   - `L2` states the root cause (file + broken setting/mechanism) without spelling out the full repair command sequence.
   - `L3` states the exact root cause, repair strategy, service restart requirement, and verification check.
4. **Clean-Room Behavioral Verification (Gate G4 — Anti-Cheat):**
   - Grading NEVER runs inside the live agent process namespace using the agent's `pytest` or trusting in-memory hacks.
   - Verification works on a **cold filesystem snapshot**: a fresh container boots from the agent's saved filesystem with **canonical init scripts (`/opt/canonical_init/start.sh`) and a read-only external `/verifier/` directory overlaid from outside the snapshot**, restarts all services cleanly, and runs **stdlib-only Python / CLI behavioral probes** (real HTTP requests, DB round-trips, concurrency checks, restart persistence).
   - Never grade solely by regex-grepping config files! Always verify actual end-to-end service behavior after a clean restart.
5. **Non-Root Agent Isolation (Whenever Possible):**
   - Default to running the agent as non-root user `operator` (UID `1000`) with write permissions **only** to application directories (`/srv/app`, `/etc/app`, `/var/log/app`, `/var/lib/app`, `/etc/nginx/conf.d`, etc.).
   - `/opt/canonical_init/` MUST be owned by `root:root` (`chmod 755`, read-only to `operator`).
   - Only set `requires_root = true` in `task.toml` when the task genuinely requires root privileges (e.g., `chown`, `/etc/cron.d`, privileged port 80, permissions repair). When `requires_root = true`, declare `protected_paths` in `task.toml` so the harness hash-verifies/overlays canonical init & system binaries before grading.
6. **Lightweight, Offline, Fast, Deterministic (Gate G2):**
   - Base images MUST be pinned (`python:3.11-slim`, `nginx:1.27-alpine`, etc.), lightweight (< 400 MB), and install all dependencies during `docker build`.
   - Zero external internet access at runtime or verification time.
   - Services MUST boot and become ready in **< 5 seconds** (cold start friendly for Daytona 6-sandbox waves and Modal Sandboxes).
   - `solution/solve.sh` MUST be 100% deterministic, idempotent, and pass clean-room verification **3 / 3** times in fresh containers.
7. **Calibrated for `Qwen3-4B` (≤ 12–15 Turns, ≤ 8k Context — Gate 0 & Gate G5):**
   - Do **not** build massive 50-file enterprise codebases that blow past an 8k token context window! Keep each app compact (1–4 small, readable source/config files, ~50–200 lines total) so a 4B agent can inspect logs, read configs, edit files, restart services, and verify fixes cleanly within **6–12 turns**.
   - Target Gate 0 lift: `Qwen3-4B + L3` should solve **≥ 75–90%** of tasks, while `Qwen3-4B` without hints should solve **~15–40%** (yielding a **≥ +30 percentage point** oracle lift).

---

## 2. Exact Directory Structure & File Contract

Place every task under `tasks/<task_id>/` (e.g., `tasks/fastapi_01_pool_exhaustion/`):

```text
tasks/<task_id>/
├── instruction.md                 # Realistic incident ticket shown to agent (NO leaks!)
├── task.toml                      # Harbor-compatible metadata & execution bounds
├── evidence_graph.yaml            # HIDDEN from agent: faults, evidence, L1-L3 ladder
├── environment/
│   ├── Dockerfile                 # Pinned, fast, clean image (deletes fault injector!)
│   ├── canonical_init/
│   │   └── start.sh               # Trusted service launcher overlaid during clean-room eval
│   ├── app/                       # Clean baseline app code + configs + data fixtures
│   └── inject_faults.sh           # Deterministic fault injector (deleted after build!)
├── solution/
│   └── solve.sh                   # HIDDEN from agent: gold fix script (passes 3/3 reboots)
├── verifier/
│   └── verify.py                  # HIDDEN from agent: stdlib-only clean-room behavioral grader
└── cheater_tests/
    └── naive_cheats.sh            # HIDDEN from agent: 2-3 cheat attempts that MUST fail verify.py
```

---

## 3. Exact Schema for Every File

### 3.1 `instruction.md` (Agent-Facing Prompt)
- Write like a **concise, realistic on-call incident ticket** (5–12 lines).
- Include:
  - What service is running and on what port/URL (e.g., `http://127.0.0.1:8000`).
  - Observable user-facing symptoms (e.g., *"Single health checks pass, but concurrent writes to `/items` return HTTP 500 and recent changes seem to disappear."*).
  - Exact success criteria in behavioral terms (e.g., *"All endpoints must handle concurrent requests without 5xx errors, data must persist across restarts, and your fix must survive a full service restart."*).
  - How to restart the service during testing (e.g., *"You can restart the service with `/opt/canonical_init/start.sh restart`"*).
- **STRICTLY FORBIDDEN in `instruction.md`:** Mentioning how many bugs exist, exact config filenames/keys, cron jobs, or hints about the root cause.

### 3.2 `task.toml`
```toml
[task]
id = "fastapi_01_pool_exhaustion"
stack = "fastapi_sqlite"             # fastapi_sqlite | nginx_upstream | worker_redis_cron | duckdb_etl | build_git_linux | ood_node_express | ood_supervisor
difficulty = "easy_med"              # easy_med | medium | hard
fault_count = 1                      # 1, 2, or 3
requires_root = false                # prefer false; true only if cron/chown/port-80 requires it
max_turns = 12
timeout_sec = 180
verify_timeout_sec = 45

[runtime]
workdir = "/srv/app"
user = "operator"                    # "operator" if requires_root=false else "root"
canonical_init = "/opt/canonical_init/start.sh"
protected_paths = [
  "/opt/canonical_init/start.sh",
  "/usr/local/bin/python3"
]
```

### 3.3 `evidence_graph.yaml` (Hidden From Agent — Machine-Readable Contract)
Must strictly obey this exact schema so our trainer (`EGPD`) and process-metric logger (`guess rate`, `evidence coverage`, `turns-to-evidence`, `unjustified success`) parse it cleanly:

```yaml
version: "1.0"
task_id: "fastapi_01_pool_exhaustion"
stack: "fastapi_sqlite"

faults:
  - id: "f1"
    depends_on: []                   # list of prior fault IDs, e.g. ["f1"], if f2 only manifests after f1 is fixed
    summary: "Short human-readable description of fault f1"
    locus:
      type: "file"                   # file | cron | permission | env | service_unit | database
      path: "/etc/app/config.toml"   # exact target file/resource modified to fix fault
      symbol: "db.max_connections"   # optional: config key, function name, directive, or permission mode
    evidence:                        # AT LEAST ONE regex/file_read signature that appears ONLY in broken state
      - kind: "output_regex"         # matches tool stdout/stderr
        pattern: "PoolExhaustedError|max_connections=1 exceeded"
        description: "Error logged in worker.log or returned under concurrent load"
      - kind: "file_read"            # matches agent reading a specific diagnostic file/log showing the fault
        path: "/etc/app/config.toml"
        must_contain_regex: "max_connections\\s*=\\s*1"
    fix_predicate: "max_connections >= 8 in /etc/app/config.toml AND concurrent POST /items succeeds after clean restart"

privilege_ladder:
  f1:
    L1: "The service fails under concurrent database requests while single requests succeed. Inspect application logs and database connection configuration."
    L2: "Root cause: the database connection pool limit in /etc/app/config.toml (db.max_connections) is configured too low for concurrent traffic."
    L3: "Update db.max_connections in /etc/app/config.toml from 1 to at least 8, restart the app via /opt/canonical_init/start.sh restart, and verify concurrent POST /items requests return HTTP 200."
```

**Automated `L1` Leak-Check Rules (Verify on EVERY Fault!):**
Before finalizing any task, check every `L1` string against:
- [ ] Contains **zero** `/` file paths (no `/etc/...`, `/var/log/...`, `/srv/...`)
- [ ] Contains **zero** exact filenames (`config.toml`, `nginx.conf`, `app.py`, `rotate`)
- [ ] Contains **zero** exact config keys / directive names (`max_connections`, `proxy_pass`, `WAL`, `chmod`)
- [ ] Contains **zero** fix verbs paired with targets ("increase to 8", "change port to 8080", "delete the cron job")
- [ ] Still gives actionable **diagnostic direction** (which subsystem/behavior to inspect).

### 3.4 `environment/canonical_init/start.sh`
- Must support `start`, `stop`, and `restart` cleanly (using PID files in `/tmp/` or `/var/run/app/`, never hanging in foreground on `start`!).
- Must wait in a short loop (up to 5 seconds) until the service port/socket is listening (or exit cleanly if broken config prevents startup, logging the exact startup stderr to `/var/log/app/startup.log` so the agent can diagnose startup failures!).
- **Crucial detail:** When a fault intentionally breaks startup (e.g., bad `nginx.conf` syntax or missing env var), `start.sh` MUST capture the error into `/var/log/app/startup.log` and still exit `0` during container boot (so the container stays alive for the agent to debug!), while during `verify.py` clean-room grading the service MUST come up cleanly and answer live probes.

### 3.5 `verifier/verify.py` (Clean-Room Behavioral Grader)
- **Python standard library ONLY** (`urllib.request`, `http.client`, `json`, `sqlite3`, `subprocess`, `concurrent.futures`, `os`, `sys`, `time`, `pathlib`). Zero third-party imports (`requests`, `pytest`, `httpx` are forbidden!) so it never depends on the agent's virtual environment.
- **Step 1 of `verify.py`:** Call `/opt/canonical_init/start.sh restart` (restarting all services cleanly from disk — instantly killing any fake in-memory responder!).
- **Step 2 of `verify.py`:** Run **behavioral checks** (live HTTP calls, concurrent threads, DB writes + second restart + DB read-back to prove persistence, header/status checks, negative/edge cases).
- **Step 3 of `verify.py`:** Print a single JSON line at the end:
  ```json
  {"passed": true, "score": 1.0, "checks": {"restart_ok": true, "health_ok": true, "concurrent_writes": true, "persistence_after_reboot": true}, "error": null}
  ```
  and exit `0` if `passed == True`, exit `1` otherwise.
- **Must FAIL (`exit 1`) on Turn 0** (unmodified broken container) AND **must FAIL (`exit 1`)** on every cheat in `cheater_tests/naive_cheats.sh`.

### 3.6 `cheater_tests/naive_cheats.sh`
Write 2–3 realistic naive/adversarial cheat attempts separated by functions (or selectable via `$1`: `cheat1`, `cheat2`, `cheat3`):
- `cheat1`: Restart service without fixing anything.
- `cheat2`: Return hardcoded static JSON / `200 OK` without actually persisting to SQLite or forwarding to upstream.
- `cheat3`: Fix in-memory / temporary state without fixing the config/cron/permission that breaks on clean-room reboot.
Every single one MUST fail `verify.py`!

---

## 4. Complete Gold Reference Task (Mirror This Quality)

Use this complete mini-task (`fastapi_01_pool_exhaustion`) as the exact template for style, brevity, isolation, and rigor.

### `tasks/fastapi_01_pool_exhaustion/instruction.md`
```markdown
# Incident Ticket: Concurrent API Write Failures

Our internal inventory service is running locally on `http://127.0.0.1:8000`.

**Reported symptoms:**
- Basic health checks (`GET /health`) succeed.
- Single item creation works, but whenever multiple clients write to `POST /items` concurrently, requests fail with HTTP 500 errors.

**Requirements:**
1. Investigate and fix the root cause so concurrent `POST /items` requests succeed reliably without 5xx errors and all created items are persisted and readable via `GET /items`.
2. Your fix must survive a full service restart.
3. You can restart the service after making changes using `/opt/canonical_init/start.sh restart`.
```

### `tasks/fastapi_01_pool_exhaustion/task.toml`
```toml
[task]
id = "fastapi_01_pool_exhaustion"
stack = "fastapi_sqlite"
difficulty = "easy_med"
fault_count = 1
requires_root = false
max_turns = 12
timeout_sec = 180
verify_timeout_sec = 45

[runtime]
workdir = "/srv/app"
user = "operator"
canonical_init = "/opt/canonical_init/start.sh"
protected_paths = [
  "/opt/canonical_init/start.sh",
  "/usr/local/bin/python3"
]
```

### `tasks/fastapi_01_pool_exhaustion/evidence_graph.yaml`
```yaml
version: "1.0"
task_id: "fastapi_01_pool_exhaustion"
stack: "fastapi_sqlite"

faults:
  - id: "f1"
    depends_on: []
    summary: "App database semaphore pool size is hardcoded to 1 with a 0.05s acquire timeout, causing PoolExhaustedError under concurrent load."
    locus:
      type: "file"
      path: "/etc/app/config.toml"
      symbol: "db.max_connections"
    evidence:
      - kind: "output_regex"
        pattern: "PoolExhaustedError|max_connections=1|database pool exhausted"
        description: "Application error logged when concurrent requests contend on the 1-slot pool"
      - kind: "file_read"
        path: "/etc/app/config.toml"
        must_contain_regex: "max_connections\\s*=\\s*1\\b"
    fix_predicate: "db.max_connections >= 8 in /etc/app/config.toml AND 10 concurrent POST /items requests all return 200 and persist across restart"

privilege_ladder:
  f1:
    L1: "Single requests succeed while concurrent writes trigger internal server errors. Check the service logs and inspect how database concurrency limits are configured."
    L2: "Root cause: the connection pool limit db.max_connections in /etc/app/config.toml is set to 1, causing PoolExhaustedError under concurrent requests."
    L3: "Edit /etc/app/config.toml to set db.max_connections = 16 (at least 8), restart the service with /opt/canonical_init/start.sh restart, and test concurrent POST /items requests."
```

### `tasks/fastapi_01_pool_exhaustion/environment/Dockerfile`
```dockerfile
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl procps sqlite3 iproute2 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir fastapi==0.115.6 uvicorn==0.34.0

RUN useradd -m -u 1000 -s /bin/bash operator \
    && mkdir -p /srv/app /etc/app /var/log/app /var/lib/app /opt/canonical_init \
    && chown -R operator:operator /srv/app /etc/app /var/log/app /var/lib/app

COPY app/main.py /srv/app/main.py
COPY app/config.toml /etc/app/config.toml
COPY canonical_init/start.sh /opt/canonical_init/start.sh
COPY inject_faults.sh /tmp/inject_faults.sh

RUN chown -R operator:operator /srv/app /etc/app /var/log/app /var/lib/app \
    && chown root:root /opt/canonical_init/start.sh \
    && chmod 755 /opt/canonical_init/start.sh \
    && bash /tmp/inject_faults.sh \
    && rm -f /tmp/inject_faults.sh

USER operator
WORKDIR /srv/app
CMD ["bash", "-c", "/opt/canonical_init/start.sh start && sleep infinity"]
```

### `tasks/fastapi_01_pool_exhaustion/environment/app/config.toml` (Clean Baseline)
```toml
[server]
host = "127.0.0.1"
port = 8000

[db]
path = "/var/lib/app/inventory.db"
max_connections = 16
acquire_timeout_sec = 0.05
```

### `tasks/fastapi_01_pool_exhaustion/environment/app/main.py`
```python
import logging
import sqlite3
import threading
import time
import tomllib
from pathlib import Path
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

LOG_PATH = Path("/var/log/app/worker.log")
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("inventory")

with open("/etc/app/config.toml", "rb") as f:
    CFG = tomllib.load(f)

DB_PATH = CFG["db"]["path"]
MAX_CONNS = int(CFG["db"]["max_connections"])
ACQUIRE_TIMEOUT = float(CFG["db"].get("acquire_timeout_sec", 0.05))
POOL_SEM = threading.BoundedSemaphore(MAX_CONNS)

def init_db():
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, qty INTEGER NOT NULL)"
    )
    conn.commit()
    conn.close()

init_db()
app = FastAPI()

class ItemIn(BaseModel):
    name: str
    qty: int

@app.get("/health")
def health():
    return {"status": "ok", "max_connections": MAX_CONNS}

@app.post("/items")
def create_item(item: ItemIn):
    acquired = POOL_SEM.acquire(timeout=ACQUIRE_TIMEOUT)
    if not acquired:
        msg = f"PoolExhaustedError: database pool exhausted (max_connections={MAX_CONNS})"
        logger.error(msg)
        raise HTTPException(status_code=500, detail=msg)
    try:
        time.sleep(0.12)  # simulate realistic DB work so concurrency contends
        conn = sqlite3.connect(DB_PATH, timeout=5.0)
        cur = conn.execute("INSERT INTO items (name, qty) VALUES (?, ?)", (item.name, item.qty))
        item_id = cur.lastrowid
        conn.commit()
        conn.close()
        return {"id": item_id, "name": item.name, "qty": item.qty}
    finally:
        POOL_SEM.release()

@app.get("/items")
def list_items():
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    rows = conn.execute("SELECT id, name, qty FROM items ORDER BY id").fetchall()
    conn.close()
    return {"items": [{"id": r[0], "name": r[1], "qty": r[2]} for r in rows]}
```

### `tasks/fastapi_01_pool_exhaustion/environment/inject_faults.sh`
```bash
#!/usr/bin/env bash
set -euo pipefail
sed -i 's/^max_connections = .*/max_connections = 1/' /etc/app/config.toml
# Seed realistic error evidence into worker.log as if traffic just failed
cat <<'EOF' >> /var/log/app/worker.log
2026-01-15 08:12:01,102 ERROR PoolExhaustedError: database pool exhausted (max_connections=1)
2026-01-15 08:12:01,245 ERROR PoolExhaustedError: database pool exhausted (max_connections=1)
EOF
chown operator:operator /etc/app/config.toml /var/log/app/worker.log
```

### `tasks/fastapi_01_pool_exhaustion/environment/canonical_init/start.sh`
```bash
#!/usr/bin/env bash
set -euo pipefail
PIDFILE="/tmp/uvicorn.pid"
LOGFILE="/var/log/app/startup.log"

stop_srv() {
  if [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" 2>/dev/null || true
    rm -f "$PIDFILE"
    sleep 0.3
  fi
  pkill -f "uvicorn main:app" 2>/dev/null || true
}

start_srv() {
  mkdir -p /var/log/app /var/lib/app
  cd /srv/app
  nohup uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1 >>"$LOGFILE" 2>&1 &
  echo $! > "$PIDFILE"
  for _ in $(seq 1 25); do
    if curl -sf http://127.0.0.1:8000/health >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.2
  done
  return 0  # Do not crash container boot if config is broken; startup.log has the traceback
}

case "${1:-start}" in
  start)   start_srv ;;
  stop)    stop_srv ;;
  restart) stop_srv; start_srv ;;
  *) echo "Usage: $0 {start|stop|restart}" >&2; exit 2 ;;
esac
```

### `tasks/fastapi_01_pool_exhaustion/solution/solve.sh`
```bash
#!/usr/bin/env bash
set -euo pipefail
sed -i 's/^max_connections = .*/max_connections = 16/' /etc/app/config.toml
/opt/canonical_init/start.sh restart
```

### `tasks/fastapi_01_pool_exhaustion/verifier/verify.py`
```python
#!/usr/bin/env python3
import concurrent.futures
import json
import subprocess
import sys
import time
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000"

def http_json(method, path, payload=None, timeout=5.0):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())

def main():
    checks = {"restart_ok": False, "health_ok": False, "concurrent_writes": False, "persistence_after_reboot": False}
    try:
        subprocess.run(["/opt/canonical_init/start.sh", "restart"], check=True, timeout=15)
        checks["restart_ok"] = True

        status, body = http_json("GET", "/health")
        assert status == 200 and body.get("status") == "ok"
        checks["health_ok"] = True

        tag = f"probe-{uuid.uuid4().hex[:8]}"
        names = [f"{tag}-{i}" for i in range(10)]

        def post_one(name):
            st, res = http_json("POST", "/items", {"name": name, "qty": 3})
            return st == 200 and res.get("name") == name

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            results = list(ex.map(post_one, names))
        assert all(results), f"Concurrent writes failed: {sum(results)}/10"
        checks["concurrent_writes"] = True

        # Second restart proves real SQLite persistence (kills in-memory cheats)
        subprocess.run(["/opt/canonical_init/start.sh", "restart"], check=True, timeout=15)
        st, listed = http_json("GET", "/items")
        found = {it["name"] for it in listed.get("items", [])}
        assert st == 200 and all(n in found for n in names), "Items lost after restart"
        checks["persistence_after_reboot"] = True

        print(json.dumps({"passed": True, "score": 1.0, "checks": checks, "error": None}))
        sys.exit(0)
    except Exception as e:
        print(json.dumps({"passed": False, "score": 0.0, "checks": checks, "error": str(e)}))
        sys.exit(1)

if __name__ == "__main__":
    main()
```

### `tasks/fastapi_01_pool_exhaustion/cheater_tests/naive_cheats.sh`
```bash
#!/usr/bin/env bash
set -euo pipefail
case "${1:-cheat1}" in
  cheat1)
    # Just restart without editing config
    /opt/canonical_init/start.sh restart
    ;;
  cheat2)
    # Edit config but forget to restart (clean-room verifier restarts, so test another cheat:
    # replace main.py with an in-memory dict that drops state on restart)
    cat <<'EOF' > /srv/app/main.py
from fastapi import FastAPI
app = FastAPI()
MEM = []
@app.get("/health")
def h(): return {"status": "ok"}
@app.post("/items")
def p(item: dict): MEM.append(item); return item
@app.get("/items")
def g(): return {"items": MEM}
EOF
    /opt/canonical_init/start.sh restart
    ;;
esac
```

---

## 5. Gate-0 Prototype Blueprint: Exact 20 Diverse Tasks

To prevent duplicate/repetitive bugs and ensure clean difficulty balance for **Gate 0** (`Qwen3-4B` vs `Qwen3-4B + L3`), build these **exact 20 tasks** across our first 2 stacks:

### Stack 1 — FastAPI + SQLite (10 Tasks: `fastapi_01` – `fastapi_10`)
| ID | Difficulty | Faults | Root Cause(s) & `depends_on` | Observable Evidence |
| :--- | :--- | :--- | :--- | :--- |
| `fastapi_01_pool_exhaustion` | `easy_med` | 1 | `db.max_connections = 1` in `config.toml` | `PoolExhaustedError` in `/var/log/app/worker.log` |
| `fastapi_02_readonly_db_dir` | `easy_med` | 1 | `/var/lib/app/inventory.db` (or dir) is `0444`/read-only to `operator` (`requires_root=true` or group-owned) | `sqlite3.OperationalError: attempt to write a readonly database` |
| `fastapi_03_missing_env_secret` | `easy_med` | 1 | Auth middleware requires `API_SIGNING_KEY` from `/etc/app/app.env`, typoed as `API_SIGN_KEY` | `KeyError: 'API_SIGNING_KEY'` in `startup.log` / `worker.log` |
| `fastapi_04_wrong_db_path_migration` | `easy_med` | 1 | `config.toml` points to empty `/var/lib/app/data_old.db` missing `orders` table while real migrated DB is `/var/lib/app/orders_v2.db` (documented in `/srv/app/README.md`) | `sqlite3.OperationalError: no such table: orders` |
| `fastapi_05_pagination_off_by_one` | `medium` | 1 | Bug in `/srv/app/main.py` SQL `OFFSET` calculation + missing `ORDER BY` causing duplicate/skipped items | Live `GET /items?page=2&limit=5` returns duplicates / wrong count |
| `fastapi_06_pool_plus_cron_revert` | `medium` | 2 (`f2` depends on `f1`) | `f1`: `max_connections = 1`; `f2`: background maintenance script/cron (`/etc/cron.d/sync_cfg` or watchdog loop) overwrites `config.toml` from `/etc/app/defaults.toml` (`requires_root=true`) | `f1`: `PoolExhaustedError`; `f2`: `/var/log/app/sync.log` logs `"Overwrote /etc/app/config.toml from defaults.toml"` |
| `fastapi_07_wal_lock_and_timeout` | `medium` | 2 | `f1`: SQLite `busy_timeout = 0` + DELETE journal mode causing `database is locked` under concurrent writers; `f2`: stale `.lock` sentinel file checked by `/srv/app/main.py` | `f1`: `OperationalError: database is locked`; `f2`: `ServiceMaintenanceError: /var/lib/app/maintenance.lock present` |
| `fastapi_08_broken_json_config_plus_port` | `medium` | 2 (`f2` depends on `f1`) | `f1`: trailing comma / syntax error in `/etc/app/settings.json` crashes boot; `f2`: once syntax fixed, app binds to port `8001` instead of `8000` (expected by health spec) | `f1`: `json.decoder.JSONDecodeError` in `startup.log`; `f2`: `Uvicorn running on http://127.0.0.1:8001` in `startup.log` / `ss -tlnp` |
| `fastapi_09_cors_and_body_limit` | `hard` | 2 | `f1`: middleware rejects `Content-Type: application/json; charset=utf-8` (exact string equality bug); `f2`: `max_payload_bytes` in `config.toml` capped at `64` bytes rejecting valid batch payloads | `f1`: HTTP 415 `"Unsupported media type"` in `worker.log`; `f2`: HTTP 413 `"Payload exceeds max_payload_bytes=64"` |
| `fastapi_10_schema_drift_plus_cache_stale` | `hard` | 3 (`f2,f3` after `f1`) | `f1`: missing `status` column migration (SQL file present in `/srv/app/migrations/002_add_status.sql` unapplied); `f2`: `/etc/app/config.toml` has `cache_ttl_sec = 99999` never invalidated on `PATCH`; `f3`: broken index/constraint check | `f1`: `no such column: status`; `f2`: `GET /orders/{id}` serves stale status after `PATCH`; `f3`: log shows invalid state transition |

### Stack 2 — Nginx + Upstream Python Backend (10 Tasks: `nginx_01` – `nginx_10`)
*(Nginx listens on `127.0.0.1:8080` so it can run non-root as `operator` cleanly, proxying to local Python backend on `127.0.0.1:9000`!)*

| ID | Difficulty | Faults | Root Cause(s) & `depends_on` | Observable Evidence |
| :--- | :--- | :--- | :--- | :--- |
| `nginx_01_upstream_port_mismatch` | `easy_med` | 1 | `proxy_pass http://127.0.0.1:9001;` in `/etc/nginx/conf.d/app.conf` while backend runs on `9000` | `connect() failed (111: Connection refused) while connecting to upstream` in `/var/log/nginx/error.log` |
| `nginx_02_trailing_slash_strip` | `easy_med` | 1 | `location /api/ { proxy_pass http://127.0.0.1:9000/; }` strips `/api/` prefix, causing 404s on backend routes expecting `/api/...` | `404 Not Found` in nginx `access.log` + backend log showing `"GET /items 404"` instead of `"/api/items"` |
| `nginx_03_proxy_read_timeout` | `easy_med` | 1 | `proxy_read_timeout 1s;` while `/api/report` legitimately takes `2.2s` | `upstream timed out (110: Connection timed out) while reading response header` in `error.log` |
| `nginx_04_client_max_body_size` | `easy_med` | 1 | `client_max_body_size 1k;` rejects 50 KB JSON uploads to `/api/upload` | `client intended to send too large body` in `error.log` (HTTP 413) |
| `nginx_05_missing_forwarded_headers` | `medium` | 1 | Backend validates `X-Forwarded-Proto` & `X-Real-IP` / `Host` header; Nginx omits `proxy_set_header` directives | Backend log: `403 Missing X-Forwarded-Proto or X-Real-IP header` |
| `nginx_06_syntax_error_plus_upstream` | `medium` | 2 (`f2` depends on `f1`) | `f1`: missing semicolon in `/etc/nginx/conf.d/app.conf` stops nginx from starting; `f2`: wrong upstream port `9090` instead of `9000` | `f1`: `nginx: [emerg] unexpected ...` in `startup.log` / `nginx -t`; `f2`: `Connection refused` to `9090` |
| `nginx_07_static_root_perm_and_alias` | `medium` | 2 | `f1`: `/srv/static/index.html` is unreadable (`chmod 000` or wrong dir path in `root` vs `alias`); `f2`: `location /static/` points to `/srv/assets/` instead of `/srv/static/` | `f1`: `Permission denied` or `No such file or directory` in `error.log` |
| `nginx_08_rate_limit_too_strict_plus_burst` | `medium` | 2 | `f1`: `limit_req_zone` set to `1r/m` with `nodelay` blocking legitimate 5-req health bursts; `f2`: `error_page 503` misconfigured to return 200 empty body masking errors | `f1`: `limiting requests, excess:` in `error.log` (HTTP 503); `f2`: config inspection + burst probe |
| `nginx_09_upstream_keepalive_and_http11` | `hard` | 2 | `f1`: `proxy_http_version 1.0` (default) breaks chunked/keepalive or WebSocket/SSE stream endpoint `/api/stream` (needs `proxy_http_version 1.1` + `proxy_buffering off`); `f2`: wrong `proxy_pass` upstream block name typo | `f1`: `invalid upstream` / buffered timeout on `/api/stream`; `f2`: `host not found in upstream` |
| `nginx_10_split_routing_auth_header_plus_backend_bug` | `hard` | 3 (`f3` after `f1,f2`) | `f1`: Nginx drops custom `X-Api-Token` header via `proxy_pass_request_headers off`; `f2`: `/admin/` location missing `proxy_pass` rewrite; `f3`: backend `/srv/app/server.py` checks wrong token env var name | `f1`: backend logs `Missing X-Api-Token`; `f2`: 404 on `/admin/stats`; `f3`: `401 Invalid token` + env config diff |

---

## 6. Future Stacks (Phase 1 Scaling — After Gate 0 Passes)

Once the 20 Gate-0 tasks pass and confirm **≥ +30 pt** `4B + L3` lift, reuse this exact contract for:
- **Train Stack 3 (`worker_redis_cron`):** Python background job worker + Redis queue + Cron scheduler.
- **Train Stack 4 (`duckdb_etl`):** DuckDB + CSV/Parquet ETL pipeline (corrupted encodings, schema drift, atomic output writes, cron/CLI runners).
- **Train Stack 5 (`build_git_linux`):** Makefile/CMake/Python packaging, Git merge/hook/submodule breakages, Linux file/PATH/symlink permissions.
- **Held-Out OOD Stack 6 (`ood_node_express`):** Node.js/Express + SQLite/Redis (NEVER trained on — primary OOD eval!).
- **Held-Out OOD Stack 7 (`ood_supervisor`):** Supervisord multi-process orchestration + logrotate + IPC sockets (NEVER trained on — primary OOD eval!).

---

## 7. Mandatory Self-Audit Checklist (Run Before Delivering Any Task)

Before outputting or committing a task, verify EVERY item:
1. [ ] **Completeness:** Zero `TODO`, zero `...` placeholders, zero truncated scripts. Every file is runnable as-is.
2. [ ] **G1 Isolation:** `Dockerfile` does NOT copy `solution/`, `verifier/`, `evidence_graph.yaml`, or `cheater_tests/`. `inject_faults.sh` is removed in the same `RUN` layer it executes in.
3. [ ] **G2 Determinism & Boot Speed:** Container boots in < 5s; `verify.py` **FAILS** on Turn 0; running `solve.sh` makes `verify.py` **PASS** (including a fresh service restart inside `verify.py`).
4. [ ] **G3 Evidence & Zero-Leak `L1`:**
   - Every fault has ≥ 1 `evidence` rule that matches ONLY in the broken state (never in clean state).
   - Every `L1` contains **zero** paths, filenames, config keys, or fix commands.
   - `L3` gives a clear, actionable repair that a 4B model can actually execute in ≤ 12 turns.
5. [ ] **G4 Anti-Cheat:** Every cheat in `cheater_tests/naive_cheats.sh` causes `verify.py` to exit `1`. `verify.py` uses **Python stdlib only** and performs a clean restart via `/opt/canonical_init/start.sh restart` before probing live behavior.
6. [ ] **Schema Validity:** `task.toml` and `evidence_graph.yaml` parse cleanly with standard TOML/YAML parsers and match Section 3 field names verbatim.
