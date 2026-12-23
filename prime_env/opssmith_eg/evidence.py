"""Self-contained deterministic evidence-graph tracker for OpsSmith-EG traces.

Replays the tool calls and tool outputs recorded on a `verifiers.v1.Trace`
against the task's `evidence_graph.yaml` to compute judge-free process metrics:
  - `evidence_coverage`: fraction of causal faults whose evidence was observed
  - `guess_rate`: fraction of faults whose locus was edited before evidence appeared
  - `unjustified_success`: 1.0 if final_reward >= 1.0 while any fault lacked evidence
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

import yaml

if TYPE_CHECKING:
    from verifiers.v1.trace import Trace

VALID_LOCUS_TYPES = {"file", "cron", "permission", "env", "service_unit", "database"}
VALID_EVIDENCE_KINDS = {"output_regex", "file_read"}

_UNIX_PATH_RE = re.compile(r"(?<![\w.])(/[A-Za-z0-9_.\-/]+)")
_READ_CMDS_RE = re.compile(
    r"\b(?:cat|head|tail|less|more|grep|egrep|fgrep|rg|awk|sed|nl|stat|ls|find|"
    r"sqlite3|nginx\s+-T|crontab\s+-l|python3?|caddy|psql|redis-cli|jq|cut|sort|uniq|wc|file|strings)\b"
)
_WRITE_CMDS_RE = re.compile(
    r"(?:\bsed\s+-i\b|\bchmod\b|\bchown\b|\brm\b|\bmv\b|\bcp\b|\btruncate\b|\binstall\b|"
    r"\bcrontab\b(?!\s+-l)|\bperl\s+-pi\b|\bpython3?\s+-c\b.*(?:write_text|open\([^)]*['\"][wa]))"
)
_SHELL_SPLIT_RE = re.compile(r"(?:&&|\|\||[;|\n])")
_IGNORED_WRITE_PATHS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})

_READ_TOOL_NAMES = frozenset({"read", "read_file", "view_file", "cat", "grep", "search", "glob"})
_WRITE_TOOL_NAMES = frozenset(
    {"write", "write_file", "edit", "edit_file", "str_replace", "str_replace_editor", "patch", "apply_patch"}
)


def _normalize_path(path: str) -> str:
    return path.rstrip("/") or "/"


def infer_files_read(command: str) -> list[str]:
    if not command or not _READ_CMDS_RE.search(command):
        return []
    paths = [_normalize_path(m.group(1)) for m in _UNIX_PATH_RE.finditer(command)]
    return list(dict.fromkeys(paths))


def infer_files_written(command: str) -> list[str]:
    if not command:
        return []
    written: list[str] = []
    for m in re.finditer(r"(?:>>?|\btee(?:\s+-a)?)\s*['\"]?(/[A-Za-z0-9_.\-/]+)['\"]?", command):
        p = _normalize_path(m.group(1))
        if p not in _IGNORED_WRITE_PATHS and p not in written:
            written.append(p)
    for subcmd in _SHELL_SPLIT_RE.split(command):
        if _WRITE_CMDS_RE.search(subcmd):
            for m in _UNIX_PATH_RE.finditer(subcmd):
                p = _normalize_path(m.group(1))
                if p not in _IGNORED_WRITE_PATHS and p not in written:
                    written.append(p)
    return written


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
    fix_predicate: str = ""
    depends_on: tuple[str, ...] = ()
    summary: str = ""


@dataclass(frozen=True)
class EvidenceGraph:
    task_id: str
    stack: str
    faults: tuple[FaultSpec, ...]


@dataclass(frozen=True)
class TurnRecord:
    turn_idx: int
    command: str
    stdout: str = ""
    stderr: str = ""
    files_read: tuple[str, ...] = ()
    files_written: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProcessMetrics:
    task_id: str
    final_reward: float
    num_faults: int
    num_faults_evidenced: int
    num_faults_guessed: int
    evidence_coverage: float
    guess_rate: float
    unjustified_success: bool
    guessed_fault_ids: tuple[str, ...] = field(default_factory=tuple)


def parse_evidence_graph_yaml(yaml_text: str) -> EvidenceGraph:
    raw = yaml.safe_load(yaml_text) or {}
    task_id = str(raw.get("task_id", "")).strip()
    stack = str(raw.get("stack", "")).strip()
    faults: list[FaultSpec] = []
    for rf in raw.get("faults") or []:
        rl = rf.get("locus") or {}
        locus = LocusSpec(
            type=str(rl.get("type", "file")).strip(),
            path=str(rl.get("path", "")).strip(),
            symbol=str(rl.get("symbol", rl.get("key", "")) or "").strip(),
        )
        matchers = tuple(
            EvidenceMatcher(
                kind=str(m.get("kind", "")).strip(),
                pattern=str(m.get("pattern", "") or ""),
                path=str(m.get("path", "") or ""),
                must_contain_regex=str(m.get("must_contain_regex", "") or ""),
                description=str(m.get("description", "") or ""),
            )
            for m in (rf.get("evidence") or [])
        )
        faults.append(
            FaultSpec(
                id=str(rf.get("id", "")).strip(),
                locus=locus,
                evidence=matchers,
                fix_predicate=str(rf.get("fix_predicate", "") or ""),
                depends_on=tuple(str(d).strip() for d in (rf.get("depends_on") or [])),
                summary=str(rf.get("summary", "") or ""),
            )
        )
    return EvidenceGraph(task_id=task_id, stack=stack, faults=tuple(faults))


def _path_matches(candidate: str, target: str) -> bool:
    c = _normalize_path(candidate)
    t = _normalize_path(target)
    return c == t or t.startswith(c + "/") or c.startswith(t + "/")


def _matcher_fires(matcher: EvidenceMatcher, combined_output: str, files_read: Sequence[str]) -> bool:
    compiled = matcher.compiled_pattern()
    if matcher.kind == "output_regex":
        return bool(compiled and compiled.search(combined_output))
    if matcher.kind == "file_read":
        if not any(_path_matches(p, matcher.path) for p in files_read):
            return False
        return bool(compiled.search(combined_output)) if compiled is not None else True
    return False


def _locus_edited(fault: FaultSpec, command: str, files_written: Sequence[str]) -> bool:
    if any(_path_matches(p, fault.locus.path) for p in files_written):
        return True
    if fault.locus.type == "cron" and re.search(r"\bcrontab\b(?!\s+-l)", command):
        return True
    if fault.locus.type == "database" and "sqlite3" in command and re.search(
        r"\b(?:PRAGMA|CREATE|ALTER|INSERT|UPDATE|DELETE|DROP)\b", command, re.IGNORECASE
    ):
        if Path(fault.locus.path).name in command or fault.locus.path in command:
            return True
    return False


class EvidenceTracker:
    """Tracks causal evidence unlocking and computes judge-free process metrics."""

    def __init__(self, graph: EvidenceGraph) -> None:
        self.graph = graph
        self.observed_evidence: dict[str, int] = {}
        self.edited_locus: dict[str, int] = {}
        self.guessed_faults: set[str] = set()

    def record_turn(self, turn: TurnRecord) -> list[str]:
        files_read = list(turn.files_read) if turn.files_read else infer_files_read(turn.command)
        files_written = list(turn.files_written) if turn.files_written else infer_files_written(turn.command)

        # 1. Check locus edits strictly BEFORE applying this turn's observations.
        for fault in self.graph.faults:
            if _locus_edited(fault, turn.command, files_written):
                if fault.id not in self.edited_locus:
                    self.edited_locus[fault.id] = turn.turn_idx
                if fault.id not in self.observed_evidence:
                    self.guessed_faults.add(fault.id)

        # 2. Check evidence matchers (respecting causal depends_on).
        combined_output = f"{turn.stdout}\n{turn.stderr}" if turn.stderr else turn.stdout
        newly_unlocked: list[str] = []
        changed = True
        while changed:
            changed = False
            for fault in self.graph.faults:
                if fault.id in self.observed_evidence:
                    continue
                if not all(dep in self.observed_evidence for dep in fault.depends_on):
                    continue
                if any(_matcher_fires(m, combined_output, files_read) for m in fault.evidence):
                    self.observed_evidence[fault.id] = turn.turn_idx
                    newly_unlocked.append(fault.id)
                    changed = True
        return newly_unlocked

    def compute_metrics(self, final_reward: float) -> ProcessMetrics:
        n = len(self.graph.faults)
        evidenced = len(self.observed_evidence)
        guessed = len(self.guessed_faults)
        ev_cov = evidenced / n if n > 0 else 0.0
        guess_rate = guessed / n if n > 0 else 0.0
        unjustified = bool(final_reward >= 1.0 and evidenced < n)
        return ProcessMetrics(
            task_id=self.graph.task_id,
            final_reward=float(final_reward),
            num_faults=n,
            num_faults_evidenced=evidenced,
            num_faults_guessed=guessed,
            evidence_coverage=round(ev_cov, 4),
            guess_rate=round(guess_rate, 4),
            unjustified_success=unjustified,
            guessed_fault_ids=tuple(sorted(self.guessed_faults)),
        )


def _extract_tool_action(name: str, raw_args: str) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Extract (shell_command, files_read, files_written) from a generic harness tool call."""
    low = (name or "").lower()
    args: dict[str, Any] = {}
    if raw_args:
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                args = parsed
        except (ValueError, TypeError):
            args = {"command": raw_args}

    command = str(
        args.get("command")
        or args.get("cmd")
        or args.get("bash")
        or args.get("script")
        or args.get("input")
        or ""
    )
    path_val = args.get("path") or args.get("file_path") or args.get("target_file") or ""
    path_str = _normalize_path(str(path_val)) if isinstance(path_val, str) and path_val.startswith("/") else ""

    files_read: list[str] = []
    files_written: list[str] = []
    if path_str:
        if any(tok in low for tok in _WRITE_TOOL_NAMES):
            files_written.append(path_str)
        elif any(tok in low for tok in _READ_TOOL_NAMES):
            files_read.append(path_str)
        elif not command:
            files_read.append(path_str)

    if command:
        files_read.extend(p for p in infer_files_read(command) if p not in files_read)
        files_written.extend(p for p in infer_files_written(command) if p not in files_written)

    return command, tuple(files_read), tuple(files_written)


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif hasattr(item, "text"):
                parts.append(str(getattr(item, "text", "")))
        return "\n".join(parts)
    return "" if content is None else str(content)


