"""Copy Garmin history into the local trainer database and refresh rolling baselines.

Read-only against Garmin: the same GET endpoints the tools use. A first sync backfills
``FIRST_SYNC_DAYS``; later syncs fetch from a few days before the newest stored day (watches can
sync late), so repeated syncs are cheap and idempotent. Only whitelisted fields are stored (see
``storage``): no GPS, no profile, no credentials.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional

from . import endpoints, reports, summaries, trends
from .client import GarminClient
from .storage import Store

FIRST_SYNC_DAYS = 90
MIN_SYNC_DAYS = 7
MAX_SYNC_DAYS = 365
OVERLAP_DAYS = 3  # refetch the last few stored days: a late watch sync can still change them
BASELINE_DAYS = 28
ACTIVITIES_PER_DAY = 4  # activity list budget for the window
MAX_ACTIVITIES = 1000
LAST_SYNC_KEY = "last_sync"


def window_days(store: Store, today: date, requested: Optional[int] = None) -> int:
    """How many days ending today to fetch: the request, else a backfill or an incremental top-up."""
    if requested is not None:
        return max(1, min(int(requested), MAX_SYNC_DAYS))
    latest = store.latest_day()
    if latest is None:
        return FIRST_SYNC_DAYS
    return max(MIN_SYNC_DAYS, min((today - latest).days + 1 + OVERLAP_DAYS, MAX_SYNC_DAYS))


def _rows(items: Any) -> Iterable[Mapping]:
    return (r for r in items or () if isinstance(r, Mapping))


def day_values(daily: Any = (), sleep: Any = (), hrv: Any = (), today_summary: Optional[Mapping] = None,
               utc_to=None) -> dict[str, dict[str, Any]]:
    """Per-day ``daily_metrics`` values from Garmin's range DTOs (and today's single-day summary)."""
    days: dict[str, dict[str, Any]] = {}

    def put(day: Any, **values: Any) -> None:
        parsed = summaries.parse_iso_day(day)
        if parsed is None:
            return
        row = days.setdefault(parsed.isoformat(), {})
        row.update({k: v for k, v in values.items() if v is not None})

    for row in _rows(daily):
        flat = summaries.daily_summary_v2(row)
        put(flat.get("date"), resting_hr_bpm=flat.get("resting_hr_bpm"), avg_stress=flat.get("avg_stress"),
            body_battery_high=flat.get("body_battery_high"), body_battery_low=flat.get("body_battery_low"),
            steps=flat.get("steps"), intensity_minutes=flat.get("intensity_minutes"))
    for row in _rows(sleep):
        seconds = row.get("sleepTimeSeconds")
        put(row.get("calendarDate"),
            sleep_hours=round(seconds / 3600, 2) if isinstance(seconds, (int, float)) and seconds > 0 else None,
            sleep_score=summaries.sleep_score(row))
    for row in _rows(hrv):
        status = str(row.get("status") or "").strip().upper()
        put(row.get("calendarDate"), hrv_ms=row.get("lastNightAvg"), hrv_weekly_avg_ms=row.get("weeklyAvg"),
            hrv_status=status if status and status not in ("NONE", "NO_STATUS") else None)
    if isinstance(today_summary, Mapping):
        flat = summaries.daily_summary(today_summary, utc_to)
        battery = flat.get("body_battery") or {}
        put(today_summary.get("calendarDate"), body_battery_wake=battery.get("at_wake"),
            synced_local=flat.get("last_sync_local"))
    return days


def compute_baselines(store: Store, as_of: date, *, window: int = BASELINE_DAYS) -> dict:
    """``trends.analyze`` over locally stored days, saved to ``baselines``. Running totals of
    unfinished days (steps, stress, Body Battery peak, intensity minutes) are left out, as in
    ``garmin_trends``."""
    start = as_of - timedelta(days=window - 1)
    series = {name: store.metric_series(name, start, as_of, complete_only=name in reports.CUMULATIVE_METRICS)
              for name in trends.METRICS}
    report = trends.analyze({k: v for k, v in series.items() if v}, as_of, window_days=window)
    report["saved"] = store.save_baselines(report)
    return report


def sync(client: GarminClient, store: Store, today: date, *, days: Optional[int] = None,
         baselines: bool = True, utc_to=None, now: Optional[datetime] = None) -> dict:
    """Fetch ``days`` days ending ``today`` into ``store``; returns what was stored."""
    span = window_days(store, today, days)
    start = today - timedelta(days=span - 1)
    limit = min(MAX_ACTIVITIES, max(20, span * ACTIVITIES_PER_DAY))
    fetched, failed = reports._gather({
        "daily": lambda: endpoints.daily_summaries(client, start, today),
        "sleep": lambda: endpoints.sleep(client, start, today),
        "hrv": lambda: endpoints.hrv(client, start, today),
        "today": lambda: endpoints.daily_summary(client, today),
        "activities": lambda: endpoints.activities(client, limit=limit, start=start, end=today),
    })
    values = day_values(fetched.get("daily"), fetched.get("sleep"), fetched.get("hrv"), fetched.get("today"), utc_to)
    for day, row in sorted(values.items()):
        store.upsert_daily(day, complete=date.fromisoformat(day) < today, **row)
    activities = store.record_activities(fetched.get("activities") or [])
    out: dict[str, Any] = {
        "range": f"{start}..{today}",
        "days_requested": span,
        "days_stored": len(values),
        "activities_stored": activities,
        "latest_day": (store.latest_day() or today).isoformat() if values else None,
    }
    if len(fetched.get("activities") or []) >= limit:
        out["activities_note"] = f"Read the newest {limit} activities of the window only."
    if baselines:
        report = compute_baselines(store, today)
        out["baselines"] = {"as_of": report["as_of"], "window_days": report["window_days"],
                            "metrics_saved": report["saved"], "flags": [f["text"] for f in report["flags"]]}
    if failed:
        out["unavailable"] = failed
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    store.set_value(LAST_SYNC_KEY, {"at": stamp, "range": out["range"], "days_stored": len(values),
                                    "activities_stored": activities})
    return out


def status(store: Store) -> dict:
    """What the local history holds, without contacting Garmin."""
    rows = store._query("SELECT COUNT(*) AS n, MIN(day) AS first, MAX(day) AS last FROM daily_metrics")[0]
    acts = store._query("SELECT COUNT(*) AS n FROM activities")[0]["n"]
    return {"days": rows["n"], "first_day": rows["first"], "last_day": rows["last"], "activities": acts,
            "last_sync": store.value(LAST_SYNC_KEY)}
