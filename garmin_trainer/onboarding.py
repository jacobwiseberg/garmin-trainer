"""First-run onboarding: a four-step state machine kept in the local database.

Steps, in order:

1. ``api_key``      a Personal API key is configured and a live read-only probe accepted it
2. ``preset``       the user picked a coach preset
3. ``profile``      a primary goal, days per week and the first day of the week are saved
4. ``initial_sync`` the first history sync ran and baselines were computed

Each step's state is derived from facts (is a key configured, is an ``active_preset`` saved, is there
an active goal, has a sync run), so re-running a step, or doing it through another surface (a coach
tool, the Desktop panel, ``hermes plugins config``), simply counts. The derived position is mirrored
in the ``kv`` table as ``onboarding_step`` and ``onboarding_complete``. Writes happen only when the
value changes, so asking for the status is cheap and idempotent.

Secrets. The key is never stored here: the database holds ``key_verified_at`` and ``key_expires_at``
(the key's own ``exp`` claim, when it carries one) and nothing derived from the key's value. The key
itself lives in Hermes' secret store (see :mod:`garmin_trainer.keystore`).

Nothing here runs at import or from ``register()``: every function takes the runtime and the store
it should use.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping, Optional

from . import coach, presets, sync
from .client import KEY_ENV, KEY_PAGE, AuthError, GarminError, NotConfiguredError, jwt_expiry
from .storage import Store

STEPS = ("api_key", "preset", "profile", "initial_sync")
STEP_TITLES = {
    "api_key": "Connect your Garmin Personal API key",
    "preset": "Choose your coach",
    "profile": "Set your goal and training week",
    "initial_sync": "Sync your history and compute baselines",
}

COMPLETE_KEY = "onboarding_complete"
STEP_KEY = "onboarding_step"
SKIPPED_KEY = "onboarding_skipped"
SUGGESTED_KEY = "onboarding_suggested"
VERIFIED_KEY = "key_verified_at"
EXPIRES_KEY = "key_expires_at"

DAYS_PER_WEEK = (1, 7)
MAX_GOAL_CHARS = 200
MAX_CONSTRAINT_CHARS = 500
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# Where a key goes. Never into a chat: a pasted key stays in the transcript and the model's context.
KEY_STEPS = (
    f"Open Garmin Connect on the web: {KEY_PAGE} (Settings > Personal API Key).",
    "Create a key and pick how long it lasts (30, 90, 180 or 365 days). The key is read-only: it can read "
    "your data but cannot change anything in Garmin Connect.",
    "Garmin shows the key once. Copy it straight into one of the secure fields below; do not paste it into a "
    "chat with Hermes.",
)
KEY_WHERE = (
    "Hermes Desktop: the Garmin panel's setup card, or Settings > Plugins > garmin-trainer > Garmin Personal API key",
    "Terminal: `hermes plugins config garmin-trainer` (masked prompt)",
    "Chat: Hermes opens a masked 'Skill setup' prompt when the garmin skill needs the key; type it there, "
    "never in the message box",
)


KEY_IN_CHAT_WARNING = (
    "That looks like an API key or token, so it was not used or saved, and it is not repeated here. Anything "
    "typed into a chat or command line stays in the transcript and is sent to the model provider: delete that key "
    f"in Garmin Connect ({KEY_PAGE}), create a new one, and save the new one in a secure field instead: "
    + "; ".join(KEY_WHERE) + ".")

# Key-shaped text: a JWT, an "ApiKey"/"Bearer" credential, or one long unbroken run of key characters
# mixing letters and digits (Garmin's Personal API keys are long opaque strings).
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_AUTH_RE = re.compile(r"\b(?:Bearer|ApiKey)\s+\S{12,}", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{28,}")


def looks_like_secret(text: Any, *, known: tuple[str, ...] = ()) -> bool:
    """Whether ``text`` contains a credential: one of ``known``, or something shaped like one."""
    if not isinstance(text, str) or not text:
        return False
    if any(k and k in text for k in known):
        return True
    if _JWT_RE.search(text) or _AUTH_RE.search(text):
        return True
    for run in _TOKEN_RE.findall(text):
        if run.startswith(("/", "~", "./")) or run.lower().startswith(("http", "www.")):
            continue  # a path or a URL
        if any(c.isalpha() for c in run) and any(c.isdigit() for c in run):
            return True
    return False


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(ts: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None


def _put(store: Store, key: str, value: Any) -> None:
    """Write only on change, so a status read does not churn the database; ``None`` removes the key."""
    if store.value(key) != value:
        if value is None:
            store.clear_value(key)
        else:
            store.set_value(key, value)


# -- facts ----------------------------------------------------------------------------------------

def key_state(rt: Any, store: Store, *, now: Optional[datetime] = None) -> dict:
    """Whether a key is configured and verified, and when it expires. Never the key itself."""
    now = now or _utc_now()
    key = rt.api_key()
    expires_at = jwt_expiry(key) if key else None
    configured = bool(key)
    del key
    verified_at = store.value(VERIFIED_KEY) if configured else None
    stored_expiry = store.value(EXPIRES_KEY)
    if expires_at is not None and stored_expiry and _iso(expires_at) != stored_expiry:
        verified_at = None  # a different key (its own expiry differs): verify it again
    if expires_at is None and stored_expiry and configured:
        expires_at = datetime.fromisoformat(stored_expiry).timestamp()
    out: dict[str, Any] = {"configured": configured, "verified_at": verified_at, "expires_at": _iso(expires_at)}
    if expires_at:
        days = (datetime.fromtimestamp(expires_at, timezone.utc) - now).total_seconds() / 86400
        out["expires_in_days"] = int(days) if days > 0 else 0
        out["expired"] = days <= 0
    return out


def _profile(store: Store) -> dict:
    saved = store.constraints()
    goals = store.goals()
    return {"goal": goals[0]["title"] if goals else None,
            "days_per_week": saved.get("days_per_week"),
            "week_starts_on": saved.get("week_starts_on"),
            "available_days": saved.get("available_days"),
            "sport": saved.get("sport"),
            "notes": saved.get("notes")}


def _done(rt: Any, store: Store, key: dict) -> dict[str, bool]:
    profile = _profile(store)
    history = sync.status(store)
    return {
        "api_key": bool(key["configured"] and key["verified_at"] and not key.get("expired")),
        "preset": store.value(presets.ACTIVE_KEY) is not None,
        "profile": bool(profile["goal"] and profile["days_per_week"] and profile["week_starts_on"]),
        "initial_sync": bool(history.get("last_sync") and history.get("days")),
    }


# -- status ---------------------------------------------------------------------------------------

def status(rt: Any, store: Store, catalog: Optional[presets.Catalog] = None, *,
           now: Optional[datetime] = None) -> dict:
    """Every step's state, the next step and what to do about it. Mirrors the position in ``kv``."""
    catalog = catalog or presets.load()
    key = key_state(rt, store, now=now)
    done = _done(rt, store, key)
    current = next((s for s in STEPS if not done[s]), None)
    complete = current is None
    _put(store, STEP_KEY, current or "done")
    if complete:
        _put(store, COMPLETE_KEY, True)
    elif store.value(COMPLETE_KEY) is None:
        _put(store, COMPLETE_KEY, False)
    # Once complete, it stays complete: a later expired key is reported by key/needs_attention,
    # not by sending the user back through the whole walkthrough.
    was_complete = store.value(COMPLETE_KEY) is True
    active, _note = presets.active(store, catalog)
    out: dict[str, Any] = {
        "complete": was_complete,
        "current_step": current,
        "skipped": bool(store.value(SKIPPED_KEY)) and not was_complete,
        "steps": [{"id": s, "title": STEP_TITLES[s], "done": done[s]} for s in STEPS],
        "key": key,
        "preset": active.summary() if done["preset"] else None,
        "presets": catalog.listing(),
        "profile": _profile(store),
        "history": sync.status(store),
    }
    if not done["api_key"]:
        out["needs_attention"] = ("key_expired" if key.get("expired") else
                                  "key_unverified" if key["configured"] else "key_missing")
    out["next"] = next_step_text(current, key)
    return out


