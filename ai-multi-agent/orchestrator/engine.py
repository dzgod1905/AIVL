"""Orchestrator engine: the per-run scheduler.

Owns run lifecycle, step ordering, the re-ask loop and persistence. Everything it
does NOT own lives next door, one concern per module:

    status.py       run/step status constants
    run_state.py    class Run - the in-memory state of one run
    concurrency.py  AdmissionGate (who may start) + AgentTracker (who is busy)
    variables.py    step input assembly + {{stepKey.output}} substitution
    dispatch.py     one attempt over Celery / automation-server

Key ideas:
- Within ONE run, steps execute strictly in listed order (sequential). A step
  starts only after the previous step is `done`; steps in a run never overlap.
  `dependsOn` is NOT a scheduler input here - it only tells the builder which
  prior-step outputs a step references (for {{stepKey.output}} variables).
- Concurrency is BETWEEN runs, not within one: each run has its own loop thread,
  and different runs sit at different steps at the same time. The Celery worker
  pool multiplexes those steps - an idle worker pulls the next task off the
  agent's queue (node.<name> -> queue:<name>). That cross-run multiplexing IS the
  "scheduler".
- If an agent reports done=false, the orchestrator re-asks (re-dispatch with
  attempt+1) after a short delay, bounded by maxAttempts AND timeoutSec. On
  breach: step=failed (fail_reason max_attempts_exceeded / timeout), run=failed.
- If a finished step has humanInvolved=true: run -> paused_for_human and the run
  waits (no next step) until /resume.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import threading
import time
import uuid
from typing import Any

from shared import config, db
from shared.schemas import CreateRunRequest, StepSpec
from orchestrator import dispatch, variables
from orchestrator.concurrency import AdmissionGate, AgentTracker
from orchestrator.events import bus
from orchestrator.run_state import Run
from orchestrator.status import (
    PENDING, RUNNING, DONE, FAILED,
    R_ACTIVE, R_INTERRUPTED, R_RUNNING, R_PAUSED, R_DONE, R_FAILED,
)
from node.registry import UNIT_IDS

log = logging.getLogger("orchestrator.engine")


def _persistable(step_input: dict[str, Any]) -> dict[str, Any]:
    """The step input as it goes into `step_runs`, minus the upload's bytes.

    Every step that opts into the session input receives the SAME base64 blob, so
    storing it per step multiplies one upload by the number of steps - and
    step_runs is read on every poll of GET /runs/{id}. The bytes themselves are
    not lost: they are stored once per run in `run_inputs`, which is what a
    resume replays from. What stays here is what a reader of the row actually
    needs - that a file was attached, which one, and how big.
    """
    b64 = step_input.get("file_b64")
    if not b64 or not isinstance(b64, str):
        return step_input
    meta: dict[str, Any] = {"omitted": "stored once per run in run_inputs"}
    try:
        raw = base64.b64decode(b64)
        meta["bytes"] = len(raw)
        # same digest as run_inputs.file_sha256, so a row can be matched to the
        # upload it was built from
        meta["sha256"] = hashlib.sha256(raw).hexdigest()
    except Exception:
        meta["bytes"] = meta["sha256"] = None
    return {**step_input, "file_b64": meta}

# Re-exported so callers keep importing statuses from the engine they schedule
# against (app.py), without every module having to know about status.py.
__all__ = ["Engine", "engine", "Run",
           "PENDING", "RUNNING", "DONE", "FAILED",
           "R_ACTIVE", "R_INTERRUPTED",
           "R_RUNNING", "R_PAUSED", "R_DONE", "R_FAILED"]


class Engine:
    def __init__(self) -> None:
        self.runs: dict[str, Run] = {}
        self._lock = threading.Lock()
        self.agents = AgentTracker(UNIT_IDS)
        self.gate = AdmissionGate()

    # ---- run lifecycle ----------------------------------------------------

    def create_run(self, req: CreateRunRequest) -> str:
        run_id = uuid.uuid4().hex
        run = Run(run_id, req)
        with self._lock:
            self.runs[run_id] = run
        db.create_run(run_id, run.workflow_id, R_RUNNING)
        # BEFORE the first step: a run can die on step 1, and a request that was
        # never stored cannot be resumed.
        self._save_input(run_id, req)
        self._spawn(run)
        return run_id

    def get_run(self, run_id: str) -> Run | None:
        return self.runs.get(run_id)

    def agents_status(self) -> list[dict[str, Any]]:
        return self.agents.snapshot()

    def resume(self, run_id: str) -> bool:
        """Continue a run. Two different pauses share this entry point:

        - paused_for_human: the thread is alive and waiting on run.cond.
        - interrupted: the process was restarted, so there IS no thread. The run
          is rebuilt from the database and a new one is started.
        """
        run = self.runs.get(run_id)
        if run is None:
            return self._resume_interrupted(run_id)
        with run.cond:
            if run.status != R_PAUSED:
                return False
            run.status = R_RUNNING
            db.set_run_status(run_id, R_RUNNING)
            run.cond.notify_all()
        self._emit(run, {"type": "run_status", "status": R_RUNNING})
        return True

    # ---- restart recovery -------------------------------------------------

    def _spawn(self, run: Run) -> None:
        t = threading.Thread(target=self._schedule_loop, args=(run,), daemon=True)
        t.start()

    @staticmethod
    def _save_input(run_id: str, req: CreateRunRequest) -> None:
        """Store the run's original request, upload included, in `run_inputs`.

        The base64 upload is split into its own column: the request JSON stays
        small enough to read on any code path, while the bytes remain available
        to a resume. Never raises - failing to store a resume aid must not stop
        the run that was asked for.
        """
        try:
            payload = req.model_dump()
            file_b64 = (payload.get("input") or {}).pop("file_b64", None)
            name = size = digest = None
            if file_b64:
                raw = base64.b64decode(file_b64)
                size = len(raw)
                digest = hashlib.sha256(raw).hexdigest()
                name = (req.input or {}).get("file")
            db.save_run_input(run_id, payload, file_name=name, file_size=size,
                              file_sha256=digest, file_b64=file_b64)
        except Exception as exc:  # pragma: no cover - resume aid, not the run
            log.warning("could not store input of run %s: %s", run_id, exc)

    def _rehydrate(self, run_id: str) -> Run | None:
        """Rebuild an interrupted run from the database.

        Steps already `done` keep their stored output and are skipped by the
        walk; the step that was cut off was rewound to `pending` when the
        process started, so execution resumes exactly there.
        """
        saved = db.get_run_input(run_id, with_file=True)
        if saved is None:
            log.warning("run %s has no stored input, cannot resume", run_id)
            return None
        request = dict(saved["request"] or {})
        if saved.get("file_b64"):
            request.setdefault("input", {})["file_b64"] = saved["file_b64"]
        try:
            req = CreateRunRequest(**request)
        except Exception as exc:
            log.warning("stored input of run %s is unusable: %s", run_id, exc)
            return None

        run = Run(run_id, req)
        for row in db.get_steps(run_id):
            key = row["step_key"]
            if key not in run.steps:
                continue
            # reuse the existing row id so a resumed step UPDATEs its history
            # instead of inserting a second row for the same step
            run.step_ids[key] = row["id"]
            if row["done"]:
                run.step_status[key] = DONE
                run.step_output[key] = row["output"]
        with self._lock:
            self.runs[run_id] = run
        return run

    def _resume_interrupted(self, run_id: str) -> bool:
        row = db.get_run(run_id)
        if row is None or row["status"] != R_INTERRUPTED:
            return False
        run = self._rehydrate(run_id)
        if run is None:
            return False
        db.set_run_status(run_id, R_RUNNING)
        self._emit(run, {"type": "run_status", "status": R_RUNNING})
        self._spawn(run)
        return True

    # ---- scheduling -------------------------------------------------------

    def _schedule_loop(self, run: Run) -> None:
        """Per-run thread: hold a slot, walk the steps, always release the slot.

        Gated by the two-tier admission (config.WORKFLOW_CONCURRENCY /
        SESSION_CONCURRENCY): this blocks before the first step until both a
        distinct-workflow slot and a per-workflow session slot are free. The slot
        is released on every exit path (done / failed / crash).
        """
        self.gate.acquire(run.workflow_id)
        try:
            self._walk_steps(run)
        except Exception as exc:  # pragma: no cover - safety net
            log.exception("run loop crashed: %s", exc)
            with run.cond:
                run.status = R_FAILED
                db.set_run_status(run.id, R_FAILED)
            self._emit(run, {"type": "run_status", "status": R_FAILED, "reason": str(exc)})
        finally:
            self.gate.release(run.workflow_id)

    def _walk_steps(self, run: Run) -> None:
        """Execute the run's steps one at a time, in listed order.

        Sequential by design - the next step starts only after the current one is
        `done`. Parallelism lives BETWEEN runs (many loops + the worker pool), not
        inside a single run. Returns early on the first failed step.

        A step already marked DONE is skipped: that only happens on a resumed run
        (see _rehydrate), and re-executing finished work would duplicate its side
        effects and throw away the output later steps refer to.
        """
        for step_key in run.order:
            with run.cond:
                if run.status == R_FAILED:
                    return
                if run.step_status[step_key] == DONE:
                    continue
                run.step_status[step_key] = RUNNING

            # runs to completion (blocks): sets DONE/FAILED, re-asks, and may
            # flip the run to paused_for_human at the end.
            self._execute_step(run, step_key)

            with run.cond:
                if run.step_status[step_key] == FAILED:
                    run.status = R_FAILED
                    db.set_run_status(run.id, R_FAILED)
                    self._emit(run, {"type": "run_status", "status": R_FAILED})
                    return
                # human review pause: hold here until /resume before the next step
                run.cond.wait_for(lambda: run.status != R_PAUSED)

        with run.cond:
            run.status = R_DONE
            db.set_run_status(run.id, R_DONE)
        self._emit(run, {"type": "run_status", "status": R_DONE})

    # ---- step execution ---------------------------------------------------

    def _execute_step(self, run: Run, step_key: str) -> None:
        """Run one step to a terminal state: dispatch, re-ask, persist, emit."""
        spec = run.steps[step_key]
        step_id = run.step_ids[step_key]
        agent = spec.unitId  # for ai_agent, unitId == agent name (parser, ...)
        step_input = variables.build_input(run, spec)

        db.upsert_step(step_id, run.id, step_key, agent, RUNNING,
                       input_obj=_persistable(step_input),
                       max_attempts=spec.maxAttempts, started_at=time.time())
        self._emit(run, {"type": "step_status", "stepKey": step_key, "status": RUNNING})

        attempt, attempts, fail_reason = self._ask_until_done(
            run, spec, step_key, step_id, step_input)
        self._finalize_step(run, spec, step_key, step_id, agent,
                            attempt, attempts, fail_reason)

    def _ask_until_done(
        self, run: Run, spec: StepSpec, step_key: str, step_id: str,
        step_input: dict[str, Any],
    ) -> tuple[dispatch.Attempt, int, str | None]:
        """Dispatch, and re-ask while the unit keeps reporting done=false.

        Bounded by THREE things, whichever trips first:
          - attempt.retryable is False: re-asking cannot change the answer (a
            deterministic tool, or a broker that never queued the task), so the
            step fails now with the reason dispatch already named.
          - maxAttempts.
          - timeoutSec, as a deadline over the WHOLE step: it is handed to
            dispatch so a single attempt can never wait past it either.

        Returns (last attempt, attempt count, fail_reason); fail_reason is None
        when the unit finished.
        """
        agent = spec.unitId
        is_automation = spec.unitType == "automation_tool"
        meta = {"run_id": run.id, "step_id": step_id,
                "step_key": step_key, "workflow_id": run.workflow_id}

        start = time.monotonic()
        deadline = start + spec.timeoutSec
        attempts = 0
        while True:
            attempts += 1
            if is_automation:
                attempt = dispatch.invoke_automation(spec, step_input, deadline)
            else:
                with self.agents.busy(agent):
                    attempt = dispatch.invoke_agent(spec, step_input, attempts,
                                                    meta, deadline)

            if attempt.done:
                return attempt, attempts, None

            if not attempt.retryable:
                log.warning("step %s of run %s failed unretryably (%s)",
                            step_key, run.id, attempt.fail_reason)
                return attempt, attempts, attempt.fail_reason or "unit_error"

            elapsed = time.monotonic() - start
            log.info("agent %s reported done=false (run=%s step=%s attempt=%s) -> re-ask",
                     agent, run.id, step_key, attempts)
            self._emit(run, {"type": "step_reask", "stepKey": step_key,
                             "attempt": attempts, "agent": agent})

            # A transport reason (worker_timeout, ...) is more useful than the
            # generic budget reason, so it wins when the budget also ran out.
            if attempts >= spec.maxAttempts:
                return attempt, attempts, attempt.fail_reason or "max_attempts_exceeded"
            if elapsed >= spec.timeoutSec:
                return attempt, attempts, attempt.fail_reason or "timeout"
            time.sleep(config.REASK_DELAY_SEC)

    def _finalize_step(
        self, run: Run, spec: StepSpec, step_key: str, step_id: str, agent: str,
        attempt: dispatch.Attempt, attempts: int, fail_reason: str | None,
    ) -> None:
        """Commit the step's terminal state: run state, DB row, SSE event.

        Done under run.cond so a reader never sees the in-memory status and the
        persisted row disagree.
        """
        with run.cond:
            if not attempt.done:
                run.step_status[step_key] = FAILED
                db.upsert_step(step_id, run.id, step_key, agent, FAILED,
                               output_obj=attempt.output, attempts=attempts, done=False,
                               fail_reason=fail_reason)
                self._emit(run, {"type": "step_status", "stepKey": step_key,
                                 "status": FAILED, "fail_reason": fail_reason})
                run.cond.notify_all()
                return

            run.step_status[step_key] = DONE
            run.step_output[step_key] = attempt.output
            db.upsert_step(step_id, run.id, step_key, agent, DONE,
                           output_obj=attempt.output, attempts=attempts, done=True)
            self._emit(run, {"type": "step_status", "stepKey": step_key,
                             "status": DONE, "output": attempt.output})

            # human-in-the-loop: pause the WHOLE run (no new dispatch) until resume
            if spec.humanInvolved:
                run.status = R_PAUSED
                db.set_run_status(run.id, R_PAUSED)
                self._emit(run, {"type": "run_status", "status": R_PAUSED,
                                 "pausedStep": step_key})

            run.cond.notify_all()

    # ---- helpers ----------------------------------------------------------

    def _emit(self, run: Run, event: dict[str, Any]) -> None:
        bus.emit(run.id, event)


engine = Engine()
