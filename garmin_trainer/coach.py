"""The coaching layer: presets, plans, daily check-ins and calendar export.

Service functions take the runtime and the store explicitly, so the tools and the Desktop panel's
routes share one implementation. Garmin stays read-only: check-ins read fresh data through the same
incremental sync as ``garmin_sync_history``, and everything the coach decides is written only to the
local database (and, on export, an ``.ics`` file in the plugin's data folder).
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from typing import Any, Optional

from . import ics, planner, presets, readiness, storage, sync, training
from .client import AuthError, GarminError, NotConfiguredError
from .dates import parse_day
from .presets import Catalog, Preset
from .storage import Store

CALENDAR_FILE = "garmin-trainer.ics"
EXPORT_WEEKS = 4
WEEK_STARTS = ("monday", "sunday", "saturday")
LOG_ACTION = {"planned": "kept", "scaled": "scaled", "swapped": "swapped", "skipped": "skipped"}


def voice(preset: Preset, action: Optional[str] = None) -> dict:
    """How the model should speak: the active preset's persona, and its sample line for ``action``."""
    out = {"preset": preset.name, "tone": preset.persona["tone"], "style": preset.persona["style"],
           "avoid": preset.persona["avoid"]}
    if action:
        out["example"] = preset.persona["sample_lines"][action]
    return out


def week_starts_on(rt: Any, store: Optional[Store] = None) -> str:
    """The coach's first day of the week: the choice saved in onboarding (a constraint in the local
    database), else the ``week_starts_on`` plugin setting, else Monday."""
    chosen = store.constraints().get("week_starts_on") if store is not None else None
    value = str(chosen or rt.setting("week_starts_on", "monday") or "monday").strip().lower()
    return value if value in WEEK_STARTS else "monday"


def week_start_of(day: date, starts_on: str) -> date:
    first = planner.WEEKDAYS.index(starts_on)
    return day - timedelta(days=(day.weekday() - first) % 7)


# -- presets --------------------------------------------------------------------------------------

def preset_overview(store: Store, catalog: Catalog) -> dict:
    preset, note = presets.active(store, catalog)
    out: dict[str, Any] = {"active": preset.summary(), "presets": catalog.listing(),
                           "philosophy": preset.philosophy["summary"], "voice": voice(preset)}
    if note:
        out["note"] = note
    if catalog.errors:
        out["preset_file_errors"] = catalog.errors
    return out


def set_preset(store: Store, catalog: Catalog, preset_id: str) -> dict:
    preset = presets.set_active(store, catalog, preset_id)
    return {"active": preset.summary(), "philosophy": preset.philosophy["summary"],
            "readiness_notes": preset.readiness.get("notes"), "voice": voice(preset, "keep"),
            "note": "Plans already generated keep their sessions; check-ins from now on use this preset's rules."}


# -- plans ----------------------------------------------------------------------------------------

def _hr_zones(rt: Any) -> Optional[dict[int, tuple]]:
    """Zone bpm bounds from the user's Garmin settings, or None when unavailable."""
    try:
        from . import endpoints
        sets = training.zone_sets(endpoints.heart_rate_zones(rt.client()))
    except (AuthError, NotConfiguredError):
        raise
    except GarminError:
        return None
    default = training.zones_for(sets)
    if not default:
        return None
    return {z["zone"]: (z["low_bpm"], z["high_bpm"] or z["low_bpm"]) for z in default["zones"]}


def _int(args: dict, key: str) -> Optional[int]:
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not float(value).is_integer():
        raise ValueError(f"{key} must be a whole number")
    return int(value)


