"""iCalendar (RFC 5545) export of planned sessions.

Garmin's Personal API is read-only, so plans reach the user's calendar as an ``.ics`` file. Each
session keeps one ``UID`` for its whole life and its ``SEQUENCE`` grows with every change, so
re-importing or re-subscribing updates events in place instead of duplicating them; a skipped
session is exported as ``STATUS:CANCELLED`` so calendars remove it. Sessions with a start time are
written in UTC (no VTIMEZONE needed); the rest are all-day events.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Iterable, Mapping, Optional

PRODID = "-//jacobwiseberg//garmin-trainer//EN"
CALENDAR_NAME = "Garmin Trainer"
SEQUENCE_EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)
_INTENSITY_LABEL = {"rest": "rest", "recovery": "recovery", "easy": "easy", "moderate": "moderate",
                    "hard": "hard", "race": "race"}


def escape(text: Any) -> str:
    """TEXT value escaping (RFC 5545 3.3.11)."""
    return (str(text).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n"))


def fold(line: str) -> str:
    """Fold a content line at 75 octets without splitting a UTF-8 character (RFC 5545 3.1)."""
    out, current, size = [], "", 0
    for char in line:
        width = len(char.encode("utf-8"))
        limit = 75 if not out else 74  # continuation lines start with a space
        if size + width > limit:
            out.append(current)
            current, size = char, width
        else:
            current += char
            size += width
    out.append(current)
    return "\r\n ".join(out)


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _parse_stamp(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def summary(session: Mapping) -> str:
    bits = [str(session.get("title") or "Training")]
    detail = []
    if session.get("intensity"):
        detail.append(_INTENSITY_LABEL.get(session["intensity"], session["intensity"]))
    if session.get("duration_min"):
        detail.append(f"{session['duration_min']} min")
    if detail:
        bits.append(f"({', '.join(detail)})")
    return " ".join(bits)


def description(session: Mapping, reason: Optional[str] = None) -> str:
    lines = []
    if session.get("description"):
        lines.append(str(session["description"]))
    low, high = session.get("zone_low"), session.get("zone_high")
    if low and high:
        zone = f"Heart-rate zone {low}" if low == high else f"Heart-rate zones {low}-{high}"
        if session.get("hr_low_bpm") and session.get("hr_high_bpm"):
            zone += f" ({session['hr_low_bpm']}-{session['hr_high_bpm']} bpm)"
        lines.append(zone)
    status = session.get("status")
    if status and status != "planned":
        lines.append(f"Status: {status}" + (f" ({reason})" if reason else ""))
    lines.append("Planned by Garmin Trainer for Hermes.")
    return "\n".join(lines)


def event(session: Mapping, *, tz: tzinfo, stamp: datetime, reason: Optional[str] = None) -> list[str]:
    day = date.fromisoformat(str(session["day"]))
    updated = _parse_stamp(session.get("updated_at")) or stamp
    lines = ["BEGIN:VEVENT", f"UID:{session['uid']}", f"DTSTAMP:{_utc(stamp)}",
             f"LAST-MODIFIED:{_utc(updated)}",
             f"SEQUENCE:{max(0, int((updated - SEQUENCE_EPOCH).total_seconds()))}"]
    start_time = session.get("start_time")
    if start_time:
        hh, mm = (int(x) for x in str(start_time).split(":")[:2])
        start = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
        minutes = session.get("duration_min") or 30
        lines += [f"DTSTART:{_utc(start)}", f"DTEND:{_utc(start + timedelta(minutes=minutes))}"]
    else:
        lines += [f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
                  f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}",
                  "TRANSP:TRANSPARENT"]
    lines += [f"SUMMARY:{escape(summary(session))}", f"DESCRIPTION:{escape(description(session, reason))}",
              f"STATUS:{'CANCELLED' if session.get('status') == 'skipped' else 'CONFIRMED'}",
              "CATEGORIES:Training", "END:VEVENT"]
    return lines


def calendar(sessions: Iterable[Mapping], *, tz: tzinfo, now: Optional[datetime] = None,
             reasons: Optional[Mapping[int, str]] = None) -> str:
    """A complete VCALENDAR document with CRLF line endings."""
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             f"X-WR-CALNAME:{CALENDAR_NAME}"]
    for session in sorted(sessions, key=lambda s: (str(s["day"]), s.get("slot") or 0)):
        lines += event(session, tz=tz, stamp=stamp, reason=(reasons or {}).get(session.get("id")))
    lines.append("END:VCALENDAR")
    return "".join(fold(line) + "\r\n" for line in lines)
