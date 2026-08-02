"""Test Case Reader unit (category: parser). Reads test cases out of an Excel sheet.

When the user uploads a file the chat base64-encodes the .xlsx into the run input
(input["file_b64"]); this unit decodes it and reads it. Deterministic code tool ->
ALWAYS_DONE = True (done on the first attempt).

It reads ONE sheet as a test-case table. The user maps three columns (precondition
/ test step / expected result), says where the data starts, and gives a regex per
field to split a cell into smaller steps. Each data row is written to the DB as
three linked rows - pre_condition, test_step and test_case (see shared/db.py,
docs/database.md) - and echoed in the output:

    { file, source, sheet, case_count, saved,
      cases: [ { row_index, raw,
                 precondition: { raw, steps: [...] },
                 test_step:    { raw, steps: [...], expected_raw, expected: [...] },
                 ids: { case_id, pre_condition_id, test_step_id } }, ... ] }

`raw` is a snapshot of the whole source row (every non-empty cell joined with
" | "); it is never split - the three fields are read from their own columns.
`test_step.ids.test_step_id` is the handle a later step uses to record the ACTUAL
result of running the case (db.set_test_step_result). Saving is not optional: a
run always writes its rows.

Config params (declared in SPEC["params"], rendered generically by the builder):
  - take_input_from: source of the file. "session" = the file uploaded in the
    chat. The orchestrator engine reads this to decide whether to feed the run's
    session file into this step's input.
  - sheet: which sheet to read. Empty reads the FIRST sheet.
  - col_precondition / col_test_step / col_expected: which column holds each
    field. Either an Excel column letter ("B") or a header name ("Pre-condition"),
    matched case-insensitively against the header row.
  - start_row: first DATA row (a row number, e.g. 2). The three columns already
    say WHICH cells to read, so only the starting row is left to configure; the
    row directly above it is the header row used to resolve column names.
  - regex_precondition / regex_test_step / regex_expected: how to split that cell
    into smaller steps. Defaults to NUMBERED_SPLIT ("1." / "2)" at the start of a
    line, plus line breaks); clear the field to split on line breaks only. The
    marker is kept, so a step written "1. do something" is stored with its number.

Subclassing: override `extract_cases` for a different table shape, `split_field`
for different splitting rules, `pick_sheet` for a different sheet choice.
"""
from __future__ import annotations

import base64
import binascii
import datetime as _dt
import io
import re
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string

from shared import config as cfg
from shared import db
from node.base import BaseNode


class _ExcelError(Exception):
    """A config/user error to surface verbatim (bad sheet name, range or regex)."""


# Default split pattern for the three test-case fields: cut at a "1." / "2)" style
# number that STARTS a line, and at every line break. Covers both a numbered list
# and a plain one-step-per-line cell; a cell with no numbering still splits by
# line, and text like "Buoc 1: mo app" is left alone (no '.' or ')' after the
# digits). Numbers written mid-line ("1. do X 2. do Y") are NOT split - use
# r"\s*\d+[.)]\s+|\r?\n" for that, at the cost of splitting "Step 1. do X" too.
# The number is NOT consumed: the cut is made before it, so the stored step keeps
# the numbering exactly as typed ("1. do something").
NUMBERED_SPLIT = r"(?m)^\s*\d+[.)]\s*|\r?\n"


