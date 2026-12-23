# Incident Ticket: Orders API Broken After A Schema Rollout

The orders API runs on `http://127.0.0.1:8000`.

**Reported symptoms:**
- `GET /health` answers, but `GET /orders` and `GET /orders/1` fail with HTTP 500 and a database error about a missing column.
- After a status update looks accepted, reading the same order still shows the old status.
- Legitimate status changes are refused as invalid transitions once reads start working again.

**Requirements:**
1. Reads must return the stored orders, including their status.
2. After a status update, an immediate read must show the new status.
3. The documented workflow (new → paid → shipped) must be accepted, and data must survive a full restart.
4. Apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
