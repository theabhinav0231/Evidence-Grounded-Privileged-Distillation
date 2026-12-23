# Inventory API

Small FastAPI service in front of the inventory database.

- `GET /health` liveness probe; never touches the database.
- `GET /items` lists every stored item.
- `POST /items {"name": str, "qty": int}` appends one item.

The process runs as the unprivileged `operator` account (the launcher drops
privileges with `setpriv`), while operators may hold root in the same container.
Everything under `/var/lib/app` and `/var/log/app` must stay writable by that
account, otherwise the service can read data it cannot modify.

Configuration is read once at startup from the deployment configuration
directory. Restart the stack with `/opt/canonical_init/start.sh restart`;
diagnostics land in `/var/log/app/startup.log` and `/var/log/app/worker.log`.
