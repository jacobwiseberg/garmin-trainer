"""The ``/garmin`` slash command: ``status``, ``today``, ``setup`` and ``help``.

A slash command's text is part of the chat (and, from a terminal, of its history), so no subcommand takes
the API key: ``/garmin setup`` says where to enter it securely, and text that looks like a key is refused
without being repeated.
"""

from __future__ import annotations

import logging
from datetime import datetime

from . import __version__, onboarding, reports
from .client import KEY_CLI, KEY_ENV, KEY_PAGE, KEY_SETTINGS, GarminError, jwt_expiry
from .runtime import RUNTIME
from .storage import StorageError

logger = logging.getLogger(__name__)

HELP = f"""/garmin status  key, server, time zone and access-token check
/garmin today   today's sleep, HRV, Body Battery, stress, steps and last activity
/garmin setup   guided coach setup: key, coach preset, goal and week, first sync
/garmin help    this text

Set up:
1. Create a Personal API key at {KEY_PAGE}
   (Garmin shows it once; it expires after the 30 to 365 days you pick).
2. Paste it in {KEY_SETTINGS}
   and select Save settings. Using a terminal instead: `{KEY_CLI}`.
   Never paste the key into a chat.
3. Run /garmin setup to choose your coach and build your first week.
Then ask Hermes things like
"how did I sleep this week?" or "am I recovered enough for intervals today?"."""


def _when(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, RUNTIME.tz()).strftime("%Y-%m-%d %H:%M")


def status() -> str:
    region = RUNTIME.region
    client = RUNTIME.client()
    lines = [f"Garmin Connect plugin {__version__} (unofficial)",
             f"Server: {region} ({client.base_url.removeprefix('https://')})"]
    key = RUNTIME.api_key()
    if not key:
        lines += [f"API key: not set. Create one at {KEY_PAGE}",
                  f"and paste it in {KEY_SETTINGS} (from a terminal: `{KEY_CLI}`)."]
        return "\n".join(lines)
    lines.append(f"API key: set ({KEY_ENV})")
    key_expiry = jwt_expiry(key)
    lines.append(f"Key expires: {_when(key_expiry)}" if key_expiry else
                 "Key expiry: not readable from the key. Garmin emails you about a week before it expires.")
    try:
        token = client.token()
        lines.append(f"Access token: OK, valid until {_when(token.expires_at)} (renewed automatically)")
    except GarminError as exc:
        lines.append(f"Access token: failed. {exc}")
    lines.append(f"Time zone: {RUNTIME.zone_choice().describe()}")
    injecting = RUNTIME.flag("inject_daily_context", False)
    lines.append(f"Daily context in chats: {'on' if injecting else 'off'} "
                 "(setting plugins.entries.garmin-trainer.settings.inject_daily_context)")
    return "\n".join(lines)


def today() -> str:
    try:
        return reports.human_text(reports.today(RUNTIME.client(), RUNTIME.today()))
    except GarminError as exc:
        return str(exc)


SETUP_HELP = """/garmin setup                  where you are and the next step
/garmin setup verify           test the saved key (read-only)
/garmin setup preset <id>      choose your coach (physiologist, drill-sergeant, minimum-effective-dose, injury-averse)
/garmin setup goal <text>      your primary goal, e.g. /garmin setup goal 10k in March
/garmin setup days <1-7>       training days per week
/garmin setup week <day>       first day of your week: monday, sunday or saturday
/garmin setup available <days> the weekdays you can train, e.g. sun tue thu fri
/garmin setup notes <text>     constraints, e.g. left knee: no downhill repeats
/garmin setup sync             first history sync, baselines and your first week's plan
/garmin setup skip | reset     hide the setup reminders, or start the walkthrough again
The key is never typed here: """ + "; ".join(onboarding.KEY_WHERE[:2]) + "."


def _check(done: bool) -> str:
    return "[x]" if done else "[ ]"


