# Incident Ticket: Bulk Import Rejected At The Gateway

The inventory gateway is a reverse proxy on `http://127.0.0.1:8080`. Day-to-day browsing and small writes work, but the weekly bulk import never reaches the application.

**Reported symptoms:**
- `GET /health` and `GET /api/items` through the gateway return 200.
- `POST /api/items` with a single row returns 201.
- `POST /api/upload` with the normal batch (a few tens of kilobytes of JSON) is rejected by the gateway with `413 Request Entity Too Large`, and the application never logs the request.

**Requirements:**
1. `POST /api/upload` with the full batch through `http://127.0.0.1:8080` must return 200 and the uploaded rows must be listed by `GET /api/items`.
2. Uploaded rows must survive a full stack restart.
3. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
