"""Onboarding: the four-step state machine, its idempotency, and secret hygiene; and the key store
wrapper around Hermes' public secret port."""

from __future__ import annotations

import logging
import sys
import types
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from conftest import API_KEY, TODAY, make_jwt
from garmin_trainer import keystore, onboarding, presets, storage
from garmin_trainer.client import TOKEN_PATH
from garmin_trainer.storage import Store
from test_sync import history  # noqa: F401  (fixture)

NOW = datetime(2026, 11, 6, 6, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = Store.open_path(tmp_path / "trainer.db", secrets=lambda: (API_KEY,))
    monkeypatch.setattr(storage, "open_store", lambda: s)
    monkeypatch.setattr(presets, "user_presets_dir", lambda: None)
    s.path = tmp_path / "trainer.db"  # type: ignore[attr-defined]  # for the raw-bytes check
    yield s
    s.close()


def use_key(monkeypatch, runtime, key):
    """Make ``key`` the configured key for the runtime and its cached client."""
    monkeypatch.setattr(runtime, "_key_provider", lambda: key)
    for client in runtime._clients.values():
        monkeypatch.setattr(client, "_key_provider", lambda: key)


def step(state, name):
    return next(s for s in state["steps"] if s["id"] == name)


# -- the state machine ---------------------------------------------------------------------------

def test_fresh_profile_without_key_starts_at_api_key(runtime, store, monkeypatch):
    use_key(monkeypatch, runtime, None)
    state = onboarding.status(runtime, store, now=NOW)
    assert state["complete"] is False and state["current_step"] == "api_key"
    assert [s["id"] for s in state["steps"]] == list(onboarding.STEPS)
    assert not any(s["done"] for s in state["steps"])
    assert state["key"] == {"configured": False, "verified_at": None, "expires_at": None}
    assert state["needs_attention"] == "key_missing"
    assert "Never paste it into the chat" in state["next"] and "hermes plugins config garmin-trainer" in state["next"]
    assert store.value(onboarding.STEP_KEY) == "api_key" and store.value(onboarding.COMPLETE_KEY) is False
    assert len(state["presets"]) == 4 and state["preset"] is None


def test_full_walkthrough_in_order(history, runtime, store):
    assert onboarding.status(runtime, store, now=NOW)["needs_attention"] == "key_unverified"

    verified = onboarding.verify_key(runtime, store, now=NOW)
    assert verified == {"ok": True, "verified_at": NOW.isoformat(timespec="seconds"), "expires_at": None}
    assert len(history.calls(TOKEN_PATH)) == 1
    state = onboarding.status(runtime, store, now=NOW)
    assert step(state, "api_key")["done"] and state["current_step"] == "preset"

    onboarding.choose_preset(store, presets.load(), "injury-averse")
    state = onboarding.status(runtime, store, now=NOW)
    assert state["current_step"] == "profile" and state["preset"]["id"] == "injury-averse"

    profile = onboarding.save_profile(runtime, store, goal="Run a 10k in March", days_per_week=3,
                                      week_starts_on="Sunday", available_days="sun tue thu fri",
                                      notes="left knee: no downhill repeats")
    assert profile == {"goal": "Run a 10k in March", "days_per_week": 3, "week_starts_on": "sunday",
                       "available_days": ["sun", "tue", "thu", "fri"], "sport": None,
                       "notes": "left knee: no downhill repeats"}
    assert onboarding.status(runtime, store, now=NOW)["current_step"] == "initial_sync"

    result = onboarding.initial_sync(runtime, store, build_plan=True, today=TODAY)
    assert result["sync"]["days_stored"] >= 28 and "baselines" in result["sync"] and result["onboarding"]["complete"] is True
    week = result["plan"]["weeks"][0]
    assert week["week_start"] == "2026-11-08"  # the Sunday after Friday TODAY: the chosen week start
    assert len(week["sessions"]) == 3 and result["plan"]["goal"] == "Run a 10k in March"
    assert result["plan"]["preset"]["id"] == "injury-averse"
    assert store.value(onboarding.COMPLETE_KEY) is True and store.value(onboarding.STEP_KEY) == "done"
    assert onboarding.status(runtime, store, now=NOW)["next"].startswith("Setup is complete")


def test_steps_done_elsewhere_count_and_status_is_idempotent(history, runtime, store):
    onboarding.verify_key(runtime, store, now=NOW)
    presets.set_active(store, presets.load(), "drill-sergeant")  # through coach_set_preset, say
    first = onboarding.status(runtime, store, now=NOW)
    assert first["current_step"] == "profile"
    writes = store._query("SELECT key, updated_at FROM kv ORDER BY key")
    for _ in range(3):
        assert onboarding.status(runtime, store, now=NOW) == first
    assert store._query("SELECT key, updated_at FROM kv ORDER BY key") == writes  # no churn


def test_complete_stays_complete_but_flags_a_missing_key(history, runtime, store, monkeypatch):
    onboarding.verify_key(runtime, store, now=NOW)
    onboarding.choose_preset(store, presets.load(), "physiologist")
    onboarding.save_profile(runtime, store, goal="Stay fit", days_per_week=2)
    onboarding.initial_sync(runtime, store, build_plan=False, today=TODAY)
    use_key(monkeypatch, runtime, None)
    state = onboarding.status(runtime, store, now=NOW)
    assert state["complete"] is True and state["current_step"] == "api_key"
    assert state["needs_attention"] == "key_missing"


def test_rejected_key_clears_verification(history, runtime, store):
    onboarding.verify_key(runtime, store, now=NOW)
    history.routes[TOKEN_PATH] = httpx.Response(401)
    result = onboarding.verify_key(runtime, store, now=NOW)
    assert result["ok"] is False and result["reason"] == "key_rejected"
    assert API_KEY not in result["message"]
    assert store.value(onboarding.VERIFIED_KEY) is None
    assert onboarding.status(runtime, store, now=NOW)["current_step"] == "api_key"


def test_unreachable_garmin_keeps_previous_verification(history, runtime, store):
    onboarding.verify_key(runtime, store, now=NOW)
    history.routes[TOKEN_PATH] = httpx.Response(503)
    result = onboarding.verify_key(runtime, store, now=NOW + timedelta(hours=1))
    assert result["ok"] is False and result["reason"] == "unreachable"
    assert store.value(onboarding.VERIFIED_KEY) == NOW.isoformat(timespec="seconds")


def test_key_expiry_rotation_and_expired_keys(history, runtime, store, monkeypatch):
    soon = NOW + timedelta(days=30)
    use_key(monkeypatch, runtime, make_jwt(soon.timestamp()))
    assert onboarding.verify_key(runtime, store, now=NOW)["expires_at"] == soon.isoformat(timespec="seconds")
    key = onboarding.status(runtime, store, now=NOW)["key"]
    assert key["expires_in_days"] == 30 and key["expired"] is False and key["verified_at"]
    # a new key (different expiry) needs verifying again
    use_key(monkeypatch, runtime, make_jwt((NOW + timedelta(days=90)).timestamp()))
    state = onboarding.status(runtime, store, now=NOW)
    assert state["key"]["verified_at"] is None and state["needs_attention"] == "key_unverified"
    onboarding.verify_key(runtime, store, now=NOW)
    # past expiry: the step is open again with a renewal message
    later = NOW + timedelta(days=91)
    state = onboarding.status(runtime, store, now=later)
    assert state["key"]["expired"] is True and state["needs_attention"] == "key_expired"
    assert "expired" in state["next"] and "Never paste it into the chat" in state["next"]


def test_verify_without_a_key_makes_no_request(history, runtime, store, monkeypatch):
    use_key(monkeypatch, runtime, None)
    before = len(history.requests)
    result = onboarding.verify_key(runtime, store, now=NOW)
    assert result["ok"] is False and result["reason"] == "key_missing" and len(history.requests) == before


# -- the profile ---------------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs, message", [
    ({"days_per_week": 0}, "from 1 to 7"),
    ({"days_per_week": 8}, "from 1 to 7"),
    ({"days_per_week": 2.5}, "whole number"),
    ({"days_per_week": True}, "whole number"),
    ({"days_per_week": "three"}, "whole number"),
    ({"week_starts_on": "tuesday"}, "monday, sunday, saturday"),
    ({"available_days": "sun funday"}, "unknown weekday"),
    ({"available_days": 5}, "list of weekdays"),
    ({"days_per_week": 4, "available_days": ["sun", "mon"]}, "at least 4 available days"),
    ({"goal": "x" * 201}, "200 characters"),
    ({"notes": "y" * 501}, "500 characters"),
])
def test_profile_validation_writes_nothing(runtime, store, kwargs, message):
    with pytest.raises(ValueError, match=message):
        onboarding.save_profile(runtime, store, goal=kwargs.pop("goal", "A goal"), **kwargs)
    assert store.goals() == [] and store.constraints() == {}


