"""Inventory API: reads and writes rows of the inventory database.

The service itself runs as the unprivileged operator account even when the
operator shell has root; the canonical launcher drops privileges explicitly.
"""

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
log = logging.getLogger("inventory")

with CONFIG_PATH.open("rb") as handle:
    CFG = tomllib.load(handle)

SERVICE_NAME = CFG["service"]["name"]
DB_PATH = Path(CFG["db"]["path"])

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
def list_items():
    connection = connect()
    try:
        rows = connection.execute(
            "SELECT id, name, qty FROM items ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    return {"items": [{"id": row[0], "name": row[1], "qty": row[2]} for row in rows]}


@app.post("/items")
def create_item(item: ItemIn):
    connection = None
    try:
        connection = connect()
        cursor = connection.execute(
            "INSERT INTO items (name, qty) VALUES (?, ?)", (item.name, item.qty)
        )
        item_id = cursor.lastrowid
        connection.commit()
    except sqlite3.Error as exc:
        message = f"DatabaseWriteError: {exc}"
        log.error(message)
        raise HTTPException(status_code=500, detail=message)
    finally:
        if connection is not None:
            connection.close()
    return {"id": item_id, "name": item.name, "qty": item.qty}
