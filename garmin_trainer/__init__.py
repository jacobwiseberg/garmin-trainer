"""Garmin Trainer for Hermes Agent, through Garmin's official Personal API (unofficial plugin)."""

from __future__ import annotations

from pathlib import Path

__version__ = "0.3.1"

TOOLSET = "garmin"
SKILL_DIR = Path(__file__).resolve().parent.parent / "skills" / "garmin"

MORNING_BRIEF_PROMPT = (
    "Write the user's morning readiness brief from their Garmin data, following the garmin skill. "
    "Call garmin_today, then garmin_trends with days=28. In at most 8 short lines: how they slept, "
    "overnight HRV and resting heart rate against their own baseline, Body Battery at wake, any trend "
    "flags, and one practical suggestion for today's training load ({focus}). Use the user's language. "
    "Say it is not medical advice only if you mention a health concern. If the Garmin tools are "
    "unavailable or the key was rejected, reply with one line saying so and how to fix it."
)


def _uncached_check(fn) -> None:
    """Hermes caches a ``check_fn`` verdict for 30 s and drops it on no settings save, so a "no key"
    probed just before the user saves one would hide the tools until it expires. The check is a
    local secret lookup (no network), the kind Hermes' ``no_cache_check_fn`` exists for."""
    try:
        from tools.registry import no_cache_check_fn
        no_cache_check_fn(fn)
    except Exception:  # outside Hermes, or a Hermes without the marker: keep the cached verdict
        pass


def register(ctx) -> None:
    # No network or attribute reads beyond get_config here: register() also runs in validators.
    from .commands import handle
    from .context import DailyContext
    from .runtime import RUNTIME, key_configured
    from .tools import NO_KEY_TOOLS, TOOLS

    RUNTIME.bind(ctx.get_config)
    _uncached_check(key_configured)
    for name, schema, handler, emoji in TOOLS:
        if name in NO_KEY_TOOLS:  # setup itself: offered before a key exists
            ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handler, emoji=emoji)
            continue
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handler,
                          check_fn=key_configured, requires_env=["GARMIN_PERSONAL_API_KEY"], emoji=emoji)
    ctx.register_hook("pre_llm_call", DailyContext(RUNTIME))
    ctx.register_command("garmin", handler=handle, args_hint="[status|today|setup|help]",
                         description="Garmin Trainer: status, today's overview, guided setup, help")
    ctx.register_skill("garmin", SKILL_DIR / "SKILL.md",
                       description="Use and interpret Garmin sleep, HRV, Body Battery, stress, training intensity and fitness age data")
    ctx.register_automation_blueprint(
        "morning-readiness",
        title="Morning readiness brief",
        description="Every morning: last night's sleep, HRV and resting heart rate against your own baseline, "
                    "Body Battery and a suggestion for today's training, from your Garmin watch.",
        schedule_template="{minute} {hour} * * {dow}",
        prompt_template=MORNING_BRIEF_PROMPT,
        category="daily",
        slots=[
            {"name": "time", "type": "time", "label": "What time?", "default": "07:30",
             "help": "24h local time; leave time for the watch to sync after you wake up"},
            {"name": "recurrence", "type": "weekdays", "label": "Repeat on", "default": "everyday",
             "options": ("everyday", "weekdays", "weekends")},
            {"name": "focus", "type": "text", "label": "Training context",
             "default": "general fitness", "help": "for example: marathon build, recovery week, strength"},
            {"name": "deliver", "type": "enum", "label": "Where to deliver?", "default": "origin",
             "options": ("origin", "local", "telegram", "discord", "email"), "strict": False},
        ],
        skills=("garmin-trainer:garmin",),
        tags=("daily", "health", "garmin"),
    )
    ctx.on_unload(_unload)


def _unload() -> None:
    from .runtime import RUNTIME
    from .storage import close_all
    try:
        close_all()
    finally:
        RUNTIME.close()
