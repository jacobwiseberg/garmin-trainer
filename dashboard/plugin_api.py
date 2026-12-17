"""Backend for the Hermes Desktop panel, mounted at ``/api/plugins/garmin-trainer/``.

Read-only against Garmin. The ``/coach`` routes read and write only the plugin's local database (and
the exported ``.ics``).
Hermes imports this file on its own (only when ``garmin-trainer`` is in ``plugins.enabled``), so the
sibling ``garmin_trainer`` package is loaded by path under a private module name. Every route
answers 200 with a ``state`` (``ok``, ``not_configured``, ``auth_error``, ``rate_limited``,
``error``) and never returns the API key or the access token.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import sys
from pathlib import Path

from typing import Any, Optional

from fastapi import APIRouter, Body, Request

# Why sys.modules: Hermes imports this file standalone (no parent package, so no relative import),
# and the package's own relative imports (``from .client import ...``) need it registered under some
# name. It is registered under a private name derived from this checkout's path, never a Hermes
# module name, and nothing in Hermes is replaced; sys.path is not touched. This is the same loader
# the official plugins use for their dashboard API (hermes-official-plugins:
# hermes-security/dashboard/plugin_api.py; memory-wiki does the same for one module).
_PACKAGE_PATH = Path(__file__).resolve().parents[1] / "garmin_trainer"
_PACKAGE_NAME = "_garmin_trainer_panel_" + hashlib.sha256(str(_PACKAGE_PATH).encode()).hexdigest()[:12]


def _load_package():
    if _PACKAGE_NAME not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            _PACKAGE_NAME, _PACKAGE_PATH / "__init__.py", submodule_search_locations=[str(_PACKAGE_PATH)])
        if spec is None or spec.loader is None:
            raise ImportError("garmin_trainer package not found next to the dashboard folder")
        package = importlib.util.module_from_spec(spec)
        sys.modules[_PACKAGE_NAME] = package
        try:
            spec.loader.exec_module(package)
        except Exception:
            sys.modules.pop(_PACKAGE_NAME, None)
            raise
    return (importlib.import_module(".panel", _PACKAGE_NAME),
            importlib.import_module(".runtime", _PACKAGE_NAME))


panel, _runtime = _load_package()
# Settings come from config.yaml on every call; the key from Hermes' secret route on every request.
RUNTIME = _runtime.Runtime(get_config=_runtime.hermes_plugin_setting)

router = APIRouter()


def _flag(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# Plain ``def`` handlers: FastAPI runs them in a worker thread with the request's profile scope.
@router.get("/status")
def status(check: str = "false") -> dict:
    """Key configured, key expiry if known, and with ``check=true`` a live token exchange."""
    return panel.status(RUNTIME, check=_flag(check))


@router.get("/today")
def today() -> dict:
    """Today's overview: sleep, HRV, Body Battery, stress, steps, resting HR, last activity."""
    return panel.today(RUNTIME)


@router.get("/trends")
def trends(days: str = "28", series: str = "true") -> dict:
    """Baselines, flags as short signals and, by default, the daily series behind them."""
    return panel.trend(RUNTIME, days, include_series=_flag(series))


@router.get("/series")
def series(metric: str = "hrv", days: str = "28") -> dict:
    """Daily values of one metric (hrv, rhr, sleep, sleep_score, stress, body_battery, steps, intensity)."""
    return panel.series(RUNTIME, metric, days)


@router.get("/overview")
def overview(days: str = "28", fresh: str = "false") -> dict:
    """Everything the panel shows in one request; ``fresh=true`` bypasses the short response cache."""
    return panel.overview(RUNTIME, days, fresh=_flag(fresh))


# -- coaching hub (local database; the check-in also syncs read-only from Garmin) ------------------

@router.get("/coach")
def coach() -> dict:
    """Presets, this week's plan with adaptations, and the last check-in."""
    return panel.coach_overview(RUNTIME)


@router.post("/coach/preset")
def coach_preset(payload: Optional[dict] = None) -> dict:
    """Switch the active preset: ``{"preset_id": "injury-averse"}``."""
    return panel.coach_set_preset(RUNTIME, (payload or {}).get("preset_id"))


@router.post("/coach/check-in")
def coach_check_in(payload: Optional[dict] = None) -> dict:
    """Judge today's readiness and adapt today's session; ``{"recheck": true}`` re-judges."""
    return panel.coach_check_in(RUNTIME, recheck=_flag((payload or {}).get("recheck", False)))


@router.post("/coach/calendar")
def coach_calendar(payload: Optional[dict] = None) -> dict:
    """Write the plan to ``plugin-data/garmin-trainer/calendar/garmin-trainer.ics``; returns its path."""
    return panel.coach_export_calendar(RUNTIME, (payload or {}).get("weeks", 4))


# -- onboarding walkthrough ------------------------------------------------------------------------
# GET returns the steps and key status (configured / verified / expiry), never the key.

@router.get("/onboarding")
def onboarding() -> dict:
    return panel.onboarding_overview(RUNTIME)


@router.post("/onboarding/key")
def onboarding_key(request: Request, payload: Any = Body(None)) -> dict:
    """Write-only: ``{"key": ...}`` goes to Hermes' secret store; the response never contains it.

    ``Any`` rather than a model: a validation error would echo the body back. Every ``/api/`` route
    already needs the dashboard session (Hermes' auth middleware); a plugin host additionally marks
    whether the original request passed the sensitive-route check, and a request it marks as not
    admitted is refused."""
    admitted = getattr(request.state, "hosted_http_authenticated", None) is not False
    return panel.onboarding_save_key(RUNTIME, payload, admitted=admitted)


@router.post("/onboarding/verify")
def onboarding_verify() -> dict:
    """Read-only probe of the saved key; records only when it worked and when the key expires."""
    return panel.onboarding_verify(RUNTIME)


@router.post("/onboarding/preset")
def onboarding_preset(payload: Optional[dict] = None) -> dict:
    return panel.onboarding_preset(RUNTIME, (payload or {}).get("preset_id"))


@router.post("/onboarding/profile")
def onboarding_profile(payload: Optional[dict] = None) -> dict:
    """``{"goal", "days_per_week", "week_starts_on", "available_days", "sport", "notes"}``."""
    return panel.onboarding_profile(RUNTIME, payload or {})


@router.post("/onboarding/sync")
def onboarding_sync(payload: Optional[dict] = None) -> dict:
    """The first history sync, baselines and (``build_plan``, default true) the first week."""
    return panel.onboarding_sync(RUNTIME, build_plan=(payload or {}).get("build_plan", True) is not False)


@router.post("/onboarding/skip")
def onboarding_skip(payload: Optional[dict] = None) -> dict:
    return panel.onboarding_skip(RUNTIME, (payload or {}).get("skipped", True))


@router.post("/onboarding/reset")
def onboarding_reset() -> dict:
    return panel.onboarding_reset(RUNTIME)

