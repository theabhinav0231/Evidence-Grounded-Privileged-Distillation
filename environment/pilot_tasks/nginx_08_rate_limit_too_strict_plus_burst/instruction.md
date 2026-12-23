# Incident Ticket: Healthy Requests Rejected, Failures Reported As Success

The inventory gateway is a reverse proxy on `http://127.0.0.1:8080`. Users report that a normal page refresh fails intermittently, and that monitoring never alerts because every response looks successful.

**Reported symptoms:**
- `GET /health` always returns 200.
- A handful of quick `GET /api/items` calls in a row do not all return the item list; some come back empty even though the status looks fine.
- Requests for routes that do not exist also answer with a success status instead of a not-found error.

**Requirements:**
1. Five `GET /api/items` requests in quick succession through `http://127.0.0.1:8080` must all return 200 with the item list, immediately after a restart.
2. Unknown API routes must return `404`, so failures stay visible to monitoring.
3. Abusive request rates must still be refused: a client that hammers the API must still receive `503`.
4. Items created through the gateway must survive a full stack restart.
5. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
