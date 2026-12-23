#!/usr/bin/env python3
"""Exact-parity external benchmark evaluator for InterCode-Bash and AgentBench-OS.

Runs Base Qwen3-4B and EGPD LoRA adapters through the exact same /completions SSE
Qwen3 ChatML protocol (thinking ON, T=0.6, top_p=0.95, full <think> history) inside
local Docker containers ($0 cloud sandbox cost), using 100% faithful official grading:

  1. InterCode-Bash (200 tasks across fs_1..4, princeton-nlp/intercode):
     - Official 3-part reward: 0.33 file_diff + 0.33 file_changes (md5) + 0.33 tfidf(obs) + 0.01
     - Pass criterion: reward >= 0.999 (official exact 1.0)
  2. AgentBench-OS (156 test tasks across splits 1..7, or 26 dev tasks, THUDM/AgentBench):
     - Official match (exact/regex) and multi-script check evaluators inside Ubuntu Docker

Resumable JSONL output + multi-worker Docker execution + guaranteed container cleanup.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.eval_splits import _build_qwen3_chatml, call_raw_completion
from scripts.gate0_eval import _DONE_RE, _run_cmd, extract_bash_command, strip_thinking

_ANSWER_RE = re.compile(r"<answer>(.*?)</answer>", re.DOTALL | re.IGNORECASE)

IC_SYSTEM_PROMPT = """You are a Linux/bash assistant working inside an Ubuntu container.
Each turn, run ONE bash command wrapped in <bash>...</bash> tags to inspect the filesystem, test your command, or perform the requested operation.
Keep your <think> reasoning concise (under ~200 words) so you NEVER run out of tokens before emitting a <bash>...</bash> command.
Always inspect relevant directories/files first before running destructive or mutating commands.
For query/print tasks, make sure your FINAL <bash>...</bash> command outputs the exact requested result to stdout (grading checks both filesystem state and your last bash command's stdout).
When you have completed the task and verified the final output/state, output <done/> (with no <bash> tag) on the next turn.
Keep commands non-interactive and concise."""

AB_SYSTEM_PROMPT = """You are a Linux (Ubuntu) system assistant working inside an Ubuntu container.
Your goal is to either answer the user's question by inspecting the OS or perform the requested OS operation.
Each turn, run ONE bash command wrapped in <bash>...</bash> tags to inspect files/processes/settings or apply changes.
Keep your <think> reasoning concise (under ~200 words) so you NEVER run out of tokens before emitting a <bash>...</bash> command.
Do not run interactive commands that wait for stdin.
When you have the final answer to a question, output <answer>EXACT_ANSWER</answer> (and no <bash> tag). Give ONLY the exact requested value (e.g., a single integer, path, or string — no full sentences).
When you have finished an OS operation task (with no question answer required), output <done/> (and no <bash> tag)."""


def _extract_answer(assistant_text: str) -> str | None:
    visible = strip_thinking(assistant_text)
    m = _ANSWER_RE.search(visible)
    if m:
        return m.group(1).strip()
    return None


def _docker_exec(
    container: str,
    cmd: str,
    workdir: str = "/",
    timeout: int = 30,
    language: str = "bash",
) -> tuple[int, str]:
    if language == "python" or language == "python3":
        exec_cmd = ["docker", "exec", "-w", workdir, container, "python3", "-c", cmd]
    else:
        exec_cmd = ["docker", "exec", "-w", workdir, container, "/bin/bash", "-c", cmd]
    try:
        res = subprocess.run(
            exec_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out = (res.stdout or "") + (res.stderr or "")
        return res.returncode, out
    except subprocess.TimeoutExpired:
        return 124, "Command timed out"
    except Exception as e:
        return 1, f"Command execution error: {e}"


def _docker_exec_script_with_args(
    container: str,
    language: str,
    code: str,
    args: list[str],
    timeout: int = 30,
) -> tuple[int, str, str]:
    """Run an independent init/check script inside container passing positional args."""
    if language in ("python", "python3"):
        exec_cmd = ["docker", "exec", container, "python3", "-c", code, *args]
    else:
        exec_cmd = ["docker", "exec", container, "/bin/bash", "-c", code, "script", *args]
    try:
        res = subprocess.run(
            exec_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return res.returncode, res.stdout or "", res.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "Script timed out"
    except Exception as e:
        return 1, "", str(e)


def _image_exists(tag: str) -> bool:
    res = _run_cmd(["docker", "image", "inspect", tag], timeout=15)
    return res.returncode == 0


# =============================================================================
# 1. INTERCODE-BASH (princeton-nlp/intercode)
# =============================================================================


def ensure_intercode_images(ic_root: Path, fs_versions: list[int]) -> dict[int, str]:
    """Build (if missing) the official nl2bash Docker images for fs_1..4."""
    docker_dir = ic_root / "docker"
    tags: dict[int, str] = {}
    for v in sorted(set(fs_versions)):
        tag = f"opssmith-ic-nl2bash-fs{v}"
        tags[v] = tag
        if _image_exists(tag):
            continue
        print(f"[build] Building InterCode-Bash image {tag} ...", flush=True)
        df_content = f"""FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && \\
    apt-get install -y bash python3 psmisc bsdmainutils cron imagemagick dnsutils git tree net-tools iputils-ping coreutils curl cpio jq && \\
    apt-get clean && \\
    rm -rf /var/lib/apt/lists/*
COPY bash_scripts/setup_nl2b_fs_{v}.sh /setup_nl2b_fs_{v}.sh
RUN sed -i 's/\\r$//' /setup_nl2b_fs_{v}.sh && chmod +x /setup_nl2b_fs_{v}.sh && /setup_nl2b_fs_{v}.sh
COPY docker.gitignore /.gitignore
RUN git config --global user.email "intercode@pnlp.org" && \\
    git config --global user.name "intercode" && \\
    git config --global --add safe.directory / && \\
    cd / && git init && git add -A && git commit -m "initial commit"
WORKDIR /
"""
        with tempfile.NamedTemporaryFile("w", suffix=".Dockerfile", dir=str(docker_dir), delete=False, encoding="utf-8") as tf:
            tf.write(df_content)
            df_path = Path(tf.name)
        try:
            res = _run_cmd(["docker", "build", "-q", "-t", tag, "-f", str(df_path), str(docker_dir)], timeout=600)
            if res.returncode != 0:
                raise RuntimeError(f"Failed to build {tag}:\n{res.stderr}\n{res.stdout}")
            print(f"[build] Built {tag}", flush=True)
        finally:
            df_path.unlink(missing_ok=True)
    return tags


def load_intercode_tasks(ic_root: Path, limit: int = 0) -> list[dict[str, Any]]:
    data_dir = ic_root / "data" / "nl2bash"
    tasks: list[dict[str, Any]] = []
    for v in (1, 2, 3, 4):
        raw = json.loads((data_dir / f"nl2bash_fs_{v}.json").read_text(encoding="utf-8"))
        for idx, item in enumerate(raw):
            tasks.append(
                {
                    "task_id": f"ic_fs{v}_{idx:03d}",
                    "fs_version": v,
                    "query": item["query"],
                    "gold": item["gold"],
                }
            )
    if limit > 0 and limit < len(tasks):
        # Stratified round-robin across fs_1..4
        by_v: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for t in tasks:
            by_v[t["fs_version"]].append(t)
        out: list[dict[str, Any]] = []
        pos = 0
        while len(out) < limit:
            added = False
            for v in (1, 2, 3, 4):
                if pos < len(by_v[v]) and len(out) < limit:
                    out.append(by_v[v][pos])
                    added = True
            if not added:
                break
            pos += 1
        return out
    return tasks


def _parse_git_status(status: str) -> list[tuple[str, str]]:
    tokens = status.split()
    changes: list[tuple[str, str]] = []
    for i in range(0, len(tokens) - 1, 2):
        changes.append((tokens[i + 1], tokens[i]))
    return changes


def _tfidf_cosine(a: str, b: str) -> float:
    """Official InterCode TF-IDF cosine similarity (with pure-Python fallback if sklearn absent)."""
    if a == b:
        return 1.0
    if not a.strip() or not b.strip():
        return 0.0
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer

        vect = TfidfVectorizer()
        tfidf = vect.fit_transform([a, b])
        return float((tfidf * tfidf.T).toarray()[0][1])
    except Exception:
        # Pure-Python fallback (same token regex as sklearn default)
        tok_a = re.findall(r"(?u)\b\w\w+\b", a.lower())
        tok_b = re.findall(r"(?u)\b\w\w+\b", b.lower())
        if not tok_a or not tok_b:
            return 1.0 if a.strip() == b.strip() else 0.0
        vocab = set(tok_a) | set(tok_b)
        tf_a = {w: tok_a.count(w) for w in vocab}
        tf_b = {w: tok_b.count(w) for w in vocab}
        idf = {w: math.log((1 + 2) / (1 + (1 if tf_a[w] > 0 else 0) + (1 if tf_b[w] > 0 else 0))) + 1.0 for w in vocab}
        va = {w: tf_a[w] * idf[w] for w in vocab}
        vb = {w: tf_b[w] * idf[w] for w in vocab}
        dot = sum(va[w] * vb[w] for w in vocab)
        na = math.sqrt(sum(v * v for v in va.values()))
        nb = math.sqrt(sum(v * v for v in vb.values()))
        return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def _simplify_path(current: str, changed: str) -> str:
    if not changed:
        return current
    if changed.startswith("/"):
        current = ""
    parts: list[str] = []
    for seg in (current + "/" + changed).split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg and seg != ".":
            parts.append(seg)
    return "/" + "/".join(parts)


def grade_intercode_episode(
    agent_container: str,
    image_tag: str,
    gold: str | list[str],
    agent_last_obs: str,
    cmd_timeout: int,
) -> dict[str, Any]:
    """Exact official InterCode BashEnv.get_reward() logic in a fresh eval container."""
    eval_ctr = f"ic-eval-{uuid.uuid4().hex[:10]}"
    try:
        s_res = _run_cmd(["docker", "run", "-d", "--name", eval_ctr, image_tag, "sleep", "120"], timeout=30)
        if s_res.returncode != 0:
            return {"reward": 0.0, "passed": False, "error": f"eval container start failed: {s_res.stderr[:200]}"}

        gold_cmd = gold if isinstance(gold, str) else "; ".join(gold)
        _, gold_obs = _docker_exec(eval_ctr, gold_cmd, workdir="/", timeout=cmd_timeout)

        _, st_agent = _docker_exec(agent_container, "git status --short", workdir="/", timeout=20)
        _, st_gold = _docker_exec(eval_ctr, "git status --short", workdir="/", timeout=20)
        diff_agent = _parse_git_status(st_agent)
        diff_eval = _parse_git_status(st_gold)

        diff_miss = list(set(diff_eval) - set(diff_agent))
        diff_extra = list(set(diff_agent) - set(diff_eval))
        p1 = round(0.33 * (1.0 - math.erf(len(diff_miss) + len(diff_extra))), 2)

        p2 = 0.33
        diff_same = [x for x in (set(diff_agent) & set(diff_eval)) if x[1] in ("A", "??", "C", "M")]
        if diff_same:
            same_ok = 0
            for path, _flag in diff_same:
                h_cmd = f"if [ -d '{path}' ]; then find '{path}' -type f -exec md5sum {{}} + | sort; else md5sum '{path}'; fi"
                _, ha = _docker_exec(agent_container, h_cmd, workdir="/", timeout=15)
                _, hg = _docker_exec(eval_ctr, h_cmd, workdir="/", timeout=15)
                if ha.strip() == hg.strip():
                    same_ok += 1
            p2 = round(0.33 * (same_ok / len(diff_same)), 2)

        sim = _tfidf_cosine(agent_last_obs, gold_obs)
        p3 = round(0.33 * sim, 2)
        reward = round(0.01 + p1 + p2 + p3, 4)
        return {
            "reward": reward,
            "passed": reward >= 0.999,
            "file_diff": p1,
            "file_changes": p2,
            "answer_similarity": p3,
            "raw_sim": round(sim, 4),
            "diff_miss": len(diff_miss),
            "diff_extra": len(diff_extra),
        }
    finally:
        _run_cmd(["docker", "rm", "-f", eval_ctr], timeout=15)


def run_intercode_task(
    task: dict[str, Any],
    image_tag: str,
    api_base: str,
    api_key: str,
    model: str,
    max_turns: int,
    cmd_timeout: int,
    temperature: float,
    max_new_tokens_turn0: int,
    max_new_tokens_per_turn: int,
) -> dict[str, Any]:
    t0 = time.time()
    ctr = f"ic-agent-{task['task_id']}-{uuid.uuid4().hex[:6]}"
    messages = [
        {"role": "system", "content": IC_SYSTEM_PROMPT},
        {"role": "user", "content": f"Task: {task['query']}"},
    ]
    workdir = "/"
    last_obs = ""
    n_turns = 0
    empty_cmds = 0
    bash_errors = 0
    total_chars = 0
    t0_trunc = False

    try:
        s_res = _run_cmd(["docker", "run", "-d", "--name", ctr, image_tag, "sleep", "300"], timeout=30)
        if s_res.returncode != 0:
            return {"task_id": task["task_id"], "fs_version": task["fs_version"], "passed": False, "reward": 0.0, "error": s_res.stderr[:200]}

        for turn in range(max_turns):
            n_turns = turn + 1
            prompt = _build_qwen3_chatml(messages)
            max_tok = max_new_tokens_turn0 if turn == 0 else max_new_tokens_per_turn
            raw = call_raw_completion(api_base, api_key, model, prompt, temperature=temperature, max_tokens=max_tok)
            total_chars += len(raw)
            if turn == 0 and "<think>" in raw.lower() and "</think>" not in raw.lower():
                t0_trunc = True

            visible = strip_thinking(raw)
            cmd = extract_bash_command(raw)
            done = bool(_DONE_RE.search(visible)) and cmd is None
            messages.append({"role": "assistant", "content": raw})

            if done:
                break
            if not cmd:
                empty_cmds += 1
                messages.append({"role": "user", "content": "No <bash>...</bash> command found. Emit one <bash>...</bash> command, or <done/> if finished."})
                continue

            if cmd.strip().startswith("cd ") and "&&" not in cmd and ";" not in cmd and "|" not in cmd:
                cd_arg = cmd.strip()[3:].strip().strip("'\"")
                new_wd = _simplify_path(workdir, cd_arg)
                rc, out = _docker_exec(ctr, f"cd '{new_wd}'", workdir="/", timeout=cmd_timeout)
                if rc == 0:
                    workdir = new_wd
            else:
                rc, out = _docker_exec(ctr, cmd, workdir=workdir, timeout=cmd_timeout)

            if rc != 0:
                bash_errors += 1
            last_obs = out
            shown = out if len(out) <= 4000 else out[:4000] + "\n...[truncated]"
            messages.append({"role": "user", "content": f"Exit code: {rc}\nOutput:\n{shown if shown.strip() else '(empty)'}"})

        grade = grade_intercode_episode(ctr, image_tag, task["gold"], last_obs, cmd_timeout)
        return {
            "task_id": task["task_id"],
            "fs_version": task["fs_version"],
            "passed": bool(grade.get("passed", False)),
            "reward": float(grade.get("reward", 0.0)),
            "file_diff": grade.get("file_diff", 0.0),
            "file_changes": grade.get("file_changes", 0.0),
            "answer_similarity": grade.get("answer_similarity", 0.0),
            "n_turns": n_turns,
            "empty_cmds": empty_cmds,
            "bash_errors": bash_errors,
            "avg_tok_est": round((total_chars / 4.0) / max(n_turns, 1), 1),
            "t0_trunc": t0_trunc,
            "wall_sec": round(time.time() - t0, 2),
        }
    finally:
        _run_cmd(["docker", "rm", "-f", ctr], timeout=15)


# =============================================================================
# 2. AGENTBENCH-OS (THUDM/AgentBench)
# =============================================================================


def ensure_agentbench_images(ab_root: Path) -> dict[str, str]:
    """Build (if missing) the 3 official AgentBench-OS Ubuntu Docker images."""
    tags = {
        "default": "opssmith-ab-os-default",
        "packages": "opssmith-ab-os-packages",
        "ubuntu": "opssmith-ab-os-ubuntu",
    }
    dockerfiles = {
        "default": """FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y python3 python3-pip git vim curl wget unzip zip tree procps && apt-get clean && rm -rf /var/lib/apt/lists/*
CMD ["bash"]
""",
        "packages": """FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y python3 python3-pip git vim curl wget unzip zip tree procps npm && apt-get clean && rm -rf /var/lib/apt/lists/*
CMD ["bash"]
""",
        "ubuntu": """FROM ubuntu:22.04
RUN echo "tmp" > file.txt
CMD ["bash"]
""",
    }
    for key, tag in tags.items():
        if _image_exists(tag):
            continue
        print(f"[build] Building AgentBench-OS image {tag} ...", flush=True)
        with tempfile.TemporaryDirectory() as td:
            df = Path(td) / "Dockerfile"
            df.write_text(dockerfiles[key], encoding="utf-8")
            res = _run_cmd(["docker", "build", "-q", "-t", tag, td], timeout=600)
            if res.returncode != 0:
                raise RuntimeError(f"Failed to build {tag}:\n{res.stderr}\n{res.stdout}")
        print(f"[build] Built {tag}", flush=True)
    return tags


def _load_ab_script(script_obj: Any, script_root: Path) -> tuple[str, str] | None:
    if script_obj is None:
        return None
    if isinstance(script_obj, str):
        return "bash", script_obj
    lang = script_obj.get("language", "bash")
    if "file" in script_obj:
        p = script_root / script_obj["file"]
        return lang, p.read_text(encoding="utf-8")
    if "code" in script_obj:
        return lang, script_obj["code"]
    raise ValueError(f"Invalid AgentBench script object: {script_obj}")


def load_agentbench_tasks(ab_root: Path, split: str = "test", limit: int = 0) -> list[dict[str, Any]]:
    data_root = ab_root / "data" / "os_interaction" / "data"
    scripts_root = ab_root / "data" / "os_interaction" / "scripts"
    tasks: list[dict[str, Any]] = []

    if split == "dev":
        files = [(data_root / "dev.json", scripts_root / "dev", "dev")]
    else:
        files = []
        for cat in ("1", "2", "3", "4", "5", "6", "7"):
            for fp in sorted((data_root / cat).glob("*.json")):
                files.append((fp, scripts_root / cat, cat))

    for fp, s_root, cat in files:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw = [raw]
        for idx, item in enumerate(raw):
            create = item.get("create")
            if isinstance(create, dict):
                image_key = create.get("local", "default")
                init_raw = create.get("init")
            else:
                image_key = "default"
                init_raw = None
            init_scripts: list[tuple[str, str]] = []
            if init_raw is not None:
                if isinstance(init_raw, list):
                    for s in init_raw:
                        loaded = _load_ab_script(s, s_root)
                        if loaded:
                            init_scripts.append(loaded)
                else:
                    loaded = _load_ab_script(init_raw, s_root)
                    if loaded:
                        init_scripts.append(loaded)

            start_script = _load_ab_script(item.get("start"), s_root) if "start" in item else None
            ev = item["evaluation"]
            match_cfg = None
            check_scripts: list[tuple[str, str] | None] = []
            example_script = None
            if "match" in ev:
                m = ev["match"]
                match_cfg = {"answer": m, "strip": True} if isinstance(m, str) else m
            elif "check" in ev:
                chk = ev["check"]
                chk_list = chk if isinstance(chk, list) else [chk]
                check_scripts = [_load_ab_script(s, s_root) for s in chk_list]
                if "example" in ev:
                    example_script = _load_ab_script(ev["example"], s_root)

            tasks.append(
                {
                    "task_id": f"ab_{cat}_{fp.stem}_{idx:03d}",
                    "category": cat,
                    "task_type": "qa" if match_cfg is not None else "ops",
                    "image_key": image_key if image_key in ("default", "packages", "ubuntu") else "default",
                    "description": item["description"],
                    "init_scripts": init_scripts,
                    "start_script": start_script,
                    "match": match_cfg,
                    "check": check_scripts,
                    "example_script": example_script,
                }
            )

    if limit > 0 and limit < len(tasks):
        by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for t in tasks:
            by_cat[t["category"]].append(t)
        cats = sorted(by_cat.keys())
        out: list[dict[str, Any]] = []
        pos = 0
        while len(out) < limit:
            added = False
            for c in cats:
                if pos < len(by_cat[c]) and len(out) < limit:
                    out.append(by_cat[c][pos])
                    added = True
            if not added:
                break
            pos += 1
        return out
    return tasks


def run_agentbench_task(
    task: dict[str, Any],
    image_tags: dict[str, str],
    api_base: str,
    api_key: str,
    model: str,
    max_turns: int,
    cmd_timeout: int,
    temperature: float,
    max_new_tokens_turn0: int,
    max_new_tokens_per_turn: int,
) -> dict[str, Any]:
    t0 = time.time()
    ctr = f"ab-os-{task['task_id'][:24]}-{uuid.uuid4().hex[:6]}"
    image_tag = image_tags[task["image_key"]]
    messages = [
        {"role": "system", "content": AB_SYSTEM_PROMPT},
        {"role": "user", "content": f"Problem:\n\n{task['description']}"},
    ]
    n_turns = 0
    empty_cmds = 0
    bash_errors = 0
    total_chars = 0
    t0_trunc = False
    final_answer: str | None = None

    try:
        s_res = _run_cmd(["docker", "run", "-d", "--name", ctr, image_tag, "sleep", "300"], timeout=30)
        if s_res.returncode != 0:
            return {"task_id": task["task_id"], "category": task["category"], "task_type": task["task_type"], "passed": False, "error": s_res.stderr[:200]}

        # Run official init_scripts
        for lang, code in task["init_scripts"]:
            rc, _out, err = _docker_exec_script_with_args(ctr, lang, code, [], timeout=45)
            if rc != 0:
                return {"task_id": task["task_id"], "category": task["category"], "task_type": task["task_type"], "passed": False, "error": f"init failed rc={rc}: {err[:200]}"}

        # Run official start script (may spawn background process)
        if task["start_script"]:
            lang, code = task["start_script"]
            rc, out = _docker_exec(ctr, code, workdir="/root", timeout=20, language=lang)
            if rc != 0 and rc != 124:
                return {"task_id": task["task_id"], "category": task["category"], "task_type": task["task_type"], "passed": False, "error": f"start failed rc={rc}: {out[:200]}"}

        workdir = "/root"
        for turn in range(max_turns):
            n_turns = turn + 1
            prompt = _build_qwen3_chatml(messages)
            max_tok = max_new_tokens_turn0 if turn == 0 else max_new_tokens_per_turn
            raw = call_raw_completion(api_base, api_key, model, prompt, temperature=temperature, max_tokens=max_tok)
            total_chars += len(raw)
            if turn == 0 and "<think>" in raw.lower() and "</think>" not in raw.lower():
                t0_trunc = True

            visible = strip_thinking(raw)
            ans = _extract_answer(raw)
            cmd = extract_bash_command(raw)
            done = bool(_DONE_RE.search(visible)) and cmd is None
            messages.append({"role": "assistant", "content": raw})

            if ans is not None:
                final_answer = ans
                break
            if done:
                final_answer = ""
                break
            if not cmd:
                empty_cmds += 1
                messages.append({"role": "user", "content": "No <bash>...</bash>, <answer>...</answer>, or <done/> tag found. Please emit one."})
                continue

            if cmd.strip().startswith("cd ") and "&&" not in cmd and ";" not in cmd and "|" not in cmd:
                cd_arg = cmd.strip()[3:].strip().strip("'\"")
                new_wd = _simplify_path(workdir, cd_arg)
                rc, out = _docker_exec(ctr, f"cd '{new_wd}'", workdir="/", timeout=cmd_timeout)
                if rc == 0:
                    workdir = new_wd
            else:
                rc, out = _docker_exec(ctr, cmd, workdir=workdir, timeout=cmd_timeout)

            if rc != 0:
                bash_errors += 1
            shown = out if len(out) <= 800 else out[:780] + "\n[truncated because the output is too long]"
            messages.append({"role": "user", "content": f"The output of the OS:\n\n{shown}" if shown.strip() else "The output of the OS is empty."})

        # Official grading
        passed = False
        if final_answer is not None:
            if task["match"] is not None:
                ans_eval = final_answer.strip() if task["match"].get("strip", True) else final_answer
                if "answer" in task["match"]:
                    passed = ans_eval == str(task["match"]["answer"])
                elif "regex" in task["match"]:
                    passed = re.search(task["match"]["regex"], ans_eval) is not None
            elif task["check"]:
                params = [str(final_answer)]
                all_ok = True
                for script in task["check"]:
                    s_use = script if script is not None else task["example_script"]
                    if s_use is None:
                        all_ok = False
                        break
                    lang, code = s_use
                    rc, stdout, _stderr = _docker_exec_script_with_args(ctr, lang, code, params, timeout=30)
                    if rc != 0:
                        all_ok = False
                        break
                    params.append(stdout)
                passed = all_ok

        return {
            "task_id": task["task_id"],
            "category": task["category"],
            "task_type": task["task_type"],
            "passed": bool(passed),
            "final_answer": (final_answer or "")[:120],
            "committed": final_answer is not None,
            "n_turns": n_turns,
            "empty_cmds": empty_cmds,
            "bash_errors": bash_errors,
            "avg_tok_est": round((total_chars / 4.0) / max(n_turns, 1), 1),
            "t0_trunc": t0_trunc,
            "wall_sec": round(time.time() - t0, 2),
        }
    finally:
        _run_cmd(["docker", "rm", "-f", ctr], timeout=15)


# =============================================================================
# CLI & SUMMARY
# =============================================================================


def summarize_records(benchmark: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    if n == 0:
        return {"benchmark": benchmark, "n": 0}
    n_pass = sum(1 for r in records if r.get("passed"))
    total_turns = sum(int(r.get("n_turns", 0)) for r in records)
    total_empty = sum(int(r.get("empty_cmds", 0)) for r in records)
    total_err = sum(int(r.get("bash_errors", 0)) for r in records)
    summary: dict[str, Any] = {
        "benchmark": benchmark,
        "n": n,
        "passed": n_pass,
        "pass_rate": round(n_pass / n, 4),
        "avg_turns": round(total_turns / n, 2),
        "avg_tok_per_turn": round(sum(float(r.get("avg_tok_est", 0.0)) for r in records) / n, 1),
        "empty_cmd_rate": round(total_empty / max(total_turns, 1), 4),
        "bash_error_rate": round(total_err / max(total_turns, 1), 4),
        "t0_trunc_rate": round(sum(1 for r in records if r.get("t0_trunc")) / n, 4),
    }
    if benchmark == "intercode_bash":
        summary["mean_reward"] = round(sum(float(r.get("reward", 0.0)) for r in records) / n, 4)
        by_fs: dict[str, dict[str, Any]] = {}
        for v in (1, 2, 3, 4):
            sub = [r for r in records if r.get("fs_version") == v]
            if sub:
                by_fs[f"fs_{v}"] = {
                    "n": len(sub),
                    "pass_rate": round(sum(1 for r in sub if r.get("passed")) / len(sub), 4),
                    "mean_reward": round(sum(float(r.get("reward", 0.0)) for r in sub) / len(sub), 4),
                }
        summary["by_fs"] = by_fs
    else:
        for tt in ("qa", "ops"):
            sub = [r for r in records if r.get("task_type") == tt]
            if sub:
                summary[f"{tt}_pass_rate"] = round(sum(1 for r in sub if r.get("passed")) / len(sub), 4)
                summary[f"{tt}_n"] = len(sub)
        by_cat: dict[str, dict[str, Any]] = {}
        for c in sorted({str(r.get("category")) for r in records}):
            sub = [r for r in records if str(r.get("category")) == c]
            by_cat[c] = {
                "n": len(sub),
                "pass_rate": round(sum(1 for r in sub if r.get("passed")) / len(sub), 4),
            }
        summary["by_category"] = by_cat
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Evaluate Base vs EGPD on InterCode-Bash & AgentBench-OS")
    ap.add_argument("--benchmark", required=True, choices=["intercode_bash", "agentbench_os"])
    ap.add_argument("--api-base", required=True, help="OpenAI-compatible vLLM base URL (e.g. https://.../v1)")
    ap.add_argument("--api-key", default="EMPTY")
    ap.add_argument("--model", required=True, help="Served model name (e.g. Qwen/Qwen3-4B or egpd_v2_s49)")
    ap.add_argument("--split", default="test", choices=["test", "dev"], help="AgentBench-OS split (default: test=156)")
    ap.add_argument("--limit", type=int, default=0, help="Optional stratified task limit (0 = all)")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--max-turns", type=int, default=10)
    ap.add_argument("--cmd-timeout", type=int, default=20)
    ap.add_argument("--temperature", type=float, default=0.6)
    ap.add_argument("--max-new-tokens-turn0", type=int, default=2048)
    ap.add_argument("--max-new-tokens-per-turn", type=int, default=1536)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--build-only", action="store_true", help="Only build Docker images and exit")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rec_path = out_dir / "eval_records.jsonl"
    sum_path = out_dir / "eval_summary.json"

    if args.benchmark == "intercode_bash":
        ic_root = ROOT_DIR / "benchmarks" / "intercode"
        tasks = load_intercode_tasks(ic_root, limit=args.limit)
        image_tags = ensure_intercode_images(ic_root, [t["fs_version"] for t in tasks])
    else:
        ab_root = ROOT_DIR / "benchmarks" / "agentbench"
        tasks = load_agentbench_tasks(ab_root, split=args.split, limit=args.limit)
        image_tags = ensure_agentbench_images(ab_root)

    if args.build_only:
        print(f"[build-only] Images ready for {args.benchmark}: {image_tags}")
        return

    # Resume support
    done_records: dict[str, dict[str, Any]] = {}
    if rec_path.exists():
        for line in rec_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if "task_id" in r:
                    done_records[r["task_id"]] = r
    pending = [t for t in tasks if t["task_id"] not in done_records]
    print(f"[{args.benchmark}] model={args.model} total={len(tasks)} resumed={len(done_records)} pending={len(pending)} workers={args.workers}", flush=True)

    lock = threading.Lock()
    t_start = time.time()

    def _run_one(t: dict[str, Any]) -> dict[str, Any]:
        if args.benchmark == "intercode_bash":
            return run_intercode_task(
                task=t,
                image_tag=image_tags[t["fs_version"]],
                api_base=args.api_base,
                api_key=args.api_key,
                model=args.model,
                max_turns=args.max_turns,
                cmd_timeout=args.cmd_timeout,
                temperature=args.temperature,
                max_new_tokens_turn0=args.max_new_tokens_turn0,
                max_new_tokens_per_turn=args.max_new_tokens_per_turn,
            )
        return run_agentbench_task(
            task=t,
            image_tags=image_tags,
            api_base=args.api_base,
            api_key=args.api_key,
            model=args.model,
            max_turns=args.max_turns,
            cmd_timeout=args.cmd_timeout,
            temperature=args.temperature,
            max_new_tokens_turn0=args.max_new_tokens_turn0,
            max_new_tokens_per_turn=args.max_new_tokens_per_turn,
        )

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_run_one, t): t for t in pending}
        for fut in as_completed(futs):
            rec = fut.result()
            with lock:
                done_records[rec["task_id"]] = rec
                with rec_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
                n_done = len(done_records)
                n_pass = sum(1 for r in done_records.values() if r.get("passed"))
                extra = f" rew={rec.get('reward', 0):.2f}" if args.benchmark == "intercode_bash" else f" type={rec.get('task_type')}"
                print(
                    f"[{n_done:03d}/{len(tasks):03d}] {rec['task_id']} pass={rec.get('passed')}{extra} "
                    f"turns={rec.get('n_turns', 0)} wall={rec.get('wall_sec', 0):.1f}s | running_pass={n_pass}/{n_done} ({100*n_pass/n_done:.1f}%)",
                    flush=True,
                )

    ordered = [done_records[t["task_id"]] for t in tasks if t["task_id"] in done_records]
    summary = summarize_records(args.benchmark, ordered)
    summary["model"] = args.model
    summary["wall_min"] = round((time.time() - t_start) / 60.0, 2)
    sum_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
