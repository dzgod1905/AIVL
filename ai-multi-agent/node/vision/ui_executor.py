from __future__ import annotations
from typing import Any
from shared.celery_app import celery_app

NAME = "ui_executor"
SPEC = {
    "id": NAME, "name": "UI Executor", "category": "vision",
    "description": "Internal agent: Executes a planned action on device.",
    "outputSchema": {"type": "object", "additionalProperties": True},
    "defaults": {"timeoutSec": 60, "maxAttempts": 1},
    "params": [],
}

@celery_app.task(name="node.ui_executor")
def run(payload: dict[str, Any]) -> dict[str, Any]:
    from vision.executor import execute
    from vision.types import PlanAction
    from vision.device import DeviceClient
    
    input_obj = payload.get("input", {})
    act_dict = input_obj.get("action", {})
    els = input_obj.get("elements", [])
    
    device = DeviceClient()
    action = PlanAction(**act_dict)
    res = execute(device, action, els)
    return {"input": input_obj, "agent": NAME, "done": True, "output": {"executed": res}}