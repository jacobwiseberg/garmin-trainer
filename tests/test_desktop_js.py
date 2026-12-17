"""The Desktop panel's JavaScript: the coaching hub renders from the backend's payloads, and the
panel never handles a credential."""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from conftest import ROOT

PLUGIN_JS = ROOT / "desktop" / "plugin.js"


def _code_only(source: str) -> str:
    """plugin.js without // comments (block comments are not used in the file)."""
    return "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in source.splitlines())


def test_panel_renders_the_coaching_hub():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run([node, str(ROOT / "tests" / "js" / "panel_test.mjs")], capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, result.stderr or result.stdout
    assert "desktop panel checks passed" in result.stdout


def _function(code: str, name: str) -> str:
    """The source of ``function name(...) {...}`` (top-level, brace-matched)."""
    start = re.search(rf"(?:export )?function {name}\(", code).start()
    depth, i = 0, code.index("{", code.index(")", start))
    for j in range(i, len(code)):
        depth += {"{": 1, "}": -1}.get(code[j], 0)
        if depth == 0:
            return code[start:j + 1]
    raise AssertionError(name)


def test_the_key_moves_only_from_the_field_to_the_write_only_route():
    code = _code_only(PLUGIN_JS.read_text(encoding="utf-8"))
    # no storage, logging, messaging or direct network API anywhere in the panel
    for api in (r"localStorage", r"sessionStorage", r"indexedDB", r"document\.cookie", r"\bcaches\.",
                r"BroadcastChannel", r"postMessage", r"\bconsole\.", r"\bfetch\(", r"XMLHttpRequest",
                r"WebSocket\(", r"sendBeacon", r"history\.(push|replace)State", r"location\.hash"):
        assert not re.search(api, code), api
    # the key's only path: KeyStep's field state -> a local -> POST /onboarding/key
    key_step = _function(code, "KeyStep")
    assert code.count("keyText") == key_step.count("keyText")  # nowhere outside KeyStep
    assert code.count("'/onboarding/key'") == 1 and key_step.count("'/onboarding/key', { key: value }") == 1
    save = key_step[key_step.index("const save"):]
    assert save.index("setKeyText('')") < save.index("'/onboarding/key'")  # cleared before sending
    assert re.search(r"type: 'password',\s+value: keyText", key_step)
    assert "autoComplete: 'off'" in key_step and "spellCheck: false" in key_step
    # the value is not interpolated into anything shown or notified
    assert not re.search(r"\$\{\s*(value|keyText)", code)
    assert not re.search(r"notify\([^)]*(value|keyText)", code)


def test_panel_never_touches_other_credentials():
    code = _code_only(PLUGIN_JS.read_text(encoding="utf-8"))
    # Allowed: Garmin's key page (opened in the browser), onboarding copy promising the password is never
    # used, the key field's input type, and the backend's name for the first onboarding step.
    allowed = {"'https://connect.garmin.com/app/settings/personalApiToken'": 1, "your password is never used": 1,
               "type: 'password'": 1}
    for text, count in allowed.items():
        assert code.count(text) == count, text
        code = code.replace(text, "")
    code = code.replace("'api_key'", "").replace("api_key:", "")
    for pattern in (r"token", r"bearer", r"authorization", r"apikey", r"api_key", r"secret", r"password"):
        assert not re.search(pattern, code, re.IGNORECASE), pattern
    assert not re.findall(r"https?://", code)  # the key page, removed above, is the only URL
    routes = set(re.findall(r"(?:rest|onboardingCall)\(\s*[`'](/[a-z/-]+)", code))
    assert routes == {"/coach", "/coach/preset", "/coach/check-in", "/coach/calendar", "/onboarding",
                      "/onboarding/key", "/onboarding/verify", "/onboarding/preset", "/onboarding/profile",
                      "/onboarding/sync", "/onboarding/skip"}  # literal paths; the overview path is a variable


def test_dom_access_is_confined_to_the_calendar_download():
    """The panel renders through React; the only direct DOM use is the local .ics download link, and it
    never writes markup."""
    code = _code_only(PLUGIN_JS.read_text(encoding="utf-8"))
    download = _function(code, "downloadCalendar")
    rest = code.replace(download, "")
    for api in (r"\bdocument\b", r"createObjectURL", r"\bnew Blob\(", r"\bwindow\."):
        assert not re.search(api, rest), api
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|dangerouslySetInnerHTML", code)
    assert "text/calendar" in download and "rel = 'noopener'" in download

