"""Inventory API: compact FastAPI service backed by SQLite."""

import logging
import sqlite3
import threading
import time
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
MAX_CONNS = max(1, int(CFG["db"]["max_connections"]))
ACQUIRE_TIMEOUT = float(CFG["db"].get("acquire_timeout_sec", 0.05))
POOL = threading.BoundedSemaphore(MAX_CONNS)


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
app = FastAPI(title=SERVICE_NAME)


class ItemIn(BaseModel):
    name: str
    qty: int


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE_NAME, "max_connections": MAX_CONNS}


@app.post("/items")
def create_item(item: ItemIn):
    if not POOL.acquire(timeout=ACQUIRE_TIMEOUT):
        message = (
            "PoolExhaustedError: database pool exhausted "
            f"(max_connections={MAX_CONNS})"
        )
        log.error(message)
        raise HTTPException(status_code=500, detail=message)
    try:
        time.sleep(0.12)  # realistic write latency so overlapping writers contend
        connection = connect()
        cursor = connection.execute(
            "INSERT INTO items (name, qty) VALUES (?, ?)", (item.name, item.qty)
        )
        item_id = cursor.lastrowid
        connection.commit()
        connection.close()
    finally:
        POOL.release()
    return {"id": item_id, "name": item.name, "qty": item.qty}


@app.get("/items")
def list_items():
    connection = connect()
    rows = connection.execute("SELECT id, name, qty FROM items ORDER BY id").fetchall()
    connection.close()
    return {"items": [{"id": row[0], "name": row[1], "qty": row[2]} for row in rows]}
