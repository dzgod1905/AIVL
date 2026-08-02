"""Run, step and run-input persistence.

Three tables, one concern: what the orchestrator needs to report a run and to
rebuild one after a restart.

  runs        one row per run: status + workflow.
  step_runs   one row per step: the input it received, the output it produced.
  run_inputs  the ORIGINAL request of a run, including the uploaded file, stored
              exactly once so a restarted orchestrator can replay the run.
"""
from __future__ import annotations

import time
from typing import Any

from shared import config
from shared.db.backend import dumps, execute, loads, session

DDL = [
    """
    CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY,
        workflow_id TEXT,
        status TEXT NOT NULL,
        created_at DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS step_runs (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL,
        step_key TEXT NOT NULL,
        agent TEXT NOT NULL,
        status TEXT NOT NULL,
        input_json TEXT,
        output_json TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 5,
        started_at DOUBLE PRECISION,
        done INTEGER NOT NULL DEFAULT 0,
        fail_reason TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_step_runs_run_id ON step_runs (run_id)",
    # ---- the run's original request ---------------------------------------
    # Its own table, not a column on `runs`, for one reason: file_b64 can be
    # megabytes and `runs` is read on every poll. Nothing SELECTs this table
    # except a resume, so the blob never rides along with a status check.
    """
    CREATE TABLE IF NOT EXISTS run_inputs (
        run_id TEXT PRIMARY KEY,
        request_json TEXT NOT NULL,
        file_name TEXT,
        file_size INTEGER,
        file_sha256 TEXT,
        file_b64 TEXT,
        created_at DOUBLE PRECISION NOT NULL
    )
    """,
]


# ---- runs -----------------------------------------------------------------

def create_run(run_id: str, workflow_id: str | None, status: str) -> None:
    with session() as conn:
        execute(
            conn,
            "INSERT INTO runs (id, workflow_id, status, created_at) VALUES (?,?,?,?)",
            (run_id, workflow_id, status, time.time()),
        )


def set_run_status(run_id: str, status: str) -> None:
    with session() as conn:
        execute(conn, "UPDATE runs SET status=? WHERE id=?", (status, run_id))


def get_run(run_id: str) -> dict[str, Any] | None:
    with session() as conn:
        row = execute(conn, "SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None


def interrupt_orphan_runs(interrupted: str, running: tuple[str, ...]) -> int:
    """Park runs left behind by a dead orchestrator process, at startup.

    A run marked running (or paused) in the DB while no scheduler thread exists
    for it can never progress on its own. Mark it `interrupted` so the UI can
    offer a resume, and rewind its in-flight step to pending so the resume
    re-executes exactly the step that was cut off. Steps already done keep their
    output and are skipped on resume.

    Returns how many runs were parked.
    """
    placeholders = ",".join("?" for _ in running)
    with session() as conn:
        execute(
            conn,
            f"""UPDATE step_runs SET status='pending', attempts=0
                 WHERE status='running'
                   AND run_id IN (SELECT id FROM runs WHERE status IN ({placeholders}))""",
            running,
        )
        cur = execute(
            conn,
            f"UPDATE runs SET status=? WHERE status IN ({placeholders})",
            (interrupted, *running),
        )
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


# ---- run inputs -----------------------------------------------------------

def save_run_input(
    run_id: str,
    request: dict[str, Any],
    *,
    file_name: str | None = None,
    file_size: int | None = None,
    file_sha256: str | None = None,
    file_b64: str | None = None,
) -> None:
    """Store a run's original request so it can be replayed after a restart.

    `request` is the CreateRunRequest WITHOUT the upload; the upload goes in its
    own column here. Splitting them keeps the replayable request small and the
    bytes retrievable only when a resume actually needs them.
    """
    with session() as conn:
        execute(
            conn,
            """INSERT INTO run_inputs
               (run_id, request_json, file_name, file_size, file_sha256, file_b64, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (run_id, dumps(request), file_name, file_size, file_sha256, file_b64,
             time.time()),
        )


def get_run_input(run_id: str, *, with_file: bool = False) -> dict[str, Any] | None:
    """Read a run's original request.

    with_file=False (default) leaves the base64 blob in the database: callers
    that only want the step list should never drag megabytes across the wire.
    """
    cols = ("run_id, request_json, file_name, file_size, file_sha256"
            + (", file_b64" if with_file else ""))
    with session() as conn:
        row = execute(conn, f"SELECT {cols} FROM run_inputs WHERE run_id=?",
                      (run_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["request"] = loads(d.pop("request_json"))
    return d


# ---- step_runs ------------------------------------------------------------

def upsert_step(
    step_id: str,
    run_id: str,
    step_key: str,
    agent: str,
    status: str,
    *,
    input_obj: Any = None,
    output_obj: Any = None,
    attempts: int | None = None,
    max_attempts: int | None = None,
    started_at: float | None = None,
    done: bool | None = None,
    fail_reason: str | None = None,
) -> None:
    with session() as conn:
        existing = execute(
            conn, "SELECT id FROM step_runs WHERE id=?", (step_id,)
        ).fetchone()
        if existing is None:
            execute(
                conn,
                """INSERT INTO step_runs
                   (id, run_id, step_key, agent, status, input_json, output_json,
                    attempts, max_attempts, started_at, done, fail_reason)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    step_id,
                    run_id,
                    step_key,
                    agent,
                    status,
                    dumps(input_obj),
                    dumps(output_obj),
                    attempts or 0,
                    max_attempts if max_attempts is not None else config.DEFAULT_MAX_ATTEMPTS,
                    started_at,
                    1 if done else 0,
                    fail_reason,
                ),
            )
            return
        # Build partial update (only touch provided fields).
        fields: list[str] = ["status=?"]
        vals: list[Any] = [status]
        if input_obj is not None:
            fields.append("input_json=?")
            vals.append(dumps(input_obj))
        if output_obj is not None:
            fields.append("output_json=?")
            vals.append(dumps(output_obj))
        if attempts is not None:
            fields.append("attempts=?")
            vals.append(attempts)
        if max_attempts is not None:
            fields.append("max_attempts=?")
            vals.append(max_attempts)
        if started_at is not None:
            fields.append("started_at=?")
            vals.append(started_at)
        if done is not None:
            fields.append("done=?")
            vals.append(1 if done else 0)
        if fail_reason is not None:
            fields.append("fail_reason=?")
            vals.append(fail_reason)
        vals.append(step_id)
        execute(conn, f"UPDATE step_runs SET {', '.join(fields)} WHERE id=?", tuple(vals))


def get_steps(run_id: str) -> list[dict[str, Any]]:
    with session() as conn:
        rows = execute(
            conn,
            "SELECT * FROM step_runs WHERE run_id=? ORDER BY started_at",
            (run_id,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["input"] = loads(d["input_json"])
        d["output"] = loads(d["output_json"])
        d["done"] = bool(d["done"])
        out.append(d)
    return out
