# Inventory API (upstream)

Small stdlib HTTP service that backs the public gateway on port 8080. Clients
talk to the gateway, never to this process directly.

- `GET /health` liveness JSON.
- `GET /api/items` returns every stored item.
- `POST /api/items {"name": str, "qty": int}` appends one item.
- `POST /api/upload {"items": [{"name": str, "qty": int}, ...]}` appends a batch
  of rows, which is how the weekly import is delivered. The batch is a few tens
  of kilobytes of JSON on a normal week.

Items are persisted to `/var/lib/app/items.json`, request lines go to
`/var/log/app/api.log`, and the service is launched by
`/opt/canonical_init/start.sh`, which passes the loopback address and port it
must bind to. The reverse proxy configuration lives under `/etc/nginx`.
