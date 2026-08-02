"""Persistence for orchestrator runs, step IO and extracted test cases.

Split by reason-to-change, one module per concern:

    backend.py    which database, how to get a connection, how to run SQL
    runs.py       runs / step_runs / run_inputs
    testcases.py  pre_condition / test_step / test_case

Everything is re-exported here, so callers keep using `from shared import db`
and `db.create_run(...)` exactly as before.

Stores the detailed per-step input/output that the web does NOT keep, so the web
queries it via the orchestrator REST API (GET /runs/{id}).
"""
from __future__ import annotations

from shared.db import backend, runs, testcases
from shared.db.backend import BACKEND, apply_ddl, dumps, execute, loads, session
from shared.db.runs import (
    create_run,
    get_run,
    get_run_input,
    get_steps,
    interrupt_orphan_runs,
    save_run_input,
    set_run_status,
    upsert_step,
)
from shared.db.testcases import (
    delete_test_cases,
    get_test_cases,
    save_test_cases,
    set_test_step_result,
)

__all__ = [
    "init_db",
    # backend
    "BACKEND", "session", "execute", "dumps", "loads", "apply_ddl",
    # runs
    "create_run", "set_run_status", "get_run", "interrupt_orphan_runs",
    "save_run_input", "get_run_input", "upsert_step", "get_steps",
    # test cases
    "delete_test_cases", "save_test_cases", "get_test_cases", "set_test_step_result",
]


def init_db() -> None:
    """Create every table. Each domain module owns its own DDL; this is the only
    place that knows the full set exists."""
    apply_ddl(runs.DDL + testcases.DDL)
