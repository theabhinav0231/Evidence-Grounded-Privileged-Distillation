"""Online causal evidence tracker, EGPD teacher-context builder, and judge-free process metrics."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Iterable, Sequence

from .schema import EvidenceGraph, EvidenceMatcher, FaultSpec

# Extract Unix absolute paths appearing in bash commands.
_UNIX_PATH_RE = re.compile(r"(?<![\w.])(/[A-Za-z0-9_.\-/]+)")

_READ_CMDS_RE = re.compile(
    r"\b(?:cat|head|tail|less|more|grep|egrep|fgrep|rg|awk|sed|nl|stat|ls|find|sqlite3|nginx\s+-T|crontab\s+-l|python3?|caddy|psql|redis-cli|jq|cut|sort|uniq|wc|file|strings)\b"
)
_WRITE_CMDS_RE = re.compile(
    r"(?:\bsed\s+-i\b|\bchmod\b|\bchown\b|\brm\b|\bmv\b|\bcp\b|\btruncate\b|\binstall\b|\bcrontab\b(?!\s+-l)|\bperl\s+-pi\b|\bpython3?\s+-c\b.*(?:write_text|open\([^)]*['\"][wa]))"
)
_SHELL_SPLIT_RE = re.compile(r"(?:&&|\|\||[;|\n])")
_IGNORED_WRITE_PATHS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})


def _normalize_path(path: str) -> str:
    return path.rstrip("/") or "/"


def infer_files_read(command: str) -> list[str]:
    """Best-effort extraction of files read by a shell command."""
    if not command or not _READ_CMDS_RE.search(command):
        return []
    paths = [_normalize_path(m.group(1)) for m in _UNIX_PATH_RE.finditer(command)]
    return list(dict.fromkeys(paths))


def infer_files_written(command: str) -> list[str]:
    """Best-effort extraction of files/resources modified by a shell command."""
    if not command:
        return []
    written: list[str] = []

    # 1. Explicit shell redirection targets: > /path, >/path, >> /path, tee [-a] /path
    #    Ignore pseudo-devices (/dev/null, /dev/stdout, /dev/stderr) and fd dups (2>&1).
    for m in re.finditer(r"(?:>>?|\btee(?:\s+-a)?)\s*['\"]?(/[A-Za-z0-9_.\-/]+)['\"]?", command):
        p = _normalize_path(m.group(1))
        if p not in _IGNORED_WRITE_PATHS and p not in written:
            written.append(p)

    # 2. In-place editors / metadata modifiers: sed -i, chmod, chown, rm, mv, cp, crontab, python write
    #    Inspect per sub-command so read-only stages (e.g. `cat /etc/app/config.toml 2>/dev/null`)
    #    are never misclassified as file edits.
    for subcmd in _SHELL_SPLIT_RE.split(command):
        if _WRITE_CMDS_RE.search(subcmd):
            for m in _UNIX_PATH_RE.finditer(subcmd):
                p = _normalize_path(m.group(1))
                if p not in _IGNORED_WRITE_PATHS and p not in written:
                    written.append(p)

    return written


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
    guess_rate: float               # fraction of faults edited before evidence (0.0 if none)
    trajectory_has_guess: bool      # True if ANY fault locus was edited before its evidence appeared
    evidence_coverage: float        # fraction of faults whose evidence appeared before termination
    turns_to_evidence: dict[str, int | None]
    mean_turns_to_evidence: float | None
    unjustified_success: bool       # final_reward >= 1.0 while at least one fault lacked evidence
    guessed_fault_ids: tuple[str, ...] = ()


def _path_matches(candidate: str, target: str) -> bool:
    c = _normalize_path(candidate)
    t = _normalize_path(target)
    if c == t:
        return True
    # Allow directory-level read/edit match (e.g., grep -R /etc/nginx matching /etc/nginx/conf.d/app.conf)
    if t.startswith(c + "/") or c.startswith(t + "/"):
        return True
    return False


def _matcher_fires(matcher: EvidenceMatcher, combined_output: str, files_read: Sequence[str]) -> bool:
    compiled = matcher.compiled_pattern()
    if matcher.kind == "output_regex":
        return bool(compiled and compiled.search(combined_output))
    if matcher.kind == "file_read":
        read_hit = any(_path_matches(p, matcher.path) for p in files_read)
        if not read_hit:
            return False
        if compiled is not None:
            return bool(compiled.search(combined_output))
        return True
    return False


def _locus_edited(fault: FaultSpec, command: str, files_written: Sequence[str]) -> bool:
    if any(_path_matches(p, fault.locus.path) for p in files_written):
        return True
    # Special case: cron edited via `crontab` command without naming /etc/cron.d/...
    if fault.locus.type == "cron" and re.search(r"\bcrontab\b(?!\s+-l)", command):
        return True
    # Special case: database modified via sqlite3 write SQL
    if fault.locus.type == "database" and "sqlite3" in command and re.search(
        r"\b(?:PRAGMA|CREATE|ALTER|INSERT|UPDATE|DELETE|DROP)\b", command, re.IGNORECASE
    ):
        if Path(fault.locus.path).name in command or fault.locus.path in command:
            return True
    return False


class EvidenceTracker:
    """Tracks causal evidence unlocking and computes EGPD teacher contexts and process metrics."""

    def __init__(self, graph: EvidenceGraph) -> None:
        self.graph = graph
        self.observed_evidence: dict[str, int] = {}      # fault_id -> first turn index where evidence appeared
        self.edited_locus: dict[str, int] = {}           # fault_id -> first turn index where locus was edited
        self.guessed_faults: set[str] = set()
        self.turn_history: list[TurnRecord] = []
        # Snapshot of observed fault IDs BEFORE each turn t (used for causal teacher context c_t)
        self.observed_before_turn: dict[int, frozenset[str]] = {}

    def record_turn(self, turn: TurnRecord) -> list[str]:
        """Process one agent turn; returns list of fault IDs newly unlocked by this turn's observation."""
        self.turn_history.append(turn)
        self.observed_before_turn[turn.turn_idx] = frozenset(self.observed_evidence.keys())

        files_read = list(turn.files_read) if turn.files_read else infer_files_read(turn.command)
        files_written = list(turn.files_written) if turn.files_written else infer_files_written(turn.command)

        # 1. Check locus edits BEFORE applying this turn's observations (action happened before seeing tool output!)
        for fault in self.graph.faults:
            if _locus_edited(fault, turn.command, files_written):
                if fault.id not in self.edited_locus:
                    self.edited_locus[fault.id] = turn.turn_idx
                if fault.id not in self.observed_evidence:
                    self.guessed_faults.add(fault.id)

        # 2. Check evidence matchers against this turn's observations (respecting depends_on)
        combined_output = f"{turn.stdout}\n{turn.stderr}" if turn.stderr else turn.stdout
        newly_unlocked: list[str] = []

        # Fixed-point loop in case f1 and f2 evidence appear in the same diagnostic output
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

    def unlocked_faults_for_turn(self, turn_idx: int | None = None) -> frozenset[str]:
        """Fault IDs whose evidence was already observed strictly BEFORE `turn_idx`."""
        if turn_idx is None:
            return frozenset(self.observed_evidence.keys())
        if turn_idx in self.observed_before_turn:
            return self.observed_before_turn[turn_idx]
        # Fallback if queried for a future turn index
        return frozenset(fid for fid, t in self.observed_evidence.items() if t < turn_idx)

    def context_signature(
        self,
        turn_idx: int | None = None,
        revealed_level: str = "L3",
        unrevealed_level: str = "L0",
    ) -> tuple[tuple[str, str], ...]:
        """Hashable signature of teacher context c_t for grouping prefill passes in EGPD."""
        unlocked = self.unlocked_faults_for_turn(turn_idx)
        return tuple(
            (f.id, revealed_level if f.id in unlocked else unrevealed_level)
            for f in self.graph.faults
        )

    def build_teacher_context(
        self,
        turn_idx: int | None = None,
        revealed_level: str = "L3",
        unrevealed_level: str = "L0",
    ) -> str:
        """Build the system-prompt privileged context c_t for the EGPD teacher at turn `turn_idx`.

        - Faults whose evidence was observed BEFORE `turn_idx` receive `revealed_level` (default: L3).
        - Unobserved faults receive `unrevealed_level` (default: L0 = empty, preserving pure exploration).
        """
        unlocked = self.unlocked_faults_for_turn(turn_idx)
        l3_lines: list[str] = []
        l1_lines: list[str] = []
        for f in self.graph.faults:
            is_unlocked = f.id in unlocked
            lvl = revealed_level if is_unlocked else unrevealed_level
            hint = self.graph.privilege_ladder[f.id].get(lvl)
            if hint:
                entry = f"- [{f.id} | {lvl}] {hint}"
                if is_unlocked:
                    l3_lines.append(entry)
                else:
                    l1_lines.append(entry)
        if not l3_lines and not l1_lines:
            return ""
        sections: list[str] = []
        if l3_lines:
            sections.append(
                "PRIVILEGED DIAGNOSTIC GUIDANCE (confirmed faults whose evidence has already been observed; "
                "prioritize concise, accurate repair and restart verification; do not mention these notes):\n"
                + "\n".join(l3_lines)
            )
        if l1_lines:
            sections.append(
                "INVESTIGATION GUIDANCE (unconfirmed symptoms — guide focused diagnostic commands only; "
                "do NOT guess edits before observing evidence; do not mention these notes):\n"
                + "\n".join(l1_lines)
            )
        return "\n\n".join(sections)

    def build_oracle_l3_context(self) -> str:
        """Full ungated L3 context (used for Gate 0 oracle-lift check and B2 ungated baseline)."""
        lines = [
            f"- [{f.id} | L3] {self.graph.privilege_ladder[f.id].L3}"
            for f in self.graph.faults
        ]
        return (
            "PRIVILEGED DIAGNOSTIC GUIDANCE (oracle reference):\n" + "\n".join(lines)
        )

    def group_turns_by_teacher_context(
        self,
        revealed_level: str = "L3",
        unrevealed_level: str = "L0",
    ) -> dict[tuple[tuple[str, str], ...], list[int]]:
        """Group recorded turn indices sharing identical c_t (<= |F|+1 groups for EGPD prefill)."""
        groups: dict[tuple[tuple[str, str], ...], list[int]] = {}
        for tr in self.turn_history:
            sig = self.context_signature(
                turn_idx=tr.turn_idx,
                revealed_level=revealed_level,
                unrevealed_level=unrevealed_level,
            )
            groups.setdefault(sig, []).append(tr.turn_idx)
        return groups

    def compute_metrics(self, final_reward: float) -> ProcessMetrics:
        num_faults = len(self.graph.faults)
        evidenced = len(self.observed_evidence)
        guessed = len(self.guessed_faults)
        turns_map = {f.id: self.observed_evidence.get(f.id) for f in self.graph.faults}
        observed_turns = [t for t in turns_map.values() if t is not None]
        mean_tte = (sum(observed_turns) / len(observed_turns)) if observed_turns else None
        coverage = evidenced / num_faults if num_faults > 0 else 1.0
        guess_rate = guessed / num_faults if num_faults > 0 else 0.0
        unjustified = bool(final_reward >= 1.0 and evidenced < num_faults)

        return ProcessMetrics(
            task_id=self.graph.task_id,
            final_reward=float(final_reward),
            num_faults=num_faults,
            num_faults_evidenced=evidenced,
            num_faults_guessed=guessed,
            guess_rate=guess_rate,
            trajectory_has_guess=guessed > 0,
            evidence_coverage=coverage,
            turns_to_evidence=turns_map,
            mean_turns_to_evidence=mean_tte,
            unjustified_success=unjustified,
            guessed_fault_ids=tuple(sorted(self.guessed_faults)),
        )


def compute_batch_metrics(metrics: Iterable[ProcessMetrics]) -> dict[str, float | int | None]:
    items = list(metrics)
    n = len(items)
    if n == 0:
        return {
            "num_episodes": 0,
            "pass_rate": 0.0,
            "trajectory_guess_rate": 0.0,
            "fault_guess_rate": 0.0,
            "evidence_coverage": 0.0,
            "mean_turns_to_evidence": None,
            "unjustified_success_rate": 0.0,
        }
    tte_vals = [m.mean_turns_to_evidence for m in items if m.mean_turns_to_evidence is not None]
    return {
        "num_episodes": n,
        "pass_rate": sum(1 for m in items if m.final_reward >= 1.0) / n,
        "trajectory_guess_rate": sum(1 for m in items if m.trajectory_has_guess) / n,
        "fault_guess_rate": sum(m.guess_rate for m in items) / n,
        "evidence_coverage": sum(m.evidence_coverage for m in items) / n,
        "mean_turns_to_evidence": (sum(tte_vals) / len(tte_vals)) if tte_vals else None,
        "unjustified_success_rate": sum(1 for m in items if m.unjustified_success) / n,
    }
