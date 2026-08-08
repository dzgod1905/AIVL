"""Report agent: aggregate a navigation run into the four required outputs.

Challenge #7 mandates exactly these deliverables; each maps to a section:
  1. Step-by-Step Execution Log  -> per-step cards (action, element, adb
                                    command, checks, timings) + execution_log.json
  2. Final Task Outcome          -> Success / Failed banner
  3. Visual State Capture        -> before / Set-of-Marks / after screenshots
                                    per step, embedded into the HTML
  4. Comprehensive Summary       -> metrics (completion rate, heals, latency),
                                    failed steps with root causes

report.html is fully self-contained (images inlined as base64) so it can be
opened anywhere - USB stick, projector laptop, attached to the submission.
"""
from __future__ import annotations

import base64
import html
import logging
import os
from typing import Any

from vision import artifacts, llm

log = logging.getLogger("vision.reporter")


def _safe_run_dir(nav: dict[str, Any]) -> str:
    """The nav result's artifacts_dir, but only if it really is a directory
    under ARTIFACTS_DIR - a partial/foreign nav JSON must not steer report
    writes into the worker's CWD or an arbitrary path."""
    candidate = str(nav.get("artifacts_dir") or "")
    if candidate:
        full = os.path.abspath(candidate)
        base = artifacts.base_dir()
        try:
            contained = os.path.commonpath([base, full]) == base
        except ValueError:
            contained = False
        if contained and os.path.isdir(full):
            return full
    return artifacts.new_run_dir(prefix="report")


