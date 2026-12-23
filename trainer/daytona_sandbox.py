"""Clean-room Daytona CPU Sandbox execution backend for OpsSmith-EG multi-turn RL rollouts.

Drop-in replacement for `ModalSandboxManager` that runs all rollout and clean-room
verifier sandboxes on Daytona CPU credits (saving Modal credits completely).

Clean-room verification protocol (PLAN.md §2.4):
  1. Build & cache each task's base image from `environment/Dockerfile` as a named
     Daytona snapshot (`opssmith-task-<task_name>`), thread-safe across parallel rollouts.
  2. Boot an ephemeral agent CPU sandbox from that snapshot (`ttl_minutes` circuit breaker).
  3. On verify, capture a cold filesystem snapshot (`opssmith-tmp-<uuid>`), delete the
     agent sandbox (kills all live processes / in-memory cheats), and boot a brand-new
     verifier sandbox from that temporary snapshot.
  4. Overlay trusted `canonical_init/` and `verifier/` from outside via a single base64
     exec round-trip, execute `python3 /verifier/verify.py`, and parse its JSON verdict.
  5. In `finally:`, delete both the verifier sandbox and the temporary snapshot so zero
     stale snapshots or sandboxes ever accumulate.

Requires:
  pip install "daytona[v0-sdk]>=2,<3"
  DAYTONA_API_KEY in environment.
"""

from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path
import re
import shlex
import threading
import time
import uuid
from typing import Any

from daytona import Daytona
from daytona.v0 import (
    CreateSandboxFromSnapshotParams,
    CreateSnapshotParams,
    Image,
    Resources,
)

TASK_SNAPSHOT_PREFIX = "opssmith-v4-"
TMP_SNAPSHOT_PREFIX = "opssmith-tmp-"


def _safe_name(prefix: str, raw: str, max_len: int = 63) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-")
    name = f"{prefix}{slug}"
    return name[:max_len].rstrip("-")


class _DaytonaSandboxHandle:
    """Thin wrapper giving Daytona sandboxes `.terminate()` parity with `modal.Sandbox`."""

    def __init__(self, client: Daytona, sandbox: Any) -> None:
        self._client = client
        self._sandbox = sandbox
        self._deleted = False
        self._lock = threading.Lock()

    @property
    def id(self) -> str:
        return str(self._sandbox.id)

    def exec_cmd(self, cmd: str, timeout: int = 35) -> tuple[int, str]:
        res = self._sandbox.process.exec(cmd, timeout=timeout)
        rc = int(getattr(res, "exit_code", 0) or 0)
        out = getattr(res, "result", "") or ""
        return rc, out

    def create_snapshot(self, name: str, timeout: float = 90) -> None:
        self._sandbox.create_snapshot(name=name, timeout=timeout)

    def terminate(self) -> None:
        with self._lock:
            if self._deleted:
                return
            self._deleted = True
        try:
            self._client.v0.delete(self._sandbox)
        except Exception:
            pass


