"""The Desktop onboarding routes: the write-only key route, the read-only probe, the walkthrough steps,
and the guarantee that no route returns, logs or echoes the key."""

from __future__ import annotations

import importlib
import json
import logging
import sys
import types

import pytest

from conftest import API_KEY, TODAY, make_jwt
from test_onboarding import FakeSecretStore
from test_panel import api, coach_api  # noqa: F401  (fixtures)

NEW_KEY = "new-garmin-key-ABCDEF0123456789abcdef"
KEY_ENV = "GARMIN_PERSONAL_API_KEY"


@pytest.fixture
def secrets(monkeypatch, coach_api):
    """Hermes' secret port faked as an in-memory store that the runtime and its client read from."""
    backend = FakeSecretStore()
    module = types.ModuleType("hermes_secret_port")
    module.resolve_secret_store = lambda name: types.SimpleNamespace(open=lambda: backend)
    monkeypatch.setitem(sys.modules, "hermes_secret_port", module)

    def current():
        return backend.values.get(KEY_ENV)
    monkeypatch.setattr(coach_api.RUNTIME, "_key_provider", current)
    for client in coach_api.RUNTIME._clients.values():
        monkeypatch.setattr(client, "_key_provider", current)
    return backend


class Req:
    """What the route reads from a request: only ``request.state``."""
    def __init__(self, admitted=None):
        self.state = types.SimpleNamespace() if admitted is None else types.SimpleNamespace(
            hosted_http_authenticated=admitted)


def dumps(x) -> str:
    return json.dumps(x, default=str)


def test_walkthrough_over_the_routes(coach_api, secrets):
    ob = coach_api.onboarding()
    assert ob["state"] == "ok" and ob["current_step"] == "api_key" and ob["key"]["configured"] is False
    assert len(ob["key_steps"]) == 3 and any("hermes plugins config" in w for w in ob["key_where"])

    saved = coach_api.onboarding_key(Req(), {"key": f"  {NEW_KEY}\n"})
    assert saved == {"state": "ok", "saved": True, "stored_as": KEY_ENV,
                     "next": "Test the connection to verify the key with a read-only request."}
    assert secrets.values == {KEY_ENV: NEW_KEY}
    ob = coach_api.onboarding()
    assert ob["key"]["configured"] is True and ob["key"]["verified_at"] is None

    verified = coach_api.onboarding_verify()
    assert verified["key_check"]["ok"] is True and verified["current_step"] == "preset"
    assert coach_api.onboarding_preset({"preset_id": "injury-averse"})["preset"]["id"] == "injury-averse"
    out = coach_api.onboarding_profile({"goal": "10k", "days_per_week": 3, "week_starts_on": "sunday"})
    assert out["current_step"] == "initial_sync" and out["profile"]["week_starts_on"] == "sunday"
    done = coach_api.onboarding_sync({"build_plan": True})
    assert done["complete"] is True and done["sync"]["days_stored"] >= 28
    assert done["first_week"]["week_start"] == "2026-11-08" and len(done["first_week"]["sessions"]) == 3
    # the hub now shows that week, starting on Sunday
    hub = coach_api.coach()
    assert hub["week"]["week_start"] == "2026-11-01"  # this week's Sunday; the plan starts next Sunday
    for payload in (ob, saved, verified, out, done, hub):
        assert NEW_KEY not in dumps(payload)


def test_routes_never_return_the_key(coach_api, secrets, caplog):
    caplog.set_level(logging.DEBUG)
    secrets.values[KEY_ENV] = NEW_KEY
    payloads = [coach_api.onboarding(), coach_api.onboarding_verify(), coach_api.onboarding_skip({"skipped": True}),
                coach_api.onboarding_skip({"skipped": False}), coach_api.onboarding_reset(), coach_api.status(),
                coach_api.coach(), coach_api.onboarding_key(Req(), {"key": NEW_KEY})]
    for p in payloads:
        text = dumps(p)
        assert NEW_KEY not in text and API_KEY not in text and "Bearer" not in text
    assert NEW_KEY not in caplog.text


@pytest.mark.parametrize("body, message", [
    (None, "must be text"), ("raw string", "must be text"), ([NEW_KEY], "must be text"), ({"key": 12345}, "must be text"),
    ({}, "must be text"), ({"key": "   "}, "empty"), ({"key": "abc"}, "too short"),
    ({"key": "has spaces in the middle of it"}, "spaces"),
])
def test_bad_key_bodies_save_nothing(coach_api, secrets, body, message):
    out = coach_api.onboarding_key(Req(), body)
    assert out["state"] == "error" and message in out["message"]
    assert secrets.values == {}


