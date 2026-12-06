"""Smoke test for Soroush reply retry after a transient socket disconnect."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from soroush_userbot import _SoroushMessage


class DisconnectedEvent:
    chat_id = "soroush-smoke-chat"
    id = 100
    message_id = 100

    async def reply(self, _text: str):
        raise ConnectionError("Cannot send requests while disconnected")


class RetryClient:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))
        return SimpleNamespace(id=200, message_id=200, chat_id=chat_id)


async def main() -> None:
    client = RetryClient()
    message = _SoroushMessage(
        DisconnectedEvent(),
        account_id=123,
        client=client,
    )

    original_sleep = asyncio.sleep

    async def no_wait(_seconds: float) -> None:
        return None

    asyncio.sleep = no_wait
    try:
        sent = await message.reply("پاسخ آزمایشی فاکسی")
    finally:
        asyncio.sleep = original_sleep

    assert sent is not None
    assert sent.message_id == 200
    assert client.sent == [("soroush-smoke-chat", "پاسخ آزمایشی فاکسی")]


if __name__ == "__main__":
    asyncio.run(main())
    print("Soroush transient-disconnect reply retry: passed")
