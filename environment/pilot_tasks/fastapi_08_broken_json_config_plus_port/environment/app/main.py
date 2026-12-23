"""Inventory API configured from the deployment JSON settings document."""

import json
import logging
import sqlite3
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

SETTINGS_PATH = Path("/etc/app/settings.json")
LOG_PATH = Path("/var/log/app/worker.log")
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("inventory")

with SETTINGS_PATH.open("r", encoding="utf-8") as handle:
    SETTINGS = json.load(handle)

SERVICE_NAME = SETTINGS["service"]["name"]
DB_PATH = Path(SETTINGS["db"]["path"])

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
