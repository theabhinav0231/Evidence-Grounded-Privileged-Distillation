# Inventory API

Compact FastAPI service in front of the inventory database.

- `GET /health` liveness probe; reports the effective connection pool size.
- `GET /items` lists stored items.
- `POST /items {"name": str, "qty": int}` appends one item.

## Configuration model

The live configuration is `/etc/app/config.toml`. Fleet-wide defaults for every
inventory node live in `/etc/app/defaults.toml` and are managed by the platform
team; a small sync job (`/usr/local/bin/config_sync.sh`, started by the canonical
launcher) copies the baseline over the live file whenever the two differ, so a
node-local edit that disagrees with the baseline does not survive. The job logs
each overwrite to `/var/log/app/sync.log`.

The service runs as the unprivileged `operator` account. Restart the stack with
`/opt/canonical_init/start.sh restart`.
