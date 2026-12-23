# Inventory API (upstream)

Small stdlib HTTP service behind the public gateway on port 8080.

- `GET /health` liveness JSON.
- `GET /api/items` returns every stored item.
- `POST /api/items {"name": str, "qty": int}` appends one item.
- `GET /api/stream` a live feed: five `data: tick-N` events, 0.4 s apart,
  pushed with chunked transfer encoding. The dashboard renders each event as it
  arrives, so it needs the bytes forwarded as they are produced.

The feed only speaks HTTP/1.1: it relies on chunked encoding to push events, and
it answers 505 to a downgraded request. Proxies in front of it must not buffer
the response, or the dashboard receives the whole feed in one lump at the end.

Items are persisted to `/var/lib/app/items.json`, request lines go to
`/var/log/app/api.log`, and the service is launched by
`/opt/canonical_init/start.sh`. The reverse proxy configuration lives under
`/etc/nginx`.
