# Incident Ticket: Public Gateway Returns 502 For Every Request

The public inventory gateway is a reverse proxy listening on `http://127.0.0.1:8080`. The inventory API behind it is still running, but every user request now fails with `502 Bad Gateway`.

**Reported symptoms:**
- `GET /health` and `GET /api/items` through the gateway return 502.
- Clients cannot create items at all through the gateway.

**Requirements:**
1. Fix the root cause so `GET /health`, `GET /api/items` and `POST /api/items` through `http://127.0.0.1:8080` return real API responses with no gateway errors.
2. Items created through the gateway must still be listed after a full stack restart.
3. Restart the stack with `/opt/canonical_init/start.sh restart` after applying changes on disk.
