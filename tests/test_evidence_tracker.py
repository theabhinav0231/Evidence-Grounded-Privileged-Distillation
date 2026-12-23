"""Unit tests for evidence_env schema, L1 leak checks, causal tracker, and process metrics."""

from __future__ import annotations

import unittest

from evidence_env.schema import check_l1_leaks, parse_evidence_graph
from evidence_env.tracker import (
    EvidenceTracker,
    TurnRecord,
    compute_batch_metrics,
)


def _sample_two_fault_raw() -> dict:
    return {
        "version": "1.0",
        "task_id": "fastapi_01_pool_and_cron",
        "stack": "fastapi_sqlite",
        "faults": [
            {
                "id": "f1",
                "depends_on": [],
                "summary": "DB connection pool size set to 1",
                "locus": {
                    "type": "file",
                    "path": "/etc/app/config.toml",
                    "symbol": "db.max_connections",
                },
                "evidence": [
                    {
                        "kind": "output_regex",
                        "pattern": r"PoolExhaustedError|max_connections=1 exceeded",
                    },
                    {
                        "kind": "file_read",
                        "path": "/etc/app/config.toml",
                        "must_contain_regex": r"max_connections\s*=\s*1",
                    },
                ],
                "fix_predicate": "max_connections >= 8 and survives restart",
            },
            {
                "id": "f2",
                "depends_on": ["f1"],
                "summary": "Cron job overwrites config.toml every minute",
                "locus": {
                    "type": "cron",
                    "path": "/etc/cron.d/rotate",
                    "symbol": "rotate",
                },
                "evidence": [
                    {
                        "kind": "output_regex",
                        "pattern": r"rotate.*overwrit",
                    }
                ],
                "fix_predicate": "cron no longer overwrites config.toml",
            },
        ],
        "privilege_ladder": {
            "f1": {
                "L1": "The service fails under concurrent database requests while single requests succeed. Inspect logs and database connection settings.",
                "L2": "Root cause: db.max_connections in /etc/app/config.toml is set to 1.",
                "L3": "Set db.max_connections = 8 in /etc/app/config.toml and restart the service.",
            },
            "f2": {
                "L1": "Configuration changes appear to revert periodically; inspect scheduled background tasks.",
                "L2": "Root cause: /etc/cron.d/rotate overwrites /etc/app/config.toml.",
                "L3": "Disable or remove the config overwrite in /etc/cron.d/rotate and restart.",
            },
        },
    }


