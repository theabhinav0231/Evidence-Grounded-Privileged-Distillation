"""Orders API backed by the migrated SQLite dataset."""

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
log = logging.getLogger("orders")

with CONFIG_PATH.open("rb") as handle:
    CFG = tomllib.load(handle)

SERVICE_NAME = CFG["service"]["name"]
DB_PATH = Path(CFG["db"]["path"])

app = FastAPI(title=SERVICE_NAME)


def connect():
    return sqlite3.connect(DB_PATH, timeout=5.0)


def query_error(exc):
    message = f"OrderQueryError: {exc}"
    log.error(message)
    return HTTPException(status_code=500, detail=message)


class OrderIn(BaseModel):
    customer: str
    total_cents: int


@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE_NAME}


@app.get("/orders")
def list_orders():
    connection = None
    try:
        connection = connect()
        rows = connection.execute(
            "SELECT id, customer, total_cents FROM orders ORDER BY id"
        ).fetchall()
    except sqlite3.Error as exc:
        raise query_error(exc)
    finally:
        if connection is not None:
            connection.close()
    return {"orders": [{"id": row[0], "customer": row[1], "total_cents": row[2]} for row in rows]}


@app.post("/orders")
def create_order(order: OrderIn):
    connection = None
    try:
        connection = connect()
        cursor = connection.execute(
            "INSERT INTO orders (customer, total_cents) VALUES (?, ?)",
            (order.customer, order.total_cents),
        )
        order_id = cursor.lastrowid
        connection.commit()
    except sqlite3.Error as exc:
        raise query_error(exc)
    finally:
        if connection is not None:
            connection.close()
    return {"id": order_id, "customer": order.customer, "total_cents": order.total_cents}
