"""Unit tests for the OpsSmith-EG generator core (stdlib unittest)."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from generator import registry  # noqa: E402
from generator.emitter import EmitError, check_l1, fault_manifest, instruction  # noqa: E402
from generator.render import MissingToken, fill, skin_vars  # noqa: E402
from generator.types import ComposedTask, FaultSpec  # noqa: E402


class RenderTests(unittest.TestCase):
    def test_fill_replaces_tokens(self) -> None:
        self.assertEqual(fill("port {{port}} on {{service}}", {"port": 8080, "service": "api"}), "port 8080 on api")

    def test_fill_raises_on_unknown_token(self) -> None:
        with self.assertRaises(MissingToken):
            fill("{{nope}}", {})

    def test_single_braces_survive(self) -> None:
        self.assertEqual(fill('{"name": "x"}', {}), '{"name": "x"}')


class RegistryTests(unittest.TestCase):
    def test_every_stack_plan_matches_counts_and_shapes(self) -> None:
        expected = {
            "fastapi_sqlite": (50, 7),
            "nginx_upstream": (50, 7),
            "redis_worker": (45, 7),
            "postgres_api": (40, 6),
            "node_express_proxy": (40, 7),
            "cron_pipeline": (35, 6),
            "caddy_sqlite": (40, 0),
        }
        totals = {"one": 0, "indep2": 0, "chain2": 0, "chain3": 0}
        for stack_id, (total, id_count) in expected.items():
            try:
                module = registry.load_stack(stack_id)
            except ModuleNotFoundError:
                continue
            self.assertEqual(sum(module.SHAPE_PLAN.values()), total, stack_id)
            for shape, count in module.SHAPE_PLAN.items():
                totals[shape] += count
                if shape != "one":
                    available = len(registry.enumerate_combos(stack_id, shape))
                    self.assertLessEqual(count, available, (stack_id, shape))
            self.assertEqual(sum(module.ID_PLAN.values()), id_count, stack_id)
            tasks = registry.plan_stack(stack_id, 42)
            self.assertEqual(len(tasks), total, stack_id)
            self.assertEqual(sum(1 for task in tasks if task.split == "id_test"), id_count, stack_id)
        self.assertEqual(totals, {"one": 95, "indep2": 75, "chain2": 75, "chain3": 55})

    def test_chain_dependencies_are_ordered(self) -> None:
        tasks = registry.plan_stack("fastapi_sqlite", 42)
        chains = [task for task in tasks if task.shape in {"chain2", "chain3"}]
        self.assertTrue(chains)
        for task in chains:
            for index, fault in enumerate(task.faults):
                for mask in fault.masks:
                    earlier = [f.slug for f in task.faults[:index]]
                    self.assertIn(mask, earlier, task.task_id)

    def test_independent_pairs_never_depend_on_each_other(self) -> None:
        tasks = registry.plan_stack("nginx_upstream", 42)
        for task in tasks:
            if task.shape != "indep2":
                continue
            first, second = task.faults
            self.assertNotIn(first.slug, second.masks)
            self.assertNotIn(second.slug, first.masks)
            self.assertFalse(first.blocks or second.blocks, task.task_id)

    def test_plan_is_deterministic(self) -> None:
        left = [t.task_id for t in registry.plan_stack("fastapi_sqlite", 7)]
        right = [t.task_id for t in registry.plan_stack("fastapi_sqlite", 7)]
        self.assertEqual(left, right)

    def test_task_ids_unique(self) -> None:
        ids = []
        for stack in registry.ordered_stack_ids():
            try:
                registry.load_stack(stack)
            except ModuleNotFoundError:
                continue
            ids.extend(task.task_id for task in registry.plan_stack(stack, 42))
        self.assertEqual(len(ids), len(set(ids)))

    def test_id_splits_use_held_out_skins(self) -> None:
        for stack_id in registry.ordered_stack_ids():
            try:
                registry.load_stack(stack_id)
            except ModuleNotFoundError:
                continue
            tasks = registry.plan_stack(stack_id, 42)
            id_tasks = [t for t in tasks if t.split == "id_test"]
            train = [t for t in tasks if t.split == "train"]
            if stack_id == registry.OOD_STACK:
                self.assertFalse(id_tasks)
                self.assertTrue(all(t.split == "ood_test" for t in tasks))
                continue
            self.assertTrue(id_tasks, stack_id)
            self.assertTrue(all(t.skin.key in {s.key for s in registry.load_stack(stack_id).SKINS[4:]} for t in id_tasks))
            self.assertTrue(all(t.skin.key in {s.key for s in registry.load_stack(stack_id).SKINS[:4]} for t in train))
            train_combos = {tuple(f.slug for f in t.faults) for t in train}
            for task in id_tasks:
                combo = tuple(f.slug for f in task.faults)
                if task.shape == "one":
                    continue
                self.assertNotIn(combo, train_combos, task.task_id)


class FullStackTests(unittest.TestCase):
    @unittest.skipUnless(__import__("os").environ.get("OPSMITH_FULL"), "set OPSMITH_FULL=1 for the full 7-stack check")
    def test_all_seven_stacks_exist(self) -> None:
        for stack_id in registry.ordered_stack_ids():
            module = registry.load_stack(stack_id)
            self.assertTrue(module.SKINS, stack_id)
            self.assertGreaterEqual(len(module.SHAPE_PLAN), 4, stack_id)


class EmitterTests(unittest.TestCase):
    def _task(self) -> ComposedTask:
        return registry.plan_stack("fastapi_sqlite", 42)[0]

    def test_instruction_has_url_and_restart_and_no_count(self) -> None:
        task = self._task()
        text = instruction(task)
        self.assertIn(f"http://127.0.0.1:{task.skin.public_port}", text)
        self.assertIn("/opt/canonical_init/start.sh restart", text)
        self.assertNotIn("two bugs", text.lower())

    def test_fault_manifest_records_dependencies(self) -> None:
        task = next(t for t in registry.plan_stack("fastapi_sqlite", 42) if t.shape == "chain2")
        payload = fault_manifest(task)
        self.assertIn('"depends_on"', payload)
        self.assertIn('"probe"', payload)

    def test_l1_checker_rejects_paths_and_digits(self) -> None:
        task = registry.plan_stack("fastapi_sqlite", 42)[0]
        module = registry.load_stack(task.stack)
        broken = replace(task.faults[0], l1="Inspect /etc/app/config.toml and raise the value to 16 after review.")
        bad_task = replace(task, faults=(broken,))
        with self.assertRaises(EmitError):
            check_l1(bad_task, module)

    def test_l1_checker_rejects_repair_verbs(self) -> None:
        task = registry.plan_stack("fastapi_sqlite", 42)[0]
        module = registry.load_stack(task.stack)
        broken = replace(task.faults[0], l1="Restart the process and update the configuration before you inspect the logs again.")
        with self.assertRaises(EmitError):
            check_l1(replace(task, faults=(broken,)), module)


class TypesTests(unittest.TestCase):
    def test_depends_maps_slugs_to_fault_ids(self) -> None:
        task = next(t for t in registry.plan_stack("fastapi_sqlite", 42) if t.shape == "chain2")
        depends = task.depends
        self.assertEqual(set(depends), {f"f{i + 1}" for i in range(len(task.faults))})
        self.assertTrue(depends["f2"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