class TestCaseReaderNode(BaseNode):
    NAME = "testcase_reader"

    # Self-describing catalog entry (see docs/adding-a-tool.md). id MUST equal
    # NAME. `params` = user-configurable settings. Each descriptor is rendered
    # generically by the builder (no per-tool UI code): the tool reads the value
    # from payload["config"][key], falling back to `default`.
    SPEC = {
        "id": NAME,
        "name": "Test Case Reader (Excel)",
        "category": "parser",
        "description": "Read test cases from an Excel sheet: map the precondition / test step / expected columns, split each cell into steps and save them to the database.",
        "outputSchema": {"type": "object", "additionalProperties": True},
        "params": [
            {
                "key": "take_input_from",
                "label": "Take input from",
                "type": "enum",
                "options": ["session"],
                "default": "session",
                "required": True,
                "description": "Where the Excel file comes from. 'session' = the file uploaded in the chat.",
            },
            {
                "key": "sheet",
                "label": "Sheet name",
                "type": "string",
                "default": "",
                "required": True,
                "placeholder": "empty = the first sheet",
                "description": "Which sheet to read. Empty reads the first sheet. Errors if the named sheet is missing.",
            },
            {
                "key": "col_precondition",
                "label": "Precondition column",
                "type": "string",
                "default": "",
                "required": True,
                "placeholder": "B  or  Pre-condition",
                "description": "Excel column letter, or a header name from the header row.",
            },
            {
                "key": "col_test_step",
                "label": "Test step column",
                "type": "string",
                "default": "",
                "required": True,
                "placeholder": "C  or  Test Step",
                "description": "Excel column letter, or a header name from the header row.",
            },
            {
                "key": "col_expected",
                "label": "Expected result column",
                "type": "string",
                "default": "",
                "required": True,
                "placeholder": "D  or  Expected Result",
                "description": "Excel column letter, or a header name from the header row.",
            },
            {
                "key": "start_row",
                "label": "Row",
                "type": "number",
                "default": 2,
                "required": True,
                "placeholder": "2",
                "description": "First DATA row. The three columns above say WHICH cells to read; this says where reading starts. The row directly above it is the header row used to resolve column names.",
            },
            {
                "key": "regex_precondition",
                "label": "Precondition split regex",
                "type": "string",
                "default": NUMBERED_SPLIT,
                "required": True,
                "placeholder": NUMBERED_SPLIT,
                "description": r"How to split the precondition cell into smaller steps. Default cuts at '1.' / '2)' starting a line, and at line breaks; the numbering itself is KEPT at the head of the step. Clear the field to split on line breaks only.",
            },
            {
                "key": "regex_test_step",
                "label": "Test step split regex",
                "type": "string",
                "default": NUMBERED_SPLIT,
                "required": True,
                "placeholder": NUMBERED_SPLIT,
                "description": r"How to split the test step cell into smaller steps. Default cuts at '1.' / '2)' starting a line, and at line breaks; the numbering itself is KEPT at the head of the step. Clear the field to split on line breaks only.",
            },
            {
                "key": "regex_expected",
                "label": "Expected split regex",
                "type": "string",
                "default": NUMBERED_SPLIT,
                "required": True,
                "placeholder": NUMBERED_SPLIT,
                "description": r"How to split the expected result cell. Fragment N pairs with test step N. Default cuts at '1.' / '2)' starting a line, and at line breaks; the numbering itself is KEPT at the head of the fragment.",
            },
        ],
    }

    # Deterministic code tool: no re-ask simulation.
    ALWAYS_DONE = True

    # ---- reading -----------------------------------------------------------

    def decode_upload(self, b64: str) -> bytes:
        """base64 -> bytes with the size guard. Raises _ExcelError on refusal.

        Rejects oversized uploads BEFORE decoding/parsing (zip-bomb / OOM guard);
        base64 inflates ~4/3, so the encoded length is pre-checked too.
        """
        if len(b64) > cfg.MAX_XLSX_BYTES * 4 // 3 + 4:
            raise _ExcelError(f"file too large: exceeds {cfg.MAX_XLSX_BYTES} bytes")
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise _ExcelError(f"invalid base64: {exc}") from exc
        if len(raw) > cfg.MAX_XLSX_BYTES:
            raise _ExcelError(f"file too large: {len(raw)} bytes > {cfg.MAX_XLSX_BYTES}")
        return raw

    # ---- test case extraction ----------------------------------------------

    @staticmethod
    def as_text(v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
            return v.isoformat()
        return str(v).strip()

    @staticmethod
    def resolve_column(value: str, header_map: dict[str, int], field: str) -> int | None:
        """Config value -> 1-based column index. Empty value -> None (field unused).

        A value of 1-3 letters is read as an Excel column letter; anything else is
        looked up in the header row (case-insensitive, trimmed). Letters win, so a
        header literally named e.g. "ID" must be addressed by its letter.
        """
        v = (value or "").strip()
        if not v:
            return None
        if re.fullmatch(r"[A-Za-z]{1,3}", v):
            try:
                return column_index_from_string(v.upper())
            except ValueError:
                pass
        idx = header_map.get(v.lower())
        if idx is None:
            known = ", ".join(sorted(header_map)) or "(no header row)"
            raise _ExcelError(f"{field}: column {v!r} not found; headers: {known}")
        return idx

    @staticmethod
    def cut_before(text: str, pattern: str) -> list[str]:
        """Cut `text` at every match of `pattern`, KEEPING the matched marker.

        re.split throws the separator away, so "1. do X" would be stored as
        "do X" and the numbering the user typed in Excel would be lost. Here the
        cut happens right BEFORE each match, so the marker opens the fragment it
        introduces: "1. do X\\n2. do Y" -> ["1. do X", "2. do Y"]. A match that is
        only whitespace (a bare line break) opens nothing and its fragment is
        dropped by the caller's strip.
        """
        starts = [m.start() for m in re.finditer(pattern, text, flags=re.M)]
        bounds = [0, *starts, len(text)]
        return [text[a:b] for a, b in zip(bounds, bounds[1:])]

    @classmethod
    def split_field(cls, text: str, pattern: str) -> list[str]:
        """Split one cell into fragments. Empty pattern -> split on line breaks.

        The pattern marks where a fragment STARTS: the cut is made just before
        each match and the matched text stays at the head of its fragment, so
        "1." / "2)" numbering is preserved exactly as written in the sheet (see
        cut_before). Blank fragments are dropped and every fragment is stripped.
        """
        text = (text or "").strip()
        if not text:
            return []
        if not pattern:
            parts: list[Any] = re.split(r"\r?\n", text)
        else:
            try:
                parts = cls.cut_before(text, pattern)
            except re.error as exc:
                raise _ExcelError(f"invalid regex {pattern!r}: {exc}") from exc
        return [str(p).strip() for p in parts if p is not None and str(p).strip()]

    def extract_cases(self, ws: Any, conf: dict[str, Any]) -> list[dict[str, Any]]:
        """Read the sheet as a test-case table -> one dict per data row."""
        raw_row = self.param(conf, "start_row", 2)
        try:
            start_row = int(str(raw_row).strip())
        except (TypeError, ValueError) as exc:
            raise _ExcelError(f"invalid row {raw_row!r}: must be a row number") from exc
        if start_row < 1:
            raise _ExcelError(f"invalid row {raw_row!r}: must be 1 or greater")

        header_row = start_row - 1 if start_row > 1 else None
        rows_iter = ws.iter_rows(min_row=header_row or start_row, values_only=True)

        header_map: dict[str, int] = {}
        if header_row is not None:
            head = next(rows_iter, None) or ()
            for i, h in enumerate(head):
                name = self.as_text(h).lower()
                if name and name not in header_map:
                    header_map[name] = i + 1

        cols = {
            field: self.resolve_column(str(self.param(conf, f"col_{field}", "") or ""),
                                       header_map, f"col_{field}")
            for field in ("precondition", "test_step", "expected")
        }
        if cols["test_step"] is None:
            raise _ExcelError("col_test_step must name a column")

        rx = {f: str(self.param(conf, f"regex_{f}", "") or "")
              for f in ("precondition", "test_step", "expected")}

        def at(row: tuple, idx: int | None) -> str:
            if idx is None or idx > len(row):
                return ""
            return self.as_text(row[idx - 1])

        cases: list[dict[str, Any]] = []
        for offset, row in enumerate(rows_iter):
            if row is None:
                continue
            row_index = start_row + offset
            pre_raw = at(row, cols["precondition"])
            step_raw = at(row, cols["test_step"])
            exp_raw = at(row, cols["expected"])
            if not (pre_raw or step_raw or exp_raw):
                continue  # blank / trailing row

            # test_case.raw is a snapshot of the whole source row, never split.
            case_raw = " | ".join(c for c in (self.as_text(v) for v in row) if c)

            cases.append({
                "row_index": row_index,
                "raw": case_raw,
                "precondition": {
                    "raw": pre_raw,
                    "steps": self.split_field(pre_raw, rx["precondition"]),
                },
                "test_step": {
                    "raw": step_raw,
                    "steps": self.split_field(step_raw, rx["test_step"]),
                    "expected_raw": exp_raw,
                    "expected": self.split_field(exp_raw, rx["expected"]),
                },
            })
        return cases

    def pick_sheet(self, wb: Any, sheet: str) -> Any:
        sheet = (sheet or "").strip()
        if not sheet:
            return wb[wb.sheetnames[0]]
        if sheet not in wb.sheetnames:
            raise _ExcelError(
                f"sheet {sheet!r} not found; available: {', '.join(wb.sheetnames)}"
            )
        return wb[sheet]

    def build_test_cases(self, name: str, b64: str | None, conf: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "file": name, "source": "upload",
            "sheet": None, "case_count": 0, "saved": False, "cases": [],
        }
        if not b64:
            out["source"] = "error"
            out["error"] = "no file uploaded: this tool needs an Excel file"
            return out

        try:
            raw = self.decode_upload(b64)
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            try:
                ws = self.pick_sheet(wb, str(self.param(conf, "sheet", "") or ""))
                out["sheet"] = ws.title
                cases = self.extract_cases(ws, conf)
            finally:
                wb.close()
        except _ExcelError as exc:  # bad config / bad file -> surface to the user
            out["source"] = "error"
            out["error"] = str(exc)
            return out
        except Exception as exc:  # not an xlsx / corrupt
            out["source"] = "error"
            out["error"] = f"cannot read excel: {exc}"
            return out

        out["cases"] = cases
        out["case_count"] = len(cases)

        try:
            ids = db.save_test_cases(
                cases,
                run_id=self.meta.get("run_id"),
                step_key=self.meta.get("step_key"),
                step_id=self.meta.get("step_id"),
                workflow_id=self.meta.get("workflow_id"),
                source_file=name,
                sheet=out["sheet"],
            )
            for case, got in zip(cases, ids):
                case["ids"] = got
            out["saved"] = True
        except Exception as exc:  # DB down / bad URL -> keep the parsed result
            out["error"] = f"db write failed: {exc}"
        return out

    # ---- output ------------------------------------------------------------

    def build_output(
        self, input_obj: dict[str, Any], conf: dict[str, Any], attempt: int
    ) -> dict[str, Any]:
        name = input_obj.get("file") or "cases.xlsx"
        return self.build_test_cases(name, input_obj.get("file_b64"), conf)
