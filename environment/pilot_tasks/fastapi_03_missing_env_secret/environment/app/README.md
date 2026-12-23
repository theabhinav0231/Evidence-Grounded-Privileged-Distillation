# Inventory API

Small FastAPI service in front of the inventory database, gated by a shared
signing key.

- `GET /health` liveness probe; no key required.
- `GET /items` lists stored items; requires `X-Api-Key`.
- `POST /items {"name": str, "qty": int}` appends one item; requires `X-Api-Key`.

The key is deployment material, not source: the platform writes it to the
environment file kept beside the application configuration, and the process
reads it once at import time. A missing or misspelled setting stops the service
from starting, which is why the launcher records the import traceback in
`/var/log/app/startup.log`.

Restart the stack with `/opt/canonical_init/start.sh restart`; request lines are
logged to `/var/log/app/worker.log`.
