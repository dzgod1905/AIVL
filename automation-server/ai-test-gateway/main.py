"""
AI Test Execution Gateway Server
=================================
FastAPI server running as a Container Node in CarSky Platform.
Provides RESTful APIs for AI Test Agents to control vehicle signals (CAN/LIN)
via KUKSA Broker and Android Automotive OS screens via ADB.
"""

import asyncio
import logging
import os
import subprocess
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
KUKSA_BROKER_HOST = os.getenv("KUKSA_BROKER_HOST", "kuksa_broker_node")
KUKSA_BROKER_PORT = int(os.getenv("KUKSA_BROKER_PORT", "55555"))
ANDROID_ADB_HOST = os.getenv("ANDROID_ADB_HOST", "skycraft_android_node")
ANDROID_ADB_PORT = int(os.getenv("ANDROID_ADB_PORT", "5555"))
ADB_MAX_RETRIES = int(os.getenv("ADB_MAX_RETRIES", "5"))
ADB_RETRY_DELAY = float(os.getenv("ADB_RETRY_DELAY", "2.0"))
RECORDING_DIR = Path(os.getenv("RECORDING_DIR", "/tmp/recordings"))

logger = logging.getLogger("ai_test_gateway")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
)

# ---------------------------------------------------------------------------
# KUKSA gRPC Client Wrapper
# ---------------------------------------------------------------------------

