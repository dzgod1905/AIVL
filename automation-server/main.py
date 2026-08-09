"""Automation-server: device gateway for the Vision UI Navigation Agent.

Two surfaces:

1. The original shared contract (contracts/openapi.yaml): /catalog + /invoke +
   /invoke/{id}. Tools that the built-in simulator can serve for real
   (hmi_touch, screenshot_record, can_adapter) now execute against the device;
   the rest stay dummy echoes.

2. The DEVICE CONTRACT (/device/*): the minimal REST surface the AI side
   (ai-multi-agent/vision/device.py) speaks. The AAOS simulator below is the
   reference implementation; the real automation server (built by the
   automation track of the team, driving AAOS on VDP/CarSky over ADB) only has
   to expose the same routes and the AI side switches over by changing
   AUTOMATION_SERVER_URL - zero code change:

     GET  /device/state                          -> {backend,width,height,theme,...}
     GET  /device/screenshot                     -> {image_b64,width,height,format,ts}
     POST /device/tap        {x,y}               -> {ok,hit?}
     POST /device/swipe      {x1,y1,x2,y2,duration_ms}
     POST /device/text       {text}
     GET  /device/elements                       -> {elements:[{id,type,text,bbox,state?}]}
        (ground-truth/accessibility oracle: uiautomator dump on a real device.
         Used ONLY for auto-labeling and dev fallback, never as the vision path.)
     GET  /device/vhal?prop=&area=               -> {ok,value}
     GET  /device/vhal/all                       -> {ok,vhal:{key:value}}
     POST /device/vhal       {prop,area?,value}  -> inject signal
     POST /device/theme      {theme: day|night}      (adaptability trigger)
     POST /device/layout     {mode: default|shifted} (adaptability trigger, sim only)
     POST /device/reset
     GET  /device/events?limit=                  -> recent UI/signal event log
"""
from __future__ import annotations

import hmac
import logging
import os
import time
import uuid
from collections import OrderedDict
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from simulator import SimAAOS

log = logging.getLogger("automation-server")

# Shared-secret bearer token. Empty => auth DISABLED (local dev only). Must be
# set (matching the orchestrator's AUTOMATION_API_TOKEN) in any deployment where
# the orchestrator and automation-server run on different machines.
_API_TOKEN = os.getenv("AUTOMATION_API_TOKEN", "").strip()


def _require_token(request: Request) -> None:
    if request.url.path == "/health":
        return
    if not _API_TOKEN:
        return  # auth disabled (dev only)
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    if not hmac.compare_digest(auth[7:], _API_TOKEN):
        raise HTTPException(status_code=403, detail="invalid token")


app = FastAPI(
    title="automation-server (device gateway)",
    version="0.2.0",
    dependencies=[Depends(_require_token)],
)

if not _API_TOKEN:
    log.warning("AUTOMATION_API_TOKEN is empty: automation-server auth DISABLED "
                "(dev only). Set it before any multi-machine deployment.")

# The one device instance this server fronts:
#   sim      built-in AAOS simulator (default; needs no hardware)
#   adb      a real Android device / AAOS emulator over adb (USB debugging on;
#            optional ADB_SERIAL / ADB_PATH). Same interface, zero AI-side changes.
#   gateway  proxy to ai-test-gateway REST API on CarSky cloud (no ADB needed;
#            optional GATEWAY_URL / GATEWAY_TIMEOUT). Same interface, zero
#            AI-side changes.
DEVICE_BACKEND = os.getenv("DEVICE_BACKEND", "sim").strip() or "sim"
if DEVICE_BACKEND == "adb":
    from adb_device import AdbDevice
    device = AdbDevice(serial=os.getenv("ADB_SERIAL", "").strip() or None,
                       adb_path=os.getenv("ADB_PATH", "adb").strip() or "adb")
elif DEVICE_BACKEND == "gateway":
    from gateway_device import GatewayDevice
    device = GatewayDevice(
        base_url=os.getenv("GATEWAY_URL", "http://localhost:8000").strip(),
        timeout=float(os.getenv("GATEWAY_TIMEOUT", "60")),
    )
else:
    device = SimAAOS()

# ---- catalog seed ---------------------------------------------------------

_TOOLS = [
    ("can_adapter", "CAN Adapter", "Inject/read vehicle signals (VHAL). REAL on the sim device."),
    ("lin_tool", "LIN Tool", "LIN bus master/slave simulation (dummy)"),
    ("someip_eth", "SOME/IP Ethernet", "Automotive Ethernet SOME/IP messaging (dummy)"),
    ("hmi_touch", "HMI (Touch/Swipe)", "Tap/swipe/type on the HMI. REAL on the sim device."),
    ("battery_onoff", "Battery ON/OFF", "Toggle vehicle battery power (dummy)"),
    ("usb_control", "USB Control", "Plug/unplug and control USB devices (dummy)"),
    ("screenshot_record", "Screenshot/Record", "Capture the HMI screen. REAL on the sim device."),
]

# tools the built-in device can actually execute
_REAL_TOOLS = {"hmi_touch", "screenshot_record", "can_adapter"}


def _catalog() -> list[dict[str, Any]]:
    items = []
    for tid, name, desc in _TOOLS:
        items.append(
            {
                "id": tid,
                "name": name,
                "type": "automation_tool",
                "description": desc,
                "inputSchema": {
                    "type": "object",
                    "properties": {"command": {"type": "string"}},
                    "additionalProperties": True,
                },
                "outputSchema": {
                    "type": "object",
                    "properties": {"result": {"type": "string"}},
                    "additionalProperties": True,
                },
                "configurable": True,
            }
        )
    return items


