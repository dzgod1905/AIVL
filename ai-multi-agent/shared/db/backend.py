"""Backend plumbing: which database, how to get a connection, how to run SQL.

The only module that knows Postgres from SQLite. Everything above it (runs.py,
testcases.py) writes one dialect of SQL with '?' placeholders and never imports
psycopg or sqlite3.

Two backends, same interface:
  - Postgres (psycopg3 + pool) when ORCH_DATABASE_URL is set. Use a local
    Postgres OR a separate Neon project -- just point the URL at it. This DB is
    deliberately SEPARATE from the web's Neon DB (which keeps only 1 row per run).
  - SQLite (file, WAL) as the zero-config fallback for local dev / eager mode.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from shared import config

BACKEND = "postgres" if config.ORCH_DATABASE_URL else "sqlite"

# SQLite writes are serialized through this lock (a new connection per call has
# no shared cache; the lock prevents "database is locked" under WAL). Postgres
# handles its own concurrency, so the lock is unused there.
_lock = threading.Lock()

# Lazily-opened Postgres connection pool (network cost -> reuse connections).
_pool: Any = None
_pool_lock = threading.Lock()


def _pg_pool() -> Any:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                from psycopg.rows import dict_row
                from psycopg_pool import ConnectionPool

                # Serverless Postgres (Neon) drops idle connections; a pooled
                # conn then fails on reuse with "SSL connection has been closed
                # unexpectedly". `check` validates (and transparently replaces)
                # each connection on checkout; `max_idle` recycles conns before
                # the server would kill them.
                _pool = ConnectionPool(
                    config.ORCH_DATABASE_URL,
                    min_size=1,
                    max_size=10,
                    kwargs={"row_factory": dict_row},
                    check=ConnectionPool.check_connection,
                    max_idle=60.0,
                    open=True,
                )
    return _pool


def _sqlite_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(config.SQLITE_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


@contextmanager
def session() -> Iterator[Any]:
    """Yield a connection; commit on success, roll back on error.

    Rows from either backend support both row["col"] and dict(row).
    """
    if BACKEND == "postgres":
        with _pg_pool().connection() as conn:  # pool commits/rolls back + returns conn
            yield conn
    else:
        with _lock:
            conn = _sqlite_conn()
            try:
                with conn:  # commits on clean exit, rolls back on exception
                    yield conn
            finally:
                conn.close()


def execute(conn: Any, sql: str, params: tuple = ()) -> Any:
    """Execute one statement. SQL is written with '?' placeholders; translated
    to '%s' for Postgres. Returns a cursor for fetchone()/fetchall()."""
    if BACKEND == "postgres":
        cur = conn.cursor()
        cur.execute(sql.replace("?", "%s"), params)
        return cur
    return conn.execute(sql, params)


def apply_ddl(statements: list[str]) -> None:
    """Run a module's CREATE TABLE / CREATE INDEX list.

    Each domain module owns its own DDL and hands it here, so this module never
    has to know what tables exist.
    """
    with session() as conn:
        for stmt in statements:
            execute(conn, stmt)


# ---- JSON column helpers ---------------------------------------------------
# JSON columns are TEXT in both backends, so every domain module encodes the
# same way. ensure_ascii=False keeps Vietnamese readable in the stored text.

def dumps(v: Any) -> str | None:
    return json.dumps(v, ensure_ascii=False) if v is not None else None


def loads(v: Any) -> Any:
    return json.loads(v) if v else None
