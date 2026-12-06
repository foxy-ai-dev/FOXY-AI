"""Offline regression checks for the FOXY AI 2.2 release."""
from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="foxy-v22-") as temp_dir:
        os.environ["DATABASE_URL"] = ""
        os.environ["DATABASE_PATH"] = str(Path(temp_dir) / "foxy-v22.sqlite3")

        import storage
        from release_info import RELEASE_VERSION
        from update_notifications import send_release_notice_once, send_update_in_progress

        storage.init_db()
        assert RELEASE_VERSION == "2.2", RELEASE_VERSION

        installed_a, owner_a = storage.claim_group_install("telegram:group-a", "owner-a")
        installed_b, owner_b = storage.claim_group_install("rubika:group-b", "owner-b")
        assert installed_a and owner_a == "owner-a"
        assert installed_b and owner_b == "owner-b"
        assert storage.is_group_manager("telegram:group-a", "owner-a")
        assert storage.revoke_group_install("telegram:group-a")
        assert not storage.is_group_manager("telegram:group-a", "owner-a")
        assert int(storage.get_group_settings("telegram:group-a")["group_installed"]) == 0
        assert storage.is_group_manager("rubika:group-b", "owner-b"), "Other groups must stay installed"

        assert storage.claim_notification_window("telegram", "telegram:chat-1", "smoke", 600)
        assert not storage.claim_notification_window("telegram", "telegram:chat-1", "smoke", 600)
        storage.release_notification_window("telegram", "telegram:chat-1", "smoke")
        assert storage.claim_notification_window("telegram", "telegram:chat-1", "smoke", 600)

        async def run_async_checks() -> None:
            sent: list[str] = []

            async def sender(message: str) -> None:
                sent.append(message)

            first = await send_update_in_progress("telegram", "chat-2", sender)
            second = await send_update_in_progress("telegram", "chat-2", sender)
            assert first is True
            assert second is False
            assert len(sent) == 1, "Restart notices must be throttled per chat"

            release_sent = await send_release_notice_once("telegram", "chat-3", sender)
            duplicate_release = await send_release_notice_once("telegram", "chat-3", sender)
            assert release_sent is True
            assert duplicate_release is False
            assert len(sent) == 2, "The same release must not be announced twice"

        asyncio.run(run_async_checks())

    print("FOXY AI 2.2 smoke checks passed")


if __name__ == "__main__":
    main()
