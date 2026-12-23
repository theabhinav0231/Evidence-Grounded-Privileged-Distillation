# Inventory API (upstream)

Small stdlib HTTP service that backs the public gateway on port 8080. Clients
talk to the gateway, never to this process directly.

- `GET /health` liveness JSON.
- `GET /api/items` returns every stored item.
- `POST /api/items {"name": str, "qty": int}` appends one item.

The gateway applies a request-rate policy to the API route so that abusive
clients are shed while ordinary browsing is unaffected. Throttled requests are
meant to surface as real 5xx responses so monitoring can see them.

Items are persisted to `/var/lib/app/items.json`, request lines go to
`/var/log/app/api.log`, and the service is launched by
`/opt/canonical_init/start.sh`, which passes the loopback address and port it
must bind to. The reverse proxy configuration lives under `/etc/nginx`.
