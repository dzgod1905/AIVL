"""Unit tests for the device gateway - simulator behavior and the adb parsing
helpers. No hardware, no server: everything runs in-process.

    cd automation-server
    python -m pytest tests -q
"""
from __future__ import annotations

from adb_device import (SAFE_TEXT_RE, _VHAL_VALUE_RE, _load_area_ids,
                        encode_input_text, parse_uiautomator_xml, repair_png)
from simulator import PALETTES, SimAAOS, TRACKS

# ---- simulator: layout <-> behavior consistency ----------------------------


def center(el):
    x, y, w, h = el["bbox"]
    return x + w // 2, y + h // 2


def find(sim, eid):
    return next(e for e in sim.elements() if e["id"] == eid)


def test_tab_navigation_switches_screens():
    sim = SimAAOS()
    for tab, screen in (("nav_climate", "climate"), ("nav_media", "media"),
                        ("nav_settings", "settings"), ("nav_nav", "nav"),
                        ("nav_home", "home")):
        res = sim.tap(*center(find(sim, tab)))
        assert res["hit"] == tab
        assert sim.screen == screen


def test_every_interactable_center_hits_itself():
    """Layout single-source-of-truth: tapping the CENTER of any interactable
    element must hit that element (render, oracle and hit-test cannot drift)."""
    sim = SimAAOS()
    for screen in ("home", "climate", "media", "settings", "nav"):
        sim.screen = screen
        for el in sim.elements():
            if el["type"] not in ("button", "toggle", "tab", "list_item", "input"):
                continue
            hit = sim.tap(*center(el))["hit"]
            assert hit == el["id"], f"{screen}: tapped {el['id']} got {hit}"
            sim.screen = screen  # tap may have navigated; restore


def test_ac_toggle_flips_vhal_and_ui_state():
    sim = SimAAOS()
    sim.screen = "climate"
    assert sim.vhal["HVAC_AC_ON"] is False
    sim.tap(*center(find(sim, "ac_toggle")))
    assert sim.vhal["HVAC_AC_ON"] is True
    assert find(sim, "ac_toggle")["state"] == "on"


def test_temp_buttons_clamp_at_bounds():
    sim = SimAAOS()
    sim.screen = "climate"
    for _ in range(40):
        sim.tap(*center(find(sim, "temp_left_down")))
    assert sim.vhal["HVAC_TEMPERATURE_SET:left"] == 16.0
    for _ in range(40):
        sim.tap(*center(find(sim, "temp_left_up")))
    assert sim.vhal["HVAC_TEMPERATURE_SET:left"] == 30.0


def test_vhal_inject_reflects_in_ui():
    sim = SimAAOS()
    res = sim.vhal_set("HVAC_TEMPERATURE_SET", 19.5, area="left")
    assert res["ok"]
    sim.screen = "climate"
    assert find(sim, "temp_left_value")["text"] == "19.5"


def test_vhal_inject_rejects_out_of_range():
    sim = SimAAOS()
    assert not sim.vhal_set("MEDIA_TRACK_INDEX", 99)["ok"]
    assert not sim.vhal_set("HVAC_TEMPERATURE_SET", 55, area="left")["ok"]
    assert not sim.vhal_set("HVAC_FAN_SPEED", "garbage")["ok"]
    assert not sim.vhal_set("NO_SUCH_PROP", 1)["ok"]
    # gateway must still render fine after rejected injections
    png, w, h = sim.screenshot()
    assert png.startswith(b"\x89PNG")
    assert (w, h) == (1280, 800)


def test_theme_and_layout_adaptability_hooks():
    sim = SimAAOS()
    assert sim.theme == "day"
    sim.set_theme("night")
    assert sim.theme == "night"
    day_tabs = None
    sim.set_layout("shifted")
    tabs = [e["id"] for e in sim.elements() if e["type"] == "tab"]
    sim.set_layout("default")
    day_tabs = [e["id"] for e in sim.elements() if e["type"] == "tab"]
    assert tabs == day_tabs[::-1]  # shifted layout reverses the nav bar
    assert not sim.set_layout("bogus")["ok"]


def test_reset_restores_defaults():
    sim = SimAAOS()
    sim.tap(*center(find(sim, "nav_climate")))
    sim.tap(*center(find(sim, "ac_toggle")))
    sim.set_theme("night")
    sim.reset()
    assert sim.screen == "home"
    assert sim.vhal["HVAC_AC_ON"] is False
    assert sim.theme == "day"


def test_media_track_selection_and_playback():
    sim = SimAAOS()
    sim.screen = "media"
    sim.tap(*center(find(sim, "track_2")))
    assert sim.vhal["MEDIA_TRACK_INDEX"] == 2
    assert sim.vhal["MEDIA_PLAYING"] is True
    assert TRACKS[2][0] in find(sim, "media_title")["text"]


