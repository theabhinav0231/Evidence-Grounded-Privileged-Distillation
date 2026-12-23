# Inventory API

FastAPI service in front of the inventory database.

- `GET /health` liveness probe; reports the configured lock wait window and journal mode.
- `GET /items` lists stored items.
- `POST /items {"name": str, "qty": int}` writes one item inside an explicit `BEGIN IMMEDIATE` transaction.
- `POST /maintenance/compact` checkpoints the write-ahead log.

The compaction job takes the sentinel `/var/lib/app/maintenance.lock` while it
runs and removes it afterwards, so a crashed run can leave the file behind and
the endpoint then refuses to start a second job. Configuration (including the
lock wait window and journal mode) is read once at startup from the deployment
configuration directory.

Restart the stack with `/opt/canonical_init/start.sh restart`; logs go to
`/var/log/app/worker.log`.
