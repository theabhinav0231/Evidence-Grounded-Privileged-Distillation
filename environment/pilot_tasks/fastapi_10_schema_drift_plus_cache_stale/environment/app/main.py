"""Orders API with a fulfilment-status workflow and a small read cache."""

import logging
import sqlite3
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
log = logging.getLogger("orders")

with CONFIG_PATH.open("rb") as handle:
    CFG = tomllib.load(handle)

SERVICE_NAME = CFG["service"]["name"]
DB_PATH = Path(CFG["db"]["path"])
CACHE_TTL = float(CFG["api"].get("cache_ttl_sec", 5))
CACHE = {}

ALLOWED_TRANSITIONS = {
    "new": {"paid"},
    "paid": {"shipped"},
    "shipped": set(),
}

app = FastAPI(title=SERVICE_NAME)


def connect():
    connection = sqlite3.connect(DB_PATH, timeout=5.0)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


class StatusIn(BaseModel):
    status: str


def fetch_order(order_id):
    connection = None
    try:
        connection = connect()
        row = connection.execute(
            "SELECT id, customer, total_cents, status FROM orders WHERE id = ?",
            (order_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        message = f"OrderQueryError: {exc}"
        log.error(message)
        raise HTTPException(status_code=500, detail=message)
    finally:
        if connection is not None:
            connection.close()
    if row is None:
        raise HTTPException(status_code=404, detail=f"order {order_id} not found")
    return {"id": row[0], "customer": row[1], "total_cents": row[2], "status": row[3]}


def read_order(order_id):
    entry = CACHE.get(order_id)
    if entry is not None and (time.time() - entry[0]) < CACHE_TTL:
        log.info("cached_read order=%d status=%s", order_id, entry[1]["status"])
        return entry[1]
    order = fetch_order(order_id)
    CACHE[order_id] = (time.time(), order)
    return order


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE_NAME, "cache_ttl_sec": CACHE_TTL}


@app.get("/orders")
def list_orders():
    connection = None
    try:
        connection = connect()
        rows = connection.execute(
            "SELECT id, customer, total_cents, status FROM orders ORDER BY id"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        message = f"OrderQueryError: {exc}"
        log.error(message)
        raise HTTPException(status_code=500, detail=message)
    finally:
        if connection is not None:
            connection.close()
    return {
        "orders": [
            {"id": row[0], "customer": row[1], "total_cents": row[2], "status": row[3]}
            for row in rows
        ]
    }


@app.get("/orders/{order_id}")
def get_order(order_id: int):
    return read_order(order_id)


@app.patch("/orders/{order_id}")
def update_status(order_id: int, update: StatusIn):
    current = fetch_order(order_id)
    allowed = ALLOWED_TRANSITIONS.get(current["status"], set())
    if update.status not in allowed:
        message = f"InvalidStateTransition: {current['status']} -> {update.status}"
        log.error(message)
        raise HTTPException(status_code=409, detail=message)

    connection = connect()
    try:
        connection.execute(
            "UPDATE orders SET status = ? WHERE id = ?", (update.status, order_id)
        )
        connection.commit()
    finally:
        connection.close()
    CACHE.pop(order_id, None)
    stale = CACHE.get(order_id)
    if stale is not None and stale[1]["status"] != update.status:
        log.warning(
            "cache_stale order=%d cached=%s pending=%s",
            order_id,
            stale[1]["status"],
            update.status,
        )
    return {"id": order_id, "status": update.status}
