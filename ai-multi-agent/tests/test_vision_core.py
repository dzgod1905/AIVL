"""Unit tests for the vision core - pure functions, no servers, no device.

Covers the decision logic judges' scenarios depend on: Vietnamese parsing,
rule planning (state-aware toggles, value-seeking repeat math, grounding
failure), verification matching, OCR text attachment, Set-of-Marks ordering
and metrics. Run:

    cd ai-multi-agent
    python -m pytest tests -q
"""
from __future__ import annotations

import pytest

from vision import parser_nl
from vision.healer import tier2_text_match
from vision.navigator import _metrics
from vision.ocr import _assign_words, _from_oracle
from vision.planner import TargetNotFound, _plan_rules, norm
from vision.som import assign_marks, element_table
from vision.types import PlanAction, element
from vision.verifier import _signal_expectation, _text_visible

# ---- fixtures --------------------------------------------------------------


def climate_screen(ac_state: str = "off", temp_left: float = 22.0) -> list[dict]:
    """A minimal climate screen as the perception stack would emit it."""
    els = [
        element(0, "button", "-", [80, 200, 96, 96], 0.9, "oracle", key="temp_left_down"),
        element(0, "text", f"{temp_left:.1f}", [190, 200, 170, 96], 0.9, "oracle",
                key="temp_left_value", text_source="oracle"),
        element(0, "button", "+", [374, 200, 96, 96], 0.9, "oracle", key="temp_left_up"),
        element(0, "text", "Driver", [190, 310, 170, 36], 0.9, "oracle"),
        element(0, "button", "-", [790, 200, 96, 96], 0.9, "oracle", key="temp_right_down"),
        element(0, "text", "22.0", [900, 200, 170, 96], 0.9, "oracle",
                key="temp_right_value", text_source="oracle"),
        element(0, "button", "+", [1084, 200, 96, 96], 0.9, "oracle", key="temp_right_up"),
        element(0, "text", "Passenger", [900, 310, 170, 36], 0.9, "oracle"),
        element(0, "toggle", "AC", [520, 420, 150, 72], 0.9, "oracle",
                key="ac_toggle", state=ac_state),
        element(0, "tab", "Climate", [300, 722, 168, 66], 0.9, "oracle",
                key="nav_climate", state="selected"),
        element(0, "tab", "Settings", [1068, 722, 168, 66], 0.9, "oracle",
                key="nav_settings"),
    ]
    return assign_marks(els)


# ---- parser ----------------------------------------------------------------


def test_parser_splits_vietnamese_commas_and_connectors():
    doc = parser_nl.parse_test_case(
        "Mo Climate, bat AC, dat nhiet do ghe lai 20 do, sau do mo Settings, bat Bluetooth",
        mode="rules")
    texts = [s["instruction"] for s in doc["steps"]]
    assert texts == ["Mo Climate", "bat AC", "dat nhiet do ghe lai 20 do",
                     "mo Settings", "bat Bluetooth"]
    assert doc["parser"] == "rules"


def test_parser_keeps_quoted_values_intact():
    doc = parser_nl.parse_test_case('Nhap "Hanoi, Vietnam" vao o tim kiem', mode="rules")
    assert len(doc["steps"]) == 1
    assert "Hanoi, Vietnam" in doc["steps"][0]["instruction"]


def test_parser_numbered_list():
    doc = parser_nl.parse_test_case("1. Open Settings\n2. Enable Bluetooth", mode="rules")
    assert [s["instruction"] for s in doc["steps"]] == ["Open Settings", "Enable Bluetooth"]


def test_parser_structured_passthrough():
    doc = parser_nl.parse_test_case('{"goal": "g", "steps": [{"instruction": "tap X"}]}')
    assert doc["steps"][0]["instruction"] == "tap X"
    assert doc["parser"] == "passthrough"


def test_normalize_plan_handles_malformed_steps():
    doc = parser_nl.normalize_plan(
        {"goal": "g", "steps": ["tap X", {"instruction": "tap Y"}, {"bogus": 1}, ""]},
        "upstream")
    assert [s["instruction"] for s in doc["steps"]] == ["tap X", "tap Y"]


# ---- structured test cases (precondition / steps / expected per step) -------

