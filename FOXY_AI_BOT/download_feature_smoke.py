"""Smoke test for Soroush reply-to-file download and temporary-file cleanup."""
from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

_TEST_ROOT = tempfile.TemporaryDirectory(prefix="foxy-download-smoke-db-")
os.environ["DATABASE_PATH"] = str(Path(_TEST_ROOT.name) / "foxy-smoke.sqlite3")

from bot_core import download_replied_file  # noqa: E402


class FakeSourceMessage:
    def __init__(self, *, size: int = 5, with_media: bool = True):
        self.media = object() if with_media else None
        self.file = SimpleNamespace(name="sample.txt", size=size) if with_media else None


class FakeClient:
    def __init__(self):
        self.downloaded_to = None
        self.sent_payload = None

    async def download_media(self, source, file_path: str):
        assert source is not None
        self.downloaded_to = Path(file_path)
        self.downloaded_to.write_bytes(b"hello")
        return str(self.downloaded_to)

    async def send_file(self, chat_id, file, **kwargs):
        path = Path(file)
        assert path.is_file(), "downloaded file must exist while being resent"
        self.sent_payload = {
            "chat_id": chat_id,
            "filename": path.name,
            "content": path.read_bytes(),
            **kwargs,
        }


class FakeSentMessage:
    def __init__(self):
        self.deleted = False
        self.edited = None

    async def delete(self):
        self.deleted = True

    async def edit_text(self, text: str):
        self.edited = text


class FakeMessage:
    def __init__(self, source, client):
        self.reply_to_message = SimpleNamespace(raw=source)
        self.client = client
        self.chat_id = "soroush-download-smoke-chat"
        self.message_id = 202
        self.id = 202
        self.chat = SimpleNamespace(id=self.chat_id, type="group")
        self.sent_texts = []
        self.status_message = None

    async def reply(self, text: str):
        self.sent_texts.append(text)
        self.status_message = FakeSentMessage()
        return self.status_message


async def main() -> None:
    client = FakeClient()
    message = FakeMessage(FakeSourceMessage(), client)
    await download_replied_file(message)

    assert client.sent_payload is not None
    assert client.sent_payload["chat_id"] == message.chat_id
    assert client.sent_payload["content"] == b"hello"
    assert client.sent_payload["reply_to"] == message.message_id
    assert client.sent_payload["progress"] is False
    assert message.status_message and message.status_message.deleted
    assert client.downloaded_to is not None and not client.downloaded_to.exists(), (
        "temporary downloaded file must be removed after sending"
    )

    oversized_client = FakeClient()
    oversized_message = FakeMessage(FakeSourceMessage(size=60 * 1024 * 1024), oversized_client)
    await download_replied_file(oversized_message)
    assert oversized_client.sent_payload is None
    assert any("۵۰ مگابایت" in item for item in oversized_message.sent_texts)

    empty_client = FakeClient()
    empty_message = FakeMessage(FakeSourceMessage(with_media=False), empty_client)
    await download_replied_file(empty_message)
    assert empty_client.sent_payload is None
    assert any("رسانه" in item for item in empty_message.sent_texts)

    print("Soroush replied-file download, size guard and temporary cleanup: passed")


if __name__ == "__main__":
    asyncio.run(main())
