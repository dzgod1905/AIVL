from __future__ import annotations
from typing import Any
from shared.celery_app import celery_app

NAME = "ui_planner"
SPEC = {
    "id": NAME, "name": "UI Planner", "category": "vision",
    "description": "Internal agent: Plans the next action based on UI state.",
    "outputSchema": {"type": "object", "additionalProperties": True},
    "defaults": {"timeoutSec": 60, "maxAttempts": 1},
    "params": [],
}

@celery_app.task(name="node.ui_planner")
def run(payload: dict[str, Any]) -> dict[str, Any]:
    from vision.planner import plan_next
    input_obj = payload.get("input", {})
    inst = input_obj.get("instruction")
    els = input_obj.get("elements")
    hist = input_obj.get("history")
    mode = input_obj.get("planner_mode")
    som = input_obj.get("som_b64")
    action = plan_next(inst, els, hist, mode, som)
    return {"input": input_obj, "agent": NAME, "done": True, "output": {"action": action.model_dump()}}