# Orders API

Small FastAPI service in front of the order database.

- `GET /health` liveness probe; never touches the database.
- `GET /orders` lists every order.
- `POST /orders {"customer": str, "total_cents": int}` appends one order.

## Storage history

The 2026 storage migration copied the live dataset to
`/var/lib/app/orders_v2.db`, which is now the only file that carries the
`orders` table. `/var/lib/app/data_old.db` is the frozen pre-migration snapshot;
it is kept for rollback only and still contains the legacy `legacy_notes`
table. Both files are owned by the `operator` account that runs the service.

Configuration is read once at startup. Restart the stack with
`/opt/canonical_init/start.sh restart`; application logs go to
`/var/log/app/worker.log`.
