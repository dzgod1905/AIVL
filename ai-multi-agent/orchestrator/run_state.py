"""Run: the in-memory state of one workflow run.

Pure state - no scheduling, no I/O, no transport. The scheduler (engine.py) owns
the thread that mutates it. `cond` guards every field below and is also how the
loop waits out a human pause.
"""
from __future__ import annotations

import threading
import uuid
from typing import Any

from shared.schemas import CreateRunRequest, StepSpec
from orchestrator.status import PENDING, R_RUNNING


class Run:
    def __init__(self, run_id: str, req: CreateRunRequest):
        self.id = run_id
        self.workflow_id = req.workflowId
        self.initial_input = req.input
        self.steps: dict[str, StepSpec] = {s.stepKey: s for s in req.steps}
        # execution order = the order steps arrive in (web sends them ordered).
        self.order: list[str] = [s.stepKey for s in req.steps]
        self.status = R_RUNNING
        self.step_status: dict[str, str] = {k: PENDING for k in self.steps}
        # step_key -> that step's output, the source for {{stepKey.output}} refs
        self.step_output: dict[str, Any] = {}
        self.step_ids: dict[str, str] = {k: uuid.uuid4().hex for k in self.steps}
        # guards every mutation above; also how the loop waits out a human pause
        self.cond = threading.Condition()
