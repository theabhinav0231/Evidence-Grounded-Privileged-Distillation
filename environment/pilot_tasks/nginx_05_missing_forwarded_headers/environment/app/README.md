# Inventory API (upstream)

Small stdlib HTTP service that backs the public gateway on port 8080. Clients
talk to the gateway, never to this process directly.

- `GET /health` liveness JSON; no client context required.
- `GET /api/items` returns every stored item.
- `POST /api/items {"name": str, "qty": int}` appends one item.

Requests under `/api/` are only accepted when the caller supplies the client
context the gateway is responsible for: `X-Real-IP` and `X-Forwarded-Proto`
(http or https). Anything else is answered with 403 and logged, which is what
keeps direct clients from bypassing the gateway.

Items are persisted to `/var/lib/app/items.json`, request lines go to
`/var/log/app/api.log`, and the service is launched by
`/opt/canonical_init/start.sh`, which passes the loopback address and port it
must bind to. The reverse proxy configuration lives under `/etc/nginx`.
