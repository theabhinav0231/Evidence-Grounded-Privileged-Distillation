# Incident Ticket: Gateway Down, Then The Live Feed Stalls

The operations dashboard reads from a gateway on `http://127.0.0.1:8080` that fronts a local Python service. After a proxy refactor the gateway stopped coming up at all; once it is coaxed into starting, the live feed widget never updates.

**Reported symptoms:**
- Nothing accepts connections on `http://127.0.0.1:8080`; clients get connection refused.
- The service behind it still answers on its own port.
- When the gateway is started by hand, `GET /api/items` works and answers 200.
- `GET /api/stream` on the live-feed route comes back as an error instead of a stream, so the dashboard never updates.

**Requirements:**
1. `GET /health`, `GET /api/items` and `POST /api/items` through `http://127.0.0.1:8080` must work again.
2. `GET /api/stream` must return 200 and deliver the whole feed (every tick), rather than failing.
3. Items created through the gateway must survive a full stack restart.
4. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
