"""Short, phone-friendly lines for chat: the verdict first, one session per line, no tables.

Tools put these in a ``summary`` block that the skill tells the model to lead with; ``/garmin`` prints
them as plain text (a slash command's output reaches terminals and messaging apps too, so no Markdown).
Weekday and month names are fixed English abbreviations, not the server's locale.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Mapping, Optional

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# The readiness decision ("keep") and what was done to a session ("kept") share one label.
ACTION_LABEL = {"keep": "Keep", "kept": "Keep", "scale": "Scale", "scaled": "Scale",
                "swap": "Swap", "swapped": "Swap", "skip": "Skip", "skipped": "Skip"}


def short_day(value: Any) -> str:
    """``2026-11-08`` -> ``Sun 8 Nov``."""
    try:
        d = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return f"{_WEEKDAYS[d.weekday()]} {d.day} {_MONTHS[d.month - 1]}"


def _zones(s: Mapping[str, Any]) -> Optional[str]:
    low, high = s.get("zone_low"), s.get("zone_high")
    if not low:
        return None
    return f"Z{low}" if not high or high == low else f"Z{low}–{high}"


def session_line(s: Mapping[str, Any], *, with_day: bool = True) -> str:
    """``Sun 8 Nov · Easy run · 40 min · Z1–2`` (status appended when it is not ``planned``)."""
    parts = [short_day(s["day"])] if with_day and s.get("day") else []
    parts.append(str(s.get("title") or "Session"))
    if s.get("duration_min"):
        parts.append(f"{s['duration_min']} min")
    if zones := _zones(s):
        parts.append(zones)
    if s.get("status") not in (None, "planned"):
        parts.append(str(s["status"]))  # scaled, swapped, skipped, done
    return " · ".join(parts)


def _signed(value: Any, unit: str, digits: int = 0) -> Optional[str]:
    if not isinstance(value, (int, float)):
        return None
    number = round(value, digits) if digits else round(value)
    sign = "+" if number > 0 else "−" if number < 0 else "±"
    return f"{sign}{abs(number)}{unit}"


def metrics_line(inputs: Mapping[str, Any]) -> str:
    """The readiness inputs in one line: ``HRV −18% · resting HR +8 bpm · sleep 7:05 h (82) · Body Battery 78``."""
    parts = []
    if (hrv := _signed(inputs.get("hrv_vs_baseline_pct"), "%")) is not None:
        parts.append(f"HRV {hrv} vs baseline")
    if (rhr := _signed(inputs.get("resting_hr_vs_baseline_bpm"), " bpm")) is not None:
        parts.append(f"resting HR {rhr}")
    hours = inputs.get("sleep_hours")
    if isinstance(hours, (int, float)):
        minutes = round(hours * 60)
        sleep = f"sleep {minutes // 60}:{minutes % 60:02d} h"
        if isinstance(inputs.get("sleep_score"), (int, float)):
            sleep += f" ({round(inputs['sleep_score'])})"
        parts.append(sleep)
    if isinstance(inputs.get("body_battery_wake"), (int, float)):
        parts.append(f"Body Battery {round(inputs['body_battery_wake'])} at wake")
    return " · ".join(parts) if parts else "No readiness data for this day yet."


def check_in_summary(result: Mapping[str, Any]) -> dict:
    """The verdict first: ``Swap: <why>``, today's session before → after, then the numbers."""
    decision = result.get("readiness") or {}
    out: dict[str, Any] = {"headline": f"{ACTION_LABEL.get(decision.get('action'), 'Keep')}: "
                                       f"{decision.get('why') or 'no readiness rule matched.'}"}
    lines = []
    for r in result.get("sessions") or []:
        if r.get("already_checked_in"):
            lines.append(f"{session_line(r['session'], with_day=False)} (already checked in: "
                         f"{ACTION_LABEL.get(r.get('action'), r.get('action'))})")
        elif r.get("action") in (None, "kept"):
            lines.append(session_line(r["after"], with_day=False))
        else:
            lines.append(f"{session_line(r['before'], with_day=False)} → {session_line(r['after'], with_day=False)}")
    if lines:
        out["session"] = lines
    out["metrics"] = metrics_line(decision.get("inputs") or {})
    return out


def plan_summary(weeks: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Per week: ``Week 1 from Sun 8 Nov: 4 sessions, 160 min, 1 hard`` and one line per session."""
    out = []
    for w in weeks:
        sessions = list(w.get("sessions") or [])
        minutes = sum(s.get("duration_min") or 0 for s in sessions)
        hard = sum(1 for s in sessions if s.get("intensity") == "hard")
        head = f"Week {w.get('week', 1)} from {short_day(w['week_start'])}: {len(sessions)} sessions, {minutes} min"
        if hard:
            head += f", {hard} hard"
        if w.get("deload"):
            head += " (deload)"
        out.append({"headline": head, "sessions": [session_line(s) for s in sessions]})
    return out