def test_nav_input_flow():
    sim = SimAAOS()
    sim.screen = "nav"
    assert not sim.input_text("FPT Tower")["ok"]  # field not focused yet
    sim.tap(*center(find(sim, "nav_search_input")))
    assert sim.input_text("FPT Tower")["ok"]
    sim.tap(*center(find(sim, "nav_go")))
    assert sim.vhal["NAV_DESTINATION"] == "FPT Tower"
    assert any(e["id"] == "nav_route_banner" for e in sim.elements())


def test_render_both_themes_all_screens():
    sim = SimAAOS()
    for theme in PALETTES:
        sim.set_theme(theme)
        for screen in ("home", "climate", "media", "settings", "nav"):
            sim.screen = screen
            png, _, _ = sim.screenshot()
            assert png.startswith(b"\x89PNG"), f"{theme}/{screen}"


# ---- adb parsing helpers ---------------------------------------------------

_CANNED_XML = """junk-before-prolog<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout"
        bounds="[0,0][1080,2400]" clickable="false"/>
  <node index="1" text="Bluetooth" resource-id="com.android.settings:id/bt"
        class="android.widget.TextView" bounds="[100,300][500,380]"
        clickable="false"/>
  <node index="2" text="" resource-id="com.android.settings:id/bt_switch"
        class="android.widget.Switch" bounds="[900,300][1050,380]"
        clickable="true" checked="true"/>
  <node index="3" text="" resource-id="" class="android.widget.ImageView"
        bounds="[0,0][0,0]" clickable="true"/>
  <node index="4" text="" resource-id="" class="android.widget.Button"
        bounds="[-5,10][100,90]" clickable="true"/>
  <node index="5" text="Search" resource-id="search_box"
        class="android.widget.EditText" bounds="[50,100][900,200]"
        clickable="true"/>
</hierarchy>trailing-garbage"""


def test_parse_uiautomator_canned_dump():
    els = parse_uiautomator_xml(_CANNED_XML)
    by_id = {e["id"]: e for e in els}
    # unlabeled non-clickable container, zero-area and negative-origin nodes drop
    assert len(els) == 3
    assert by_id["com.android.settings:id/bt"]["type"] == "text"
    assert by_id["com.android.settings:id/bt"]["text"] == "Bluetooth"
    sw = by_id["com.android.settings:id/bt_switch"]
    assert sw["type"] == "toggle" and sw["state"] == "on"
    assert sw["bbox"] == [900, 300, 150, 80]
    assert by_id["search_box"]["type"] == "input"


def test_safe_text_regex():
    assert SAFE_TEXT_RE.match("FPT Tower 2024")
    assert SAFE_TEXT_RE.match("user@host.com /path_a-b (1)")
    assert not SAFE_TEXT_RE.match("Hà Nội")           # non-ASCII
    assert not SAFE_TEXT_RE.match("x; rm -rf ~")      # shell metacharacter
    assert not SAFE_TEXT_RE.match('say "hi"')         # quotes
    assert not SAFE_TEXT_RE.match("it's")             # single quote: never allowed
                                                      # (it would break the wrapping)


def test_encode_input_text_neutralizes_device_shell():
    """Allowed metacharacters ( ) # * [ ] are made inert to the device-side
    mksh by single-quote wrapping; spaces become %s for the input binary."""
    assert encode_input_text("call (mom)") == "'call%s(mom)'"
    assert encode_input_text("a * b") == "'a%s*%sb'"
    assert encode_input_text("#tag [x]") == "'#tag%s[x]'"


def test_vhal_value_regex_across_aaos_versions():
    assert _VHAL_VALUE_RE.search("floatValues: [22.0]").group(1) == "22.0"
    # empty typed lists are skipped until the populated field
    out = "int32Values: []  int64Values: []  floatValues: [19.5]"
    assert _VHAL_VALUE_RE.search(out).group(1) == "19.5"
    assert _VHAL_VALUE_RE.search("Value: TRUE").group(1) == "TRUE"
    assert _VHAL_VALUE_RE.search("Value: -3").group(1) == "-3"
    assert _VHAL_VALUE_RE.search("no value line here") is None


def test_vhal_area_ids_defaults_and_env_override(monkeypatch):
    monkeypatch.delenv("VHAL_AREA_IDS", raising=False)
    ids = _load_area_ids()
    assert (ids["left"], ids["right"], ids[None]) == (49, 68, 117)  # emulator masks
    monkeypatch.setenv("VHAL_AREA_IDS", "left:1,right:4,all:0")
    ids = _load_area_ids()
    assert (ids["left"], ids["right"], ids[None]) == (1, 4, 0)


def test_repair_png():
    magic = b"\x89PNG\r\n\x1a\n"
    assert repair_png(magic + b"data") == magic + b"data"
    mangled = magic.replace(b"\n", b"\r\n") + b"body"
    fixed = repair_png(mangled)
    assert fixed is not None and fixed.startswith(magic)
    assert repair_png(b"not a png") is None
