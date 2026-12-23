"""Core dataclasses for the OpsSmith-EG compositional task generator."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

LAYERS = ("boot", "proxy", "auth", "app", "storage", "background")
LOCUS_TYPES = ("file", "cron", "permission", "env", "service_unit", "database")
SHAPES = ("one", "indep2", "chain2", "chain3")
SPLITS = ("train", "id_test", "ood_test")


@dataclass(frozen=True)
class DomainSkin:
    """A deterministic domain skin: names, endpoints, paths, ports, decoys."""

    key: str
    service: str
    domain: str
    resource: str
    resource_one: str
    public_port: int
    config_path: str
    env_path: str
    data_dir: str
    db_path: str
    log_dir: str
    static_dir: str
    backend_port: int = 0
    proxy_conf: str = ""
    extra: dict[str, str] = field(default_factory=dict, compare=False)
    decoys: tuple[str, ...] = ()

    def get(self, name: str, default: str = "") -> str:
        return self.extra.get(name, default)

    @property
    def config_name(self) -> str:
        return self.config_path.rsplit("/", 1)[-1]

    @property
    def log_path(self) -> str:
        return f"{self.log_dir}/service.log"


@dataclass(frozen=True)
class FileSpec:
    """One baseline file copied into the image."""

    src: str          # relative name under environment/app/
    dest: str         # absolute container path
    content: str
    owner: str = "operator"
    mode: str = "0644"


@dataclass(frozen=True)
class EvidenceSpec:
    kind: str                      # output_regex | file_read
    pattern: str = ""
    path: str = ""
    must_contain_regex: str = ""
    description: str = ""

    def as_yaml(self) -> dict[str, str]:
        data: dict[str, str] = {"kind": self.kind, "description": self.description}
        if self.kind == "output_regex":
            data["pattern"] = self.pattern
        else:
            data["path"] = self.path
            data["must_contain_regex"] = self.must_contain_regex
        return data


@dataclass(frozen=True)
class CheatSpec:
    name: str
    script: str


@dataclass(frozen=True)
class FaultSpec:
    """One atomic, independently injectable/repairable fault."""

    slug: str
    layer: str
    locus_type: str
    locus_path: str
    locus_symbol: str
    summary: str
    inject: str
    solve: str
    probe: str
    evidence: tuple[EvidenceSpec, ...]
    l1: str
    l2: str
    l3: str
    symptoms: tuple[str, ...]
    requirements: tuple[str, ...]
    verify: tuple[str, ...]
    requires_root: bool = False
    blocks: bool = False                 # prevents the stack from serving at all
    masks: tuple[str, ...] = ()          # slugs that must be repaired first
    conflicts: tuple[str, ...] = ()      # slugs that cannot coexist
    verify_params: dict[str, Any] = field(default_factory=dict, compare=False)
    cheats: tuple[CheatSpec, ...] = ()
    fix_predicate: str = ""
    ref_root_cause: str = ""

    @property
    def locus(self) -> dict[str, str]:
        return {"type": self.locus_type, "path": self.locus_path, "symbol": self.locus_symbol}


@dataclass(frozen=True)
class ComposedTask:
    task_id: str
    stack: str
    skin: DomainSkin
    faults: tuple[FaultSpec, ...]      # ordered, dependencies first
    shape: str
    split: str
    index: int
    seed: int

    @property
    def fault_ids(self) -> tuple[str, ...]:
        return tuple(f"f{i + 1}" for i in range(len(self.faults)))

    @property
    def requires_root(self) -> bool:
        return any(f.requires_root for f in self.faults)

    @property
    def difficulty(self) -> str:
        if self.shape == "one":
            return "easy_med"
        if self.shape == "indep2":
            return "medium"
        return "hard"

    @property
    def depends(self) -> dict[str, tuple[str, ...]]:
        """fault_id -> ids it depends on, derived from ordered masks."""
        by_slug = {f.slug: f"f{i + 1}" for i, f in enumerate(self.faults)}
        result: dict[str, tuple[str, ...]] = {}
        for index, fault in enumerate(self.faults):
            deps = []
            for mask in fault.masks:
                if mask in by_slug and by_slug[mask] != f"f{index + 1}":
                    deps.append(by_slug[mask])
            result[f"f{index + 1}"] = tuple(sorted(deps))
        return result