@pytest.mark.parametrize("error", [OSError, PermissionError, ValueError, RuntimeError])
def test_store_failures_never_echo_the_key(coach_api, secrets, error, caplog):
    caplog.set_level(logging.DEBUG)
    secrets.error = error  # the fake backend raises with the value in its message
    out = coach_api.onboarding_key(Req(), {"key": NEW_KEY})
    assert out["state"] == "error" and NEW_KEY not in dumps(out) and NEW_KEY not in caplog.text
    assert "Settings > Plugins" in out["message"]


def test_unexpected_failure_is_not_logged(coach_api, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    keystore = importlib.import_module(coach_api._PACKAGE_NAME + ".keystore")

    def boom(value):
        raise KeyError(value)  # an exception whose args carry the value
    monkeypatch.setattr(keystore, "save_key", boom)
    out = coach_api.onboarding_key(Req(), {"key": NEW_KEY})
    assert out == {"state": "error", "message": "Could not save the key (KeyError). " + keystore.SETTINGS_HINT}
    assert NEW_KEY not in caplog.text


def test_a_request_the_plugin_host_did_not_admit_is_refused(coach_api, secrets):
    out = coach_api.onboarding_key(Req(admitted=False), {"key": NEW_KEY})
    assert out["state"] == "error" and "not authorized" in out["message"] and secrets.values == {}
    assert coach_api.onboarding_key(Req(admitted=True), {"key": NEW_KEY})["state"] == "ok"


def test_without_hermes_secret_store_there_is_no_fallback(coach_api, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "hermes_secret_port", None)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    out = coach_api.onboarding_key(Req(), {"key": NEW_KEY})
    assert out["state"] == "error" and "Settings > Plugins" in out["message"]
    after = sorted(p.name for p in tmp_path.rglob("*"))
    assert before == after
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert NEW_KEY.encode() not in path.read_bytes()


def test_verify_reports_a_rejected_key(coach_api, secrets, history):
    import httpx
    from garmin_trainer.client import TOKEN_PATH
    secrets.values[KEY_ENV] = NEW_KEY
    history.routes[TOKEN_PATH] = httpx.Response(401)
    out = coach_api.onboarding_verify()
    assert out["key_check"]["ok"] is False and out["key_check"]["reason"] == "key_rejected"
    assert out["current_step"] == "api_key" and NEW_KEY not in dumps(out)


@pytest.fixture
def history(fake):
    return fake


def test_profile_and_preset_errors(coach_api, secrets):
    assert coach_api.onboarding_preset({"preset_id": "yoda"})["state"] == "error"
    assert "days_per_week" in coach_api.onboarding_profile({"goal": "x", "days_per_week": 9})["message"]
    assert coach_api.onboarding_profile(None)["state"] == "ok"  # nothing to save is not an error
    assert coach_api.onboarding_sync({})["state"] == "not_configured"  # no key yet


def test_over_http_the_key_never_comes_back(coach_api, secrets):
    testclient = pytest.importorskip("fastapi.testclient")
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(coach_api.router, prefix="/api/plugins/garmin-trainer")
    http = testclient.TestClient(app)
    base = "/api/plugins/garmin-trainer/onboarding"
    jwt = make_jwt(1_900_000_000)
    bodies = [
        {"json": {"key": NEW_KEY}},
        {"json": NEW_KEY},                       # a bare JSON string
        {"json": [NEW_KEY, jwt]},
        {"content": NEW_KEY, "headers": {"content-type": "application/json"}},  # invalid JSON
        {"content": f'{{"key": "{NEW_KEY}"', "headers": {"content-type": "application/json"}},  # truncated
        {"content": NEW_KEY, "headers": {"content-type": "text/plain"}},
    ]
    for body in bodies:
        response = http.post(base + "/key", **body)
        assert NEW_KEY not in response.text and jwt not in response.text, (body, response.text)
    assert secrets.values == {KEY_ENV: NEW_KEY}  # only the well-formed body saved
    for path in ("", "/verify"):
        response = http.get(base + path) if not path else http.post(base + path, json={})
        assert response.status_code == 200 and NEW_KEY not in response.text
    for method in ("get", "put", "delete"):
        response = getattr(http, method)(base + "/key")
        assert response.status_code == 405 and NEW_KEY not in response.text  # write-only: no read route


def test_routes_are_declared(coach_api):
    routes = {}
    for r in coach_api.router.routes:
        routes.setdefault(r.path, set()).update(getattr(r, "methods", ()) or ())
    expected = {"/onboarding": {"GET"}, "/onboarding/key": {"POST"}, "/onboarding/verify": {"POST"},
                "/onboarding/preset": {"POST"}, "/onboarding/profile": {"POST"}, "/onboarding/sync": {"POST"},
                "/onboarding/skip": {"POST"}, "/onboarding/reset": {"POST"}}
    for path, methods in expected.items():
        assert routes.get(path) == methods, path
