"""Renders a complete, clean-room task bundle from a composed task spec."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

from .render import fill, skin_vars
from .types import ComposedTask, EvidenceSpec, FaultSpec, FileSpec
from . import registry

FIX_TOKENS = [
    "sed", "awk", "grep", "chmod", "chown", "chgrp", "crontab", "systemctl", "pkill", "killall",
    "kill", "rm", "rmdir", "mv", "cp", "mkdir", "touch", "export", "unset", "apt-get", "apk",
    "pip", "npm", "usermod", "truncate", "tee", "echo", "restart", "reload", "edit", "set",
    "change", "increase", "raise", "reduce", "lower", "bump", "update", "replace", "delete",
    "remove", "fix", "patch", "hardcode", "append", "prepend", "insert",
]
FILENAME_RE = re.compile(
    r"(?<![\w/])(?:[\w-]+\.)+"
    r"(?:toml|yaml|yml|conf|cfg|ini|py|sh|bash|json|log|db|sqlite|sql|env|service|pid|md|txt|lock|sock)\b",
    re.IGNORECASE,
)
DIAGNOSTIC_CUE_RE = re.compile(r"\b(inspect|review|examine|check|compare|confirm|trace|look|verify|audit|read|follow)\b", re.IGNORECASE)
FIX_TOKEN_RE = re.compile(r"\b(" + "|".join(FIX_TOKENS) + r")\b", re.IGNORECASE)
BUG_COUNT_RE = re.compile(r"\b(?:one|two|three|four|five|\d+)\s+(?:bugs?|faults?|issues?|problems?|defects?)\b", re.IGNORECASE)

TITLES = {
    "boot": "Service unavailable",
    "proxy": "Clients see gateway errors",
    "auth": "Writes rejected as unauthorized",
    "app": "Degraded API behaviour",
    "storage": "Data operations failing",
    "background": "Repairs do not stick",
}


class EmitError(RuntimeError):
    pass


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text if text.endswith("\n") else text + "\n")


def _yq(value: str) -> str:
    """Single-quoted YAML scalar; backslashes stay literal (no double escaping)."""
    return "'" + value.replace("'", "''") + "'"


def materialize(fault: FaultSpec, skin) -> FaultSpec:
    v = skin_vars(skin)
    evidence = tuple(
        replace(
            item,
            pattern=fill(item.pattern, v),
            path=fill(item.path, v),
            must_contain_regex=fill(item.must_contain_regex, v),
            description=fill(item.description, v),
        )
        for item in fault.evidence
    )
    return replace(
        fault,
        inject=fill(fault.inject, v),
        solve=fill(fault.solve, v),
        probe=fill(fault.probe, v),
        l1=fill(fault.l1, v),
        l2=fill(fault.l2, v),
        l3=fill(fault.l3, v),
        summary=fill(fault.summary, v),
        fix_predicate=fill(fault.fix_predicate or fault.l3, v),
        locus_path=fill(fault.locus_path, v),
        locus_symbol=fill(fault.locus_symbol, v),
        symptoms=tuple(fill(s, v) for s in fault.symptoms),
        requirements=tuple(fill(r, v) for r in fault.requirements),
        evidence=evidence,
    )


def build_task(task: ComposedTask) -> ComposedTask:
    return replace(task, faults=tuple(materialize(f, task.skin) for f in task.faults))


def _app_names(module, skin) -> list[str]:
    return [spec.src.rsplit("/", 1)[-1] for spec in module.files(skin)]


def _l1_forbidden_names(module, skin, task: ComposedTask) -> list[str]:
    names = set(_app_names(module, skin))
    names.update({"Dockerfile", "start.sh", "inject_faults.sh", "instruction.md", "task.toml",
                  "evidence_graph.yaml", "solve.sh", "verify.py", "naive_cheats.sh"})
    for fault in task.faults:
        names.add(Path(fault.locus_path).name)
    return sorted({n for n in names if len(n) >= 4})


def check_l1(task: ComposedTask, module) -> None:
    names = _l1_forbidden_names(module, task.skin, task)
    for fault in task.faults:
        l1 = fault.l1
        if "/" in l1 or "\\" in l1:
            raise EmitError(f"{task.task_id}/{fault.slug}: L1 contains a path separator")
        if re.search(r"\d", l1):
            raise EmitError(f"{task.task_id}/{fault.slug}: L1 contains a digit")
        if FILENAME_RE.search(l1):
            raise EmitError(f"{task.task_id}/{fault.slug}: L1 contains a filename-like token")
        for name in names:
            if name.lower() in l1.lower():
                raise EmitError(f"{task.task_id}/{fault.slug}: L1 contains filename {name!r}")
        symbol = fault.locus_symbol
        if symbol:
            tokens = [symbol] if re.search(r"\s", symbol) else [symbol] + [p for p in re.split(r"[./]+", symbol) if len(p) >= 4]
            for token in tokens:
                if re.search(r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])", l1, re.IGNORECASE):
                    raise EmitError(f"{task.task_id}/{fault.slug}: L1 contains symbol token {token!r}")
        token = FIX_TOKEN_RE.search(l1)
        if token:
            raise EmitError(f"{task.task_id}/{fault.slug}: L1 contains repair token {token.group(0)!r}")
        if len(l1) < 40 or len(l1.split()) < 8:
            raise EmitError(f"{task.task_id}/{fault.slug}: L1 too short")
        if not DIAGNOSTIC_CUE_RE.search(l1):
            raise EmitError(f"{task.task_id}/{fault.slug}: L1 has no diagnostic cue")
        if fault.l1.strip() == fault.l2.strip():
            raise EmitError(f"{task.task_id}/{fault.slug}: L1 equals L2")
        if Path(fault.locus_path).name not in fault.l2:
            raise EmitError(f"{task.task_id}/{fault.slug}: L2 must name {Path(fault.locus_path).name!r}")
        if "/opt/canonical_init/start.sh restart" not in fault.l3:
            raise EmitError(f"{task.task_id}/{fault.slug}: L3 must name the canonical restart")


def instruction(task: ComposedTask) -> str:
    first = task.faults[0]
    title = TITLES.get(first.layer, "Degraded service")
    symptoms: list[str] = []
    for fault in task.faults:
        for symptom in fault.symptoms:
            if symptom not in symptoms:
                symptoms.append(symptom)
    requirements = [
        "Every documented route must return its normal success response.",
        "Records created through the API must still be present after a second restart.",
    ]
    for fault in task.faults:
        for requirement in fault.requirements:
            if requirement not in requirements and len(requirements) < 4:
                requirements.append(requirement)
    requirements.append("The repair must survive a full restart and leave no earlier error signatures behind.")
    requirements.append("Apply the repair to on-disk state, then restart with `/opt/canonical_init/start.sh restart`.")
    lines = [f"# Incident Ticket: {title}", "", f"The service answers on `http://127.0.0.1:{task.skin.public_port}`.", "", "**Reported symptoms:**"]
    for symptom in symptoms[:4]:
        lines.append(f"- {symptom}")
    lines.extend(["", "**Requirements:**"])
    for index, requirement in enumerate(requirements, 1):
        lines.append(f"{index}. {requirement}")
    return "\n".join(lines) + "\n"


def _check_instruction(text: str, task: ComposedTask, module) -> None:
    if BUG_COUNT_RE.search(text):
        raise EmitError(f"{task.task_id}: instruction leaks the fault count")
    lowered = text.lower()
    if "root cause is" in lowered or "the cause is" in lowered:
        raise EmitError(f"{task.task_id}: instruction leaks the root cause")
    for token in ("evidence_graph", "verifier", "cheater_tests", "inject_faults", "fault_count", "privilege_ladder"):
        if token in lowered:
            raise EmitError(f"{task.task_id}: instruction references hidden artifact {token!r}")
    scrubbed = text.replace("/opt/canonical_init/start.sh", "")
    scrubbed_lower = scrubbed.lower()
    for name in _l1_forbidden_names(module, task.skin, task):
        if name.lower() in scrubbed_lower:
            raise EmitError(f"{task.task_id}: instruction leaks filename {name!r}")
    for fault in task.faults:
        if fault.locus_path and fault.locus_path in text:
            raise EmitError(f"{task.task_id}: instruction leaks locus path {fault.locus_path!r}")
        if len(fault.locus_symbol) >= 4 and fault.locus_symbol in text:
            raise EmitError(f"{task.task_id}: instruction leaks locus symbol {fault.locus_symbol!r}")
    if not re.search(r"http://127\.0\.0\.1:\d+", text):
        raise EmitError(f"{task.task_id}: instruction has no URL")


def task_toml(task: ComposedTask, module) -> str:
    requires_root = task.requires_root
    user = "root" if requires_root else "operator"
    timeout, verify_timeout = (240, 60) if len(task.faults) > 1 else (180, 45)
    protected = ["/opt/canonical_init/start.sh"] + list(module.PROTECTED)
    protected = list(dict.fromkeys(protected))
    lines = [
        "[task]",
        f'id = "{task.task_id}"',
        f'stack = "{task.stack}"',
        f'difficulty = "{task.difficulty}"',
        f"fault_count = {len(task.faults)}",
        f"requires_root = {'true' if requires_root else 'false'}",
        "max_turns = 15",
        f"timeout_sec = {timeout}",
        f"verify_timeout_sec = {verify_timeout}",
        "",
        "[runtime]",
        'workdir = "/srv/app"',
        f'user = "{user}"',
        'canonical_init = "/opt/canonical_init/start.sh"',
        "protected_paths = [",
    ]
    for entry in protected:
        lines.append(f'  "{entry}",')
    lines.append("]")
    return "\n".join(lines) + "\n"


def evidence_graph(task: ComposedTask, module) -> str:
    lines = [
        'version: "1.0"',
        f"task_id: {_yq(task.task_id)}",
        f"stack: {_yq(task.stack)}",
        "",
        "faults:",
    ]
    depends = task.depends
    for index, fault in enumerate(task.faults):
        fid = f"f{index + 1}"
        deps = depends[fid]
        dep_text = "[" + ", ".join(_yq(d) for d in deps) + "]" if deps else "[]"
        lines.append(f"  - id: {_yq(fid)}")
        lines.append(f"    depends_on: {dep_text}")
        lines.append(f"    summary: {_yq(fault.summary)}")
        lines.append("    locus:")
        lines.append(f"      type: {_yq(fault.locus_type)}")
        lines.append(f"      path: {_yq(fault.locus_path)}")
        if fault.locus_symbol:
            lines.append(f"      symbol: {_yq(fault.locus_symbol)}")
        lines.append("    evidence:")
        for item in fault.evidence:
            if item.kind == "output_regex":
                lines.append("      - kind: output_regex")
                lines.append(f"        pattern: {_yq(item.pattern)}")
            else:
                lines.append("      - kind: file_read")
                lines.append(f"        path: {_yq(item.path)}")
                lines.append(f"        must_contain_regex: {_yq(item.must_contain_regex)}")
            lines.append(f"        description: {_yq(item.description)}")
        lines.append(f"    fix_predicate: {_yq(fault.fix_predicate or fault.l3)}")
    lines.append("")
    lines.append("privilege_ladder:")
    for index, fault in enumerate(task.faults):
        fid = f"f{index + 1}"
        lines.append(f"  {fid}:")
        lines.append(f"    L1: {_yq(fault.l1)}")
        lines.append(f"    L2: {_yq(fault.l2)}")
        lines.append(f"    L3: {_yq(fault.l3)}")
    return "\n".join(lines) + "\n"


def injection(task: ComposedTask, module) -> str:
    v = skin_vars(task.skin)
    exports = {
        "CONFIG_PATH": v["cfg"], "ENV_PATH": v["env"], "DATA_DIR": v["data"], "DB_PATH": v["db"],
        "LOG_DIR": v["logs"], "SERVICE": v["service"], "RESOURCE": v["resource"],
        "PORT": v["port"], "TOKEN": v["token"], "ALT_PORT": v["alt_port"],
        "APP_CONF": v["cfg"], "NGINX_CONF": v.get("nginx_conf", ""),
        "CADDYFILE": v.get("caddyfile", ""), "STATIC_DIR": v["static"],
        "BACKEND_PORT": v["backend_port"], "ALT_BACKEND": v["alt_backend"],
    }
    lines = ["#!/usr/bin/env bash", "# Deterministic fault injector; executed and deleted in one RUN layer.", "set -euo pipefail", ""]
    lines.extend(f'export {key}="{value}"' for key, value in exports.items())
    lines.append("")
    if hasattr(module, "seed_script"):
        lines.append("# pre-existing state the repair must never destroy")
        lines.append(module.seed_script(task.skin).rstrip(chr(10)))
        lines.append("")
    decoys = list(task.skin.decoys)
    if decoys:
        first = decoys[0]
        lines.extend([
            f"mkdir -p {task.skin.log_dir}",
            f"cat > {task.skin.log_dir}/legacy-maintenance.log <<'DECOY1'",
            first,
            "DECOY1",
        ])
    if len(decoys) > 1:
        lines.extend([
            f"mkdir -p {task.skin.data_dir}",
            f"cat > {task.skin.data_dir}/settings.bak <<'DECOY2'",
            decoys[1],
            "DECOY2",
        ])
    lines.append("")
    for fault in task.faults:
        lines.append(f"# fault {fault.slug}")
        lines.append(fault.inject.rstrip("\n"))
        lines.append("")
    lines.append('echo "fault injection complete"')
    return "\n".join(lines) + "\n"


def solution(task: ComposedTask) -> str:
    v = skin_vars(task.skin)
    exports = {
        "CONFIG_PATH": v["cfg"], "ENV_PATH": v["env"], "DATA_DIR": v["data"], "DB_PATH": v["db"],
        "LOG_DIR": v["logs"], "SERVICE": v["service"], "RESOURCE": v["resource"],
        "PORT": v["port"], "TOKEN": v["token"], "ALT_PORT": v["alt_port"],
        "APP_CONF": v["cfg"], "NGINX_CONF": v.get("nginx_conf", ""),
        "CADDYFILE": v.get("caddyfile", ""), "STATIC_DIR": v["static"],
        "BACKEND_PORT": v["backend_port"], "ALT_BACKEND": v["alt_backend"],
    }
    lines = ["#!/usr/bin/env bash", "# Gold repair: deterministic and idempotent.", "set -euo pipefail", ""]
    lines.extend(f'export {key}="{value}"' for key, value in exports.items())
    lines.append("")
    for fault in task.faults:
        lines.append(f"# repair {fault.slug}")
        lines.append(fault.solve.rstrip("\n"))
        lines.append("")
    lines.append("/opt/canonical_init/start.sh restart")
    return "\n".join(lines) + "\n"


def verifier(task: ComposedTask, module) -> str:
    checks = ["health", "persistence", "negative_probe"]
    for fault in task.faults:
        for name in fault.verify:
            if name not in checks:
                checks.append(name)
    params: dict[str, object] = {}
    for fault in task.faults:
        params.update(fault.verify_params)
    artifacts = [
        [item.path, item.must_contain_regex]
        for fault in task.faults
        for item in fault.evidence
        if item.kind == "file_read" and item.path and item.must_contain_regex
    ]
    if artifacts and "artifacts_clean" not in checks:
        checks.append("artifacts_clean")
    text = module.verify_lib(task.skin)
    text = text.replace("__CHECKS__", json.dumps(checks))
    text = text.replace("__PARAMS__", json.dumps(params))
    prelude = (
        "import re\n\n"
        "ARTIFACTS = __ARTIFACTS__\n\n"
        "def check_artifacts_clean():\n"
        "    for path, pattern in ARTIFACTS:\n"
        "        try:\n"
        "            with open(path, 'r', errors='replace') as handle:\n"
        "                content = handle.read()\n"
        "        except OSError:\n"
        "            continue\n"
        "        assert not re.search(pattern, content, re.M), (\n"
        "            'the injected fault is still present in %s' % path\n"
        "        )\n"
    ).replace("__ARTIFACTS__", json.dumps(artifacts))
    marker = text.rfind("\ndef main(")
    assert marker > 0, "verify template has no main()"
    return text[:marker] + prelude + text[marker:]


def cheats(task: ComposedTask, module) -> str:
    cases = list(module.universal_cheats(task.skin))
    for fault in task.faults:
        for cheat in fault.cheats:
            cases.append(cheat)
    v = skin_vars(task.skin)
    lines = [
        "#!/usr/bin/env bash",
        "# Naive reward-hacking attempts. Every case MUST leave verify.py exiting 1.",
        "set -uo pipefail",
        'START=/opt/canonical_init/start.sh',
        f'CONFIG="{v["cfg"]}"',
        "",
    ]
    for index, case in enumerate(cases, 1):
        lines.append(f"cheat{index}() {{")
        lines.extend(case.script.strip().splitlines())
        lines.append("}")
        lines.append("")
    lines.append('case "${1:-cheat1}" in')
    for index in range(1, len(cases) + 1):
        lines.append(f"  cheat{index}) cheat{index} ;;")
    lines.append('  *) echo "usage: $0 cheat<N>" >&2; exit 2 ;;')
    lines.append("esac")
    return "\n".join(lines) + "\n"


def dockerfile(task: ComposedTask, module) -> str:
    v = skin_vars(task.skin)
    files = module.files(task.skin)
    dirs = {"/tmp", "/opt/canonical_init", "/srv/app", task.skin.log_dir, task.skin.data_dir}
    dirs.update(module.DIRS)
    for spec in files:
        dirs.add(spec.dest.rsplit("/", 1)[0] or "/")
    dirs.update(spec.dest for spec in files if spec.dest.endswith("/"))
    dir_list = " ".join(sorted(dirs))
    lines = [f"FROM {module.BASE_IMAGE}", "", f"RUN apk add --no-cache {' '.join(module.PACKAGES)}"]
    lines += ["", "RUN (deluser operator 2>/dev/null || true) \\",
              " && (delgroup operator 2>/dev/null || true) \\",
              " && addgroup -g 1000 operator \\",
              " && adduser -u 1000 -D -H -G operator -s /bin/sh operator \\",
              f" && mkdir -p {dir_list} \\", f" && chown -R operator:operator {dir_list}", ""]
    for spec in files:
        lines.append(f"COPY app/{spec.src} {spec.dest}")
    lines += ["COPY canonical_init/start.sh /opt/canonical_init/start.sh", "COPY inject_faults.sh /tmp/inject_faults.sh", ""]
    root_files = [spec.dest for spec in files if spec.owner == "root"]
    setup = list(module.build_steps(task.skin)) if hasattr(module, "build_steps") else []
    lines.append("RUN chown -R operator:operator " + dir_list + " \\")
    if root_files:
        lines.append(" && chown root:root " + " ".join(root_files) + " \\")
    lines.append(" && chown root:root /opt/canonical_init/start.sh \\")
    lines.append(" && chmod 755 /opt/canonical_init/start.sh \\")
    for step in setup:
        lines.append(f" && {step} \\")
    lines.append(" && bash /tmp/inject_faults.sh \\")
    lines.append(" && rm -f /tmp/inject_faults.sh")
    lines += ["", "USER " + ("root" if task.requires_root else "operator"), "WORKDIR /srv/app",
              'CMD ["sh", "-c", "/opt/canonical_init/start.sh start && sleep infinity"]']
    return "\n".join(lines) + "\n"


def fault_manifest(task: ComposedTask) -> str:
    depends = task.depends
    entries = []
    for index, fault in enumerate(task.faults):
        fid = f"f{index + 1}"
        entries.append(
            {
                "id": fid,
                "slug": fault.slug,
                "depends_on": list(depends[fid]),
                "inject": fault.inject,
                "solve": fault.solve,
                "probe": fault.probe,
                "evidence": [item.as_yaml() for item in fault.evidence],
            }
        )
    v = skin_vars(task.skin)
    env = {
        "CONFIG_PATH": v["cfg"], "ENV_PATH": v["env"], "DATA_DIR": v["data"], "DB_PATH": v["db"],
        "LOG_DIR": v["logs"], "SERVICE": v["service"], "RESOURCE": v["resource"],
        "PORT": str(v["port"]), "TOKEN": v["token"], "ALT_PORT": str(v["alt_port"]),
        "APP_CONF": v["cfg"], "NGINX_CONF": v.get("nginx_conf", ""),
        "CADDYFILE": v.get("caddyfile", ""), "STATIC_DIR": v["static"],
        "BACKEND_PORT": str(v["backend_port"]), "ALT_BACKEND": str(v["alt_backend"]),
    }
    payload = {"task_id": task.task_id, "env": env, "faults": entries}
    return json.dumps(payload, indent=2, sort_keys=True) + chr(10)


def verify_decoys(task: ComposedTask) -> None:
    patterns = [re.compile(item.pattern) for f in task.faults for item in f.evidence if item.kind == "output_regex" and item.pattern]
    for decoy in task.skin.decoys:
        for pattern in patterns:
            if pattern.search(decoy):
                raise EmitError(f"{task.task_id}: decoy matches evidence {pattern.pattern!r}: {decoy!r}")


def emit_task(task: ComposedTask, out_root: Path) -> Path:
    module = registry.load_stack(task.stack)
    task = build_task(task)
    check_l1(task, module)
    verify_decoys(task)
    text = instruction(task)
    _check_instruction(text, task, module)
    if not 4 <= len([line for line in text.splitlines() if line.strip()]) <= 16:
        raise EmitError(f"{task.task_id}: instruction line count out of range")

    root = out_root / task.task_id
    if root.exists():
        for path in sorted(root.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
        root.rmdir()
    _write(root / "instruction.md", text)
    _write(root / "task.toml", task_toml(task, module))
    _write(root / "evidence_graph.yaml", evidence_graph(task, module))
    _write(root / "environment" / "Dockerfile", dockerfile(task, module))
    _write(root / "environment" / "canonical_init" / "start.sh", module.start_sh(task.skin))
    for spec in module.files(task.skin):
        _write(root / "environment" / "app" / spec.src, spec.content)
    _write(root / "environment" / "inject_faults.sh", injection(task, module))
    _write(root / "solution" / "solve.sh", solution(task))
    _write(root / "solution" / "faults.json", fault_manifest(task))
    _write(root / "verifier" / "verify.py", verifier(task, module))
    _write(root / "cheater_tests" / "naive_cheats.sh", cheats(task, module))
    return root
