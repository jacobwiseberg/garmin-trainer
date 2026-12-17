try:  # Plugin loader imports this as a package; pytest may import the file directly.
    from .garmin_trainer import register
except ImportError:  # pragma: no cover - direct-module test collection only
    from garmin_trainer import register

__all__ = ["register"]
