"""Chat and CLI onboarding: ``/garmin setup``, the ``coach_onboarding_status`` tool, the one-time setup
hint, and the guarantee that no chat or command path asks for, accepts or repeats the API key."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from datetime import timedelta

import pytest

from conftest import API_KEY, ROOT, make_jwt
from garmin_trainer import commands, onboarding, presets, tools
from test_onboarding import store, use_key  # noqa: F401  (fixture)
from test_sync import history  # noqa: F401  (fixture)

JWT = make_jwt(2_000_000_000)
PASTED = [API_KEY, JWT, f"ApiKey {API_KEY}", f"Bearer {JWT}", "Zx9" + "k3Lm8Qp2" * 5]


def call(name, **args):
    handler = {n: h for n, _s, h, _e in tools.TOOLS}[name]
    return json.loads(handler(args, task_id="t1"))


# -- secret detection ----------------------------------------------------------------------------

@pytest.mark.parametrize("text", PASTED + [f"setup goal {API_KEY}", f"my key is {JWT[:40]}"])
def test_key_shaped_text_is_detected(text):
    assert onboarding.looks_like_secret(text)


@pytest.mark.parametrize("text", [
    "", "setup", "setup goal Run a 10k in March 2027", "setup available sun tue thu fri",
    "setup notes left knee: no downhill repeats, max 75 minutes", "hermes plugins config garmin-trainer",
    "https://connect.garmin.com/app/settings/personalApiToken", "/home/jake/.hermes/plugin-data/garmin-trainer",
    "setup preset minimum-effective-dose", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
])
def test_ordinary_text_is_not_a_secret(text):
    assert not onboarding.looks_like_secret(text)


def test_the_configured_key_is_always_detected():
    assert onboarding.looks_like_secret("abc short-key-xyz def", known=("short-key-xyz",))


# -- /garmin setup -------------------------------------------------------------------------------

def test_setup_without_key_explains_how_and_where(runtime, store, monkeypatch):
    use_key(monkeypatch, runtime, None)
    out = commands.handle("setup")
    assert out.startswith("Coach setup: 0 of 4 done\n\n○ Garmin key: not set\n○ Coach\n○ Goal & week\n○ First sync")
    assert "Settings > Personal API Key" in out and "read-only" in out and "30, 90, 180 or 365 days" in out
    assert "hermes plugins config garmin-trainer" in out and "never in a chat" in out
    assert "<key>" not in out and "config set" not in out


def test_setup_walkthrough_through_the_command(history, runtime, store):
    out = commands.handle("setup")
    assert "saved, not verified" in out and "/garmin setup verify" in out
    out = commands.handle("setup verify")
    assert out.startswith("Key verified") and "✓ Garmin key: verified" in out and "Pick a coach:" in out
    assert "  • Injury-Averse\n    Stay healthy, stay training.\n    /garmin setup preset injury-averse" in out
    assert commands.handle("setup preset nope").startswith("/garmin setup: Unknown preset")
    out = commands.handle("setup preset Injury-Averse")
    assert out.startswith("Coach: Injury-Averse. Durability first.\n") and "✓ Coach: Injury-Averse" in out
    commands.handle("setup goal Run a 10k in March")
    assert commands.handle("setup days 9").startswith("/garmin setup: days_per_week must be")
    commands.handle("setup days 3")
    out = commands.handle("setup week Sunday")
    assert "✓ Goal & week: Run a 10k in March, 3 days/week, weeks start Sunday" in out
    assert "/garmin setup sync" in out
    commands.handle("setup available sun tue thu")
    commands.handle("setup notes no hills")
    out = commands.handle("setup sync")
    assert out.startswith("Synced ") and "Week 1 from Sun 8 Nov: 3 sessions" in out
    assert "Coach setup: 4 of 4 done ✓" in out and "Check in each morning" in out
    days = re.findall(r"^  • (\w{3} \d+ Nov) · ", out, re.M)
    assert len(days) == 3 and {d[:3] for d in days} <= {"Sun", "Tue", "Thu"}


def test_setup_help_skip_and_reset(runtime, store):
    assert commands.handle("setup what") == commands.SETUP_HELP
    assert "hermes plugins config garmin-trainer" in commands.SETUP_HELP
    assert commands.handle("setup skip").startswith("Setup reminders are off")
    assert store.value(onboarding.SKIPPED_KEY) is True
    presets.set_active(store, presets.load(), "drill-sergeant")
    out = commands.handle("setup reset")
    assert out.startswith("Walkthrough restarted") and "✓ Coach: The Drill Sergeant" in out
    assert store.value(onboarding.SKIPPED_KEY) is None


@pytest.mark.parametrize("pasted", PASTED)
@pytest.mark.parametrize("template", ["{}", "setup {}", "setup goal {}", "setup notes my key {}", "status {}"])
def test_a_key_typed_into_a_command_is_refused_and_not_repeated(runtime, store, pasted, template, caplog):
    caplog.set_level(logging.DEBUG)
    out = commands.handle(template.format(pasted))
    assert out == onboarding.KEY_IN_CHAT_WARNING
    assert pasted not in out and pasted not in caplog.text
    assert "delete that key" in out and "create a new one" in out
    assert store.goals() == [] and store.constraints() == {}


def test_status_suggests_setup_once(runtime, store):
    first = commands.handle("status")
    assert first.endswith("Coach setup is not finished. Run /garmin setup, or ask Hermes to set up your Garmin coach.")
    assert "Coach setup" not in commands.handle("status")
    assert API_KEY not in first


def test_help_mentions_setup(runtime):
    assert "/garmin setup" in commands.HELP and "/garmin setup" in commands.handle("help")


# -- the onboarding tool -------------------------------------------------------------------------

def test_tool_schema_never_takes_a_key():
    schema = {n: s for n, s, _h, _e in tools.TOOLS}["coach_onboarding_status"]
    props = schema["parameters"]["properties"]
    assert schema["parameters"]["required"] == []
    assert [p for p in props if re.search("key|token|secret|password|auth", p)] == ["verify_key"]
    assert props["verify_key"]["type"] == "boolean"
    assert "never takes the API key" in schema["description"]


def test_tool_works_before_a_key_exists(runtime, store, monkeypatch):
    use_key(monkeypatch, runtime, None)
    out = call("coach_onboarding_status")
    assert out["onboarding"]["current_step"] == "api_key"
    assert out["how_to_add_key"]["steps"][0].startswith("Open Garmin Connect on the web")
    assert any("hermes plugins config garmin-trainer" in w for w in out["how_to_add_key"]["where"])
    assert "Never ask the user to type or paste the API key" in out["assistant_rules"]
    # preset and profile can be done before the key
    out = call("coach_onboarding_status", preset_id="minimum-effective-dose", goal="Stay healthy",
               days_per_week=2, week_starts_on="sunday", constraints="30 minutes max on weekdays")
    assert out["preset"]["active"]["id"] == "minimum-effective-dose"
    assert out["profile"]["notes"] == "30 minutes max on weekdays"
    assert [s["done"] for s in out["onboarding"]["steps"]] == [False, True, True, False]
    assert "error" in call("coach_onboarding_status", initial_sync=True)  # needs the key


def test_tool_full_walkthrough(history, runtime, store):
    out = call("coach_onboarding_status", verify_key=True)
    assert out["key_check"]["ok"] is True and "how_to_add_key" not in out
    call("coach_onboarding_status", preset_id="physiologist")
    call("coach_onboarding_status", goal="Half marathon", days_per_week=4, week_starts_on="sunday",
         available_days=["sun", "mon", "tue", "thu", "fri"])
    out = call("coach_onboarding_status", initial_sync=True)
    assert out["onboarding"]["complete"] is True
    assert len(out["initial_sync"]["plan"]["weeks"][0]["sessions"]) == 4
    assert "onboarding" not in out["initial_sync"]  # not duplicated
    assert call("coach_onboarding_status", initial_sync=True, build_plan=False)["initial_sync"].get("plan") is None


@pytest.mark.parametrize("args", [
    {"api_key": API_KEY}, {"GARMIN_PERSONAL_API_KEY": API_KEY}, {"token": "x"}, {"goal": f"10k, key {API_KEY}"},
    {"constraints": JWT}, {"available_days": ["sun", API_KEY]}, {"preset_id": f"ApiKey {API_KEY}"},
])
def test_tool_refuses_a_key_and_does_nothing_else(runtime, store, args, caplog):
    caplog.set_level(logging.DEBUG)
    args = {**args, "days_per_week": 3, "preset_id": args.get("preset_id", "injury-averse")}
    raw = json.dumps(call("coach_onboarding_status", **args))
    out = json.loads(raw)
    assert out["refused"] is True and out["warning"] == onboarding.KEY_IN_CHAT_WARNING
    assert API_KEY not in raw and JWT not in raw and API_KEY not in caplog.text
    assert store.goals() == [] and store.constraints() == {} and store.value(presets.ACTIVE_KEY) is None


def test_tool_reports_bad_input(runtime, store):
    assert "days_per_week must be" in call("coach_onboarding_status", goal="x", days_per_week=0)["error"]
    assert "Unknown preset" in call("coach_onboarding_status", preset_id="yoda")["error"]


def test_coach_tools_suggest_setup_once_then_never(history, runtime, store):
    first = call("coach_set_preset")
    assert first["setup"]["next_step"] == "api_key" and "/garmin setup" in first["setup"]["hint"]
    assert "setup" not in call("coach_set_preset")
    onboarding.reset(store)  # a reset shows it again once
    assert "setup" in call("coach_check_in", sync=False)


def test_no_hint_once_complete_or_skipped(history, runtime, store):
    onboarding.skip(store)
    assert "setup" not in call("coach_set_preset")
    onboarding.skip(store, False)
    onboarding.verify_key(runtime, store)
    presets.set_active(store, presets.load(), "physiologist")
    onboarding.save_profile(runtime, store, goal="Base", days_per_week=3)
    onboarding.initial_sync(runtime, store, build_plan=False)
    assert "setup" not in call("coach_set_preset")


# -- the docs never tell anyone to put the key on a command line or in a chat ---------------------

def test_no_surface_suggests_typing_the_key_in_a_command():
    files = subprocess.run(["git", "ls-files", "*.py", "*.md", "*.js", "*.yaml", "*.json"], cwd=ROOT,
                           capture_output=True, text=True, check=True).stdout.split()
    offenders = []
    for name in files:
        if name.startswith("tests/") or name == "CHANGELOG.md":
            continue
        text = (ROOT / name).read_text(encoding="utf-8")
        if re.search(r"config set\s+\$?\{?(?:KEY_ENV|GARMIN_PERSONAL_API_KEY)", text):
            offenders.append(name)
    assert offenders == []


def test_skill_declares_the_masked_prompt_and_the_rules():
    text = (ROOT / "skills" / "garmin" / "SKILL.md").read_text(encoding="utf-8")
    front = text.split("---\n")[1]
    assert "required_environment_variables:\n  - name: GARMIN_PERSONAL_API_KEY" in front
    assert "personalApiToken" in front and "never reaches the chat" in front
    assert "Never ask for the key in the chat, never accept one typed there, and never" in text
    assert "coach_onboarding_status" in text and "verify_key: true" in text


def test_expiry_shown_in_setup(history, runtime, store, monkeypatch):
    from datetime import datetime, timezone
    exp = datetime.now(timezone.utc) + timedelta(days=45, hours=1)
    use_key(monkeypatch, runtime, make_jwt(exp.timestamp()))
    out = commands.handle("setup verify")
    from garmin_trainer.chat import short_day
    assert f"✓ Garmin key: verified, expires {short_day(exp.date())} {exp.year}" in out
