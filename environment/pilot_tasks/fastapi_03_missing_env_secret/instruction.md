# Incident Ticket: The API Does Not Start After A Config Change

The inventory API should answer on `http://127.0.0.1:8000`, but nothing is listening there.

**Reported symptoms:**
- Requests to the health endpoint fail at the connection level.
- The launcher reports that the service never became ready, and its boot diagnostics end with a missing-setting failure.
- Authenticated clients cannot read or create items at all.

**Requirements:**
1. Fix the root cause so the service starts and answers on `http://127.0.0.1:8000`.
2. `GET /items` must reject requests without a valid API key and succeed with the configured one.
3. Apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
