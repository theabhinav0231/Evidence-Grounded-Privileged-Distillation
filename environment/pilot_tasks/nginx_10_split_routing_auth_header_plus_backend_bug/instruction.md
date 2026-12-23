# Incident Ticket: Admin Console Broken After The Split-Routing Change

The inventory gateway on `http://127.0.0.1:8080` serves the public API under `/api/` and an operations console under `/admin/`. After a routing refactor the console is unusable, and the token the console sends is never accepted.

**Reported symptoms:**
- `GET /health` and `GET /api/items` through the gateway still return 200.
- `GET /admin/stats` with the admin token returns `404 Not Found`.
- Once that route is reachable again, the same request is refused with `401`; the application log says the token header never arrived, and later says the token itself is invalid even though it matches the value in the service environment file.

**Requirements:**
1. `GET /admin/stats` through `http://127.0.0.1:8080` with the configured admin token must return 200 with live statistics for the stored items.
2. The same request without a token, or with a wrong token, must be refused with 401.
3. Public `/api/items` traffic and created items must keep working and survive a full stack restart.
4. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
