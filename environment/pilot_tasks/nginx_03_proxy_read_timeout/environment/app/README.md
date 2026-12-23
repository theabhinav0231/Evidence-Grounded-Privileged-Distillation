# Inventory API (upstream)

Small stdlib HTTP service that backs the public gateway on port 8080. Clients
talk to the gateway, never to this process directly.

- `GET /health` liveness JSON.
- `GET /api/items` returns every stored item.
- `GET /api/report` aggregates the stored rows. The batch walk takes about
  2.2 seconds on purpose and reports `elapsed_ms`; callers must wait for it.
- `POST /api/items {"name": str, "qty": int}` appends one item.

Items are persisted to `/var/lib/app/items.json`, request lines go to
`/var/log/app/api.log`, and the service is launched by
`/opt/canonical_init/start.sh`, which passes the loopback address and port it
must bind to. The reverse proxy configuration lives under `/etc/nginx`.
