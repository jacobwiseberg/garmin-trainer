"""The coach tools end to end (presets, plans, check-ins, calendar) and the .ics format."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import API_KEY, TODAY, TZ, fixture, make_jwt
from garmin_trainer import coach, ics, presets, storage, tools
from garmin_trainer.storage import Store
from test_sync import history  # noqa: F401  (fixture)

NOW = datetime(2026, 11, 6, 6, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = Store.open_path(tmp_path / "trainer.db", secrets=lambda: (API_KEY,))
    monkeypatch.setattr(storage, "open_store", lambda: s)
    monkeypatch.setattr(storage, "data_dir", lambda *parts: (tmp_path.joinpath(*parts)).mkdir(
        parents=True, exist_ok=True) or tmp_path.joinpath(*parts))
    monkeypatch.setattr(presets, "user_presets_dir", lambda: None)
    yield s
    s.close()


def call(name, **args):
    handler = {n: h for n, _s, h, _e in tools.TOOLS}[name]
    return json.loads(handler(args, task_id="t1"))


# -- presets --------------------------------------------------------------------------------------

def test_set_preset_lists_then_switches(store):
    listing = call("coach_set_preset")
    assert listing["active"]["id"] == "physiologist" and len(listing["presets"]) == 4
    assert listing["voice"]["preset"] == "The Physiologist"
    out = call("coach_set_preset", preset_id="drill-sergeant")
    assert out["active"]["name"] == "The Drill Sergeant" and "example" in out["voice"]
    assert store.value(presets.ACTIVE_KEY) == "drill-sergeant"
    assert "Unknown preset 'yoda'" in call("coach_set_preset", preset_id="yoda")["error"]
    assert store.value(presets.ACTIVE_KEY) == "drill-sergeant"


# -- plans ----------------------------------------------------------------------------------------

def test_generate_plan_saves_weeks_goal_and_constraints(history, runtime, store):
    history.routes["/biometric-service/heartRateZones/v2"] = fixture("heart_rate_zones")
    out = call("coach_generate_plan", goal="Half marathon", target_date="2027-03-20", weeks=2, days_per_week=4,
               available_days=["sun", "mon", "wed", "fri", "sat"], start_time="06:30")
    assert out["preset"]["id"] == "physiologist" and out["goal"] == "Half marathon"
    assert [w["week"] for w in out["weeks"]] == [1, 2]
    first = out["weeks"][0]
    assert first["week_start"] == "2026-11-09"  # TODAY is a Friday: next Monday
    assert len(first["sessions"]) == 4 and all(s["start_time"] == "06:30" for s in first["sessions"])
    assert {date.fromisoformat(s["day"]).weekday() for s in first["sessions"]} <= {6, 0, 2, 4, 5}
    assert any(s.get("hr_low_bpm") for s in first["sessions"])  # zones from the user's Garmin settings
    assert store.goals()[0]["target_date"] == "2027-03-20"
    assert store.constraints()["available_days"] == ["sun", "mon", "wed", "fri", "sat"]
    assert "conservative default" in out["volume_basis"]
    # regenerating the same week supersedes it, and remembered constraints apply
    again = call("coach_generate_plan", goal="Half marathon")
    assert again["weeks"][0]["sessions"][0]["start_time"] == "06:30"
    assert len(store.goals()) == 1
    assert len(store.sessions_between(date(2026, 11, 9), date(2026, 11, 15))) == len(again["weeks"][0]["sessions"])


def test_plan_uses_synced_volume_and_sunday_weeks(history, runtime, store, settings):
    settings["week_starts_on"] = "sunday"
    call("garmin_sync_history", days=28)
    out = call("coach_generate_plan", sport="running")
    assert out["weeks"][0]["week_start"] == "2026-11-08"
    assert "conservative default" in out["volume_basis"]  # the fixture's 3 activities are 48 min/week
    for i in range(20):  # 20 one-hour sessions over the last 4 weeks: 300 min/week
        store.upsert_activity({"activityId": 900 + i, "startTimeLocal": f"{TODAY - timedelta(days=1 + i)} 07:00:00",
                               "duration": 3600})
    out = call("coach_generate_plan", sport="running")
    assert out["volume_basis"] == "recent 348.0 min/week from synced activities"
    assert out["weeks"][0]["target_minutes"] == 385  # +10% for the Physiologist


def test_plan_errors_save_nothing(history, runtime, store):
    assert "weeks must be" in call("coach_generate_plan", weeks=12)["error"]
    assert "Unknown weekday" in call("coach_generate_plan", available_days=["someday"])["error"]
    assert "Invalid date" in call("coach_generate_plan", start_date="soon")["error"]
    assert store.constraints() == {} and store.goals() == []


# -- check-in -------------------------------------------------------------------------------------

def plan_today(store, intensity="hard"):
    week = TODAY - timedelta(days=TODAY.weekday())
    store.create_plan(week, [storage.Session(TODAY, "Intervals", sport="running", intensity=intensity,
                                             duration_min=60, zone_low=4, zone_high=5)], preset_id="physiologist")
    return store.sessions_on(TODAY)[0]


def test_check_in_adapts_logs_and_is_idempotent(history, runtime, store):
    session = plan_today(store)
    out = call("coach_check_in")
    assert out["synced"]["days_stored"] >= 28
    readiness = out["readiness"]
    # the fixture's last night: HRV 41 vs ~50 (-18%) and resting HR 58 vs ~50 (+8): the fatigue pattern
    assert readiness["inputs"]["hrv_vs_baseline_pct"] < -15 and readiness["inputs"]["resting_hr_vs_baseline_bpm"] >= 7
    assert readiness["action"] == "swap" and readiness["rule_id"] == "fatigue-pattern"
    result = out["sessions"][0]
    assert result["action"] == "swapped" and result["after"]["intensity"] == "easy"
    assert result["after"]["duration_min"] == 45 and result["before"]["intensity"] == "hard"
    assert out["voice"]["example"].startswith("HRV 22% below baseline")
    assert "coach_export_calendar" in out["calendar"]
    stored = store.session(session["id"])
    assert stored["status"] == "swapped" and stored["uid"] == session["uid"]
    log = store.adaptations(session_id=session["id"])
    assert len(log) == 1 and log[0]["rule_id"] == "fatigue-pattern" and log[0]["before"]["intensity"] == "hard"

    again = call("coach_check_in", sync=False)
    assert again["sessions"][0]["already_checked_in"] and len(store.adaptations(session_id=session["id"])) == 1

    call("coach_set_preset", preset_id="drill-sergeant")
    rechecked = call("coach_check_in", sync=False, recheck=True)
    # re-judged from the original prescription, not the already swapped one
    assert rechecked["sessions"][0]["before"]["intensity"] == "hard"
    assert rechecked["preset"]["id"] == "drill-sergeant" and rechecked["readiness"]["action"] == "scale"
    assert store.session(session["id"])["intensity"] == "hard"  # scaled, the cap is "hard" for this preset
    assert len(store.adaptations(session_id=session["id"])) == 2


def test_check_in_without_a_session_or_network(history, runtime, store):
    import httpx
    history.routes["/usersummary-service/v2/dailysummaries"] = httpx.Response(503)
    out = call("coach_check_in")
    assert out["sessions"] == [] and "No session is planned" in out["note"]
    history.routes["/personalapitoken-service/personal-api/personal-api-key/token"] = httpx.Response(401)
    runtime.client()._tokens.clear()
    out = call("coach_check_in")
    assert "rejected" in out["sync_error"] and out["readiness"]["action"] in ("keep", "swap", "scale", "skip")


def test_rest_day_stays_a_rest_day(history, runtime, store):
    plan_today(store, intensity="rest")
    out = call("coach_check_in")
    assert out["sessions"][0]["action"] == "kept" and "Rest day" in out["sessions"][0]["why"]


# -- calendar -------------------------------------------------------------------------------------

def test_export_calendar_writes_an_idempotent_ics(history, runtime, store, tmp_path):
    plan_today(store)
    call("coach_check_in")
    out = call("coach_export_calendar", weeks=2)
    path = tmp_path / "calendar" / "garmin-trainer.ics"
    assert out["path"] == str(path) and out["events"] == 1
    first = path.read_bytes()
    assert first.startswith(b"BEGIN:VCALENDAR\r\n") and first.endswith(b"END:VCALENDAR\r\n")
    uid = store.sessions_on(TODAY)[0]["uid"]
    assert f"UID:{uid}".encode() in first and b"Status: swapped" in first
    call("coach_export_calendar", weeks=2)
    assert re.findall(rb"UID:.*", path.read_bytes()) == re.findall(rb"UID:.*", first)  # same events
    assert "weeks must be" in call("coach_export_calendar", weeks=0)["error"]
    assert not list(tmp_path.joinpath("calendar").glob("*.part"))


def test_calendar_and_tool_output_hold_no_secrets(history, runtime, store, tmp_path):
    plan_today(store)
    store.add_goal("race", f"note with {API_KEY}")
    outputs = [call("coach_set_preset"), call("coach_generate_plan", goal=f"key {API_KEY}"), call("coach_check_in"),
               call("coach_export_calendar")]
    token = make_jwt(history.clock.now + 86_400)
    text = json.dumps(outputs) + (tmp_path / "calendar" / "garmin-trainer.ics").read_text()
    assert API_KEY not in text and token not in text and "Bearer" not in text


# -- .ics format ----------------------------------------------------------------------------------

def session(**kw):
    base = {"id": 1, "uid": "abc@garmin-trainer", "day": "2026-11-09", "slot": 0, "title": "Easy run",
            "intensity": "easy", "duration_min": 40, "zone_low": 1, "zone_high": 2, "status": "planned",
            "updated_at": "2026-11-06T06:00:00+00:00"}
    return {**base, **kw}


def lines(text):
    return text.replace("\r\n ", "").split("\r\n")


def test_ics_all_day_and_timed_events():
    text = ics.calendar([session(), session(id=2, uid="def@garmin-trainer", day="2026-11-10", start_time="06:30",
                                            hr_low_bpm=120, hr_high_bpm=140)], tz=TZ, now=NOW)
    out = lines(text)
    assert out[:3] == ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{ics.PRODID}"]
    assert "DTSTART;VALUE=DATE:20261109" in out and "DTEND;VALUE=DATE:20261110" in out
    assert "DTSTART:20261110T053000Z" in out and "DTEND:20261110T061000Z" in out  # Madrid is UTC+1
    assert "SUMMARY:Easy run (easy\\, 40 min)" in out
    assert any(l.startswith("DESCRIPTION:") and "Heart-rate zones 1-2 (120-140 bpm)" in l for l in out)
    assert out.count("BEGIN:VEVENT") == out.count("END:VEVENT") == 2 and "DTSTAMP:20261106T060000Z" in out


def test_ics_sequence_grows_and_skips_cancel():
    before = lines(ics.calendar([session()], tz=TZ, now=NOW))
    after = lines(ics.calendar([session(status="skipped", updated_at="2026-11-07T06:00:00+00:00")], tz=TZ, now=NOW,
                               reasons={1: "HRV 15% below baseline"}))
    seq = [int(next(l for l in doc if l.startswith("SEQUENCE:")).split(":")[1]) for doc in (before, after)]
    assert seq[1] > seq[0]
    assert "STATUS:CANCELLED" in after and "STATUS:CONFIRMED" in before
    assert any("Status: skipped (HRV 15% below baseline)" in l for l in after)


def test_ics_escaping_and_folding():
    title = "Hills; 6x, 90s \\ steep" + " é" * 60
    text = ics.calendar([session(title=title, description="line one\nline two")], tz=TZ, now=NOW)
    for raw in text.split("\r\n"):
        assert len(raw.encode("utf-8")) <= 75
    joined = lines(text)
    summary_line = next(l for l in joined if l.startswith("SUMMARY:"))
    assert summary_line.startswith("SUMMARY:Hills\\; 6x\\, 90s \\\\ steep é")
    assert any("line one\\nline two" in l for l in joined)
    text.encode("utf-8").decode("utf-8")  # folding never split a character
