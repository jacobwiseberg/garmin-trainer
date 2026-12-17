"""The ``/garmin`` slash command: ``status``, ``today``, ``setup`` and ``help``.

A slash command's text is part of the chat (and, from a terminal, of its history), so no subcommand takes
the API key: ``/garmin setup`` says where to enter it securely, and text that looks like a key is refused
without being repeated.
"""

from __future__ import annotations

import logging
from datetime import datetime

from . import __version__, chat, onboarding, reports
from .client import KEY_CLI, KEY_ENV, KEY_PAGE, KEY_SETTINGS, GarminError, jwt_expiry
from .runtime import RUNTIME
from .storage import StorageError

logger = logging.getLogger(__name__)

HELP = f"""/garmin status
  key, server, time zone and token check
/garmin today
  sleep, HRV, Body Battery, stress, steps, last activity
/garmin setup
  guided coach setup: key, coach, goal and week, first sync
/garmin help
  this text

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
    lines = [f"Garmin Trainer {__version__} (unofficial)",
             f"Server: {region} ({client.base_url.removeprefix('https://')})"]
    key = RUNTIME.api_key()
    if not key:
        lines += ["API key: not set.", f"Create one: {KEY_PAGE}", f"Save it in {KEY_SETTINGS},",
                  f"or in a terminal: {KEY_CLI}"]
        return "\n".join(lines)
    lines.append("API key: set")
    key_expiry = jwt_expiry(key)
    del key
    lines.append(f"Key expires: {_when(key_expiry)}" if key_expiry else
                 "Key expiry: unknown (Garmin emails you a week before).")
    try:
        token = client.token()
        lines.append(f"Access token: OK until {_when(token.expires_at)} (auto-renewed)")
    except GarminError as exc:
        lines.append(f"Access token: failed.\n{exc}")
    lines.append(f"Time zone: {RUNTIME.zone_choice().describe()}")
    injecting = RUNTIME.flag("inject_daily_context", False)
    lines.append(f"Daily context in chats: {'on' if injecting else 'off'}")
    lines.append("(Settings > Plugins > garmin-trainer)")
    return "\n".join(lines)


def today() -> str:
    try:
        return reports.human_text(reports.today(RUNTIME.client(), RUNTIME.today()))
    except GarminError as exc:
        return str(exc)


SETUP_HELP = """/garmin setup
  where you are and the next step
/garmin setup verify
  test the saved key (read-only)
/garmin setup preset <id>
  physiologist, drill-sergeant, minimum-effective-dose or injury-averse
/garmin setup goal <text>
  your primary goal, e.g. 10k in March
/garmin setup days <1-7>
  training days per week
/garmin setup week <day>
  first day of your week: sunday, monday or saturday
/garmin setup available <days>
  the days you can train, e.g. sun tue thu
/garmin setup notes <text>
  constraints, e.g. left knee: no downhill
/garmin setup sync
  first sync, baselines and your first week
/garmin setup skip | reset
  hide the reminders, or start again

The key is never typed here: """ + "Desktop's Garmin panel, or hermes plugins config garmin-trainer."


def _tagline(text: str) -> str:
    """The first clause (up to ``.``, ``:`` or ``;``): one short line per coach on a phone."""
    import re
    first = re.split(r"[.:;]\s", str(text or "") + " ", maxsplit=1)[0].strip().rstrip(".:;")
    return first + "."


def setup_text(state: dict) -> str:
    """Plain text with short lines (it reaches terminals, phones and messaging apps): the checklist, then
    only what the next step needs."""
    done = sum(s["done"] for s in state["steps"])
    complete = state["complete"] and state["current_step"] is None
    lines = [f"Coach setup: {done} of {len(state['steps'])} done" + (" ✓" if complete else ""), ""]
    lines += onboarding.checklist(state)
    key = state["key"]
    step = state["current_step"]
    if step == "api_key":
        lines += ["", "Get a key (read-only, shown once):", f"  {onboarding.KEY_PAGE}",
                  "  Garmin Connect > Settings > Personal API Key.",
                  "  Pick 30, 90, 180 or 365 days.",
                  "", "Save it in a secure field, never in a chat:",
                  "  • Desktop: the Garmin panel's setup card",
                  "  • Terminal: hermes plugins config garmin-trainer"]
        if key["configured"] and not key.get("expired"):
            lines += ["", "Then: /garmin setup verify"]
    elif step == "preset":
        lines += ["", "Pick a coach:"]
        for p in state["presets"]:
            lines += [f"  • {p['name']}", f"    {_tagline(p['tagline'])}", f"    /garmin setup preset {p['id']}"]
    elif step == "profile":
        lines += ["", "Tell the coach:", "  /garmin setup goal <your goal>", "  /garmin setup days <1-7>",
                  "  /garmin setup week <sunday|monday|saturday>",
                  "Optional: /garmin setup available, /garmin setup notes"]
    elif step == "initial_sync":
        lines += ["", "Last step: /garmin setup sync", "(90 days of history, baselines, your first week)"]
    else:
        lines += ["", "Check in each morning: ask Hermes \"should I train today?\""]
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
                  else f"Key check failed.\n{result['message']}\n\n")
    elif action == "preset" and rest:
        chosen = onboarding.choose_preset(store, catalog, rest.lower())
        prefix = f"Coach: {chosen['active']['name']}. {_tagline(chosen['philosophy'])}\n\n"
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
        prefix = f"Synced {synced['days_stored']} days and {synced['activities_stored']} activities.\n"
        if result.get("plan"):
            week = chat.plan_summary(result["plan"]["weeks"][:1])[0]
            prefix += f"\n{week['headline']}\n" + "\n".join(f"  • {line}" for line in week["sessions"]) + "\n"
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
