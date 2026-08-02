"""Unit registry: the ONE file to edit when adding a tool.

Add a tool in two steps (see docs/adding-a-tool.md):
  1. Create node/<category>/<tool>.py with a BaseNode subclass (class attributes
     NAME + SPEC, method build_output).
  2. Import the class here and append it to _NODES (one line).

Everything else is DERIVED from each class's SPEC below, so no other file needs
editing:
  - UNITS         -> orchestrator /catalog listing (mục 4 contract)
  - TASK_BY_AGENT -> unitId -> Celery task for the eager (in-process) dispatch path
  - UNIT_IDS      -> validation set for POST /runs
  - QUEUES        -> queue names the worker subscribes to (worker.sh)
Queue routing itself is derived from the task name in shared/celery_app.py
(node.<id> -> queue:<id>), so it needs no entry here either.

Importing this module is also what REGISTERS the Celery tasks (NodeClass.as_task()
below), which is why shared/celery_app.py has include=["node.registry"].
"""
from __future__ import annotations

from node.base import BaseNode
from node.ai_agent.ai_agent import AiAgentNode
from node.parser.testcase_reader import TestCaseReaderNode

# The single edit point: list every node class here (one line per tool).
_NODES: list[type[BaseNode]] = [AiAgentNode, TestCaseReaderNode]

# ---- derived tables (do not edit by hand) ---------------------------------
UNITS: list[dict] = []                      # catalog specs
TASK_BY_AGENT: dict = {}                    # unitId -> Celery task

for _cls in _NODES:
    _spec = _cls.SPEC
    _uid = _spec["id"]
    if _uid != _cls.NAME:
        raise ValueError(
            f"{_cls.__name__}: SPEC['id']={_uid!r} must equal NAME={_cls.NAME!r}"
        )
    if _uid in TASK_BY_AGENT:
        raise ValueError(f"duplicate unit id in registry: {_uid!r}")
    UNITS.append(_spec)
    TASK_BY_AGENT[_uid] = _cls.as_task()    # creates + registers node.<id>

UNIT_IDS: set[str] = {u["id"] for u in UNITS}
QUEUES: list[str] = [f"queue:{u['id']}" for u in UNITS]
