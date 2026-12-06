"""Smoke tests for the faster panel, safe learning review and diagnostics."""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

with tempfile.TemporaryDirectory(prefix="foxy-panel-features-") as temp_dir:
    os.environ["DATABASE_URL"] = ""
    os.environ["DATABASE_PATH"] = str(Path(temp_dir) / "foxy-panel.sqlite3")

    from storage import (
        init_db,
        set_group_speaker_enabled,
        get_group_settings,
        set_auto_suggest_enabled,
        is_auto_suggest_enabled,
        maybe_capture_knowledge_suggestion,
        get_knowledge_suggestions,
        approve_knowledge_suggestion,
        get_shared_knowledge,
        update_shared_knowledge,
        delete_shared_knowledge,
        record_platform_event,
        list_platform_events,
        get_platform_event_counts,
        _connect,
        _execute,
    )

    init_db()

    # Speaker mute expires automatically and is repaired on the next settings read.
    deadline = set_group_speaker_enabled("soroush:group-1", False, auto_reenable_minutes=5)
    assert deadline
    assert get_group_settings("soroush:group-1")["speaker_enabled"] == 0
    expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    with _connect() as db:
        _execute(
            db,
            "UPDATE group_settings SET speaker_reenable_at=? WHERE chat_id=?",
            (expired, "soroush:group-1"),
        )
    settings = get_group_settings("soroush:group-1")
    assert settings["speaker_enabled"] == 1
    assert settings["speaker_reenable_at"] == ""

    # Automatic capture is off by default and only creates review suggestions.
    assert is_auto_suggest_enabled() is False
    candidate = "واژهٔ فاکسی در این پروژه به معنی دستیار هوشمند گروه است."
    assert maybe_capture_knowledge_suggestion(candidate, 101, "soroush") is None
    set_auto_suggest_enabled(True)
    suggestion_id = maybe_capture_knowledge_suggestion(candidate, 101, "soroush")
    assert suggestion_id is not None
    suggestions = get_knowledge_suggestions(10)
    assert len(suggestions) == 1
    assert suggestions[0]["id"] == suggestion_id
    assert suggestions[0]["source_platform"] == "soroush"

    # Sensitive material and plain messages must never enter the review queue.
    assert maybe_capture_knowledge_suggestion(
        "کد تأیید ورود 123456 را برای ورود استفاده کن؛ این یک کد خصوصی است.",
        102, "telegram",
    ) is None
    assert maybe_capture_knowledge_suggestion(
        "سلام، امروز هوا خوب است و بازی جدید را دوست دارم.",
        103, "rubika",
    ) is None
    # Duplicate candidate is deduplicated for the same sender.
    assert maybe_capture_knowledge_suggestion(candidate, 101, "soroush") == suggestion_id

    # Only owner-approved suggestions enter shared memory, then can be edited/deleted.
    assert approve_knowledge_suggestion(suggestion_id, 999) is True
    knowledge = get_shared_knowledge(10)
    assert len(knowledge) == 1
    item_id = knowledge[0]["id"]
    assert update_shared_knowledge(item_id, "فاکسی یک دستیار گروهی است.") is True
    assert get_shared_knowledge(10)[0]["content"] == "فاکسی یک دستیار گروهی است."
    assert delete_shared_knowledge(item_id) is True
    assert get_shared_knowledge(10) == []

    # Telemetry stores messenger, command and safe error code only.
    record_platform_event("telegram", "command", command="/help", status="received")
    record_platform_event("rubika", "error", status="error", error_code="RUBIKA_HTTP_403")
    record_platform_event("soroush", "error", status="reconnecting", error_code="TimeoutError")
    events = list_platform_events(20)
    assert any(e["platform"] == "telegram" and e["command"] == "/help" for e in events)
    assert any(e["platform"] == "rubika" and e["error_code"] == "RUBIKA_HTTP_403" for e in events)
    counts = get_platform_event_counts()
    assert counts["telegram"]["commands"] == 1
    assert counts["rubika"]["errors"] == 1
    assert counts["soroush"]["errors"] == 1

    set_auto_suggest_enabled(False)
    assert is_auto_suggest_enabled() is False

print("Timed speaker re-enable: passed")
print("Owner-reviewed automatic learning and sensitive-content filters: passed")
print("Knowledge edit/delete and per-platform command/error telemetry: passed")
