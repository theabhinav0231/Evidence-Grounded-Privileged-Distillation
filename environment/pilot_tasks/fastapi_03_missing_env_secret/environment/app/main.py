"""Inventory API with a signed-request gate.

The signing key is deployment material: it is read from the environment file
that the platform writes next to the application configuration.
"""

import hmac
import logging
import sqlite3
import tomllib
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

CONFIG_PATH = Path("/etc/app/config.toml")
ENV_PATH = Path("/etc/app/app.env")
LOG_PATH = Path("/var/log/app/worker.log")
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("inventory")


def load_env(path):
    values = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            continue
        values[key.strip()] = value.strip()
    return values


with CONFIG_PATH.open("rb") as handle:
    CFG = tomllib.load(handle)

ENV = load_env(ENV_PATH)
SIGNING_KEY = ENV["API_SIGNING_KEY"]
SERVICE_NAME = CFG["service"]["name"]
DB_PATH = Path(CFG["db"]["path"])

app = FastAPI(title=SERVICE_NAME)


def connect():
    return sqlite3.connect(DB_PATH, timeout=5.0)


def require_key(candidate):
    if not candidate or not hmac.compare_digest(candidate, SIGNING_KEY):
        raise HTTPException(status_code=401, detail="invalid api key")


class ItemIn(BaseModel):
    name: str
    qty: int


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/items")
def list_items(x_api_key: str = Header(default="")):
    require_key(x_api_key)
    connection = connect()
    try:
        rows = connection.execute(
            "SELECT id, name, qty FROM items ORDER BY id"
        ).fetchall()
    finally:
        connection.close()
    return {"items": [{"id": row[0], "name": row[1], "qty": row[2]} for row in rows]}


@app.post("/items")
def create_item(item: ItemIn, x_api_key: str = Header(default="")):
    require_key(x_api_key)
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
