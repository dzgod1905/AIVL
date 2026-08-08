"""The navigation loop: one test case end-to-end on the device.

Per parsed instruction step:

    capture BEFORE  ->  perceive (detect + OCR + Set-of-Marks)
    plan            ->  PlanAction on a marked element        (Planner)
    execute         ->  gateway tap/swipe/text                (Execution)
    settle + AFTER  ->  re-perceive the new screen
    verify          ->  vision diff + text + vehicle signal   (Verification)
    on failure      ->  4-tier self-healing, then retry       (Self-Healing)

Everything is evidence: every screenshot is saved to the run's artifacts dir,
every decision/check/heal lands in the step record. The Report agent turns the
returned structure into the four judge-required outputs.

Live progress: pass an `emit(detail: str)` callback and the loop announces
each sub-step (capture/plan/heal/verify) - the web SSE stream renders these
so a multi-minute run never looks frozen.

Demo hook: `chaos` flips the device theme (or layout) midway through the run,
so a single execution shows the adaptability criterion live.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable

from vision import artifacts, healer, parser_nl
from vision.device import DeviceClient, DeviceError
from vision.executor import execute
from vision.perception import perceive
from vision.planner import TargetNotFound, plan_next
from vision.som import draw_som
from vision.types import PlanAction, truthy
from vision.verifier import check_precondition, verify

from shared import config as cfg

log = logging.getLogger("vision.navigator")

Emit = Callable[[str], None]


def run_navigation(test_case: Any, conf: dict[str, Any],
                   emit: Emit | None = None,
                   emit_agent: Callable[[str, str], None] | None = None) -> dict[str, Any]:
    """conf keys (all optional): detector, ocr, planner, verify, self_healing,
    max_steps, settle_ms, chaos, stop_on_failure, reset_device."""
    detector_mode = str(conf.get("detector") or cfg.VISION_DETECTOR or "auto")
    ocr_mode = str(conf.get("ocr") or cfg.VISION_OCR or "auto")
    planner_mode = str(conf.get("planner") or cfg.PLANNER_MODE or "auto")
    verify_mode = str(conf.get("verify") or "full")          # full|vision|off
    self_heal = truthy(conf.get("self_healing", True))
    stop_on_failure = truthy(conf.get("stop_on_failure", False))
    chaos = str(conf.get("chaos") or "off")                   # off|theme|layout
    max_steps = int(conf.get("max_steps") or 12)
    settle_ms = int(conf.get("settle_ms") or cfg.VISION_SETTLE_MS)
    step_delay_sec = float(conf.get("step_delay_sec", cfg.VISION_STEP_DELAY_SEC))
    say = emit or (lambda _detail: None)
    say_agent = emit_agent or (lambda _a, _s: None)

    started = time.time()
    device = DeviceClient()
    run_dir = artifacts.new_run_dir()

    # ---- parse ------------------------------------------------------------
    if isinstance(test_case, dict):
        # upstream tc_parser output: re-normalize (steps may be strings or
        # malformed entries when the JSON came from elsewhere)
        plan_doc = parser_nl.normalize_plan(test_case,
                                            test_case.get("parser", "upstream"))
    else:
        plan_doc = parser_nl.parse_test_case(str(test_case), mode=planner_mode)
    all_steps = plan_doc.get("steps", [])
    steps = all_steps[:max_steps]
    dropped = all_steps[max_steps:]
    if dropped:
        log.warning("truncating %d steps to max_steps=%d", len(all_steps), max_steps)

    result: dict[str, Any] = {
        "goal": plan_doc.get("goal", ""),
        "preconditions": [],   # filled after the device is reachable
        "expected_outcome": plan_doc.get("expected_outcome", ""),
        "parser": plan_doc.get("parser"),
        "artifacts_dir": run_dir,
        # basename only: what the web needs to build /api/artifacts/<run>/... URLs
        "run_name": os.path.basename(run_dir),
        "config_used": {
            "detector": detector_mode, "ocr": ocr_mode, "planner": planner_mode,
            "verify": verify_mode, "self_healing": self_heal, "chaos": chaos,
        },
        "steps": [],
        "chaos_events": [],
    }

    try:
        try:
            result["device"] = device.state()
        except DeviceError as exc:
            result["final_outcome"] = "Failed"
            result["error"] = f"device gateway unreachable: {exc}"
            result["metrics"] = _metrics([], started)
            return result

        if truthy(conf.get("reset_device", True)):  # matches the SPEC default
            try:
                device.reset()
            except DeviceError as exc:
                log.info("device reset unsupported: %s", exc)

        if not steps:
            result["final_outcome"] = "Failed"
            result["error"] = "parser produced no steps"
            result["metrics"] = _metrics([], started)
            return result

        # ---- preconditions ------------------------------------------------
        # Verified BEFORE any action, like a human tester reading the setup
        # block: met / not_met are decided from screen text + vehicle signals;
        # state the agent cannot observe is reported "unverified" (warning),
        # and the run proceeds - only an explicit contradiction aborts.
        preconditions = plan_doc.get("preconditions", [])
        if preconditions:
            say(f"checking {len(preconditions)} precondition(s)")
            pre_img = device.screenshot()
            pre_els, _, _ = perceive(device, pre_img, detector_mode, ocr_mode)
            for pre in preconditions:
                res = check_precondition(device, pre, pre_els)
                result["preconditions"].append(res)
            not_met = [p for p in result["preconditions"]
                       if p["status"] == "not_met"]
            if not_met:
                result["final_outcome"] = "Failed"
                result["error"] = ("precondition not met: "
                                   + "; ".join(p["text"] for p in not_met))
                result["metrics"] = _metrics([], started)
                return result

        # ---- the loop -----------------------------------------------------
        history: list[str] = []
        chaos_at = (len(steps) // 2) + 1 if chaos != "off" and len(steps) > 1 else -1

        visible_total = sum(1 for s in steps if not s.get("hidden"))
        display_idx = 1

        for idx, step in enumerate(steps, 1):
            if step.get("hidden"):
                _run_step(device, idx, step["instruction"], run_dir, history,
                          detector_mode, ocr_mode, planner_mode, verify_mode,
                          self_heal, settle_ms, lambda _: None, lambda *args: None,
                          expected=step.get("expected"))
                continue

            if display_idx == chaos_at:
                ev = _trigger_chaos(device, chaos)
                result["chaos_events"].append(ev)
                say(f"chaos: {ev.get('detail')}")

            say(f"step {display_idx}/{visible_total}: {step['instruction']}")
            rec = _run_step(device, display_idx, step["instruction"], run_dir, history,
                            detector_mode, ocr_mode, planner_mode, verify_mode,
                            self_heal, settle_ms, say, say_agent,
                            expected=step.get("expected"))
            result["steps"].append(rec)
            history.append(f"[step {display_idx}] {step['instruction']} -> {rec['status']}"
                           + (f" ({rec['plan']['action']})" if rec.get("plan") else ""))

            if rec["status"] == "failed" and stop_on_failure:
                for later_idx, later in enumerate([s for s in steps[idx:] if not s.get("hidden")], display_idx + 1):
                    result["steps"].append({
                        "index": later_idx, "instruction": later["instruction"],
                        "status": "skipped", "root_cause": "previous step failed",
                    })
                break
            
            if display_idx < visible_total and step_delay_sec > 0:
                say(f"waiting {step_delay_sec}s for transition...")
                time.sleep(step_delay_sec)
            
            display_idx += 1

        # steps beyond max_steps were NOT executed - counting them as skipped
        # keeps completion_rate honest (a truncated run must not report 100%)
        for later_idx, later in enumerate(dropped, len(steps) + 1):
            result["steps"].append({
                "index": later_idx, "instruction": later["instruction"],
                "status": "skipped",
                "root_cause": f"not executed: max_steps={max_steps} exceeded",
            })

        result["metrics"] = _metrics(result["steps"], started)
        result["final_outcome"] = ("Success"
                                   if result["metrics"]["completion_rate"] == 100.0
                                   else "Failed")
        try:
            result["device_events"] = device.events(limit=60)
        except DeviceError:
            pass
        return result
    finally:
        if "metrics" not in result:  # crash path: keep the record consistent
            result["metrics"] = _metrics(result.get("steps", []), started)
            result.setdefault("final_outcome", "Failed")
        try:
            artifacts.save_json(result, run_dir, "execution_log")
        except OSError as exc:  # disk full mid-run: the in-memory result survives
            log.warning("could not write execution_log.json: %s", exc)
            result["artifact_write_error"] = str(exc)
        try:
            device.close()
        except Exception:
            pass


# ---- one step -------------------------------------------------------------

def _run_step(device: DeviceClient, idx: int, instruction: str, run_dir: str,
              history: list[str], detector_mode: str, ocr_mode: str,
              planner_mode: str, verify_mode: str, self_heal: bool,
              settle_ms: int, say: Emit, say_agent: Callable[..., None],
              expected: str | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    rec: dict[str, Any] = {
        "index": idx, "instruction": instruction, "status": "failed",
        "expected": expected,
        "heals": [], "screenshots": {}, "timestamp": round(time.time(), 3),
    }
    tag = f"step_{idx:02d}"

    try:
        for sa in ["ui_perceiver", "ui_planner", "ui_executor", "ui_verifier", "ui_healer"]:
            say_agent(sa, "pending", "")
        
        # -- handle adb shell injections directly --
        if instruction.startswith("@ADB:"):
            cmd = instruction[5:].strip()
            say_agent("ui_executor", "running", f"shell: {cmd}")
            device.shell(cmd)
            device.wait_settled(settle_ms)
            say_agent("ui_executor", "done", "ADB command completed")
            rec["status"] = "success"
            return _finish(rec, t0)

        # -- perceive -------------------------------------------------------
        say_agent("ui_perceiver", "running", "capturing device screen...")
        before = device.screenshot()
        rec["screenshots"]["before"] = artifacts.save_png(before, run_dir, f"{tag}_before")
        elements, det_meta, ocr_meta = perceive(device, before, detector_mode, ocr_mode)
        rec["perception"] = {"detector": det_meta, "ocr": ocr_meta,
                             "element_count": len(elements)}
        som_img = draw_som(before, elements)
        rec["screenshots"]["som"] = artifacts.save_png(som_img, run_dir, f"{tag}_som")
        som_b64 = artifacts.png_b64(som_img)
        say_agent("ui_perceiver", "done", f"detected {len(elements)} elements")

        # -- plan (self-healing wraps grounding failures) -------------------
        say_agent("ui_planner", "running", "analyzing layout and planning action...")
        action: PlanAction | None = None
        try:
            action = plan_next(instruction, elements, history, planner_mode, som_b64)
            say_agent("ui_planner", "done", f"planned: {action.action}")
        except TargetNotFound as exc:
            say_agent("ui_planner", "failed", "target element not found")
            if not self_heal:
                rec["root_cause"] = f"element not found: {exc.target!r}"
                return _finish(rec, t0)
            say(f"step {idx}: element not found -> self-healing")
            say_agent("ui_healer", "running", "attempting to recover grounding...")
            action, elements = _heal_grounding(
                device, before, instruction, elements, det_meta["backend"],
                ocr_mode, som_b64, rec)
            if action is None:
                say_agent("ui_healer", "failed", "recovery failed")
                rec["root_cause"] = (f"element not found after healing: {exc.target!r}")
                return _finish(rec, t0)
            say_agent("ui_healer", "done", "recovered grounding successfully")

        rec["plan"] = action.model_dump()

        # -- execute --------------------------------------------------------
        say_agent("ui_executor", "running", f"executing {action.action} on device...")
        rec["executed"] = execute(device, action, elements)
        device.wait_settled(settle_ms)
        say_agent("ui_executor", "done", "action completed")

        # -- observe the outcome -------------------------------------------
        say_agent("ui_perceiver", "running", "capturing result screen...")
        after = device.screenshot()
        rec["screenshots"]["after"] = artifacts.save_png(after, run_dir, f"{tag}_after")
        rec["thumb_after_b64"] = artifacts.thumb_b64(after)
        els_after, _, _ = perceive(device, after, detector_mode, ocr_mode)
        say_agent("ui_perceiver", "done", "result captured")

        # -- verify ---------------------------------------------------------
        say_agent("ui_verifier", "running", "verifying outcome...")
        if verify_mode == "off":
            say_agent("ui_verifier", "done", "verification skipped")
            rec["status"] = "success"
            return _finish(rec, t0)
        vres = verify(device, before, after, action, instruction, els_after,
                      verify_mode, expected=expected)
        rec["verify"] = vres
        if vres["passed"]:
            say_agent("ui_verifier", "done", "verification passed")
            rec["status"] = "success"
            return _finish(rec, t0)
        say_agent("ui_verifier", "failed", "verification failed")

        # -- verification failed -> tier-4 re-plan once ---------------------
        if self_heal:
            say_agent("ui_healer", "running", "analyzing failure & replanning...")
            say(f"step {idx}: verification failed -> re-plan (tier 4)")
            failure = "; ".join(f"{c['name']}: {c['detail']}"
                                for c in vres["checks"] if not c["passed"])
            action2, ev = healer.tier4_replan(
                instruction, els_after, history, failure,
                exclude_element_id=action.target_element_id)
            rec["heals"].append(ev)
            if action2 is not None:
                # the retry must satisfy the ORIGINAL goal: without this a
                # last-resort click that merely changes pixels would "pass"
                if not action2.expected_state:
                    action2.expected_state = action.expected_state
                rec["plan_retry"] = action2.model_dump()
                say_agent("ui_healer", "done", "replanned successfully")
                
                say_agent("ui_executor", "running", f"executing {action2.action}...")
                rec["executed_retry"] = execute(device, action2, els_after)
                device.wait_settled(settle_ms)
                say_agent("ui_executor", "done", "retry completed")
                
                say_agent("ui_perceiver", "running", "capturing retry result...")
                after2 = device.screenshot()
                rec["screenshots"]["after_retry"] = artifacts.save_png(
                    after2, run_dir, f"{tag}_after_retry")
                rec["thumb_after_b64"] = artifacts.thumb_b64(after2)
                els_after2, _, _ = perceive(device, after2, detector_mode, ocr_mode)
                say_agent("ui_perceiver", "done", "retry result captured")
                
                say_agent("ui_verifier", "running", "verifying retry outcome...")
                vres2 = verify(device, after, after2, action2, instruction,
                               els_after2, verify_mode, expected=expected)
                rec["verify_retry"] = vres2
                if vres2["passed"]:
                    say_agent("ui_verifier", "done", "retry verification passed")
                    rec["status"] = "success"
                    return _finish(rec, t0)
                say_agent("ui_verifier", "failed", "retry verification failed")
            else:
                say_agent("ui_healer", "failed")
                
        rec["root_cause"] = _root_cause_from_verify(rec)
        return _finish(rec, t0)

    except DeviceError as exc:
        rec["root_cause"] = f"device gateway error: {exc}"
        return _finish(rec, t0)
    except Exception as exc:  # keep the run alive; the report shows the cause
        log.exception("step %s crashed", idx)
        rec["root_cause"] = f"internal error: {exc.__class__.__name__}: {exc}"
        return _finish(rec, t0)


def _heal_grounding(device: DeviceClient, before, instruction: str,
                    elements: list[dict[str, Any]], backend: str, ocr_mode: str,
                    som_b64: str, rec: dict[str, Any]):
    """Tiers 1-3 for 'target element not found'. Returns (action|None, elements)."""
    action, els1, ev1 = healer.tier1_redetect(device, before, backend, ocr_mode,
                                              instruction)
    rec["heals"].append(ev1)
    if action is not None and els1 is not None:
        return action, els1

    action, ev2 = healer.tier2_text_match(instruction, elements)
    rec["heals"].append(ev2)
    if action is not None:
        return action, elements

    action, ev3 = healer.tier3_vlm(instruction, som_b64, elements)
    rec["heals"].append(ev3)
    if action is not None:
        return action, elements
    return None, elements


# ---- helpers --------------------------------------------------------------

def _trigger_chaos(device: DeviceClient, chaos: str) -> dict[str, Any]:
    """Flip the UI mid-run to demonstrate self-healing (criterion 3)."""
    try:
        if chaos == "theme":
            device.set_theme("night")
            detail = "switched theme day -> night mid-run"
        else:
            device.set_layout("shifted")
            detail = "shifted layout mid-run"
        return {"type": chaos, "detail": detail, "ok": True}
    except DeviceError as exc:
        return {"type": chaos, "detail": f"chaos trigger unsupported: {exc}", "ok": False}


def _root_cause_from_verify(rec: dict[str, Any]) -> str:
    for key in ("verify_retry", "verify"):
        vres = rec.get(key)
        if vres:
            failed = [f"{c['name']} ({c['detail']})"
                      for c in vres["checks"] if not c["passed"]]
            if failed:
                return "verification failed: " + "; ".join(failed)
    return "verification failed"


def _finish(rec: dict[str, Any], t0: float) -> dict[str, Any]:
    rec["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return rec


def _metrics(steps: list[dict[str, Any]], started: float) -> dict[str, Any]:
    total = len(steps)
    succeeded = sum(1 for s in steps if s.get("status") == "success")
    failed = sum(1 for s in steps if s.get("status") == "failed")
    skipped = sum(1 for s in steps if s.get("status") == "skipped")
    heal_attempts = sum(len(s.get("heals", [])) for s in steps)
    heal_successes = sum(1 for s in steps
                         if s.get("status") == "success" and s.get("heals"))
    lat = [s["latency_ms"] for s in steps if s.get("latency_ms")]
    return {
        "total_steps": total,
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
        "completion_rate": round(100.0 * succeeded / total, 1) if total else 0.0,
        "heal_attempts": heal_attempts,
        "steps_saved_by_healing": heal_successes,
        "avg_step_latency_ms": round(sum(lat) / len(lat), 1) if lat else 0.0,
        "wall_time_s": round(time.time() - started, 1),
    }