def build_report(nav: dict[str, Any], use_llm_summary: bool = True) -> dict[str, Any]:
    """Write report.html + report.md into the run's artifacts dir.
    Returns {final_outcome, completion_rate, summary_text, failed_steps,
             report_html, report_md}."""
    
    # Delegate to suite builder if this is an array of results
    if nav.get("is_suite") and "results" in nav:
        return _build_suite_report(nav["results"], use_llm_summary)
        
    run_dir = _safe_run_dir(nav)
    metrics = nav.get("metrics", {})
    steps = nav.get("steps", [])
    failed = [
        {"step": s.get("index"), "instruction": s.get("instruction"),
         "root_cause": s.get("root_cause", "unknown")}
        for s in steps if s.get("status") == "failed"
    ]

    summary_text = _summary_text(nav, failed, use_llm_summary)

    md_path = os.path.join(run_dir, "report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(_markdown(nav, metrics, steps, failed, summary_text))
    html_path = os.path.join(run_dir, "report.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(_html(nav, metrics, steps, failed, summary_text))

    return {
        "final_outcome": nav.get("final_outcome", "Failed"),
        "completion_rate": metrics.get("completion_rate", 0.0),
        "summary_text": summary_text,
        "failed_steps": failed,
        "report_html": html_path,
        "report_md": md_path,
        "artifacts_dir": run_dir,
        # web builds /api/artifacts/<run_name>/report.html from this
        "run_name": os.path.basename(os.path.abspath(run_dir)),
        "metrics": metrics,
    }


def _build_suite_report(results: list[dict[str, Any]], use_llm_summary: bool) -> dict[str, Any]:
    if not results:
        return {"final_outcome": "Failed", "completion_rate": 0, "summary_text": "Empty suite", "failed_steps": []}
    
    # We will aggregate all steps into one mega-nav so that the existing _html and _markdown can render it.
    # To clearly separate test cases visually, we inject a "header" step at the start of each test case.
    mega_steps = []
    failed_steps = []
    total_metrics = {"total_steps": 0, "succeeded": 0, "failed": 0, "heal_attempts": 0, "steps_saved_by_healing": 0, "wall_time_s": 0.0, "latency_sum": 0}
    
    for idx, nav in enumerate(results):
        tc_title = nav.get("goal") or f"Test Case {idx+1}"
        mega_steps.append({
            "index": f"--- {tc_title} ---",
            "instruction": "",
            "status": "suite_header",
            "expected": "",
            "hidden": False
        })
        for step in nav.get("steps", []):
            if step.get("hidden"): continue
            s_copy = dict(step)
            s_copy["tc_index"] = idx + 1
            mega_steps.append(s_copy)
            if s_copy.get("status") == "failed":
                failed_steps.append({
                    "step": f"TC{idx+1} - {s_copy.get('index')}",
                    "instruction": s_copy.get("instruction"),
                    "root_cause": s_copy.get("root_cause", "unknown")
                })
                
        m = nav.get("metrics", {})
        total_metrics["total_steps"] += m.get("total_steps", 0)
        total_metrics["succeeded"] += m.get("succeeded", 0)
        total_metrics["failed"] += m.get("failed", 0)
        total_metrics["heal_attempts"] += m.get("heal_attempts", 0)
        total_metrics["steps_saved_by_healing"] += m.get("steps_saved_by_healing", 0)
        total_metrics["wall_time_s"] += m.get("wall_time_s", 0.0)
        total_metrics["latency_sum"] += (m.get("avg_step_latency_ms", 0) * m.get("total_steps", 0))

    if total_metrics["total_steps"] > 0:
        total_metrics["completion_rate"] = round((total_metrics["succeeded"] / total_metrics["total_steps"]) * 100, 1)
        total_metrics["avg_step_latency_ms"] = round(total_metrics["latency_sum"] / total_metrics["total_steps"], 1)
    
    mega_nav = {
        "goal": "Test Suite Execution",
        "final_outcome": "Success" if total_metrics.get("completion_rate") == 100 else "Failed",
        "metrics": total_metrics,
        "steps": mega_steps,
        "artifacts_dir": results[-1].get("artifacts_dir") if results else artifacts.new_run_dir(prefix="report")
    }

    return build_report(mega_nav, use_llm_summary)


# ---- executive summary -----------------------------------------------------

def _summary_text(nav: dict[str, Any], failed: list[dict[str, Any]],
                  use_llm: bool) -> str:
    m = nav.get("metrics", {})
    base = (
        f"Task: {nav.get('goal') or '(no goal)'}. "
        f"Outcome: {nav.get('final_outcome')}. "
        f"{m.get('succeeded', 0)}/{m.get('total_steps', 0)} steps succeeded "
        f"({m.get('completion_rate', 0)}% completion), "
        f"{m.get('heal_attempts', 0)} self-healing attempts "
        f"({m.get('steps_saved_by_healing', 0)} steps saved), "
        f"avg step latency {m.get('avg_step_latency_ms', 0)} ms."
    )
    if failed:
        base += " Failures: " + "; ".join(
            f"step {f['step']} ({f['root_cause']})" for f in failed)
    if use_llm and llm.available():
        try:
            reply, _ = llm.complete(
                "You write concise QA test-run summaries (2-4 sentences, keep "
                "the language of the test goal - Vietnamese stays Vietnamese).",
                "Summarize this automated UI test run for an engineer:\n" + base,
                max_tokens=300)
            if reply.strip():
                return reply.strip()
        except Exception as exc:
            log.info("llm summary failed -> template: %s", exc)
    return base


# ---- markdown --------------------------------------------------------------

def _markdown(nav, metrics, steps, failed, summary_text) -> str:
    lines = [
        "# Vision UI Navigation - Test Run Report",
        "",
        f"**Goal:** {nav.get('goal') or '(none)'}",
        f"**Final outcome:** {nav.get('final_outcome')}",
        f"**Completion rate:** {metrics.get('completion_rate', 0)}%  "
        f"({metrics.get('succeeded', 0)}/{metrics.get('total_steps', 0)} steps)",
        f"**Self-healing:** {metrics.get('heal_attempts', 0)} attempts, "
        f"{metrics.get('steps_saved_by_healing', 0)} steps saved",
        f"**Avg step latency:** {metrics.get('avg_step_latency_ms', 0)} ms   "
        f"**Wall time:** {metrics.get('wall_time_s', 0)} s",
        "",
        f"> {summary_text}",
        "",
    ]
    pres = nav.get("preconditions", [])
    if pres:
        lines += ["## Preconditions", ""]
        for p in pres:
            lines.append(f"- [{p.get('status')}] {p.get('text')} "
                         f"({p.get('detail')})")
        lines.append("")
    lines += [
        "## Execution log",
        "",
        "| # | Instruction | Expected | Action | Target | Verify | Heals | Status |",
        "|---|-------------|----------|--------|--------|--------|-------|--------|",
    ]
    for s in steps:
        if s.get("status") == "suite_header":
            lines += ["", f"### {s.get('index')}", ""]
            continue
        plan = s.get("plan") or {}
        target = (s.get("executed") or {}).get("target") or {}
        verify = s.get("verify_retry") or s.get("verify") or {}
        lines.append(
            f"| {s.get('index')} | {s.get('instruction', '')} "
            f"| {s.get('expected') or '-'} "
            f"| {plan.get('action', '-')} "
            f"| {target.get('text') or target.get('element_id', '-')} "
            f"| {verify.get('method', '-')} "
            f"| {len(s.get('heals', []))} "
            f"| {s.get('status')} |")
    if failed:
        lines += ["", "## Failed steps & root causes", ""]
        for f_ in failed:
            lines.append(f"- **Step {f_['step']}** - {f_['instruction']}: "
                         f"{f_['root_cause']}")
    if nav.get("chaos_events"):
        lines += ["", "## Adaptability events (chaos injected)", ""]
        for ev in nav["chaos_events"]:
            lines.append(f"- {ev.get('detail')}")
    lines += ["", f"Artifacts: `{nav.get('artifacts_dir')}`", ""]
    return "\n".join(lines)


# ---- html ------------------------------------------------------------------

_CSS = """
body{font-family:'Segoe UI',system-ui,sans-serif;margin:0;background:#f3f5f9;color:#1a1d21}
.wrap{max-width:1180px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:26px;margin:0 0 4px} .sub{color:#6b7280;margin-bottom:22px}
.cards{display:flex;gap:14px;flex-wrap:wrap;margin-bottom:26px}
.card{background:#fff;border-radius:14px;padding:16px 22px;box-shadow:0 1px 4px rgba(16,24,40,.08);min-width:150px}
.card .v{font-size:26px;font-weight:700} .card .k{color:#6b7280;font-size:13px}
.ok{color:#16a34a}.bad{color:#dc2626}.warn{color:#d97706}
.step{background:#fff;border-radius:14px;box-shadow:0 1px 4px rgba(16,24,40,.08);margin-bottom:18px;overflow:hidden}
.step-h{display:flex;align-items:center;gap:12px;padding:14px 18px;border-bottom:1px solid #eef1f6}
.badge{border-radius:999px;padding:3px 12px;font-size:12px;font-weight:700;color:#fff}
.b-ok{background:#16a34a}.b-bad{background:#dc2626}.b-skip{background:#9ca3af}
.step-body{padding:14px 18px}
.imgs{display:flex;gap:10px;flex-wrap:wrap;margin:10px 0}
.imgs figure{margin:0} .imgs img{width:300px;border-radius:8px;border:1px solid #e5e7eb;display:block}
.imgs figcaption{font-size:11px;color:#6b7280;text-align:center;margin-top:3px}
.kv{font-size:13px;color:#374151;line-height:1.55}
.kv b{color:#111827}
.check-ok{color:#16a34a}.check-bad{color:#dc2626}
.heal{background:#fff7ed;border:1px solid #fed7aa;border-radius:8px;padding:6px 10px;font-size:12.5px;margin:4px 0}
.chaos{background:#eff6ff;border:1px solid #bfdbfe;border-radius:10px;padding:10px 14px;margin-bottom:16px;font-size:14px}
.summary{background:#fff;border-left:5px solid #0b5fff;border-radius:10px;padding:14px 18px;margin-bottom:24px;font-size:14.5px}
code{background:#f1f5f9;border-radius:5px;padding:1px 6px;font-size:12.5px}
.footer{color:#9ca3af;font-size:12px;margin-top:30px}
"""


def _img_tag(path: str | None, caption: str) -> str:
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        return (f'<figure><img src="data:image/png;base64,{b64}" loading="lazy">'
                f"<figcaption>{html.escape(caption)}</figcaption></figure>")
    except OSError:
        return ""


def _html(nav, metrics, steps, failed, summary_text) -> str:
    outcome = nav.get("final_outcome", "Failed")
    ok = outcome == "Success"
    parts = [
        "<!doctype html><html><head><meta charset='utf-8'>",
        "<title>Vision UI Navigation Report</title>",
        f"<style>{_CSS}</style></head><body><div class='wrap'>",
        "<h1>Vision UI Navigation - Test Run Report</h1>",
        f"<div class='sub'>Goal: {html.escape(nav.get('goal') or '(none)')}"
        f" &middot; device: {html.escape(str((nav.get('device') or {}).get('backend', '?')))}"
        f" &middot; detector: {html.escape(str(nav.get('config_used', {}).get('detector')))}"
        "</div>",
        "<div class='cards'>",
        f"<div class='card'><div class='v {'ok' if ok else 'bad'}'>{outcome}</div>"
        "<div class='k'>Final Task Outcome</div></div>",
        f"<div class='card'><div class='v'>{metrics.get('completion_rate', 0)}%</div>"
        f"<div class='k'>Completion rate ({metrics.get('succeeded', 0)}/"
        f"{metrics.get('total_steps', 0)} steps)</div></div>",
        f"<div class='card'><div class='v warn'>{metrics.get('heal_attempts', 0)}</div>"
        f"<div class='k'>Self-healing attempts "
        f"({metrics.get('steps_saved_by_healing', 0)} steps saved)</div></div>",
        f"<div class='card'><div class='v'>{metrics.get('avg_step_latency_ms', 0)}"
        "<span style='font-size:14px'> ms</span></div>"
        "<div class='k'>Avg latency / step</div></div>",
        f"<div class='card'><div class='v'>{metrics.get('wall_time_s', 0)}"
        "<span style='font-size:14px'> s</span></div><div class='k'>Wall time</div></div>",
        "</div>",
        f"<div class='summary'>{html.escape(summary_text)}</div>",
    ]
    pres = nav.get("preconditions", [])
    if pres:
        parts.append("<h2>Preconditions</h2><div class='kv' style='margin-bottom:16px'>")
        icon = {"met": "&#10003;", "not_met": "&#10007;", "unverified": "&#9888;"}
        cls = {"met": "check-ok", "not_met": "check-bad", "unverified": ""}
        for p in pres:
            st = str(p.get("status"))
            parts.append(
                f"<div class='{cls.get(st, '')}'>{icon.get(st, '?')} "
                f"{html.escape(str(p.get('text')))} "
                f"<span style='color:var(--muted, #6b7280)'>"
                f"({html.escape(str(p.get('detail')))})</span></div>")
        parts.append("</div>")
    for ev in nav.get("chaos_events", []):
        parts.append(f"<div class='chaos'>&#9889; <b>Adaptability event:</b> "
                     f"{html.escape(str(ev.get('detail')))}</div>")

    parts.append("<h2>Step-by-step execution log</h2>")
    for s in steps:
        if s.get("status") == "suite_header":
            parts.append(f"<h3 style='margin-top:24px;border-bottom:2px solid #eef1f6;padding-bottom:8px;color:#111827'>{html.escape(str(s.get('index')))}</h3>")
            continue
        status = s.get("status")
        badge = {"success": ("b-ok", "SUCCESS"), "failed": ("b-bad", "FAILED"),
                 "skipped": ("b-skip", "SKIPPED")}.get(status, ("b-skip", str(status)))
        expected_tag = (f"<span style='color:#9ca3af;font-size:12.5px'>&rarr; "
                        f"{html.escape(str(s.get('expected')))}</span>"
                        if s.get("expected") else "")
        parts.append("<div class='step'><div class='step-h'>"
                     f"<span class='badge {badge[0]}'>{badge[1]}</span>"
                     f"<b>Step {s.get('index')}</b>"
                     f"<span>{html.escape(s.get('instruction', ''))}</span>"
                     f"{expected_tag}"
                     f"<span style='margin-left:auto;color:#9ca3af;font-size:12px'>"
                     f"{s.get('latency_ms', 0)} ms</span></div><div class='step-body'>")
        plan = s.get("plan")
        if plan:
            target = (s.get("executed") or {}).get("target") or {}
            cmds = (s.get("executed") or {}).get("commands", [])
            perception = s.get("perception", {})
            parts.append(
                "<div class='kv'>"
                f"<b>Plan:</b> {html.escape(plan.get('action', ''))} "
                f"(planner: {html.escape(str(plan.get('planner')))}, "
                f"confidence {plan.get('confidence')})<br>"
                + (f"<b>Thought:</b> {html.escape(str(plan.get('thought', '')))}<br>"
                   if plan.get("thought") else "")
                + (f"<b>Target:</b> [{target.get('element_id')}] "
                   f"{html.escape(str(target.get('text') or target.get('type') or ''))} "
                   f"@ {target.get('center')} (detected by "
                   f"{html.escape(str(target.get('source')))})<br>" if target else "")
                + (f"<b>Device commands:</b> <code>{'</code> <code>'.join(html.escape(c) for c in cmds)}</code><br>"
                   if cmds else "")
                + f"<b>Perception:</b> {perception.get('element_count', 0)} elements, "
                  f"detector {html.escape(str(perception.get('detector', {}).get('backend')))} "
                  f"({perception.get('detector', {}).get('latency_ms')} ms), "
                  f"ocr {html.escape(str(perception.get('ocr', {}).get('backend')))}"
                + "</div>")
        vres = s.get("verify_retry") or s.get("verify")
        if vres:
            checks = "".join(
                f"<div class='{'check-ok' if c['passed'] else 'check-bad'}'>"
                f"{'&#10003;' if c['passed'] else '&#10007;'} {html.escape(c['name'])}: "
                f"{html.escape(c['detail'])}</div>"
                for c in vres.get("checks", []))
            parts.append(f"<div class='kv' style='margin-top:8px'><b>Verification "
                         f"({html.escape(vres.get('method', ''))}):</b>{checks}</div>")
        for hv in s.get("heals", []):
            icon = "&#128994;" if hv.get("success") else "&#128308;"
            parts.append(f"<div class='heal'>{icon} <b>Self-healing tier "
                         f"{hv.get('tier')}</b> ({html.escape(hv.get('name', ''))}): "
                         f"{html.escape(hv.get('detail', ''))}</div>")
        if s.get("root_cause"):
            parts.append(f"<div class='kv' style='margin-top:8px'>"
                         f"<b class='check-bad'>Root cause:</b> "
                         f"{html.escape(s['root_cause'])}</div>")
        shots = s.get("screenshots", {})
        imgs = (_img_tag(shots.get("before"), "before")
                + _img_tag(shots.get("som"), "Set-of-Marks (what the agent saw)")
                + _img_tag(shots.get("after_retry") or shots.get("after"), "after"))
        if imgs:
            parts.append(f"<div class='imgs'>{imgs}</div>")
        parts.append("</div></div>")

    if failed:
        parts.append("<h2>Failed steps &amp; root causes</h2><ul>")
        for f_ in failed:
            parts.append(f"<li><b>Step {f_['step']}</b> - "
                         f"{html.escape(str(f_['instruction']))}: "
                         f"{html.escape(str(f_['root_cause']))}</li>")
        parts.append("</ul>")

    parts.append(f"<div class='footer'>Artifacts: {html.escape(nav.get('artifacts_dir', ''))}"
                 f" &middot; parser: {html.escape(str(nav.get('parser')))}"
                 f" &middot; config: {html.escape(str(nav.get('config_used')))}</div>")
    parts.append("</div></body></html>")
    return "".join(parts)
