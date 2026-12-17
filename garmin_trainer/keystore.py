"""Save the Personal API key in Hermes' secret store, never anywhere else.

What Hermes exposes to plugins (public API, ``hermes plugins validate`` rule 9):

* Reading: ``agent.secret_scope.get_secret`` resolves the active profile's secrets (its ``.env`` plus
  any configured read-only secret sources such as Bitwarden, 1Password or a command). The plugin
  already reads the key only through it (:func:`garmin_trainer.runtime.read_api_key`).
* Writing: ``hermes_secret_port.resolve_secret_store("local").open().set(name, value, level="agent")``.
  The ``local`` store is the profile's secret file (``<HERMES_HOME>/.env``, written through Hermes'
  own credential writer, which keeps the file private to the user), checked against the profile the
  request is bound to. It is the same place ``hermes plugins config`` and Desktop's Settings > Plugins
  save to. Hermes has no OS-keychain backend for these keys; its vault keychain holds browser logins
  only. A failed write raises an error that never contains the value.
* Prompting: a skill that declares ``required_environment_variables`` makes Hermes open its masked
  "Skill setup" prompt (CLI panel, Desktop/TUI overlay) and saves the answer without the model ever
  seeing it. Messaging platforms cannot show that prompt, so there the user is pointed to a secure
  surface instead.

This module never logs, returns or persists the value, and there is no fallback file: if Hermes'
secret store is unavailable, saving fails with a message saying where to enter the key instead.
"""

from __future__ import annotations

from typing import Any

from .client import KEY_ENV

MIN_KEY_CHARS = 16
MAX_KEY_CHARS = 8192
SETTINGS_HINT = ("Save it in Hermes Desktop under Settings > Plugins > garmin-trainer, or in a terminal with "
                 "`hermes plugins config garmin-trainer`.")


class KeyStoreError(Exception):
    """Saving failed. The message never contains the key."""


class KeyStoreUnavailable(KeyStoreError):
    """Hermes' secret store is not reachable from here."""


def check_shape(value: Any) -> str:
    """The key with surrounding whitespace removed, or a ValueError that does not quote it."""
    if not isinstance(value, str):
        raise ValueError("The key must be text.")
    key = value.strip()
    if not key:
        raise ValueError("The key is empty.")
    if len(key) < MIN_KEY_CHARS:
        raise ValueError("That is too short to be a Garmin Personal API key. Copy the whole key Garmin showed you.")
    if len(key) > MAX_KEY_CHARS:
        raise ValueError("That is too long to be a Garmin Personal API key.")
    if any(c.isspace() for c in key) or not key.isascii() or not key.isprintable():
        raise ValueError("The key contains spaces or characters a Garmin key does not have. Copy it again.")
    return key


def _store():
    try:
        from hermes_secret_port import resolve_secret_store
    except Exception:  # outside Hermes
        raise KeyStoreUnavailable("Saving the key needs Hermes' secret store. " + SETTINGS_HINT) from None
    try:
        return resolve_secret_store("local").open()
    except Exception:
        raise KeyStoreUnavailable("Hermes' secret store is not available here. " + SETTINGS_HINT) from None


def save_key(value: Any) -> dict:
    """Store ``value`` as ``GARMIN_PERSONAL_API_KEY`` in the active profile's Hermes secret store.

    Returns where it went, never the value. Errors are replaced with fixed messages (chains dropped):
    a backend error may carry plaintext."""
    try:
        key = check_shape(value)
    finally:
        del value
    store = _store()
    failure = None
    try:
        store.set(KEY_ENV, key, level="agent")
    except PermissionError:
        failure = KeyStoreError("This Hermes profile does not allow saving credentials from here. " + SETTINGS_HINT)
    except ValueError:
        failure = KeyStoreError("Hermes refused to store the key under this name. " + SETTINGS_HINT)
    except Exception:  # SecretWriteFailed or a backend error: may contain plaintext, never chain it
        failure = KeyStoreError("Hermes could not write its secret store. " + SETTINGS_HINT)
    finally:
        del key
    if failure is not None:
        raise failure
    return {"saved": True, "stored_as": KEY_ENV, "store": "hermes-local"}


def forget_key() -> bool:
    """Remove the key from the profile's secret store; True when it was there."""
    store = _store()
    try:
        return bool(store.delete(KEY_ENV, level="agent"))
    except Exception:
        raise KeyStoreError("Hermes could not update its secret store. " + SETTINGS_HINT) from None
