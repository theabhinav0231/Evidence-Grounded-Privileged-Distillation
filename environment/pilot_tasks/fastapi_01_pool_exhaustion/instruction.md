# Incident Ticket: Concurrent API Writes Fail

Our internal inventory service (FastAPI) is running on `http://127.0.0.1:8000`.

**Reported symptoms:**
- `GET /health` answers normally and a single `POST /items` succeeds.
- Several clients writing at the same time get HTTP 500 responses, and the items they sent never show up in `GET /items`.

**Requirements:**
1. Fix the root cause so a burst of ten simultaneous `POST /items` requests all succeed with HTTP 200 and every created item is listed by `GET /items`.
2. The data must still be there after a full service restart.
3. Apply your changes on disk, then restart with `/opt/canonical_init/start.sh restart` and retest.
