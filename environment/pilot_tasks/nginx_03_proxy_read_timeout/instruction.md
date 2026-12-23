# Incident Ticket: Daily Report Always Times Out At The Gateway

The reporting gateway runs on `http://127.0.0.1:8080` and proxies to a local inventory API. Browsing the inventory works, but the daily report never makes it back to clients.

**Reported symptoms:**
- `GET /health` and `GET /api/items` through the gateway return 200.
- `GET /api/report` through the gateway returns `504 Gateway Timeout` after roughly a second.
- The upstream keeps working on the report and finishes it a moment later; the report legitimately takes about two seconds to build over the stored rows.

**Requirements:**
1. `GET /api/report` through `http://127.0.0.1:8080` must return 200 with the real aggregate for the stored items.
2. The report workload itself must stay in place: do not shorten or remove the work the upstream performs, and do not fabricate the response.
3. Items created through the gateway must survive a full stack restart.
4. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