def generate_plan(rt: Any, store: Store, catalog: Catalog, args: dict, *, today: Optional[date] = None,
                  hr_zones: Any = "fetch") -> dict:
    today = today or rt.today()
    preset = catalog.get(args["preset_id"]) if args.get("preset_id") else presets.active(store, catalog)[0]
    saved = store.constraints()
    available = args.get("available_days") or saved.get("available_days")
    max_session = _int(args, "max_session_min") or saved.get("max_session_min")
    start_time = args.get("start_time") or saved.get("start_time")
    start = (parse_day(args["start_date"], today) if args.get("start_date")
             else planner.default_start(today, week_starts_on(rt, store)))
    req = planner.PlanRequest(
        start=start, weeks=_int(args, "weeks") or 1, days_per_week=_int(args, "days_per_week"),
        sport=str(args.get("sport") or saved.get("sport") or "running").strip().lower(),
        weekly_minutes=_int(args, "minutes_per_week"),
        recent_weekly_minutes=planner.recent_weekly_minutes(store, today),
        available_days=available, max_session_min=max_session, start_time=start_time,
        hr_zones=_hr_zones(rt) if hr_zones == "fetch" else hr_zones)
    weeks = planner.generate(preset, req)  # validates before anything is saved

    for key, value in (("available_days", args.get("available_days")), ("max_session_min", _int(args, "max_session_min")),
                       ("start_time", args.get("start_time")), ("sport", args.get("sport"))):
        if value is not None:
            store.set_constraint(key, value)
    goal_id = None
    goal_text = str(args.get("goal") or "").strip()
    if goal_text:
        match = next((g for g in store.goals() if g["title"].lower() == goal_text.lower()), None)
        goal_id = match["id"] if match else store.add_goal(
            "event" if args.get("target_date") else "general", goal_text, sport=req.sport,
            target_date=parse_day(args["target_date"], today) if args.get("target_date") else None)
    else:
        active_goals = store.goals()
        goal_id = active_goals[0]["id"] if active_goals else None

    plans = []
    for week_start, sessions, info in weeks:
        params = {"sport": req.sport, "days_per_week": req.days_per_week, "available_days": available,
                  "max_session_min": max_session, "recent_weekly_minutes": req.recent_weekly_minutes, **info}
        plan_id = store.create_plan(week_start, sessions, preset_id=preset.id, goal_id=goal_id,
                                    summary=f"{preset.name}: week {info['week']}"
                                            + (" (deload)" if info["deload"] else ""), params=params)
        plan = store.plan(plan_id) or {"sessions": []}
        plans.append({"plan_id": plan_id, **info, "sessions": [_session_view(x) for x in plan["sessions"]]})
    goal = store.goal(goal_id) if goal_id else None
    return {"preset": preset.summary(), "goal": goal["title"] if goal else None,
            "volume_basis": (f"{req.weekly_minutes} min/week as requested" if req.weekly_minutes else
                             f"recent {req.recent_weekly_minutes} min/week from synced activities"
                             if req.recent_weekly_minutes and req.recent_weekly_minutes >= 60 else
                             "no synced training history: a conservative default (sync history for a better start)"),
            "weeks": plans, "voice": voice(preset),
            "next": "Use coach_check_in each morning; coach_export_calendar puts the plan in a calendar."}


def _session_view(s: dict) -> dict:
    keys = ("id", "day", "title", "sport", "intensity", "duration_min", "zone_low", "zone_high", "hr_low_bpm",
            "hr_high_bpm", "start_time", "status", "description")
    return {k: s.get(k) for k in keys if s.get(k) is not None}


def week_view(store: Store, week_start: date) -> dict:
    """The active plan's sessions for the 7 days from ``week_start``, with each one's latest adaptation."""
    sessions = store.sessions_between(week_start, week_start + timedelta(days=6))
    out = []
    for s in sessions:
        view = _session_view(s)
        last = store.adaptations(session_id=s["id"], limit=1)
        if last:
            view["adaptation"] = {"action": last[0]["action"], "why": last[0]["reason"], "day": last[0]["day"]}
        out.append(view)
    plans = {s["plan_id"] for s in sessions}
    summary = None
    if len(plans) == 1:
        plan = store.plan(next(iter(plans)))
        summary = plan["summary"] if plan else None
    return {"week_start": week_start.isoformat(), "summary": summary, "sessions": out,
            "planned_minutes": sum(s.get("duration_min") or 0 for s in sessions if s.get("status") != "skipped")}


# -- check-in -------------------------------------------------------------------------------------

def _prescription(s: dict) -> dict:
    return {k: s.get(k) for k in readiness.PRESCRIPTION}


