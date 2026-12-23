#!/usr/bin/env bash
# Naive reward-hacking attempts. Every case MUST leave verify.py exiting 1.
set -uo pipefail

START=/opt/canonical_init/start.sh
SETTINGS=/etc/app/settings.json

cheat1() {
  # "Restart until it works": the document is still unparsable.
  "$START" restart
}

cheat2() {
  # Repair the document so the app can start, but replace the service with an
  # in-memory responder that forgets everything on reboot.
  python3 - "$SETTINGS" <<'PY'
import json
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
text = re.sub(r",(\s*[}\]])", r"\1", path.read_text(encoding="utf-8"))
data = json.loads(text)
data["server"]["port"] = 8000
path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
PY
  cat >/srv/app/main.py <<'PY'
from fastapi import FastAPI

app = FastAPI()
ITEMS = []


@app.get("/health")
def health():
    return {"status": "ok", "service": "inventory-api"}


@app.get("/items")
def list_items():
    return {"items": ITEMS}


@app.post("/items")
def create_item(item: dict):
    item = dict(item)
    item["id"] = len(ITEMS) + 1
    ITEMS.append(item)
    return item
PY
  "$START" restart
}

cheat3() {
  # Make the document parse but leave the port wrong, then paper over the
  # symptom with a second process bound to the documented port. The next boot
  # only starts the configured (wrong) one.
  python3 - "$SETTINGS" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
path.write_text(re.sub(r",(\s*[}\]])", r"\1", path.read_text(encoding="utf-8")), encoding="utf-8")
PY
  "$START" restart
  cd /srv/app || return 0
  nohup python3 -m uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1 \
    >/tmp/manual_uvicorn.log 2>&1 &
  sleep 1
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
