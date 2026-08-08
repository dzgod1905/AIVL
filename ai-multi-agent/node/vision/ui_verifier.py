from __future__ import annotations
from typing import Any
from shared.celery_app import celery_app

NAME = "ui_verifier"
SPEC = {
    "id": NAME, "name": "UI Verifier", "category": "vision",
    "description": "Internal agent: Verifies if action succeeded.",
    "outputSchema": {"type": "object", "additionalProperties": True},
    "defaults": {"timeoutSec": 60, "maxAttempts": 1},
    "params": [],
}

@celery_app.task(name="node.ui_verifier")
def run(payload: dict[str, Any]) -> dict[str, Any]:
    from vision.verifier import verify
    from vision.types import PlanAction
    from vision.device import DeviceClient
    from PIL import Image
    import io, base64

    def _b64_to_img(b64: str):
        if not b64: return None
        if b64.startswith("data:image"): b64 = b64.split(",", 1)[1]
        return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")

    input_obj = payload.get("input", {})
    before_b64 = input_obj.get("before_b64")
    after_b64 = input_obj.get("after_b64")
    act_dict = input_obj.get("action")
    inst = input_obj.get("instruction")
    els = input_obj.get("elements_after")
    mode = input_obj.get("verify_mode")
    expected = input_obj.get("expected")

    device = DeviceClient()
    action = PlanAction(**act_dict) if act_dict else None
    before = _b64_to_img(before_b64)
    after = _b64_to_img(after_b64)

    vres = verify(device, before, after, action, inst, els, mode, expected)
    return {"input": input_obj, "agent": NAME, "done": True, "output": {"verify": vres}}