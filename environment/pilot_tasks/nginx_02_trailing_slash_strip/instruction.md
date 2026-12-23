# Incident Ticket: Gateway Answers 404 For Every API Call

The public inventory gateway is a reverse proxy on `http://127.0.0.1:8080`. The inventory API behind it is running and healthy, but every API call that goes through the gateway now comes back `404 Not Found`.

**Reported symptoms:**
- `GET /health` through the gateway returns 200.
- `GET /api/items` through the gateway returns 404 with a small JSON error body naming a different path.
- Creating items through the gateway fails the same way, while the API process itself is alive.

**Requirements:**
1. `GET /api/items` and `POST /api/items` through `http://127.0.0.1:8080` must return real API responses (200 and 201) instead of 404.
2. The item list must still contain the two seeded items, and items created through the gateway must survive a full stack restart.
3. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
