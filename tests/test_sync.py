"""History sync into the local database, baselines from local data, and the garmin_sync_history tool."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from conftest import API_KEY, TODAY, TZ, fixture, make_jwt
from garmin_trainer import reports, storage, sync, tools, trends
from garmin_trainer.storage import Store
from test_panel import DAYS, install_history


@pytest.fixture
def store(tmp_path):
    s = Store.open_path(tmp_path / "trainer.db", secrets=lambda: (API_KEY,))
    yield s
    s.close()


@pytest.fixture
def history(fake, runtime):
    install_history(fake)
    # the fake serves HRV for windows ending today; a 90-day backfill gets the same 28 days back
    hrv = fake.routes[f"/hrv-service/hrv/daily/{DAYS[0]}/{TODAY}"]
    fake.routes[f"/hrv-service/hrv/daily/{TODAY - timedelta(days=sync.FIRST_SYNC_DAYS - 1)}/{TODAY}"] = hrv
    return fake


def call(name, **args):
    handler = {n: h for n, _s, h, _e in tools.TOOLS}[name]
    return json.loads(handler(args, task_id="t1"))


# -- window -------------------------------------------------------------------------------------

def test_window_backfills_then_tops_up(store):
    assert sync.window_days(store, TODAY) == sync.FIRST_SYNC_DAYS
    assert sync.window_days(store, TODAY, 500) == sync.MAX_SYNC_DAYS
    assert sync.window_days(store, TODAY, 0) == 1
    store.upsert_daily(TODAY - timedelta(days=1), steps=1)
    assert sync.window_days(store, TODAY) == sync.MIN_SYNC_DAYS
    store.upsert_daily(TODAY - timedelta(days=20), steps=1)  # older rows do not matter, the newest does
    assert sync.window_days(store, TODAY) == sync.MIN_SYNC_DAYS
    fresh = TODAY + timedelta(days=30)
    assert sync.window_days(store, fresh) == 32 + sync.OVERLAP_DAYS  # 31 days since, that day, 3 overlap


# -- mapping ------------------------------------------------------------------------------------

def test_day_values_maps_every_source():
    rows = sync.day_values(
        daily=[{"calendarDate": "2026-11-05", "heartRate": {"restingValue": 51}, "stress": {"avgLevel": -1},
                "movement": {"steps": {"value": 9100}}, "bodyBattery": {"maxValue": 82, "minValue": 21},
                "intensityMinutes": {"moderate": 20, "vigorous": 10}}, "junk"],
        sleep=[{"calendarDate": "2026-11-05", "sleepTimeSeconds": 25500,
                "sleepScores": {"overall": {"value": 81}}}, {"calendarDate": "bad"}],
        hrv=[{"calendarDate": "2026-11-05", "lastNightAvg": 47, "weeklyAvg": 49, "status": "balanced"},
             {"calendarDate": "2026-11-04", "lastNightAvg": 50, "status": "NONE"}],
        today_summary=fixture("user_summary_daily"), utc_to=TZ)
    day = rows["2026-11-05"]
    assert day == {"resting_hr_bpm": 51, "body_battery_high": 82, "body_battery_low": 21, "steps": 9100,
                   "intensity_minutes": 40, "sleep_hours": 7.08, "sleep_score": 81, "hrv_ms": 47,
                   "hrv_weekly_avg_ms": 49, "hrv_status": "BALANCED"}  # stress -1 means no data
    assert "hrv_status" not in rows["2026-11-04"]
    today = rows[fixture("user_summary_daily")["calendarDate"]]
    assert today["body_battery_wake"] == fixture("user_summary_daily")["bodyBatteryAtWakeTime"]
    assert today["synced_local"].startswith(TODAY.isoformat())


# -- sync -----------------------------------------------------------------------------------------

def test_first_sync_backfills_and_computes_baselines(history, runtime, store):
    out = sync.sync(runtime.client(), store, TODAY, utc_to=TZ)
    assert out["days_requested"] == sync.FIRST_SYNC_DAYS
    assert out["days_stored"] == 28 and out["latest_day"] == TODAY.isoformat()
    assert out["activities_stored"] == len(fixture("activities"))
    assert out.get("unavailable") is None, out.get("unavailable")
    assert store.daily(TODAY)["complete"] == 0 and store.daily(DAYS[0])["complete"] == 1
    assert store.daily(TODAY)["hrv_ms"] == 41 and store.daily(TODAY)["hrv_status"] == "UNBALANCED"
    assert store.daily(TODAY)["body_battery_wake"] == fixture("user_summary_daily")["bodyBatteryAtWakeTime"]
    # the same baselines garmin_trends computes from Garmin directly
    hrv_base = store.latest_baseline("hrv_ms", window_days=28)
    assert hrv_base["latest"] == 41 and hrv_base["mean"] == pytest.approx(50, abs=0.5)
    assert any("overnight HRV" in f for f in out["baselines"]["flags"])
    assert store.latest_baseline("steps")["days_with_data"] == 27  # today is not over
    assert store.value(sync.LAST_SYNC_KEY)["days_stored"] == 28


def test_local_baselines_match_the_live_trend_report(history, runtime, store):
    sync.sync(runtime.client(), store, TODAY, days=28, utc_to=TZ)
    series, _failed = reports.collect_series(runtime.client(), DAYS[0], TODAY)
    live = trends.analyze({k: v for k, v in series.items() if v}, TODAY, window_days=28)
    local = sync.compute_baselines(store, TODAY)
    for metric in ("hrv_ms", "resting_hr_bpm", "sleep_score", "steps"):
        assert local["metrics"][metric]["baseline_mean"] == live["metrics"][metric]["baseline_mean"], metric
    assert sorted(f["text"] for f in local["flags"]) == sorted(f["text"] for f in live["flags"])


def test_resync_is_idempotent_and_incremental(history, runtime, store):
    sync.sync(runtime.client(), store, TODAY, utc_to=TZ)
    before = sync.status(store)
    calls = len(history.requests)
    out = sync.sync(runtime.client(), store, TODAY, utc_to=TZ)
    assert out["days_requested"] == sync.MIN_SYNC_DAYS
    after = sync.status(store)
    assert (after["days"], after["activities"]) == (before["days"], before["activities"]) == (28, 3)
    assert len(store._query("SELECT * FROM baselines WHERE metric = 'hrv_ms'")) == 1
    assert len(history.requests) > calls


def test_partial_failures_are_reported_not_fatal(history, runtime, store):
    import httpx
    history.routes["/sleep-service/sleep/dailySleepSummariesByDate"] = httpx.Response(500)
    out = sync.sync(runtime.client(), store, TODAY, days=7, baselines=False, utc_to=TZ)
    assert "sleep" in out["unavailable"] and "baselines" not in out
    assert store.daily(TODAY)["sleep_hours"] is None and store.daily(TODAY)["hrv_ms"] == 41


def test_rejected_key_stores_nothing(history, runtime, store):
    import httpx
    history.routes["/personalapitoken-service/personal-api/personal-api-key/token"] = httpx.Response(401)
    from garmin_trainer.client import AuthError
    with pytest.raises(AuthError):
        sync.sync(runtime.client(), store, TODAY)
    assert sync.status(store)["days"] == 0 and store.value(sync.LAST_SYNC_KEY) is None


def test_nothing_private_or_secret_reaches_the_file(history, runtime, tmp_path):
    path = tmp_path / "private.db"
    s = Store.open_path(path, secrets=lambda: (API_KEY,))
    sync.sync(runtime.client(), s, TODAY, utc_to=TZ)
    s.close()
    blob = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith("private.db"))
    token = make_jwt(history.clock.now + 86_400)
    first = fixture("activities")[0]
    # distinctive values only: a short number such as ownerId can occur in any timestamp
    for secret in (API_KEY, token, first["ownerFullName"], first["ownerDisplayName"]):
        assert len(secret) >= 8 and secret.encode() not in blob, secret
    # coordinates are numbers (stored as binary), so check that no column or value could hold them
    reopened = Store.open_path(path)
    columns = {r["name"] for r in reopened._query("SELECT name FROM pragma_table_info('activities')")}
    assert not {c for c in columns if "owner" in c or "lat" in c or "lon" in c}
    values = {v for row in reopened._query("SELECT * FROM activities") for v in row.values()}
    assert not values & {first["startLatitude"], first["startLongitude"], first["endLatitude"], first["endLongitude"]}
    reopened.close()


# -- the tool -------------------------------------------------------------------------------------

@pytest.fixture
def tool_store(monkeypatch, store):
    monkeypatch.setattr(storage, "open_store", lambda: store)
    return store


def test_tool_syncs_and_reports_status(history, runtime, tool_store):
    out = call("garmin_sync_history", days=28)
    assert out["days_stored"] == 28 and out["stored_in"].endswith("(local, unencrypted)")
    assert "baselines" in out
    status = call("garmin_sync_history", status_only=True)
    assert status["days"] == 28 and status["last_day"] == TODAY.isoformat() and status["activities"] == 3
    requests = len(history.requests)
    call("garmin_sync_history", status_only=True)
    assert len(history.requests) == requests  # status never contacts Garmin
    text = json.dumps(out) + json.dumps(status)
    assert API_KEY not in text and "eyJ" not in text


@pytest.mark.parametrize("days", [0, 366, "30", True])
def test_tool_rejects_bad_days(history, runtime, tool_store, days):
    assert "days must be an integer" in call("garmin_sync_history", days=days)["error"]


def test_tool_reports_missing_storage(history, runtime, monkeypatch):
    def unavailable():
        raise storage.StorageUnavailable("Local storage needs Hermes' plugin storage (plugins.plugin_storage).")
    monkeypatch.setattr(storage, "open_store", unavailable)
    assert "Local storage needs Hermes" in call("garmin_sync_history")["error"]
