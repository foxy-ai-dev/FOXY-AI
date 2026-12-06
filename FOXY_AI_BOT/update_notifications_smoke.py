"""Smoke tests for deploy progress messages and per-chat release announcements."""
from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory(prefix="foxy-update-notices-") as temp_dir:
    os.environ["DATABASE_URL"] = ""
    os.environ["DATABASE_PATH"] = str(Path(temp_dir) / "foxy-updates.sqlite3")
    os.environ["FOXY_RELEASE_ID"] = "smoke-release-1"

    from release_info import (
        RELEASE_FEATURES, UPDATE_COMPLETE_MESSAGE, UPDATE_IN_PROGRESS_MESSAGE,
        current_release_id,
    )
    from storage import (
        claim_release_notice, has_release_notice, init_db,
        list_installed_group_chat_ids, mark_release_notice, set_group_setting,
    )
    from update_notifications import (
        notify_release_targets, notify_update_in_progress_targets,
        send_release_notice_once,
    )

    init_db()

    assert current_release_id() == "smoke-release-1"
    assert "با موفقیت دانلود و نصب شد" in UPDATE_COMPLETE_MESSAGE
    assert "قابلیت‌های جدید" in UPDATE_COMPLETE_MESSAGE
    assert all(feature in UPDATE_COMPLETE_MESSAGE for feature in RELEASE_FEATURES)
    assert "در حال به‌روزرسانی" in UPDATE_IN_PROGRESS_MESSAGE
    assert "ممکن است برای چند لحظه" in UPDATE_IN_PROGRESS_MESSAGE

    sent = []

    async def record_send(chat_id: str, message: str):
        sent.append((chat_id, message))
        return True

    async def test_one_notice_per_chat():
        sent.clear()
        result = await send_release_notice_once(
            "telegram", "-100100", lambda text: record_send("-100100", text)
        )
        assert result is True
        assert has_release_notice("telegram", "telegram:-100100", "smoke-release-1")
        assert len(sent) == 1
        assert "دانلود و نصب شد" in sent[0][1]

        duplicate = await send_release_notice_once(
            "telegram", "-100100", lambda text: record_send("-100100", text)
        )
        assert duplicate is False
        assert len(sent) == 1, "The same chat must not receive the same release twice"

        # Distinct platform/chat combinations receive their own announcement.
        assert await send_release_notice_once(
            "rubika", "rubika-private-1", lambda text: record_send("rubika-private-1", text)
        )
        assert await send_release_notice_once(
            "soroush", "soroush-private-1", lambda text: record_send("soroush-private-1", text)
        )
        assert len(sent) == 3

    async def test_concurrent_delivery_is_deduplicated():
        sent.clear()

        async def slower_sender(text: str):
            await asyncio.sleep(0.03)
            sent.append(("telegram:-100200", text))

        results = await asyncio.gather(
            *(
                send_release_notice_once("telegram", "-100200", slower_sender)
                for _ in range(6)
            )
        )
        assert sum(results) == 1
        assert len(sent) == 1

    async def test_failed_delivery_can_retry():
        sent.clear()

        async def failing_sender(_text: str):
            raise RuntimeError("simulated network outage")

        failed = await send_release_notice_once("rubika", "retry-chat", failing_sender)
        assert failed is False
        assert not has_release_notice("rubika", "rubika:retry-chat", "smoke-release-1")

        retried = await send_release_notice_once(
            "rubika", "retry-chat", lambda text: record_send("retry-chat", text)
        )
        assert retried is True
        assert has_release_notice("rubika", "rubika:retry-chat", "smoke-release-1")

    async def test_group_broadcast_helpers():
        sent.clear()
        sent_count, failed_count = await notify_release_targets(
            "telegram", ["-100301", "-100302", "-100301"], record_send
        )
        assert sent_count == 2 and failed_count == 0
        assert {item[0] for item in sent} == {"-100301", "-100302"}

        sent.clear()
        sent_count, failed_count = await notify_update_in_progress_targets(
            "soroush", ["group-1", "group-2"], record_send
        )
        assert sent_count == 2 and failed_count == 0
        assert all("در حال به‌روزرسانی" in item[1] for item in sent)

    asyncio.run(test_one_notice_per_chat())
    asyncio.run(test_concurrent_delivery_is_deduplicated())
    asyncio.run(test_failed_delivery_can_retry())
    asyncio.run(test_group_broadcast_helpers())

    set_group_setting("telegram:-100401", "group_installed", 1)
    set_group_setting("rubika:rubika-group-1", "group_installed", 1)
    set_group_setting("-100402", "group_installed", 1)
    assert list_installed_group_chat_ids("telegram") == ["-100401"]
    assert list_installed_group_chat_ids("rubika") == ["rubika-group-1"]
    assert list_installed_group_chat_ids("soroush") == ["-100402"]

print("FOXY update-in-progress and post-deploy release announcements: passed")
print("Per-chat once-only delivery, concurrency deduplication and retry after failed send: passed")
print("Soroush, Telegram and Rubika installed-group discovery: passed")
