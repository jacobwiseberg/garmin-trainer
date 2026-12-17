"""Readiness rules (preset thresholds against the user's own baseline) and the weekly planner."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from conftest import TODAY
from garmin_trainer import planner, presets, readiness
from garmin_trainer.planner import PlanError, PlanRequest
from garmin_trainer.storage import Store

CATALOG = presets.load(user_dir=False)
PHYSIO, DRILL, MED, INJURY = (CATALOG.get(i) for i in
                              ("physiologist", "drill-sergeant", "minimum-effective-dose", "injury-averse"))


def day(**values):
    return values


def judge(preset, *history):
    return readiness.evaluate(preset, list(history))


# -- inputs from the local history ----------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    s = Store.open_path(tmp_path / "t.db")
    yield s
    s.close()


def fill(store, *, hrv_today, rhr_today, days=28, **today):
    for i in range(1, days + 1):
        store.upsert_daily(TODAY - timedelta(days=i), hrv_ms=50 + (i % 3) - 1, resting_hr_bpm=50, sleep_hours=7.5)
    store.upsert_daily(TODAY, hrv_ms=hrv_today, resting_hr_bpm=rhr_today, complete=False, **today)


def test_inputs_compare_today_with_the_days_before(store):
    fill(store, hrv_today=40, rhr_today=56, sleep_hours=5.5, body_battery_wake=35, hrv_status="unbalanced")
    history = readiness.inputs_from_store(store, TODAY)
    assert len(history) == readiness.LOOKBACK_DAYS and history[-1]["day"] == TODAY.isoformat()
    today = history[-1]
    assert today["hrv_baseline_ms"] == pytest.approx(50, abs=0.1)
    assert today["hrv_vs_baseline_pct"] == pytest.approx(-20, abs=0.3)
    assert today["resting_hr_vs_baseline_bpm"] == 6
    assert (today["sleep_hours"], today["body_battery_wake"], today["hrv_status"]) == (5.5, 35, "UNBALANCED")
    assert history[-2]["sleep_hours"] == 7.5


def test_no_baseline_without_enough_history(store):
    fill(store, hrv_today=40, rhr_today=56, days=4)
    today = readiness.inputs_from_store(store, TODAY)[-1]
    assert "hrv_vs_baseline_pct" not in today and "hrv_baseline_ms" not in today


def test_missing_days_are_gaps_not_zeros(store):
    store.upsert_daily(TODAY, sleep_hours=5)
    history = readiness.inputs_from_store(store, TODAY)
    assert history[0] == {"day": (TODAY - timedelta(days=6)).isoformat()}


# -- evaluation -----------------------------------------------------------------------------------

def test_green_when_nothing_matches():
    d = judge(PHYSIO, day(hrv_vs_baseline_pct=3, resting_hr_vs_baseline_bpm=0, sleep_hours=7.6, body_battery_wake=80))
    assert (d.action, d.verdict, d.rule_id, d.matched) == ("keep", "green", None, [])


def test_most_severe_match_wins():
    d = judge(PHYSIO, day(hrv_vs_baseline_pct=-27, resting_hr_vs_baseline_bpm=9, sleep_hours=5))
    assert d.action == "skip" and d.rule_id == "illness-pattern" and d.verdict == "red"
    assert d.matched[0] == "illness-pattern" and "short-sleep" in d.matched and "hrv-major-drop" in d.matched


@pytest.mark.parametrize("preset, inputs, action, rule", [
    (PHYSIO, {"hrv_vs_baseline_pct": -12}, "scale", "hrv-moderate-drop"),
    (PHYSIO, {"hrv_vs_baseline_pct": -12, "resting_hr_vs_baseline_bpm": 5}, "swap", "fatigue-pattern"),
    (PHYSIO, {"hrv_status": "low"}, "swap", "hrv-status-low"),
    (PHYSIO, {"body_battery_wake": 29}, "swap", "body-battery-low"),
    (PHYSIO, {"body_battery_wake": 30}, "keep", None),
    (DRILL, {"hrv_vs_baseline_pct": -12}, "keep", None),
    (DRILL, {"hrv_vs_baseline_pct": -19}, "scale", "hrv-drop"),
    (MED, {"hrv_vs_baseline_pct": -15}, "skip", "hrv-drop"),
    (MED, {"sleep_score": 45}, "swap", "poor-sleep-score"),
    (INJURY, {"hrv_vs_baseline_pct": -9}, "scale", "hrv-dip"),
    (INJURY, {"hrv_status": "UNBALANCED"}, "swap", "hrv-status-low"),
    (INJURY, {"body_battery_wake": 15}, "skip", "body-battery-empty"),
])
def test_preset_thresholds(preset, inputs, action, rule):
    d = judge(preset, day(sleep_hours=8, **inputs))
    assert (d.action, d.rule_id) == (action, rule)


def test_for_days_needs_consecutive_days():
    short = day(sleep_hours=6.0, hrv_vs_baseline_pct=0)
    fine = day(sleep_hours=8.0, hrv_vs_baseline_pct=0)
    assert judge(INJURY, fine, short).rule_id == "short-sleep"  # one night: scale only
    assert judge(INJURY, short, short).rule_id == "short-sleep-streak"  # two in a row: swap
    assert judge(INJURY, short).rule_id == "short-sleep"  # not enough history for the streak
    assert judge(INJURY, {}, short).rule_id == "short-sleep"  # a gap breaks the streak


def test_missing_data_uses_the_preset_fallback():
    d = judge(PHYSIO, day(day="2026-11-06"))
    assert d.missing_data and d.action == "keep" and d.rule_id == "missing-data"
    d = judge(INJURY, {})
    assert d.action == "scale" and d.adjust == {"duration_pct": 85, "max_intensity": "moderate"}


def test_decision_serialises():
    out = judge(PHYSIO, day(hrv_vs_baseline_pct=-12, day="x")).as_dict()
    assert out["verdict"] == "amber" and out["adjust"]["max_intensity"] == "moderate"
    assert "day" not in out["inputs"]


# -- adjusting sessions ---------------------------------------------------------------------------------

HARD = {"title": "Hard run", "sport": "running", "intensity": "hard", "duration_min": 60, "zone_low": 4,
        "zone_high": 5, "description": "Intervals", "status": "planned"}


def decision(action, **kw):
    return readiness.Decision(action=action, why="because", **kw)


def test_scale_caps_intensity_and_trims_duration():
    out = readiness.adjust(HARD, decision("scale", adjust={"duration_pct": 75, "max_intensity": "moderate"}),
                           hr_zones={3: (140, 152)})
    assert (out["duration_min"], out["intensity"], out["zone_low"], out["zone_high"]) == (45, "moderate", 3, 3)
    assert (out["hr_low_bpm"], out["hr_high_bpm"], out["status"]) == (140, 152, "scaled")
    assert out["title"] == "Hard run (capped at moderate)"
    easy = readiness.adjust({**HARD, "intensity": "easy", "title": "Easy run"},
                            decision("scale", adjust={"max_intensity": "moderate"}))
    assert easy["intensity"] == "easy" and easy["title"] == "Easy run"  # already under the cap


def test_swap_skip_keep_and_rest_days():
    swap = readiness.adjust(HARD, decision("swap", swap_to="recovery"))
    assert (swap["title"], swap["intensity"], swap["duration_min"], swap["status"]) == (
        "Recovery running", "recovery", 35, "swapped")
    assert swap["description"] == "Swapped from: Hard run"
    assert readiness.adjust(HARD, decision("swap", swap_to="easy", duration_pct=50))["duration_min"] == 30
    rest = readiness.adjust(HARD, decision("swap", swap_to="rest"))
    assert rest["title"] == "Rest day" and rest["duration_min"] is None
    assert readiness.adjust(HARD, decision("skip"))["status"] == "skipped"
    assert readiness.adjust(HARD, decision("keep")) == {**{k: HARD.get(k) for k in readiness.PRESCRIPTION}}
    assert readiness.adjust({**HARD, "intensity": "rest"}, decision("skip"))["status"] == "planned"


# -- planner --------------------------------------------------------------------------------------

MONDAY = date(2026, 11, 9)


def req(**kw):
    return PlanRequest(start=MONDAY, **kw)


def test_physiologist_week_shape():
    (start, sessions, info), = planner.generate(PHYSIO, req(days_per_week=5, recent_weekly_minutes=240))
    assert start == MONDAY and len(sessions) == 5 and info["deload"] is False
    kinds = [s.intensity for s in sessions]
    assert kinds.count("hard") == 2 and sessions[-1].title == "Long run"
    hard_days = [s.day for s in sessions if s.intensity == "hard"]
    assert (hard_days[1] - hard_days[0]).days >= PHYSIO.philosophy["min_days_between_hard"]
    assert info["target_minutes"] == 265  # 240 + 10%, rounded to 5
    assert all((s.duration_min or 0) % 5 == 0 and s.zone_low and s.zone_high for s in sessions)
    assert all(MONDAY <= s.day <= MONDAY + timedelta(days=6) for s in sessions)


def test_days_respect_the_preset_and_the_user():
    assert len(planner.plan_week(MED, req(days_per_week=6), 1)[1]) == 4  # preset max
    _, sessions, _ = planner.plan_week(PHYSIO, req(available_days=["sun", "tue", "thu"]), 1)
    assert sorted(s.day.weekday() for s in sessions) == [1, 3, 6]
    _, capped, _ = planner.plan_week(DRILL, req(max_session_min=45, weekly_minutes=600), 1)
    assert max(s.duration_min or 0 for s in capped) == 45


def test_injury_averse_spaces_hard_work_and_rests_after_it():
    _, sessions, info = planner.plan_week(INJURY, req(days_per_week=4), 1)
    assert info["hard_sessions"] == 1
    hard = next(s for s in sessions if s.intensity == "hard")
    assert all(s.day != hard.day + timedelta(days=1) for s in sessions)  # after_hard_day: rest


def test_progression_and_deload():
    weeks = planner.generate(PHYSIO, req(weeks=5, days_per_week=4, weekly_minutes=200))
    minutes = [info["target_minutes"] for _s, _x, info in weeks]
    # +10% a week; week 4 is 65% of what it would have been (200 x 1.1^3 = 266 -> 173); week 5 resumes the build
    assert minutes == [200, 220, 240, 175, 265]
    assert [info["deload"] for *_x, info in weeks] == [False, False, False, True, False]
    deload = weeks[3][1]
    assert sum(1 for s in deload if s.intensity == "hard") <= 1
    assert all("Deload week" in (s.description or "") for s in deload)


def test_hr_zones_and_start_time_carry_into_sessions():
    zones = {1: (100, 120), 2: (121, 140), 3: (141, 155), 4: (156, 170), 5: (171, 190)}
    _, sessions, _ = planner.plan_week(PHYSIO, req(hr_zones=zones, start_time="06:30", sport="cycling"), 1)
    hard = next(s for s in sessions if s.intensity == "hard")
    assert (hard.hr_low_bpm, hard.hr_high_bpm, hard.start_time) == (156, 190, "06:30")
    assert "ride" in hard.title


@pytest.mark.parametrize("bad, message", [
    ({"weeks": 9}, "weeks must be"), ({"sport": "chess"}, "sport must be"), ({"days_per_week": 8}, "days_per_week"),
    ({"max_session_min": 5}, "max_session_min"), ({"start_time": "7am"}, "HH:MM"),
    ({"available_days": ["funday"]}, "Unknown weekday"), ({"weekly_minutes": 10}, "minutes_per_week"),
])
def test_plan_request_validation(bad, message):
    with pytest.raises(PlanError, match=message):
        planner.generate(PHYSIO, req(**bad))


def test_default_start_and_recent_volume(store):
    assert planner.default_start(MONDAY) == MONDAY
    assert planner.default_start(MONDAY + timedelta(days=1)) == MONDAY + timedelta(days=7)
    assert planner.default_start(MONDAY, "sunday") == MONDAY + timedelta(days=6)
    assert planner.recent_weekly_minutes(store, MONDAY) is None
    for i in range(8):
        store.upsert_activity({"activityId": i + 1, "startTimeLocal": f"{MONDAY - timedelta(days=3 * i + 1)} 07:00:00",
                               "duration": 3600})
    assert planner.recent_weekly_minutes(store, MONDAY) == 120.0  # 8 hours over 4 weeks
