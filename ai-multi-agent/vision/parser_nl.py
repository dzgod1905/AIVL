"""Parser agent: real-world test cases -> structured executable plan.

A production automotive test case has THREE parts, and this parser preserves
all of them:

    Title:        TC_HVAC_001 - Bat dieu hoa va dat nhiet do
    Precondition: Xe o man hinh Home; he thong HVAC hoat dong
    Steps:
      1. Mo man hinh Climate        -> Man hinh Climate hien thi
      2. Bam nut AC                 -> AC bat
      3. Dat nhiet do ghe lai 20 do -> Nhiet do hien thi 20.0

Output schema (what the navigator consumes):

    { goal, preconditions: [str],
      steps: [{id, instruction, expected: str|None}],
      expected_outcome, parser: llm|rules|excel|passthrough }

Accepted inputs:
  - sectioned text (VN or EN, accents optional): Precondition/Tien dieu kien,
    Steps/Cac buoc/Thuc hien, per-step expected inline ("->", "=>", "|",
    "Expected:", "KQ:", "Ket qua:") or on the following line
  - an Excel file (the format test teams actually keep test cases in):
    header row with step/expected/precondition-ish columns, one row per step
  - free-form prose ("Mo Climate, bat AC, ...") - the quick-demo fallback;
    steps then carry expected=None and verification relies on the planner's
    own expected_state + signal mapping
  - a JSON plan (re-run of a previous parse) passes through

Two engines: LLM (better at messy prose) when a key pool exists, deterministic
rules always. Grounding to concrete elements stays LATE (per-step, at
execution time, in the planner) - that is what survives UI changes.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import re
from typing import Any

from vision import llm
from vision.planner import norm

log = logging.getLogger("vision.parser_nl")

_SPLIT_PATTERN = re.compile(
    r"(?:\r?\n)+|;|(?:,?\s+(?:sau\s+đó|sau\s+do|rồi|roi|tiếp\s+theo|tiep\s+theo|then|and\s+then)\s+)",
    re.IGNORECASE,
)
_BULLET_PATTERN = re.compile(
    r"^\s*(?:[-*•]|\(?\d{1,2}[.):]|bước\s*\d+\s*[:.]?|buoc\s*\d+\s*[:.]?|step\s*\d+\s*[:.]?)\s*",
    re.IGNORECASE,
)

# ---- section headers (matched on accent-stripped, lowercased lines) --------
_SEC_PRECONDITION = re.compile(
    r"^(pre-?conditions?|tien dieu kien|dieu kien(?: tien quyet| dau vao)?)\s*[:.]?\s*(.*)$")
_SEC_STEPS = re.compile(
    r"^(steps?|test steps?|procedure|cac buoc|buoc thuc hien|thao tac|thuc hien)\s*[:.]?\s*$")
_SEC_EXPECTED_FINAL = re.compile(
    r"^(expected(?: results?)?|final expected|ket qua(?: mong doi)?(?: cuoi(?: cung)?)?)\s*[:.]?\s*(.*)$")
# the FINAL-outcome header when it appears INSIDE the steps section: must be
# explicitly "result/cuoi/final" so a bare per-step "Expected:" stays a
# per-step continuation
_SEC_FINAL_STRICT = re.compile(
    r"^(expected results?|final expected|ket qua cuoi(?: cung)?|"
    r"ket qua mong doi cuoi(?: cung)?)\s*[:.]?\s*(.*)$")
_SEC_TITLE = re.compile(
    r"^(title|ten|test ?case(?: id| name)?|tc[\s_-]*[a-z0-9_-]*)\s*[:.]\s*(.*)$")

# per-step "action -> expected" separators, searched on the RAW line so the
# expected text keeps its accents
_INLINE_EXPECTED = re.compile(
    r"\s*(?:->|=>|\||(?:expected|k(?:ế|e)t\s*qu(?:ả|a)(?:\s*mong\s*đ(?:ợ|o)i)?|kq)\s*:)\s*",
    re.IGNORECASE)
# a line that IS an expected continuation for the previous step
_EXPECTED_LINE = re.compile(
    r"^\s*(?:expected|k(?:ế|e)t\s*qu(?:ả|a)(?:\s*mong\s*đ(?:ợ|o)i)?|kq)\s*:\s*(.*)$",
    re.IGNORECASE)

_LLM_SYSTEM = """You are the Parser agent of an automotive UI test platform.
Turn a test case (Vietnamese or English; may contain Title, Precondition,
numbered Steps with per-step Expected results) into a structured plan. Each
step must be ONE physical interaction (one tap / toggle / text input / swipe /
verification) paired with ITS OWN expected result when the source gives one.
Keep the original language. Reply with ONLY a JSON object:
{"goal": "...", "preconditions": ["..."],
 "steps": [{"instruction": "...", "expected": "... or null"}],
 "expected_outcome": "..."}"""


def parse_test_case(text: str, mode: str = "auto") -> dict[str, Any]:
    """mode: auto (LLM if keys exist, else rules) | llm | rules."""
    text = (text or "").strip()
    if not text:
        return _empty("empty test case")

    # already-structured input (a re-run of a previous parse) passes through
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data.get("steps"), list):
                return _normalize(data, data.get("parser", "passthrough"))
        except json.JSONDecodeError:
            pass

    if mode in ("auto", "llm") and llm.available():
        try:
            reply, model = llm.complete(_LLM_SYSTEM, text, max_tokens=1600)
            data = llm.extract_json(reply)
            out = _normalize(data, "llm")
            if out["steps"]:
                out["model"] = model
                return out
        except Exception as exc:
            log.info("llm parse failed -> rules: %s", exc)
    if mode == "llm":
        log.warning("mode=llm but no usable LLM -> falling back to rules")

    structured = _structured_parse(text)
    if structured is not None:
        return structured
    return _rules_parse(text)


def parse_excel_test_suite(file_b64: str, filename: str = "") -> dict[str, Any] | None:
    """Parses a row-based Test Suite where each row is a Test Case."""
    try:
        from openpyxl import load_workbook
        import base64, io
        raw = base64.b64decode(file_b64)
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:
        log.info("excel test suite unreadable (%s): %s", filename, exc)
        return None

    title_keys = ("title", "ten", "test case", "tc name", "muc tieu", "goal")
    step_keys = ("step", "buoc", "thao tac", "action", "mo ta buoc", "test step")
    expected_keys = ("expected", "ket qua", "mong doi", "kq", "expected result")
    pre_keys = ("precondition", "tien dieu kien", "dieu kien")

    try:
        for ws in wb.worksheets:
            rows = [[("" if c is None else str(c)).strip() for c in r]
                    for r in ws.iter_rows(values_only=True)]
            header_idx = col_title = col_step = None
            col_expected = col_pre = None
            for i, row in enumerate(rows):
                normed = [norm(c) for c in row]
                for j, cell in enumerate(normed):
                    if any(k in cell for k in title_keys): col_title = j
                    elif any(k in cell for k in step_keys): col_step = j
                    elif any(k in cell for k in expected_keys): col_expected = j
                    elif any(k in cell for k in pre_keys): col_pre = j
                if col_title is not None and col_step is not None:
                    header_idx = i
                    break
            
            if header_idx is None:
                continue

            testcases = []
            for row in rows[header_idx + 1:]:
                title = row[col_title] if col_title < len(row) else ""
                if not title: continue
                
                steps_raw = row[col_step] if col_step < len(row) else ""
                expected_raw = (row[col_expected] if col_expected is not None and col_expected < len(row) else "") or ""
                pre_raw = (row[col_pre] if col_pre is not None and col_pre < len(row) else "") or ""

                preconditions = _split_preconditions(pre_raw) if pre_raw else []
                
                # split steps by newline and strip leading bullets (1., 2., etc.)
                step_lines = [_BULLET_PATTERN.sub("", s).strip() for s in steps_raw.split('\n') if s.strip()]
                expected_lines = [_BULLET_PATTERN.sub("", s).strip() for s in expected_raw.split('\n') if s.strip()]
                
                steps = []
                for idx, instr in enumerate(step_lines):
                    exp = expected_lines[idx] if idx < len(expected_lines) else ""
                    if not exp and _INLINE_EXPECTED.search(instr):
                        parts = _INLINE_EXPECTED.split(instr, maxsplit=1)
                        instr = parts[0].strip().rstrip(".")
                        exp = parts[1].strip() if len(parts) > 1 and parts[1].strip() else ""
                    if instr:
                        steps.append({"instruction": instr, "expected": exp or None})
                
                if steps:
                    tc = _normalize({"goal": title, "preconditions": preconditions, "steps": steps}, "excel")
                    testcases.append(tc)
            
            if testcases:
                return {"is_suite": True, "testcases": testcases}
        return None
    finally:
        wb.close()


def parse_excel_test_case(file_b64: str, filename: str = "") -> dict[str, Any] | None:
    """Excel test case -> plan. Finds a header row whose cells name a step
    column (Step/Buoc/Thao tac/Action) and optionally expected/precondition
    columns, then reads one step per row. Returns None when no test-case
    structure is recognizable (caller falls back to text parsing)."""
    try:
        from openpyxl import load_workbook
        raw = base64.b64decode(file_b64)
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:
        log.info("excel test case unreadable (%s): %s", filename, exc)
        return None

    step_keys = ("step", "buoc", "thao tac", "action", "mo ta buoc", "test step")
    expected_keys = ("expected", "ket qua", "mong doi", "kq", "expected result")
    pre_keys = ("precondition", "tien dieu kien", "dieu kien")
    title_keys = ("title", "ten", "test case", "tc name", "muc tieu", "goal")

    try:
        for ws in wb.worksheets:
            rows = [[("" if c is None else str(c)).strip() for c in r]
                    for r in ws.iter_rows(values_only=True)]
            header_idx = col_step = None
            col_expected = col_pre = None
            for i, row in enumerate(rows):
                normed = [norm(c) for c in row]
                for j, cell in enumerate(normed):
                    if any(k in cell for k in step_keys) and len(cell) < 30:
                        header_idx, col_step = i, j
                        break
                if header_idx is None:
                    continue
                for j, cell in enumerate(normed):
                    if any(k in cell for k in expected_keys):
                        col_expected = j
                    elif any(k in cell for k in pre_keys):
                        col_pre = j
                break
            if header_idx is None or col_step is None:
                continue

            goal = ws.title if ws.title.lower() not in ("sheet1", "sheet") else ""
            preconditions: list[str] = []
            # label:value rows ABOVE the header (Title / Precondition blocks)
            for row in rows[:header_idx]:
                cells = [c for c in row if c]
                if len(cells) >= 2:
                    label = norm(cells[0])
                    if any(k in label for k in pre_keys):
                        preconditions.extend(_split_preconditions(cells[1]))
                    elif any(k in label for k in title_keys):
                        goal = cells[1]

            steps: list[dict[str, Any]] = []
            for row in rows[header_idx + 1:]:
                instruction = row[col_step] if col_step < len(row) else ""
                if not instruction:
                    continue
                expected = (row[col_expected]
                            if col_expected is not None and col_expected < len(row)
                            else "") or None
                if col_pre is not None and col_pre < len(row) and row[col_pre]:
                    preconditions.extend(_split_preconditions(row[col_pre]))
                steps.append({"instruction": instruction, "expected": expected})
            if steps:
                return _normalize(
                    {"goal": goal or f"Test case ({filename})",
                     "preconditions": preconditions, "steps": steps}, "excel")
        return None
    finally:
        wb.close()


# ---- sectioned-text engine -------------------------------------------------

def _structured_parse(text: str) -> dict[str, Any] | None:
    """State machine over lines. Returns None when the text carries no
    test-case structure (no section headers, no per-step expected)."""
    lines = text.splitlines()
    goal = ""
    preconditions: list[str] = []
    steps: list[dict[str, Any]] = []
    expected_outcome = ""
    section = "none"          # none | pre | steps | final
    saw_structure = False

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        n = norm(line)

        m = _SEC_TITLE.match(n)
        if m and section == "none":
            # slice the RAW line at the same colon so the title keeps accents
            goal = raw_line.split(":", 1)[1].strip() if ":" in raw_line else line
            saw_structure = True
            continue
        m = _SEC_PRECONDITION.match(n)
        if m:
            section = "pre"
            saw_structure = True
            tail = raw_line.split(":", 1)[1].strip() if ":" in raw_line else ""
            if tail:
                preconditions.extend(_split_preconditions(tail))
            continue
        if _SEC_STEPS.match(n):
            section = "steps"
            saw_structure = True
            continue
        m = _SEC_EXPECTED_FINAL.match(n)
        if m and section in ("steps", "none", "pre"):
            # only treat as the FINAL-outcome section when it is a header, not
            # a per-step "Expected:" continuation (those live under a step)
            if section != "steps" or not steps:
                section = "final"
                tail = raw_line.split(":", 1)[1].strip() if ":" in raw_line else ""
                if tail:
                    expected_outcome = tail
                saw_structure = True
                continue

        if section == "pre":
            preconditions.extend(_split_preconditions(_BULLET_PATTERN.sub("", line)))
        elif section == "final":
            expected_outcome = (expected_outcome + " " + line).strip()
        elif section == "steps" or _BULLET_PATTERN.match(line):
            fm = _SEC_FINAL_STRICT.match(n)
            if fm:  # "Expected result:" inside steps = the final outcome
                section = "final"
                tail = raw_line.split(":", 1)[1].strip() if ":" in raw_line else ""
                expected_outcome = tail
                saw_structure = True
                continue
            em = _EXPECTED_LINE.match(line)
            if em and steps:
                steps[-1]["expected"] = em.group(1).strip() or None
                saw_structure = True
                continue
            if not _BULLET_PATTERN.match(line) and steps and section == "steps":
                # unlabelled continuation -> belongs to the previous instruction
                steps[-1]["instruction"] += " " + line
                continue
            cleaned = _BULLET_PATTERN.sub("", line).strip()
            if not cleaned:
                continue
            parts = _INLINE_EXPECTED.split(cleaned, maxsplit=1)
            instruction = parts[0].strip().rstrip(".")
            expected = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
            if expected is not None:
                saw_structure = True
            if instruction:
                steps.append({"instruction": instruction, "expected": expected})
            if section == "none":
                section = "steps"   # bullets without a Steps: header
        # section "none", non-bullet, non-header line: candidate title
        elif not goal:
            goal = line

    if not saw_structure or not steps:
        return None
    return _normalize({"goal": goal, "preconditions": preconditions,
                       "steps": steps, "expected_outcome": expected_outcome},
                      "rules")


def _split_preconditions(text: str) -> list[str]:
    return [p.strip() for p in re.split(r";|(?:\r?\n)", text) if p.strip()]


# ---- free-form fallback ----------------------------------------------------

def _rules_parse(text: str) -> dict[str, Any]:
    parts = [p.strip() for p in _SPLIT_PATTERN.split(text) if p and p.strip()]
    steps: list[str] = []
    for part in parts:
        cleaned = _BULLET_PATTERN.sub("", part).strip().rstrip(".")
        if cleaned:
            steps.extend(_split_comma_clauses(cleaned))
    return _normalize({"goal": text if len(text) <= 160 else text[:157] + "...",
                       "steps": [{"instruction": s} for s in steps]}, "rules")


def _split_comma_clauses(part: str) -> list[str]:
    """'Mo Climate, bat AC, dat nhiet do 22 do' -> three steps.

    A comma list is treated as separate commands only when every clause is
    short (imperative-sized); long comma-ed prose or quoted values like
    'Nhap "Hanoi, Vietnam"' stay intact."""
    if "," not in part or '"' in part or "'" in part:
        return [part]
    clauses = [c.strip() for c in part.split(",") if c.strip()]
    if len(clauses) >= 2 and all(len(c.split()) <= 8 for c in clauses):
        return clauses
    return [part]


# ---- normalization ---------------------------------------------------------

def normalize_plan(data: dict[str, Any], parser: str) -> dict[str, Any]:
    """Public sanitizer for already-parsed plans arriving as dicts (navigator
    re-normalizes upstream JSON: step entries may be strings or malformed)."""
    return _normalize(data, parser)


def _normalize(data: dict[str, Any], parser: str) -> dict[str, Any]:
    steps = []
    for i, s in enumerate(data.get("steps", [])):
        if isinstance(s, dict):
            instruction = str(s.get("instruction") or "").strip()
            expected = s.get("expected")
            expected = str(expected).strip() if expected else None
            if expected and expected.lower() in ("null", "none"):
                expected = None
        else:
            instruction, expected = str(s).strip(), None
        if instruction:
            instruction = _BULLET_PATTERN.sub("", instruction).strip()
            if expected:
                expected = _BULLET_PATTERN.sub("", expected).strip()
            if instruction:
                steps.append({"id": i + 1, "instruction": instruction,
                              "expected": expected})
    preconditions = [str(p).strip() for p in data.get("preconditions", [])
                     if str(p).strip()]
    return {
        "goal": str(data.get("goal", "")).strip(),
        "preconditions": preconditions,
        "steps": steps,
        "expected_outcome": str(data.get("expected_outcome", "") or "").strip(),
        "parser": parser,
    }


def _empty(error: str) -> dict[str, Any]:
    return {"goal": "", "preconditions": [], "steps": [],
            "expected_outcome": "", "parser": "rules", "error": error}