STEP_LABELS = {"api_key": "Garmin key", "preset": "Coach", "profile": "Goal & week", "initial_sync": "First sync"}


def _key_detail(key: Mapping[str, Any]) -> str:
    if not key.get("configured"):
        return "not set"
    if key.get("expired"):
        return "expired"
    detail = "verified" if key.get("verified_at") else "saved, not verified"
    if key.get("expires_at"):
        from .chat import short_day
        detail += f", expires {short_day(key['expires_at'])} {key['expires_at'][:4]}"
    return detail


def step_detail(step: str, state: Mapping[str, Any]) -> str:
    """One short phrase per step for chat and ``/garmin setup``."""
    if step == "api_key":
        return _key_detail(state["key"])
    if step == "preset":
        return state["preset"]["name"] if state.get("preset") else ""
    if step == "profile":
        p = state["profile"]
        return ", ".join(x for x in (
            p.get("goal"), f"{p['days_per_week']} days/week" if p.get("days_per_week") else None,
            f"weeks start {p['week_starts_on'].capitalize()}" if p.get("week_starts_on") else None) if x)
    history = state.get("history") or {}
    return f"{history['days']} days, {history.get('activities', 0)} activities" if history.get("days") else ""


def checklist(state: Mapping[str, Any]) -> list[str]:
    """``✓ Coach: Injury-Averse`` / ``○ First sync``: one short line per step, for a phone screen."""
    lines = []
    for s in state["steps"]:
        detail = step_detail(s["id"], state)
        lines.append(f"{'✓' if s['done'] else '○'} {STEP_LABELS[s['id']]}" + (f": {detail}" if detail else ""))
    return lines


