# Batch Inventory API

FastAPI service that ingests inventory batches.

- `GET /health` liveness probe; reports the configured upload ceiling.
- `GET /items` lists stored items.
- `POST /batch {"items": [{"name": str, "qty": int}, ...]}` inserts a batch.

Uploads are guarded before parsing: the request media type must be JSON (the
standard allows parameters such as `charset=utf-8`), and the raw body must not
exceed `api.max_payload_bytes` from the deployment configuration. Rejections are
logged to `/var/log/app/worker.log` with the exact header or size that tripped
the guard.

Configuration is read once at startup. Restart the stack with
`/opt/canonical_init/start.sh restart`.
