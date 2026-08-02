"""Run and step status constants.

Own module so every orchestrator module can import them without pulling in
engine.py, which imports almost everything else. Keeps the dependency graph a
DAG instead of a cycle.
"""
from __future__ import annotations

# step statuses
PENDING, RUNNING, DONE, FAILED = "pending", "running", "done", "failed"

# run statuses
R_RUNNING, R_PAUSED, R_DONE, R_FAILED = "running", "paused_for_human", "done", "failed"

# A run whose scheduler thread died with the process (restart, crash, deploy).
# Not failed: nothing about the work went wrong, it simply has nobody driving it
# any more. The DB row is rewound at startup so /resume can pick it back up at
# the step that was cut off.
R_INTERRUPTED = "interrupted"

# Statuses that require a live scheduler thread. A row in one of these with no
# thread behind it is an orphan (see db.interrupt_orphan_runs).
R_ACTIVE = (R_RUNNING, R_PAUSED)
