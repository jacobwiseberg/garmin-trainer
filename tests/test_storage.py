"""Local SQLite storage: schema, migrations, upserts, queries, and that no secret is ever stored."""

from __future__ import annotations

import sqlite3
import sys
import threading
import types
from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import API_KEY, TODAY, fixture, make_jwt
from garmin_trainer import storage, trends
from garmin_trainer.storage import Session, Store, StorageError

T0 = datetime(2026, 11, 6, 6, 0, tzinfo=timezone.utc)
WEEK = date(2026, 11, 2)  # a Monday
TABLES = {"daily_metrics", "activities", "baselines", "goals", "constraints", "plans", "plan_sessions",
          "adaptations", "kv"}


class Tick:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "trainer.db"


@pytest.fixture
def store(db_path):
    s = Store.open_path(db_path, clock=Tick(), secrets=lambda: (API_KEY,))
    yield s
    s.close()


def tables(path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                if not r[0].startswith("sqlite_")}


# -- schema and migrations ------------------------------------------------------------------------

def test_new_database_gets_the_whole_schema(store, db_path):
    assert store.version == storage.SCHEMA_VERSION == 1
    assert tables(db_path) == TABLES
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_reopening_is_idempotent_and_keeps_data(db_path):
    first = Store.open_path(db_path)
    first.upsert_daily(TODAY, hrv_ms=48)
    first.close()
    again = Store.open_path(db_path)
    assert again.version == 1 and again.migrate() == 1
    assert again.daily(TODAY)["hrv_ms"] == 48
    again.close()


def test_a_new_migration_applies_once_on_top_of_existing_data(db_path, monkeypatch):
    Store.open_path(db_path).upsert_daily(TODAY, steps=9000)
    monkeypatch.setattr(storage, "MIGRATIONS", [*storage.MIGRATIONS,
                                                (2, ("ALTER TABLE daily_metrics ADD COLUMN vo2max REAL",))])
    upgraded = Store.open_path(db_path)
    assert upgraded.version == 2 and upgraded.daily(TODAY)["steps"] == 9000
    assert "vo2max" in upgraded.daily(TODAY)
    assert upgraded.migrate() == 2  # nothing left to apply


