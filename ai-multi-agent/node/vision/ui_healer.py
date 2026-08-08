from __future__ import annotations
from typing import Any
from shared.celery_app import celery_app

NAME = "ui_healer"
SPEC = {
    "id": NAME, "name": "UI Healer", "category": "vision",
    "description": "Internal agent: Recovers from errors.",
    "outputSchema": {"type": "object", "additionalProperties": True},
    "defaults": {"timeoutSec": 60, "maxAttempts": 1},
    "params": [],
}

@celery_app.task(name="node.ui_healer")
def run(payload: dict[str, Any]) -> dict[str, Any]:
    # Placeholder for generic healer dispatch if needed
    return {"input": payload.get("input",{}), "agent": NAME, "done": True, "output": {}}