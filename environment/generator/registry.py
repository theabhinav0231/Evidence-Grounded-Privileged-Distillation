"""Fault compatibility, dependency resolution and deterministic task planning."""

from __future__ import annotations

import hashlib
import importlib
from dataclasses import replace

from .types import ComposedTask, DomainSkin, FaultSpec, SHAPES

STACK_MODULES = {
    "fastapi_sqlite": "generator.stacks.fastapi_sqlite",
    "nginx_upstream": "generator.stacks.nginx_upstream",
    "redis_worker": "generator.stacks.redis_worker",
    "postgres_api": "generator.stacks.postgres_api",
    "node_express_proxy": "generator.stacks.node_express_proxy",
    "cron_pipeline": "generator.stacks.cron_pipeline",
    "caddy_sqlite": "generator.stacks.caddy_sqlite",
}

OOD_STACK = "caddy_sqlite"


def load_stack(stack_id: str):
    return importlib.import_module(STACK_MODULES[stack_id])


def ordered_stack_ids() -> list[str]:
    return list(STACK_MODULES)


def structural_faults(module) -> dict[str, FaultSpec]:
    return module.build_faults(module.SKINS[0])


def _conflict(a: FaultSpec, b: FaultSpec) -> bool:
    if b.slug in a.conflicts or a.slug in b.conflicts:
        return True
    if a.blocks and b.blocks:
        # Two boot-breaking faults hide each other, so neither can be staged.
        return True
    if a.locus_path == b.locus_path:
        if a.locus_symbol == b.locus_symbol:
            return True
        if a.locus_type == "env":
            return True
    return False


def _depends(a: FaultSpec, b: FaultSpec) -> bool:
    """True when b can only be observed after a has been repaired."""
    if a.slug in b.masks:
        return True
    if a.blocks and not b.blocks:
        return True
    if a.blocks and b.blocks:
        return True
    return False


def _compatible(seq: tuple[FaultSpec, ...]) -> bool:
    for i in range(len(seq)):
        for j in range(i + 1, len(seq)):
            if _conflict(seq[i], seq[j]):
                return False
    return True


def _chain_ok(seq: tuple[FaultSpec, ...]) -> bool:
    for i in range(len(seq) - 1):
        if not _depends(seq[i], seq[i + 1]):
            return False
    return True


def enumerate_combos(stack_id: str, shape: str) -> list[tuple[str, ...]]:
    module = load_stack(stack_id)
    faults = structural_faults(module)
    slugs = sorted(faults)
    combos: list[tuple[str, ...]] = []
    if shape == "one":
        combos = [(slug,) for slug in slugs]
    elif shape == "indep2":
        for i, left in enumerate(slugs):
            for right in slugs[i + 1:]:
                pair = (faults[left], faults[right])
                if not _compatible(pair):
                    continue
                if _depends(pair[0], pair[1]) or _depends(pair[1], pair[0]):
                    continue
                combos.append((left, right))
    elif shape == "chain2":
        for left in slugs:
            for right in slugs:
                if left == right:
                    continue
                pair = (faults[left], faults[right])
                if not _compatible(pair):
                    continue
                if _depends(pair[0], pair[1]):
                    combos.append((left, right))
    elif shape == "chain3":
        for a in slugs:
            for b in slugs:
                if b == a:
                    continue
                for c in slugs:
                    if c in (a, b):
                        continue
                    triple = (faults[a], faults[b], faults[c])
                    if not _compatible(triple):
                        continue
                    if _chain_ok(triple):
                        combos.append((a, b, c))
    else:
        raise ValueError(f"unknown shape {shape!r}")
    return combos


def _rank(seed: int, stack_id: str, shape: str, combo: tuple[str, ...]) -> str:
    payload = f"{seed}|{stack_id}|{shape}|{'-'.join(combo)}".encode()
    return hashlib.blake2s(payload, digest_size=12).hexdigest()


def _materialize(module, skin: DomainSkin, combo: tuple[str, ...]) -> tuple[FaultSpec, ...]:
    faults = module.build_faults(skin)
    chosen = [faults[slug] for slug in combo]
    resolved: list[FaultSpec] = []
    seen: set[str] = set()
    for index, fault in enumerate(chosen):
        masks = {m for m in fault.masks if m in seen}
        if index > 0:
            previous = chosen[index - 1]
            if _depends(previous, fault):
                masks.add(previous.slug)
        resolved.append(replace(fault, masks=tuple(sorted(masks))))
        seen.add(fault.slug)
    return tuple(resolved)


def plan_stack(stack_id: str, seed: int) -> list[ComposedTask]:
    module = load_stack(stack_id)
    ood = stack_id == OOD_STACK
    plan: dict[str, int] = module.SHAPE_PLAN
    id_plan: dict[str, int] = {} if ood else module.ID_PLAN
    tasks: list[ComposedTask] = []
    counter = 0
    for shape in SHAPES:
        total = int(plan.get(shape, 0))
        id_count = int(id_plan.get(shape, 0))
        train_count = total - id_count
        combos = enumerate_combos(stack_id, shape)
        combos.sort(key=lambda combo: _rank(seed, stack_id, shape, combo))
        if len(combos) < total:
            if shape != "one":
                raise ValueError(f"{stack_id}/{shape}: only {len(combos)} combos for {total} tasks")
            base = list(combos)
            while len(combos) < total:
                combos.append(base[len(combos) % len(base)])
        train_combos = combos[:train_count]
        id_combos = combos[train_count:train_count + id_count]
        for offset, combo in enumerate(train_combos):
            counter += 1
            skin = module.SKINS[offset % 4]
            tasks.append(
                ComposedTask(
                    task_id=f"{module.SHORT}_{counter:03d}_{combo[0]}",
                    stack=stack_id,
                    skin=skin,
                    faults=_materialize(module, skin, combo),
                    shape=shape,
                    split="ood_test" if ood else "train",
                    index=counter,
                    seed=seed,
                )
            )
        for offset, combo in enumerate(id_combos):
            counter += 1
            skin = module.SKINS[4 + (offset % 2)]
            tasks.append(
                ComposedTask(
                    task_id=f"{module.SHORT}_{counter:03d}_{combo[0]}",
                    stack=stack_id,
                    skin=skin,
                    faults=_materialize(module, skin, combo),
                    shape=shape,
                    split="ood_test" if ood else "id_test",
                    index=counter,
                    seed=seed,
                )
            )
    return tasks


def plan_all(seed: int) -> list[ComposedTask]:
    tasks: list[ComposedTask] = []
    for stack_id in ordered_stack_ids():
        tasks.extend(plan_stack(stack_id, seed))
    return tasks
