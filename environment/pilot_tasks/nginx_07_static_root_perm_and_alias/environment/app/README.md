# Public site and inventory API

The gateway on port 8080 serves the marketing page from `/srv/static`, exposes
the stylesheet under `/static/`, and proxies the inventory API under `/api/`.

- `GET /` home page document.
- `GET /static/theme.css` site stylesheet.
- `GET /health` liveness of the proxied API.
- `GET /api/items` returns every stored item.
- `POST /api/items {"name": str, "qty": int}` appends one item.

The deployed bundle is `/srv/static`; `/srv/assets` is only a staging area used
before a release and is not served to clients.

Items are persisted to `/var/lib/app/items.json`, request lines go to
`/var/log/app/api.log`, and the stack is launched by
`/opt/canonical_init/start.sh`. The reverse proxy configuration lives under
`/etc/nginx`.
