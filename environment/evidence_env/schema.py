"""Schema and leak-checking utilities for evidence_graph.yaml."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

import yaml

VALID_LOCUS_TYPES = {"file", "cron", "permission", "env", "service_unit", "database"}
VALID_EVIDENCE_KINDS = {"output_regex", "file_read"}

# Heuristic leak checks for L1 privilege strings (must give diagnostic direction without leaking paths/fixes).
_ABS_PATH_RE = re.compile(r"(?<!\w)/(?:etc|var|opt|srv|usr|tmp|home|root|app|run|proc)/[\w.\-/]+")
_FIX_DIRECTIVE_RE = re.compile(
    r"\b(?:change|set|increase|decrease|update|edit|modify|delete|remove|chmod|chown)\b.{0,30}\b(?:\d+|true|false|wal|0?7\d\d|0?6\d\d)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LocusSpec:
    type: str
    path: str
    symbol: str = ""


@dataclass(frozen=True)
class EvidenceMatcher:
    kind: str
    pattern: str = ""
    path: str = ""
    must_contain_regex: str = ""
    description: str = ""

    def compiled_pattern(self) -> re.Pattern[str] | None:
        if self.kind == "output_regex" and self.pattern:
            return re.compile(self.pattern, re.IGNORECASE | re.MULTILINE)
        if self.kind == "file_read" and self.must_contain_regex:
            return re.compile(self.must_contain_regex, re.IGNORECASE | re.MULTILINE)
        return None


@dataclass(frozen=True)
class FaultSpec:
    id: str
    locus: LocusSpec
    evidence: tuple[EvidenceMatcher, ...]
    fix_predicate: str
    depends_on: tuple[str, ...] = ()
    summary: str = ""


@dataclass(frozen=True)
class PrivilegeEntry:
    L1: str
    L2: str
    L3: str

    def get(self, level: str) -> str:
        if level == "L0":
            return ""
        if level == "L1":
            return self.L1
        if level == "L2":
            return self.L2
        if level == "L3":
            return self.L3
        raise ValueError(f"Unknown privilege level: {level!r}")


@dataclass(frozen=True)
class EvidenceGraph:
    version: str
    task_id: str
    stack: str
    faults: tuple[FaultSpec, ...]
    privilege_ladder: dict[str, PrivilegeEntry] = field(default_factory=dict)

    @property
    def fault_map(self) -> dict[str, FaultSpec]:
        return {f.id: f for f in self.faults}


def _validate_acyclic(faults: tuple[FaultSpec, ...]) -> None:
    adj = {f.id: list(f.depends_on) for f in faults}
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

    def dfs(node: str) -> None:
        s = state.get(node, 0)
        if s == 1:
            raise ValueError(f"Cycle detected in fault depends_on involving {node!r}")
        if s == 2:
            return
        state[node] = 1
        for dep in adj[node]:
            if dep not in adj:
                raise ValueError(f"Fault {node!r} depends_on unknown fault {dep!r}")
            dfs(dep)
        state[node] = 2

    for fid in adj:
        dfs(fid)


def parse_evidence_graph(raw: dict[str, Any]) -> EvidenceGraph:
    if not isinstance(raw, dict):
        raise ValueError("evidence_graph.yaml root must be a mapping")

    version = str(raw.get("version", "1.0"))
    task_id = str(raw.get("task_id", "")).strip()
    stack = str(raw.get("stack", "")).strip()
    if not task_id:
        raise ValueError("evidence_graph.yaml missing required 'task_id'")

    raw_faults = raw.get("faults")
    if not isinstance(raw_faults, list) or not raw_faults:
        raise ValueError("evidence_graph.yaml must define a non-empty 'faults' list")

    faults: list[FaultSpec] = []
    seen_ids: set[str] = set()
    for rf in raw_faults:
        fid = str(rf.get("id", "")).strip()
        if not fid or fid in seen_ids:
            raise ValueError(f"Invalid or duplicate fault id: {fid!r}")
        seen_ids.add(fid)

        rl = rf.get("locus") or {}
        ltype = str(rl.get("type", "")).strip()
        lpath = str(rl.get("path", "")).strip()
        if ltype not in VALID_LOCUS_TYPES:
            raise ValueError(f"Fault {fid!r} has invalid locus.type {ltype!r} (expected {VALID_LOCUS_TYPES})")
        if not lpath:
            raise ValueError(f"Fault {fid!r} missing locus.path")
        locus = LocusSpec(
            type=ltype,
            path=lpath,
            symbol=str(rl.get("symbol", rl.get("key", "")) or "").strip(),
        )

        raw_ev = rf.get("evidence")
        if not isinstance(raw_ev, list) or not raw_ev:
            raise ValueError(f"Fault {fid!r} must have at least one evidence matcher")
        matchers: list[EvidenceMatcher] = []
        for re_item in raw_ev:
            kind = str(re_item.get("kind", "")).strip()
            if kind not in VALID_EVIDENCE_KINDS:
                raise ValueError(f"Fault {fid!r} has invalid evidence kind {kind!r}")
            matcher = EvidenceMatcher(
                kind=kind,
                pattern=str(re_item.get("pattern", "") or ""),
                path=str(re_item.get("path", "") or ""),
                must_contain_regex=str(re_item.get("must_contain_regex", "") or ""),
                description=str(re_item.get("description", "") or ""),
            )
            if kind == "output_regex" and not matcher.pattern:
                raise ValueError(f"Fault {fid!r} output_regex matcher requires 'pattern'")
            if kind == "file_read" and not matcher.path:
                raise ValueError(f"Fault {fid!r} file_read matcher requires 'path'")
            # Validate regex compiles cleanly
            matcher.compiled_pattern()
            matchers.append(matcher)

        deps = tuple(str(d) for d in (rf.get("depends_on") or []))
        fix_predicate = str(rf.get("fix_predicate", "")).strip()
        if not fix_predicate:
            raise ValueError(f"Fault {fid!r} missing fix_predicate")

        faults.append(
            FaultSpec(
                id=fid,
                locus=locus,
                evidence=tuple(matchers),
                fix_predicate=fix_predicate,
                depends_on=deps,
                summary=str(rf.get("summary", "") or ""),
            )
        )

    fault_tuple = tuple(faults)
    _validate_acyclic(fault_tuple)

    raw_ladder = raw.get("privilege_ladder")
    if not isinstance(raw_ladder, dict):
        raise ValueError("evidence_graph.yaml missing 'privilege_ladder' mapping")

    ladder: dict[str, PrivilegeEntry] = {}
    for f in fault_tuple:
        entry = raw_ladder.get(f.id)
        if not isinstance(entry, dict):
            raise ValueError(f"privilege_ladder missing entry for fault {f.id!r}")
        for lvl in ("L1", "L2", "L3"):
            if not str(entry.get(lvl, "")).strip():
                raise ValueError(f"privilege_ladder[{f.id!r}][{lvl!r}] must be non-empty")
        ladder[f.id] = PrivilegeEntry(
            L1=str(entry["L1"]).strip(),
            L2=str(entry["L2"]).strip(),
            L3=str(entry["L3"]).strip(),
        )

    return EvidenceGraph(
        version=version,
        task_id=task_id,
        stack=stack,
        faults=fault_tuple,
        privilege_ladder=ladder,
    )


def load_evidence_graph(path: str | Path) -> EvidenceGraph:
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    return parse_evidence_graph(raw)


def check_l1_leaks(graph: EvidenceGraph) -> list[str]:
    """Return a list of L1 leak violations; empty list means L1 passes all automated leak checks."""
    violations: list[str] = []
    for f in graph.faults:
        l1 = graph.privilege_ladder[f.id].L1
        l1_lower = l1.lower()

        if _ABS_PATH_RE.search(l1):
            violations.append(f"{f.id}: L1 contains an absolute file path: {l1!r}")

        basename = Path(f.locus.path).name
        if basename and len(basename) >= 4 and basename.lower() in l1_lower:
            violations.append(f"{f.id}: L1 leaks locus filename {basename!r}")

        if f.locus.symbol:
            sym = f.locus.symbol.split(".")[-1]
            if len(sym) >= 4 and re.search(rf"\b{re.escape(sym)}\b", l1, re.IGNORECASE):
                violations.append(f"{f.id}: L1 leaks locus symbol {sym!r}")

        if _FIX_DIRECTIVE_RE.search(l1):
            violations.append(f"{f.id}: L1 appears to leak a concrete fix action/value: {l1!r}")

    return violations
