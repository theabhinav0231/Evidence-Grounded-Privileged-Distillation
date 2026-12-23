# Catalogue API

Small FastAPI service that pages through the catalogue stored in SQLite.

- `GET /health` liveness probe.
- `GET /items?page=N&limit=M` returns one page; pages are 1-based, ordered by id
  ascending, carry at most `limit` rows, and never repeat or skip a record.
- `POST /items {"name": str, "qty": int}` appends one item.

Each listing writes a line to `/var/log/app/worker.log` of the form
`pagination: page=<N> limit=<M> offset=<O> returned=<R>`, which is the fastest
way to see the window the handler actually used.

Configuration lives in the deployment configuration directory and is read once
at startup. Restart the stack with `/opt/canonical_init/start.sh restart`.
