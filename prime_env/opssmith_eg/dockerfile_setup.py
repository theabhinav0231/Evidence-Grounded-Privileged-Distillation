"""Parse and execute OpsSmith-EG task Dockerfiles inside a verifiers v1 Runtime.

All 300 OpsSmith-EG tasks build from official pullable Alpine base images
(`alpine:3.19` or `alpine:3.21`) using deterministic `RUN`, `COPY`, `USER`,
`WORKDIR`, and `CMD` instructions. Replaying those instructions inside
`Task.setup()` provisions each task identically on local Docker and Prime
Sandboxes without requiring 300 prebuilt custom registry images.
"""

from __future__ import annotations

import io
import json
import shlex
import tarfile
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from verifiers.v1.runtimes import Runtime


@dataclass(frozen=True)
class ParsedDockerfile:
    base_image: str
    user: str
    workdir: str
    steps: tuple[tuple[str, str], ...]
    start_cmd: str


def _logical_lines(dockerfile_text: str) -> list[str]:
    """Join Dockerfile backslash continuations and drop comments/blanks."""
    lines: list[str] = []
    buf = ""
    for raw in dockerfile_text.replace("\r\n", "\n").splitlines():
        stripped = raw.strip()
        if not buf and (not stripped or stripped.startswith("#")):
            continue
        if raw.rstrip().endswith("\\"):
            buf += raw.rstrip()[:-1] + " "
        else:
            buf += raw
            cleaned = buf.strip()
            if cleaned and not cleaned.startswith("#"):
                lines.append(cleaned)
            buf = ""
    if buf.strip() and not buf.strip().startswith("#"):
        lines.append(buf.strip())
    return lines


def parse_dockerfile(dockerfile_text: str) -> ParsedDockerfile:
    """Parse an OpsSmith-EG Dockerfile into base image, user, workdir, and ordered steps."""
    base_image = "alpine:3.19"
    user = "root"
    workdir = "/srv/app"
    steps: list[tuple[str, str]] = []
    start_cmd = "/opt/canonical_init/start.sh start"

    for line in _logical_lines(dockerfile_text):
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        instr, arg = parts[0].upper(), parts[1].strip()
        if instr == "FROM":
            base_image = arg.split()[0]
        elif instr == "USER":
            user = arg.split()[0]
        elif instr == "WORKDIR":
            workdir = arg
        elif instr in ("RUN", "COPY"):
            steps.append((instr, arg))
        elif instr == "CMD":
            # Default OpsSmith-EG CMD is: ["sh", "-c", "/opt/canonical_init/start.sh start && sleep infinity"]
            if "/opt/canonical_init/start.sh" in arg:
                start_cmd = "/opt/canonical_init/start.sh start"

    return ParsedDockerfile(
        base_image=base_image,
        user=user,
        workdir=workdir,
        steps=tuple(steps),
        start_cmd=start_cmd,
    )


