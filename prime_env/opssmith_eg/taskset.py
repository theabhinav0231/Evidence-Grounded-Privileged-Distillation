"""OpsSmith-EG verifiers v1 Taskset and Task implementation."""

from __future__ import annotations

import asyncio
import shlex
from collections.abc import Iterable
from typing import TYPE_CHECKING, ClassVar, Literal

from datasets import load_dataset
from pydantic import Field

from verifiers.v1.configs.task import TaskConfig
from verifiers.v1.configs.taskset import TasksetConfig
from verifiers.v1.state import State
from verifiers.v1.task import Task, TaskData, TaskTimeout
from verifiers.v1.taskset import Taskset
from verifiers.v1.utils.decorators import metric, reward

if TYPE_CHECKING:
    from verifiers.v1.runtimes import Runtime
    from verifiers.v1.trace import Trace

from .dockerfile_setup import parse_dockerfile, provision_task_container
from .evidence import ProcessMetrics, score_trace_evidence

MAX_VERIFIER_OUTPUT_CHARS = 8192

SYSTEM_PROMPT = (
    "You are an SRE / Linux systems debugging agent operating inside a live container.\n"
    "Diagnose the failing service by inspecting logs, configs, permissions, processes, and "
    "runtime state BEFORE editing files. Fix all root causes cleanly, restart services using "
    "/opt/canonical_init/start.sh, and verify that the service remains healthy across restarts."
)


class OpsSmithEGTaskConfig(TaskConfig):
    dense_evidence_weight: float = Field(0.0, ge=0.0, le=0.95)
    """Optional dense evidence-coverage reward weight for partial-credit RL training.
    0.0 (default) uses pure binary verified pass/fail (0.0 / 1.0). When > 0, failed
    trajectories earn up to `dense_evidence_weight * evidence_coverage * (1 - 0.5 * guess_rate)`
    (strictly < 1.0), while only full clean-room verifier pass earns 1.0."""
    verify_timeout_sec: float = Field(120.0, gt=0.0)
    """Timeout in seconds for running the clean-room double-restart verify.py script."""


class OpsSmithEGConfig(TasksetConfig):
    repo_id: str = "abhinav0231/opssmith-eg"
    """HuggingFace dataset repository containing the 300 OpsSmith-EG tasks."""
    split: Literal["train", "id_test", "ood_test", "all"] = "train"
    """Dataset split to load (`train`: 220, `id_test`: 40, `ood_test`: 40 unseen caddy_sqlite, `all`: 300)."""
    stacks: list[str] | None = None
    """Optional filter restricting tasks to specific stacks (e.g. ['nginx_flask', 'caddy_sqlite'])."""
    tasks: list[str] | None = None
    """Optional filter restricting to specific task IDs (e.g. ['caddy_001_body_limit_tiny'])."""
    max_faults: int | None = Field(None, ge=1, le=3)
    """Optional upper bound on fault count (1, 2, or 3)."""
    task: OpsSmithEGTaskConfig = OpsSmithEGTaskConfig()


class OpsSmithEGData(TaskData):
    """Serializable per-task payload for OpsSmith-EG."""

    stack: str
    split: str
    fault_count: int
    skin: str = ""
    difficulty: str = ""
    shape: str = ""
    task_user: str = "operator"
    dockerfile: str
    start_sh: str
    inject_faults_sh: str
    environment_files_json: str
    evidence_graph_yaml: str
    verify_py: str
    solve_sh: str


