# Inventory API

Small single-process FastAPI service that stores inventory items in SQLite.

- `GET /health` liveness probe.
- `POST /items {"name": str, "qty": int}` creates one item.
- `GET /items` lists every persisted item.

Runtime settings are read once at startup from the deployment configuration
directory (outside this source tree), so capacity changes do not need a rebuild.

Capacity note: the nightly batch importer opens up to ten simultaneous write
connections, and the deployment is sized for at least eight concurrent database
writers. Item rows live in `/var/lib/app` and must survive a restart.

Operators restart the stack with `/opt/canonical_init/start.sh restart`; the
launcher appends diagnostics to `/var/log/app/startup.log` and the application
logs to `/var/log/app/worker.log`.