def next_step_text(step: Optional[str], key: Mapping[str, Any]) -> str:
    if step is None:
        return "Setup is complete. Check in each morning with coach_check_in."
    if step == "api_key":
        if key.get("expired"):
            return ("Your Garmin key has expired. Create a new one and save it in a secure field "
                    f"({KEY_WHERE[0]}; or {KEY_WHERE[1]}). Never paste it into the chat.")
        if key.get("configured"):
            return ("A key is saved but not verified yet: test the connection (/garmin setup verify, or "
                    "coach_onboarding_status with verify_key).")
        return (f"Create a Garmin Personal API key ({KEY_PAGE}) and save it in a secure field: {KEY_WHERE[0]}; "
                f"or {KEY_WHERE[1]}. Never paste it into the chat.")
    if step == "preset":
        return "Pick a coach preset: The Physiologist, The Drill Sergeant, Minimum Effective Dose or Injury-Averse."
    if step == "profile":
        return "Save a primary goal, how many days a week you can train, and the first day of your week."
    return "Run the first history sync (90 days) to compute your baselines, then build your first week."


# -- steps ----------------------------------------------------------------------------------------

def verify_key(rt: Any, store: Store, *, now: Optional[datetime] = None,
               probe: Optional[Callable[[Any], Any]] = None) -> dict:
    """Live, read-only check of the configured key: exchange it for an access token and read the
    user's settings once (the result is discarded). Records only when it worked and when the key
    expires; on rejection clears ``key_verified_at``."""
    now = now or _utc_now()
    if not rt.has_key():
        _put(store, VERIFIED_KEY, None)
        return {"ok": False, "reason": "key_missing", "message": next_step_text("api_key", {"configured": False})}
    client = rt.client()
    try:
        client.token(force=True)
        if probe is not None:
            probe(client)
        else:
            from . import endpoints
            try:
                endpoints.user_settings(client)
            except (AuthError, NotConfiguredError):
                raise
            except GarminError:
                pass  # the token exchange already proved the key; a flaky read is not the key's fault
    except (AuthError, NotConfiguredError) as exc:
        _put(store, VERIFIED_KEY, None)
        return {"ok": False, "reason": "key_rejected", "message": str(exc)}
    except GarminError as exc:
        return {"ok": False, "reason": "unreachable", "message": str(exc)}
    key = rt.api_key()
    expiry = jwt_expiry(key) if key else None
    del key
    _put(store, VERIFIED_KEY, now.isoformat(timespec="seconds"))
    _put(store, EXPIRES_KEY, _iso(expiry))
    return {"ok": True, "verified_at": store.value(VERIFIED_KEY), "expires_at": _iso(expiry)}


def choose_preset(store: Store, catalog: presets.Catalog, preset_id: str) -> dict:
    return coach.set_preset(store, catalog, str(preset_id or "").strip())


def _whole(value: Any, name: str, low: int, high: int) -> Optional[int]:
    """A whole number from ``low`` to ``high`` given as an int, an integral float or a digit string."""
    if value in (None, ""):
        return None
    error = ValueError(f"{name} must be a whole number from {low} to {high}")
    if isinstance(value, bool):
        raise error
    if isinstance(value, float):
        if not value.is_integer():
            raise error
        value = int(value)
    if isinstance(value, str):
        if not value.strip().isdigit():
            raise error
        value = int(value.strip())
    if not isinstance(value, int) or not low <= value <= high:
        raise error
    return value


def _days(value: Any) -> Optional[list[str]]:
    if value in (None, "", []):
        return None
    items = value.replace(",", " ").split() if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)):
        raise ValueError("available_days must be a list of weekdays such as ['sun', 'tue', 'thu']")
    out = []
    for item in items:
        name = str(item).strip().lower()[:3]
        if name not in WEEKDAY_NAMES:
            raise ValueError(f"unknown weekday {str(item)[:20]!r}; use mon, tue, wed, thu, fri, sat or sun")
        if name not in out:
            out.append(name)
    return out


