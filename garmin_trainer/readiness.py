"""Readiness: today's recovery markers against the user's own baseline, judged by a preset's rules.

Pure and deterministic. :func:`inputs_from_store` turns the local history into the values the
rules test; :func:`evaluate` picks the most severe matching rule (skip > swap > scale > keep; the
first rule in the file wins a tie); :func:`adjust` applies the decision to a planned session.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import mean
from typing import Any, Mapping, Optional

from .presets import ACTIONS, INTENSITIES, Preset

BASELINE_DAYS = 28
MIN_BASELINE_POINTS = 5
LOOKBACK_DAYS = 7  # the longest ``for_days`` a rule may use
VERDICTS = {"keep": "green", "scale": "amber", "swap": "amber", "skip": "red"}
# The heart-rate zones each intensity trains in, for capped or swapped sessions.
ZONES = {"recovery": (1, 1), "easy": (1, 2), "moderate": (3, 3), "hard": (4, 5), "race": (4, 5)}


@dataclass
class Decision:
    action: str
    why: str
    rule_id: Optional[str] = None
    adjust: dict = field(default_factory=dict)
    swap_to: Optional[str] = None
    duration_pct: Optional[int] = None
    matched: list = field(default_factory=list)  # every matching rule id, most severe first
    inputs: dict = field(default_factory=dict)
    missing_data: bool = False

    @property
    def verdict(self) -> str:
        return VERDICTS[self.action]

    def as_dict(self) -> dict:
        out = {"verdict": self.verdict, "action": self.action, "why": self.why, "rule_id": self.rule_id,
               "matched_rules": self.matched, "inputs": self.inputs}
        if self.adjust:
            out["adjust"] = self.adjust
        if self.swap_to:
            out["swap_to"] = self.swap_to
        if self.duration_pct:
            out["duration_pct"] = self.duration_pct
        if self.missing_data:
            out["missing_data"] = True
        return out


# -- inputs ---------------------------------------------------------------------------------------

def _baseline(values: list[float]) -> Optional[float]:
    return mean(values) if len(values) >= MIN_BASELINE_POINTS else None


def day_inputs(row: Optional[Mapping], hrv_base: Optional[float], rhr_base: Optional[float]) -> dict:
    """The rule inputs for one stored day (``daily_metrics`` row)."""
    row = row or {}
    out: dict[str, Any] = {}
    hrv, rhr = row.get("hrv_ms"), row.get("resting_hr_bpm")
    if hrv is not None and hrv_base:
        out["hrv_vs_baseline_pct"] = round(100 * (hrv - hrv_base) / hrv_base, 1)
    if rhr is not None and rhr_base is not None:
        out["resting_hr_vs_baseline_bpm"] = round(rhr - rhr_base, 1)
    for name in ("body_battery_wake", "sleep_hours", "sleep_score"):
        if row.get(name) is not None:
            out[name] = row[name]
    if row.get("hrv_status"):
        out["hrv_status"] = str(row["hrv_status"]).upper()
    return out


def inputs_from_store(store: Any, day: date) -> list[dict]:
    """Rule inputs for the last ``LOOKBACK_DAYS`` days ending ``day``, oldest first. Baselines are
    the mean of the ``BASELINE_DAYS`` stored days before ``day`` (at least ``MIN_BASELINE_POINTS``),
    so the day being judged never counts in its own baseline."""
    start = day - timedelta(days=BASELINE_DAYS)
    hrv_base = _baseline([v for _d, v in store.metric_series("hrv_ms", start, day - timedelta(days=1))])
    rhr_base = _baseline([v for _d, v in store.metric_series("resting_hr_bpm", start, day - timedelta(days=1))])
    rows = {r["day"]: r for r in store.daily_range(day - timedelta(days=LOOKBACK_DAYS - 1), day)}
    days = [day - timedelta(days=LOOKBACK_DAYS - 1 - i) for i in range(LOOKBACK_DAYS)]
    out = []
    for d in days:
        values = day_inputs(rows.get(d.isoformat()), hrv_base, rhr_base)
        values["day"] = d.isoformat()
        out.append(values)
    if hrv_base is not None:
        out[-1]["hrv_baseline_ms"] = round(hrv_base, 1)
    if rhr_base is not None:
        out[-1]["resting_hr_baseline_bpm"] = round(rhr_base, 1)
    return out


# -- rules ----------------------------------------------------------------------------------------

def _holds(cond: Mapping, value: Any) -> bool:
    if value is None:
        return False
    op, threshold = cond["op"], cond["value"]
    if op == "in":
        return str(value).upper() in threshold
    return {"<": value < threshold, "<=": value <= threshold, ">": value > threshold,
            ">=": value >= threshold}[op]


def _matches(rule: Mapping, history: list[dict]) -> bool:
    for cond in rule["when"]:
        span = int(cond.get("for_days") or 1)
        days = history[-span:]
        if len(days) < span or not all(_holds(cond, d.get(cond["metric"])) for d in days):
            return False
    return True


RULE_INPUTS = ("hrv_vs_baseline_pct", "resting_hr_vs_baseline_bpm", "body_battery_wake", "sleep_hours",
               "sleep_score", "hrv_status")


def evaluate(preset: Preset, history: list[dict]) -> Decision:
    """The decision for the last day of ``history`` (rule inputs per day, oldest first)."""
    today = dict(history[-1]) if history else {}
    shown = {k: v for k, v in today.items() if k != "day"}
    rules = preset.readiness["rules"]
    if not any(today.get(k) is not None for k in RULE_INPUTS):
        fallback = preset.readiness["missing_data"]
        return Decision(action=fallback["action"], why=fallback["why"], rule_id="missing-data",
                        adjust=dict(fallback.get("adjust") or {}), swap_to=fallback.get("swap_to"),
                        duration_pct=fallback.get("duration_pct"), inputs=shown, missing_data=True)
    hits = [r for r in rules if _matches(r, history)]
    hits.sort(key=lambda r: -ACTIONS.index(r["action"]))  # stable: file order within a severity
    if not hits:
        return Decision(action="keep", why="All readiness markers are within this preset's thresholds.",
                        inputs=shown)
    top = hits[0]
    return Decision(action=top["action"], why=top["why"], rule_id=top["id"], adjust=dict(top.get("adjust") or {}),
                    swap_to=top.get("swap_to"), duration_pct=top.get("duration_pct"),
                    matched=[r["id"] for r in hits], inputs=shown)


# -- applying a decision to a session -------------------------------------------------------------

PRESCRIPTION = ("title", "sport", "description", "duration_min", "intensity", "zone_low", "zone_high",
                "hr_low_bpm", "hr_high_bpm", "status")


def _round5(minutes: float) -> int:
    return max(5, int(5 * round(minutes / 5)))


def _rank(intensity: Optional[str]) -> int:
    return INTENSITIES.index(intensity) if intensity in INTENSITIES else INTENSITIES.index("easy")


def _zones(session: dict, intensity: str, hr_zones: Optional[Mapping[int, tuple]]) -> None:
    low, high = ZONES.get(intensity, (None, None))
    session["zone_low"], session["zone_high"] = low, high
    if hr_zones and low and high and low in hr_zones and high in hr_zones:
        session["hr_low_bpm"], session["hr_high_bpm"] = hr_zones[low][0], hr_zones[high][1]
    else:
        session["hr_low_bpm"] = session["hr_high_bpm"] = None


def adjust(session: Mapping, decision: Decision, *,
           hr_zones: Optional[Mapping[int, tuple]] = None) -> dict:
    """The session's prescription after ``decision`` (only the fields in ``PRESCRIPTION``)."""
    out = {k: session.get(k) for k in PRESCRIPTION}
    intensity = out.get("intensity") or "easy"
    duration = out.get("duration_min")
    if intensity == "rest" or decision.action == "keep":
        out["status"] = "planned"
        return out
    if decision.action == "skip":
        out["status"] = "skipped"
        return out
    if decision.action == "scale":
        pct = decision.adjust.get("duration_pct")
        if pct and duration:
            out["duration_min"] = _round5(duration * pct / 100)
        cap = decision.adjust.get("max_intensity")
        if cap and _rank(intensity) > _rank(cap):
            out["intensity"] = cap
            _zones(out, cap, hr_zones)
            out["title"] = f"{out['title']} (capped at {cap})"
        out["status"] = "scaled"
        return out
    # swap
    target = decision.swap_to or "easy"
    sport = out.get("sport") or "session"
    out["intensity"] = target
    if target == "rest":
        out.update(title="Rest day", duration_min=None, zone_low=None, zone_high=None, hr_low_bpm=None,
                   hr_high_bpm=None, description=f"Swapped from: {session.get('title')}")
    else:
        pct = decision.duration_pct or (60 if _rank(intensity) >= _rank("hard") else 80)
        out["duration_min"] = _round5(duration * pct / 100) if duration else 30
        out["title"] = f"{'Recovery' if target == 'recovery' else 'Easy'} {sport}".strip()
        out["description"] = f"Swapped from: {session.get('title')}"
        _zones(out, target, hr_zones)
    out["status"] = "swapped"
    return out
