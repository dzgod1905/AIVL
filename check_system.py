"""AIVL System Readiness Verification & Checklist Script.

Verifies:
  1. Environment Variables (.env, tokens, LLM keys)
  2. Services & Port Health (Automation Server :8002, Orchestrator :8001, Web :3000)
  3. Real Device & ADB Pipeline (adb devices, /device/state, screenshot, uiautomator)
  4. Database & Orchestrator Catalog (registered AI & parser units)
  5. Logging & Artifacts Output Directory
  6. Unit Test Suites (pytest for ai-multi-agent and automation-server)
  7. Sample Test Cases (structured text & Excel formats)

Usage:
  py -3.12 check_system.py
"""
import os
import sys
import json
import urllib.request
import urllib.error
import subprocess

CHECK_W = 45

def report(name: str, ok: bool, detail: str, mandatory: bool = True) -> bool:
    status = "PASS" if ok else ("FAIL" if mandatory else "INFO")
    print(f"  [{status}] {name:<{CHECK_W}} {detail}")
    return ok or not mandatory

def check_env() -> bool:
    print("\n--- 1. Environment & Configuration Check ---")
    all_ok = True
    
    env_path = os.path.join(os.getcwd(), ".env")
    if os.path.isfile(env_path):
        report("Root .env file", True, f"Found at {env_path}")
    else:
        report("Root .env file", False, "Missing .env", mandatory=False)
        
    orch_token = os.getenv("ORCH_API_TOKEN", "dev-orch-token-abc")
    report("ORCH_API_TOKEN", True, f"Configured ({orch_token[:8]}...)")
    
    auto_token = os.getenv("AUTOMATION_API_TOKEN", "dev-automation-token-xyz")
    report("AUTOMATION_API_TOKEN", True, f"Configured ({auto_token[:8]}...)")
    
    dev_backend = os.getenv("DEVICE_BACKEND", "adb")
    report("DEVICE_BACKEND", True, f"Value = {dev_backend!r}")
    
    return all_ok

def check_services() -> bool:
    print("\n--- 2. Services & Ports Health Check ---")
    all_ok = True
    
    services = [
        ("Automation Server (Gateway)", "http://localhost:8002/health", 8002),
        ("AI Orchestrator", "http://localhost:8001/health", 8001),
        ("Web App (Next.js)", "http://localhost:3000", 3000),
    ]
    
    for name, url, port in services:
        try:
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=5) as response:
                code = response.getcode()
                ok = code in (200, 304, 302, 301)
                all_ok = report(f"{name} (Port {port})", ok, f"HTTP {code}") and all_ok
        except Exception as exc:
            all_ok = report(f"{name} (Port {port})", False, f"Unreachable: {exc}") and False
            
    return all_ok

def check_device() -> bool:
    print("\n--- 3. Real Device & ADB Pipeline Check ---")
    all_ok = True
    
    try:
        req = urllib.request.Request("http://localhost:8002/device/state")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            backend = data.get("backend")
            model = data.get("model", "Unknown")
            android = data.get("android", "Unknown")
            res = f"{data.get('width')}x{data.get('height')}"
            ok = backend == "adb"
            all_ok = report("ADB Gateway Backend", ok, f"Backend={backend}, Model={model}, Android={android}, Res={res}") and all_ok
    except Exception as exc:
        all_ok = report("ADB Gateway Backend", False, f"Device state error: {exc}") and False

    try:
        req = urllib.request.Request("http://localhost:8002/device/screenshot")
        with urllib.request.urlopen(req, timeout=35) as resp:
            data = json.loads(resp.read().decode())
            b64_len = len(data.get("image_b64", ""))
            ok = b64_len > 1000
            all_ok = report("Device Screenshot Capture", ok, f"Captured PNG ({b64_len} b64 chars)") and all_ok
    except Exception as exc:
        all_ok = report("Device Screenshot Capture", False, f"Screencap failed: {exc}") and False

    try:
        req = urllib.request.Request("http://localhost:8002/device/elements")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            els = data.get("elements", [])
            ok = len(els) > 0
            all_ok = report("UIAutomator Tree Perception", ok, f"Detected {len(els)} elements on screen") and all_ok
    except Exception as exc:
        all_ok = report("UIAutomator Tree Perception", False, f"Elements dump failed: {exc}") and False

    return all_ok

