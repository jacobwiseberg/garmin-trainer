"""Local SQLite storage for the coaching layer: metric history, baselines, goals, plans and the
adaptation log.

The database lives at ``<hermes home>/plugin-data/garmin-trainer/trainer.db`` (Hermes'
``plugin_db``: WAL, one file per profile, kept across plugin updates and removal). It is opened
lazily, never in ``register()``, and only holds data derived from Garmin's read-only responses or
entered by the user. It never holds the Personal API key, an access token or anything derived from
them (no key fingerprint): the profile's data folder already scopes the data to one account, and
keys rotate every 30-365 days, which would split the history anyway. Free text written here (notes,
reasons, JSON blobs) goes through :func:`scrub` first, so a key pasted into a goal note or a token
in an error message is stored as ``[redacted]``.

Schema changes are numbered migrations applied in order inside a transaction, tracked with SQLite's
``PRAGMA user_version``; opening a database is idempotent.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional

from .runtime import PLUGIN_ID, read_api_key

DB_FILENAME = "trainer.db"

# -- secrets --------------------------------------------------------------------------------------

REDACTED = "[redacted]"
# A JWT (Garmin's access tokens are JWTs), and any Authorization-style credential.
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}(?:\.[A-Za-z0-9_-]*)?")
_AUTH_RE = re.compile(r"\b(Bearer|ApiKey)\s+[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE)


def scrub(text: Any, secrets: Iterable[str] = ()) -> Any:
    """``text`` with known secrets, JWT-shaped strings and ``Bearer``/``ApiKey`` credentials replaced.
    Non-strings are returned unchanged."""
    if not isinstance(text, str):
        return text
    for secret in secrets:
        if secret and len(secret) >= 8:
            text = text.replace(secret, REDACTED)
    text = _AUTH_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", text)
    return _JWT_RE.sub(REDACTED, text)


# -- schema ---------------------------------------------------------------------------------------

# Columns of ``daily_metrics`` that hold numbers, named like ``trends.METRICS`` where they overlap.
DAILY_METRIC_COLUMNS = (
    "sleep_hours", "sleep_score", "hrv_ms", "hrv_weekly_avg_ms", "resting_hr_bpm", "body_battery_high",
    "body_battery_low", "body_battery_wake", "avg_stress", "steps", "intensity_minutes",
)
DAILY_TEXT_COLUMNS = ("hrv_status", "synced_local")

GOAL_STATUSES = ("active", "paused", "achieved", "abandoned")
PLAN_STATUSES = ("draft", "active", "completed", "superseded")
INTENSITIES = ("rest", "recovery", "easy", "moderate", "hard", "race")
SESSION_STATUSES = ("planned", "completed", "scaled", "swapped", "skipped", "missed")
ADAPTATION_ACTIONS = ("kept", "scaled", "swapped", "skipped")


def _in(values: tuple) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


MIGRATIONS: list[tuple[int, tuple[str, ...]]] = [
    (1, (
        f"""CREATE TABLE daily_metrics (
            day TEXT PRIMARY KEY,
            {", ".join(f"{c} REAL" for c in DAILY_METRIC_COLUMNS)},
            hrv_status TEXT,
            synced_local TEXT,
            complete INTEGER NOT NULL DEFAULT 1 CHECK (complete IN (0, 1)),
            updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE activities (
            activity_id INTEGER PRIMARY KEY,
            day TEXT NOT NULL,
            start_local TEXT NOT NULL,
            type_key TEXT,
            name TEXT,
            duration_s REAL,
            moving_duration_s REAL,
            distance_m REAL,
            avg_hr_bpm REAL,
            max_hr_bpm REAL,
            training_load REAL,
            aerobic_te REAL,
            anaerobic_te REAL,
            z1_s REAL, z2_s REAL, z3_s REAL, z4_s REAL, z5_s REAL,
            updated_at TEXT NOT NULL
        )""",
        "CREATE INDEX activities_day ON activities (day)",
        """CREATE TABLE baselines (
            metric TEXT NOT NULL,
            as_of TEXT NOT NULL,
            window_days INTEGER NOT NULL,
            days_with_data INTEGER NOT NULL,
            latest REAL,
            mean REAL,
            sd REAL,
            avg_7d REAL,
            avg_28d REAL,
            z_latest REAL,
            computed_at TEXT NOT NULL,
            PRIMARY KEY (metric, as_of, window_days)
        )""",
        f"""CREATE TABLE goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            sport TEXT,
            target_date TEXT,
            target_value REAL,
            target_unit TEXT,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN {_in(GOAL_STATUSES)}),
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE constraints (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
        f"""CREATE TABLE plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            goal_id INTEGER REFERENCES goals (id) ON DELETE SET NULL,
            preset_id TEXT,
            week_start TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN {_in(PLAN_STATUSES)}),
            summary TEXT,
            params_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
        "CREATE UNIQUE INDEX plans_one_active_per_week ON plans (week_start) WHERE status = 'active'",
        f"""CREATE TABLE plan_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_id INTEGER NOT NULL REFERENCES plans (id) ON DELETE CASCADE,
            day TEXT NOT NULL,
            slot INTEGER NOT NULL DEFAULT 0,
            uid TEXT NOT NULL UNIQUE,
            sport TEXT,
            title TEXT NOT NULL,
            description TEXT,
            start_time TEXT,
            duration_min INTEGER,
            intensity TEXT CHECK (intensity IS NULL OR intensity IN {_in(INTENSITIES)}),
            zone_low INTEGER CHECK (zone_low IS NULL OR zone_low BETWEEN 1 AND 5),
            zone_high INTEGER CHECK (zone_high IS NULL OR zone_high BETWEEN 1 AND 5),
            hr_low_bpm INTEGER,
            hr_high_bpm INTEGER,
            status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN {_in(SESSION_STATUSES)}),
            activity_id INTEGER,
            updated_at TEXT NOT NULL,
            UNIQUE (plan_id, day, slot)
        )""",
        "CREATE INDEX plan_sessions_day ON plan_sessions (day)",
        f"""CREATE TABLE adaptations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER REFERENCES plan_sessions (id) ON DELETE SET NULL,
            day TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN {_in(ADAPTATION_ACTIONS)}),
            reason TEXT NOT NULL,
            rule_id TEXT,
            preset_id TEXT,
            readiness_json TEXT,
            before_json TEXT,
            after_json TEXT,
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX adaptations_day ON adaptations (day)",
        """CREATE TABLE kv (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
    )),
]

SCHEMA_VERSION = MIGRATIONS[-1][0]


class StorageError(Exception):
    """A storage failure with a message safe to show the user and the model."""


class StorageUnavailable(StorageError):
    pass


# -- helpers --------------------------------------------------------------------------------------

def _day(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError(f"not a date (YYYY-MM-DD): {value!r}") from None


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _rowid(cur: sqlite3.Cursor) -> int:
    if cur.lastrowid is None:  # pragma: no cover - INSERT always sets it
        raise StorageError("The database did not return the new row's id.")
    return int(cur.lastrowid)


@dataclass(frozen=True)
class Session:
    """One planned session, as passed to :meth:`Store.create_plan`."""
    day: Any
    title: str
    slot: int = 0
    sport: Optional[str] = None
    description: Optional[str] = None
    start_time: Optional[str] = None  # local HH:MM, for calendar export
    duration_min: Optional[int] = None
    intensity: Optional[str] = None
    zone_low: Optional[int] = None
    zone_high: Optional[int] = None
    hr_low_bpm: Optional[int] = None
    hr_high_bpm: Optional[int] = None


# -- the store ------------------------------------------------------------------------------------

class Store:
    """Thread-safe access to one trainer database. Every write is one transaction."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Callable[[], datetime] = _utc_now,
                 secrets: Callable[[], Iterable[str]] = lambda: ()) -> None:
        conn.isolation_level = None  # explicit BEGIN/COMMIT below
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        self._conn = conn
        self._lock = threading.RLock()
        self._clock = clock
        self._secrets = secrets
        self.migrate()

    @classmethod
    def open_path(cls, path: Path | str, **kwargs: Any) -> "Store":
        conn = sqlite3.connect(str(path), check_same_thread=False)
        if str(path) != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        return cls(conn, **kwargs)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- plumbing -----------------------------------------------------------------------------

    def _now(self) -> str:
        return self._clock().astimezone(timezone.utc).isoformat(timespec="seconds")

    def _clean(self, text: Any) -> Any:
        try:
            secrets = [s for s in self._secrets() if s]
        except Exception:
            secrets = []
        return scrub(text, secrets)

    def _json(self, value: Any) -> Optional[str]:
        return None if value is None else self._clean(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                                                  default=str))

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

    @property
    def version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> int:
        """Apply pending migrations, each in its own transaction. Returns the schema version."""
        current = self.version
        latest = MIGRATIONS[-1][0] if MIGRATIONS else 0
        if current > latest:
            raise StorageError(f"The trainer database is at schema version {current}, newer than this plugin "
                               f"supports ({latest}). Update the plugin.")
        for number, statements in MIGRATIONS:
            if number <= current:
                continue
            with self._tx() as conn:
                for statement in statements:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {int(number)}")
            current = number
        return current

    # -- daily metrics ------------------------------------------------------------------------

    def upsert_daily(self, day: Any, *, complete: bool = True, **values: Any) -> None:
        """Merge one day's values: given numbers overwrite, ``None`` or missing keep what is stored."""
        unknown = set(values) - set(DAILY_METRIC_COLUMNS) - set(DAILY_TEXT_COLUMNS)
        if unknown:
            raise ValueError(f"unknown daily metric(s): {', '.join(sorted(unknown))}")
        row: dict[str, Any] = {}
        for name, value in values.items():
            if name in DAILY_TEXT_COLUMNS:
                if value is not None:
                    row[name] = self._clean(str(value))
            elif _num(value) is not None:
                row[name] = _num(value)
        columns = ["day", *row, "complete", "updated_at"]
        params = [_day(day), *row.values(), 1 if complete else 0, self._now()]
        updates = [f"{c} = excluded.{c}" for c in row] + ["complete = excluded.complete",
                                                          "updated_at = excluded.updated_at"]
        with self._tx() as conn:
            conn.execute(
                f"INSERT INTO daily_metrics ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
                f"ON CONFLICT (day) DO UPDATE SET {', '.join(updates)}", params)

    def record_series(self, series: Mapping[str, Iterable[tuple[Any, Any]]], *,
                      incomplete_from: Optional[date] = None) -> int:
        """Store ``reports.collect_series`` output (metric -> ``(day, value)`` points). Days on or
        after ``incomplete_from`` are marked incomplete. Returns the number of days touched."""
        by_day: dict[str, dict[str, Any]] = {}
        for metric, points in series.items():
            if metric not in DAILY_METRIC_COLUMNS:
                continue
            for day, value in points or ():
                if _num(value) is not None:
                    by_day.setdefault(_day(day), {})[metric] = value
        for day, values in by_day.items():
            complete = incomplete_from is None or date.fromisoformat(day) < incomplete_from
            self.upsert_daily(day, complete=complete, **values)
        return len(by_day)

    def daily(self, day: Any) -> Optional[dict]:
        rows = self._query("SELECT * FROM daily_metrics WHERE day = ?", (_day(day),))
        return rows[0] if rows else None

    def daily_range(self, start: Any, end: Any) -> list[dict]:
        return self._query("SELECT * FROM daily_metrics WHERE day BETWEEN ? AND ? ORDER BY day",
                           (_day(start), _day(end)))

    def metric_series(self, metric: str, start: Any, end: Any, *,
                      complete_only: bool = False) -> list[tuple[date, float]]:
        """``(day, value)`` points, oldest first, in the shape ``trends.analyze`` takes."""
        if metric not in DAILY_METRIC_COLUMNS:
            raise ValueError(f"unknown metric {metric!r}")
        rows = self._query(
            f"SELECT day, {metric} AS v FROM daily_metrics WHERE day BETWEEN ? AND ? AND {metric} IS NOT NULL"
            + (" AND complete = 1" if complete_only else "") + " ORDER BY day", (_day(start), _day(end)))
        return [(date.fromisoformat(r["day"]), r["v"]) for r in rows]

    def latest_day(self) -> Optional[date]:
        rows = self._query("SELECT MAX(day) AS d FROM daily_metrics")
        return date.fromisoformat(rows[0]["d"]) if rows and rows[0]["d"] else None

    # -- activities ---------------------------------------------------------------------------

    def upsert_activity(self, dto: Mapping[str, Any]) -> Optional[int]:
        """Store the training fields of a ``SummarizedActivityDTO``: no GPS, owner or profile fields.
        Returns the activity id, or None when the item has no id or start time."""
        activity_id, start = dto.get("activityId"), str(dto.get("startTimeLocal") or "").strip()
        if not isinstance(activity_id, int) or isinstance(activity_id, bool) or len(start) < 10:
            return None
        start_local = start.replace(" ", "T")[:16]
        activity_type = dto.get("activityType")
        type_key = activity_type.get("typeKey") if isinstance(activity_type, Mapping) else None
        row = {
            "activity_id": activity_id, "day": _day(start), "start_local": start_local,
            "type_key": type_key, "name": self._clean(dto.get("activityName")),
            "duration_s": _num(dto.get("duration")), "moving_duration_s": _num(dto.get("movingDuration")),
            "distance_m": _num(dto.get("distance")), "avg_hr_bpm": _num(dto.get("averageHR")),
            "max_hr_bpm": _num(dto.get("maxHR")), "training_load": _num(dto.get("activityTrainingLoad")),
            "aerobic_te": _num(dto.get("aerobicTrainingEffect")),
            "anaerobic_te": _num(dto.get("anaerobicTrainingEffect")),
            **{f"z{i}_s": _num(dto.get(f"hrTimeInZone_{i}")) for i in range(1, 6)},
            "updated_at": self._now(),
        }
        columns = list(row)
        updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c != "activity_id")
        with self._tx() as conn:
            conn.execute(f"INSERT INTO activities ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
                         f"ON CONFLICT (activity_id) DO UPDATE SET {updates}", list(row.values()))
        return activity_id

    def record_activities(self, dtos: Iterable[Any]) -> int:
        return sum(1 for dto in dtos or () if isinstance(dto, Mapping) and self.upsert_activity(dto) is not None)

    def activities(self, start: Any, end: Any) -> list[dict]:
        return self._query("SELECT * FROM activities WHERE day BETWEEN ? AND ? ORDER BY start_local",
                           (_day(start), _day(end)))

    # -- baselines ----------------------------------------------------------------------------

    def save_baselines(self, report: Mapping[str, Any]) -> int:
        """Store the per-metric stats of a ``trends.analyze`` / ``reports.trend_report`` result."""
        as_of, window = _day(report.get("as_of")), int(report.get("window_days") or 0)
        metrics = report.get("metrics") or {}
        now = self._now()
        saved = 0
        with self._tx() as conn:
            for metric, stats in metrics.items():
                if not isinstance(stats, Mapping) or not stats.get("days_with_data"):
                    continue
                conn.execute(
                    "INSERT INTO baselines (metric, as_of, window_days, days_with_data, latest, mean, sd, avg_7d, "
                    "avg_28d, z_latest, computed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (metric, as_of, window_days) DO UPDATE SET days_with_data = excluded.days_with_data, "
                    "latest = excluded.latest, mean = excluded.mean, sd = excluded.sd, avg_7d = excluded.avg_7d, "
                    "avg_28d = excluded.avg_28d, z_latest = excluded.z_latest, computed_at = excluded.computed_at",
                    (str(metric), as_of, window, int(stats["days_with_data"]), _num(stats.get("latest")),
                     _num(stats.get("baseline_mean")), _num(stats.get("baseline_sd")), _num(stats.get("avg_7d")),
                     _num(stats.get("avg_28d")), _num(stats.get("z_latest")), now))
                saved += 1
        return saved

    def latest_baseline(self, metric: str, *, window_days: Optional[int] = None,
                        on_or_before: Any = None) -> Optional[dict]:
        sql = "SELECT * FROM baselines WHERE metric = ?"
        params: list[Any] = [metric]
        if window_days is not None:
            sql += " AND window_days = ?"
            params.append(int(window_days))
        if on_or_before is not None:
            sql += " AND as_of <= ?"
            params.append(_day(on_or_before))
        rows = self._query(sql + " ORDER BY as_of DESC, computed_at DESC LIMIT 1", params)
        return rows[0] if rows else None

    # -- goals and constraints ----------------------------------------------------------------

    def add_goal(self, kind: str, title: str, *, sport: Optional[str] = None, target_date: Any = None,
                 target_value: Optional[float] = None, target_unit: Optional[str] = None,
                 notes: Optional[str] = None, status: str = "active") -> int:
        if status not in GOAL_STATUSES:
            raise ValueError(f"goal status must be one of {', '.join(GOAL_STATUSES)}")
        if not str(kind or "").strip() or not str(title or "").strip():
            raise ValueError("a goal needs a kind and a title")
        now = self._now()
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO goals (kind, title, sport, target_date, target_value, target_unit, status, notes, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (self._clean(str(kind).strip()), self._clean(str(title).strip()), self._clean(sport),
                 _day(target_date) if target_date else None, _num(target_value), self._clean(target_unit),
                 status, self._clean(notes), now, now))
            return _rowid(cur)

    def set_goal_status(self, goal_id: int, status: str) -> bool:
        if status not in GOAL_STATUSES:
            raise ValueError(f"goal status must be one of {', '.join(GOAL_STATUSES)}")
        with self._tx() as conn:
            cur = conn.execute("UPDATE goals SET status = ?, updated_at = ? WHERE id = ?",
                               (status, self._now(), int(goal_id)))
            return cur.rowcount == 1

    def goal(self, goal_id: int) -> Optional[dict]:
        rows = self._query("SELECT * FROM goals WHERE id = ?", (int(goal_id),))
        return rows[0] if rows else None

    def goals(self, status: Optional[str] = "active") -> list[dict]:
        if status is None:
            return self._query("SELECT * FROM goals ORDER BY id")
        return self._query("SELECT * FROM goals WHERE status = ? ORDER BY target_date IS NULL, target_date, id",
                           (status,))

    def set_constraint(self, key: str, value: Any) -> None:
        """A user constraint such as ``available_days``, ``max_session_min`` or ``injuries``; ``None``
        removes it. Values are stored as JSON."""
        key = str(key or "").strip()
        if not key:
            raise ValueError("constraint key is empty")
        with self._tx() as conn:
            if value is None:
                conn.execute("DELETE FROM constraints WHERE key = ?", (key,))
                return
            conn.execute("INSERT INTO constraints (key, value_json, updated_at) VALUES (?, ?, ?) ON CONFLICT (key) "
                         "DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                         (key, self._json(value), self._now()))

    def constraints(self) -> dict[str, Any]:
        return {r["key"]: json.loads(r["value_json"]) for r in self._query("SELECT * FROM constraints ORDER BY key")}

    # -- key/value state (active preset and similar) ------------------------------------------

    def set_value(self, key: str, value: Any) -> None:
        with self._tx() as conn:
            conn.execute("INSERT INTO kv (key, value_json, updated_at) VALUES (?, ?, ?) ON CONFLICT (key) "
                         "DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at",
                         (str(key), self._json(value), self._now()))

    def clear_value(self, key: str) -> bool:
        """Remove ``key``; True when it was there."""
        with self._tx() as conn:
            return conn.execute("DELETE FROM kv WHERE key = ?", (str(key),)).rowcount == 1

    def value(self, key: str, default: Any = None) -> Any:
        rows = self._query("SELECT value_json FROM kv WHERE key = ?", (str(key),))
        return json.loads(rows[0]["value_json"]) if rows else default

    # -- plans --------------------------------------------------------------------------------

    def create_plan(self, week_start: Any, sessions: Iterable[Session], *, preset_id: Optional[str] = None,
                    goal_id: Optional[int] = None, summary: Optional[str] = None, params: Any = None,
                    status: str = "active") -> int:
        """Store a plan and its sessions in one transaction. A new ``active`` plan supersedes the
        active plan of the same week. Each session gets a stable ``uid`` for calendar export."""
        if status not in PLAN_STATUSES:
            raise ValueError(f"plan status must be one of {', '.join(PLAN_STATUSES)}")
        week = _day(week_start)
        week_end = (date.fromisoformat(week) + timedelta(days=6)).isoformat()
        sessions = list(sessions)
        for s in sessions:
            if not str(s.title or "").strip():
                raise ValueError("every session needs a title")
            if not week <= _day(s.day) <= week_end:
                raise ValueError(f"session day {s.day} is outside the week {week}..{week_end}")
            if s.intensity is not None and s.intensity not in INTENSITIES:
                raise ValueError(f"intensity must be one of {', '.join(INTENSITIES)}")
        now = self._now()
        with self._tx() as conn:
            if status == "active":
                conn.execute("UPDATE plans SET status = 'superseded', updated_at = ? "
                             "WHERE week_start = ? AND status = 'active'", (now, week))
            cur = conn.execute(
                "INSERT INTO plans (goal_id, preset_id, week_start, status, summary, params_json, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (goal_id, preset_id, week, status, self._clean(summary), self._json(params), now, now))
            plan_id = _rowid(cur)
            for s in sessions:
                conn.execute(
                    "INSERT INTO plan_sessions (plan_id, day, slot, uid, sport, title, description, start_time, "
                    "duration_min, intensity, zone_low, zone_high, hr_low_bpm, hr_high_bpm, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (plan_id, _day(s.day), int(s.slot), f"{uuid.uuid4()}@{PLUGIN_ID}", self._clean(s.sport),
                     self._clean(s.title.strip()), self._clean(s.description), s.start_time, s.duration_min,
                     s.intensity, s.zone_low, s.zone_high, s.hr_low_bpm, s.hr_high_bpm, now))
        return plan_id

    def plan(self, plan_id: int) -> Optional[dict]:
        rows = self._query("SELECT * FROM plans WHERE id = ?", (int(plan_id),))
        if not rows:
            return None
        plan = rows[0]
        plan["params"] = json.loads(plan.pop("params_json")) if plan.get("params_json") else None
        plan["sessions"] = self._query("SELECT * FROM plan_sessions WHERE plan_id = ? ORDER BY day, slot",
                                       (plan["id"],))
        return plan

    def active_plan(self, week_start: Any) -> Optional[dict]:
        rows = self._query("SELECT id FROM plans WHERE week_start = ? AND status = 'active'", (_day(week_start),))
        return self.plan(rows[0]["id"]) if rows else None

    def set_plan_status(self, plan_id: int, status: str) -> bool:
        if status not in PLAN_STATUSES:
            raise ValueError(f"plan status must be one of {', '.join(PLAN_STATUSES)}")
        with self._tx() as conn:
            if status == "active":
                week = conn.execute("SELECT week_start FROM plans WHERE id = ?", (int(plan_id),)).fetchone()
                if week is None:
                    return False
                conn.execute("UPDATE plans SET status = 'superseded', updated_at = ? "
                             "WHERE week_start = ? AND status = 'active' AND id != ?",
                             (self._now(), week[0], int(plan_id)))
            cur = conn.execute("UPDATE plans SET status = ?, updated_at = ? WHERE id = ?",
                               (status, self._now(), int(plan_id)))
            return cur.rowcount == 1

    def sessions_on(self, day: Any) -> list[dict]:
        """Sessions of active plans on ``day``."""
        return self._query(
            "SELECT s.*, p.preset_id FROM plan_sessions s JOIN plans p ON p.id = s.plan_id "
            "WHERE s.day = ? AND p.status = 'active' ORDER BY s.slot", (_day(day),))

    def sessions_between(self, start: Any, end: Any) -> list[dict]:
        """Sessions of active plans from ``start`` to ``end`` (inclusive), in calendar order."""
        return self._query(
            "SELECT s.*, p.preset_id FROM plan_sessions s JOIN plans p ON p.id = s.plan_id "
            "WHERE s.day BETWEEN ? AND ? AND p.status = 'active' ORDER BY s.day, s.slot", (_day(start), _day(end)))

    def session(self, session_id: int) -> Optional[dict]:
        rows = self._query("SELECT * FROM plan_sessions WHERE id = ?", (int(session_id),))
        return rows[0] if rows else None

    def update_session(self, session_id: int, **changes: Any) -> bool:
        """Change a session's status, link its activity or rewrite its prescription (for scaled or
        swapped sessions). The ``uid`` never changes, so calendar exports update in place."""
        allowed = {"status", "activity_id", "sport", "title", "description", "start_time", "duration_min",
                   "intensity", "zone_low", "zone_high", "hr_low_bpm", "hr_high_bpm"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"cannot update {', '.join(sorted(unknown))}")
        if "status" in changes and changes["status"] not in SESSION_STATUSES:
            raise ValueError(f"session status must be one of {', '.join(SESSION_STATUSES)}")
        if changes.get("intensity") is not None and changes["intensity"] not in INTENSITIES:
            raise ValueError(f"intensity must be one of {', '.join(INTENSITIES)}")
        if not changes:
            return False
        values = [self._clean(v) for v in changes.values()]
        with self._tx() as conn:
            cur = conn.execute(
                f"UPDATE plan_sessions SET {', '.join(f'{k} = ?' for k in changes)}, updated_at = ? WHERE id = ?",
                (*values, self._now(), int(session_id)))
            return cur.rowcount == 1

    # -- adaptation log -----------------------------------------------------------------------

    def log_adaptation(self, day: Any, action: str, reason: str, *, session_id: Optional[int] = None,
                       rule_id: Optional[str] = None, preset_id: Optional[str] = None, readiness: Any = None,
                       before: Any = None, after: Any = None) -> int:
        """Record why a session was kept, scaled, swapped or skipped."""
        if action not in ADAPTATION_ACTIONS:
            raise ValueError(f"action must be one of {', '.join(ADAPTATION_ACTIONS)}")
        if not str(reason or "").strip():
            raise ValueError("an adaptation needs a reason")
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO adaptations (session_id, day, action, reason, rule_id, preset_id, readiness_json, "
                "before_json, after_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, _day(day), action, self._clean(str(reason).strip()), rule_id, preset_id,
                 self._json(readiness), self._json(before), self._json(after), self._now()))
            return _rowid(cur)

    def adaptations(self, *, start: Any = None, end: Any = None, session_id: Optional[int] = None,
                    limit: int = 50) -> list[dict]:
        sql = "SELECT * FROM adaptations WHERE 1 = 1"
        params: list[Any] = []
        if start is not None:
            sql += " AND day >= ?"
            params.append(_day(start))
        if end is not None:
            sql += " AND day <= ?"
            params.append(_day(end))
        if session_id is not None:
            sql += " AND session_id = ?"
            params.append(int(session_id))
        rows = self._query(sql + " ORDER BY day DESC, id DESC LIMIT ?", (*params, max(1, min(int(limit), 500))))
        for row in rows:
            for key in ("readiness", "before", "after"):
                blob = row.pop(f"{key}_json")
                row[key] = json.loads(blob) if blob else None
        return rows