def test_profile_updates_merge_and_replace_the_goal(runtime, store, settings):
    settings["week_starts_on"] = "saturday"
    onboarding.save_profile(runtime, store, goal="Marathon", days_per_week="4")
    assert store.constraints()["week_starts_on"] == "saturday"  # the setting's value, made explicit
    onboarding.save_profile(runtime, store, goal="marathon", available_days=["Monday", "wed", "fri", "sat", "mon"])
    assert len(store.goals()) == 1  # same goal (case-insensitive): not duplicated
    assert store.constraints()["available_days"] == ["mon", "wed", "fri", "sat"]
    assert store.constraints()["days_per_week"] == 4
    onboarding.save_profile(runtime, store, goal="Half marathon")
    assert [g["title"] for g in store.goals()] == ["Half marathon"]
    assert [g["status"] for g in store.goals(None)] == ["abandoned", "active"]


def test_onboarding_week_start_wins_over_the_setting(runtime, store, settings):
    from garmin_trainer import coach
    settings["week_starts_on"] = "monday"
    assert coach.week_starts_on(runtime, store) == "monday"
    onboarding.save_profile(runtime, store, goal="Fitness", days_per_week=3, week_starts_on="sunday")
    assert coach.week_starts_on(runtime, store) == "sunday"
    assert coach.week_starts_on(runtime) == "monday"  # without the store: the setting


