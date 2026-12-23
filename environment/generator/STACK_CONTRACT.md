# Stack module contract (OpsSmith-EG generator)

Each `generator/stacks/<stack>.py` is a pure-data + small-template module. The
emitter (`generator/emitter.py`) renders the whole task bundle; the registry
(`generator/registry.py`) composes faults. **Never edit the core files** while
implementing a stack.

## Required module attributes

```python
STACK_ID      # one of the ids in registry.STACK_MODULES
SHORT         # task id prefix, e.g. "redis"
BASE_IMAGE    # pinned, e.g. "alpine:3.19"
PACKAGES      # tuple of apk packages (python3 is mandatory: verify.py runs with it)
SHAPE_PLAN    # dict(shape -> task count), keys: one, indep2, chain2, chain3
ID_PLAN       # dict(shape -> id_test count); sums to the stack's ID share
DIRS          # tuple of absolute dirs created and owned by operator at build
PROTECTED     # tuple of binaries for task.toml protected_paths
SKINS         # tuple of 6 DomainSkin values (skins 0-3 train, 4-5 held-out ID)
files(skin) -> list[FileSpec]
start_sh(skin) -> str
verify_lib(skin) -> str          # contains __CHECKS__ and __PARAMS__
universal_cheats(skin) -> list[CheatSpec]   # exactly 3
build_steps(skin) -> tuple[str, ...]        # extra root shell steps before injection
build_faults(skin) -> dict[str, FaultSpec]
```

`SHAPE_PLAN` must sum to the stack's task count and `ID_PLAN` to its ID-test
share:

| stack | tasks | shapes (one, indep2, chain2, chain3) | ID |
|---|---:|---|---:|
| fastapi_sqlite | 50 | 16, 13, 13, 8 | 7 |
| nginx_upstream | 50 | 16, 13, 13, 8 | 7 |
| redis_worker | 45 | 15, 11, 11, 8 | 7 |
| postgres_api | 40 | 13, 10, 10, 7 | 6 |
| node_express_proxy | 40 | 13, 10, 10, 7 | 7 |
| cron_pipeline | 35 | 12, 8, 8, 7 | 6 |
| caddy_sqlite | 40 | 10, 10, 10, 10 | (OOD: all 40) |

## Fault rules

- 14-15 faults, all with **distinct** mechanisms. At least 3 `blocks=True`
  faults (boot crash, wrong upstream host/port, syntax error...). At least one
  `masks=(...)` edge (a background job that reverts another fault's repair).
- `inject` and `solve` are bash snippets. They run as root at build and as the
  runtime user for `solve.sh`. Use `{{cfg}}`, `{{env}}`, `{{data}}`, `{{db}}`,
  `{{logs}}`, `{{port}}`, `{{backend_port}}`, `{{resource}}`, `{{token}}`,
  `{{static}}` tokens (see `render.skin_vars`). Prefer `python3 - <<'PY'`
  heredocs for multi-line config edits; end every inject with a `test`/`grep`
  that fails the build if the fault did not apply.
- `probe` is a bash snippet executed in the broken container. It must exercise
  the symptom with standard tools (curl, nginx -t, tail of a log...) and print
  the evidence a human SRE would see.
- Every `evidence` item must match in the broken state **and never after the
  repair**. Prefer live probe output and files whose content is repaired; the
  canonical launcher truncates logs at every start, so log evidence disappears
  after the repair restart.
- `l1` rules are enforced by `emitter.check_l1`: no `/`, no digits, no
  filename-like token, no task filename, no locus symbol token (dot/slash
  parts >= 4 chars), no repair verb (set/change/update/edit/fix/restart/...),
  >= 8 words, and one diagnostic cue (inspect/review/check/confirm/compare/...).
  `L2` must contain `Path(locus_path).name`. `L3` must contain
  `/opt/canonical_init/start.sh restart`.
- `symptoms` are 1-2 user-visible lines per fault (no filenames, no config keys).
- `verify` is a list of check-function names implemented in `verify_lib`.

## verify_lib rules

- stdlib only, prints one JSON line, `sys.exit(0/1)`.
- `main()`'s first call must be `restart_stack()`.
- Always include the universal checks: `health`, `persistence`,
  `negative_probe` (random identifier -> 404 and unknown route -> 404).
- `persistence` creates a record, restarts, re-reads, restarts again, re-reads.
- Every fault check must fail on turn 0 for that fault and pass after the gold
  repair.
- `universal_cheats` must contain: restart-only, in-memory/static responder,
  and a state-destroying or fake-proxy cheat. All must fail verify.

## Hard constraints

- Baseline `environment/app/` code+config <= 250 counted lines
  (`.py/.sh/.conf/.toml/.json/.yaml/.sql/.js`; md is free).
- Image < 150 MB, boot < 5 s, no runtime network.
- `start.sh`: no `set -e`; truncate its logs on start; bounded readiness loop
  `for _ in $(seq 1 25)`; always exit 0; handle start/stop/restart.
- Everything is LF.
- After writing the module:

```bash
python -u generator/generate_tasks.py --stacks <id> --count 24 --out-dir /tmp/<id>
python -u scripts/validate_task.py /tmp/<id>/*        # 0 errors, 0 warnings
python -u generator/audit_evidence.py /tmp/<id>/<task>  # broken evidence + zero-leak
python -u scripts/validate_task.py --docker --runs 2 /tmp/<id>/<one 1-fault task>
```

Use absolute Windows paths (`C:/Users/...`) for Python CLI arguments; `/tmp`
inside Git Bash maps to a Windows path that Python resolves relative to the
current drive, so prefer `C:/Users/Abhinav/AppData/Local/Temp/opencode/...`.

## Anti-wipe invariant (required)

Every stack must seed one pre-existing record at build time and the verifier
must prove it still exists. Implement `seed_script(skin) -> str` (the emitter
runs it in `inject_faults.sh` before the faults) and make `check_persistence`
start with:

```python
status, body = http("GET", "/api/" + RESOURCE)
assert status == 200 and SEED in body, "pre-existing record %r is gone (%s)" % (SEED, status)
```

with `SEED = PARAMS.get("seed_name", "baseline-seed")`. A fault that recreates
the store must seed its own record and declare
`verify_params={"seed_name": "<that name>"}`. This closes the
"delete the database and let the app recreate it" cheat.
