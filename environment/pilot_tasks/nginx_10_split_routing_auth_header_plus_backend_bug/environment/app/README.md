# Inventory API and operations console

The gateway on port 8080 serves the public API under `/api/` and the operations
console under `/admin/`.

- `GET /health` liveness JSON.
- `GET /api/items` returns every stored item.
- `POST /api/items {"name": str, "qty": int}` appends one item.
- `GET /admin/stats` returns live statistics for the stored items and requires
  the header `X-Api-Token` to match the admin token.

The admin token is exported to the service by the environment file
`/etc/app/app.env` (key `API_ADMIN_TOKEN`) when the stack starts, so any client
with access to that file can authenticate. Requests without the token, or with a
different value, are answered with 401 and logged in `/var/log/app/api.log`.

Items are persisted to `/var/lib/app/items.json`, and the stack is launched by
`/opt/canonical_init/start.sh`. The reverse proxy configuration lives under
`/etc/nginx`.