_TC_STRUCTURED = """Test Case: TC_HVAC_001 - Bật điều hòa và đặt nhiệt độ
Precondition: Xe đang ở màn hình Home; AC đang tắt
Steps:
1. Mở màn hình Climate -> Màn hình Climate Control hiển thị
2. Bấm nút AC -> AC bật
3. Đặt nhiệt độ ghế lái 20 độ
   Kết quả mong đợi: Nhiệt độ hiển thị 20.0
Expected result: Hệ thống điều hòa hoạt động ở 20 độ"""


def test_parser_structured_sections_vn():
    doc = parser_nl.parse_test_case(_TC_STRUCTURED, mode="rules")
    assert "TC_HVAC_001" in doc["goal"]
    assert doc["preconditions"] == ["Xe đang ở màn hình Home", "AC đang tắt"]
    assert [s["instruction"] for s in doc["steps"]] == [
        "Mở màn hình Climate", "Bấm nút AC", "Đặt nhiệt độ ghế lái 20 độ"]
    assert doc["steps"][0]["expected"] == "Màn hình Climate Control hiển thị"
    assert doc["steps"][1]["expected"] == "AC bật"
    assert doc["steps"][2]["expected"] == "Nhiệt độ hiển thị 20.0"
    assert "điều hòa" in doc["expected_outcome"]


def test_parser_structured_sections_en_pipe():
    doc = parser_nl.parse_test_case(
        "Preconditions: device on Home screen\n"
        "Test steps:\n"
        "1. Open Settings | Settings screen is shown\n"
        "2. Enable Bluetooth | Bluetooth ON",
        mode="rules")
    assert doc["preconditions"] == ["device on Home screen"]
    assert doc["steps"][0]["expected"] == "Settings screen is shown"
    assert doc["steps"][1]["expected"] == "Bluetooth ON"


def test_parser_freeform_still_works_without_structure():
    doc = parser_nl.parse_test_case("Mo Climate, bat AC", mode="rules")
    assert [s["instruction"] for s in doc["steps"]] == ["Mo Climate", "bat AC"]
    assert all(s["expected"] is None for s in doc["steps"])
    assert doc["preconditions"] == []


def test_parser_excel_test_case():
    import base64
    import io
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "TC_HVAC_001"
    ws.append(["Title", "Bat dieu hoa"])
    ws.append(["Precondition", "Xe o man hinh Home; AC dang tat"])
    ws.append([])
    ws.append(["No", "Step", "Expected Result"])
    ws.append([1, "Mo man hinh Climate", "Man hinh Climate hien thi"])
    ws.append([2, "Bam nut AC", "AC bat"])
    buf = io.BytesIO()
    wb.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode()

    doc = parser_nl.parse_excel_test_case(b64, "tc.xlsx")
    assert doc is not None and doc["parser"] == "excel"
    assert doc["goal"] == "Bat dieu hoa"
    assert doc["preconditions"] == ["Xe o man hinh Home", "AC dang tat"]
    assert [s["instruction"] for s in doc["steps"]] == [
        "Mo man hinh Climate", "Bam nut AC"]
    assert doc["steps"][1]["expected"] == "AC bat"


def test_parser_excel_rejects_non_testcase():
    import base64
    import io
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.append(["id", "name", "amount"])
    wb.active.append([1, "Alpha", 100])
    buf = io.BytesIO()
    wb.save(buf)
    assert parser_nl.parse_excel_test_case(
        base64.b64encode(buf.getvalue()).decode(), "data.xlsx") is None


# ---- planner (rules engine) ------------------------------------------------


def test_norm_strips_vietnamese_diacritics():
    assert norm("Điều hòa") == "dieu hoa"
    assert norm("BẬT Bluetooth") == "bat bluetooth"


def test_toggle_off_to_on_clicks_with_expected_state():
    action = _plan_rules("bat AC", climate_screen(ac_state="off"))
    assert action.action == "CLICK"
    assert action.expected_state == "AC ON"
    target = next(e for e in climate_screen() if e.get("key") == "ac_toggle")
    assert action.target_element_id == target["element_id"]


def test_toggle_already_on_verifies_instead_of_clicking():
    action = _plan_rules("bat AC", climate_screen(ac_state="on"))
    assert action.action == "VERIFY"


def test_set_temperature_computes_repeat_from_current_value():
    action = _plan_rules("dat nhiet do ghe lai 20 do", climate_screen(temp_left=22.0))
    assert action.action == "CLICK"
    assert action.repeat == 4          # (22.0 - 20.0) / 0.5
    assert action.expected_state == "20.0"
    els = climate_screen()
    minus_left = next(e for e in els if e.get("key") == "temp_left_down")
    assert action.target_element_id == minus_left["element_id"]


