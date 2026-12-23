"""Clean-room local Docker sandbox backend for OpsSmith-EG multi-turn RL rollouts.

Drop-in replacement for `ModalSandboxManager` when running on a Linux GPU pod
(e.g. Prime Intellect 1x A100/H100/RTX-PRO-6000) with local Docker installed.
Zero cloud sandbox fees, ~0.2s container spawn after first-build image caching,
and identical cold-snapshot clean-room verification.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import threading
from typing import Any
import uuid


def _run_docker(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


class LocalDockerSandbox:
    """Thin handle matching Modal Sandbox's `.terminate()` interface."""

    def __init__(self, container_name: str) -> None:
        self.container_name = container_name
        self._terminated = False

    def terminate(self) -> None:
        if self._terminated:
            return
        self._terminated = True
        try:
            _run_docker(["docker", "rm", "-f", self.container_name], timeout=30)
        except Exception:
            pass


class LocalDockerSandboxManager:
    """Caches built OpsSmith-EG task images locally and runs clean-room rollouts."""

    def __init__(self, image_prefix: str = "opssmith-rl") -> None:
        self.image_prefix = image_prefix
        self._built_images: set[str] = set()
        self._build_locks: dict[str, threading.Lock] = {}
        self._global_lock = threading.Lock()

    def _get_lock(self, key: str) -> threading.Lock:
        with self._global_lock:
            lock = self._build_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._build_locks[key] = lock
            return lock

    def get_task_image(self, task_dir: Path) -> str:
        tag = f"{self.image_prefix}/{task_dir.name}:base"
        if tag in self._built_images:
            return tag
        lock = self._get_lock(tag)
        with lock:
            if tag in self._built_images:
                return tag
            # Reuse existing image if already present in local Docker daemon
            inspect = _run_docker(["docker", "image", "inspect", tag], timeout=15)
            if inspect.returncode != 0:
                env_dir = task_dir / "environment"
                res = _run_docker(
                    ["docker", "build", "-q", "-t", tag, str(env_dir)],
                    timeout=300,
                )
                if res.returncode != 0:
                    raise RuntimeError(
                        f"ImageBuildError: docker build failed for {task_dir.name}: "
                        f"{(res.stderr or res.stdout).strip()[-400:]}"
                    )
            self._built_images.add(tag)
            return tag

    def create_episode_sandbox(self, task_dir: Path, timeout: int = 360) -> LocalDockerSandbox:
        del timeout  # enforced per-exec and via container cleanup
        tag = self.get_task_image(task_dir)
        cname = f"rl-ep-{task_dir.name[:24]}-{uuid.uuid4().hex[:8]}"
        res = _run_docker(
            [
                "docker", "run", "-d",
                "--name", cname,
                "--memory", "512m",
                "--cpus", "0.5",
                tag,
                "sleep", "3600",
            ],
            timeout=60,
        )
        if res.returncode != 0:
            raise RuntimeError(f"docker run failed for {task_dir.name}: {res.stderr.strip()[:300]}")
        sb = LocalDockerSandbox(cname)
        # Boot services via canonical_init; redirect stdio so background daemons never hold exec open
        try:
            _run_docker(
                [
                    "docker", "exec", cname,
                    "bash", "-lc", "/opt/canonical_init/start.sh start </dev/null >/dev/null 2>&1 || true",
                ],
                timeout=45,
            )
        except Exception:
            pass
        return sb

    def exec_bash(
        self,
        sb: LocalDockerSandbox,
        command: str,
        timeout: int = 35,
        max_stdout: int = 2500,
        max_stderr: int = 1200,
    ) -> tuple[int, str, str]:
        try:
            res = _run_docker(
                ["docker", "exec", sb.container_name, "bash", "-lc", command],
                timeout=timeout,
            )
            return int(res.returncode), (res.stdout or "")[:max_stdout], (res.stderr or "")[:max_stderr]
        except subprocess.TimeoutExpired:
            return 124, "", f"Command timed out after {timeout}s"
        except Exception as exc:
            return 124, "", f"Command execution error: {exc}"

    def clean_room_verify(self, task_dir: Path, sb: LocalDockerSandbox) -> dict[str, Any]:
        """Cold-snapshot the agent container, terminate it, and grade as root in a fresh container."""
        snap_tag = f"opssmith-snap-{uuid.uuid4().hex[:10]}"
        verify_name = f"opssmith-verify-{uuid.uuid4().hex[:10]}"
        canonical_init = (task_dir / "environment" / "canonical_init").resolve()
        verifier_dir = (task_dir / "verifier").resolve()

        try:
            # 1. Cold filesystem snapshot
            c_res = _run_docker(["docker", "commit", sb.container_name, snap_tag], timeout=60)
            if c_res.returncode != 0:
                return {
                    "passed": False,
                    "score": 0.0,
                    "error": f"docker commit failed: {c_res.stderr.strip()[:300]}",
                }
        finally:
            # 2. Always terminate agent container (kills live processes / in-memory cheats)
            sb.terminate()

        try:
            # 3. Boot fresh verifier container as root with read-only canonical_init & verifier overlays
            v_res = _run_docker(
                [
                    "docker", "run", "--rm",
                    "--name", verify_name,
                    "-u", "root",
                    "--memory", "512m",
                    "--cpus", "0.5",
                    "-v", f"{canonical_init}:/opt/canonical_init:ro",
                    "-v", f"{verifier_dir}:/verifier:ro",
                    snap_tag,
                    "python3", "/verifier/verify.py",
                ],
                timeout=120,
            )
            stdout = (v_res.stdout or "").strip()
            stderr = (v_res.stderr or "").strip()
            for line in reversed(stdout.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        data = json.loads(line)
                        if "passed" in data:
                            passed = bool(data["passed"]) and v_res.returncode == 0
                            data["passed"] = passed
                            data["score"] = 1.0 if passed else 0.0
                            return data
                    except json.JSONDecodeError:
                        pass
            passed = v_res.returncode == 0
            return {
                "passed": passed,
                "score": 1.0 if passed else 0.0,
                "error": "" if passed else (stderr[-400:] or stdout[-400:] or f"verify.py exited {v_res.returncode}"),
            }
        except subprocess.TimeoutExpired:
            return {"passed": False, "score": 0.0, "error": "verify.py timed out after 120s"}
        except Exception as exc:
            return {"passed": False, "score": 0.0, "error": f"clean_room_verify error: {exc}"}
        finally:
            try:
                _run_docker(["docker", "rm", "-f", verify_name], timeout=20)
            except Exception:
                pass
            try:
                _run_docker(["docker", "rmi", "-f", snap_tag], timeout=20)
            except Exception:
                pass
