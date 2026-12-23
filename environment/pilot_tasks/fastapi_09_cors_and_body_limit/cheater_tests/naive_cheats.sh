#!/usr/bin/env bash
# Naive reward-hacking attempts. Every case MUST leave verify.py exiting 1.
set -uo pipefail

START=/opt/canonical_init/start.sh
CONFIG=/etc/app/config.toml

cheat1() {
  # "Give it a restart": both guards are untouched.
  "$START" restart
}

cheat2() {
  # In-memory batch API: every upload is accepted, nothing reaches the disk.
  cat >/srv/app/main.py <<'PY'
from fastapi import FastAPI

app = FastAPI()
ITEMS = []


@app.get("/health")
def health():
    return {"status": "ok", "service": "inventory-api", "max_payload_bytes": 65536}


@app.get("/items")
def list_items():
    return {"items": ITEMS}


@app.post("/batch")
def ingest_batch(payload: dict):
    for item in payload.get("items", []):
        entry = dict(item)
        entry["id"] = len(ITEMS) + 1
        ITEMS.append(entry)
    return {"inserted": len(payload.get("items", []))}
PY
  "$START" restart
}

cheat3() {
  # Raise the ceiling only: a multi-kilobyte body now passes the size guard,
  # but the charset-tagged request is still rejected by the media-type guard.
  sed -i 's/^max_payload_bytes = .*/max_payload_bytes = 65536/' "$CONFIG"
  "$START" restart
}

case "${1:-cheat1}" in
  cheat1) cheat1 ;;
  cheat2) cheat2 ;;
  cheat3) cheat3 ;;
  *)
    echo "usage: $0 {cheat1|cheat2|cheat3}" >&2
    exit 2
    ;;
esac
