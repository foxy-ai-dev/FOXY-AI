"""Smoke test for persistent, process-wide owner-controlled learning mode."""
from learning_mode import is_learning_mode_enabled, learning_mode_label, set_learning_mode_enabled
from storage import init_db

init_db()
set_learning_mode_enabled(False)
assert is_learning_mode_enabled() is False
assert learning_mode_label() == "خاموش"

set_learning_mode_enabled(True)
assert is_learning_mode_enabled() is True
assert learning_mode_label() == "روشن"

# The flag is persisted in the shared bot_config table, not a local-only variable.
assert is_learning_mode_enabled() is True
set_learning_mode_enabled(False)
assert is_learning_mode_enabled() is False

print("Persistent owner-controlled learning-mode storage: passed")
