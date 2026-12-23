"""Unit tests for the opssmith_eg verifiers v1 package."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from prime_cli.utils.hub_components import detect_components

from opssmith_eg.dockerfile_setup import parse_dockerfile
from opssmith_eg.evidence import score_trace_evidence


SAMPLE_DOCKERFILE = """\
FROM alpine:3.19

RUN apk add --no-cache caddy python3 curl bash procps iproute2 util-linux

COPY app/app.py /srv/app/app.py
COPY canonical_init/start.sh /opt/canonical_init/start.sh
COPY inject_faults.sh /tmp/inject_faults.sh

RUN bash /tmp/inject_faults.sh \\
 && rm -f /tmp/inject_faults.sh

USER operator
WORKDIR /srv/app
CMD ["sh", "-c", "/opt/canonical_init/start.sh start && sleep infinity"]
"""

SAMPLE_EVIDENCE_YAML = """\
version: "1.0"
task_id: test_task_001
stack: caddy_sqlite
faults:
  - id: f1
    locus:
      type: file
      path: /etc/caddy/Caddyfile
    evidence:
      - kind: output_regex
        pattern: "413|Request Entity Too Large"
  - id: f2
    depends_on: [f1]
    locus:
      type: file
      path: /srv/app/app.py
    evidence:
      - kind: file_read
        path: /srv/app/app.py
        must_contain_regex: "TIMEOUT"
"""


def _assistant_node(tc_id: str, name: str, arguments: dict) -> SimpleNamespace:
    return SimpleNamespace(
        message=SimpleNamespace(
            role="assistant",
            tool_calls=[SimpleNamespace(id=tc_id, name=name, arguments=json.dumps(arguments))],
        )
    )


def _tool_node(tc_id: str, content: str) -> SimpleNamespace:
    return SimpleNamespace(
        message=SimpleNamespace(role="tool", tool_call_id=tc_id, content=content)
    )


def test_parse_dockerfile():
    parsed = parse_dockerfile(SAMPLE_DOCKERFILE)
    assert parsed.base_image == "alpine:3.19"
    assert parsed.user == "operator"
    assert parsed.workdir == "/srv/app"
    assert len(parsed.steps) == 5
    assert parsed.steps[0][0] == "RUN"
    assert parsed.steps[1] == ("COPY", "app/app.py /srv/app/app.py")
    assert "rm -f /tmp/inject_faults.sh" in parsed.steps[4][1]


def test_evidence_tracker_evidenced_vs_guessed():
    # Clean diagnostic trace: observe f1 -> edit f1 -> observe f2 -> edit f2
    trace = SimpleNamespace(
        nodes=[
            _assistant_node("tc1", "bash", {"command": "curl -i http://127.0.0.1:8080/upload"}),
            _tool_node("tc1", "HTTP/1.1 413 Request Entity Too Large"),
            _assistant_node("tc2", "bash", {"command": "sed -i 's/1KB/10MB/' /etc/caddy/Caddyfile"}),
            _tool_node("tc2", ""),
            _assistant_node("tc3", "bash", {"command": "cat /srv/app/app.py"}),
            _tool_node("tc3", "TIMEOUT = 0.01"),
        ]
    )
    pm = score_trace_evidence(SAMPLE_EVIDENCE_YAML, trace, final_reward=1.0)
    assert pm.evidence_coverage == 1.0
    assert pm.guess_rate == 0.0
    assert pm.unjustified_success is False

    # Guessed trace: edit /etc/caddy/Caddyfile BEFORE seeing 413
    guess_trace = SimpleNamespace(
        nodes=[
            _assistant_node("g1", "bash", {"command": "sed -i 's/1KB/10MB/' /etc/caddy/Caddyfile"}),
            _tool_node("g1", ""),
        ]
    )
    pm_guess = score_trace_evidence(SAMPLE_EVIDENCE_YAML, guess_trace, final_reward=1.0)
    assert pm_guess.evidence_coverage == 0.0
    assert pm_guess.guess_rate == 0.5
    assert pm_guess.unjustified_success is True
    assert pm_guess.guessed_fault_ids == ("f1",)


def test_prime_hub_component_detection():
    pkg_dir = Path(__file__).resolve().parent.parent
    detected = detect_components(pkg_dir, "opssmith_eg")
    assert detected.found_exports is True
    assert detected.ambiguous == {}
    assert detected.components == [{"kind": "taskset", "name": "OpsSmithEGTaskset"}]
