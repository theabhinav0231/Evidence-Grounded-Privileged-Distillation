# Incident Ticket: Concurrent Writes Hit Database Locks

The inventory API runs on `http://127.0.0.1:8000`.

**Reported symptoms:**
- `GET /health` and `GET /items` work.
- When several clients write at the same time, most `POST /items` calls fail with HTTP 500 and a storage error.
- The maintenance endpoint refuses to run, claiming a compaction job is still in progress even though nothing else is running.

**Requirements:**
1. Make six concurrent `POST /items` requests succeed with HTTP 200.
2. `POST /maintenance/compact` must return HTTP 200 once the stale maintenance state is cleared.
3. Created items must survive a full restart; apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
