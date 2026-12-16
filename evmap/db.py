"""A small psycopg connection pool shared by the request handlers."""

from __future__ import annotations

import atexit
from contextlib import contextmanager
from typing import Any, Iterator

from flask import Flask, current_app
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def init_app(app: Flask) -> None:
    pool = ConnectionPool(
        app.config["DATABASE_URL"],
        min_size=1,
        max_size=int(app.config.get("DB_POOL_MAX", 8)),
        kwargs={"row_factory": dict_row, "autocommit": True},
        open=False,  # opened on first use, so importing the app never needs a database
    )
    app.extensions["evmap_pool"] = pool
    atexit.register(pool.close)


@contextmanager
def connection() -> Iterator[Any]:
    pool: ConnectionPool = current_app.extensions["evmap_pool"]
    if pool.closed:
        pool.open(wait=True, timeout=10)
    with pool.connection() as conn:
        yield conn


def query(sql: str, params: Any = None) -> list[dict]:
    with connection() as conn:
        return conn.execute(sql, params).fetchall()


def query_one(sql: str, params: Any = None) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None