def setup_text(state: dict) -> str:
    done = sum(s["done"] for s in state["steps"])
    lines = [f"Garmin Trainer setup: {done} of {len(state['steps'])} steps done"
             + (" (complete)" if state["complete"] and state["current_step"] is None else "")]
    key, profile = state["key"], state["profile"]
    for n, s in enumerate(state["steps"], 1):
        detail = ""
        if s["id"] == "api_key":
            if key.get("expired"):
                detail = "expired"
            elif key["verified_at"]:
                detail = f"verified {key['verified_at'][:10]}"
            elif key["configured"]:
                detail = "saved, not verified"
            else:
                detail = "not set"
            if key.get("expires_at") and not key.get("expired"):
                detail += f", expires {key['expires_at'][:10]} ({key.get('expires_in_days')} days)"
        elif s["id"] == "preset" and state["preset"]:
            detail = state["preset"]["name"]
        elif s["id"] == "profile":
            bits = [b for b in (profile["goal"], f"{profile['days_per_week']} days/week" if profile["days_per_week"] else None,
                                f"weeks start {profile['week_starts_on']}" if profile["week_starts_on"] else None) if b]
            detail = ", ".join(bits)
        elif s["id"] == "initial_sync" and state["history"].get("days"):
            detail = f"{state['history']['days']} days, {state['history']['activities']} activities stored"
        lines.append(f"{_check(s['done'])} {n}. {s['title']}" + (f": {detail}" if detail else ""))
    step = state["current_step"]
    if step == "api_key":
        lines += ["", "How to get the key:"] + [f"  {i}. {t}" for i, t in enumerate(onboarding.KEY_STEPS, 1)]
        lines += ["Where to enter it (never in a chat):"] + [f"  - {w}" for w in onboarding.KEY_WHERE]
        if key["configured"] and not key.get("expired"):
            lines.append("Then: /garmin setup verify")
    elif step == "preset":
        lines += ["", "Coaches:"] + [f"  {p['id']}: {p['name']}. {p['tagline']}" for p in state["presets"]]
        lines.append("Choose one: /garmin setup preset <id>")
    elif step == "profile":
        lines += ["", "Tell the coach: /garmin setup goal <text>, /garmin setup days <1-7>, "
                      "/garmin setup week <monday|sunday|saturday> (optional: available, notes)."]
    elif step == "initial_sync":
        lines += ["", "Last step: /garmin setup sync (reads 90 days of history, computes baselines, plans your first week)."]
    lines += ["", f"Next: {state['next']}"]
    return "\n".join(lines)


def _store_and_catalog():
    from . import presets, storage
    return storage.open_store(), presets.load()


def setup(args: list[str]) -> str:
    store, catalog = _store_and_catalog()
    action = args[0].lower() if args else ""
    rest = " ".join(args[1:]).strip()
    prefix = ""
    if action == "":
        pass
    elif action == "verify":
        result = onboarding.verify_key(RUNTIME, store)
        prefix = ("Key verified: Garmin accepted it (read-only).\n\n" if result["ok"]
                  else f"Key check failed: {result['message']}\n\n")
    elif action == "preset" and rest:
        chosen = onboarding.choose_preset(store, catalog, rest.lower())
        prefix = f"Coach: {chosen['active']['name']}. {chosen['philosophy']}\n\n"
    elif action in ("goal", "notes") and rest:
        onboarding.save_profile(RUNTIME, store, **{action: rest})
        prefix = f"Saved your {'goal' if action == 'goal' else 'constraints'}.\n\n"
    elif action == "days" and rest:
        onboarding.save_profile(RUNTIME, store, days_per_week=rest)
        prefix = "Saved your training days per week.\n\n"
    elif action == "week" and rest:
        onboarding.save_profile(RUNTIME, store, week_starts_on=rest)
        prefix = f"Your weeks start on {rest.lower()}.\n\n"
    elif action == "available" and rest:
        onboarding.save_profile(RUNTIME, store, available_days=rest)
        prefix = "Saved the days you can train.\n\n"
    elif action == "sync":
        result = onboarding.initial_sync(RUNTIME, store, catalog, build_plan=True)
        synced = result["sync"]
        prefix = f"Synced {synced['days_stored']} days and {synced['activities_stored']} activities ({synced['range']}).\n"
        if result.get("plan"):
            week = result["plan"]["weeks"][0]
            prefix += f"First week from {week['week_start']}:\n" + "\n".join(
                f"  {s['day']}  {s['title']}" + (f", {s['duration_min']} min" if s.get("duration_min") else "")
                for s in week["sessions"]) + "\n"
        elif result.get("plan_error"):
            prefix += f"No plan yet: {result['plan_error']}\n"
        prefix += "\n"
    elif action == "skip":
        onboarding.skip(store)
        return "Setup reminders are off. /garmin setup shows the walkthrough any time."
    elif action == "reset":
        onboarding.reset(store)
        prefix = "Walkthrough restarted (your data, coach and plans are kept).\n\n"
    else:
        return SETUP_HELP
    return prefix + setup_text(onboarding.status(RUNTIME, store, catalog))


def _setup_hint() -> str:
    """The one-time nudge appended to /garmin status while setup is unfinished."""
    try:
        store, _catalog = _store_and_catalog()
        hint = onboarding.suggestion(RUNTIME, store)
    except StorageError:
        return ""
    return f"\n\n{hint['hint']}" if hint else ""


def handle(raw_args: str = "") -> str:
    raw = raw_args or ""
    if onboarding.looks_like_secret(raw, known=tuple(k for k in (RUNTIME.api_key(),) if k)):
        return onboarding.KEY_IN_CHAT_WARNING
    words = raw.strip().split()
    sub = words[0].lower() if words else "status"
    try:
        if sub == "status":
            return status() + _setup_hint()
        if sub == "today":
            return today()
        if sub == "setup":
            return setup(words[1:])
    except (ValueError, GarminError, StorageError) as exc:  # PresetError is a ValueError
        return f"/garmin {sub}: {exc}"
    except Exception as exc:
        logger.exception("/garmin %s failed", sub)
        return f"/garmin {sub} failed ({type(exc).__name__})."
    return HELP
