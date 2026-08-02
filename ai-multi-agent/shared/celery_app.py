"""Celery app: Redis broker + backend, one queue per unit.

Task routing sends each unit's task to its own queue (queue:ai_agent, ...).
Workers subscribe to those queues; an idle worker pulls the next task. This IS the
"give work to a free agent" mechanism (pull-based) - the orchestrator never picks
an agent instance itself.

The queue name is DERIVED from the task name (node.<id> -> queue:<id>) by the
router below, so adding a tool needs no routing edit here - the registry's SPEC
is the only source (see node/registry.py, docs/adding-a-tool.md).
"""
from __future__ import annotations

import os

from celery import Celery

from shared import config

celery_app = Celery(
    "ai_multi_agent",
    broker=config.REDIS_URL,
    backend=config.REDIS_URL,
    include=["node.registry"],
)


def _route_task(name, args=None, kwargs=None, options=None, task=None, **kw):
    """Route node.<id> -> queue:<id>, derived from the task name.

    No static unit->queue map, so a new tool routes correctly with zero edits.
    Non-node task names fall through to Celery's default queue.
    """
    if name and name.startswith("node."):
        return {"queue": "queue:" + name.split(".", 1)[1]}
    return None


# Dynamic routing + auto-create queues on first use. Which queues a worker
# actually consumes is decided by its -Q flag (worker.sh, from registry.QUEUES).
celery_app.conf.task_routes = (_route_task,)
celery_app.conf.task_create_missing_queues = True

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,
    result_expires=3600,
)

# ---- bounded waits (see shared/config.py for the reasoning) ---------------
# Without these, a dead or half-open Redis turns send_task()/AsyncResult.get()
# into an unbounded block inside the orchestrator's run thread. With them, the
# same outage surfaces as an exception the dispatcher can classify and fail on.
#
# Socket deadlines are safe everywhere: they cap ONE read/connect attempt, not
# the number of attempts.
celery_app.conf.update(
    # kombu's redis transport (broker side).
    broker_transport_options={
        "socket_connect_timeout": config.BROKER_CONNECT_TIMEOUT_SEC,
        "socket_timeout": config.BROKER_SOCKET_TIMEOUT_SEC,
        "retry_on_timeout": True,
        "health_check_interval": 30,
    },
    # result backend (also Redis). celery's own default socket_timeout is 120s,
    # longer than most steps' whole timeoutSec.
    redis_socket_connect_timeout=config.BROKER_CONNECT_TIMEOUT_SEC,
    redis_socket_timeout=config.RESULT_SOCKET_TIMEOUT_SEC,
    redis_retry_on_timeout=True,
)

# The retry BUDGET differs by role, so it is not set globally.
#   consumer (worker.sh sets CELERY_ROLE=worker): a worker's job is to outlive
#     broker outages. Giving up would exit the process, and compose declares no
#     restart policy, so it would stay dead. Keep celery's retry-forever.
#   publisher (the orchestrator API): dispatch happens on a run's own thread and
#     an unbounded reconnect freezes that run - and, through the admission gate,
#     everything queued behind it. Bound it, let the error surface, and let
#     dispatch.py classify it as broker_unavailable.
if os.getenv("CELERY_ROLE") != "worker":
    _retry_policy = {
        "max_retries": config.BROKER_MAX_RETRIES,
        "interval_start": 0,
        "interval_step": 0.5,
        "interval_max": 2,
    }
    celery_app.conf.update(
        # total seconds spent (re)connecting before a publish raises
        broker_connection_timeout=config.BROKER_CONNECT_TIMEOUT_SEC,
        broker_connection_retry_on_startup=True,
        broker_connection_max_retries=config.BROKER_MAX_RETRIES,
        # bounds the reconnect loop inside Connection.default_channel(), which
        # is what send_task() goes through when the pooled connection is dead
        broker_transport_options={**celery_app.conf.broker_transport_options,
                                  **_retry_policy},
        # bounds re-publishing one task message
        task_publish_retry=True,
        task_publish_retry_policy=_retry_policy,
        # The RESULT backend has a retry loop of its own (default 20 attempts)
        # and send_task() enters it: RedisBackend.on_task_call subscribes to the
        # new task's pubsub channel. Leaving it at the default means a Redis
        # outage blocks the publishing thread for ~20 x (connect timeout), which
        # dwarfs any step's timeoutSec. Only the publisher is bounded here; a
        # worker storing a result must keep trying.
        result_backend_transport_options={
            **celery_app.conf.result_backend_transport_options,
            "retry_policy": {**_retry_policy,
                             "max_retries": config.RESULT_MAX_RETRIES},
        },
    )

# ---- eager fallback (no Redis / no separate workers) ----------------------
# Set CELERY_EAGER=1 to run agents in-process, dispatched inline by the
# orchestrator. Lets the whole backend run with just the two FastAPI servers
# (no broker). Real distributed mode = leave it unset and run Redis + workers.
if os.getenv("CELERY_EAGER") == "1":
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True

    def _local_send_task(name, args=None, **kwargs):
        # task_always_eager does not cover send_task(), so route by name to the
        # registered task and run it synchronously via .apply().
        from node.registry import TASK_BY_AGENT  # lazy: avoids import cycle

        agent = name.split(".")[-1]
        # unknown unitId (e.g. an old seeded workflow) -> generic ai_agent task
        task = TASK_BY_AGENT.get(agent) or TASK_BY_AGENT["ai_agent"]
        return task.apply(args=args or [])

    celery_app.send_task = _local_send_task  # type: ignore[method-assign]
