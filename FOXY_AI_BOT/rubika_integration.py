"""Rubika Bot API adapter for FOXY AI.

This adapter is intentionally independent from the Soroush and Telegram clients.
It shares FOXY's AI service and persistent conversation history while keeping
Rubika chat/user identifiers namespaced.
"""
from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

import httpx

from ai_service import answer as ai_answer

logger = logging.getLogger("foxy_ai.rubika")
_API_ROOT = "https://botapi.rubika.ir/v3"
_MAX_TEXT = 3900


def _stable_user_id(platform_user_id: str) -> int:
    """Map Rubika's string IDs to a stable positive BIGINT for shared storage."""
    digest = hashlib.sha256(("rubika:" + platform_user_id).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)


def _command(text: str) -> tuple[str, str]:
    text = (text or "").strip()
    if not text.startswith("/"):
        return "", text
    parts = text.split(maxsplit=1)
    name = parts[0].split("@", 1)[0].lower()
    return name, parts[1].strip() if len(parts) > 1 else ""


class RubikaClient:
    """Small async client for the documented Rubika Bot API v3."""

    def __init__(self, token: str, webhook_secret: str) -> None:
        self._token = token.strip()
        self._secret = webhook_secret.strip()
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(25.0, connect=8.0),
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
        )
        self._chat_types: dict[str, tuple[float, str]] = {}

    async def close(self) -> None:
        await self._http.aclose()

    async def call(self, method: str, **payload: Any) -> dict[str, Any]:
        url = f"{_API_ROOT}/{self._token}/{method}"
        response = await self._http.post(url, json=payload)
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise RuntimeError("RUBIKA_INVALID_RESPONSE")
        status = str(body.get("status", "")).upper()
        if status and status != "OK":
            # Never include the API URL or token in raised/logged errors.
            detail = str(body.get("status_det") or body.get("error") or "API_ERROR")[:120]
            raise RuntimeError(f"RUBIKA_{method.upper()}_{detail}")
        data = body.get("data", {})
        return data if isinstance(data, dict) else {}

    async def activate_webhook(self, public_base_url: str) -> str:
        if len(self._secret) < 24:
            raise RuntimeError("RUBIKA_WEBHOOK_SECRET_TOO_SHORT")
        identity = await self.call("getMe")
        bot_info = identity.get("bot", identity)
        username = str(bot_info.get("username") or "") if isinstance(bot_info, dict) else ""
        endpoint = f"{public_base_url.rstrip('/')}/rubika/hook/{self._secret}"
        await self.call("updateBotEndpoints", url=endpoint, type="ReceiveUpdate")
        return username or "verified"

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_to_message_id: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "text": (text or "")[:_MAX_TEXT],
        }
        if reply_to_message_id:
            payload["reply_to_message_id"] = str(reply_to_message_id)
        await self.call("sendMessage", **payload)

    async def _chat_type(self, chat_id: str, sender_id: str | None) -> str:
        now = time.monotonic()
        cached = self._chat_types.get(chat_id)
        if cached and cached[0] > now:
            return cached[1]
        try:
            result = await self.call("getChat", chat_id=chat_id)
            chat = result.get("chat", result)
            value = str(chat.get("chat_type") or "").strip()
            if value:
                self._chat_types[chat_id] = (now + 300.0, value)
                return value
        except Exception as exc:
            logger.info("Rubika chat type lookup unavailable (%s)", type(exc).__name__)

        # In a private Rubika conversation the chat ID is normally the user ID.
        fallback = "User" if sender_id and chat_id == sender_id else "Unknown"
        self._chat_types[chat_id] = (now + 30.0, fallback)
        return fallback

    async def process_update(self, payload: dict[str, Any]) -> None:
        update = payload.get("update", payload)
        if not isinstance(update, dict):
            return

        update_type = str(update.get("type") or "")
        if update_type == "StartedBot":
            chat_id = str(update.get("chat_id") or "")
            if chat_id:
                await self.send_message(
                    chat_id,
                    "سلام! من فاکسی، دستیار هوشمند FOXY AI هستم. 🦊\n"
                    "برای گفتگو پیام بده یا از دستور /help استفاده کن.",
                )
            return

        if update_type != "NewMessage":
            # Edits/removals are intentionally not treated as fresh user prompts.
            return

        message = update.get("new_message") or {}
        if not isinstance(message, dict):
            return
        if str(message.get("sender_type") or "").casefold() == "bot":
            return

        chat_id = str(update.get("chat_id") or "")
        sender_id = str(message.get("sender_id") or "")
        message_id = str(message.get("message_id") or "")
        text = str(message.get("text") or "").strip()
        if not chat_id or not text:
            return

        chat_type = await self._chat_type(chat_id, sender_id)
        is_private = chat_type.casefold() == "user" or (
            chat_type == "Unknown" and bool(sender_id) and chat_id == sender_id
        )
        if chat_type.casefold() == "channel":
            return

        command, argument = _command(text)
        if is_private and command == "/start":
            await self.send_message(
                chat_id,
                "سلام! 🦊\nمن فاکسی هستم؛ دستیار هوشمند FOXY AI.\n"
                "سؤالت رو بنویس یا /ask و بعد سؤال رو بفرست.\n"
                "برای دیدن راهنما، /help رو بزن.",
                message_id,
            )
            return
        if command in {"/help", "/start"}:
            await self.send_message(
                chat_id,
                "🦊 راهنمای FOXY AI در روبیکا\n\n"
                "چت خصوصی: سؤال خودت رو مستقیم بنویس.\n"
                "/ask متن سؤال — پرسیدن از هوش مصنوعی\n"
                "/help — راهنما\n\n"
                "گروه: برای پاسخ گرفتن، پیام رو با «فاکسی» یا /ask شروع کن.\n"
                "نمونه: فاکسی درباره منظومه شمسی توضیح بده",
                message_id,
            )
            return

        if is_private:
            prompt = argument if command == "/ask" else text
            if command and command != "/ask":
                return
            group_mode = False
        else:
            if command == "/ask":
                prompt = argument
            elif text == "فاکسی":
                await self.send_message(chat_id, "جانم؟ سؤال یا درخواستت رو بعد از «فاکسی» بنویس.", message_id)
                return
            elif text.startswith("فاکسی "):
                prompt = text[len("فاکسی "):].strip()
            else:
                return
            group_mode = True

        if not prompt:
            await self.send_message(chat_id, "متن سؤال رو هم بنویس تا بررسی کنم.", message_id)
            return

        user_id = _stable_user_id(sender_id or chat_id)
        history_chat_id = f"rubika:{chat_id}"
        try:
            reply = await ai_answer(history_chat_id, user_id, prompt, group_mode=group_mode)
        except RuntimeError as exc:
            if str(exc) == "AI_NOT_CONFIGURED":
                reply = "هوش مصنوعی هنوز در تنظیمات سرور پیکربندی نشده است."
            else:
                logger.warning("Rubika AI request failed (%s)", str(exc)[:80])
                reply = "ارتباط با سرویس هوش مصنوعی برقرار نشد. کمی بعد دوباره امتحان کن."
        except Exception as exc:
            logger.exception("Unexpected Rubika AI error (%s)", type(exc).__name__)
            reply = "پردازش پیام کامل نشد. لطفاً دوباره تلاش کن."

        await self.send_message(chat_id, reply, message_id)
