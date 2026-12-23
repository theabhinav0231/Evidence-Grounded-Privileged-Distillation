# Incident Ticket: Writes Collapse Under Load And Fixes Do Not Stick

The inventory API runs on `http://127.0.0.1:8000`.

**Reported symptoms:**
- Health checks and single writes succeed.
- Concurrent writes fail with HTTP 500.
- Capacity changes revert on their own a few seconds later, so restarting does not keep them.

**Requirements:**
1. Make ten concurrent `POST /items` requests succeed, immediately after your change and again once the service has been running for a while.
2. Capacity must still be in effect after a full restart, and created items must persist.
3. Apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