class OpsSmithEGTask(Task[OpsSmithEGData, State, OpsSmithEGTaskConfig]):
    """Single OpsSmith-EG containerized debugging task with clean-room verifier & evidence metrics."""

    NEEDS_CONTAINER: ClassVar[bool] = True

    async def setup(self, trace: Trace, runtime: Runtime) -> None:
        """Provision the Alpine base image using the task's Dockerfile and start services."""
        await provision_task_container(
            runtime=runtime,
            dockerfile_text=self.data.dockerfile,
            environment_files_json=self.data.environment_files_json,
            start_sh=self.data.start_sh,
            inject_faults_sh=self.data.inject_faults_sh,
        )

    async def _run_verify(self, runtime: Runtime) -> tuple[int, str, str]:
        """Stage verify.py into /tmp, run it as root, and immediately remove it."""
        verify_path = "/tmp/.opssmith_verify.py"
        verify_bytes = self.data.verify_py.replace("\r\n", "\n").encode("utf-8")
        root_rt = (
            runtime.with_user("root")
            if runtime.backend.SUPPORTS_USER_SWITCHING
            else runtime
        )
        await root_rt.write(verify_path, verify_bytes)
        try:
            res = await asyncio.wait_for(
                root_rt.run(["python3", verify_path], {}),
                timeout=self.config.verify_timeout_sec,
            )
            return res.exit_code, res.stdout, res.stderr
        finally:
            await root_rt.run(["rm", "-f", verify_path], {})

    async def validate(self, runtime: Runtime) -> bool:
        """Model-free gold check for `vf-validate`: apply oracle solve.sh and run verify.py."""
        solve_path = "/tmp/.opssmith_solve.sh"
        solve_bytes = self.data.solve_sh.replace("\r\n", "\n").encode("utf-8")
        root_rt = (
            runtime.with_user("root")
            if runtime.backend.SUPPORTS_USER_SWITCHING
            else runtime
        )
        await root_rt.write(solve_path, solve_bytes)
        try:
            if self.data.task_user and self.data.task_user != "root":
                cmd = (
                    f"chmod 755 {shlex.quote(solve_path)} && "
                    f"setpriv --reuid={shlex.quote(self.data.task_user)} "
                    f"--regid={shlex.quote(self.data.task_user)} --init-groups "
                    f"bash {shlex.quote(solve_path)}"
                )
            else:
                cmd = f"chmod 755 {shlex.quote(solve_path)} && bash {shlex.quote(solve_path)}"
            solve_res = await asyncio.wait_for(
                root_rt.run(["sh", "-c", cmd], {}),
                timeout=self.config.verify_timeout_sec,
            )
            if solve_res.exit_code != 0:
                return False
        finally:
            await root_rt.run(["rm", "-f", solve_path], {})

        exit_code, _stdout, _stderr = await self._run_verify(runtime)
        return exit_code == 0

    def _compute_process_metrics(self, trace: Trace, final_reward: float) -> ProcessMetrics:
        cached = trace.info.get("_opssmith_process_metrics_obj")
        if isinstance(cached, ProcessMetrics) and cached.final_reward == final_reward:
            return cached
        pm = score_trace_evidence(
            evidence_graph_yaml=self.data.evidence_graph_yaml,
            trace=trace,
            final_reward=final_reward,
        )
        trace.info["_opssmith_process_metrics"] = {
            "evidence_coverage": pm.evidence_coverage,
            "guess_rate": pm.guess_rate,
            "unjustified_success": 1.0 if pm.unjustified_success else 0.0,
            "num_faults": pm.num_faults,
            "num_faults_evidenced": pm.num_faults_evidenced,
            "num_faults_guessed": pm.num_faults_guessed,
            "guessed_fault_ids": list(pm.guessed_fault_ids),
        }
        return pm

    @reward(weight=1.0)
    async def verified_pass(self, trace: Trace, runtime: Runtime) -> float:
        """Run clean-room double-restart verify.py; optionally blend dense evidence credit."""
        exit_code, stdout, stderr = await self._run_verify(runtime)
        passed = 1.0 if exit_code == 0 else 0.0
        trace.info.setdefault("scoring_diagnostics", {})["opssmith_eg"] = {
            "exit_code": exit_code,
            "stdout": stdout[-MAX_VERIFIER_OUTPUT_CHARS:],
            "stderr": stderr[-MAX_VERIFIER_OUTPUT_CHARS:],
        }

        pm = self._compute_process_metrics(trace, final_reward=passed)
        if passed >= 1.0 or self.config.dense_evidence_weight <= 0.0:
            return passed
        # Dense partial credit strictly < 1.0 (0.0 on untouched container -> passes noop check).
        dense = self.config.dense_evidence_weight * pm.evidence_coverage * (1.0 - 0.5 * pm.guess_rate)
        return round(min(0.95, max(0.0, dense)), 4)

    @metric
    async def evidence_coverage(self, trace: Trace) -> float:
        """Fraction of causal faults whose real container evidence was observed before termination."""
        cached = trace.info.get("_opssmith_process_metrics")
        if isinstance(cached, dict) and "evidence_coverage" in cached:
            return float(cached["evidence_coverage"])
        final_r = 1.0 if trace.reward >= 1.0 else 0.0
        return self._compute_process_metrics(trace, final_r).evidence_coverage

    @metric
    async def guess_rate(self, trace: Trace) -> float:
        """Fraction of faults whose locus was edited before its causal evidence appeared."""
        cached = trace.info.get("_opssmith_process_metrics")
        if isinstance(cached, dict) and "guess_rate" in cached:
            return float(cached["guess_rate"])
        final_r = 1.0 if trace.reward >= 1.0 else 0.0
        return self._compute_process_metrics(trace, final_r).guess_rate

    @metric
    async def unjustified_success(self, trace: Trace) -> float:
        """1.0 if task passed verification while at least one causal fault lacked observed evidence."""
        cached = trace.info.get("_opssmith_process_metrics")
        if isinstance(cached, dict) and "unjustified_success" in cached:
            return float(cached["unjustified_success"])
        final_r = 1.0 if trace.reward >= 1.0 else 0.0
        return 1.0 if self._compute_process_metrics(trace, final_r).unjustified_success else 0.0


