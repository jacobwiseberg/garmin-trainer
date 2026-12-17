"""Weekly training plans from a preset's philosophy: deterministic, so the same inputs give the same
plan and the model explains the plan instead of inventing it.

Volume starts from the user's recent weekly training time (stored activities), grows by at most the
preset's weekly increase, and drops to the deload share every ``deload_every_weeks`` weeks. Sessions
are spread over the available days; the long session goes on the last training day; hard sessions are
spaced by the preset's ``min_days_between_hard``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping, Optional, Sequence

from .presets import Preset
from .readiness import ZONES
from .storage import Session

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SPORTS = ("running", "cycling", "swimming", "strength", "general")
DEFAULT_SESSION_MIN = 40
MIN_SESSION_MIN = 20
HARD_SESSION_MIN = (25, 75)
MAX_WEEKS = 8

_NOUN = {"running": "run", "cycling": "ride", "swimming": "swim", "strength": "strength session",
         "general": "aerobic session"}
_HARD = {
    "running": "Intervals: warm up, 5 x 3 min in zone 4-5 with 2 min easy, cool down",
    "cycling": "Intervals: warm up, 5 x 4 min in zone 4-5 with 3 min easy spinning, cool down",
    "swimming": "Main set: 8 x 100 m hard with 30 s rest, easy warm-up and cool-down",
    "strength": "Heavy compound lifts: 4-5 sets of 3-6 reps, full rest between sets",
    "general": "Intervals: warm up, 6 x 2 min hard with 2 min easy, cool down",
}
_TEMPO = {
    "running": "Tempo: 20 min steady in zone 3 between an easy warm-up and cool-down",
    "cycling": "Tempo: 2 x 15 min in zone 3 with 5 min easy between",
    "swimming": "Threshold: 4 x 200 m steady with 30 s rest",
    "strength": "Circuit: moderate loads, 3 rounds, controlled tempo",
    "general": "Tempo: 20 min steady, comfortably hard",
}


class PlanError(ValueError):
    """Invalid plan request; the message is safe to show the user and the model."""


@dataclass(frozen=True)
class PlanRequest:
    start: date
    weeks: int = 1
    days_per_week: Optional[int] = None
    sport: str = "running"
    weekly_minutes: Optional[float] = None  # explicit target for week 1
    recent_weekly_minutes: Optional[float] = None  # from stored activities
    available_days: Optional[Sequence[str]] = None
    max_session_min: Optional[int] = None
    start_time: Optional[str] = None  # HH:MM, local
    hr_zones: Optional[Mapping[int, tuple]] = None


def _round5(value: float) -> int:
    return max(5, int(5 * round(value / 5)))


def parse_days(days: Optional[Sequence[str]]) -> list[int]:
    """Weekday names (or 3-letter abbreviations) as Monday=0 indices, sorted."""
    if not days:
        return list(range(7))
    out = set()
    for name in days:
        key = str(name).strip().lower()[:3]
        match = [i for i, d in enumerate(WEEKDAYS) if d.startswith(key)] if len(key) == 3 else []
        if not match:
            raise PlanError(f"Unknown weekday {name!r}; use names such as monday or sun.")
        out.add(match[0])
    return sorted(out)


def _spread(options: list[date], n: int) -> list[date]:
    if n >= len(options):
        return list(options)
    step = len(options) / n
    return [options[int(i * step)] for i in range(n)]


def _pick_hard(days: list[date], long_day: Optional[date], count: int, gap: int, rest_after: bool) -> list[date]:
    candidates = [d for d in days if d != long_day]
    chosen: list[date] = []

    def free_after(d: date) -> bool:
        return (d + timedelta(days=1)) not in days

    order = sorted(candidates, key=lambda d: (rest_after and not free_after(d), d))
    for d in order:
        if len(chosen) >= count:
            break
        if all(abs((d - c).days) >= max(gap, 1) for c in chosen) and \
                (long_day is None or abs((d - long_day).days) >= max(1, min(gap, 2))):
            chosen.append(d)
    return sorted(chosen)


def week_volume(preset: Preset, req: PlanRequest, week_index: int, sessions: int) -> int:
    """Planned minutes for week ``week_index`` (1-based)."""
    prog = preset.philosophy["progression"]
    if req.weekly_minutes:
        base = float(req.weekly_minutes)
    elif req.recent_weekly_minutes and req.recent_weekly_minutes >= 60:
        base = float(req.recent_weekly_minutes) * (1 + prog["weekly_volume_increase_pct_max"] / 100)
    else:
        base = float(sessions * DEFAULT_SESSION_MIN)
    growth = 1 + prog["weekly_volume_increase_pct_max"] / 100
    deload_every = prog.get("deload_every_weeks")
    builds = week_index - 1 - (((week_index - 1) // deload_every) if deload_every else 0)
    minutes = base * growth ** max(0, builds)
    if deload_every and week_index % deload_every == 0:
        minutes *= prog["deload_volume_pct"] / 100
    return _round5(minutes)


def _hr(zone_low: Optional[int], zone_high: Optional[int], hr_zones) -> tuple[Optional[int], Optional[int]]:
    if hr_zones and zone_low in hr_zones and zone_high in hr_zones:
        return hr_zones[zone_low][0], hr_zones[zone_high][1]
    return None, None


def _session(day: date, kind: str, minutes: Optional[int], req: PlanRequest, deload: bool) -> Session:
    noun = _NOUN[req.sport]
    intensity = {"easy": "easy", "long": "easy", "hard": "hard", "tempo": "moderate", "recovery": "recovery"}[kind]
    low, high = ZONES[intensity]
    if kind == "long":
        low, high = 1, 2
    title = {"easy": f"Easy {noun}", "long": f"Long {noun}", "hard": f"Hard {noun}", "tempo": f"Tempo {noun}",
             "recovery": f"Recovery {noun}"}[kind]
    description = {"easy": "Conversational effort in zone 1-2.", "long": "Steady and easy, zone 1-2 throughout.",
                   "hard": _HARD[req.sport], "tempo": _TEMPO[req.sport],
                   "recovery": "Very easy, zone 1, or mobility."}[kind]
    if req.sport == "strength" and kind in ("easy", "long", "recovery"):
        description = "Easy aerobic work or mobility between strength days; zone 1-2."
    if deload:
        description += " Deload week: keep it comfortable."
    hr_low, hr_high = _hr(low, high, req.hr_zones)
    return Session(day=day, title=title, sport=req.sport, description=description, start_time=req.start_time,
                   duration_min=minutes, intensity=intensity, zone_low=low, zone_high=high,
                   hr_low_bpm=hr_low, hr_high_bpm=hr_high)


def plan_week(preset: Preset, req: PlanRequest, week_index: int) -> tuple[date, list[Session], dict]:
    """The sessions of week ``week_index`` (1-based) and how they were derived."""
    phil = preset.philosophy
    week_start = req.start + timedelta(days=7 * (week_index - 1))
    allowed = parse_days(req.available_days)
    options = [week_start + timedelta(days=i) for i in range(7) if (week_start + timedelta(days=i)).weekday() in allowed]
    spw = phil["sessions_per_week"]
    wanted = req.days_per_week if req.days_per_week else round((spw["min"] + spw["max"]) / 2)
    max_days = 7 - phil["recovery"]["rest_days_per_week_min"]
    n = max(1, min(int(wanted), spw["max"], max_days, len(options)))
    days = _spread(options, n)
    prog = phil["progression"]
    deload = bool(prog.get("deload_every_weeks") and week_index % prog["deload_every_weeks"] == 0)
    total = week_volume(preset, req, week_index, n)
    cap = req.max_session_min

    long_day = days[-1] if phil.get("long_session_max_pct_of_week") and n >= 3 else None
    # Leave at least one easy day besides the long one; a deload week keeps at most one hard session.
    others = n - (1 if long_day else 0)
    hard_count = 0 if n < 2 else min(phil["hard_sessions_per_week_max"], max(1, others - 1))
    if deload:
        hard_count = min(hard_count, 1)
    hard_days = _pick_hard(days, long_day, hard_count, phil["min_days_between_hard"],
                           phil["recovery"]["after_hard_day"] == "rest")
    tempo_day = None
    if not deload and phil["intensity_distribution"]["moderate_pct"] >= 10 and n >= 5:
        tempo_day = next((d for d in days if d not in hard_days and d != long_day), None)

    avg = total / n
    long_min = min(total * phil["long_session_max_pct_of_week"] / 100, avg * 1.8) if long_day else 0
    hard_min = min(max(avg, HARD_SESSION_MIN[0]), HARD_SESSION_MIN[1])
    fixed = long_min + hard_min * len(hard_days) + (avg if tempo_day else 0)
    easy_days = [d for d in days if d not in hard_days and d != long_day and d != tempo_day]
    easy_min = max(MIN_SESSION_MIN, (total - fixed) / len(easy_days)) if easy_days else 0

    sessions = []
    for d in days:
        kind = "long" if d == long_day else "hard" if d in hard_days else "tempo" if d == tempo_day else "easy"
        minutes = {"long": long_min, "hard": hard_min, "tempo": avg, "easy": easy_min}[kind]
        if cap:
            minutes = min(minutes, cap)
        sessions.append(_session(d, kind, _round5(minutes), req, deload))
    planned = sum(s.duration_min or 0 for s in sessions)
    info = {"week": week_index, "week_start": week_start.isoformat(), "deload": deload, "sessions": n,
            "hard_sessions": len(hard_days), "target_minutes": total, "planned_minutes": planned}
    return week_start, sessions, info


def validate_request(req: PlanRequest) -> None:
    if not 1 <= req.weeks <= MAX_WEEKS:
        raise PlanError(f"weeks must be from 1 to {MAX_WEEKS}")
    if req.sport not in SPORTS:
        raise PlanError(f"sport must be one of {', '.join(SPORTS)}")
    if req.days_per_week is not None and not 1 <= req.days_per_week <= 7:
        raise PlanError("days_per_week must be from 1 to 7")
    if req.max_session_min is not None and not MIN_SESSION_MIN <= req.max_session_min <= 600:
        raise PlanError(f"max_session_min must be from {MIN_SESSION_MIN} to 600")
    if req.weekly_minutes is not None and not 30 <= req.weekly_minutes <= 3000:
        raise PlanError("minutes_per_week must be from 30 to 3000")
    if req.start_time is not None:
        hh, _, mm = str(req.start_time).partition(":")
        if not (hh.isdigit() and mm.isdigit() and int(hh) < 24 and int(mm) < 60 and len(mm) == 2):
            raise PlanError("start_time must be HH:MM (24 h)")
    parse_days(req.available_days)


def generate(preset: Preset, req: PlanRequest) -> list[tuple[date, list[Session], dict]]:
    validate_request(req)
    return [plan_week(preset, req, i) for i in range(1, req.weeks + 1)]


def recent_weekly_minutes(store: Any, today: date, weeks: int = 4) -> Optional[float]:
    """Average weekly training time over the last ``weeks`` full weeks of stored activities."""
    start = today - timedelta(days=7 * weeks)
    rows = store.activities(start, today - timedelta(days=1))
    if not rows:
        return None
    return round(sum((r.get("duration_s") or 0) for r in rows) / 60 / weeks, 1)


def default_start(today: date, week_starts_on: str = "monday") -> date:
    """Today when the week starts today, else the next week start."""
    first = WEEKDAYS.index(week_starts_on) if week_starts_on in WEEKDAYS else 0
    ahead = (first - today.weekday()) % 7
    return today + timedelta(days=ahead)
