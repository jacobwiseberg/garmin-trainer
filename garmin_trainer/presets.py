"""Coach presets: persona, training philosophy and readiness rules, as validated JSON files.

Built-in presets ship in ``presets/`` next to this package. Users can add their own, or replace a
built-in, with ``*.json`` files in ``<HERMES_HOME>/plugin-data/garmin-trainer/presets/``. A user
file may set ``"extends": "<built-in id>"`` to start from a built-in and change only some fields
(objects merge key by key; lists and values replace). Invalid user files are skipped with an error
message instead of breaking the plugin; invalid built-ins are a bug and raise.

The active preset is stored in the trainer database (``kv`` key ``active_preset``).

Readiness rules are data, not code: each rule lists conditions that must all hold (on the last
``for_days`` days, when given) and the action it triggers. Evaluating them is the readiness
engine's job; this module only guarantees every rule is well formed.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from .runtime import PLUGIN_ID

BUILTIN_DIR = Path(__file__).resolve().parent.parent / "presets"
DEFAULT_PRESET = "physiologist"
ACTIVE_KEY = "active_preset"
SCHEMA = 1
MAX_FILE_BYTES = 64_000
MAX_RULES = 30

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")

# Severity order: when several rules match, the most severe action wins.
ACTIONS = ("keep", "scale", "swap", "skip")
INTENSITIES = ("rest", "recovery", "easy", "moderate", "hard", "race")
HRV_STATUSES = ("BALANCED", "UNBALANCED", "LOW", "POOR")

# Readiness inputs a rule may test, with their type and the range a threshold may take.
METRICS: dict[str, tuple[str, tuple[float, float] | None]] = {
    "hrv_vs_baseline_pct": ("number", (-100, 100)),      # last night's HRV vs baseline mean, %
    "resting_hr_vs_baseline_bpm": ("number", (-30, 30)),  # today's resting HR minus baseline mean
    "body_battery_wake": ("number", (0, 100)),
    "sleep_hours": ("number", (0, 14)),
    "sleep_score": ("number", (0, 100)),
    "hrv_status": ("status", None),                        # Garmin's 7-day HRV status
}
NUMBER_OPS = ("<", "<=", ">", ">=")


class PresetError(ValueError):
    """An invalid or unknown preset; the message is safe to show the user and the model."""


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    tagline: str
    persona: dict
    philosophy: dict
    readiness: dict
    source: str = "builtin"  # "builtin", or the user file's name
    data: dict = field(default_factory=dict, repr=False, compare=False)

    def summary(self) -> dict:
        return {"id": self.id, "name": self.name, "tagline": self.tagline, "source": self.source}


@dataclass
class Catalog:
    presets: dict[str, Preset]
    errors: list[str] = field(default_factory=list)

    def get(self, preset_id: str) -> Preset:
        key = str(preset_id or "").strip().lower()
        if key not in self.presets:
            raise PresetError(f"Unknown preset {preset_id!r}. Available: {', '.join(sorted(self.presets))}.")
        return self.presets[key]

    def listing(self) -> list[dict]:
        return [p.summary() for p in sorted(self.presets.values(), key=lambda p: (p.source != "builtin", p.name))]


# -- validation -----------------------------------------------------------------------------------

class _Errors(list):
    def need(self, ok: bool, message: str) -> bool:
        if not ok:
            self.append(message)
        return ok


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _text(errs: _Errors, data: Mapping, key: str, where: str, *, limit: int = 400, required: bool = True) -> None:
    value = data.get(key)
    if value is None and not required:
        return
    errs.need(isinstance(value, str) and 0 < len(value.strip()) <= limit,
              f"{where}.{key} must be a non-empty string of at most {limit} characters")


def _texts(errs: _Errors, data: Mapping, key: str, where: str, *, max_items: int = 12) -> None:
    value = data.get(key)
    errs.need(isinstance(value, list) and 0 < len(value) <= max_items
              and all(isinstance(v, str) and 0 < len(v.strip()) <= 200 for v in value),
              f"{where}.{key} must be a list of 1-{max_items} short strings")


def _number(errs: _Errors, data: Mapping, key: str, where: str, low: float, high: float, *,
            integer: bool = True, required: bool = True) -> None:
    value = data.get(key)
    if value is None and not required:
        return
    ok = _is_num(value) and low <= float(value) <= high and (not integer or float(value).is_integer())
    errs.need(ok, f"{where}.{key} must be {'an integer' if integer else 'a number'} from {low:g} to {high:g}")


def _keys(errs: _Errors, data: Any, where: str, required: set[str], optional: Iterable[str] = ()) -> bool:
    if not errs.need(isinstance(data, Mapping), f"{where} must be an object"):
        return False
    missing = required - set(data)
    unknown = set(data) - required - set(optional)
    errs.need(not missing, f"{where} is missing {', '.join(sorted(missing))}")
    errs.need(not unknown, f"{where} has unknown field(s) {', '.join(sorted(unknown))}")
    return True


def _validate_adjust(errs: _Errors, data: Any, where: str) -> None:
    if not _keys(errs, data, where, set(), {"duration_pct", "max_intensity"}):
        return
    errs.need(bool(data), f"{where} needs duration_pct and/or max_intensity")
    _number(errs, data, "duration_pct", where, 10, 100, required=False)
    if "max_intensity" in data:
        errs.need(data["max_intensity"] in INTENSITIES[1:5],
                  f"{where}.max_intensity must be one of {', '.join(INTENSITIES[1:5])}")


def _validate_outcome(errs: _Errors, rule: Mapping, where: str) -> None:
    """The action part shared by rules and ``missing_data``."""
    action = rule.get("action")
    if not errs.need(action in ACTIONS, f"{where}.action must be one of {', '.join(ACTIONS)}"):
        return
    if action == "scale":
        errs.need("adjust" in rule, f"{where}: action 'scale' needs adjust")
        if "adjust" in rule:
            _validate_adjust(errs, rule["adjust"], f"{where}.adjust")
    else:
        errs.need("adjust" not in rule, f"{where}: adjust is only for action 'scale'")
    if action == "swap":
        errs.need(rule.get("swap_to") in ("rest", "recovery", "easy"),
                  f"{where}: action 'swap' needs swap_to: rest, recovery or easy")
        _number(errs, rule, "duration_pct", where, 10, 100, required=False)
    else:
        errs.need("swap_to" not in rule and "duration_pct" not in rule,
                  f"{where}: swap_to and duration_pct are only for action 'swap'")


def _validate_condition(errs: _Errors, cond: Any, where: str) -> None:
    if not _keys(errs, cond, where, {"metric", "op", "value"}, {"for_days"}):
        return
    metric = cond.get("metric")
    if not errs.need(metric in METRICS, f"{where}.metric must be one of {', '.join(METRICS)}"):
        return
    kind, bounds = METRICS[metric]
    op, value = cond.get("op"), cond.get("value")
    if kind == "status":
        errs.need(op == "in", f"{where}: {metric} only supports op 'in'")
        errs.need(isinstance(value, list) and value and all(v in HRV_STATUSES for v in value),
                  f"{where}.value must list HRV statuses from {', '.join(HRV_STATUSES)}")
    else:
        errs.need(op in NUMBER_OPS, f"{where}.op must be one of {', '.join(NUMBER_OPS)}")
        low, high = bounds or (float("-inf"), float("inf"))
        errs.need(_is_num(value) and low <= value <= high, f"{where}.value must be a number from {low:g} to {high:g}")
    _number(errs, cond, "for_days", where, 1, 7, required=False)


def _validate_readiness(errs: _Errors, data: Any, where: str) -> None:
    if not _keys(errs, data, where, {"rules", "missing_data"}, {"notes"}):
        return
    _text(errs, data, "notes", where, required=False)
    missing = data.get("missing_data")
    if _keys(errs, missing, f"{where}.missing_data", {"action", "why"}, {"adjust", "swap_to", "duration_pct"}):
        _text(errs, missing, "why", f"{where}.missing_data", limit=200)
        _validate_outcome(errs, missing, f"{where}.missing_data")
    rules = data.get("rules")
    if not errs.need(isinstance(rules, list) and 0 < len(rules) <= MAX_RULES,
                     f"{where}.rules must be a list of 1-{MAX_RULES} rules"):
        return
    seen: set[str] = set()
    for i, rule in enumerate(rules):
        here = f"{where}.rules[{i}]"
        if not _keys(errs, rule, here, {"id", "when", "action", "why"}, {"adjust", "swap_to", "duration_pct"}):
            continue
        rule_id = rule.get("id")
        errs.need(isinstance(rule_id, str) and bool(ID_RE.match(rule_id.replace("_", "-"))),
                  f"{here}.id must be a short lowercase slug")
        if isinstance(rule_id, str):
            errs.need(rule_id not in seen, f"{here}.id {rule_id!r} is used twice")
            seen.add(rule_id)
        _text(errs, rule, "why", here, limit=200)
        when = rule.get("when")
        if errs.need(isinstance(when, list) and 0 < len(when) <= 4, f"{here}.when must list 1-4 conditions"):
            for j, cond in enumerate(when):
                _validate_condition(errs, cond, f"{here}.when[{j}]")
        _validate_outcome(errs, rule, here)


def _validate_philosophy(errs: _Errors, data: Any, where: str) -> None:
    required = {"summary", "pacing", "intensity_distribution", "sessions_per_week", "hard_sessions_per_week_max",
                "min_days_between_hard", "long_session_max_pct_of_week", "progression", "recovery"}
    if not _keys(errs, data, where, required):
        return
    _text(errs, data, "summary", where)
    _text(errs, data, "pacing", where)
    dist = data.get("intensity_distribution")
    if _keys(errs, dist, f"{where}.intensity_distribution", {"easy_pct", "moderate_pct", "hard_pct"}):
        for key in ("easy_pct", "moderate_pct", "hard_pct"):
            _number(errs, dist, key, f"{where}.intensity_distribution", 0, 100)
        if all(_is_num(dist.get(k)) for k in ("easy_pct", "moderate_pct", "hard_pct")):
            errs.need(dist["easy_pct"] + dist["moderate_pct"] + dist["hard_pct"] == 100,
                      f"{where}.intensity_distribution must add up to 100")
    spw = data.get("sessions_per_week")
    if _keys(errs, spw, f"{where}.sessions_per_week", {"min", "max"}):
        _number(errs, spw, "min", f"{where}.sessions_per_week", 1, 14)
        _number(errs, spw, "max", f"{where}.sessions_per_week", 1, 14)
        if _is_num(spw.get("min")) and _is_num(spw.get("max")):
            errs.need(spw["min"] <= spw["max"], f"{where}.sessions_per_week.min is above max")
    _number(errs, data, "hard_sessions_per_week_max", where, 0, 7)
    _number(errs, data, "min_days_between_hard", where, 0, 6)
    if data.get("long_session_max_pct_of_week") is not None:
        _number(errs, data, "long_session_max_pct_of_week", where, 10, 60)
    prog = data.get("progression")
    if _keys(errs, prog, f"{where}.progression",
             {"weekly_volume_increase_pct_max", "deload_every_weeks", "deload_volume_pct"}):
        _number(errs, prog, "weekly_volume_increase_pct_max", f"{where}.progression", 0, 30)
        if prog.get("deload_every_weeks") is not None:
            _number(errs, prog, "deload_every_weeks", f"{where}.progression", 2, 8)
        _number(errs, prog, "deload_volume_pct", f"{where}.progression", 30, 100)
    rec = data.get("recovery")
    if _keys(errs, rec, f"{where}.recovery", {"rest_days_per_week_min", "after_hard_day"}):
        _number(errs, rec, "rest_days_per_week_min", f"{where}.recovery", 0, 7)
        errs.need(rec.get("after_hard_day") in ("rest", "recovery", "easy"),
                  f"{where}.recovery.after_hard_day must be rest, recovery or easy")


def validate(data: Any) -> list[str]:
    """Every problem with a preset document; empty when it is valid."""
    errs = _Errors()
    top = {"schema", "id", "name", "tagline", "persona", "philosophy", "readiness_thresholds"}
    if not _keys(errs, data, "preset", top):
        return errs
    errs.need(data.get("schema") == SCHEMA, f"preset.schema must be {SCHEMA}")
    errs.need(isinstance(data.get("id"), str) and bool(ID_RE.match(data["id"])),
              "preset.id must be a lowercase slug (letters, digits, hyphens; 2-41 characters)")
    _text(errs, data, "name", "preset", limit=60)
    _text(errs, data, "tagline", "preset", limit=160)
    persona = data.get("persona")
    if _keys(errs, persona, "persona", {"tone", "style", "avoid", "sample_lines"}):
        _text(errs, persona, "tone", "persona", limit=200)
        _texts(errs, persona, "style", "persona")
        _texts(errs, persona, "avoid", "persona")
        lines = persona.get("sample_lines")
        if _keys(errs, lines, "persona.sample_lines", set(ACTIONS)):
            for action in ACTIONS:
                _text(errs, lines, action, "persona.sample_lines", limit=240)
    _validate_philosophy(errs, data.get("philosophy"), "philosophy")
    _validate_readiness(errs, data.get("readiness_thresholds"), "readiness_thresholds")
    return errs


def _build(data: dict, source: str) -> Preset:
    problems = validate(data)
    if problems:
        raise PresetError(f"Preset {source} is invalid: " + "; ".join(problems[:8])
                          + (f" (and {len(problems) - 8} more)" if len(problems) > 8 else ""))
    return Preset(id=data["id"], name=data["name"].strip(), tagline=data["tagline"].strip(),
                  persona=copy.deepcopy(data["persona"]), philosophy=copy.deepcopy(data["philosophy"]),
                  readiness=copy.deepcopy(data["readiness_thresholds"]), source=source, data=copy.deepcopy(data))


# -- loading --------------------------------------------------------------------------------------

def _read(path: Path) -> Any:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise PresetError(f"Preset {path.name} is larger than {MAX_FILE_BYTES // 1000} KB.")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PresetError(f"Preset {path.name} is not valid JSON ({exc}).") from None


def merge(base: Mapping, override: Mapping) -> dict:
    """``override`` on top of ``base``: objects merge key by key, everything else replaces."""
    out = copy.deepcopy(dict(base))
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_builtin(directory: Path = BUILTIN_DIR) -> dict[str, Preset]:
    presets: dict[str, Preset] = {}
    for path in sorted(directory.glob("*.json")):
        preset = _build(_read(path), "builtin")
        if preset.id in presets:
            raise PresetError(f"Built-in preset id {preset.id!r} is defined twice.")
        if path.stem != preset.id:
            raise PresetError(f"Built-in preset {path.name} must be named {preset.id}.json.")
        presets[preset.id] = preset
    if DEFAULT_PRESET not in presets:
        raise PresetError(f"The default preset {DEFAULT_PRESET!r} is missing.")
    return presets


def user_presets_dir() -> Optional[Path]:
    """``<HERMES_HOME>/plugin-data/garmin-trainer/presets``, or None outside Hermes."""
    try:
        from plugins.plugin_storage import plugin_data_dir
        return plugin_data_dir(PLUGIN_ID) / "presets"
    except Exception:
        return None


def load(user_dir: Optional[Path] | bool = True, builtin_dir: Path = BUILTIN_DIR) -> Catalog:
    """Built-in presets plus valid user presets (``user_dir=True`` means the profile's folder)."""
    presets = load_builtin(builtin_dir)
    builtins = dict(presets)
    catalog = Catalog(presets)
    directory = user_presets_dir() if user_dir is True else (user_dir or None)
    if not directory or not Path(directory).is_dir():
        return catalog
    for path in sorted(Path(directory).glob("*.json")):
        try:
            data = _read(path)
            if isinstance(data, dict) and "extends" in data:
                base_id = data.get("extends")
                if base_id not in builtins:
                    raise PresetError(f"Preset {path.name} extends unknown built-in {base_id!r}.")
                data = merge(builtins[base_id].data, {k: v for k, v in data.items() if k != "extends"})
            preset = _build(data, path.name)
        except (OSError, PresetError) as exc:
            catalog.errors.append(str(exc))
            continue
        if preset.id in presets and presets[preset.id].source != "builtin":
            catalog.errors.append(f"Preset {path.name} reuses id {preset.id!r} from {presets[preset.id].source}; "
                                  "the first file wins.")
            continue
        presets[preset.id] = preset
    return catalog


# -- the active preset ----------------------------------------------------------------------------

def active(store: Any, catalog: Catalog) -> tuple[Preset, Optional[str]]:
    """The active preset and, when the stored one is gone, a note saying the default is used."""
    stored = store.value(ACTIVE_KEY)
    if stored is None:
        return catalog.get(DEFAULT_PRESET), None
    if stored in catalog.presets:
        return catalog.presets[stored], None
    return (catalog.get(DEFAULT_PRESET),
            f"The saved preset {stored!r} is no longer available; using {catalog.get(DEFAULT_PRESET).name}.")


def set_active(store: Any, catalog: Catalog, preset_id: str) -> Preset:
    preset = catalog.get(preset_id)
    store.set_value(ACTIVE_KEY, preset.id)
    return preset
