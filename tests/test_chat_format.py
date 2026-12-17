"""Phone-friendly chat output: verdict-first summaries, one short line per session, no tables, and no
secrets in any of it."""

from __future__ import annotations

import json
import logging
import re
from datetime import date

import pytest

from conftest import API_KEY, TODAY, fixture
from garmin_trainer import chat, commands, presets, tools
from test_onboarding import store, use_key  # noqa: F401  (fixture)
from test_sync import history  # noqa: F401  (fixture)

# A comfortable line on a 360px phone in a chat bubble; user-entered text (goals) and URLs may exceed it.
PHONE_LINE = 64


def call(name, **args):
    return json.loads({n: h for n, _s, h, _e in tools.TOOLS}[name](args, task_id="t1"))


def _plan(history, runtime, store, **args):
    history.routes["/biometric-service/heartRateZones/v2"] = fixture("heart_rate_zones")
    presets.set_active(store, presets.load(), "injury-averse")
    return call("coach_generate_plan", **{"weeks": 2, "days_per_week": 3, "start_date": TODAY.isoformat(), **args})


# -- the formatter -------------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("2026-11-08", "Sun 8 Nov"), (date(2027, 2, 1), "Mon 1 Feb"), ("2026-12-31T23:00:00+00:00", "Thu 31 Dec"),
    ("garbage", "garbage"),
])
def test_short_day(value, expected):
    assert chat.short_day(value) == expected


def test_session_line():
    s = {"day": "2026-11-09", "title": "Intervals", "duration_min": 45, "zone_low": 4, "zone_high": 5,
         "status": "planned"}
    assert chat.session_line(s) == "Mon 9 Nov · Intervals · 45 min · Z4–5"
    assert chat.session_line({**s, "zone_high": 4, "status": "swapped"}, with_day=False) == "Intervals · 45 min · Z4 · swapped"
    assert chat.session_line({"day": "2026-11-09", "title": "Rest"}) == "Mon 9 Nov · Rest"


def test_metrics_line():
    line = chat.metrics_line({"hrv_vs_baseline_pct": -18.1, "resting_hr_vs_baseline_bpm": 8.0, "sleep_hours": 7.08,
                              "sleep_score": 82.0, "body_battery_wake": 78.0})
    assert line == "HRV −18% vs baseline · resting HR +8 bpm · sleep 7:05 h (82) · Body Battery 78 at wake"
    assert chat.metrics_line({"hrv_vs_baseline_pct": 0}) == "HRV ±0% vs baseline"
    assert chat.metrics_line({}) == "No readiness data for this day yet."


# -- tools lead with the bottom line --------------------------------------------------------------

def test_check_in_summary_comes_first_with_the_verdict(history, runtime, store):
    _plan(history, runtime, store)
    out = call("coach_check_in")  # syncs first, so the readiness inputs exist
    assert list(out)[0] == "summary"
    summary = out["summary"]
    assert re.match(r"^(Keep|Scale|Swap|Skip): ", summary["headline"])
    action = out["readiness"]["action"]
    assert summary["headline"].startswith(chat.ACTION_LABEL[action] + ": " + out["readiness"]["why"])
    assert summary["metrics"].startswith("HRV ")
    if out["sessions"]:
        assert len(summary["session"]) == len(out["sessions"])
        changed = [r for r in out["sessions"] if r.get("action") not in (None, "kept")]
        if changed:
            assert " → " in summary["session"][0]
    again = call("coach_check_in", sync=False)
    if again["sessions"]:
        assert "already checked in" in again["summary"]["session"][0]


def test_check_in_without_a_session(history, runtime, store):
    out = call("coach_check_in", sync=False)
    assert "session" not in out["summary"] and out["summary"]["headline"]


def test_plan_summary_lists_each_session_on_one_line(history, runtime, store):
    out = _plan(history, runtime, store)
    assert list(out)[0] == "summary" and len(out["summary"]) == 2
    first = out["summary"][0]
    assert re.match(r"^Week 1 from \w{3} \d{1,2} \w{3}: 3 sessions, \d+ min", first["headline"])
    assert len(first["sessions"]) == len(out["weeks"][0]["sessions"]) == 3
    for line in first["sessions"]:
        assert re.match(r"^\w{3} \d{1,2} \w{3} · .+ · \d+ min", line) and len(line) <= PHONE_LINE


def test_onboarding_tool_leads_with_a_checklist(runtime, store, monkeypatch):
    use_key(monkeypatch, runtime, None)
    out = call("coach_onboarding_status")
    assert list(out)[0] == "checklist"
    assert out["checklist"] == ["○ Garmin key: not set", "○ Coach", "○ Goal & week", "○ First sync"]


# -- /garmin output fits a phone ------------------------------------------------------------------

def test_command_lines_fit_a_phone(history, runtime, store):
    outputs = [commands.handle("status"), commands.handle("setup"), commands.handle("setup verify"),
               commands.handle("setup preset injury-averse"), commands.handle("setup days 3"),
               commands.handle("setup week sunday"), commands.handle("setup goal 10k"), commands.handle("setup sync"),
               commands.handle("help"), commands.SETUP_HELP]
    for text in outputs:
        for line in text.splitlines():
            if "http" in line or line.lstrip().startswith(("•", "✓", "○")) and "Goal" in line:
                continue  # a URL, or a line carrying the user's own goal
            assert len(line) <= 100, line  # the longest fixed line; most are far shorter
        assert not re.search(r"^\s*\|.*\|\s*$", text, re.M)  # no Markdown table rows
        assert "**" not in text  # plain text: a terminal or messaging app shows Markdown literally
    setup = commands.handle("setup")
    assert max(len(l) for l in setup.splitlines() if "http" not in l) <= PHONE_LINE
    coaches = outputs[2]  # after "setup verify": the coach list
    assert "Pick a coach:" in coaches
    assert max(len(l) for l in coaches.splitlines()) <= PHONE_LINE
    assert "  • The Physiologist\n    Evidence first.\n" in coaches


def test_status_has_no_unbreakable_config_path(runtime):
    out = commands.handle("status")
    assert "plugins.entries" not in out and "Daily context in chats: off\n(Settings > Plugins > garmin-trainer)" in out
    assert "GARMIN_PERSONAL_API_KEY" not in out


# -- secret hygiene of the new output -------------------------------------------------------------

def test_summaries_never_carry_the_key(history, runtime, store, caplog):
    caplog.set_level(logging.DEBUG)
    plan = _plan(history, runtime, store, goal=f"10k {API_KEY}")
    check = call("coach_check_in", sync=False)
    onboarding = call("coach_onboarding_status")
    for payload in (plan, check, onboarding):
        assert API_KEY not in json.dumps(payload, ensure_ascii=False)
    for text in (commands.handle("status"), commands.handle("setup")):
        assert API_KEY not in text
    assert API_KEY not in caplog.text


def test_skill_formatting_rules():
    from conftest import ROOT
    text = (ROOT / "skills" / "garmin" / "SKILL.md").read_text(encoding="utf-8")
    section = text[text.index("## Formatting replies"):]
    section = section[:section.index("\n## ", 5)]
    assert "verdict first" in section and "summary" in section and "no tables" in section.lower()
    assert "compact table" not in text  # the old instruction that produced wide tables on phones