class OpsSmithEGTaskset(Taskset[OpsSmithEGTask, OpsSmithEGConfig]):
    """OpsSmith-EG 300-task Linux/SRE debugging benchmark for verifiers v1 and prime-rl."""

    def load(self) -> Iterable[OpsSmithEGTask]:
        splits = ["train", "id_test", "ood_test"] if self.config.split == "all" else [self.config.split]
        allowed_stacks = set(self.config.stacks) if self.config.stacks else None
        allowed_tasks = set(self.config.tasks) if self.config.tasks else None

        for split_name in splits:
            ds = load_dataset(self.config.repo_id, split=split_name)
            for row in ds:
                task_id = str(row["task_id"])
                stack = str(row["stack"])
                fault_count = int(row["fault_count"])

                if allowed_stacks is not None and stack not in allowed_stacks:
                    continue
                if allowed_tasks is not None and task_id not in allowed_tasks:
                    continue
                if self.config.max_faults is not None and fault_count > self.config.max_faults:
                    continue

                dockerfile = str(row["dockerfile"])
                parsed_df = parse_dockerfile(dockerfile)
                data = OpsSmithEGData(
                    id=task_id,
                    name=task_id,
                    description=f"OpsSmith-EG {stack} ({fault_count} fault{'s' if fault_count != 1 else ''})",
                    prompt=str(row["instruction"]),
                    system_prompt=SYSTEM_PROMPT,
                    image=parsed_df.base_image,
                    workdir=parsed_df.workdir,
                    timeout=TaskTimeout(setup=180.0, scoring=self.config.task.verify_timeout_sec),
                    stack=stack,
                    split=split_name,
                    fault_count=fault_count,
                    skin=str(row.get("skin") or ""),
                    difficulty=str(row.get("difficulty") or ""),
                    shape=str(row.get("shape") or ""),
                    task_user=parsed_df.user,
                    dockerfile=dockerfile,
                    start_sh=str(row["start_sh"]),
                    inject_faults_sh=str(row["inject_faults_sh"]),
                    environment_files_json=str(row["environment_files_json"]),
                    evidence_graph_yaml=str(row["evidence_graph_yaml"]),
                    verify_py=str(row["verify_py"]),
                    solve_sh=str(row["solve_sh"]),
                )
                yield OpsSmithEGTask(data, self.config.task)
