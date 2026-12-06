"""Soroush personal-account adapter for the shared FOXY feature engine."""
from __future__ import annotations

import asyncio
import contextvars
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from spluslib import SplusClient, errors  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger("foxy.soroush_userbot")

DATA_DIR = ROOT / "data"
SESSION_NAME = str(DATA_DIR / "foxy_soroush_personal")
MAX_REPLY_LENGTH = 3800
_CURRENT_MESSAGE: contextvars.ContextVar[Any | None] = contextvars.ContextVar(
    "foxy_soroush_current_message", default=None
)


def build_client() -> SplusClient:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return SplusClient(session=SESSION_NAME)


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _sender_name(event: Any, sender_id: int | None) -> str:
    for key in ("sender_name", "first_name", "name", "full_name"):
        value = getattr(event, key, None)
        if value:
            return str(value)[:80]
    return f"کاربر {sender_id}" if sender_id is not None else "کاربر"


class _SoroushSentMessage:
    def __init__(self, raw: Any):
        self.raw = raw
        self.id = getattr(raw, "id", getattr(raw, "message_id", None))
        self.message_id = getattr(raw, "message_id", self.id)
        self.chat_id = getattr(raw, "chat_id", None)
        self.chat = getattr(raw, "chat", None)

    async def delete(self):
        method = getattr(self.raw, "delete", None)
        return await method() if callable(method) else False

    async def edit_text(self, text: str):
        method = getattr(self.raw, "edit", None) or getattr(self.raw, "edit_text", None)
        return await method(text) if callable(method) else False

    async def edit(self, text: str):
        return await self.edit_text(text)

    def __getattr__(self, name: str):
        return getattr(self.raw, name)


class _SoroushReplyProxy:
    def __init__(self, raw: Any):
        self.raw = raw
        sender_id = _as_int(getattr(raw, "sender_id", None))
        name = _sender_name(raw, sender_id)
        self.from_user = SimpleNamespace(
            id=sender_id, full_name=name, first_name=name,
            username=getattr(raw, "username", None), is_bot=False,
        )
        self.id = getattr(raw, "id", getattr(raw, "message_id", None))
        self.message_id = getattr(raw, "message_id", self.id)
        self.text = getattr(raw, "raw_text", None) or getattr(raw, "text", None)
        self.caption = getattr(raw, "caption", None)

    async def delete(self):
        method = getattr(self.raw, "delete", None)
        return await method() if callable(method) else False

    async def pin(self):
        method = getattr(self.raw, "pin", None)
        return await method() if callable(method) else False

    async def unpin(self):
        method = getattr(self.raw, "unpin", None)
        return await method() if callable(method) else False

    def __getattr__(self, name: str):
        return getattr(self.raw, name)


class _SoroushMessage:
    def __init__(self, event: Any, account_id: int, reply_event: Any | None = None):
        self.raw_event = event
        self.chat_id = getattr(event, "chat_id", None)
        raw_chat = getattr(event, "chat", None)
        self.chat = SimpleNamespace(
            id=self.chat_id,
            type="group" if bool(getattr(event, "is_group", False)) else "private",
            title=(
                getattr(raw_chat, "title", None)
                or getattr(event, "chat_title", None)
                or getattr(event, "title", None)
                or ""
            ),
        )
        sender_id = _as_int(getattr(event, "sender_id", None))
        name = _sender_name(event, sender_id)
        self.from_user = SimpleNamespace(
            id=sender_id, full_name=name, first_name=name,
            username=getattr(event, "username", None), is_bot=False,
        )
        self.text = getattr(event, "raw_text", None) or getattr(event, "text", None)
        self.caption = getattr(event, "caption", None)
        self.id = getattr(event, "id", getattr(event, "message_id", None))
        self.message_id = getattr(event, "message_id", self.id)
        self.reply_to_message = _SoroushReplyProxy(reply_event) if reply_event is not None else None
        self.command_args = ""
        self.account_id = account_id

    async def reply(self, text: str, *args, **kwargs):
        sent = await self.raw_event.reply(str(text)[:MAX_REPLY_LENGTH])
        return _SoroushSentMessage(sent) if sent is not None else None

    async def reply_text(self, text: str, *args, **kwargs):
        return await self.reply(text, *args, **kwargs)

    async def delete(self):
        method = getattr(self.raw_event, "delete", None)
        return await method() if callable(method) else False

    async def edit_text(self, text: str):
        method = getattr(self.raw_event, "edit", None) or getattr(self.raw_event, "edit_text", None)
        return await method(str(text)[:MAX_REPLY_LENGTH]) if callable(method) else False

    def to_dict(self) -> dict:
        method = getattr(self.raw_event, "to_dict", None)
        if callable(method):
            try:
                value = method()
                if isinstance(value, dict):
                    return value
            except Exception:
                pass
        return {
            "message_id": self.message_id,
            "chat": {"id": self.chat_id, "type": self.chat.type, "title": self.chat.title},
            "from_user": {"id": self.from_user.id, "is_bot": False},
            "text": self.text, "caption": self.caption,
        }

    def __getattr__(self, name: str):
        return getattr(self.raw_event, name)


