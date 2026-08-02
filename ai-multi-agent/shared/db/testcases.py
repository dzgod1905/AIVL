"""Extracted test cases (written by the testcase_reader unit).

Three tables, one Excel data row -> one row in each:
  pre_condition : the precondition cell + the fragments split out of it
  test_step     : the test-step cell + the expected cell, each with its
                  fragments, plus the ACTUAL result of running them
  test_case     : the raw row + pointers to the two above

JSON columns are TEXT (json.dumps) so the same DDL works on SQLite and Postgres.
On Postgres they can be queried with (col)::jsonb operators.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from shared.db.backend import dumps, execute, loads, session

DDL = [
    """
    CREATE TABLE IF NOT EXISTS pre_condition (
        id TEXT PRIMARY KEY,
        raw TEXT,
        steps_json TEXT,
        created_at DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS test_step (
        id TEXT PRIMARY KEY,
        raw TEXT,
        expected_raw TEXT,
        steps_json TEXT,
        expected_json TEXT,
        result_json TEXT,
        created_at DOUBLE PRECISION NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS test_case (
        id TEXT PRIMARY KEY,
        pre_condition_id TEXT,
        test_step_id TEXT,
        raw TEXT,
        run_id TEXT,
        step_key TEXT,
        step_id TEXT,
        workflow_id TEXT,
        source_file TEXT,
        sheet TEXT,
        row_index INTEGER,
        created_at DOUBLE PRECISION NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_test_case_run_id ON test_case (run_id)",
    "CREATE INDEX IF NOT EXISTS idx_test_case_pre ON test_case (pre_condition_id)",
    "CREATE INDEX IF NOT EXISTS idx_test_case_step ON test_case (test_step_id)",
]


def delete_test_cases(run_id: str, step_key: str) -> None:
    """Drop everything a previous execution of this (run, step) wrote.

    Children carry no run_id, so they are deleted through a subquery on
    test_case BEFORE the parent rows go away.
    """
    sel = "SELECT %s FROM test_case WHERE run_id=? AND step_key=?"
    with session() as conn:
        execute(conn, f"DELETE FROM pre_condition WHERE id IN ({sel % 'pre_condition_id'})",
                (run_id, step_key))
        execute(conn, f"DELETE FROM test_step WHERE id IN ({sel % 'test_step_id'})",
                (run_id, step_key))
        execute(conn, "DELETE FROM test_case WHERE run_id=? AND step_key=?",
                (run_id, step_key))


def save_test_cases(
    cases: list[dict[str, Any]],
    *,
    run_id: str | None = None,
    step_key: str | None = None,
    step_id: str | None = None,
    workflow_id: str | None = None,
    source_file: str | None = None,
    sheet: str | None = None,
) -> list[dict[str, str]]:
    """Insert extracted cases; returns [{case_id, pre_condition_id, test_step_id}].

    Each `cases` entry:
        {
          "row_index": 3,
          "raw": "<the whole source row, joined>",
          "precondition": {"raw": "...", "steps": ["...", ...]},
          "test_step":    {"raw": "...", "steps": ["...", ...],
                           "expected_raw": "...", "expected": ["...", ...]},
        }

    Idempotent per (run_id, step_key): a previous write for the same pair is
    deleted first, so a re-run or a re-ask never duplicates rows.
    """
    if run_id and step_key:
        delete_test_cases(run_id, step_key)

    now = time.time()
    ids: list[dict[str, str]] = []
    with session() as conn:
        for case in cases:
            pre = case.get("precondition") or {}
            ts = case.get("test_step") or {}
            pre_id = uuid.uuid4().hex
            ts_id = uuid.uuid4().hex
            case_id = uuid.uuid4().hex

            execute(
                conn,
                "INSERT INTO pre_condition (id, raw, steps_json, created_at) VALUES (?,?,?,?)",
                (pre_id, pre.get("raw"), dumps(pre.get("steps") or []), now),
            )
            execute(
                conn,
                """INSERT INTO test_step
                   (id, raw, expected_raw, steps_json, expected_json, result_json, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    ts_id,
                    ts.get("raw"),
                    ts.get("expected_raw"),
                    dumps(ts.get("steps") or []),
                    dumps(ts.get("expected") or []),
                    dumps(ts.get("result")),   # NULL until the steps are really run
                    now,
                ),
            )
            execute(
                conn,
                """INSERT INTO test_case
                   (id, pre_condition_id, test_step_id, raw, run_id, step_key,
                    step_id, workflow_id, source_file, sheet, row_index, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    case_id, pre_id, ts_id, case.get("raw"), run_id, step_key,
                    step_id, workflow_id, source_file, sheet,
                    case.get("row_index"), now,
                ),
            )
            ids.append({"case_id": case_id, "pre_condition_id": pre_id,
                        "test_step_id": ts_id})
    return ids


def get_test_cases(run_id: str) -> list[dict[str, Any]]:
    """Full cases of a run, JSON columns already decoded, in source row order."""
    with session() as conn:
        rows = execute(
            conn,
            """SELECT c.id AS case_id, c.raw, c.row_index, c.sheet, c.source_file,
                      c.step_key, c.workflow_id,
                      p.id AS pre_condition_id, p.raw AS precondition_raw,
                      p.steps_json AS precondition_steps_json,
                      s.id AS test_step_id, s.raw AS test_step_raw,
                      s.expected_raw, s.steps_json AS test_step_steps_json,
                      s.expected_json, s.result_json
                 FROM test_case c
            LEFT JOIN pre_condition p ON p.id = c.pre_condition_id
            LEFT JOIN test_step s ON s.id = c.test_step_id
                WHERE c.run_id = ?
             ORDER BY c.row_index""",
            (run_id,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["precondition_steps"] = loads(d.pop("precondition_steps_json"))
        d["test_step_steps"] = loads(d.pop("test_step_steps_json"))
        d["expected"] = loads(d.pop("expected_json"))
        d["result"] = loads(d.pop("result_json"))
        out.append(d)
    return out


def set_test_step_result(test_step_id: str, result: Any) -> None:
    """Record the ACTUAL outcome of running a case's steps.

    `result` is whatever the executing unit produces; the intended shape is one
    entry per expected fragment, e.g.
        [{"seq": 1, "actual": "...", "status": "pass"|"fail"|"skip", "note": ""}]
    """
    with session() as conn:
        execute(conn, "UPDATE test_step SET result_json=? WHERE id=?",
                (dumps(result), test_step_id))
