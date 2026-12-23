# Incident Ticket: Batch Uploads Rejected

The batch ingestion API runs on `http://127.0.0.1:8000`.

**Reported symptoms:**
- `GET /health` works.
- Clients that send the JSON media type together with a charset parameter receive HTTP 415.
- Clients that send a sizeable but otherwise valid batch receive HTTP 413.

**Requirements:**
1. Accept the JSON media type whether or not it carries parameters.
2. Accept valid batches of the size normal imports use; the current ceiling is far below that.
3. Imported items must survive a full restart; apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