def test_set_temperature_already_at_target_verifies():
    action = _plan_rules("dat nhiet do 22 do", climate_screen(temp_left=22.0))
    assert action.action == "VERIFY"


def test_open_screen_clicks_matching_tab():
    action = _plan_rules("mo Settings", climate_screen())
    els = climate_screen()
    tab = next(e for e in els if e.get("key") == "nav_settings")
    assert action.action == "CLICK"
    assert action.target_element_id == tab["element_id"]


def test_unknown_target_raises_target_not_found():
    with pytest.raises(TargetNotFound):
        _plan_rules("bat che do massage ghe", climate_screen())


def test_wait_parses_seconds():
    action = _plan_rules("cho 2 giay", climate_screen())
    assert action.action == "WAIT"
    assert action.value == "2000"


def test_wait_unit_suffix_and_clamp():
    assert _plan_rules("wait 3", climate_screen()).value == "3000"
    assert _plan_rules("sleep 500ms", climate_screen()).value == "500"
    # 90s = 90000ms clamps to the 30s guardrail
    assert _plan_rules("wait 90 s", climate_screen()).value == "30000"


def test_wait_verb_collisions_do_not_wait():
    """'Chọn' (choose) and 'Đổi' (change) collide with wait verbs after
    diacritic stripping - they must NEVER become no-op WAIT steps."""
    for phrase in ("Chọn bài số 2", "Đổi nhiệt độ ghế lái thành 24 độ",
                   "choose song 2"):
        try:
            action = _plan_rules(phrase, climate_screen())
            assert action.action != "WAIT", phrase
        except TargetNotFound:
            pass  # no matching element on this screen: honest, goes to healing


def test_substring_synonym_does_not_click_ac_for_media():
    """'Phát nhạc' contains 'ac' inside 'nhac'; must NOT ground to the AC
    toggle - TargetNotFound hands it to self-healing/navigation."""
    with pytest.raises(TargetNotFound):
        _plan_rules("Phát nhạc", climate_screen())


def test_accented_stopword_stripped_from_typed_text():
    from vision.planner import _INPUT_VERBS, _tail_after_verb
    assert _tail_after_verb("Nhập FPT Tower vào ô tìm kiếm", _INPUT_VERBS) == "FPT Tower"
    assert _tail_after_verb("Nhap FPT Tower vao o tim kiem", _INPUT_VERBS) == "FPT Tower"


def test_plan_action_clamps_repeat():
    with pytest.raises(Exception):
        PlanAction(action="CLICK", target_element_id=1, repeat=99)


# ---- verifier --------------------------------------------------------------


def test_text_visible_matches_label_plus_state():
    assert _text_visible("AC ON", climate_screen(ac_state="on"))
    assert not _text_visible("AC ON", climate_screen(ac_state="off"))


def test_text_visible_matches_numeric_value():
    assert _text_visible("20.0", climate_screen(temp_left=20.0))
    assert not _text_visible("19.5", climate_screen(temp_left=20.0))


def test_text_visible_word_level_no_substring_false_positive():
    # "on" must not match inside "Navigation"
    els = assign_marks([element(0, "tab", "Navigation", [0, 0, 100, 40], 0.9, "oracle")])
    assert not _text_visible("bluetooth on", els)


def test_signal_expectation_mappings():
    assert _signal_expectation("bat AC") == ("HVAC_AC_ON", True)
    assert _signal_expectation("tat Bluetooth") == ("BLUETOOTH_ENABLED", False)
    assert _signal_expectation("dat nhiet do ghe phu 19 do") == \
        ("HVAC_TEMPERATURE_SET:right", 19.0)
    assert _signal_expectation("mo Settings") is None  # conservative: no guess


def test_signal_expectation_relative_temp_is_not_absolute():
    """'Tăng nhiệt độ lên 2 độ' means +2 notches, not 'signal must equal 2.0'."""
    assert _signal_expectation("Tăng nhiệt độ lên 2 độ") is None
    assert _signal_expectation("giam nhiet do 1 do") is None


def test_signal_expectation_understands_state_phrases():
    """Expected results are STATE descriptions, not commands - both grammars
    must map to signals."""
    assert _signal_expectation("AC bật") == ("HVAC_AC_ON", True)
    assert _signal_expectation("AC ON") == ("HVAC_AC_ON", True)
    assert _signal_expectation("Bluetooth ON") == ("BLUETOOTH_ENABLED", True)
    assert _signal_expectation("Nhiệt độ hiển thị 20.0") == \
        ("HVAC_TEMPERATURE_SET:left", 20.0)


