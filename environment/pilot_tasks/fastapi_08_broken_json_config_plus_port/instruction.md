# Incident Ticket: The API Is Not Listening On Its Documented Port

The inventory API must answer on `http://127.0.0.1:8000`, but nothing is listening there.

**Reported symptoms:**
- Clients get connection refused on the documented address.
- The launcher reports that it could not start the service; its boot diagnostics end with a settings parse failure.
- Even a manual restart does not bring the documented address back.

**Requirements:**
1. Fix the settings so the launcher can start the service again.
2. The service must answer on `http://127.0.0.1:8000`, accept writes, and keep created items across a full restart.
3. Apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