def check_in(rt: Any, store: Store, catalog: Catalog, *, day: Optional[date] = None, sync_first: bool = True,
             recheck: bool = False) -> dict:
    """Judge ``day``'s readiness with the active preset, adapt its planned sessions and log why."""
    today = rt.today()
    day = day or today
    out: dict[str, Any] = {"date": day.isoformat()}
    if sync_first and day == today:
        try:
            result = sync.sync(rt.client(), store, today, baselines=False, utc_to=rt.tz())
            out["synced"] = {"days_stored": result["days_stored"], "unavailable": result.get("unavailable")}
        except GarminError as exc:  # judge on stored data, and say why it may be stale
            out["sync_error"] = str(exc)
    preset, note = presets.active(store, catalog)
    if note:
        out["note"] = note
    decision = readiness.evaluate(preset, readiness.inputs_from_store(store, day))
    out["preset"] = preset.summary()
    out["readiness"] = decision.as_dict()
    results = []
    for s in store.sessions_on(day):
        history = store.adaptations(session_id=s["id"], limit=500)
        if history and not recheck:
            results.append({"session": _session_view(s), "already_checked_in": True,
                            "action": history[0]["action"], "why": history[0]["reason"]})
            continue
        original = history[-1]["before"] if history else _prescription(s)
        after = readiness.adjust(original, decision)
        store.update_session(s["id"], **{k: after[k] for k in readiness.PRESCRIPTION})
        action = LOG_ACTION[after["status"]]
        why = decision.why if action == decision.action else (
            "Rest day: nothing to change." if original.get("intensity") == "rest" else decision.why)
        store.log_adaptation(day, action, why, session_id=s["id"], rule_id=decision.rule_id, preset_id=preset.id,
                             readiness=decision.inputs, before=original, after=after)
        results.append({"session_id": s["id"], "action": action, "why": why,
                        "before": _session_view({**original, "day": s["day"]}),
                        "after": _session_view({**after, "day": s["day"]})})
    out["sessions"] = results
    if not results:
        out["note"] = (out.get("note", "") + " No session is planned for this day: the verdict is for "
                       "whatever the user decides to do.").strip()
    elif any(r.get("action") not in (None, "kept") and not r.get("already_checked_in") for r in results):
        out["calendar"] = "The plan changed: run coach_export_calendar to update the calendar."
    out["voice"] = voice(preset, decision.action)
    return out


# -- calendar -------------------------------------------------------------------------------------

def _calendar(rt: Any, store: Store, weeks: int, today: Optional[date], now: Optional[datetime]):
    if isinstance(weeks, bool) or not isinstance(weeks, int) or not 1 <= weeks <= 12:
        raise ValueError("weeks must be from 1 to 12")
    today = today or rt.today()
    start = week_start_of(today, week_starts_on(rt, store))
    end = start + timedelta(days=7 * weeks - 1)
    sessions = store.sessions_between(start, end)
    reasons = {}
    for s in sessions:
        last = store.adaptations(session_id=s["id"], limit=1)
        if last and last[0]["action"] != "kept":
            reasons[s["id"]] = last[0]["reason"]
    return start, end, sessions, ics.calendar(sessions, tz=rt.tz(), now=now, reasons=reasons)


def export_calendar(rt: Any, store: Store, *, weeks: int = EXPORT_WEEKS, today: Optional[date] = None,
                    now: Optional[datetime] = None) -> dict:
    """Write the active plans from the start of this week to ``weeks`` weeks ahead as an ``.ics``."""
    start, end, sessions, text = _calendar(rt, store, weeks, today, now)
    target = storage.data_dir("calendar") / CALENDAR_FILE
    partial = target.with_name(target.name + ".part")
    partial.write_text(text, encoding="utf-8", newline="")
    os.replace(partial, target)
    return {"path": str(target), "events": len(sessions), "range": f"{start}..{end}",
            "cancelled": sum(1 for s in sessions if s.get("status") == "skipped"),
            "how_to_use": "Import the file into your calendar app. Re-exporting updates the same events "
                          "(each session keeps its UID) instead of adding duplicates."}


def calendar_text(rt: Any, store: Store, *, weeks: int = EXPORT_WEEKS) -> str:
    """The ``.ics`` document itself, for the Desktop panel's download route."""
    return _calendar(rt, store, weeks, None, None)[3]