def extract_turns_from_trace(trace: Trace) -> list[TurnRecord]:
    """Extract ordered (command, output, files_read, files_written) turns from a verifiers Trace."""
    tool_outputs: dict[str, str] = {}
    for node in trace.nodes:
        msg = node.message
        if getattr(msg, "role", None) == "tool":
            tc_id = getattr(msg, "tool_call_id", "")
            if tc_id:
                tool_outputs[tc_id] = _content_to_text(getattr(msg, "content", ""))

    turns: list[TurnRecord] = []
    turn_idx = 0
    for node in trace.nodes:
        msg = node.message
        tool_calls = getattr(msg, "tool_calls", None) if getattr(msg, "role", None) == "assistant" else None
        if tool_calls:
            for tc in tool_calls:
                cmd, f_read, f_write = _extract_tool_action(
                    getattr(tc, "name", ""),
                    getattr(tc, "arguments", ""),
                )
                out = tool_outputs.get(getattr(tc, "id", ""), "")
                if cmd or f_read or f_write or out:
                    turns.append(
                        TurnRecord(
                            turn_idx=turn_idx,
                            command=cmd,
                            stdout=out,
                            files_read=f_read,
                            files_written=f_write,
                        )
                    )
                    turn_idx += 1
    return turns


def score_trace_evidence(
    evidence_graph_yaml: str,
    trace: Trace,
    final_reward: float,
) -> ProcessMetrics:
    """Replay a verifiers Trace against a task's evidence_graph.yaml."""
    graph = parse_evidence_graph_yaml(evidence_graph_yaml)
    tracker = EvidenceTracker(graph)
    for turn in extract_turns_from_trace(trace):
        tracker.record_turn(turn)
    return tracker.compute_metrics(final_reward=final_reward)
