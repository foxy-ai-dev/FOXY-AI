"""Persistent global learning-mode switch for owner-controlled FOXY training."""
from __future__ import annotations

from storage import get_bot_setting, set_bot_setting


def is_learning_mode_enabled() -> bool:
    value = str(get_bot_setting("learning_mode", "off") or "off").strip().casefold()
    return value in {"1", "on", "true", "enabled", "روشن", "فعال"}


def set_learning_mode_enabled(enabled: bool) -> bool:
    """Persist the global learning-mode flag; platform handlers must check owner first."""
    set_bot_setting("learning_mode", "on" if enabled else "off")
    return bool(enabled)


def learning_mode_label() -> str:
    return "روشن" if is_learning_mode_enabled() else "خاموش"
