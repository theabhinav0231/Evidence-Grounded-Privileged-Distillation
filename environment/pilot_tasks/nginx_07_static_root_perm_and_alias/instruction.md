# Incident Ticket: Home Page And Stylesheets Missing From The Site

The public site is served by a reverse proxy on `http://127.0.0.1:8080`, with a small inventory API proxied under `/api/` and static files served from disk. Several things are visibly wrong at once.

**Reported symptoms:**
- `GET /` returns `403 Forbidden` instead of the home page.
- Requests for the site stylesheet under `/static/` return `404 Not Found`, although the stylesheet is part of the deployed bundle.
- `GET /health` and `GET /api/items` still answer correctly.

**Requirements:**
1. `GET /` through `http://127.0.0.1:8080` must return 200 with the real home page markup.
2. The stylesheet must be served with 200 from `/static/` using the exact bytes of the deployed bundle, and unknown asset paths must still return 404. Static responses must keep working even while the API process is stopped.
3. Items created through `/api/items` must survive a full stack restart.
4. Apply your changes on disk, then restart the stack with `/opt/canonical_init/start.sh restart`.