def test_a_failing_migration_rolls_back_completely(db_path, monkeypatch):
    Store.open_path(db_path).close()
    monkeypatch.setattr(storage, "MIGRATIONS", [*storage.MIGRATIONS, (2, (
        "CREATE TABLE half_done (x INTEGER)", "THIS IS NOT SQL"))])
    with pytest.raises(sqlite3.OperationalError):
        Store.open_path(db_path)
    assert "half_done" not in tables(db_path)
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_a_newer_database_is_refused(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA user_version = 99")
    with pytest.raises(StorageError, match="newer than this plugin supports"):
        Store.open_path(db_path)


# -- daily metrics --------------------------------------------------------------------------------

def test_daily_upsert_merges_partial_values(store):
    store.upsert_daily(TODAY, sleep_hours=7.1, sleep_score=82, complete=False)
    store.upsert_daily(TODAY, hrv_ms=41, hrv_status="BALANCED", sleep_score=None)
    row = store.daily(TODAY)
    assert (row["sleep_hours"], row["sleep_score"], row["hrv_ms"], row["hrv_status"]) == (7.1, 82, 41, "BALANCED")
    assert row["complete"] == 1
    store.upsert_daily(TODAY, sleep_score=85)
    assert store.daily(TODAY)["sleep_score"] == 85
    with pytest.raises(ValueError, match="unknown daily metric"):
        store.upsert_daily(TODAY, password="x")
    with pytest.raises(ValueError, match="not a date"):
        store.upsert_daily("yesterday-ish", steps=1)


def test_series_round_trip_feeds_the_trend_analysis(store):
    start = TODAY - timedelta(days=27)
    series = {
        "hrv_ms": [(start + timedelta(days=i), 50 + (i % 3)) for i in range(27)] + [(TODAY, 41)],
        "steps": [(start + timedelta(days=i), 8000 + i) for i in range(28)],
        "not_a_metric": [(TODAY, 1)],
    }
    assert store.record_series(series, incomplete_from=TODAY) == 28
    assert store.daily(TODAY)["complete"] == 0 and store.daily(TODAY - timedelta(days=1))["complete"] == 1
    hrv = store.metric_series("hrv_ms", start, TODAY)
    assert hrv == sorted(hrv) and hrv[-1] == (TODAY, 41) and len(hrv) == 28
    assert len(store.metric_series("steps", start, TODAY, complete_only=True)) == 27
    report = trends.analyze({"hrv_ms": hrv}, TODAY, window_days=28)
    assert report["flags"] and report["flags"][0]["metric"] == "hrv_ms"
    assert store.latest_day() == TODAY
    assert [r["day"] for r in store.daily_range(TODAY - timedelta(days=1), TODAY)] == [
        (TODAY - timedelta(days=1)).isoformat(), TODAY.isoformat()]
    with pytest.raises(ValueError):
        store.metric_series("hrv_ms; DROP TABLE goals", start, TODAY)


# -- activities -----------------------------------------------------------------------------------

def test_activities_keep_training_fields_only(store, db_path):
    items = fixture("activities")
    assert store.record_activities([*items, {"activityName": "no id"}, "junk"]) == len(items)
    rows = store.activities(TODAY - timedelta(days=30), TODAY)
    assert len(rows) == len(items)
    first = next(r for r in rows if r["activity_id"] == items[0]["activityId"])
    assert first["z1_s"] == items[0]["hrTimeInZone_1"] and first["type_key"] == items[0]["activityType"]["typeKey"]
    columns = set(first)
    assert not columns & {"startLatitude", "start_latitude", "owner_full_name", "ownerFullName"}
    raw = db_path.read_bytes() + (db_path.with_name("trainer.db-wal").read_bytes()
                                  if db_path.with_name("trainer.db-wal").exists() else b"")
    assert items[0]["ownerFullName"].encode() not in raw
    # an update replaces the stored fields
    store.upsert_activity({**items[0], "activityName": "Renamed"})
    renamed = [r for r in store.activities(first["day"], first["day"]) if r["activity_id"] == first["activity_id"]]
    assert renamed[0]["name"] == "Renamed"


# -- baselines ------------------------------------------------------------------------------------

def test_baselines_from_a_trend_report_are_upserted(store):
    start = TODAY - timedelta(days=13)
    report = trends.analyze({"hrv_ms": [(start + timedelta(days=i), 45 + i % 4) for i in range(14)],
                             "steps": []}, TODAY, window_days=14)
    assert store.save_baselines(report) == 1
    assert store.save_baselines(report) == 1  # same key: replaced, not duplicated
    base = store.latest_baseline("hrv_ms", window_days=14)
    assert base["as_of"] == TODAY.isoformat() and base["days_with_data"] == 14
    assert base["mean"] == report["metrics"]["hrv_ms"]["baseline_mean"]
    assert store.latest_baseline("hrv_ms", on_or_before=TODAY - timedelta(days=1)) is None
    assert store.latest_baseline("steps") is None


# -- goals, constraints, kv -----------------------------------------------------------------------

def test_goals_and_constraints(store):
    later = store.add_goal("race", "Half marathon", sport="running", target_date="2027-03-20",
                           target_value=105, target_unit="min")
    sooner = store.add_goal("event", "10k", target_date="2027-01-10")
    undated = store.add_goal("habit", "Strength twice a week")
    assert [g["id"] for g in store.goals()] == [sooner, later, undated]
    assert store.set_goal_status(sooner, "achieved") and not store.set_goal_status(999, "paused")
    assert [g["id"] for g in store.goals()] == [later, undated]
    assert len(store.goals(status=None)) == 3
    with pytest.raises(ValueError):
        store.add_goal("race", "  ")
    with pytest.raises(ValueError):
        store.set_goal_status(later, "done")

    store.set_constraint("available_days", ["sun", "tue", "thu"])
    store.set_constraint("max_session_min", 75)
    store.set_constraint("max_session_min", 60)
    assert store.constraints() == {"available_days": ["sun", "tue", "thu"], "max_session_min": 60}
    store.set_constraint("available_days", None)
    assert store.constraints() == {"max_session_min": 60}

    assert store.value("active_preset", "physiologist") == "physiologist"
    store.set_value("active_preset", "drill-sergeant")
    assert store.value("active_preset") == "drill-sergeant"
    assert store.clear_value("active_preset") is True and store.clear_value("active_preset") is False
    assert store.value("active_preset", "physiologist") == "physiologist"


# -- plans ----------------------------------------------------------------------------------------

def sessions() -> list[Session]:
    return [Session(WEEK, "Easy run", sport="running", duration_min=40, intensity="easy", zone_low=1, zone_high=2),
            Session(WEEK + timedelta(days=2), "Intervals 5x3'", sport="running", duration_min=55,
                    intensity="hard", zone_low=4, zone_high=5, start_time="07:00"),
            Session(WEEK + timedelta(days=2), "Mobility", slot=1, duration_min=15, intensity="recovery"),
            Session(WEEK + timedelta(days=6), "Long run", sport="running", duration_min=90, intensity="easy")]


def test_plan_with_sessions_and_one_active_plan_per_week(store):
    goal = store.add_goal("race", "Half marathon")
    first = store.create_plan(WEEK, sessions(), preset_id="physiologist", goal_id=goal,
                              summary="Base week", params={"long_run_min": 90})
    plan = store.active_plan(WEEK)
    assert plan["id"] == first and plan["params"] == {"long_run_min": 90}
    assert [(s["day"], s["slot"]) for s in plan["sessions"]] == [
        ("2026-11-02", 0), ("2026-11-04", 0), ("2026-11-04", 1), ("2026-11-08", 0)]
    uids = {s["uid"] for s in plan["sessions"]}
    assert len(uids) == 4 and all(u.endswith("@garmin-trainer") for u in uids)
    assert [s["title"] for s in store.sessions_on(WEEK + timedelta(days=2))] == ["Intervals 5x3'", "Mobility"]

    second = store.create_plan(WEEK, sessions()[:1], preset_id="minimum-effective-dose")
    assert store.active_plan(WEEK)["id"] == second
    assert store.plan(first)["status"] == "superseded"
    assert store.sessions_on(WEEK + timedelta(days=2)) == []  # only the active plan's sessions
    assert store.set_plan_status(first, "active")
    assert store.plan(second)["status"] == "superseded" and store.active_plan(WEEK)["id"] == first
    draft = store.create_plan(WEEK, [], status="draft")
    assert store.active_plan(WEEK)["id"] == first and store.plan(draft)["sessions"] == []


def test_plan_validation(store):
    with pytest.raises(ValueError, match="outside the week"):
        store.create_plan(WEEK, [Session(WEEK + timedelta(days=7), "Too late")])
    with pytest.raises(ValueError, match="intensity"):
        store.create_plan(WEEK, [Session(WEEK, "Run", intensity="spicy")])
    with pytest.raises(ValueError, match="title"):
        store.create_plan(WEEK, [Session(WEEK, " ")])
    with pytest.raises(sqlite3.IntegrityError):  # same day and slot twice: nothing is stored
        store.create_plan(WEEK, [Session(WEEK, "A"), Session(WEEK, "B")])
    assert store.active_plan(WEEK) is None


def test_session_updates_keep_the_calendar_uid(store):
    plan = store.plan(store.create_plan(WEEK, sessions()))
    hard = plan["sessions"][1]
    assert store.update_session(hard["id"], status="scaled", intensity="moderate", duration_min=40,
                                zone_low=3, zone_high=3)
    after = store.session(hard["id"])
    assert (after["status"], after["intensity"], after["duration_min"]) == ("scaled", "moderate", 40)
    assert after["uid"] == hard["uid"] and after["updated_at"] > hard["updated_at"]
    assert store.update_session(hard["id"], status="completed", activity_id=21000000002)
    with pytest.raises(ValueError):
        store.update_session(hard["id"], uid="new")
    with pytest.raises(ValueError):
        store.update_session(hard["id"], status="crushed")
    assert not store.update_session(hard["id"])


# -- adaptation log -------------------------------------------------------------------------------

def test_adaptation_log(store):
    plan = store.plan(store.create_plan(WEEK, sessions(), preset_id="injury-averse"))
    hard = plan["sessions"][1]
    readiness = {"verdict": "amber", "hrv_vs_baseline_pct": -18, "resting_hr_delta_bpm": 6}
    first = store.log_adaptation(hard["day"], "scaled", "HRV 18% below baseline and resting HR +6 bpm",
                                 session_id=hard["id"], rule_id="hrv_drop", preset_id="injury-averse",
                                 readiness=readiness, before={"intensity": "hard", "duration_min": 55},
                                 after={"intensity": "moderate", "duration_min": 40})
    store.log_adaptation(WEEK, "kept", "All readiness markers within baseline", session_id=plan["sessions"][0]["id"])
    log = store.adaptations()
    assert [e["id"] for e in log][0] == first  # newest day first
    assert log[0]["readiness"] == readiness and log[0]["after"]["duration_min"] == 40
    assert [e["action"] for e in store.adaptations(session_id=hard["id"])] == ["scaled"]
    assert len(store.adaptations(start=WEEK + timedelta(days=1))) == 1
    with pytest.raises(ValueError):
        store.log_adaptation(WEEK, "ignored", "x")
    with pytest.raises(ValueError):
        store.log_adaptation(WEEK, "kept", " ")
    # deleting a plan removes its sessions but keeps the history of why things changed
    with store._tx() as conn:
        conn.execute("DELETE FROM plans WHERE id = ?", (plan["id"],))
    assert store.session(hard["id"]) is None
    assert {e["session_id"] for e in store.adaptations()} == {None}


def test_concurrent_writers(store):
    def write(n):
        for i in range(20):
            store.upsert_daily(TODAY - timedelta(days=i), steps=n * 100 + i)
    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(store.daily_range(TODAY - timedelta(days=19), TODAY)) == 20


# -- secrets ----------------------------------------------------------------------------------------

def test_scrub():
    token = make_jwt(1)
    text = f"key {API_KEY}, header Authorization: Bearer {token}, ApiKey abcdef123456, bare {token}"
    out = storage.scrub(text, (API_KEY,))
    assert API_KEY not in out and token not in out and "abcdef123456" not in out
    assert out.count("[redacted]") == 4
    assert storage.scrub(42) == 42 and storage.scrub("8x400 m at 5k pace") == "8x400 m at 5k pace"


def test_no_secret_reaches_the_database_file(store, db_path):
    token = make_jwt(2_000_000_000)
    leaky = f"my key is {API_KEY} and token Bearer {token}"
    goal = store.add_goal("race", leaky, notes=leaky)
    store.set_constraint("injuries", {"note": leaky})
    store.set_value("last_error", leaky)
    plan = store.create_plan(WEEK, [Session(WEEK, "Run", description=leaky)], summary=leaky, params={"x": leaky})
    session_id = store.plan(plan)["sessions"][0]["id"]
    store.update_session(session_id, description=leaky)
    store.log_adaptation(WEEK, "skipped", leaky, session_id=session_id, readiness={"e": leaky},
                         before=leaky, after=[leaky])
    store.upsert_daily(TODAY, hrv_status=leaky)
    store.upsert_activity({**fixture("activities")[0], "activityName": leaky})
    assert "[redacted]" in store.goal(goal)["notes"]
    store.close()  # read the main file and any WAL left behind
    blob = b"".join(p.read_bytes() for p in db_path.parent.iterdir() if p.name.startswith("trainer.db"))
    for secret in (API_KEY, token, token.split(".")[0]):
        assert secret.encode() not in blob
    names = " ".join(c for t in TABLES for c in _columns(db_path, t)).lower()
    assert "token" not in names and "api_key" not in names and "fingerprint" not in names


def _columns(path, table) -> list[str]:
    with sqlite3.connect(path) as conn:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


# -- the profile's store and plugin registration --------------------------------------------------------

@pytest.fixture
def fake_hermes_storage(tmp_path, monkeypatch):
    """A stand-in for Hermes' ``plugins.plugin_storage``: ``<home>/plugin-data/<name>/``."""
    home = {"path": tmp_path / "home-a"}
    calls = []

    def plugin_data_dir(name):
        calls.append(name)
        target = home["path"] / "plugin-data" / name
        target.mkdir(parents=True, exist_ok=True)
        return target

    def plugin_db(name, filename="data.db"):
        conn = sqlite3.connect(str(plugin_data_dir(name) / filename), check_same_thread=False)
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    module = types.ModuleType("plugins.plugin_storage")
    module.plugin_data_dir, module.plugin_db = plugin_data_dir, plugin_db
    package = types.ModuleType("plugins")
    package.plugin_storage = module
    monkeypatch.setitem(sys.modules, "plugins", package)
    monkeypatch.setitem(sys.modules, "plugins.plugin_storage", module)
    monkeypatch.setattr(storage, "read_api_key", lambda: API_KEY)
    yield home, calls
    storage.close_all()


def test_open_store_follows_the_active_profile(fake_hermes_storage, tmp_path):
    home, _calls = fake_hermes_storage
    a = storage.open_store()
    assert storage.open_store() is a
    a.add_goal("habit", f"key {API_KEY}")
    assert (tmp_path / "home-a" / "plugin-data" / "garmin-trainer" / "trainer.db").is_file()
    assert "[redacted]" in a.goals()[0]["title"]  # the profile's key is scrubbed by value
    home["path"] = tmp_path / "home-b"
    b = storage.open_store()
    assert b is not a and b.goals() == []


def test_open_store_outside_hermes(monkeypatch):
    monkeypatch.setitem(sys.modules, "plugins.plugin_storage", None)
    with pytest.raises(storage.StorageUnavailable):
        storage.open_store()


def test_register_never_opens_the_database(fake_hermes_storage):
    from test_plugin import RecordingContext
    import garmin_trainer

    _home, calls = fake_hermes_storage
    ctx = RecordingContext()
    garmin_trainer.register(ctx)
    assert calls == []
    storage.open_store()
    for callback in ctx.unload:
        callback()
    assert storage._STORES == {}
