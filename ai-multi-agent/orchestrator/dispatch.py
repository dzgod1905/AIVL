"""One attempt at one step, over one transport.

The ONLY module in the orchestrator that talks to Celery or to
automation-server. Everything above it works with the Attempt result and never
sees a broker, which is what makes transport policy - retry bounds, deadlines,
error classification - a change to this file alone.

It deliberately knows nothing about Run, step rows or SSE: give it a StepSpec and
an input, get back done/output. That keeps it unit-testable against a fake
broker, with no database and no scheduler thread.

Nothing here raises. Every failure mode comes back as an Attempt carrying a
fail_reason, because the caller runs on a run's own thread and an escaping
exception there kills the whole run with a stack trace instead of a diagnosis.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from celery.backends.asynchronous import E_RETRY_LIMIT_EXCEEDED
from celery.exceptions import OperationalError, TimeoutError as CeleryTimeout
from celery.result import AsyncResult
from redis.exceptions import RedisError

from shared.celery_app import celery_app
from shared.clients import automation_invoke
from shared.schemas import StepSpec

log = logging.getLogger("orchestrator.dispatch")

# fail_reason values produced by this module. They answer "who broke?", which
# the old single "the call failed" answer could not:
#   broker_unavailable     Redis is down / unreachable. The task was never
#                          queued, so no worker will ever pick it up.
#   worker_timeout         queued fine, but no result inside the step's budget:
#                          every worker is busy, dead, or the task is slow.
#   task_error             a worker DID run it and the task raised.
#   automation_unavailable automation-server refused or is unreachable.
#   unit_error             the unit answered, and its answer is an error.
#   timeout                the step's own budget ran out before this attempt
#                          could even start. Nothing is wrong with the transport.
TIMEOUT = "timeout"
BROKER_UNAVAILABLE = "broker_unavailable"
WORKER_TIMEOUT = "worker_timeout"
TASK_ERROR = "task_error"
AUTOMATION_UNAVAILABLE = "automation_unavailable"
UNIT_ERROR = "unit_error"


@dataclass
class Attempt:
    """Result of ONE invocation.

    done        : the unit reported completion.
    output      : the unit's output, or {"error": ...} when the call failed.
    retryable   : whether re-asking could plausibly change the answer. False for
                  a deterministic unit (same input -> same answer) and for a
                  broker outage (nothing was queued); re-asking those only burns
                  the attempt budget before failing anyway.
    fail_reason : set when done is False, naming what went wrong. None means
                  "not finished yet" - an ordinary re-ask, not a failure.
    """
    done: bool
    output: Any
    retryable: bool = True
    fail_reason: str | None = None


def _remaining(deadline: float | None, fallback: float) -> float:
    """Seconds left of the STEP's budget (not this attempt's).

    Without a shared deadline each re-ask would get a fresh full timeoutSec, so
    a step with maxAttempts=5 and timeoutSec=30 could occupy its run for 150s
    while claiming a 30s bound.
    """
    if deadline is None:
        return fallback
    return deadline - time.monotonic()


def invoke_automation(spec: StepSpec, step_input: dict[str, Any],
                      deadline: float | None = None) -> Attempt:
    """Invoke an automation_tool step over HTTP (automation-server polls to done)."""
    left = _remaining(deadline, spec.timeoutSec)
    if left <= 0:
        return Attempt(False, {"error": "step deadline exceeded"},
                       retryable=False, fail_reason=TIMEOUT)
    try:
        res = automation_invoke(spec.unitId, step_input, spec.config,
                                timeout_sec=min(spec.timeoutSec, left))
    except httpx.HTTPError as exc:
        log.warning("automation %s unreachable: %s", spec.unitId, exc)
        return Attempt(False, {"error": f"automation-server: {exc}"},
                       retryable=False, fail_reason=AUTOMATION_UNAVAILABLE)
    return _from_envelope(res)


def invoke_agent(spec: StepSpec, step_input: dict[str, Any], attempt: int,
                 meta: dict[str, Any], deadline: float | None = None) -> Attempt:
    """Invoke an ai_agent step over Celery and wait for its result.

    `meta` is provenance for units that persist rows of their own (e.g.
    testcase_reader writes run_id/step_key so a re-run replaces its previous rows
    instead of duplicating them).

    Publishing and waiting are classified separately on purpose: a publish that
    fails means the task does not exist anywhere, while a wait that times out
    means it may still be running. Only the second is worth re-asking.
    """
    agent = spec.unitId
    left = _remaining(deadline, spec.timeoutSec)
    if left <= 0:
        # the STEP is out of time; the broker and the workers are fine
        return Attempt(False, {"error": "step deadline exceeded"},
                       retryable=False, fail_reason=TIMEOUT)
    wait = max(1.0, min(float(spec.timeoutSec), left))
    payload = {
        "input": step_input,
        "attempt": attempt,
        "config": spec.config,
        "meta": meta,
    }

    try:
        ar: AsyncResult = celery_app.send_task(f"node.{agent}", args=[payload])
    except (OperationalError, RedisError) as exc:
        # kombu raises OperationalError for every broker connection/publish
        # failure; RedisError comes from the result backend, which send_task also
        # touches. The retry budgets in shared/celery_app.py are what make either
        # arrive in bounded time instead of blocking this thread.
        log.warning("agent %s not queued, broker down: %s", agent, exc)
        return Attempt(False, {"error": f"broker unavailable: {exc}"},
                       retryable=False, fail_reason=BROKER_UNAVAILABLE)
    except Exception as exc:  # unknown task name, serialization, ...
        if _is_backend_giveup(exc):
            # celery's result consumer gave up reconnecting to the RESULT
            # backend. Same outage, different component: report it as such
            # rather than blaming the task.
            log.warning("agent %s not queued, result backend down", agent)
            return Attempt(False, {"error": "result backend unavailable"},
                           retryable=False, fail_reason=BROKER_UNAVAILABLE)
        log.warning("agent %s dispatch failed: %s", agent, exc)
        return Attempt(False, {"error": str(exc)},
                       retryable=False, fail_reason=TASK_ERROR)

    try:
        res = ar.get(timeout=wait, propagate=True)
    except CeleryTimeout:
        _discard(ar, agent)
        return Attempt(False, {"error": f"no result within {wait:.0f}s"},
                       retryable=True, fail_reason=WORKER_TIMEOUT)
    except (OperationalError, RedisError) as exc:
        # broker or result backend died between publish and result
        log.warning("agent %s result unreachable: %s", agent, exc)
        return Attempt(False, {"error": f"broker unavailable: {exc}"},
                       retryable=False, fail_reason=BROKER_UNAVAILABLE)
    except Exception as exc:  # the task itself raised inside the worker
        if _is_backend_giveup(exc):
            log.warning("agent %s result unreachable, backend gave up", agent)
            return Attempt(False, {"error": "result backend unavailable"},
                           retryable=False, fail_reason=BROKER_UNAVAILABLE)
        log.warning("agent %s task error: %s", agent, exc)
        return Attempt(False, {"error": str(exc)},
                       retryable=True, fail_reason=TASK_ERROR)

    return _from_envelope(res)


def _from_envelope(res: dict[str, Any] | None) -> Attempt:
    """Turn a unit's reply envelope into an Attempt.

    `retryable` comes from the unit (BaseNode sets it from ALWAYS_DONE): a code
    tool that failed will fail identically on the next attempt, so it is failed
    at once instead of after maxAttempts identical errors.
    """
    res = res or {}
    done = bool(res.get("done"))
    output = res.get("output")
    retryable = bool(res.get("retryable", True))
    if done:
        return Attempt(True, output, retryable=retryable)
    # not done: an error in the output is a real failure, no error is just
    # "not finished yet" (the ordinary re-ask path, fail_reason stays None).
    has_error = isinstance(output, dict) and output.get("error")
    return Attempt(False, output, retryable=retryable,
                   fail_reason=UNIT_ERROR if has_error and not retryable else None)


def _is_backend_giveup(exc: BaseException) -> bool:
    """True for celery's "result store backend gave up reconnecting" RuntimeError.

    It has no exception class of its own, so it is identified by the message
    constant celery raises it with (celery.backends.asynchronous).
    """
    return isinstance(exc, RuntimeError) and E_RETRY_LIMIT_EXCEEDED.strip() in str(exc)


def _discard(ar: AsyncResult, agent: str) -> None:
    """Best-effort: stop a task nobody is waiting for any more.

    Only prevents execution if a worker has not started it yet; a running task is
    left alone (terminate would kill an arbitrary pool child). Failures here are
    ignored - the broker being unreachable is exactly why we got here.
    """
    try:
        ar.revoke()
    except Exception as exc:  # pragma: no cover - broker already suspect
        log.debug("revoke of %s failed: %s", agent, exc)
