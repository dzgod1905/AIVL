"""Resource accounting: who may start, and who is busy right now.

Two small independent trackers, both thread-safe and both free of any knowledge
of runs, steps or transports:

  AdmissionGate  - decides WHEN a run's schedule loop may begin (the two-tier
                   WORKFLOW_CONCURRENCY / SESSION_CONCURRENCY limits).
  AgentTracker   - counts in-flight tasks per agent, for GET /agents.

Keeping them here means a change to the concurrency policy touches one file that
never dispatches anything, and the engine keeps no locking of its own beyond the
per-run condition.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Iterator

from shared import config


class AdmissionGate:
    """Two-tier admission, both tiers keyed by workflowId.

    Tier 1 (distinct workflows): a workflow going from 0 -> active must claim one
    of WORKFLOW_CONCURRENCY slots, blocking if all are taken.
    Tier 2 (sessions per workflow): every run then takes one of that workflow's
    SESSION_CONCURRENCY session slots, blocking if that many runs of the SAME
    workflow are already going.

    A workflow holds its distinct-workflow slot for as long as it has >= 1
    active run.
    """

    def __init__(self) -> None:
        self._gate = threading.Condition(threading.Lock())
        self._wf_active: dict[str, int] = {}               # workflowId -> active runs
        self._wf_sem: dict[str, threading.Semaphore] = {}  # workflowId -> session gate
        self._distinct_wf = 0                              # # workflows active now

    def acquire(self, workflow_id: str) -> None:
        with self._gate:
            if self._wf_active.get(workflow_id, 0) == 0:
                # opening this workflow: wait for a free distinct-workflow slot
                while self._distinct_wf >= config.WORKFLOW_CONCURRENCY:
                    self._gate.wait()
                if self._wf_active.get(workflow_id, 0) == 0:  # re-check after waiting
                    self._distinct_wf += 1
            self._wf_active[workflow_id] = self._wf_active.get(workflow_id, 0) + 1
            sem = self._wf_sem.setdefault(
                workflow_id, threading.Semaphore(config.SESSION_CONCURRENCY))
        sem.acquire()  # blocks if SESSION_CONCURRENCY sessions of wf already run

    def release(self, workflow_id: str) -> None:
        """Release the session slot, and the distinct-workflow slot when this was
        the workflow's last active run. Called on every loop exit path."""
        with self._gate:
            sem = self._wf_sem.get(workflow_id)
        if sem is not None:
            sem.release()
        with self._gate:
            self._wf_active[workflow_id] = max(0, self._wf_active.get(workflow_id, 0) - 1)
            if self._wf_active[workflow_id] == 0:
                self._wf_active.pop(workflow_id, None)
                self._wf_sem.pop(workflow_id, None)
                self._distinct_wf = max(0, self._distinct_wf - 1)
                self._gate.notify_all()  # wake a workflow waiting for a slot


class AgentTracker:
    """In-flight task count per agent (busy if > 0), for observability only.

    Never gates anything: real admission is AdmissionGate, real queueing is the
    Celery worker pool.
    """

    def __init__(self, agents: set[str] | list[str]) -> None:
        self._inflight: dict[str, int] = {a: 0 for a in agents}
        self._lock = threading.Lock()

    def _mark(self, agent: str, delta: int) -> None:
        if agent not in self._inflight:
            return
        with self._lock:
            self._inflight[agent] = max(0, self._inflight[agent] + delta)

    @contextmanager
    def busy(self, agent: str) -> Iterator[None]:
        """Count `agent` as busy for the duration of one dispatch."""
        self._mark(agent, +1)
        try:
            yield
        finally:
            self._mark(agent, -1)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {"agent": a, "inflight": n, "state": "busy" if n > 0 else "idle"}
                for a, n in self._inflight.items()
            ]
