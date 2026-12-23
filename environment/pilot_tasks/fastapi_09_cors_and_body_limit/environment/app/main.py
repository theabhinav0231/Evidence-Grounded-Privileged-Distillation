"""Batch ingestion API with media-type and payload-size guards."""

import json
import logging
import sqlite3
import tomllib
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

CONFIG_PATH = Path("/etc/app/config.toml")
LOG_PATH = Path("/var/log/app/worker.log")
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("inventory")

with CONFIG_PATH.open("rb") as handle:
    CFG = tomllib.load(handle)

SERVICE_NAME = CFG["service"]["name"]
DB_PATH = Path(CFG["db"]["path"])
MAX_PAYLOAD = int(CFG["api"]["max_payload_bytes"])

app = FastAPI(title=SERVICE_NAME)


def connect():
    connection = sqlite3.connect(DB_PATH, timeout=5.0)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


def init_db():
    connection = connect()
    connection.execute(
        "CREATE TABLE IF NOT EXISTS items ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "name TEXT NOT NULL, "
        "qty INTEGER NOT NULL)"
    )
    connection.commit()
    connection.close()


init_db()


@app.middleware("http")
async def enforce_upload_guards(request: Request, call_next):
    if request.method == "POST" and request.url.path == "/batch":
        content_type = request.headers.get("content-type", "")
        if content_type.split(";")[0].strip().lower() != "application/json":
            message = f"UnsupportedMediaTypeError: {content_type or '<missing>'}"
            log.warning(message)
            return JSONResponse(
                status_code=415,
                content={"detail": "Unsupported media type", "error": message},
            )

        raw = await request.body()
        if len(raw) > MAX_PAYLOAD:
            message = f"PayloadTooLargeError: payload exceeds max_payload_bytes={MAX_PAYLOAD}"
            log.warning(message)
            return JSONResponse(status_code=413, content={"detail": message})

        try:
            request.state.batch_payload = json.loads(raw)
        except json.JSONDecodeError:
            return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    return await call_next(request)


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE_NAME, "max_payload_bytes": MAX_PAYLOAD}


@app.get("/items")
def list_items():
    connection = connect()
    try:
        rows = connection.execute(
            "SELECT id, name, qty FROM items ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    return {"items": [{"id": row[0], "name": row[1], "qty": row[2]} for row in rows]}


@app.post("/batch")
def ingest_batch(request: Request):
    payload = getattr(request.state, "batch_payload", None)
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=422, detail='body must be {"items": [...]}')

    rows = [(str(item.get("name", "item")), int(item.get("qty", 0))) for item in items]
    connection = connect()
    try:
        connection.executemany("INSERT INTO items (name, qty) VALUES (?, ?)", rows)
        connection.commit()
    finally:
        connection.close()
    return {"inserted": len(rows)}
