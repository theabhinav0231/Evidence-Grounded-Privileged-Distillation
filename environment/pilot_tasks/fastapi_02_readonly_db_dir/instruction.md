# Incident Ticket: Inventory Writes Fail With A Database Error

The inventory API is running on `http://127.0.0.1:8000`.

**Reported symptoms:**
- `GET /health` and `GET /items` work and return the seeded rows.
- Every `POST /items` fails with HTTP 500 and a database error, even though the data file is present.

**Requirements:**
1. Fix the root cause so `POST /items` succeeds, existing rows stay readable, and new items survive a full restart.
2. Do not drop or recreate the stored data to work around the problem.
3. Apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
