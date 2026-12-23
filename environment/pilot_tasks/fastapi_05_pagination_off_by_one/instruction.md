# Incident Ticket: Catalogue Pages Skip And Repeat Items

The catalogue API is running on `http://127.0.0.1:8000`.

**Reported symptoms:**
- `GET /health` and single writes still work.
- `GET /items?page=1&limit=5` starts partway through the catalogue, returns more rows than requested, and consecutive pages repeat items.
- Newly created items never show up on the last page.

**Requirements:**
1. Fix the root cause so pages are 1-based, ordered by id ascending, contain at most `limit` rows, and never duplicate or skip an item.
2. A newly created item must appear on the correct page and survive a full restart.
3. Apply changes on disk, then restart with `/opt/canonical_init/start.sh restart`.
