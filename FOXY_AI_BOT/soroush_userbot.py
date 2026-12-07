"""Soroush personal-account adapter for the shared FOXY feature engine."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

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
    return SplusClient(SESSION_NAME)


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
    def __init__(
        self,
        event: Any,
        account_id: int,
        reply_event: Any | None = None,
        client: SplusClient | None = None,
    ):
        self.raw_event = event
        self.client = client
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
        if sender_id is None and bool(getattr(event, "is_me", False)):
            sender_id = int(account_id)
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
        content = str(text)[:MAX_REPLY_LENGTH]
        try:
            sent = await self.raw_event.reply(content)
            if sent is not None:
                return _SoroushSentMessage(sent)
            # Some Soroush event wrappers return None even when reply metadata
            # is unavailable. Fall back to an explicit chat send so FOXY does
            # not silently treat an empty reply result as a delivered message.
            sender = getattr(self.client, "send_message", None)
            if callable(sender) and self.chat_id is not None:
                logger.warning(
                    "Soroush event.reply returned no message object; falling back to direct send"
                )
                sent = await asyncio.wait_for(
                    sender(self.chat_id, content),
                    timeout=12.0,
                )
                if sent is not None:
                    return _SoroushSentMessage(sent)
                raise RuntimeError("Soroush direct-send returned no message object")
            raise RuntimeError("Soroush event.reply returned no message object")
        except Exception as first_error:
            error_name = type(first_error).__name__.casefold()
            error_text = str(first_error).casefold()
            transient = (
                "connection" in error_name
                or "timeout" in error_name
                or "reset" in error_name
                or "disconnected" in error_text
                or "cannot send requests while disconnected" in error_text
            )
            if not transient:
                raise
            sender = getattr(self.client, "send_message", None)
            if not callable(sender) or self.chat_id is None:
                raise
            logger.warning(
                "Soroush reply connection failed; retrying via direct chat send: error_type=%s",
                type(first_error).__name__,
            )
            # The hosted socket supervisor reconnects automatically with a short
            # backoff. Retry after that window and fall back to a normal chat send.
            await asyncio.sleep(2.2)
            try:
                sent = await asyncio.wait_for(
                    sender(self.chat_id, content),
                    timeout=12.0,
                )
                return _SoroushSentMessage(sent) if sent is not None else None
            except Exception as retry_error:
                logger.warning(
                    "Soroush direct-send retry failed: error_type=%s",
                    type(retry_error).__name__,
                )
                raise retry_error from first_error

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


def register_handlers(
    client: SplusClient,
    account_id: int,
    account_info: dict | None = None,
    on_event: Callable[[str, str | None], None] | None = None,
):
    """Attach incoming messages to FOXY and report metadata-only health events."""
    import bot_core as core
    from storage import init_db
    from persian_commands import resolve_persian_command

    init_db()
    account_id = int(account_id)
    core.bot = _SoroushBotBridge(client, account_id, account_info)

    def notify(stage: str, error_type: str | None = None) -> None:
        if on_event is None:
            return
        try:
            on_event(stage, error_type)
        except Exception as exc:
            logger.debug("UserBot health callback failed (%s)", type(exc).__name__)

    @client.on_message(incoming=True)
    async def on_message(event: Any):
        is_me = bool(getattr(event, "is_me", False))
        is_group = bool(getattr(event, "is_group", False))
        is_private = bool(getattr(event, "is_private", False))
        is_channel = bool(getattr(event, "is_channel", False))

        # In SplusLib, is_channel is True for both broadcast channels AND
        # megagroups. A megagroup has is_group=True as well, so do not drop it.
        # Only ignore broadcast channels, while still processing groups.
        if is_me or (is_channel and not is_group):
            return

        sender = getattr(event, "from_user", None)
        sender_id = _as_int(
            getattr(event, "sender_id", None) or getattr(sender, "id", None)
        )
        if sender_id is None:
            logger.warning(
                "Soroush incoming update skipped: sender_id_missing chat_type=%s",
                "group" if is_group else "private" if is_private else "unknown",
            )
            return
        if sender_id == account_id:
            return
        if not (is_group or is_private):
            raw_chat_type = str(getattr(getattr(event, "chat", None), "type", "unknown"))
            logger.warning(
                "Soroush incoming update skipped: chat_type_unclassified raw_type=%s",
                raw_chat_type[:40],
            )
            return

        chat_id = getattr(event, "chat_id", None)
        if chat_id is None:
            return

        text = getattr(event, "raw_text", None) or getattr(event, "text", None)
        caption = getattr(event, "caption", None)
        media_present = any(
            getattr(event, key, None) not in (None, False, "", [], {})
            for key in ("photo", "video", "document", "file", "voice", "audio", "sticker", "animation")
        )
        logger.info(
            "Soroush incoming event: chat_type=%s has_text=%s has_caption=%s has_media=%s",
            "group" if is_group else "private",
            bool(text),
            bool(caption),
            media_present,
        )
        notify("received")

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

        message = _SoroushMessage(event, account_id, reply_event, client=client)
        token = _CURRENT_MESSAGE.set(message)
        try:
            await core.catch_all(message)
            notify("processed")
        except errors.FloodWaitError as exc:
            wait = getattr(exc, "seconds", None) or getattr(exc, "retry_after", None) or 5
            notify("error", type(exc).__name__)
            logger.warning("Soroush UserBot rate limit; retry after %s seconds", wait)
        except errors.SplusError as exc:
            notify("error", type(exc).__name__)
            logger.warning("Soroush UserBot API failure (%s)", type(exc).__name__)
        except Exception as exc:
            notify("error", type(exc).__name__)
            logger.exception("Unexpected Soroush UserBot message handler failure")
        finally:
            _CURRENT_MESSAGE.reset(token)

    @client.on_message(outgoing=True)
    async def on_outgoing_group_command(event: Any):
        """Process only explicit FOXY commands sent by the connected account in groups.

        Ordinary outgoing messages are ignored to prevent the account from replying
        to itself. This allows the account owner to activate FOXY with «نصب».
        """
        if not bool(getattr(event, "is_me", False)) or not bool(getattr(event, "is_group", False)):
            return
        text = str(getattr(event, "raw_text", None) or getattr(event, "text", None) or "").strip()
        if not text:
            return

        resolved = resolve_persian_command(text)
        is_slash_command = text.startswith("/")
        normalized = text.translate(str.maketrans({"ي": "ی", "ك": "ک"})).strip()
        is_foxy_wake = bool(
            re.match(
                r"^\s*فاکسی(?:\s+جان)?(?=$|[\s،,:؛.!؟-])",
                normalized,
            )
        )
        if not (resolved or is_slash_command or is_foxy_wake):
            return

        chat_id = getattr(event, "chat_id", None)
        if chat_id is None:
            logger.warning("Soroush outgoing group command skipped: chat_id_missing")
            return

        logger.info(
            "Soroush outgoing group command received: command_resolved=%s slash=%s wake=%s",
            bool(resolved), is_slash_command, is_foxy_wake,
        )
        reply_event = getattr(event, "reply_to_message", None)
        if callable(reply_event):
            reply_event = None
        if reply_event is None and _reply_event_id(event) is not None:
            getter = getattr(event, "get_reply_message", None)
            if callable(getter):
                try:
                    reply_event = await getter()
                except Exception as exc:
                    logger.debug("Could not read the outgoing command reply (%s)", type(exc).__name__)

        message = _SoroushMessage(event, account_id, reply_event, client=client)
        token = _CURRENT_MESSAGE.set(message)
        try:
            await core.catch_all(message)
            notify("processed_outgoing_command")
        except errors.FloodWaitError as exc:
            wait = getattr(exc, "seconds", None) or getattr(exc, "retry_after", None) or 5
            notify("error", type(exc).__name__)
            logger.warning("Soroush UserBot outgoing command rate limit; retry after %s seconds", wait)
        except errors.SplusError as exc:
            notify("error", type(exc).__name__)
            logger.warning("Soroush UserBot outgoing command API failure (%s)", type(exc).__name__)
        except Exception as exc:
            notify("error", type(exc).__name__)
            logger.exception("Unexpected Soroush outgoing group command failure")
        finally:
            _CURRENT_MESSAGE.reset(token)

    logger.info("Soroush UserBot incoming-message handler registered")
    logger.info("Soroush UserBot outgoing group-command handler registered")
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
