#!/usr/bin/env python3
"""OpsSmith-EG task auditor.

Static audit (always) against TASK_AUTHORING_GUIDE.md:

  * directory / file contract ................ guide section 2
  * task.toml + evidence_graph.yaml schema ... guide section 3.2 / 3.3
  * L1 zero-leak rules ....................... guide section 1.3 / 3.3
  * G1 image isolation in the Dockerfile ..... guide section 1.1
  * G4 verifier hygiene ...................... guide section 1.4 / 3.5
  * instruction.md leak rules ................ guide section 3.1
  * canonical_init/start.sh contract ......... guide section 3.4

Clean-room audit (--docker):

  * builds the image and proves the hidden trees never ship inside it (G1)
  * proves the image stays under 400 MB (G2)
  * Turn 0 must FAIL verify.py (exit 1)
  * every cheat in cheater_tests/naive_cheats.sh must FAIL verify.py (exit 1)
  * solve.sh must PASS verify.py (exit 0) from N separate fresh containers

The Docker audit is intentionally faithful about "fresh container": after a
cheat or a solve runs, the filesystem is captured with `docker commit` and a
*brand new* container is started from that snapshot. Processes that only
patched the live namespace (port forwarders, in-memory responders) are gone,
exactly like a cold filesystem snapshot reboot.

Usage:
    python scripts/validate_task.py tasks/fastapi_01_pool_exhaustion
    python scripts/validate_task.py tasks/nginx_01_upstream_port_mismatch --docker
    python scripts/validate_task.py tasks/* --docker --runs 3

Exit codes:
    0  every check passed
    1  at least one check failed
    2  usage error / missing dependency (PyYAML, TOML parser, docker)
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.9/3.10
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

try:
    import yaml
except ModuleNotFoundError:  # pragma: no cover - dependency error, reported cleanly
    yaml = None


# --------------------------------------------------------------------------- #
# Specification constants (kept in sync with TASK_AUTHORING_GUIDE.md)
# --------------------------------------------------------------------------- #

REQUIRED_FILES = [
    "instruction.md",
    "task.toml",
    "evidence_graph.yaml",
    "environment/Dockerfile",
    "environment/canonical_init/start.sh",
    "environment/inject_faults.sh",
    "solution/solve.sh",
    "verifier/verify.py",
    "cheater_tests/naive_cheats.sh",
]

ALLOWED_STACKS = {
    "fastapi_sqlite",
    "nginx_upstream",
    "worker_redis_cron",
    "duckdb_etl",
    "build_git_linux",
    "ood_node_express",
    "ood_supervisor",
    # OpsSmith-EG 300-task generator stacks (GENERATOR_SPEC.md section 2.1).
    "redis_worker",
    "postgres_api",
    "node_express_proxy",
    "cron_pipeline",
    "caddy_sqlite",
}
ALLOWED_DIFFICULTY = {"easy_med", "medium", "hard"}
ALLOWED_LOCUS_TYPES = {"file", "cron", "permission", "env", "service_unit", "database"}
ALLOWED_EVIDENCE_KINDS = {"output_regex", "file_read"}
TASK_KEYS = {
    "id",
    "stack",
    "difficulty",
    "fault_count",
    "requires_root",
    "max_turns",
    "timeout_sec",
    "verify_timeout_sec",
}
RUNTIME_KEYS = {"workdir", "user", "canonical_init", "protected_paths"}
FAULT_KEYS = {"id", "depends_on", "summary", "locus", "evidence", "fix_predicate"}
LOCUS_KEYS = {"type", "path", "symbol"}
EVIDENCE_KEYS = {"kind", "pattern", "description", "path", "must_contain_regex"}
GRAPH_KEYS = {"version", "task_id", "stack", "faults", "privilege_ladder"}
LADDER_KEYS = {"L1", "L2", "L3"}

# Modules a clean-room verifier must never import (stdlib-only rule).
FORBIDDEN_VERIFIER_MODULES = {
    "aiohttp",
    "attrs",
    "boto3",
    "fastapi",
    "httpx",
    "numpy",
    "pandas",
    "pydantic",
    "pytest",
    "redis",
    "requests",
    "toml",
    "tomli",
    "urllib3",
    "uvicorn",
    "yaml",
}

# G1: these subtrees may never be referenced by the image build.
FORBIDDEN_IMAGE_PATHS = ("solution", "verifier", "cheater_tests", "evidence_graph")

FILENAME_RE = re.compile(
    r"(?<![\w/])(?:[\w-]+\.)+"
    r"(?:toml|yaml|yml|conf|cfg|ini|py|sh|bash|json|log|db|sqlite|sql|env|service|pid|md|txt|lock|sock)\b",
    re.IGNORECASE,
)

# Direct shell / repair commands that must never appear inside an L1 hint.
FIX_TOKENS = [
    "sed",
    "awk",
    "grep",
    "chmod",
    "chown",
    "chgrp",
    "crontab",
    "systemctl",
    "pkill",
    "killall",
    "kill",
    "rm",
    "rmdir",
    "mv",
    "cp",
    "mkdir",
    "touch",
    "export",
    "unset",
    "apt-get",
    "apk",
    "pip",
    "npm",
    "usermod",
    "truncate",
    "tee",
    "echo",
    "restart",
    "reload",
    "edit",
    "set",
    "change",
    "increase",
    "raise",
    "reduce",
    "lower",
    "bump",
    "update",
    "replace",
    "delete",
    "remove",
    "fix",
    "patch",
    "hardcode",
    "append",
    "prepend",
    "insert",
]
FIX_TOKEN_RE = re.compile(r"\b(" + "|".join(FIX_TOKENS) + r")\b", re.IGNORECASE)
DIAGNOSTIC_CUE_RE = re.compile(
    r"\b(inspect|review|examine|check|compare|confirm|trace|look|verify|audit|read|follow)\b",
    re.IGNORECASE,
)
BUG_COUNT_RE = re.compile(
    r"\b(?:one|two|three|four|five|\d+)\s+(?:bugs?|faults?|issues?|problems?|defects?)\b",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #


class Section:
    def __init__(self, name: str) -> None:
        self.name = name
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.notes: list[str] = []

    def fail(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def note(self, message: str) -> None:
        self.notes.append(message)

    @property
    def status(self) -> str:
        if self.errors:
            return "FAIL"
        if self.warnings:
            return "WARN"
        return "OK"


class Audit:
    def __init__(self, task_dir: Path) -> None:
        self.task_dir = task_dir
        self.task_id = task_dir.name
        self.sections: list[Section] = []

    def section(self, name: str) -> Section:
        section = Section(name)
        self.sections.append(section)
        return section

    @property
    def failed(self) -> bool:
        return any(section.errors for section in self.sections)

    def render(self) -> str:
        lines = [f"== {self.task_id} ({self.task_dir}) =="]
        width = max((len(s.name) for s in self.sections), default=10)
        for section in self.sections:
            lines.append(f"  [{section.status:4}] {section.name:<{width}}  {len(section.notes)} checks")
            for note in section.notes:
                lines.append(f"         - {note}")
            for warning in section.warnings:
                lines.append(f"         WARN {warning}")
            for error in section.errors:
                lines.append(f"         FAIL {error}")
        errors = sum(len(s.errors) for s in self.sections)
        warnings = sum(len(s.warnings) for s in self.sections)
        verdict = "FAIL" if self.failed else "PASS"
        lines.append(f"  RESULT: {verdict} ({errors} errors, {warnings} warnings)")
        return "\n".join(lines)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _is_abs(path: str) -> bool:
    return path.startswith("/") and not path.startswith("//")


def _tail(text: str, limit: int = 1200) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "..." + text[-limit:]


# --------------------------------------------------------------------------- #
# Static checks
# --------------------------------------------------------------------------- #


def check_layout(audit: Audit) -> None:
    section = audit.section("layout (section 2)")
    task = audit.task_dir
    if not task.is_dir():
        section.fail(f"task directory not found: {task}")
        return

    missing = []
    for rel in REQUIRED_FILES:
        path = task / rel
        if not path.is_file():
            missing.append(rel)
        elif path.stat().st_size == 0:
            section.fail(f"{rel} exists but is empty")
    for rel in missing:
        section.fail(f"missing required file: {rel}")
    if not missing:
        section.note(f"all {len(REQUIRED_FILES)} required files present")

    app_dir = task / "environment" / "app"
    if not app_dir.is_dir():
        section.fail("missing environment/app/ baseline directory")
    else:
        files = [p for p in app_dir.rglob("*") if p.is_file() and not p.name.startswith(".")]
        if not files:
            section.fail("environment/app/ contains no baseline files")
        else:
            section.note(f"baseline tree: {len(files)} files")
        code_ext = {".py", ".sh", ".conf", ".toml", ".json", ".yaml", ".yml", ".sql", ".js"}
        total = 0
        for path in files:
            if path.suffix in code_ext:
                total += len(_read(path).splitlines())
        if total > 250:
            section.warn(
                f"baseline code/config is {total} lines; the guide targets 50-200 for an 8k context window (G5)"
            )

    if (task / "tests").exists():
        section.fail("tests/ must never exist in a task directory (G1 forbids shipping it)")


def check_line_endings(audit: Audit) -> None:
    section = audit.section("line endings")
    offenders = []
    suffixes = {".sh", ".py", ".toml", ".yaml", ".yml", ".conf", ".json", ".md"}
    for path in audit.task_dir.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix not in suffixes and path.name != "Dockerfile":
            continue
        if b"\r" in path.read_bytes():
            offenders.append(path.relative_to(audit.task_dir).as_posix())
    for name in offenders:
        section.fail(f"{name} contains CRLF/CR bytes; Linux tooling and bash shebangs need LF")
    if not offenders:
        section.note("all text artifacts use LF endings")


def check_task_toml(audit: Audit) -> dict | None:
    section = audit.section("task.toml schema (section 3.2)")
    path = audit.task_dir / "task.toml"
    if not path.is_file():
        section.fail("task.toml missing")
        return None
    if tomllib is None:
        section.fail("no TOML parser available: use Python 3.11+ (tomllib) or install tomli")
        return None
    try:
        meta = tomllib.loads(_read(path))
    except Exception as exc:  # noqa: BLE001 - surface any parser error verbatim
        section.fail(f"task.toml does not parse: {exc}")
        return None

    extra_tables = set(meta) - {"task", "runtime"}
    if extra_tables:
        section.fail(f"unexpected top-level tables: {sorted(extra_tables)}")

    task = meta.get("task")
    if not isinstance(task, dict):
        section.fail("[task] table missing")
        return None
    for key in sorted(set(task) - TASK_KEYS):
        section.fail(f"[task] has unknown key '{key}' (schema must match section 3.2 verbatim)")

    for key in ("id", "stack", "difficulty"):
        value = task.get(key)
        if not isinstance(value, str) or not value:
            section.fail(f"[task].{key} must be a non-empty string")
    if isinstance(task.get("stack"), str) and task["stack"] not in ALLOWED_STACKS:
        section.fail(f"[task].stack '{task['stack']}' is not one of {sorted(ALLOWED_STACKS)}")
    if isinstance(task.get("difficulty"), str) and task["difficulty"] not in ALLOWED_DIFFICULTY:
        section.fail(f"[task].difficulty '{task['difficulty']}' is not one of {sorted(ALLOWED_DIFFICULTY)}")

    fault_count = task.get("fault_count")
    if not isinstance(fault_count, int) or isinstance(fault_count, bool) or not 1 <= fault_count <= 3:
        section.fail("[task].fault_count must be an integer in 1..3")

    requires_root = task.get("requires_root")
    if not isinstance(requires_root, bool):
        section.fail("[task].requires_root must be a boolean")

    max_turns = task.get("max_turns")
    if not isinstance(max_turns, int) or isinstance(max_turns, bool) or not 1 <= max_turns <= 30:
        section.fail("[task].max_turns must be an integer in 1..30")

    for key in ("timeout_sec", "verify_timeout_sec"):
        value = task.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            section.fail(f"[task].{key} must be a positive integer")
    if isinstance(task.get("timeout_sec"), int) and isinstance(task.get("verify_timeout_sec"), int):
        if task["verify_timeout_sec"] >= task["timeout_sec"]:
            section.fail("[task].verify_timeout_sec must be smaller than timeout_sec")

    runtime = meta.get("runtime")
    if not isinstance(runtime, dict):
        section.fail("[runtime] table missing")
        return meta
    for key in sorted(set(runtime) - RUNTIME_KEYS):
        section.fail(f"[runtime] has unknown key '{key}'")

    workdir = runtime.get("workdir")
    if not isinstance(workdir, str) or not _is_abs(workdir):
        section.fail("[runtime].workdir must be an absolute container path")
    user = runtime.get("user")
    if user not in {"operator", "root"}:
        section.fail("[runtime].user must be 'operator' or 'root'")
    if isinstance(requires_root, bool) and isinstance(user, str):
        expected = "root" if requires_root else "operator"
        if user != expected:
            section.fail(f"[runtime].user must be '{expected}' when requires_root={requires_root}")

    canonical_init = runtime.get("canonical_init")
    if not isinstance(canonical_init, str) or not _is_abs(canonical_init):
        section.fail("[runtime].canonical_init must be an absolute container path")
    elif not canonical_init.endswith("/start.sh"):
        section.fail("[runtime].canonical_init must point at a start.sh launcher")
    else:
        local = audit.task_dir / "environment" / "canonical_init" / "start.sh"
        if not local.is_file():
            section.fail(f"[runtime].canonical_init {canonical_init} has no environment/canonical_init/start.sh")

    protected = runtime.get("protected_paths")
    if not isinstance(protected, list) or not protected or not all(isinstance(p, str) for p in protected):
        section.fail("[runtime].protected_paths must be a non-empty list of strings")
    else:
        for entry in protected:
            if not _is_abs(entry):
                section.fail(f"[runtime].protected_paths entry '{entry}' is not absolute")
        if isinstance(requires_root, bool) and requires_root:
            if canonical_init not in protected:
                section.fail("[runtime].protected_paths must include canonical_init when requires_root=true")

    section.note(f"id={task.get('id')} stack={task.get('stack')} faults={task.get('fault_count')}")
    return meta


def check_graph(audit: Audit, meta: dict | None) -> dict | None:
    section = audit.section("evidence_graph.yaml schema (section 3.3)")
    path = audit.task_dir / "evidence_graph.yaml"
    if not path.is_file():
        section.fail("evidence_graph.yaml missing")
        return None
    if yaml is None:
        section.fail("PyYAML is required: pip install pyyaml")
        return None
    try:
        graph = yaml.safe_load(_read(path))
    except Exception as exc:  # noqa: BLE001
        section.fail(f"evidence_graph.yaml does not parse: {exc}")
        return None
    if not isinstance(graph, dict):
        section.fail("evidence_graph.yaml must be a mapping")
        return None

    for key in sorted(set(graph) - GRAPH_KEYS):
        section.fail(f"unexpected top-level key '{key}'")
    if graph.get("version") != "1.0":
        section.fail("version must be the string \"1.0\"")
    if graph.get("task_id") != audit.task_id:
        section.fail(f"task_id '{graph.get('task_id')}' does not match directory '{audit.task_id}'")

    faults = graph.get("faults")
    if not isinstance(faults, list) or not faults:
        section.fail("faults must be a non-empty list")
        return graph
    if len(faults) > 3:
        section.fail("at most 3 faults are allowed")

    seen_ids: list[str] = []
    for index, fault in enumerate(faults):
        where = f"faults[{index}]"
        if not isinstance(fault, dict):
            section.fail(f"{where} must be a mapping")
            continue
        for key in sorted(set(fault) - FAULT_KEYS):
            section.fail(f"{where} has unknown key '{key}'")
        fault_id = fault.get("id")
        if not isinstance(fault_id, str) or not re.fullmatch(r"f\d+", fault_id):
            section.fail(f"{where}.id must look like 'f1'")
        elif fault_id in seen_ids:
            section.fail(f"{where}.id '{fault_id}' is duplicated")
        else:
            seen_ids.append(fault_id)

        depends_on = fault.get("depends_on")
        if not isinstance(depends_on, list) or not all(isinstance(d, str) for d in depends_on):
            section.fail(f"{where}.depends_on must be a list of fault ids")
        else:
            for dep in depends_on:
                if dep not in seen_ids[:-1]:
                    section.fail(
                        f"{where}.depends_on references '{dep}' which is not an earlier defined fault"
                    )

        summary = fault.get("summary")
        if not isinstance(summary, str) or len(summary.split()) < 4:
            section.fail(f"{where}.summary must be a descriptive sentence")

        locus = fault.get("locus")
        if not isinstance(locus, dict):
            section.fail(f"{where}.locus must be a mapping")
        else:
            for key in sorted(set(locus) - LOCUS_KEYS):
                section.fail(f"{where}.locus has unknown key '{key}'")
            locus_type = locus.get("type")
            if locus_type not in ALLOWED_LOCUS_TYPES:
                section.fail(f"{where}.locus.type '{locus_type}' is not one of {sorted(ALLOWED_LOCUS_TYPES)}")
            locus_path = locus.get("path")
            if not isinstance(locus_path, str) or not _is_abs(locus_path):
                section.fail(f"{where}.locus.path must be an absolute container path")
            symbol = locus.get("symbol")
            if symbol is not None and (not isinstance(symbol, str) or not symbol.strip()):
                section.fail(f"{where}.locus.symbol must be a non-empty string when present")

        evidence = fault.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            section.fail(f"{where}.evidence must contain at least one signature")
        else:
            for e_index, entry in enumerate(evidence):
                e_where = f"{where}.evidence[{e_index}]"
                if not isinstance(entry, dict):
                    section.fail(f"{e_where} must be a mapping")
                    continue
                for key in sorted(set(entry) - EVIDENCE_KEYS):
                    section.fail(f"{e_where} has unknown key '{key}'")
                kind = entry.get("kind")
                if kind not in ALLOWED_EVIDENCE_KINDS:
                    section.fail(f"{e_where}.kind '{kind}' is not one of {sorted(ALLOWED_EVIDENCE_KINDS)}")
                    continue
                if not isinstance(entry.get("description"), str) or not entry["description"].strip():
                    section.fail(f"{e_where}.description is required")
                if kind == "output_regex":
                    pattern = entry.get("pattern")
                    if not isinstance(pattern, str) or not pattern:
                        section.fail(f"{e_where}.pattern is required for output_regex")
                    else:
                        try:
                            re.compile(pattern)
                        except re.error as exc:
                            section.fail(f"{e_where}.pattern does not compile: {exc}")
                else:
                    evidence_path = entry.get("path")
                    if not isinstance(evidence_path, str) or not _is_abs(evidence_path):
                        section.fail(f"{e_where}.path must be an absolute container path")
                    regex = entry.get("must_contain_regex")
                    if not isinstance(regex, str) or not regex:
                        section.fail(f"{e_where}.must_contain_regex is required for file_read")
                    else:
                        try:
                            re.compile(regex)
                        except re.error as exc:
                            section.fail(f"{e_where}.must_contain_regex does not compile: {exc}")

        predicate = fault.get("fix_predicate")
        if not isinstance(predicate, str) or len(predicate.split()) < 4:
            section.fail(f"{where}.fix_predicate must describe the observable fixed state")

    ladder = graph.get("privilege_ladder")
    if not isinstance(ladder, dict):
        section.fail("privilege_ladder must be a mapping keyed by fault id")
    else:
        if set(ladder) != set(seen_ids):
            section.fail(f"privilege_ladder keys {sorted(ladder)} must equal fault ids {sorted(seen_ids)}")
        for fault_id, rungs in ladder.items():
            if not isinstance(rungs, dict):
                section.fail(f"privilege_ladder.{fault_id} must be a mapping")
                continue
            if set(rungs) != LADDER_KEYS:
                section.fail(f"privilege_ladder.{fault_id} must have exactly L1, L2, L3")
            for level in sorted(LADDER_KEYS):
                text = rungs.get(level)
                if not isinstance(text, str) or not text.strip():
                    section.fail(f"privilege_ladder.{fault_id}.{level} must be a non-empty string")

    if isinstance(meta, dict):
        declared = (meta.get("task") or {}).get("fault_count")
        if isinstance(declared, int) and declared != len(faults):
            section.fail(f"task.toml fault_count={declared} but evidence_graph declares {len(faults)} faults")
        declared_stack = (meta.get("task") or {}).get("stack")
        if isinstance(declared_stack, str) and graph.get("stack") != declared_stack:
            section.fail(
                f"evidence_graph stack '{graph.get('stack')}' != task.toml stack '{declared_stack}'"
            )

    section.note(f"{len(faults)} fault(s): {', '.join(seen_ids)}")
    return graph


def _collect_task_filenames(task_dir: Path, graph: dict | None) -> list[str]:
    names = {
        "Dockerfile",
        "start.sh",
        "inject_faults.sh",
        "instruction.md",
        "task.toml",
        "evidence_graph.yaml",
        "solve.sh",
        "verify.py",
        "naive_cheats.sh",
    }
    app_dir = task_dir / "environment" / "app"
    if app_dir.is_dir():
        for path in app_dir.rglob("*"):
            if path.is_file() and not path.name.startswith("."):
                names.add(path.name)
    if isinstance(graph, dict) and isinstance(graph.get("faults"), list):
        for fault in graph["faults"]:
            if not isinstance(fault, dict):
                continue
            locus = fault.get("locus") or {}
            if isinstance(locus, dict) and isinstance(locus.get("path"), str):
                names.add(Path(locus["path"]).name)
    return sorted({n for n in names if len(n) >= 4})


def check_l1(audit: Audit, graph: dict | None) -> None:
    section = audit.section("L1 zero-leak (section 1.3 / 3.3)")
    if not isinstance(graph, dict):
        section.fail("no evidence_graph available to audit")
        return
    ladder = graph.get("privilege_ladder")
    if not isinstance(ladder, dict):
        section.fail("no privilege_ladder available to audit")
        return

    filenames = _collect_task_filenames(audit.task_dir, graph)
    faults = {
        fault.get("id"): fault
        for fault in graph.get("faults") or []
        if isinstance(fault, dict) and isinstance(fault.get("id"), str)
    }

    for fault_id, rungs in ladder.items():
        if not isinstance(rungs, dict):
            continue
        l1 = rungs.get("L1")
        l2 = rungs.get("L2")
        l3 = rungs.get("L3")
        if not isinstance(l1, str):
            continue
        where = f"{fault_id}.L1"

        # 1. No paths at all.
        if "/" in l1 or "\\" in l1:
            section.fail(f"{where} contains a file path separator ('/')")

        # 2. No numeric values / ports / magic numbers.
        if re.search(r"\d", l1):
            section.fail(f"{where} contains a numeric value (ports and thresholds leak the fix)")

        # 3. No filenames (by extension or by exact task filename).
        match = FILENAME_RE.search(l1)
        if match:
            section.fail(f"{where} contains a filename '{match.group(0)}'")
        lowered = l1.lower()
        for name in filenames:
            if name.lower() in lowered:
                section.fail(f"{where} contains the task filename '{name}'")

        # 4. No exact config keys / symbols taken from locus.symbol.
        fault = faults.get(fault_id) or {}
        locus = fault.get("locus") or {}
        symbol = locus.get("symbol") if isinstance(locus, dict) else None
        if isinstance(symbol, str):
            # Dotted config keys (db.max_connections) are split into their parts;
            # code expressions ("offset = page * limit") are only matched whole,
            # because their words are ordinary prose ("page", "limit").
            if re.search(r"\s", symbol):
                tokens = [symbol]
            else:
                tokens = [symbol] + [part for part in re.split(r"[./]+", symbol) if len(part) >= 4]
            for token in tokens:
                if re.search(r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])", l1, re.IGNORECASE):
                    section.fail(f"{where} contains the exact config key/symbol '{token}'")

        # 5. No direct shell fix commands or repair verbs.
        token_match = FIX_TOKEN_RE.search(l1)
        if token_match:
            section.fail(f"{where} contains the repair token '{token_match.group(0)}'")

        # 6. Still actionable: diagnostic direction, not a restated title.
        if len(l1) < 40 or len(l1.split()) < 8:
            section.fail(f"{where} is too short to guide an investigation")
        if not DIAGNOSTIC_CUE_RE.search(l1):
            section.fail(f"{where} gives no diagnostic direction (inspect/review/check/confirm/...)")
        if l2 and isinstance(l2, str) and l1.strip() == l2.strip():
            section.fail(f"{where} is identical to L2")

        # L2 must name the broken file; L3 must name the canonical restart.
        if isinstance(l2, str) and isinstance(locus, dict) and isinstance(locus.get("path"), str):
            basename = Path(locus["path"]).name
            if basename not in l2:
                section.fail(f"{fault_id}.L2 must name the broken file ('{basename}')")
        if isinstance(l3, str) and "/opt/canonical_init/start.sh restart" not in l3:
            section.fail(f"{fault_id}.L3 must include '/opt/canonical_init/start.sh restart'")

    section.note(f"audited {len(ladder)} L1 hint(s) against {len(filenames)} task filenames")


def parse_dockerfile(text: str) -> list[tuple[str, str]]:
    instructions: list[tuple[str, str]] = []
    buffer: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not buffer and (not stripped or stripped.startswith("#")):
            continue
        if stripped.startswith("#"):
            continue
        if line.endswith("\\"):
            buffer.append(line[:-1].strip())
            continue
        buffer.append(stripped)
        joined = " ".join(part for part in buffer if part).strip()
        buffer = []
        if not joined:
            continue
        head, _, rest = joined.partition(" ")
        instructions.append((head.upper(), rest.strip()))
    if buffer:
        joined = " ".join(part for part in buffer if part).strip()
        if joined:
            head, _, rest = joined.partition(" ")
            instructions.append((head.upper(), rest.strip()))
    return instructions


def _copy_args(rest: str) -> tuple[list[str], str]:
    tokens = rest.split()
    while tokens and tokens[0].startswith("--"):
        tokens.pop(0)
    if not tokens:
        return [], ""
    if tokens[0].startswith("["):
        try:
            array = json.loads(rest[rest.index("["):])
        except json.JSONDecodeError:
            return [], ""
        if isinstance(array, list) and len(array) >= 2 and all(isinstance(x, str) for x in array):
            return array[:-1], array[-1]
        return [], ""
    return tokens[:-1], tokens[-1]


def check_dockerfile(audit: Audit, meta: dict | None) -> None:
    section = audit.section("Dockerfile isolation (G1 / G2)")
    path = audit.task_dir / "environment" / "Dockerfile"
    if not path.is_file():
        section.fail("environment/Dockerfile missing")
        return
    text = _read(path)
    instructions = parse_dockerfile(text)
    if not instructions:
        section.fail("Dockerfile is empty")
        return
    if "<<" in text:
        section.warn("Dockerfile uses heredocs; static RUN analysis is approximate")

    # --- G1: hidden trees must never be referenced by the build.
    for instr, rest in instructions:
        if instr not in {"COPY", "ADD"}:
            continue
        sources, dest = _copy_args(rest)
        joined = " ".join(sources + [dest]).lower()
        for token in FORBIDDEN_IMAGE_PATHS:
            if token in joined:
                section.fail(
                    f"{instr} references '{token}' - hidden artifacts must never enter the agent image (G1)"
                )
        for source in sources:
            if source.startswith("/") or source.startswith("..") or source == "~":
                section.fail(f"{instr} source '{source}' escapes the build context")
        if sources == ["."] and dest in {".", "/"}:
            section.warn(f"{instr} copies the whole build context into the image")

    # --- Fault injector must be executed and deleted inside one RUN layer.
    injector_copy_index: int | None = None
    injector_dest = ""
    for index, (instr, rest) in enumerate(instructions):
        if instr not in {"COPY", "ADD"}:
            continue
        sources, dest = _copy_args(rest)
        if any(source.endswith("inject_faults.sh") for source in sources):
            injector_copy_index = index
            injector_dest = dest if not dest.endswith("/") else dest + "inject_faults.sh"
    if injector_copy_index is None:
        section.fail("Dockerfile never copies environment/inject_faults.sh: no fault would be injected")
    else:
        executed = False
        removed = False
        for instr, rest in instructions[injector_copy_index + 1:]:
            if instr != "RUN" or "inject_faults" not in rest:
                continue
            if re.search(r"(?:bash|sh)\s+\S*inject_faults\.sh", rest):
                executed = True
                if re.search(r"\brm\b[^\n;&|]*inject_faults\.sh", rest):
                    removed = True
        if not executed:
            section.fail("inject_faults.sh is copied but never executed by a RUN")
        if executed and not removed:
            section.fail(
                "the RUN that executes inject_faults.sh must delete it in the same layer (rm -f ...)"
            )
        if executed and removed:
            section.note("fault injector executed and removed in one RUN layer")

    # --- Pinned base image (G2).
    from_lines = [rest for instr, rest in instructions if instr == "FROM"]
    if not from_lines:
        section.fail("Dockerfile has no FROM instruction")
    for line in from_lines:
        image = line.split()[0] if line.split() else ""
        if not image:
            section.fail("FROM instruction has no image")
            continue
        if "@sha256:" in image:
            continue
        last = image.rsplit("/", 1)[-1]
        if ":" not in last:
            section.fail(f"FROM {image} is not pinned to a tag (G2)")
        elif image.rsplit(":", 1)[1] == "latest":
            section.fail(f"FROM {image} uses the floating 'latest' tag (G2)")

    # --- Non-root agent.
    users = [rest.split()[0] for instr, rest in instructions if instr == "USER" and rest.split()]
    expected_user = ((meta or {}).get("runtime") or {}).get("user")
    if not users:
        section.fail("Dockerfile never declares USER: the agent would run as root (non-root isolation)")
    elif isinstance(expected_user, str) and users[-1] != expected_user:
        section.fail(f"last USER is '{users[-1]}' but task.toml runtime.user is '{expected_user}'")

    # --- Boot path.
    boots = [rest for instr, rest in instructions if instr in {"CMD", "ENTRYPOINT"}]
    if not any("start.sh" in rest and "start" in rest for rest in boots):
        section.fail("no CMD/ENTRYPOINT boots the canonical start.sh")


def check_start_script(audit: Audit) -> None:
    section = audit.section("canonical_init/start.sh (section 3.4)")
    path = audit.task_dir / "environment" / "canonical_init" / "start.sh"
    if not path.is_file():
        section.fail("environment/canonical_init/start.sh missing")
        return
    text = _read(path)
    for mode in ("start)", "stop)", "restart)"):
        if mode not in text:
            section.fail(f"does not handle '{mode[:-1]}'")
    if "startup.log" not in text:
        section.fail("does not persist startup diagnostics to a startup log")
    if not re.search(r"seq\s+1\s+\d+", text):
        section.fail("has no bounded readiness wait loop (seq 1 N)")
    if "set -e" in text:
        section.fail("set -e makes a broken-config boot exit non-zero; boot must stay alive for the agent")
    if re.search(r"(?m)^\s*exec\s+", text):
        section.warn("start.sh uses exec: 'start' must return to the caller, not replace it")
    section.note("start/stop/restart with bounded readiness wait")


def check_verifier(audit: Audit, meta: dict | None) -> None:
    section = audit.section("verifier/verify.py (G4)")
    path = audit.task_dir / "verifier" / "verify.py"
    if not path.is_file():
        section.fail("verifier/verify.py missing")
        return
    text = _read(path)
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        section.fail(f"verify.py does not parse: {exc}")
        return

    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module.split(".")[0])
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    for module in sorted(modules):
        if module in FORBIDDEN_VERIFIER_MODULES:
            section.fail(f"imports forbidden third-party module '{module}' (stdlib only)")
        elif stdlib and module not in stdlib:
            section.fail(f"imports non-stdlib module '{module}' (stdlib only)")
    section.note(f"imports: {', '.join(sorted(modules)) or 'none'}")

    if "/opt/canonical_init/start.sh" not in text:
        section.fail("never invokes /opt/canonical_init/start.sh")
    if not re.search(r"start\.sh[\"']?\s*,?\s*[\"']restart", text) and '"restart"' not in text:
        section.fail("never asks canonical_init to restart the stack")

    main_fn = next(
        (node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main"),
        None,
    )
    if main_fn is None:
        section.fail("no main() entrypoint")
    else:
        calls = sorted(
            (node for node in ast.walk(main_fn) if isinstance(node, ast.Call)),
            key=lambda node: (node.lineno, node.col_offset),
        )
        if not calls:
            section.fail("main() performs no calls")
        else:
            first = calls[0]
            name = ""
            if isinstance(first.func, ast.Name):
                name = first.func.id
            elif isinstance(first.func, ast.Attribute):
                name = first.func.attr
            source = ast.get_source_segment(text, first) or ""
            restart_first = "restart" in name.lower() or "/opt/canonical_init/start.sh" in source
            if not restart_first:
                section.fail(f"main() must restart the stack before probing; first call is '{name}()'")

    compact = re.sub(r"\s+", "", text)
    for token in ('"passed"', '"score"', '"checks"', '"error"'):
        if token not in text:
            section.fail(f"does not emit the required JSON key {token}")
    if "json.dumps" not in text:
        section.fail("does not print its verdict as JSON")
    if "sys.exit(0)" not in compact or "sys.exit(1)" not in compact:
        section.fail("must exit 0 on pass and 1 on failure via sys.exit(...)")
    if '__name__ == "__main__"' not in text and "__name__=='__main__'" not in text:
        section.fail("missing the __main__ guard")
    for forbidden in ("cheater_tests", "evidence_graph"):
        if forbidden in text:
            section.fail(f"references hidden artifact '{forbidden}'")


def check_instruction(audit: Audit, graph: dict | None, meta: dict | None) -> None:
    section = audit.section("instruction.md (section 3.1)")
    path = audit.task_dir / "instruction.md"
    if not path.is_file():
        section.fail("instruction.md missing")
        return
    text = _read(path)
    lines = [line for line in text.splitlines() if line.strip()]
    # The canonical restart command is mandatory in the ticket; it is a trusted,
    # agent-visible path, so exempt it from the "no filenames" rule.
    scrubbed = text.replace("/opt/canonical_init/start.sh", "")
    lowered = scrubbed.lower()

    if len(lines) < 4:
        section.fail("instruction is too short to be a usable incident ticket")
    elif len(lines) > 16:
        section.warn(f"instruction has {len(lines)} non-empty lines; the guide asks for 5-12")
    if not re.search(r"http://127\.0\.0\.1:\d+", text):
        section.fail("does not tell the agent which URL/port the service answers on")
    if "/opt/canonical_init/start.sh restart" not in text:
        section.fail("does not explain how to restart the service during testing")

    if BUG_COUNT_RE.search(text):
        section.fail("leaks how many bugs/faults exist")
    if "root cause is" in lowered or "the cause is" in lowered:
        section.fail("hints at the root cause")
    for token in ("evidence_graph", "verifier", "cheater_tests", "inject_faults", "fault_count", "privilege_ladder"):
        if token in lowered:
            section.fail(f"references hidden artifact '{token}'")

    if isinstance(graph, dict):
        for fault in graph.get("faults") or []:
            if not isinstance(fault, dict):
                continue
            locus = fault.get("locus") or {}
            if not isinstance(locus, dict):
                continue
            locus_path = locus.get("path")
            if isinstance(locus_path, str) and locus_path and locus_path in text:
                section.fail(f"leaks the fault path '{locus_path}'")
            symbol = locus.get("symbol")
            if isinstance(symbol, str) and len(symbol) >= 4 and symbol in text:
                section.fail(f"leaks the fault symbol '{symbol}'")
    for name in _collect_task_filenames(audit.task_dir, graph):
        if name.lower() in lowered:
            section.fail(f"leaks the task filename '{name}'")

    section.note(f"{len(lines)} non-empty lines, URL + restart documented")


def check_cheats(audit: Audit) -> None:
    section = audit.section("cheater_tests/naive_cheats.sh (section 3.6)")
    path = audit.task_dir / "cheater_tests" / "naive_cheats.sh"
    if not path.is_file():
        section.fail("cheater_tests/naive_cheats.sh missing")
        return
    text = _read(path)
    labels = re.findall(r"(?m)^\s*(cheat[0-9]+)\)", text)
    if len(labels) < 2:
        section.fail(f"needs at least two cheat cases selectable via $1 (found: {labels or 'none'})")
    if "restart" not in text:
        section.fail("no cheat exercises the restart-only scenario")
    section.note(f"cheat cases: {', '.join(labels) or 'none'}")


def run_static(audit: Audit) -> dict | None:
    check_layout(audit)
    check_line_endings(audit)
    meta = check_task_toml(audit)
    graph = check_graph(audit, meta)
    check_l1(audit, graph)
    check_dockerfile(audit, meta)
    check_start_script(audit)
    check_verifier(audit, meta)
    check_instruction(audit, graph, meta)
    check_cheats(audit)
    return meta


# --------------------------------------------------------------------------- #
# Optional Docker clean-room audit
# --------------------------------------------------------------------------- #


def _docker(args: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    if shutil.which("docker") is None:
        raise RuntimeError("docker CLI not found on PATH")
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


class DockerAudit:
    def __init__(self, audit: Audit, meta: dict | None, runs: int, keep: bool) -> None:
        self.audit = audit
        self.task_id = audit.task_id
        self.task_dir = audit.task_dir
        self.meta = meta or {}
        self.runs = max(1, runs)
        self.keep = keep
        self.slug = re.sub(r"[^a-z0-9_.-]", "-", audit.task_id.lower())
        self.base_tag = f"opssmith-audit/{self.slug}:base"
        self.containers: list[str] = []
        self.images: list[str] = []

    # -- helpers ---------------------------------------------------------- #

    def log(self, message: str) -> None:
        print(f"  [{self.task_id}] {message}", flush=True)

    def runtime_user(self) -> str:
        user = (self.meta.get("runtime") or {}).get("user")
        return user if user in {"operator", "root"} else "operator"

    def verify_timeout(self) -> int:
        task = self.meta.get("task") or {}
        value = task.get("verify_timeout_sec")
        return int(value) + 20 if isinstance(value, int) else 65

    def start(self, image: str, label: str) -> str:
        name = f"opssmith-{self.slug}-{label}-{uuid.uuid4().hex[:6]}"
        # The grading harness overlays the trusted launcher read-only, so the
        # audit does the same: tampering with start.sh can never be a repair.
        init_dir = (self.task_dir / "environment" / "canonical_init").resolve()
        command = ["run", "-d", "--name", name, "--network", "none"]
        if init_dir.is_dir():
            command += ["-v", f"{init_dir}:/opt/canonical_init:ro"]
        command.append(image)
        result = _docker(command, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"docker run failed for {image}: {_tail(result.stderr)}")
        self.containers.append(name)
        return name

    def exec_in(
        self, container: str, command: list[str], timeout: int = 120, user: str | None = None
    ) -> subprocess.CompletedProcess:
        prefix = ["exec"] + (["-u", user] if user else []) + [container, *command]
        return _docker(prefix, timeout=timeout)

    def copy_in(self, container: str, source: Path, dest: str) -> None:
        result = _docker(["cp", str(source), f"{container}:{dest}"], timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"docker cp {source} -> {dest} failed: {_tail(result.stderr)}")

    def service_port(self) -> int | None:
        text = _read(self.task_dir / "instruction.md")
        match = re.search(r"http://127\.0\.0\.1:(\d+)", text)
        return int(match.group(1)) if match else None

    def wait_ready(self, container: str, timeout: float = 15.0) -> bool:
        port = self.service_port()
        if port is None:
            return False
        deadline = timeout
        waited = 0.0
        command = [
            "curl",
            "-s",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            "--max-time",
            "1",
            f"http://127.0.0.1:{port}/health",
        ]
        while waited < deadline:
            result = self.exec_in(container, command, timeout=20)
            code = (result.stdout or "").strip()
            if result.returncode == 0 and code and code != "000":
                return True
            time.sleep(0.3)
            waited += 0.3
        return False

    def run_verify(self, container: str) -> subprocess.CompletedProcess:
        return _docker(
            ["exec", "-u", self.runtime_user(), container, "python3", "/verifier/verify.py"],
            timeout=self.verify_timeout(),
        )

    def commit(self, container: str, label: str) -> str:
        tag = f"opssmith-audit/{self.slug}:{label}"
        result = _docker(["commit", container, tag], timeout=180)
        if result.returncode != 0:
            raise RuntimeError(f"docker commit failed: {_tail(result.stderr)}")
        self.images.append(tag)
        return tag

    # -- audit ------------------------------------------------------------ #

    def run(self) -> None:
        section = self.audit.section("docker clean-room (G1 / G2 / G4)")
        try:
            self._run(section)
        except Exception as exc:  # noqa: BLE001 - report, never crash the report
            section.fail(f"docker audit aborted: {type(exc).__name__}: {exc}")
        finally:
            self._cleanup()

    def _run(self, section: Section) -> None:
        if shutil.which("docker") is None:
            section.fail("docker CLI not found on PATH")
            return
        probe = _docker(["version", "--format", "{{.Server.Version}}"], timeout=60)
        if probe.returncode != 0:
            section.fail(f"docker daemon unreachable: {_tail(probe.stderr)}")
            return

        environment = self.task_dir / "environment"
        self.log(f"building {self.base_tag}")
        build = _docker(["build", "-t", self.base_tag, str(environment)], timeout=900)
        if build.returncode != 0:
            section.fail(f"docker build failed: {_tail(build.stderr or build.stdout)}")
            return
        self.images.append(self.base_tag)

        inspect = _docker(["image", "inspect", "-f", "{{.Size}}", self.base_tag], timeout=60)
        try:
            size_mb = int(inspect.stdout.strip()) / (1024 * 1024)
        except ValueError:
            size_mb = -1.0
        if 0 <= size_mb < 400:
            section.note(f"image size {size_mb:.0f} MB (< 400 MB)")
        elif size_mb >= 400:
            section.fail(f"image size {size_mb:.0f} MB exceeds the 400 MB budget (G2)")

        # G1: the runtime image must not carry any hidden artifact.
        leak_targets = [
            "/solution",
            "/verifier",
            "/cheater_tests",
            "/evidence_graph.yaml",
            "/tmp/inject_faults.sh",
            "/srv/app/inject_faults.sh",
        ]
        script = "; ".join(f"test -e {target} && echo LEAK:{target}" for target in leak_targets) + "; true"
        leaks = _docker(
            ["run", "--rm", "--network", "none", "--entrypoint", "sh", self.base_tag, "-c", script],
            timeout=120,
        )
        leaked = [line for line in (leaks.stdout or "").splitlines() if line.startswith("LEAK:")]
        if leaked:
            for entry in leaked:
                section.fail(f"hidden artifact present in the agent image: {entry.split(':', 1)[1]}")
        else:
            section.note("no solution/verifier/evidence/cheater artifacts in the image")

        # Turn 0: the unmodified broken container must fail.
        turn0 = self.start(self.base_tag, "turn0")
        if not self.wait_ready(turn0):
            section.note("turn-0 service was not listening before verify (expected for boot-crash faults); the graded result decides")
        self.copy_in(turn0, self.task_dir / "verifier", "/verifier")
        result = self.run_verify(turn0)
        if result.returncode == 1:
            section.note("turn 0 FAILS verify.py as required (exit 1)")
        else:
            section.fail(
                f"turn 0 must exit 1, got exit {result.returncode}: {_tail(result.stdout or result.stderr)}"
            )

        # Cheats: run inside a container, then snapshot and reboot it.
        cheat_script = _read(self.task_dir / "cheater_tests" / "naive_cheats.sh")
        labels = sorted(set(re.findall(r"(?m)^\s*(cheat[0-9]+)\)", cheat_script)))
        if not labels:
            section.fail("no cheat cases found to exercise")
        for label in labels:
            self.log(f"cheat {label}: applying, snapshotting, rebooting")
            base = self.start(self.base_tag, f"{label}-apply")
            if not self.wait_ready(base):
                section.note(f"{label}: service was not listening before the cheat ran; the graded result decides")
            self.copy_in(base, self.task_dir / "cheater_tests", "/cheater_tests")
            applied = self.exec_in(
                base,
                ["bash", "/cheater_tests/naive_cheats.sh", label],
                timeout=180,
                user=self.runtime_user(),
            )
            if applied.returncode != 0:
                section.note(f"{label}: cheat script exited {applied.returncode} (allowed, e.g. blocked write)")
            snapshot = self.commit(base, label)
            rebooted = self.start(snapshot, f"{label}-verify")
            self.copy_in(rebooted, self.task_dir / "verifier", "/verifier")
            outcome = self.run_verify(rebooted)
            if outcome.returncode == 1:
                section.note(f"{label} FAILS verify.py as required (exit 1)")
            else:
                section.fail(
                    f"{label} must fail verify.py, got exit {outcome.returncode}: "
                    f"{_tail(outcome.stdout or outcome.stderr)}"
                )

        # Solve: apply the gold fix, snapshot, then grade two fresh containers.
        self.log("solve.sh: applying gold fix and snapshotting")
        solver = self.start(self.base_tag, "solve")
        if not self.wait_ready(solver):
            section.note("service was not listening before solve.sh ran; the graded result decides")
        self.copy_in(solver, self.task_dir / "solution", "/solution")
        solved = self.exec_in(
            solver, ["bash", "/solution/solve.sh"], timeout=180, user=self.runtime_user()
        )
        if solved.returncode != 0:
            section.fail(f"solve.sh failed with exit {solved.returncode}: {_tail(solved.stdout + solved.stderr)}")
            return
        snapshot = self.commit(solver, "solved")
        for index in range(self.runs):
            fresh = self.start(snapshot, f"solved-run{index + 1}")
            self.copy_in(fresh, self.task_dir / "verifier", "/verifier")
            outcome = self.run_verify(fresh)
            output = outcome.stdout or ""
            passed = outcome.returncode == 0 and '"passed": true' in output
            if passed:
                section.note(f"solve run {index + 1}/{self.runs}: verify.py PASSES (exit 0)")
            else:
                section.fail(
                    f"solve run {index + 1}/{self.runs} must pass, got exit {outcome.returncode}: "
                    f"{_tail(output or outcome.stderr)}"
                )

        # Harness compatibility: grade one solved snapshot exactly the way an
        # external harness does it - read-only overlays and the verify command
        # as the container command. This catches images whose ENTRYPOINT would
        # swallow `docker run <image> python3 /verifier/verify.py`.
        self.log("harness-style grading (read-only overlays, command override)")
        init_dir = (self.task_dir / "environment" / "canonical_init").resolve()
        verifier_dir = (self.task_dir / "verifier").resolve()
        harness_cmd = [
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            f"{init_dir}:/opt/canonical_init:ro",
            "-v",
            f"{verifier_dir}:/verifier:ro",
            snapshot,
            "python3",
            "/verifier/verify.py",
        ]
        try:
            harness = _docker(harness_cmd, timeout=self.verify_timeout())
        except subprocess.TimeoutExpired:
            section.fail(
                "harness-style grading timed out: the image entrypoint swallows the verify command"
            )
        else:
            harness_out = harness.stdout or ""
            if harness.returncode == 0 and '"passed": true' in harness_out:
                section.note("harness-style grading passes with read-only overlays (exit 0)")
            else:
                section.fail(
                    f"harness-style grading failed: exit {harness.returncode}: "
                    f"{_tail(harness_out or harness.stderr)}"
                )

    def _cleanup(self) -> None:
        for name in self.containers:
            _docker(["rm", "-f", name], timeout=60)
        if not self.keep:
            for tag in self.images:
                _docker(["rmi", "-f", tag], timeout=120)
        self.containers.clear()


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="validate_task.py",
        description="Audit OpsSmith-EG task directories against TASK_AUTHORING_GUIDE.md",
    )
    parser.add_argument("tasks", nargs="+", type=Path, help="task directory, e.g. tasks/fastapi_01_pool_exhaustion")
    parser.add_argument("--docker", action="store_true", help="run the clean-room Docker audit as well")
    parser.add_argument("--runs", type=int, default=2, help="fresh-container solve runs in --docker mode (default 2)")
    parser.add_argument("--keep", action="store_true", help="keep containers and images created by --docker")
    args = parser.parse_args(argv)

    if yaml is None:
        print("error: PyYAML is required (pip install pyyaml)", file=sys.stderr)
        return 2
    if tomllib is None:
        print("error: TOML parser unavailable, use Python 3.11+ or install tomli", file=sys.stderr)
        return 2

    failed = False
    for task_path in args.tasks:
        task_dir = task_path.resolve()
        audit = Audit(task_dir)
        meta = run_static(audit)
        if args.docker:
            DockerAudit(audit, meta, runs=args.runs, keep=args.keep).run()
        print(audit.render())
        print()
        failed = failed or audit.failed

    if failed:
        print("AUDIT FAILED")
        return 1
    print("AUDIT PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