_CATALOG_IDS = {t[0] for t in _TOOLS}

# ---- invoke store (in-memory) --------------------------------------------

# runId -> state dict; bounded LRU so a long-lived gateway never grows unbounded
_RUNS: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_RUNS_MAX = 500


class InvokeRequest(BaseModel):
    unitId: str
    input: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] | None = None


def _execute_real(unit_id: str, inp: dict[str, Any]) -> dict[str, Any]:
    """Run a real tool against the device. `command` selects the sub-action."""
    cmd = str(inp.get("command", "") or "").strip().lower()
    if unit_id == "hmi_touch":
        if cmd == "swipe":
            return device.swipe(int(inp["x1"]), int(inp["y1"]),
                                int(inp["x2"]), int(inp["y2"]),
                                int(inp.get("duration_ms", 300)))
        if cmd in ("text", "input", "type"):
            return device.input_text(str(inp.get("text", "")))
        # default: tap
        return device.tap(int(inp["x"]), int(inp["y"]))
    if unit_id == "screenshot_record":
        return device.screenshot_b64()
    if unit_id == "can_adapter":
        if cmd in ("inject", "set"):
            return device.vhal_set(str(inp["prop"]), inp.get("value"),
                                   inp.get("area"))
        if cmd in ("get", "read"):
            return device.vhal_get(str(inp["prop"]), inp.get("area"))
        return {"ok": True, "vhal": device.vhal_all()}
    raise HTTPException(status_code=400, detail=f"not a real tool: {unit_id}")


@app.get("/health")
def health():
    return {"ok": True, "backend": DEVICE_BACKEND}


@app.get("/catalog")
def catalog():
    return _catalog()


@app.post("/invoke")
def invoke(req: InvokeRequest):
    if req.unitId not in _CATALOG_IDS:
        raise HTTPException(status_code=404, detail=f"unknown unitId: {req.unitId}")
    run_id = uuid.uuid4().hex
    state: dict[str, Any] = {
        "unitId": req.unitId,
        "input": req.input,
        "config": req.config or {},
        "created_at": time.time(),
    }
    if req.unitId in _REAL_TOOLS:
        try:
            state["result"] = _execute_real(req.unitId, req.input)
        except HTTPException:
            raise
        except Exception as exc:  # bad coords / missing fields -> surfaced result
            state["result"] = {"ok": False, "error": str(exc)}
    _RUNS[run_id] = state
    while len(_RUNS) > _RUNS_MAX:
        _RUNS.popitem(last=False)
    return {"runId": run_id}


@app.get("/invoke/{run_id}")
def invoke_result(run_id: str):
    st = _RUNS.get(run_id)
    if st is None:
        raise HTTPException(status_code=404, detail="unknown runId")
    if st["unitId"] in _REAL_TOOLS:
        return {
            "status": "done",
            "input": st["input"],
            "output": {"tool": st["unitId"], **(st.get("result") or {})},
            "done": True,
        }
    # dummy tools: simulate ~0.5s of "running" then done
    elapsed = time.time() - st["created_at"]
    if elapsed < 0.5:
        return {"status": "running", "input": st["input"], "output": None, "done": False}
    return {
        "status": "done",
        "input": st["input"],
        "output": {
            "result": f"{st['unitId']} executed",
            "tool": st["unitId"],
            "echo": st["input"],
        },
        "done": True,
    }


# ---- device contract (/device/*) ------------------------------------------


class TapRequest(BaseModel):
    x: int
    y: int


class SwipeRequest(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int
    # bounded so a bad caller cannot park the device in a 60s gesture
    duration_ms: int = Field(300, ge=1, le=10_000)


class TextRequest(BaseModel):
    text: str


class VhalSetRequest(BaseModel):
    prop: str
    value: Any
    area: str | None = None


class ThemeRequest(BaseModel):
    theme: str  # day | night


class LayoutRequest(BaseModel):
    mode: str  # default | shifted


@app.get("/device/state")
def device_state():
    return device.info()


@app.get("/device/screenshot")
def device_screenshot():
    return device.screenshot_b64()


@app.post("/device/tap")
def device_tap(req: TapRequest):
    return device.tap(req.x, req.y)


@app.post("/device/swipe")
def device_swipe(req: SwipeRequest):
    return device.swipe(req.x1, req.y1, req.x2, req.y2, req.duration_ms)


@app.post("/device/text")
def device_text(req: TextRequest):
    return device.input_text(req.text)


@app.get("/device/elements")
def device_elements():
    return {"elements": device.elements()}


@app.get("/device/vhal")
def device_vhal_get(prop: str, area: str | None = None):
    return device.vhal_get(prop, area)


@app.get("/device/vhal/all")
def device_vhal_all():
    return {"ok": True, "vhal": device.vhal_all()}


@app.post("/device/vhal")
def device_vhal_set(req: VhalSetRequest):
    return device.vhal_set(req.prop, req.value, req.area)


@app.post("/device/theme")
def device_theme(req: ThemeRequest):
    if req.theme not in ("day", "night"):
        raise HTTPException(status_code=400, detail="theme must be day|night")
    return device.set_theme(req.theme)


@app.post("/device/layout")
def device_layout(req: LayoutRequest):
    res = device.set_layout(req.mode)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error"))
    return res


@app.post("/device/reset")
def device_reset():
    device.reset()
    return {"ok": True}


@app.get("/device/events")
def device_events(limit: int = 50):
    return {"events": device.events(limit)}