def test_verify_uses_testcase_expected():
    from vision.planner import _plan_rules
    from vision.verifier import verify

    els_on = climate_screen(ac_state="on")
    els_off = climate_screen(ac_state="off")
    action = _plan_rules("bat AC", els_off)
    # after screen shows AC on -> testcase expected "AC bật" passes
    res = verify(None, None, None, _no_diff(action), "bam nut AC",
                 els_on, mode="vision", expected="AC bật")
    names = {c["name"]: c["passed"] for c in res["checks"]}
    assert names.get("expected_result") is True
    # after screen still off -> the same expected fails the step
    res2 = verify(None, None, None, _no_diff(action), "bam nut AC",
                  els_off, mode="vision", expected="AC bật")
    assert res2["passed"] is False


def _no_diff(action):
    """VERIFY-shaped copy so verify() skips the pixel diff (no images here)."""
    clone = action.model_copy()
    clone.action = "VERIFY"
    clone.expected_state = None
    return clone


def test_check_precondition_states():
    from vision.verifier import check_precondition

    els = climate_screen(ac_state="off")
    met = check_precondition(None, "AC đang tắt", els)
    assert met["status"] == "met"          # label+state visible on screen
    unv = check_precondition(None, "Hệ thống HVAC hoạt động bình thường", els)
    assert unv["status"] == "unverified"   # ambient state: warn, do not fail


# ---- ocr text attachment ---------------------------------------------------


def test_assign_words_prefers_smallest_containing_element():
    card = element(0, "button", "", [0, 0, 400, 200], 0.9, "heuristic")
    label = element(1, "text", "", [150, 80, 100, 40], 0.9, "heuristic")
    els = [card, label]
    _assign_words(els, [{"text": "Hello", "conf": 0.9, "bbox": [180, 90, 40, 20]}])
    assert label["text"] == "Hello"
    assert card["text"] == ""


def test_from_oracle_uses_containment_not_just_iou():
    # detected text box hugs the glyphs; oracle box has padding -> IoU is low
    det = element(0, "text", "", [233, 230, 84, 35], 0.7, "heuristic")
    oracle = [{"id": "temp_left_value", "type": "text", "text": "22.0",
               "bbox": [190, 200, 170, 96]}]
    _from_oracle([det], oracle)
    assert det["text"] == "22.0"
    assert det["text_source"] == "oracle"


# ---- set-of-marks ----------------------------------------------------------


def test_assign_marks_reading_order_is_stable():
    a = element(0, "button", "B", [500, 100, 50, 50], 0.9, "oracle")
    b = element(0, "button", "A", [100, 100, 50, 50], 0.9, "oracle")
    c = element(0, "button", "C", [100, 500, 50, 50], 0.9, "oracle")
    ordered = assign_marks([a, b, c])
    assert [e["text"] for e in ordered] == ["A", "B", "C"]
    assert [e["element_id"] for e in ordered] == [0, 1, 2]


def test_element_table_lines():
    table = element_table(climate_screen())
    assert '"AC" state=off' in table
    assert "[0]" in table


# ---- self-healing ----------------------------------------------------------


def test_tier2_text_match_ignores_type_priors():
    els = assign_marks([element(0, "text", "Bluetooth", [10, 10, 100, 40], 0.9, "oracle")])
    action, event = tier2_text_match("bat bluetooth len", els)
    assert action is not None and action.action == "CLICK"
    assert event["success"]


def test_tier2_text_match_reports_failure():
    action, event = tier2_text_match("bat massage", climate_screen())
    assert action is None
    assert not event["success"]


# ---- metrics ---------------------------------------------------------------


def test_metrics_completion_rate_and_healing():
    steps = [
        {"status": "success", "latency_ms": 100, "heals": []},
        {"status": "success", "latency_ms": 300, "heals": [{"tier": 4}]},
        {"status": "failed", "latency_ms": 200, "heals": [{"tier": 1}, {"tier": 2}]},
        {"status": "skipped"},
    ]
    m = _metrics(steps, started=0.0)
    assert m["total_steps"] == 4
    assert m["succeeded"] == 2
    assert m["completion_rate"] == 50.0
    assert m["heal_attempts"] == 3
    assert m["steps_saved_by_healing"] == 1
    assert m["avg_step_latency_ms"] == 200.0