def save_profile(rt: Any, store: Store, *, goal: Any = None, days_per_week: Any = None, week_starts_on: Any = None,
                 available_days: Any = None, sport: Any = None, notes: Any = None) -> dict:
    """Save the coach profile. Fields left out keep their saved value; all checks run before any write."""
    current = _profile(store)
    goal_text = " ".join(str(goal).split()) if goal not in (None, "") else None
    if goal_text is not None and not goal_text:
        goal_text = None
    if goal_text and len(goal_text) > MAX_GOAL_CHARS:
        raise ValueError(f"the goal is longer than {MAX_GOAL_CHARS} characters")
    days = _whole(days_per_week, "days_per_week", *DAYS_PER_WEEK)
    start = None
    if week_starts_on not in (None, ""):
        start = str(week_starts_on).strip().lower()
        if start not in coach.WEEK_STARTS:
            raise ValueError(f"week_starts_on must be one of {', '.join(coach.WEEK_STARTS)}")
    avail = _days(available_days)
    if avail is not None and days is None and current["days_per_week"] is None:
        days = len(avail)
    if avail is not None and days is not None and len(avail) < days:
        raise ValueError(f"{days} training days a week need at least {days} available days")
    note_text = " ".join(str(notes).split()) if notes not in (None, "") else None
    if note_text and len(note_text) > MAX_CONSTRAINT_CHARS:
        raise ValueError(f"constraints are longer than {MAX_CONSTRAINT_CHARS} characters")
    sport_text = str(sport).strip().lower() if sport not in (None, "") else None

    if goal_text and (current["goal"] or "").lower() != goal_text.lower():
        for g in store.goals():
            store.set_goal_status(g["id"], "abandoned")
        store.add_goal("general", goal_text, sport=sport_text or current["sport"])
    for key, value in (("days_per_week", days), ("week_starts_on", start), ("available_days", avail),
                       ("sport", sport_text), ("notes", note_text)):
        if value is not None:
            store.set_constraint(key, value)
    if store.constraints().get("week_starts_on") is None:
        store.set_constraint("week_starts_on", coach.week_starts_on(rt))  # make the effective default explicit
    return _profile(store)


def initial_sync(rt: Any, store: Store, catalog: Optional[presets.Catalog] = None, *, build_plan: bool = True,
                 today: Optional[date] = None) -> dict:
    """The first history sync (90 days), baselines, and optionally the first week's plan."""
    catalog = catalog or presets.load()
    today = today or rt.today()
    result = sync.sync(rt.client(), store, today)
    out: dict[str, Any] = {"sync": result}
    if build_plan:
        profile = _profile(store)
        args: dict[str, Any] = {"weeks": 1}
        if profile["days_per_week"]:
            args["days_per_week"] = profile["days_per_week"]
        if profile["goal"]:
            args["goal"] = profile["goal"]
        if profile["available_days"]:
            args["available_days"] = profile["available_days"]
        if profile["sport"]:
            args["sport"] = profile["sport"]
        try:
            out["plan"] = coach.generate_plan(rt, store, catalog, args, today=today)
        except ValueError as exc:
            out["plan_error"] = str(exc)
    out["onboarding"] = status(rt, store, catalog)
    return out


def suggestion(rt: Any, store: Store) -> Optional[dict]:
    """A one-time nudge towards setup while onboarding is incomplete; None afterwards or once complete."""
    if store.value(COMPLETE_KEY) is True or store.value(SUGGESTED_KEY) or store.value(SKIPPED_KEY):
        return None
    state = status(rt, store)
    if state["complete"]:
        return None
    _put(store, SUGGESTED_KEY, True)
    return {"hint": "Coach setup is not finished. Run /garmin setup, or ask Hermes to set up your Garmin coach.",
            "next_step": state["current_step"], "next": state["next"]}


def skip(store: Store, skipped: bool = True) -> None:
    """Hide the walkthrough (the panel stops opening it); the steps keep their state."""
    _put(store, SKIPPED_KEY, bool(skipped))


def reset(store: Store) -> None:
    """Start the walkthrough again. Data, presets and plans are kept; only the position is cleared."""
    for key in (COMPLETE_KEY, STEP_KEY, SKIPPED_KEY, SUGGESTED_KEY, VERIFIED_KEY, EXPIRES_KEY):
        store.clear_value(key)


__all__ = ["STEPS", "KEY_ENV", "KEY_STEPS", "KEY_WHERE", "KEY_IN_CHAT_WARNING", "looks_like_secret", "suggestion",
           "status", "key_state", "verify_key", "choose_preset",
           "save_profile", "initial_sync", "skip", "reset", "next_step_text"]
