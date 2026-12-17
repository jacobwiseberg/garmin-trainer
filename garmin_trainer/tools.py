"""Model-facing tools. All read-only against Garmin; each returns a JSON string and never raises."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from statistics import mean
from typing import Any, Callable

from . import endpoints, reports, summaries, training
from .client import ApiError, GarminError
from .dates import ArgError, parse_day, resolve_range
from .runtime import RUNTIME
from .storage import StorageError

logger = logging.getLogger(__name__)

MAX_RANGE_DAYS = 93
FIT_MAX_BYTES = 50_000_000

_DATE = {"type": "string", "description": "A single day, YYYY-MM-DD, 'today' or 'yesterday'. Default today."}
_START = {"type": "string", "description": "First day of a range (YYYY-MM-DD). Use with end_date."}
_END = {"type": "string", "description": "Last day of a range (YYYY-MM-DD), inclusive. Default today."}
_DAYS = {"type": "integer", "minimum": 1, "maximum": MAX_RANGE_DAYS,
         "description": "Instead of dates: the last N days ending today."}
_RAW = {"type": "boolean", "description": "Also return Garmin's raw payload. Large; only when the summary lacks "
        "a field you need."}
_RANGE = {"date": _DATE, "start_date": _START, "end_date": _END, "days": _DAYS}
_ID = {"type": "integer", "description": "Garmin activity ID (from garmin_activities)."}


def _schema(name: str, description: str, properties: dict, required: tuple = ()) -> dict:
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(required)}}


def _tool(fn: Callable[[dict], dict]) -> Callable[..., str]:
    # Not functools.wraps: Hermes reads the handler signature, which must keep ``**kwargs``.
    def handler(args: dict | None = None, **_kwargs: Any) -> str:
        try:
            result = fn(dict(args or {}))
        except (ArgError, GarminError, StorageError) as exc:
            result = {"error": str(exc)}
        except (TypeError, ValueError) as exc:
            result = {"error": f"Invalid argument: {exc}"}
        except Exception as exc:
            logger.exception("garmin tool %s failed", fn.__name__)
            result = {"error": f"Unexpected error in the Garmin plugin ({type(exc).__name__})."}
        return json.dumps(result, ensure_ascii=False)
    handler.__name__ = handler.__qualname__ = fn.__name__
    handler.__doc__ = fn.__doc__
    return handler


def _range(args: dict, default_days: int = 1, max_days: int = MAX_RANGE_DAYS):
    return resolve_range(args, RUNTIME.today(), default_days=default_days, max_days=max_days)


def _with_raw(result: dict, args: dict, raw: Any) -> dict:
    if args.get("raw"):
        result["raw"] = raw
    return result


def _dicts(rows: Any) -> list[dict]:
    return [r for r in rows or [] if isinstance(r, dict)]


def _avg(values: list) -> Any:
    numbers = [v for v in values if isinstance(v, (int, float))]
    return round(mean(numbers)) if numbers else None


# -- handlers -----------------------------------------------------------------------------------

@_tool
def today(args: dict) -> dict:
    day = parse_day(args.get("date") or "today", RUNTIME.today())
    return reports.today(RUNTIME.client(), day)


def _one_night(args: dict, start, end) -> dict:
    return {} if start == end else {"detail_note": f"detail covers one night: {end}, the last day of the range."}


@_tool
def sleep(args: dict) -> dict:
    start, end = _range(args)
    if args.get("detail"):
        raw = endpoints.sleep_night(RUNTIME.client(), end)
        if not raw or not raw.get("sleepTimeSeconds"):
            return {"date": end.isoformat(), "note": f"No sleep recorded for the night ending {end}."}
        result = {**summaries.sleep(raw), "detail": summaries.sleep_detail(raw), **_one_night(args, start, end)}
        return _with_raw(result, args, raw)
    rows = _dicts(endpoints.sleep(RUNTIME.client(), start, end))
    nights = summaries.sorted_by_date(summaries.sleep(r) for r in rows)
    result: dict = {"nights": nights}
    if len(nights) > 1:
        seconds = [r.get("sleepTimeSeconds") for r in rows if (r.get("sleepTimeSeconds") or 0) > 0]
        result["average"] = {"total_sleep_hmm": summaries.hmm(_avg(seconds)) if seconds else None,
                             "score": _avg([n.get("score") for n in nights])}
    if not nights:
        result["note"] = f"No sleep recorded for {start}..{end}."
    return _with_raw(result, args, rows)


@_tool
def hrv(args: dict) -> dict:
    start, end = _range(args)
    if args.get("detail"):
        raw = endpoints.hrv_night(RUNTIME.client(), end)
        summary = raw.get("hrvSummary") if raw and isinstance(raw.get("hrvSummary"), dict) else None
        if not raw or (not summary and not raw.get("hrvReadings")):
            return {"date": end.isoformat(), "note": f"No overnight HRV for the night ending {end} (it needs a "
                    "compatible watch worn during sleep)."}
        result = {**(summaries.hrv(summary) if summary else {"date": end.isoformat()}),
                  "overnight": summaries.hrv_night(raw), **_one_night(args, start, end)}
        return _with_raw(result, args, raw)
    rows = _dicts(endpoints.hrv(RUNTIME.client(), start, end))
    result: dict = {"days": summaries.sorted_by_date(summaries.hrv(r) for r in rows)}
    if not rows:
        result["note"] = "No HRV data (HRV is measured overnight and needs a compatible watch worn during sleep)."
    return _with_raw(result, args, rows)


@_tool
def body_battery(args: dict) -> dict:
    start, end = _range(args)
    rows = _dicts(endpoints.body_battery(RUNTIME.client(), start, end))
    tz = RUNTIME.tz()
    events = start == end or bool(args.get("include_events"))
    days = summaries.sorted_by_date(summaries.body_battery(r, tz, events=events) for r in rows)
    return _with_raw({"days": days}, args, rows)


@_tool
def stress(args: dict) -> dict:
    start, end = _range(args)
    rows = _dicts(endpoints.stress(RUNTIME.client(), start, end))
    days = summaries.sorted_by_date(summaries.stress(r) for r in rows)
    result: dict = {"scale": "0-100: 0-25 rest, 26-50 low, 51-75 medium, 76-100 high", "days": days}
    if len(days) > 1:
        result["average_stress"] = _avg([d.get("avg_stress") for d in days])
    return _with_raw(result, args, rows)


@_tool
def steps(args: dict) -> dict:
    start, end = _range(args)
    rows = _dicts(endpoints.steps(RUNTIME.client(), start, end))
    days = summaries.sorted_by_date(summaries.steps(r) for r in rows)
    result: dict = {"days": days}
    if len(days) > 1:
        counts = [d["steps"] for d in days if isinstance(d.get("steps"), int)]
        result["total_steps"] = sum(counts)
        result["daily_average"] = _avg(counts)
        result["days_goal_met"] = sum(1 for d in days if (d.get("goal_pct") or 0) >= 100)
    return _with_raw(result, args, rows)


@_tool
def heart_rate(args: dict) -> dict:
    start, end = _range(args)
    client = RUNTIME.client()
    if start == end:
        raw = endpoints.heart_rate(client, start)
        if not isinstance(raw, dict):
            return {"note": f"No heart rate data for {start}."}
        return _with_raw(summaries.heart_rate(raw, RUNTIME.tz(), hourly=bool(args.get("hourly"))), args, raw)
    rows = _dicts(endpoints.daily_summaries(client, start, end))
    keys = ("date", "resting_hr_bpm", "min_hr_bpm", "max_hr_bpm")
    days = summaries.sorted_by_date(
        {k: v for k, v in summaries.daily_summary_v2(r).items() if k in keys} for r in rows)
    result = {"days": days, "average_resting_hr_bpm": _avg([d.get("resting_hr_bpm") for d in days])}
    return _with_raw(result, args, rows)


@_tool
def activities(args: dict) -> dict:
    limit = max(1, min(int(args.get("limit") or 10), 100))
    start = end = None
    if any(args.get(k) for k in ("start_date", "end_date", "days", "date")):
        start, end = _range(args, max_days=3660)
    rows = _dicts(endpoints.activities(
        RUNTIME.client(), limit=limit, start=start, end=end,
        activity_type=str(args.get("activity_type") or "").strip(), search=str(args.get("search") or "").strip()))
    result: dict = {"activities": [summaries.activity(r) for r in rows]}
    if len(rows) == limit:
        result["note"] = f"Showing the newest {limit}; narrow the dates or raise limit for more."
    return _with_raw(result, args, rows)


def _activity_id(args: dict) -> int:
    try:
        value = int(args.get("activity_id"))
    except (TypeError, ValueError):
        raise ArgError("activity_id must be a Garmin activity ID (a positive integer).") from None
    if value <= 0:
        raise ArgError("activity_id must be a positive integer.")
    return value


@_tool
def activity(args: dict) -> dict:
    raw = endpoints.activity(RUNTIME.client(), _activity_id(args))
    if not isinstance(raw, dict):
        return {"error": "Garmin returned no data for this activity."}
    result = summaries.activity_detail(raw)
    result.update(reports.activity_zones(RUNTIME.client(), raw))
    return _with_raw(result, args, raw)


def _download_dir() -> Path:
    from plugins.plugin_storage import plugin_data_dir
    target = plugin_data_dir("garmin-trainer") / "activity-files"
    target.mkdir(parents=True, exist_ok=True)
    return target


@_tool
def activity_fit(args: dict) -> dict:
    activity_id = _activity_id(args)
    dest = _download_dir() / f"{activity_id}.zip"
    if dest.exists() and dest.stat().st_size > 0:
        return {"path": str(dest), "bytes": dest.stat().st_size, "cached": True}
    size = RUNTIME.client().download(endpoints.activity_file_path(activity_id), dest, max_bytes=FIT_MAX_BYTES)
    with dest.open("rb") as fh:
        is_zip = fh.read(2) == b"PK"
    if not is_zip:
        dest.unlink(missing_ok=True)
        raise ApiError("Garmin did not return a ZIP archive for this activity.")
    return {"path": str(dest), "bytes": size,
            "content": "ZIP with the original file (usually <id>_ACTIVITY.fit; .gpx or .tcx for imported activities)"}


@_tool
def body(args: dict) -> dict:
    start, end = _range(args, default_days=30, max_days=366)
    client = RUNTIME.client()
    weights = _dicts(endpoints.weight(client, start, end))
    water = _dicts(endpoints.hydration(client, start, end))
    result = {
        "range": f"{start}..{end}",
        "weight": summaries.sorted_by_date(summaries.weight(w) for w in weights),
        "hydration": [h for h in summaries.sorted_by_date(summaries.hydration(d) for d in water)
                      if h.get("intake_ml")],
    }
    if not result["weight"]:
        result["note"] = "No weight entries in this range (they come from a scale or manual entries)."
    return _with_raw(result, args, {"weight": weights, "hydration": water})


@_tool
def trends(args: dict) -> dict:
    days = max(14, min(int(args.get("days") or 28), 120))
    threshold = float(args.get("threshold_pct") or 10.0)
    as_of = RUNTIME.today()
    if args.get("as_of"):
        as_of = min(parse_day(args["as_of"], as_of), as_of)
    return reports.trend_report(RUNTIME.client(), as_of, days, flag_pct=max(1.0, threshold))


@_tool
def training_load(args: dict) -> dict:
    days = max(1, min(int(args.get("days") or 7), 28))
    today_ = RUNTIME.today()
    as_of = min(parse_day(args["as_of"], today_), today_) if args.get("as_of") else today_
    return reports.training_load(RUNTIME.client(), as_of, days, ends_today=as_of == today_)


@_tool
def fitness_age(args: dict) -> dict:
    day = parse_day(args.get("date") or "today", RUNTIME.today())
    raw = endpoints.fitness_age(RUNTIME.client(), day)
    result = {"as_of": day.isoformat(), **training.fitness_age(raw)}
    return _with_raw(result, args, raw)


# -- registration table ---------------------------------------------------------------------------


@_tool
def sync_history(args: dict) -> dict:
    """Copy Garmin history into the local trainer database and refresh baselines."""
    from . import storage, sync
    days = args.get("days")
    if days is not None and (isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= sync.MAX_SYNC_DAYS):
        raise ValueError(f"days must be an integer from 1 to {sync.MAX_SYNC_DAYS}")
    store = storage.open_store()
    if args.get("status_only"):
        return sync.status(store)
    result = sync.sync(RUNTIME.client(), store, RUNTIME.today(), days=days,
                       baselines=args.get("baselines", True) is not False, utc_to=RUNTIME.tz())
    result["stored_in"] = "<HERMES_HOME>/plugin-data/garmin-trainer/trainer.db (local, unencrypted)"
    return _hinted(result, store)


def _coach():
    from . import coach, presets, storage
    return coach, storage.open_store(), presets.load()


def _hinted(result: dict, store: Any) -> dict:
    """Add the one-time setup nudge while onboarding is unfinished."""
    from . import onboarding
    hint = onboarding.suggestion(RUNTIME, store)
    if hint:
        result["setup"] = hint
    return result


# Argument names a credential could arrive under. The onboarding tool takes none of them.
_SECRET_ARG = ("key", "token", "secret", "password", "bearer", "credential", "auth")


def _secret_in(args: dict) -> bool:
    from . import onboarding
    known = tuple(k for k in (RUNTIME.api_key(),) if k)
    for name, value in args.items():
        lowered = str(name).lower()
        if lowered != "verify_key" and any(word in lowered for word in _SECRET_ARG):
            return True
        values = value if isinstance(value, (list, tuple)) else [value]
        if any(onboarding.looks_like_secret(v, known=known) for v in values if isinstance(v, str)):
            return True
    return False


@_tool
def onboarding_status(args: dict) -> dict:
    """Guided setup: where the user is, the next step, and the profile, preset, key check and first sync."""
    from . import onboarding
    coach, store, catalog = _coach()
    out: dict[str, Any] = {}
    if _secret_in(args):
        # Never use, store or repeat it; the rest of the call is ignored too.
        return {"refused": True, "warning": onboarding.KEY_IN_CHAT_WARNING,
                "onboarding": onboarding.status(RUNTIME, store, catalog)}
    if args.get("reset"):
        onboarding.reset(store)
    if "skip" in args:
        onboarding.skip(store, bool(args["skip"]))
    if str(args.get("preset_id") or "").strip():
        out["preset"] = onboarding.choose_preset(store, catalog, str(args["preset_id"]))
    fields = {k: args.get(k) for k in ("goal", "days_per_week", "week_starts_on", "available_days", "sport")}
    fields["notes"] = args.get("constraints")
    if any(v not in (None, "", []) for v in fields.values()):
        out["profile"] = onboarding.save_profile(RUNTIME, store, **fields)
    if args.get("verify_key"):
        out["key_check"] = onboarding.verify_key(RUNTIME, store)
    if args.get("initial_sync"):
        out["initial_sync"] = onboarding.initial_sync(RUNTIME, store, catalog,
                                                      build_plan=args.get("build_plan", True) is not False)
        out["initial_sync"].pop("onboarding", None)
    state = onboarding.status(RUNTIME, store, catalog)
    out = {"checklist": onboarding.checklist(state), **out, "onboarding": state}
    if state["current_step"] == "api_key":
        out["how_to_add_key"] = {"steps": list(onboarding.KEY_STEPS), "where": list(onboarding.KEY_WHERE)}
    out["assistant_rules"] = ("Never ask the user to type or paste the API key into this chat, and never repeat one. "
                              "Point them to a secure field from how_to_add_key, then call this tool with "
                              "verify_key=true.")
    return out


@_tool
def set_preset(args: dict) -> dict:
    """Show the coach presets, or switch the active one."""
    coach, store, catalog = _coach()
    if not str(args.get("preset_id") or "").strip():
        return _hinted(coach.preset_overview(store, catalog), store)
    return _hinted(coach.set_preset(store, catalog, str(args["preset_id"])), store)


@_tool
def generate_plan(args: dict) -> dict:
    """Generate and save weekly training plans from the active preset."""
    coach, store, catalog = _coach()
    from . import chat
    result = coach.generate_plan(RUNTIME, store, catalog, args)
    return _hinted({"summary": chat.plan_summary(result["weeks"]), **result}, store)


@_tool
def check_in(args: dict) -> dict:
    """Judge today's readiness and adapt today's planned session."""
    coach, store, catalog = _coach()
    day = parse_day(args["date"], RUNTIME.today()) if args.get("date") else None
    from . import chat
    result = coach.check_in(RUNTIME, store, catalog, day=day, sync_first=args.get("sync", True) is not False,
                            recheck=bool(args.get("recheck")))
    return _hinted({"summary": chat.check_in_summary(result), **result}, store)


@_tool
def export_calendar(args: dict) -> dict:
    """Write the plan to an .ics calendar file."""
    coach, store, _catalog = _coach()
    weeks = args.get("weeks", coach.EXPORT_WEEKS)
    return coach.export_calendar(RUNTIME, store, weeks=weeks)


TOOLS: tuple[tuple[str, dict, Callable[..., str], str], ...] = (
    ("garmin_today", _schema(
        "garmin_today",
        "Today's (or one day's) overview from the user's Garmin watch: last night's sleep and sleep score, "
        "overnight HRV and its status, Body Battery (now, at wake, high/low), stress, steps vs goal, resting "
        "heart rate and the most recent activity. Start here for 'how did I sleep', 'am I recovered', "
        "'should I train today'. Today's totals stop at the watch's last sync (synced_local); when "
        "freshness_note is present, low steps or stress mean an old sync, not inactivity; day_totals_note means "
        "Garmin has not finished processing the newest sync.",
        {"date": _DATE}), today, "⌚"),
    ("garmin_sleep", _schema(
        "garmin_sleep",
        "Sleep per night: total, stages (deep/light/REM/awake), sleep score, bedtime and wake time, overnight "
        "heart rate, respiration, SpO2. A night is filed under the date the user woke up. Ranges up to 93 days. "
        "detail: true for one night explains the score: each component (duration, deep/light/REM %, awakenings, "
        "restlessness, sleep stress) with Garmin's rating and optimal range, the ones rated below GOOD, the "
        "respiration range, and sleep need or naps when Garmin has them. Garmin gives no stage timeline.",
        {**_RANGE, "detail": {"type": "boolean", "description": "One night (date, or the last day of a range) "
                              "in detail. Use for 'why did I sleep badly'; pair with garmin_hrv detail."},
         "raw": _RAW}), sleep, "😴"),
    ("garmin_hrv", _schema(
        "garmin_hrv",
        "Overnight heart rate variability (RMSSD, ms) per day with Garmin's HRV status (BALANCED, UNBALANCED, "
        "LOW, POOR) and the user's personal balanced range. The status rates the 7-day average, not last "
        "night: last_night_vs_range tells where the single night falls. HRV is individual: compare with the "
        "user's own baseline, not population norms. detail: true for one night adds the overnight curve: "
        "30-minute averages (local time) from Garmin's 5-minute readings, first vs second half of the night and "
        "the lowest and highest window.",
        {**_RANGE, "detail": {"type": "boolean", "description": "One night (date, or the last day of a range) "
                              "with the overnight HRV curve."},
         "raw": _RAW}), hrv, "💓"),
    ("garmin_body_battery", _schema(
        "garmin_body_battery",
        "Body Battery energy estimate (0-100) per day: charged, drained, highest, lowest and latest (from a "
        "few points per day), plus the events that moved it when Garmin includes them.",
        {**_RANGE, "include_events": {"type": "boolean", "description": "Events for every day of a range."},
         "raw": _RAW}), body_battery, "🔋"),
    ("garmin_stress", _schema(
        "garmin_stress",
        "Garmin stress score (0-100, from heart rate variability while awake) per day with time in high, "
        "medium, low and rest stress.",
        {**_RANGE, "raw": _RAW}), stress, "🧘"),
    ("garmin_steps", _schema(
        "garmin_steps",
        "Daily steps, step goal and distance; totals and average for ranges.",
        {**_RANGE, "raw": _RAW}), steps, "👣"),
    ("garmin_heart_rate", _schema(
        "garmin_heart_rate",
        "Heart rate. One day: resting, min, max, 7-day resting average and optionally the hourly mean. A "
        "range: resting/min/max per day.",
        {**_RANGE, "hourly": {"type": "boolean", "description": "Single day only: mean bpm per local hour."},
         "raw": _RAW}), heart_rate, "❤️"),
    ("garmin_activities", _schema(
        "garmin_activities",
        "List or search the user's recorded activities (newest first): type, date, distance, duration, pace "
        "or speed, heart rate, training effect and load, HR zones. Filter by dates, type or text.",
        {**_RANGE,
         "activity_type": {"type": "string", "description": "Type key: running, cycling, swimming, walking, "
                           "hiking, fitness_equipment (gym), or a specific one such as strength_training, "
                           "indoor_cycling, treadmill_running. A type Garmin's filter rejects is matched "
                           "among the newest 400 activities."},
         "search": {"type": "string", "description": "Text in the activity name or description."},
         "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "Default 10."},
         "raw": _RAW}), activities, "🏃"),
    ("garmin_activity", _schema(
        "garmin_activity",
        "Full detail of one activity by ID: pace, heart rate, cadence, power, running dynamics, training "
        "effect and load, stamina, perceived effort, temperature, split summaries, and time in each heart-rate "
        "zone (minutes, % of zoned time and the zone's bpm range, hr_zones).",
        {"activity_id": _ID, "raw": _RAW}, ("activity_id",)), activity, "📊"),
    ("garmin_activity_fit", _schema(
        "garmin_activity_fit",
        "Download one activity's original file (a ZIP, usually containing a .fit) into the Hermes plugin "
        "data folder and return its local path, for lap or second-by-second analysis with other tools.",
        {"activity_id": _ID}, ("activity_id",)), activity_fit, "💾"),
    ("garmin_body", _schema(
        "garmin_body",
        "Body composition and hydration: weight (kg), BMI, body fat, water, muscle and bone mass per day, and "
        "logged water intake. Default the last 30 days; up to 366.",
        {"start_date": _START, "end_date": _END,
         "days": {**_DAYS, "maximum": 366}, "raw": _RAW}), body, "⚖️"),
    ("garmin_trends", _schema(
        "garmin_trends",
        "Deterministic baselines for HRV, resting heart rate, sleep, sleep score, stress, Body Battery, steps "
        "and intensity minutes over the last N days: mean, 7-day vs 28-day change, z-score of the latest "
        "value against the user's own baseline, and plain-language flags such as 'overnight HRV 18% below "
        "baseline'. Call this before drawing conclusions about recovery, fatigue or progress.",
        {"days": {"type": "integer", "minimum": 14, "maximum": 120, "description": "Window, default 28."},
         "threshold_pct": {"type": "number", "description": "Minimum % change to flag, default 10."},
         "as_of": {"type": "string", "description": "Analyse as of this day instead of today (YYYY-MM-DD)."}}),
     trends, "📈"),
    ("garmin_training_load", _schema(
        "garmin_training_load",
        "Training intensity by heart-rate zone: minutes in zones 1-5 summed over the activities of the last N "
        "days (default 7) with each zone's bpm range, the share of easy (1-2), moderate (3) and hard (4-5) time, "
        "the same against the weekly average of the 4 weeks before, time per activity type, intensity minutes "
        "vs the weekly goal, and flags such as 'Zone 4-5 time 2.1x your 4-week weekly average' or '92% of time "
        "in zones 1-2'. Use for 'how hard did I train this week', intensity distribution, polarized or "
        "zone-2 training, or a sudden jump in load. Daily recovery metrics are in garmin_trends.",
        {"days": {"type": "integer", "minimum": 1, "maximum": 28, "description": "Window, default 7."},
         "as_of": {"type": "string", "description": "Last day of the window instead of today (YYYY-MM-DD)."}}),
     training_load, "🔥"),
    ("garmin_fitness_age", _schema(
        "garmin_fitness_age",
        "Garmin's fitness age against the user's actual age, the previous and best achievable fitness age, and "
        "the inputs behind it (vigorous days and vigorous minutes per week, resting heart rate, BMI or body fat), "
        "each with Garmin's target and, in to_improve, the ones to work on first. Use for 'what's my fitness "
        "age', 'how fit am I for my age' or what would improve it.",
        {"date": {**_DATE, "description": "The latest fitness age as of this day (YYYY-MM-DD). Default today."},
         "raw": _RAW}), fitness_age, "🎯"),
    ("garmin_sync_history", _schema(
        "garmin_sync_history",
        "Copy the user's Garmin history (daily sleep, HRV and status, resting heart rate, Body Battery, stress, "
        "steps, intensity minutes and activities' training fields) into the plugin's local database and refresh "
        "28-day baselines. The first run backfills 90 days; later runs fetch only the days since the last sync. "
        "Use before planning or check-ins, or when the user asks to sync or back up their history. "
        "status_only reports what is stored without contacting Garmin.",
        {"days": {"type": "integer", "minimum": 1, "maximum": 365,
                  "description": "Fetch this many days ending today instead of the automatic window."},
         "baselines": {"type": "boolean", "description": "Recompute baselines after syncing (default true)."},
         "status_only": {"type": "boolean", "description": "Only report what the local history holds."}}),
     sync_history, "💾"),
    ("coach_set_preset", _schema(
        "coach_set_preset",
        "Coach presets: without preset_id, list them (The Physiologist, The Drill Sergeant, Minimum Effective "
        "Dose, Injury-Averse and any user presets) with the active one and its voice; with preset_id, make it "
        "the active coach. The preset decides the persona and tone to answer in, the training philosophy used "
        "for plans and the readiness rules used for check-ins.",
        {"preset_id": {"type": "string", "description": "Preset to activate, e.g. 'injury-averse'. Omit to list."}}),
     set_preset, "🎭"),
    ("coach_generate_plan", _schema(
        "coach_generate_plan",
        "Generate and save 1-8 weeks of training sessions from the active preset's philosophy (intensity split, "
        "sessions and hard sessions per week, spacing, long session, progression and deloads), sized from the "
        "user's recent synced training volume. Replaces the active plan of the same weeks. Sessions get target "
        "heart-rate zones (and bpm from the user's Garmin zones). Run garmin_sync_history first for a better "
        "volume estimate. Constraints given here are remembered for later plans.",
        {"goal": {"type": "string", "description": "What the plan is for, e.g. 'Half marathon in March'."},
         "target_date": {"type": "string", "description": "Goal date (YYYY-MM-DD), if any."},
         "sport": {"type": "string", "enum": ["running", "cycling", "swimming", "strength", "general"]},
         "weeks": {"type": "integer", "minimum": 1, "maximum": 8, "description": "Default 1."},
         "days_per_week": {"type": "integer", "minimum": 1, "maximum": 7,
                           "description": "Training days; limited by the preset's range."},
         "minutes_per_week": {"type": "integer", "minimum": 30, "maximum": 3000,
                              "description": "Week 1 volume instead of the synced history."},
         "available_days": {"type": "array", "items": {"type": "string"},
                            "description": "Weekdays the user can train, e.g. ['sun', 'tue', 'thu']."},
         "max_session_min": {"type": "integer", "minimum": 20, "maximum": 600},
         "start_time": {"type": "string", "description": "Usual start time HH:MM, for calendar events."},
         "start_date": {"type": "string", "description": "First day of week 1 (YYYY-MM-DD). Default: today if "
                                                         "the week starts today, else the next week start."},
         "preset_id": {"type": "string", "description": "Use this preset for the plan without switching."}}),
     generate_plan, "🗓️"),
    ("coach_check_in", _schema(
        "coach_check_in",
        "Daily check-in: sync the latest Garmin data, compare last night's HRV, resting heart rate, sleep and "
        "Body Battery at wake with the user's own baseline using the active preset's readiness rules, and keep, "
        "scale, swap or skip today's planned session. Saves the adjusted session and logs why. Answer in the "
        "returned voice, quote the reason and the numbers, and never push through illness signs.",
        {"date": {"type": "string", "description": "Day to judge (default today)."},
         "recheck": {"type": "boolean", "description": "Re-judge a session already checked in today."},
         "sync": {"type": "boolean", "description": "Fetch fresh data first (default true)."}}),
     check_in, "✅"),
    ("coach_export_calendar", _schema(
        "coach_export_calendar",
        "Write the active training plan (from the start of this week, 4 weeks by default) to an .ics calendar "
        "file in the plugin's data folder and return its path. Re-exporting updates the same events instead of "
        "duplicating them; skipped sessions are exported as cancelled. Garmin's API is read-only, so this is "
        "how plans reach a calendar.",
        {"weeks": {"type": "integer", "minimum": 1, "maximum": 12, "description": "Weeks to include."}}),
     export_calendar, "📆"),
    ("coach_onboarding_status", _schema(
        "coach_onboarding_status",
        "Guided first-run setup for the Garmin coach, available before a key is saved. Without arguments: the "
        "four steps (API key, coach preset, goal and training week, first history sync), which are done, and "
        "what to do next. With arguments it also does steps: preset_id chooses the coach; goal, days_per_week, "
        "week_starts_on, available_days, sport and constraints save the profile; verify_key tests the saved key "
        "read-only; initial_sync runs the first 90-day sync, computes baselines and (build_plan) plans the "
        "first week. It never takes the API key: the user enters it in a secure field (how_to_add_key), "
        "never in the chat.",
        {"preset_id": {"type": "string", "description": "Coach preset to choose, e.g. 'injury-averse'."},
         "goal": {"type": "string", "description": "Primary goal, e.g. '10k in March'."},
         "days_per_week": {"type": "integer", "minimum": 1, "maximum": 7},
         "week_starts_on": {"type": "string", "enum": ["monday", "sunday", "saturday"]},
         "available_days": {"type": "array", "items": {"type": "string"},
                            "description": "Weekdays the user can train, e.g. ['sun', 'tue', 'thu']."},
         "sport": {"type": "string", "enum": ["running", "cycling", "swimming", "strength", "general"]},
         "constraints": {"type": "string", "description": "Free-text limits, e.g. 'left knee: no downhill'."},
         "verify_key": {"type": "boolean", "description": "Test the saved key with a read-only call."},
         "initial_sync": {"type": "boolean", "description": "Run the first history sync and compute baselines."},
         "build_plan": {"type": "boolean", "description": "With initial_sync: also plan the first week (default true)."},
         "skip": {"type": "boolean", "description": "true hides setup reminders; false shows them again."},
         "reset": {"type": "boolean", "description": "Restart the walkthrough (data, coach and plans are kept)."}}),
     onboarding_status, "🧭"),
)

# Usable before a key is saved: setup must be reachable by a brand-new user.
NO_KEY_TOOLS = frozenset({"coach_onboarding_status"})
