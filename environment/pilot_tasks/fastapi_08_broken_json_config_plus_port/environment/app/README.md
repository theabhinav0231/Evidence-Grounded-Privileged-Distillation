# Inventory API

FastAPI service whose deployment settings live in a JSON document that the
platform writes at deploy time.

- `GET /health` liveness probe.
- `GET /items` lists stored items.
- `POST /items {"name": str, "qty": int}` appends one item.

The settings document is the single source of truth for the service name, the
listen address and port, and the SQLite database path. The canonical launcher
reads the port from it before starting uvicorn, so a document that does not
parse as strict JSON stops the service from starting at all, and a wrong port
starts the service on the wrong address.

Restart the stack with `/opt/canonical_init/start.sh restart`; boot diagnostics
are appended to `/var/log/app/startup.log`.