def test_profile_text_is_scrubbed_of_secrets(runtime, store):
    onboarding.save_profile(runtime, store, goal=f"10k {API_KEY}", days_per_week=3,
                            notes=f"key is Bearer {make_jwt(2_000_000_000)}")
    profile = onboarding.status(runtime, store, now=NOW)["profile"]
    assert API_KEY not in str(profile) and "eyJ" not in str(profile) and "[redacted]" in profile["goal"]


# -- skip and reset ------------------------------------------------------------------------------

def test_skip_and_reset(history, runtime, store):
    onboarding.skip(store)
    assert onboarding.status(runtime, store, now=NOW)["skipped"] is True
    onboarding.skip(store, False)
    assert onboarding.status(runtime, store, now=NOW)["skipped"] is False
    onboarding.verify_key(runtime, store, now=NOW)
    onboarding.choose_preset(store, presets.load(), "minimum-effective-dose")
    onboarding.reset(store)
    state = onboarding.status(runtime, store, now=NOW)
    assert state["current_step"] == "api_key" and state["preset"]["id"] == "minimum-effective-dose"
    assert store.value(onboarding.VERIFIED_KEY) is None


# -- secret hygiene ------------------------------------------------------------------------------

def test_nothing_derived_from_the_key_is_stored_or_logged(history, runtime, store, monkeypatch, caplog):
    jwt_key = make_jwt((NOW + timedelta(days=30)).timestamp())
    use_key(monkeypatch, runtime, jwt_key)
    caplog.set_level(logging.DEBUG)
    onboarding.verify_key(runtime, store, now=NOW)
    onboarding.choose_preset(store, presets.load(), "physiologist")
    onboarding.save_profile(runtime, store, goal="Base", days_per_week=3)
    state = onboarding.initial_sync(runtime, store, today=TODAY)
    store.close()
    raw = store.path.read_bytes() + b"".join(p.read_bytes() for p in store.path.parent.glob("trainer.db-*"))
    for secret in (jwt_key, jwt_key.split(".")[1], jwt_key.split(".")[2]):
        assert secret.encode() not in raw
        assert secret not in caplog.text and secret not in str(state)
    from garmin_trainer.client import GarminClient
    fingerprint = GarminClient(lambda: jwt_key).fingerprint()
    assert fingerprint.encode() not in raw  # not even the key's fingerprint


