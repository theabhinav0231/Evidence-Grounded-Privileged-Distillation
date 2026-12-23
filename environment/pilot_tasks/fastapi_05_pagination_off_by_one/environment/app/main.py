"""Catalogue API with 1-based pagination over SQLite."""

import logging
import sqlite3
import tomllib
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

CONFIG_PATH = Path("/etc/app/config.toml")
LOG_PATH = Path("/var/log/app/worker.log")
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("catalogue")

with CONFIG_PATH.open("rb") as handle:
    CFG = tomllib.load(handle)

SERVICE_NAME = CFG["service"]["name"]
DB_PATH = Path(CFG["db"]["path"])
DEFAULT_LIMIT = int(CFG["api"].get("default_limit", 5))
MAX_LIMIT = 50

app = FastAPI(title=SERVICE_NAME)


def connect():
    return sqlite3.connect(DB_PATH, timeout=5.0)


class ItemIn(BaseModel):
    name: str
    qty: int


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/items")
def list_items(page: int = 1, limit: int = DEFAULT_LIMIT):
    if page < 1 or limit < 1 or limit > MAX_LIMIT:
        raise HTTPException(
            status_code=422,
            detail="page must be >= 1 and limit must be between 1 and 50",
        )

    offset = (page - 1) * limit
    connection = connect()
    try:
        rows = connection.execute(
            "SELECT id, name, qty FROM items ORDER BY id LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    finally:
        connection.close()

    log.info(
        "pagination: page=%d limit=%d offset=%d returned=%d",
        page,
        limit,
        offset,
        len(rows),
    )
    return {
        "page": page,
        "limit": limit,
        "items": [{"id": row[0], "name": row[1], "qty": row[2]} for row in rows],
    }


@app.post("/items")
def create_item(item: ItemIn):
    connection = connect()
    try:
        cursor = connection.execute(
            "INSERT INTO items (name, qty) VALUES (?, ?)", (item.name, item.qty)
        )
        item_id = cursor.lastrowid
        connection.commit()
    finally:
        connection.close()
    return {"id": item_id, "name": item.name, "qty": item.qty}
