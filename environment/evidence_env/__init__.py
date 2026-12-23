"""evidence_env: Evidence-Graph contract, causal tracker, and process metrics for OpsSmith-EG / EGPD."""

from .schema import (
    EvidenceGraph,
    EvidenceMatcher,
    FaultSpec,
    LocusSpec,
    PrivilegeEntry,
    check_l1_leaks,
    load_evidence_graph,
)
from .tracker import (
    EvidenceTracker,
    ProcessMetrics,
    TurnRecord,
    compute_batch_metrics,
    infer_files_read,
    infer_files_written,
)

__all__ = [
    "EvidenceGraph",
    "EvidenceMatcher",
    "FaultSpec",
    "LocusSpec",
    "PrivilegeEntry",
    "check_l1_leaks",
    "load_evidence_graph",
    "EvidenceTracker",
    "ProcessMetrics",
    "TurnRecord",
    "compute_batch_metrics",
    "infer_files_read",
    "infer_files_written",
]