class DaytonaSandboxManager:
    """Caches reusable task snapshots on Daytona CPU tier with leak-free temp cleanup."""

    def __init__(
        self,
        cpu: int = 1,
        memory_gb: int = 1,
        disk_gb: int = 1,
        snapshot_build_timeout: float = 300.0,
        snapshot_prefix: str = TASK_SNAPSHOT_PREFIX,
    ) -> None:
        if not os.environ.get("DAYTONA_API_KEY", "").strip():
            raise RuntimeError("DAYTONA_API_KEY is not set in environment.")
        self.client = Daytona()
        self.cpu = cpu
        self.memory_gb = memory_gb
        self.disk_gb = disk_gb
        self.snapshot_build_timeout = snapshot_build_timeout
        self.snapshot_prefix = snapshot_prefix

        self._cache_lock = threading.Lock()
        self._build_locks: dict[str, threading.Lock] = {}
        self._snapshot_cache: dict[str, str] = {}

    def _get_build_lock(self, key: str) -> threading.Lock:
        with self._cache_lock:
            if key not in self._build_locks:
                self._build_locks[key] = threading.Lock()
            return self._build_locks[key]

    def _snapshot_exists(self, snap_name: str) -> bool:
        try:
            snap = self.client.v0.snapshot.get(snap_name)
            state = str(getattr(snap, "state", "")).lower()
            return "error" not in state and "fail" not in state and "deleted" not in state
        except Exception:
            return False

    def get_task_snapshot(self, task_dir: Path) -> str:
        """Return (building & caching if needed) the reusable Daytona snapshot name for `task_dir`."""
        key = str(task_dir.resolve())
        with self._cache_lock:
            if key in self._snapshot_cache:
                return self._snapshot_cache[key]

        lock = self._get_build_lock(key)
        with lock:
            with self._cache_lock:
                if key in self._snapshot_cache:
                    return self._snapshot_cache[key]

            snap_name = _safe_name(self.snapshot_prefix, task_dir.name)
            if not self._snapshot_exists(snap_name):
                dockerfile = task_dir / "environment" / "Dockerfile"
                if not dockerfile.exists():
                    raise FileNotFoundError(f"Missing Dockerfile: {dockerfile}")
                img = Image.from_dockerfile(dockerfile).dockerfile_commands(["USER root"])
                self.client.v0.snapshot.create(
                    CreateSnapshotParams(
                        name=snap_name,
                        image=img,
                        entrypoint=["/bin/sh", "-c", "while true; do sleep 3600; done"],
                        resources=Resources(
                            cpu=self.cpu,
                            memory=self.memory_gb,
                            disk=self.disk_gb,
                        ),
                    ),
                    timeout=self.snapshot_build_timeout,
                )

            with self._cache_lock:
                self._snapshot_cache[key] = snap_name
            return snap_name

    def _create_with_disk_retry(self, params: CreateSandboxFromSnapshotParams, timeout: int = 120) -> Any:
        """Retry briefly on async delete lag ('Total disk/CPU limit exceeded')."""
        last_exc: Exception | None = None
        for attempt in range(4):
            try:
                return self.client.v0.create(params, timeout=timeout)
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                if ("disk limit" in msg or "cpu limit" in msg) and attempt < 3:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise
        raise last_exc  # type: ignore[misc]

    def create_episode_sandbox(self, task_dir: Path, timeout: int = 360) -> _DaytonaSandboxHandle:
        key = str(task_dir.resolve())
        try:
            snap_name = self.get_task_snapshot(task_dir)
            ttl_min = max(10, int(math.ceil(timeout / 60.0)) + 2)
            raw_sb = self._create_with_disk_retry(
                CreateSandboxFromSnapshotParams(
                    snapshot=snap_name,
                    ephemeral=True,
                    auto_stop_interval=0,
                    auto_delete_interval=0,
                    ttl_minutes=ttl_min,
                ),
                timeout=120,
            )
            handle = _DaytonaSandboxHandle(self.client, raw_sb)
        except Exception:
            with self._cache_lock:
                self._snapshot_cache.pop(key, None)
            raise

        # Best-effort boot via canonical_init as operator (matching Dockerfile USER)
        try:
            handle.exec_cmd(
                "su -s /bin/bash operator -c '/opt/canonical_init/start.sh start || true' "
                "2>/dev/null || /opt/canonical_init/start.sh start || true",
                timeout=60,
            )
        except Exception:
            pass
        return handle

    def exec_bash(
        self,
        sb: _DaytonaSandboxHandle,
        command: str,
        timeout: int = 35,
        max_stdout: int = 2500,
        max_stderr: int = 1200,
    ) -> tuple[int, str, str]:
        try:
            # Daytona process.exec returns combined output in `.result`; split stdout/stderr
            # cleanly via a temp stderr file so downstream evidence parsing stays identical.
            # Run as non-root `operator` if present so agent privilege matches Docker.
            marker = f"__OPSSMITH_ERR_{uuid.uuid4().hex[:8]}__"
            qcmd = shlex.quote(command)
            wrapped = (
                f"if id operator >/dev/null 2>&1; then "
                f"su -s /bin/bash operator -c {qcmd} 2> /tmp/{marker}.err; "
                f"else bash -lc {qcmd} 2> /tmp/{marker}.err; fi; "
                f"__rc=$?; "
                f"printf '\\n{marker}\\n'; "
                f"cat /tmp/{marker}.err 2>/dev/null || true; "
                f"rm -f /tmp/{marker}.err; "
                f"exit $__rc"
            )
            rc, combined = sb.exec_cmd(wrapped, timeout=timeout)
            if f"\n{marker}\n" in combined:
                stdout, stderr = combined.split(f"\n{marker}\n", 1)
            else:
                stdout, stderr = combined, ""
            return int(rc), stdout[:max_stdout], stderr[:max_stderr]
        except Exception as exc:
            return 124, "", f"Command execution error/timeout: {exc}"

    def _delete_snapshot_quiet(self, snap_name: str) -> None:
        try:
            self.client.v0.snapshot.delete(snap_name)
        except Exception:
            pass

    def clean_room_verify(self, task_dir: Path, sb: _DaytonaSandboxHandle) -> dict[str, Any]:
        """Cold-snapshot the agent sandbox, delete it, grade in a fresh sandbox, and clean up."""
        temp_snap = f"{TMP_SNAPSHOT_PREFIX}{uuid.uuid4().hex[:16]}"
        vsb: _DaytonaSandboxHandle | None = None
        snap_created = False
        try:
            # 1. Cold filesystem snapshot (freezes disk state; 1 retry on transient host load)
            for attempt in range(2):
                try:
                    sb.create_snapshot(temp_snap, timeout=90)
                    snap_created = True
                    break
                except Exception as exc:
                    if attempt == 0 and "temporarily unavailable" in str(exc).lower():
                        time.sleep(3.0)
                        continue
                    raise
        except Exception as exc:
            sb.terminate()
            return {"passed": False, "score": 0.0, "error": f"create_snapshot failed: {exc}"}

        # 2. Terminate agent sandbox (kills all live processes / in-memory cheats)
        sb.terminate()

        try:
            # 3. Boot fresh verifier sandbox directly from the cold filesystem snapshot
            raw_vsb = self._create_with_disk_retry(
                CreateSandboxFromSnapshotParams(
                    snapshot=temp_snap,
                    ephemeral=True,
                    auto_stop_interval=0,
                    auto_delete_interval=0,
                    ttl_minutes=5,
                ),
                timeout=120,
            )
            vsb = _DaytonaSandboxHandle(self.client, raw_vsb)

            # 4. Overlay trusted canonical_init and verifier from outside into the fresh sandbox
            overlay_cmds = ["mkdir -p /opt/canonical_init /verifier"]
            for local_dir, remote_dir in (
                (task_dir / "environment" / "canonical_init", "/opt/canonical_init"),
                (task_dir / "verifier", "/verifier"),
            ):
                for fp in sorted(local_dir.iterdir()):
                    if fp.is_file():
                        b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
                        overlay_cmds.append(
                            f"printf '%s' '{b64}' | base64 -d > '{remote_dir}/{fp.name}'"
                        )
            overlay_cmds.append("chmod +x /opt/canonical_init/start.sh /verifier/verify.py || true")
            vsb.exec_cmd("bash -lc \"" + " && ".join(overlay_cmds) + "\"", timeout=45)

            # 5. Execute verify.py inside the fresh clean-room verifier sandbox (as operator if present)
            rc, output = vsb.exec_cmd(
                "if id operator >/dev/null 2>&1; then su -s /bin/bash operator -c 'python3 /verifier/verify.py'; "
                "else python3 /verifier/verify.py; fi",
                timeout=120,
            )
            output = (output or "").strip()

            # Parse last JSON line from verify.py stdout
            for line in reversed(output.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        data = json.loads(line)
                        if "passed" in data:
                            data.setdefault("score", 1.0 if data["passed"] else 0.0)
                            return data
                    except json.JSONDecodeError:
                        pass

            return {
                "passed": rc == 0,
                "score": 1.0 if rc == 0 else 0.0,
                "error": output[:400] or f"verify.py exited {rc}",
            }
        except Exception as exc:
            return {"passed": False, "score": 0.0, "error": f"clean_room_verify error: {exc}"}
        finally:
            if vsb is not None:
                vsb.terminate()
            if snap_created:
                self._delete_snapshot_quiet(temp_snap)

    def cleanup_stale_tmp_snapshots(self) -> int:
        """Delete any leftover temporary clean-room snapshots from crashed runs."""
        removed = 0
        try:
            res = self.client.v0.snapshot.list(limit=100)
            items = getattr(res, "items", []) or []
            for snap in items:
                name = str(getattr(snap, "name", ""))
                state = str(getattr(snap, "state", "")).lower()
                if name.startswith(TMP_SNAPSHOT_PREFIX) and "remov" not in state and "delet" not in state:
                    self._delete_snapshot_quiet(name)
                    removed += 1
        except Exception:
            pass
        return removed