class KuksaClientWrapper:
    """Thin wrapper around kuksa-client for VSS Databroker gRPC communication."""

    def __init__(self) -> None:
        self._client = None
        self._connected = False

    async def connect(self) -> None:
        """Establish gRPC connection to KUKSA Databroker."""
        try:
            from kuksa_client.grpc import VSSClient  # type: ignore[import-untyped]

            self._client = VSSClient(
                host=KUKSA_BROKER_HOST,
                port=KUKSA_BROKER_PORT,
            )
            # kuksa-client 0.5.x uses connect()/disconnect()
            self._client.connect()
            self._connected = True
            logger.info(
                "Connected to KUKSA Broker at %s:%s",
                KUKSA_BROKER_HOST,
                KUKSA_BROKER_PORT,
            )
        except Exception as exc:
            self._connected = False
            logger.warning("KUKSA connection failed: %s", exc)

    async def disconnect(self) -> None:
        if self._client:
            try:
                self._client.disconnect()
            except Exception:
                pass
            self._connected = False

    def _ensure_connected(self) -> None:
        if not self._connected or self._client is None:
            raise HTTPException(
                status_code=503,
                detail="KUKSA Broker is not connected. Retry later.",
            )

    async def set_current_value(self, path: str, value) -> None:  # noqa: ANN001
        """Publish a current value to a VSS path (CAN signal)."""
        self._ensure_connected()
        try:
            from kuksa_client.grpc import Datapoint  # type: ignore[import-untyped]

            self._client.set_current_values({path: Datapoint(value=value)})
            logger.info("SET current %s = %s", path, value)
        except Exception as exc:
            logger.error("Failed to set current value: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))

    async def set_target_value(self, path: str, value) -> None:  # noqa: ANN001
        """Actuate a target value on a VSS path (LIN actuator)."""
        self._ensure_connected()
        try:
            from kuksa_client.grpc import Datapoint  # type: ignore[import-untyped]

            self._client.set_target_values({path: Datapoint(value=value)})
            logger.info("ACTUATE target %s = %s", path, value)
        except Exception as exc:
            logger.error("Failed to set target value: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))

    async def get_current_values(self, paths: list[str]) -> dict:
        """Read current values from multiple VSS paths."""
        self._ensure_connected()
        try:
            entries = self._client.get_current_values(paths)
            result = {}
            for path, dp in entries.items():
                result[path] = dp.value if dp else None
            return result
        except Exception as exc:
            logger.error("Failed to get current values: %s", exc)
            raise HTTPException(status_code=500, detail=str(exc))


kuksa = KuksaClientWrapper()

# ---------------------------------------------------------------------------
# ADB Helper (pure-python-adb with CLI fallback + auto-retry)
# ---------------------------------------------------------------------------

class ADBController:
    """Manages ADB connections to the Skycraft Android Automotive VM."""

    def __init__(self) -> None:
        self._device = None
        self._adb_client = None
        self._recording_task_running = False
        self._remote_video_path = "/sdcard/ai_test_clip.mp4"

    # ---- connection management ----

    async def connect(self) -> None:
        """Connect to Android device with retry logic."""
        for attempt in range(1, ADB_MAX_RETRIES + 1):
            try:
                self._connect_once()
                logger.info(
                    "ADB connected to %s:%s (attempt %d)",
                    ANDROID_ADB_HOST,
                    ANDROID_ADB_PORT,
                    attempt,
                )
                return
            except Exception as exc:
                logger.warning(
                    "ADB connection attempt %d/%d failed: %s",
                    attempt,
                    ADB_MAX_RETRIES,
                    exc,
                )
                if attempt < ADB_MAX_RETRIES:
                    await asyncio.sleep(ADB_RETRY_DELAY)
        logger.error("All ADB connection attempts exhausted.")

    def _connect_once(self) -> None:
        """Single connection attempt using pure-python-adb."""
        from ppadb.client import Client as AdbClient  # type: ignore[import-untyped]

        # Ensure adb server is running
        subprocess.run(["adb", "start-server"], check=False, capture_output=True)

        self._adb_client = AdbClient(host="127.0.0.1", port=5037)
        # Connect to remote device
        subprocess.run(
            ["adb", "connect", f"{ANDROID_ADB_HOST}:{ANDROID_ADB_PORT}"],
            check=True,
            capture_output=True,
        )
        devices = self._adb_client.devices()
        if not devices:
            raise ConnectionError("No ADB devices found after connect.")
        self._device = devices[0]

    async def _ensure_device(self) -> None:
        """Lazily reconnect if device handle is lost."""
        if self._device is None:
            await self.connect()
        if self._device is None:
            raise HTTPException(
                status_code=503,
                detail="Android device is not reachable via ADB.",
            )

    # ---- shell helpers ----

    async def _shell(self, cmd: str) -> str:
        """Run a shell command on the device with auto-retry on disconnect."""
        await self._ensure_device()
        try:
            result = self._device.shell(cmd)
            return result if isinstance(result, str) else result.decode()
        except Exception:
            logger.warning("ADB shell failed, attempting reconnect…")
            self._device = None
            await self._ensure_device()
            result = self._device.shell(cmd)
            return result if isinstance(result, str) else result.decode()

    # ---- touch / swipe ----

    async def tap(self, x: int, y: int) -> None:
        await self._shell(f"input tap {x} {y}")

    async def swipe(
        self,
        sx: int,
        sy: int,
        ex: int,
        ey: int,
        duration_ms: int = 300,
    ) -> None:
        await self._shell(f"input swipe {sx} {sy} {ex} {ey} {duration_ms}")

    async def input_text(self, text: str) -> None:
        """Type text using adb shell input text. Handles spaces."""
        # Replace spaces with %s for adb input text
        safe_text = text.replace(" ", "%s")
        await self._shell(f"input text {safe_text}")

    async def reset(self) -> None:
        """Wake up, dismiss keyguard, and go to home screen."""
        await self._shell("input keyevent KEYCODE_WAKEUP")
        await self._shell("wm dismiss-keyguard")
        await self._shell("input keyevent KEYCODE_HOME")

    async def get_elements(self) -> list[dict]:
        """Dump UI hierarchy and parse it into a list of elements."""
        import xml.etree.ElementTree as ET
        
        # Try dumping directly to stdout
        out = await self._shell("uiautomator dump /dev/tty")
        if "UI hierchary dumped to" not in out and out.strip().startswith("<?xml"):
            xml_str = out
        else:
            # Fallback to file dump if stdout fails
            await self._shell("uiautomator dump /sdcard/window_dump.xml")
            xml_str = await self._shell("cat /sdcard/window_dump.xml")
            await self._shell("rm /sdcard/window_dump.xml")
            
        if not xml_str.strip().startswith("<?xml"):
            return []
            
        try:
            root = ET.fromstring(xml_str.strip())
            els = []
            
            def _traverse(node: ET.Element):
                bounds_str = node.attrib.get("bounds", "")
                if bounds_str and bounds_str != "[0,0][0,0]":
                    # Parse "[x1,y1][x2,y2]"
                    import re
                    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds_str)
                    if m:
                        x1, y1, x2, y2 = map(int, m.groups())
                        els.append({
                            "type": node.attrib.get("class", "").split(".")[-1],
                            "text": node.attrib.get("text", "") or node.attrib.get("content-desc", ""),
                            "bbox": [x1, y1, x2, y2],
                            "state": "checked" if node.attrib.get("checked") == "true" else None,
                            "id": node.attrib.get("resource-id", ""),
                        })
                for child in node:
                    _traverse(child)
                    
            _traverse(root)
            return els
        except Exception as exc:
            logger.error("Failed to parse uiautomator xml: %s", exc)
            return []

    # ---- screenshot ----

    async def screenshot_png(self) -> bytes:
        """Capture a screenshot and return raw PNG bytes."""
        await self._ensure_device()
        try:
            result = self._device.screencap()
            if result:
                return bytes(result)
        except Exception:
            pass

        # Fallback: use CLI
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.close()
        try:
            subprocess.run(
                [
                    "adb",
                    "-s",
                    f"{ANDROID_ADB_HOST}:{ANDROID_ADB_PORT}",
                    "exec-out",
                    "screencap",
                    "-p",
                ],
                stdout=open(tmp.name, "wb"),
                check=True,
            )
            return Path(tmp.name).read_bytes()
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    # ---- screen recording ----

    def _run_screenrecord_blocking(self) -> None:
        """Blocking call executed inside a FastAPI BackgroundTask."""
        try:
            subprocess.run(
                [
                    "adb",
                    "-s",
                    f"{ANDROID_ADB_HOST}:{ANDROID_ADB_PORT}",
                    "shell",
                    "screenrecord",
                    "--time-limit",
                    "30",
                    self._remote_video_path,
                ],
                capture_output=True,
            )
        except Exception as exc:
            logger.error("screenrecord background task error: %s", exc)
        finally:
            self._recording_task_running = False
            logger.info("screenrecord background task finished.")

    async def start_recording(self, background_tasks: BackgroundTasks) -> None:
        if self._recording_task_running:
            raise HTTPException(
                status_code=409,
                detail="A recording session is already in progress.",
            )
        await self._ensure_device()
        # Remove old file if present
        await self._shell(f"rm -f {self._remote_video_path}")
        self._recording_task_running = True
        background_tasks.add_task(self._run_screenrecord_blocking)
        logger.info("Screen recording started → %s", self._remote_video_path)

    async def stop_and_download(self) -> Path:
        """Stop recording by killing screenrecord on device, pull file, return local path."""
        # Kill screenrecord process on the Android device
        await self._shell("pkill -f screenrecord || true")
        self._recording_task_running = False

        # Grace period for the file to flush on device
        await asyncio.sleep(1.5)

        RECORDING_DIR.mkdir(parents=True, exist_ok=True)
        local_path = RECORDING_DIR / f"recording_{int(time.time())}.mp4"
        subprocess.run(
            [
                "adb",
                "-s",
                f"{ANDROID_ADB_HOST}:{ANDROID_ADB_PORT}",
                "pull",
                self._remote_video_path,
                str(local_path),
            ],
            check=True,
            capture_output=True,
        )
        logger.info("Recording pulled to %s", local_path)
        return local_path


adb_ctrl = ADBController()

# ---------------------------------------------------------------------------
# FastAPI Application
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001, ANN001
    """Startup / shutdown lifecycle."""
    logger.info("🚀 AI Test Execution Gateway starting up…")
    await kuksa.connect()
    await adb_ctrl.connect()
    yield
    logger.info("🛑 AI Test Execution Gateway shutting down…")
    await kuksa.disconnect()


app = FastAPI(
    title="AI Test Execution Gateway",
    description=(
        "RESTful API gateway for AI Test Agents to control vehicle signals "
        "(CAN / LIN via KUKSA Broker) and Android Automotive OS screens "
        "(touch, screenshot, screen recording via ADB) inside CarSky Platform."
    ),
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# ---------------------------------------------------------------------------
# Pydantic Models
# ---------------------------------------------------------------------------


class SetSignalRequest(BaseModel):
    signal_path: str = Field(..., examples=["Vehicle.Speed"])
    value: float = Field(..., examples=[65.0])


class SetSignalResponse(BaseModel):
    status: str = "success"
    signal: str
    value: float


class SetHvacTempRequest(BaseModel):
    temperature: float = Field(..., examples=[24.5])


class SetHvacTempResponse(BaseModel):
    status: str = "success"
    action: str = "set_lin_hvac_temp"
    value: float


class TelemetryResponse(BaseModel):
    speed_kmh: Optional[float] = None
    hvac_temp_degc: Optional[float] = None


class TouchRequest(BaseModel):
    x: int = Field(..., ge=0, examples=[500])
    y: int = Field(..., ge=0, examples=[800])


class TouchResponse(BaseModel):
    status: str = "success"
    action: str = "tap"
    x: int
    y: int


class SwipeRequest(BaseModel):
    start_x: int = Field(..., ge=0, examples=[100])
    start_y: int = Field(..., ge=0, examples=[500])
    end_x: int = Field(..., ge=0, examples=[800])
    end_y: int = Field(..., ge=0, examples=[500])
    duration_ms: int = Field(300, ge=50, examples=[300])


class SwipeResponse(BaseModel):
    status: str = "success"
    action: str = "swipe"


class TextRequest(BaseModel):
    text: str = Field(..., examples=["hello world"])


class TextResponse(BaseModel):
    status: str = "success"
    action: str = "text"
    text: str


class ResetResponse(BaseModel):
    status: str = "success"
    action: str = "reset"


class ElementsResponse(BaseModel):
    elements: list[dict]


class RecordStartResponse(BaseModel):
    status: str = "success"
    message: str = "Started screen recording on the Android VM."


# ---------------------------------------------------------------------------
# 1. CAN / LIN Signal Control Endpoints
# ---------------------------------------------------------------------------


@app.post(
    "/api/v1/can/set-signal",
    response_model=SetSignalResponse,
    tags=["CAN / LIN Signal Controls"],
    summary="Publish a CAN signal to KUKSA Broker",
)
async def can_set_signal(body: SetSignalRequest) -> SetSignalResponse:
    """Send/Publish a CAN signal value to the KUKSA Databroker VSS tree."""
    await kuksa.set_current_value(body.signal_path, body.value)
    return SetSignalResponse(signal=body.signal_path, value=body.value)


@app.post(
    "/api/v1/lin/set-hvac-temp",
    response_model=SetHvacTempResponse,
    tags=["CAN / LIN Signal Controls"],
    summary="Actuate HVAC temperature via LIN (KUKSA target value)",
)
async def lin_set_hvac_temp(body: SetHvacTempRequest) -> SetHvacTempResponse:
    """Simulate a LIN event to change HVAC cabin temperature via KUKSA actuate."""
    vss_path = "Vehicle.Cabin.HVAC.Station.Row1.Driver.Temperature"
    await kuksa.set_target_value(vss_path, body.temperature)
    return SetHvacTempResponse(value=body.temperature)


@app.get(
    "/api/v1/vehicle/telemetry",
    response_model=TelemetryResponse,
    tags=["CAN / LIN Signal Controls"],
    summary="Read real-time vehicle telemetry from VSS Tree",
)
async def vehicle_telemetry() -> TelemetryResponse:
    """Fetch current speed and HVAC temperature from KUKSA Databroker."""
    paths = [
        "Vehicle.Speed",
        "Vehicle.Cabin.HVAC.Station.Row1.Driver.Temperature",
    ]
    values = await kuksa.get_current_values(paths)
    return TelemetryResponse(
        speed_kmh=values.get("Vehicle.Speed"),
        hvac_temp_degc=values.get(
            "Vehicle.Cabin.HVAC.Station.Row1.Driver.Temperature"
        ),
    )


# ---------------------------------------------------------------------------
# 2. Android Screen Controls (Touch / Gestures)
# ---------------------------------------------------------------------------


@app.post(
    "/api/v1/android/touch",
    response_model=TouchResponse,
    tags=["Android Screen Controls"],
    summary="Tap on Android screen at (x, y)",
)
async def android_touch(body: TouchRequest) -> TouchResponse:
    """Send a single-tap input event to the Android VM at the given coordinates."""
    await adb_ctrl.tap(body.x, body.y)
    return TouchResponse(x=body.x, y=body.y)


@app.post(
    "/api/v1/android/swipe",
    response_model=SwipeResponse,
    tags=["Android Screen Controls"],
    summary="Swipe on Android screen",
)
async def android_swipe(body: SwipeRequest) -> SwipeResponse:
    """Perform a swipe gesture from (start_x, start_y) to (end_x, end_y)."""
    await adb_ctrl.swipe(
        body.start_x,
        body.start_y,
        body.end_x,
        body.end_y,
        body.duration_ms,
    )
    return SwipeResponse()


@app.post(
    "/api/v1/android/text",
    response_model=TextResponse,
    tags=["Android Screen Controls"],
    summary="Type text on Android screen",
)
async def android_text(body: TextRequest) -> TextResponse:
    """Type text into the currently focused input field."""
    await adb_ctrl.input_text(body.text)
    return TextResponse(text=body.text)


@app.post(
    "/api/v1/android/reset",
    response_model=ResetResponse,
    tags=["Android Screen Controls"],
    summary="Reset Android screen state",
)
async def android_reset() -> ResetResponse:
    """Wake up device, dismiss keyguard, and go to home screen."""
    await adb_ctrl.reset()
    return ResetResponse()


@app.get(
    "/api/v1/android/elements",
    response_model=ElementsResponse,
    tags=["Android Screen Controls"],
    summary="Dump Android UI elements",
)
async def android_elements() -> ElementsResponse:
    """Fetch the accessibility element tree from uiautomator."""
    els = await adb_ctrl.get_elements()
    return ElementsResponse(elements=els)


# ---------------------------------------------------------------------------
# 3. AI Vision & Screen Recording
# ---------------------------------------------------------------------------


@app.get(
    "/api/v1/android/screenshot",
    tags=["AI Vision & Screen Recording"],
    summary="Capture a real-time screenshot (PNG)",
    responses={200: {"content": {"image/png": {}}}},
)
async def android_screenshot() -> Response:
    """Take a screenshot of the Android VM screen and return raw PNG bytes."""
    png_data = await adb_ctrl.screenshot_png()
    return Response(content=png_data, media_type="image/png")


@app.post(
    "/api/v1/android/record/start",
    response_model=RecordStartResponse,
    tags=["AI Vision & Screen Recording"],
    summary="Start background screen recording",
)
async def android_record_start(background_tasks: BackgroundTasks) -> RecordStartResponse:
    """Begin a background screenrecord session on the Android VM via ADB."""
    await adb_ctrl.start_recording(background_tasks)
    return RecordStartResponse()


@app.post(
    "/api/v1/android/record/stop-and-download",
    tags=["AI Vision & Screen Recording"],
    summary="Stop recording and stream back the MP4 video",
    responses={200: {"content": {"video/mp4": {}}}},
)
async def android_record_stop_and_download() -> StreamingResponse:
    """Stop the active screenrecord, pull the video file, and stream it back."""
    local_path = await adb_ctrl.stop_and_download()

    def _iter_file():
        with open(local_path, "rb") as fh:
            while chunk := fh.read(1024 * 256):
                yield chunk

    return StreamingResponse(
        _iter_file(),
        media_type="video/mp4",
        headers={
            "Content-Disposition": f'attachment; filename="{local_path.name}"',
        },
    )


# ---------------------------------------------------------------------------
# Health Check
# ---------------------------------------------------------------------------


@app.get("/healthz", tags=["System"], summary="Liveness probe")
async def healthz() -> dict:
    return {"status": "ok", "service": "ai_test_gateway"}