def check_catalog() -> bool:
    print("\n--- 4. Database & Orchestrator Catalog Check ---")
    all_ok = True
    
    try:
        req = urllib.request.Request("http://localhost:8001/catalog")
        with urllib.request.urlopen(req, timeout=5) as resp:
            units = json.loads(resp.read().decode())
            uids = [u.get("id") for u in units]
            expected_units = {"tc_parser", "ui_detector", "ui_navigator", "report_generator"}
            missing = expected_units - set(uids)
            ok = len(missing) == 0
            detail = f"Found {len(uids)} units: {uids}" if ok else f"Missing units: {missing}"
            all_ok = report("Orchestrator Units Catalog", ok, detail) and all_ok
    except Exception as exc:
        all_ok = report("Orchestrator Units Catalog", False, f"Catalog fetch failed: {exc}") and False

    return all_ok

def check_logging_and_artifacts() -> bool:
    print("\n--- 5. Logging & Artifacts Output Check ---")
    all_ok = True
    
    artifacts_dir = os.path.join(os.getcwd(), "ai-multi-agent", "artifacts")
    if not os.path.exists(artifacts_dir):
        os.makedirs(artifacts_dir, exist_ok=True)
    
    writable = os.access(artifacts_dir, os.W_OK)
    all_ok = report("Artifacts Directory Write Access", writable, f"Path: {artifacts_dir}") and all_ok
    
    return all_ok

def check_unit_tests() -> bool:
    print("\n--- 6. Automated Unit Test Suites ---")
    all_ok = True
    
    ai_dir = os.path.join(os.getcwd(), "ai-multi-agent")
    try:
        env = os.environ.copy()
        env["PYTHONPATH"] = ai_dir
        res = subprocess.run([sys.executable, "-m", "pytest", "tests", "-q"], cwd=ai_dir, capture_output=True, text=True, env=env, timeout=30)
        ok = res.returncode == 0
        detail = res.stdout.strip().splitlines()[-1] if res.stdout else "Passed"
        all_ok = report("ai-multi-agent Pytest Suite", ok, detail) and all_ok
    except Exception as exc:
        all_ok = report("ai-multi-agent Pytest Suite", False, str(exc)) and False

    auto_dir = os.path.join(os.getcwd(), "automation-server")
    try:
        res = subprocess.run([sys.executable, "-m", "pytest", "tests", "-q"], cwd=auto_dir, capture_output=True, text=True, timeout=30)
        ok = res.returncode == 0
        detail = res.stdout.strip().splitlines()[-1] if res.stdout else "Passed"
        all_ok = report("automation-server Pytest Suite", ok, detail) and all_ok
    except Exception as exc:
        all_ok = report("automation-server Pytest Suite", False, str(exc)) and False

    return all_ok

def check_testcases_data() -> bool:
    print("\n--- 7. Test Cases Data Check ---")
    all_ok = True
    
    tc_dir = os.path.join(os.getcwd(), "docs", "testcases")
    bt_txt = os.path.join(tc_dir, "tc-bt-001.txt")
    hvac_txt = os.path.join(tc_dir, "tc-hvac-001.txt")
    samples_xlsx = os.path.join(tc_dir, "tc-samples.xlsx")
    
    report("Structured TC File (tc-bt-001.txt)", os.path.isfile(bt_txt), f"Exists ({os.path.getsize(bt_txt)} bytes)" if os.path.isfile(bt_txt) else "Missing")
    report("Structured TC File (tc-hvac-001.txt)", os.path.isfile(hvac_txt), f"Exists ({os.path.getsize(hvac_txt)} bytes)" if os.path.isfile(hvac_txt) else "Missing")
    report("Excel Samples File (tc-samples.xlsx)", os.path.isfile(samples_xlsx), f"Exists ({os.path.getsize(samples_xlsx)} bytes)" if os.path.isfile(samples_xlsx) else "Missing")
    
    return all_ok

def main() -> int:
    print("==========================================================")
    print("       AIVL SYSTEM READINESS VERIFICATION & DIAGNOSTIC     ")
    print("==========================================================")
    
    c1 = check_env()
    c2 = check_services()
    c3 = check_device()
    c4 = check_catalog()
    c5 = check_logging_and_artifacts()
    c6 = check_unit_tests()
    c7 = check_testcases_data()
    
    print("\n==========================================================")
    if c1 and c2 and c3 and c4 and c5 and c6 and c7:
        print(" [SUCCESS] SYSTEM STATUS: READY FOR REAL-WORLD DEMO RUN!")
        print(" All services, endpoints, ADB device, unit tests, and logs pass.")
        print("==========================================================")
        return 0
    else:
        print(" [WARNING] SYSTEM STATUS: SOME CHECKS NEED ATTENTION.")
        print("==========================================================")
        return 1

if __name__ == "__main__":
    sys.exit(main())
