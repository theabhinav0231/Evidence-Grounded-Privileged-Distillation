# Incident Ticket: Order Requests Fail With A Missing Relation

The orders API is running on `http://127.0.0.1:8000`.

**Reported symptoms:**
- `GET /health` answers and the process stays up.
- Every `GET /orders` and `POST /orders` fails with HTTP 500 mentioning a missing relation.
- The storage area still holds several database files left over from the migration.

**Requirements:**
1. Fix the root cause so order reads return the existing migrated orders and new orders can be created.
2. Existing orders must not be lost, and new orders must survive a full restart.
3. Apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
