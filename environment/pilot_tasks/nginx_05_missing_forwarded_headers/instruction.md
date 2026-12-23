# Incident Ticket: Every API Call Through The Gateway Is Forbidden

The inventory gateway is a reverse proxy on `http://127.0.0.1:8080`. Health checks pass, but every inventory call made through the public entry point is refused as unauthorized, while the same calls succeed when they reach the application port directly.

**Reported symptoms:**
- `GET /health` through the gateway returns 200.
- `GET /api/items` through the gateway returns `403` with a body complaining about missing client-context headers.
- Calling the application port directly answers 200, so the application itself is healthy.

**Requirements:**
1. `GET /api/items` and `POST /api/items` through `http://127.0.0.1:8080` must return 200 and 201 for ordinary clients.
2. The application must keep rejecting direct callers that arrive without the client context the gateway is responsible for supplying; do not weaken that check to make the symptom disappear.
3. Items created through the gateway must survive a full stack restart.
4. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