# -- the profile's store --------------------------------------------------------------------------

_STORES: dict[str, Store] = {}
_STORES_LOCK = threading.Lock()


def open_store() -> Store:
    """The active profile's store, opened on first use through Hermes' ``plugin_db``.

    The path is resolved on every call (``plugin_data_dir`` follows the active profile), and one
    connection is kept per database file."""
    try:
        from plugins.plugin_storage import plugin_data_dir, plugin_db
    except Exception:
        raise StorageUnavailable("Local storage needs Hermes' plugin storage (plugins.plugin_storage).") from None
    try:
        path = str(plugin_data_dir(PLUGIN_ID) / DB_FILENAME)
    except FileNotFoundError:
        raise StorageUnavailable("The active Hermes profile no longer exists; nothing was stored.") from None
    with _STORES_LOCK:
        store = _STORES.get(path)
        if store is None:
            store = _STORES[path] = Store(plugin_db(PLUGIN_ID, DB_FILENAME), secrets=_known_secrets)
        return store


def _known_secrets() -> tuple[str, ...]:
    key = read_api_key()
    return (key,) if key else ()


def data_dir(*parts: str) -> Path:
    """``<HERMES_HOME>/plugin-data/garmin-trainer/<parts>``, created; for exported files."""
    try:
        from plugins.plugin_storage import plugin_data_dir
    except Exception:
        raise StorageUnavailable("Local storage needs Hermes' plugin storage (plugins.plugin_storage).") from None
    try:
        target = plugin_data_dir(PLUGIN_ID).joinpath(*parts)
    except FileNotFoundError:
        raise StorageUnavailable("The active Hermes profile no longer exists; nothing was stored.") from None
    target.mkdir(parents=True, exist_ok=True)
    return target


def close_all() -> None:
    with _STORES_LOCK:
        for store in _STORES.values():
            try:
                store.close()
            except Exception:
                pass
        _STORES.clear()
