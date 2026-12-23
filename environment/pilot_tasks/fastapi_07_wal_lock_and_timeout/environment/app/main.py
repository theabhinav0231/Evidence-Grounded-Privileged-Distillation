"""Inventory API: explicit write transactions plus a maintenance endpoint."""

import logging
import sqlite3
import time
import tomllib
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

CONFIG_PATH = Path("/etc/app/config.toml")
LOG_PATH = Path("/var/log/app/worker.log")
LOCK_PATH = Path("/var/lib/app/maintenance.lock")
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
BUSY_TIMEOUT_MS = int(CFG["db"].get("busy_timeout_ms", 5000))
JOURNAL_MODE = str(CFG["db"].get("journal_mode", "wal"))

app = FastAPI(title=SERVICE_NAME)


def connect():
    connection = sqlite3.connect(
        DB_PATH, timeout=BUSY_TIMEOUT_MS / 1000.0, isolation_level=None
    )
    connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    connection.execute(f"PRAGMA journal_mode={JOURNAL_MODE}")
    return connection


def init_db():
    connection = connect()
    connection.execute(
        "CREATE TABLE IF NOT EXISTS items ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "name TEXT NOT NULL, "
        "qty INTEGER NOT NULL)"
    )
    connection.close()


init_db()


class ItemIn(BaseModel):
    name: str
    qty: int


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "busy_timeout_ms": BUSY_TIMEOUT_MS,
        "journal_mode": JOURNAL_MODE,
    }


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
        connection.execute("BEGIN IMMEDIATE")
        time.sleep(0.15)  # realistic write latency so overlapping writers contend
        cursor = connection.execute(
            "INSERT INTO items (name, qty) VALUES (?, ?)", (item.name, item.qty)
        )
        item_id = cursor.lastrowid
        connection.execute("COMMIT")
    except sqlite3.OperationalError as exc:
        if connection is not None:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        message = f"DatabaseLockError: {exc}"
        log.error(message)
        raise HTTPException(status_code=500, detail=message)
    finally:
        if connection is not None:
            connection.close()
    return {"id": item_id, "name": item.name, "qty": item.qty}


@app.post("/maintenance/compact")
def compact():
    if LOCK_PATH.exists():
        message = f"ServiceMaintenanceError: {LOCK_PATH} present"
        log.error(message)
        raise HTTPException(status_code=503, detail=message)
    connection = connect()
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()
    return {"status": "compacted"}