class _SoroushBotBridge:
    def __init__(self, client: SplusClient, account_id: int, identity: dict | None = None):
        self.client = client
        self.account_id = account_id
        self.identity = identity or {
            "id": account_id, "first_name": "حساب شخصی سروش", "is_bot": False,
        }

    async def send_message(self, chat_id: Any, text: str, *args, **kwargs):
        current = _CURRENT_MESSAGE.get()
        if current is not None and str(current.chat_id) == str(chat_id):
            return await current.reply(text)
        sender = getattr(self.client, "send_message", None)
        if not callable(sender):
            raise RuntimeError("Soroush client cannot send a message to this chat")
        sent = await sender(chat_id, str(text)[:MAX_REPLY_LENGTH])
        return _SoroushSentMessage(sent) if sent is not None else None

    async def delete_message(self, *args, **kwargs):
        return False

    async def edit_message_text(self, *args, **kwargs):
        return False

    async def get_me(self):
        return self.identity


def _reply_event_id(event: Any) -> Any:
    for name in ("reply_to_message_id", "reply_to_msg_id", "reply_message_id"):
        value = getattr(event, name, None)
        if value is not None:
            return value
    return None


def register_handlers(client: SplusClient, account_id: int, account_info: dict | None = None):
    import bot_core as core
    from storage import init_db

    init_db()
    account_id = int(account_id)
    core.bot = _SoroushBotBridge(client, account_id, account_info)

    @client.on_message(incoming=True)
    async def on_message(event: Any):
        if bool(getattr(event, "is_me", False)) or bool(getattr(event, "is_channel", False)):
            return
        sender_id = _as_int(getattr(event, "sender_id", None))
        if sender_id is None or sender_id == account_id:
            return
        if not (bool(getattr(event, "is_group", False)) or bool(getattr(event, "is_private", False))):
            return
        chat_id = getattr(event, "chat_id", None)
        if chat_id is None:
            return

        reply_event = getattr(event, "reply_to_message", None)
        if callable(reply_event):
            reply_event = None
        if reply_event is None and _reply_event_id(event) is not None:
            getter = getattr(event, "get_reply_message", None)
            if callable(getter):
                try:
                    reply_event = await getter()
                except Exception as exc:
                    logger.debug("Could not read the replied-to message (%s)", type(exc).__name__)

        message = _SoroushMessage(event, account_id, reply_event)
        token = _CURRENT_MESSAGE.set(message)
        try:
            await core.catch_all(message)
        except errors.FloodWaitError as exc:
            wait = getattr(exc, "seconds", None) or getattr(exc, "retry_after", None) or 5
            logger.warning("Soroush UserBot rate limit; retry after %s seconds", wait)
        except errors.SplusError as exc:
            logger.warning("Soroush UserBot API failure (%s)", type(exc).__name__)
        except Exception:
            logger.exception("Unexpected Soroush UserBot message handler failure")
        finally:
            _CURRENT_MESSAGE.reset(token)

    logger.info("Soroush UserBot connected to the shared FOXY feature engine")
    return on_message


async def main():
    from storage import init_db

    init_db()
    client = build_client()
    phone = input("شماره حساب سروش با کد کشور (مثلاً +98...): ").strip()
    await client.start(phone)
    me = await client.get_me()
    if not isinstance(me, dict) or me.get("is_bot") is True:
        raise RuntimeError("The session is not an authenticated personal Soroush account")
    register_handlers(client, int(me["id"]), me)
    logger.info(
        "FOXY Soroush UserBot connected as %s (account id=%s)",
        " ".join(x for x in (me.get("first_name", ""), me.get("last_name", "")) if x).strip(),
        me.get("id"),
    )
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
