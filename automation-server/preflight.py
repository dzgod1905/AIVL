"""Device preflight - prove the adb chain works BEFORE a demo or HU session.

Runs the exact calls the vision agent will make, in order, and prints a
PASS/FAIL table with a hint per failure. Side effects are limited to the
agent's own reset sequence (wakeup, dismiss-keyguard, HOME) plus one no-op
keyevent - no taps, no text, nothing typed on the device.

Usage:
    cd automation-server
    python preflight.py                 # the only connected device
    python preflight.py --serial R58M1  # a specific device
    ADB_PATH=D:/platform-tools/adb.exe python preflight.py

Exit code 0 = every mandatory check passed (VHAL is informational: phones and
non-car builds legitimately lack it).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

from adb_device import AdbDevice, repair_png

CHECK_W = 34


def main() -> int:
    ap = argparse.ArgumentParser(description="ADB preflight for the vision agent")
    ap.add_argument("--serial", default=os.getenv("ADB_SERIAL", "").strip() or None)
    ap.add_argument("--adb", default=os.getenv("ADB_PATH", "adb").strip() or "adb")
    args = ap.parse_args()

    failures = 0

    def report(name: str, ok: bool, detail: str, mandatory: bool = True) -> None:
        nonlocal failures
        status = "PASS" if ok else ("FAIL" if mandatory else "INFO")
        if not ok and mandatory:
            failures += 1
        print(f"  [{status}] {name:<{CHECK_W}} {detail}")

    print("Vision agent device preflight\n")

    # 1. adb binary + device list (per-serial state, so 'offline' or a
    #    colleague's unauthorized phone next to the target HU is diagnosable)
    try:
        out = subprocess.run([args.adb, "devices"], capture_output=True,
                             timeout=15, text=True)
        states: dict[str, str] = {}
        for ln in out.stdout.splitlines()[1:]:
            parts = ln.split()
            if len(parts) >= 2:
                states[parts[0]] = parts[1]
        online = [s for s, st in states.items() if st == "device"]
        if args.serial:
            st = states.get(args.serial)
            if st == "device":
                report("adb devices", True, f"{args.serial} online")
                for s, other in states.items():
                    if s != args.serial and other != "device":
                        report(f"other device {s}", True, f"state={other} (ignored)",
                               mandatory=False)
            elif st == "unauthorized":
                report("adb devices", False,
                       f"{args.serial} unauthorized - accept the RSA dialog on the device")
                return 1
            elif st is not None:
                report("adb devices", False,
                       f"{args.serial} state={st} - adb reconnect / replug")
                return 1
            else:
                report("adb devices", False,
                       f"serial {args.serial} not found; attached: {states or 'none'}")
                return 1
        else:
            # without -s every later adb call needs exactly ONE healthy device
            if not states:
                report("adb devices", False,
                       "no device attached - check cable/USB debugging")
                return 1
            if len(states) > 1 or not online:
                report("adb devices", False,
                       f"need exactly one online device or --serial; attached: {states}")
                return 1
            report("adb devices", True, f"online: {online}")
    except FileNotFoundError:
        report("adb binary", False,
               f"{args.adb!r} not found - install platform-tools / set ADB_PATH")
        return 1
    except subprocess.TimeoutExpired:
        report("adb devices", False, "adb hangs - restart the adb server")
        return 1

    dev = AdbDevice(serial=args.serial, adb_path=args.adb)

    # 2. wake + identity
    try:
        dev.reset()
        info = dev.info()
        report("device info", True,
               f"{info.get('model') or '?'} Android {info.get('android') or '?'} "
               f"{info['width']}x{info['height']} theme={info['theme']}")
    except RuntimeError as exc:
        report("device info", False, str(exc))
        return 1

    # 3. screenshot (the agent's eye)
    try:
        png, w, h = dev.screenshot()
        ok = repair_png(png) is not None and len(png) > 10_000
        report("screenshot", ok,
               f"{len(png)} bytes {w}x{h}" if ok else "invalid/blank PNG")
    except RuntimeError as exc:
        report("screenshot", False, str(exc))

    # 4. uiautomator (the auto-label oracle + OCR fallback)
    try:
        els = dev.elements()
        labeled = sum(1 for e in els if e["text"])
        report("uiautomator elements", len(els) > 0,
               f"{len(els)} elements, {labeled} labeled")
    except RuntimeError as exc:
        report("uiautomator elements", False,
               f"{exc} - close any running uiautomator/accessibility tool")

    # 5. input pipeline (harmless keyevent, no screen mutation)
    try:
        dev._shell("input", "keyevent", "KEYCODE_UNKNOWN")
        report("input pipeline", True, "input keyevent accepted")
    except RuntimeError as exc:
        report("input pipeline", False, str(exc))

    # 6. VHAL (informational: AAOS builds only)
    vhal = dev.vhal_all()
    report("VHAL (car_service)", bool(vhal),
           f"{len(vhal)} props readable: {sorted(vhal)[:3]}..." if vhal
           else "not available (normal on phones; AAOS/HU builds only)",
           mandatory=False)

    print()
    if failures == 0:
        print("All mandatory checks passed. Start the gateway with:")
        print("  DEVICE_BACKEND=adb"
              + (f" ADB_SERIAL={args.serial}" if args.serial else "")
              + "  ->  uvicorn main:app --port 8002")
    else:
        print(f"{failures} mandatory check(s) failed - fix before the demo.")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
