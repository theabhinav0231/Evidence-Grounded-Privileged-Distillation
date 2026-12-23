"""Clean-room Modal Sandbox execution backend for OpsSmith-EG multi-turn RL rollouts.

Replaces local Docker containers with high-concurrency cloud CPU `modal.Sandbox`
containers so Colab A100 can run 16-32 parallel rollouts directly without Docker-in-Docker.

Clean-room verification protocol (PLAN.md §2.4):
  1. Build task image from `environment/Dockerfile` via `modal.Image.from_dockerfile`
     (cached by Modal across steps).
  2. Run agent episode inside `modal.Sandbox.create(image=img, app=app)`.
  3. Freeze cold filesystem snapshot (`snap_img = sb.snapshot_filesystem()`) and
     terminate the agent sandbox (kills all in-memory/live-process cheats).
  4. Overlay trusted `canonical_init/` and `verifier/` from outside onto `snap_img`
     and grade inside a brand-new verifier sandbox running `python3 /verifier/verify.py`.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import modal


class ModalSandboxManager:
    """Caches Modal App + built task images across training steps."""

    def __init__(self, app_name: str = "opssmith-eg-sandboxes") -> None:
        self.app = modal.App.lookup(app_name, create_if_missing=True)
        self._image_cache: dict[str, modal.Image] = {}

    def get_task_image(self, task_dir: Path) -> modal.Image:
        key = str(task_dir.resolve())
        if key not in self._image_cache:
            env_dir = task_dir / "environment"
            dockerfile = env_dir / "Dockerfile"
            # Modal's Image.from_dockerfile builds & caches the task container cleanly in cloud
            self._image_cache[key] = modal.Image.from_dockerfile(
                str(dockerfile),
                context_dir=str(env_dir),
            )
        return self._image_cache[key]

    def create_episode_sandbox(self, task_dir: Path, timeout: int = 360) -> modal.Sandbox:
        key = str(task_dir.resolve())
        try:
            img = self.get_task_image(task_dir)
            sb = modal.Sandbox.create(
                "sleep",
                "3600",
                image=img,
                app=self.app,
                timeout=timeout,
                cpu=0.25,
                memory=512,
            )
        except Exception:
            self._image_cache.pop(key, None)
            raise
        # Best-effort boot via canonical_init (boot-crash / slow-pg tasks may exit non-zero)
        try:
            proc = sb.exec("bash", "-lc", "/opt/canonical_init/start.sh start || true", timeout=60)
            proc.wait()
        except Exception:
            pass
        return sb

    def exec_bash(
        self,
        sb: modal.Sandbox,
        command: str,
        timeout: int = 35,
        max_stdout: int = 2500,
        max_stderr: int = 1200,
    ) -> tuple[int, str, str]:
        try:
            proc = sb.exec("bash", "-lc", command, timeout=timeout)
            stdout = proc.stdout.read() or ""
            stderr = proc.stderr.read() or ""
            rc = proc.wait()
            return int(rc), stdout[:max_stdout], stderr[:max_stderr]
        except Exception as exc:
            return 124, "", f"Command execution error/timeout: {exc}"

    def clean_room_verify(self, task_dir: Path, sb: modal.Sandbox) -> dict[str, Any]:
        """Cold-snapshot the agent sandbox, terminate it, and grade in a fresh overlaid sandbox."""
        vsb: modal.Sandbox | None = None
        try:
            # 1. Cold filesystem snapshot (freezes disk state)
            snap_img = sb.snapshot_filesystem(timeout=90)
        except Exception as exc:
            try:
                sb.terminate()
            except Exception:
                pass
            return {"passed": False, "score": 0.0, "error": f"snapshot_filesystem failed: {exc}"}

        # 2. Terminate agent sandbox (kills all live processes / in-memory cheats)
        try:
            sb.terminate()
        except Exception:
            pass

        try:
            # 3. Boot fresh verifier sandbox directly from the cold filesystem snapshot
            vsb = modal.Sandbox.create(
                "sleep",
                "300",
                image=snap_img,
                app=self.app,
                timeout=180,
                cpu=0.25,
                memory=512,
            )

            # 4. Overlay trusted canonical_init and verifier from outside into the fresh sandbox
            #    (single base64 exec round-trip; avoids deprecated Sandbox.open() API)
            overlay_cmds = ["mkdir -p /opt/canonical_init /verifier"]
            for local_dir, remote_dir in (
                (task_dir / "environment" / "canonical_init", "/opt/canonical_init"),
                (task_dir / "verifier", "/verifier"),
            ):
                for fp in sorted(local_dir.iterdir()):
                    if fp.is_file():
                        b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
                        overlay_cmds.append(f"printf '%s' '{b64}' | base64 -d > '{remote_dir}/{fp.name}'")
            overlay_cmds.append("chmod +x /opt/canonical_init/start.sh /verifier/verify.py || true")
            p_ov = vsb.exec("bash", "-lc", " && ".join(overlay_cmds), timeout=30)
            p_ov.wait()

            # 5. Execute verify.py inside the fresh clean-room verifier sandbox
            proc = vsb.exec("python3", "/verifier/verify.py", timeout=120)
            stdout = (proc.stdout.read() or "").strip()
            stderr = (proc.stderr.read() or "").strip()
            rc = int(proc.wait())

            # Parse last JSON line from verify.py stdout
            for line in reversed(stdout.splitlines()):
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
                "error": stderr[:400] or stdout[:400] or f"verify.py exited {rc}",
            }
        except Exception as exc:
            return {"passed": False, "score": 0.0, "error": f"clean_room_verify error: {exc}"}
        finally:
            if vsb is not None:
                try:
                    vsb.terminate()
                except Exception:
                    pass