def _make_build_tar(
    env_files: dict[str, str],
    start_sh: str,
    inject_faults_sh: str,
) -> bytes:
    """Pack relative environment files into an LF-normalized gzipped tarball matching Dockerfile COPY paths."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def _add(rel_name: str, text: str, executable: bool = False) -> None:
            data = text.replace("\r\n", "\n").encode("utf-8")
            info = tarfile.TarInfo(name=rel_name)
            info.size = len(data)
            info.mode = 0o755 if executable else 0o644
            tar.addfile(info, io.BytesIO(data))

        for rel_path, content in env_files.items():
            clean_rel = rel_path.replace("\\", "/").lstrip("/")
            if clean_rel == "Dockerfile":
                continue
            if not clean_rel.startswith(("app/", "canonical_init/")) and clean_rel != "inject_faults.sh":
                clean_rel = f"app/{clean_rel}"
            _add(clean_rel, content, executable=clean_rel.endswith(".sh"))

        if start_sh:
            _add("canonical_init/start.sh", start_sh, executable=True)
        if inject_faults_sh:
            _add("inject_faults.sh", inject_faults_sh, executable=True)

    return buf.getvalue()


async def provision_task_container(
    runtime: Runtime,
    dockerfile_text: str,
    environment_files_json: str,
    start_sh: str,
    inject_faults_sh: str,
) -> ParsedDockerfile:
    """Provision a live Alpine container to match the task's Dockerfile and start services."""
    parsed = parse_dockerfile(dockerfile_text)
    env_files: dict[str, str] = json.loads(environment_files_json)

    # 1. Upload build context into temporary staging directory (removed before agent starts).
    staging_tar = "/tmp/_opssmith_build.tgz"
    staging_dir = "/tmp/_opssmith_build"
    await runtime.write(staging_tar, _make_build_tar(env_files, start_sh, inject_faults_sh))
    res = await runtime.run(
        [
            "sh",
            "-c",
            f"rm -rf {staging_dir} && mkdir -p {staging_dir} && "
            f"tar -xzf {staging_tar} -C {staging_dir} && rm -f {staging_tar}",
        ],
        {},
    )
    if res.exit_code != 0:
        raise RuntimeError(
            f"Failed to unpack OpsSmith-EG build context (exit {res.exit_code}): "
            f"{(res.stderr or res.stdout).strip()[-500:]}"
        )

    # 2. Replay COPY and RUN instructions in exact Dockerfile order.
    #    Group consecutive COPYs into a single shell call to minimize exec overhead.
    copy_cmds: list[str] = []

    async def _flush_copies() -> None:
        if not copy_cmds:
            return
        script = " && ".join(copy_cmds)
        copy_cmds.clear()
        r = await runtime.run(["sh", "-c", script], {})
        if r.exit_code != 0:
            raise RuntimeError(
                f"OpsSmith-EG COPY step failed (exit {r.exit_code}): "
                f"{(r.stderr or r.stdout).strip()[-500:]}"
            )

    for instr, arg in parsed.steps:
        if instr == "COPY":
            tokens = shlex.split(arg)
            if len(tokens) != 2:
                continue
            src_rel, dst = tokens[0].lstrip("/"), tokens[1]
            src_abs = f"{staging_dir}/{src_rel}"
            dst_dir = dst.rsplit("/", 1)[0] if "/" in dst else "/"
            copy_cmds.append(
                f"mkdir -p {shlex.quote(dst_dir)} && cp -a {shlex.quote(src_abs)} {shlex.quote(dst)}"
            )
        elif instr == "RUN":
            await _flush_copies()
            r = await runtime.run(["sh", "-c", arg], {})
            if r.exit_code != 0:
                raise RuntimeError(
                    f"OpsSmith-EG RUN step failed (exit {r.exit_code}): "
                    f"{arg[:160]} -> {(r.stderr or r.stdout).strip()[-500:]}"
                )

    await _flush_copies()

    # 3. Clean-room scrub: remove staging directory and any leftover inject_faults.sh.
    await runtime.run(
        ["sh", "-c", f"rm -rf {staging_dir} {staging_tar} /tmp/inject_faults.sh"],
        {},
    )

    # 4. Start task services using canonical_init/start.sh (matching Dockerfile USER/CMD).
    #    Redirect stdio from/to /dev/null and a temp log so background daemons never hold
    #    open pipes that block `docker exec`.
    if parsed.user and parsed.user != "root":
        start_shell = (
            f"setpriv --reuid={shlex.quote(parsed.user)} --regid={shlex.quote(parsed.user)} "
            f"--init-groups sh -c {shlex.quote(parsed.start_cmd)} "
            "</dev/null >/tmp/_opssmith_start.log 2>&1 || true; "
            "rm -f /tmp/_opssmith_start.log"
        )
    else:
        start_shell = (
            f"sh -c {shlex.quote(parsed.start_cmd)} "
            "</dev/null >/tmp/_opssmith_start.log 2>&1 || true; "
            "rm -f /tmp/_opssmith_start.log"
        )
    # Note: broken tasks intentionally have failing services on boot (e.g. broken nginx/postgres
    # config), so `start.sh start` may return non-zero — matching `CMD` behavior.
    await runtime.run(["sh", "-c", start_shell], {})

    return parsed
