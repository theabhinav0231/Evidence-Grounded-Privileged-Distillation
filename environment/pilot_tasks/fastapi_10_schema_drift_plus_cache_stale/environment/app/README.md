# Orders API

FastAPI service over the order database.

- `GET /health` liveness probe; reports the configured cache lifetime.
- `GET /orders` lists orders.
- `GET /orders/{id}` reads one order (a short-lived cache may serve the read).
- `PATCH /orders/{id} {"status": str}` advances the fulfilment status.

## Fulfilment workflow

The only valid chain is `new → paid → shipped`; any other transition is
answered with HTTP 409 and logged as `InvalidStateTransition`. Reads may be
served from an in-process cache whose lifetime is `api.cache_ttl_sec`, but a
successful update must be visible on the very next read.

## Schema

The database schema is managed by the SQL files in `/srv/app/migrations`, which
are applied as a deploy step (`sqlite3 /var/lib/app/orders.db < <file>`); the
application never runs migrations at startup. The live database must already
contain every column it selects.

Restart the stack with `/opt/canonical_init/start.sh restart`; logs go to
`/var/log/app/worker.log`.