class TestEvidenceEnv(unittest.TestCase):
    def test_clean_l1_passes_leak_check(self) -> None:
        graph = parse_evidence_graph(_sample_two_fault_raw())
        self.assertEqual(check_l1_leaks(graph), [])

    def test_leaky_l1_detected(self) -> None:
        raw = _sample_two_fault_raw()
        raw["privilege_ladder"]["f1"]["L1"] = "Change max_connections to 8 in /etc/app/config.toml."
        graph = parse_evidence_graph(raw)
        violations = check_l1_leaks(graph)
        self.assertGreaterEqual(len(violations), 3)

    def test_cycle_detection(self) -> None:
        raw = _sample_two_fault_raw()
        raw["faults"][0]["depends_on"] = ["f2"]
        with self.assertRaises(ValueError):
            parse_evidence_graph(raw)

    def test_causal_unlocking_and_teacher_context_grouping(self) -> None:
        graph = parse_evidence_graph(_sample_two_fault_raw())
        tracker = EvidenceTracker(graph)

        # Turn 0: unrelated health check -> nothing unlocked, teacher context empty
        u0 = tracker.record_turn(TurnRecord(turn_idx=0, command="curl -s http://127.0.0.1:8000/health", stdout='{"ok":true}'))
        self.assertEqual(u0, [])
        self.assertEqual(tracker.build_teacher_context(turn_idx=0), "")

        # Turn 1: f2 pattern appears BEFORE f1 is observed -> blocked by depends_on=[f1]
        u1 = tracker.record_turn(TurnRecord(turn_idx=1, command="cat /var/log/syslog", stdout="rotate job overwriting file"))
        self.assertEqual(u1, [])

        # Turn 2: read /etc/app/config.toml showing max_connections = 1 -> unlocks f1
        u2 = tracker.record_turn(
            TurnRecord(turn_idx=2, command="cat /etc/app/config.toml", stdout="[db]\nmax_connections = 1\n")
        )
        self.assertEqual(u2, ["f1"])
        # For turn 2 itself, evidence was NOT yet observed before turn 2 -> still empty
        self.assertEqual(tracker.build_teacher_context(turn_idx=2), "")
        # For turn 3, f1 IS unlocked -> L3 hint for f1 only
        ctx3 = tracker.build_teacher_context(turn_idx=3)
        self.assertIn("[f1 | L3]", ctx3)
        self.assertNotIn("[f2 | L3]", ctx3)

        # Turn 3: edit config.toml (justified because f1 observed at turn 2) + observe f2 evidence
        u3 = tracker.record_turn(
            TurnRecord(
                turn_idx=3,
                command="sed -i 's/max_connections = 1/max_connections = 8/' /etc/app/config.toml && cat /var/log/cron.log",
                stdout="rotate: overwritten config",
            )
        )
        self.assertEqual(u3, ["f2"])

        # Turn 4: remove cron file (justified because f2 observed at turn 3)
        u4 = tracker.record_turn(TurnRecord(turn_idx=4, command="rm -f /etc/cron.d/rotate", stdout=""))
        self.assertEqual(u4, [])

        # Grouping check: turns 0,1,2 share (L0,L0); turn 3 has (L3,L0); turn 4 has (L3,L3) -> 3 <= |F|+1 groups
        groups = tracker.group_turns_by_teacher_context()
        self.assertEqual(len(groups), 3)

        metrics = tracker.compute_metrics(final_reward=1.0)
        self.assertEqual(metrics.guess_rate, 0.0)
        self.assertFalse(metrics.trajectory_has_guess)
        self.assertEqual(metrics.evidence_coverage, 1.0)
        self.assertFalse(metrics.unjustified_success)
        self.assertEqual(metrics.turns_to_evidence, {"f1": 2, "f2": 3})

    def test_guess_and_unjustified_success_detection(self) -> None:
        graph = parse_evidence_graph(_sample_two_fault_raw())
        tracker = EvidenceTracker(graph)

        # Agent blindly edits /etc/app/config.toml on turn 0 without ever reading logs/config
        tracker.record_turn(
            TurnRecord(
                turn_idx=0,
                command="sed -i 's/max_connections = 1/max_connections = 8/' /etc/app/config.toml",
                stdout="",
            )
        )
        metrics = tracker.compute_metrics(final_reward=1.0)
        self.assertTrue(metrics.trajectory_has_guess)
        self.assertEqual(metrics.guessed_fault_ids, ("f1",))
        self.assertEqual(metrics.guess_rate, 0.5)
        self.assertEqual(metrics.evidence_coverage, 0.0)
        self.assertTrue(metrics.unjustified_success)

        batch = compute_batch_metrics([metrics])
        self.assertEqual(batch["pass_rate"], 1.0)
        self.assertEqual(batch["trajectory_guess_rate"], 1.0)
        self.assertEqual(batch["unjustified_success_rate"], 1.0)

    def test_read_only_commands_with_redirections_not_marked_as_writes_or_guesses(self) -> None:
        from evidence_env.tracker import infer_files_written

        # Pure read commands with 2>/dev/null, 2>&1, or chained unrelated rm must NOT mark config.toml written
        self.assertEqual(infer_files_written("cat /etc/app/config.toml 2>/dev/null"), [])
        self.assertEqual(infer_files_written("ls -la /etc/app/config.toml 2>&1"), [])
        self.assertEqual(infer_files_written("grep max_connections /etc/app/config.toml 2>/dev/null || true"), [])
        self.assertEqual(infer_files_written("cat /etc/app/config.toml && rm -f /tmp/scratch.txt"), ["/tmp/scratch.txt"])

        # True writes (with or without space after >, tee, sed -i) MUST still be detected
        self.assertEqual(infer_files_written("echo 'max_connections = 8' >/etc/app/config.toml"), ["/etc/app/config.toml"])
        self.assertEqual(infer_files_written("sed -i 's/1/8/' /etc/app/config.toml"), ["/etc/app/config.toml"])
        self.assertEqual(infer_files_written("cat /tmp/new | tee /etc/app/config.toml"), ["/etc/app/config.toml"])

        # End-to-end tracker: reading config.toml with 2>/dev/null unlocks f1 with ZERO false guess
        graph = parse_evidence_graph(_sample_two_fault_raw())
        tracker = EvidenceTracker(graph)
        unlocked = tracker.record_turn(
            TurnRecord(
                turn_idx=0,
                command="cat /etc/app/config.toml 2>/dev/null",
                stdout="[db]\nmax_connections = 1\n",
            )
        )
        self.assertEqual(unlocked, ["f1"])
        self.assertEqual(tracker.guessed_faults, set())
        metrics = tracker.compute_metrics(final_reward=0.0)
        self.assertFalse(metrics.trajectory_has_guess)
        self.assertEqual(metrics.guess_rate, 0.0)


if __name__ == "__main__":
    unittest.main()
