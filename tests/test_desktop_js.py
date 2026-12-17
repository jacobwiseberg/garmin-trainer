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


def test_panel_never_touches_credentials():
    code = _code_only(PLUGIN_JS.read_text(encoding="utf-8"))
    # Allowed, once each: Garmin's key page (opened in the browser), the env var's name (shown in the
    # setup command) and onboarding copy promising the password is never used.
    allowed = ("'https://connect.garmin.com/app/settings/personalApiToken'", "'GARMIN_PERSONAL_API_KEY'",
               "your password is never used")
    for text in allowed:
        assert code.count(text) == 1, text
        code = code.replace(text, "")
    # nothing else: no token, bearer header, authorization, key or secret value or variable
    for pattern in (r"token", r"bearer", r"authorization", r"apikey", r"api_key", r"secret", r"password"):
        assert not re.search(pattern, code, re.IGNORECASE), pattern
    # it talks only to its own backend routes, never to Garmin or another host
    assert not re.search(r"\bfetch\(|XMLHttpRequest|WebSocket\(|sendBeacon", code)
    assert not re.findall(r"https?://", code)  # the key page, removed above, is the only URL
    routes = set(re.findall(r"rest\(\s*[`'](/[a-z/-]+)", code))
    assert routes == {"/coach", "/coach/preset", "/coach/check-in", "/coach/calendar"}  # literal paths; the
    # overview path is built from a variable
