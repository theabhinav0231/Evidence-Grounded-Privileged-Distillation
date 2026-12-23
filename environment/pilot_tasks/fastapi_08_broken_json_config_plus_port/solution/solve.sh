#!/usr/bin/env bash
# Gold fix: make the settings document strict JSON and point it at port 8000.
set -euo pipefail

SETTINGS=/etc/app/settings.json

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

python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["server"]["port"] == 8000' "$SETTINGS"
chown operator:operator "$SETTINGS"

/opt/canonical_init/start.sh restart