# -- the key store -------------------------------------------------------------------------------

class FakeSecretStore:
    def __init__(self, error=None):
        self.values, self.error = {}, error

    def set(self, name, value, *, level):
        assert level == "agent"
        if self.error:
            raise self.error(f"backend failed writing {value}")  # a backend error quoting the value
        self.values[name] = value

    def delete(self, name, *, level):
        return self.values.pop(name, None) is not None


@pytest.fixture
def secret_port(monkeypatch):
    backend = FakeSecretStore()
    module = types.ModuleType("hermes_secret_port")
    module.resolve_secret_store = lambda name: types.SimpleNamespace(open=lambda: backend) if name == "local" else None
    monkeypatch.setitem(sys.modules, "hermes_secret_port", module)
    return backend


def test_save_key_writes_only_to_hermes_secret_store(secret_port, caplog):
    caplog.set_level(logging.DEBUG)
    result = keystore.save_key(f"  {API_KEY}\n")
    assert result == {"saved": True, "stored_as": "GARMIN_PERSONAL_API_KEY", "store": "hermes-local"}
    assert secret_port.values == {"GARMIN_PERSONAL_API_KEY": API_KEY}
    assert API_KEY not in caplog.text
    assert keystore.forget_key() is True and keystore.forget_key() is False


@pytest.mark.parametrize("error", [OSError, PermissionError, ValueError, RuntimeError])
def test_save_key_errors_never_carry_the_value(secret_port, error):
    secret_port.error = error
    with pytest.raises(keystore.KeyStoreError) as info:
        keystore.save_key(API_KEY)
    exc = info.value
    assert API_KEY not in str(exc) and exc.__cause__ is None and exc.__context__ is None
    assert "hermes plugins config garmin-trainer" in str(exc)


@pytest.mark.parametrize("value, message", [
    ("", "empty"), ("   ", "empty"), (None, "must be text"), ("abc123", "too short"),
    ("x" * 9000, "too long"), ("abcd efgh ijkl mnop", "spaces"), ("abcdéfghijklmnopq", "characters"),
])
def test_save_key_rejects_bad_shapes_without_quoting_them(secret_port, value, message):
    with pytest.raises(ValueError, match=message) as info:
        keystore.save_key(value)
    if value and value.strip():
        assert value.strip()[:12] not in str(info.value)
    assert secret_port.values == {}


def test_save_key_without_hermes_has_no_fallback(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "hermes_secret_port", None)  # import fails
    monkeypatch.chdir(tmp_path)
    with pytest.raises(keystore.KeyStoreUnavailable, match="Settings > Plugins"):
        keystore.save_key(API_KEY)
    assert list(tmp_path.iterdir()) == []  # nothing written anywhere


def test_register_does_not_open_the_database_or_touch_the_secret_store(monkeypatch):
    import garmin_trainer
    opened = []
    monkeypatch.setattr(storage, "open_store", lambda: opened.append("db"))
    monkeypatch.setattr(keystore, "_store", lambda: opened.append("secrets"))
    monkeypatch.setattr(onboarding, "status", lambda *a, **k: opened.append("onboarding"))

    class Ctx:
        def __getattr__(self, name):
            return lambda *a, **k: None
    garmin_trainer.register(Ctx())
    assert opened == []
