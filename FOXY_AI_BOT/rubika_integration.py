"""Rubika Bot API adapter for FOXY AI.

The adapter keeps platform-specific chat and user identifiers separate while
reusing FOXY's AI service, memories, shared knowledge, and moderation storage.
Only documented Rubika Bot API operations are used for native moderation.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import re
import tempfile
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

import httpx

from ai_service import answer as ai_answer, classify_group_admin_request
from jokes import get_joke
from challenge_game import handle_challenge, handle_challenge_answer, has_pending_challenge
from mini_game import start_group_number_game, start_group_word_game, answer_group_game, has_active_group_game
from persian_commands import resolve_persian_command
from search_service import search as web_search
from community_features import (
    create_group_poll, vote_group_poll, show_group_poll, close_group_poll,
    submit_group_idea, owner_ideas_text, mark_idea_done, member_profile,
)
from settings import (
    AI_API_KEY,
    AI_MODEL,
    RUBIKA_OWNER_IDS,
    RUBIKA_MODERATOR_IDS,
    WARNING_LIMIT,
    ANTISPAM_WINDOW_SECONDS,
    ANTISPAM_MAX_MESSAGES,
)
from storage import (
    add_memory,
    add_shared_knowledge,
    clear_history,
    clear_memories,
    delete_shared_knowledge,
    get_memories,
    get_shared_knowledge,
    get_storage_backend,
    get_training_prompt,
    set_training_prompt,
    check_storage_connection,
    get_group_settings,
    set_group_setting,
    add_warning,
    get_warnings,
    clear_warnings,
    log_action,
    get_modlog,
    increment_group_messages,
    get_group_message_count,
    record_group_user_message,
    get_group_user_stats,
    get_top_group_users,
    get_bot_setting,
    suggest_knowledge,
    get_knowledge_suggestions,
    approve_knowledge_suggestion,
    reject_knowledge_suggestion,
    set_bot_setting,
    claim_group_install, is_group_manager, set_group_admin,
)

logger = logging.getLogger("foxy_ai.rubika")
_API_ROOT = "https://botapi.rubika.ir/v3"
_MAX_TEXT = 3900
_MAX_FILE_BYTES = 50 * 1024 * 1024
_GROUP_LINK_RE = re.compile(r"(?:https?://|www\.|rubika\.ir/|splus\.ir/|t\.me/)", re.IGNORECASE)
_ENGLISH_RE = re.compile(r"[A-Za-z]")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?98|0)?9\d{9}(?!\d)")
_GROUP_RECENT: dict[tuple[str, str], deque[tuple[float, str]]] = defaultdict(deque)
_RECENT_MESSAGES: dict[tuple[str, str], dict[str, Any]] = {}
_RECENT_ORDER: dict[str, deque[str]] = defaultdict(deque)
_RECENT_LIMIT = 500
_BOT_MESSAGE_IDS: dict[str, set[str]] = defaultdict(set)
_FORCEJOIN_CACHE_TTL = 15.0
_MAX_FORCEJOIN_CHANNELS = 10


def _stable_user_id(platform_user_id: str) -> int:
    """Map a Rubika string ID to a stable positive BIGINT for shared storage."""
    digest = hashlib.sha256(("rubika:" + str(platform_user_id)).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)


def _group_key(chat_id: str) -> str:
    return f"rubika:{chat_id}"


def _normalise_text(value: str) -> str:
    return (
        (value or "")
        .strip()
        .casefold()
        .replace("ي", "ی")
        .replace("ك", "ک")
        .replace("\u200c", " ")
        .replace("ۀ", "ه")
    )


def _parse_command(text: str) -> tuple[str, str]:
    text = (text or "").strip()
    if not text.startswith("/"):
        return "", text
    parts = text.split(maxsplit=1)
    name = parts[0].split("@", 1)[0].lower()
    return name, parts[1].strip() if len(parts) > 1 else ""


def _is_owner(user_id: str | None) -> bool:
    return bool(user_id) and str(user_id) in RUBIKA_OWNER_IDS


def _is_admin(user_id: str | None) -> bool:
    value = str(user_id or "")
    return bool(value) and (value in RUBIKA_OWNER_IDS or value in RUBIKA_MODERATOR_IDS)


def _json_value(raw: Any, expected_type: type, default: Any) -> Any:
    if isinstance(raw, expected_type):
        return raw
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, expected_type) else default
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _remember_message(chat_id: str, message: dict[str, Any], *, is_bot: bool = False) -> None:
    message_id = str(message.get("message_id") or "")
    if not chat_id or not message_id:
        return
    key = (chat_id, message_id)
    _RECENT_MESSAGES[key] = dict(message)
    order = _RECENT_ORDER[chat_id]
    if message_id not in order:
        order.append(message_id)
    while len(order) > _RECENT_LIMIT:
        old_id = order.popleft()
        _RECENT_MESSAGES.pop((chat_id, old_id), None)
        _BOT_MESSAGE_IDS[chat_id].discard(old_id)
    if is_bot:
        _BOT_MESSAGE_IDS[chat_id].add(message_id)


def _target_message(chat_id: str, message: dict[str, Any]) -> dict[str, Any] | None:
    reply_id = str(message.get("reply_to_message_id") or "")
    if not reply_id:
        return None
    return _RECENT_MESSAGES.get((chat_id, reply_id))


def _target_user_id(chat_id: str, message: dict[str, Any]) -> str | None:
    target = _target_message(chat_id, message)
    if not target:
        return None
    target_id = target.get("sender_id")
    return str(target_id) if target_id else None


def _reply_target_id(message: dict[str, Any]) -> str | None:
    value = message.get("reply_to_message_id")
    return str(value) if value else None


def _forcejoin_channels() -> list[dict[str, str]]:
    """Load the cross-restart Rubika required-channel list."""
    channels = _json_value(get_bot_setting("rubika_forcejoin_channels", "[]"), list, [])
    cleaned: list[dict[str, str]] = []
    for item in channels[:_MAX_FORCEJOIN_CHANNELS]:
        if not isinstance(item, dict):
            continue
        chat_id = str(item.get("chat_id") or "").strip()
        link = str(item.get("link") or "").strip()
        title = str(item.get("title") or chat_id).strip()[:60]
        if chat_id and link:
            cleaned.append({"chat_id": chat_id, "link": link, "title": title})
    return cleaned


def _forcejoin_enabled() -> bool:
    return get_bot_setting("rubika_forcejoin_enabled", "0") == "1"


def _safe_json_settings(chat_id: str) -> dict[str, Any]:
    settings = get_group_settings(chat_id)
    for key, typ, default in (
        ("locked_types", list, []),
        ("special_users", list, []),
        ("exempt_users", list, []),
        ("soft_muted_users", list, []),
        ("soft_mutes", dict, {}),
    ):
        settings[key] = _json_value(settings.get(key), typ, default)
    return settings


class RubikaClient:
    """Async client for the documented Rubika Bot API v3."""

    def __init__(self, token: str, webhook_secret: str) -> None:
        self._token = token.strip()
        self._secret = webhook_secret.strip()
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=10.0),
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=25),
            headers={"Accept": "application/json", "Accept-Encoding": "gzip, deflate"},
        )
        self._chat_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._membership_cache: dict[tuple[str, str], tuple[float, bool]] = {}
        self._bot_id = ""
        self._bot_username = ""
        self._share_url = ""

    async def close(self) -> None:
        await self._http.aclose()

    async def call(self, method: str, **payload: Any) -> dict[str, Any]:
        """Call Bot API without allowing token-bearing URLs into logs/errors."""
        url = f"{_API_ROOT}/{self._token}/{method}"
        try:
            response = await self._http.post(url, json=payload)
        except httpx.RequestError as exc:
            raise RuntimeError(f"RUBIKA_NETWORK_{type(exc).__name__}") from None
        if response.status_code >= 400:
            raise RuntimeError(f"RUBIKA_HTTP_{response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise RuntimeError("RUBIKA_INVALID_JSON") from None
        if not isinstance(body, dict):
            raise RuntimeError("RUBIKA_INVALID_RESPONSE")
        status = str(body.get("status", "")).upper()
        if status and status != "OK":
            detail = str(body.get("status_det") or body.get("error") or "API_ERROR")
            detail = re.sub(r"[^A-Za-z0-9_\-\u0600-\u06FF ]", "", detail)[:100]
            raise RuntimeError(f"RUBIKA_{method.upper()}_{detail or 'FAILED'}")
        data = body.get("data", {})
        return data if isinstance(data, dict) else {}

    async def activate_webhook(self, public_base_url: str) -> str:
        if len(self._secret) < 24:
            raise RuntimeError("RUBIKA_WEBHOOK_SECRET_TOO_SHORT")
        identity = await self.call("getMe")
        bot_info = identity.get("bot", identity)
        if isinstance(bot_info, dict):
            self._bot_id = str(bot_info.get("bot_id") or "")
            self._bot_username = str(bot_info.get("username") or "")
            self._share_url = str(bot_info.get("share_url") or "")
        endpoint = f"{public_base_url.rstrip('/')}/rubika/hook/{self._secret}"
        await self.call("updateBotEndpoints", url=endpoint, type="ReceiveUpdate")
        try:
            await self.call(
                "setCommands",
                bot_commands=[
                    {"command": "start", "description": "شروع و راه‌اندازی"},
                    {"command": "help", "description": "راهنمای FOXY AI"},
                    {"command": "about", "description": "درباره FOXY AI"},
                    {"command": "ask", "description": "پرسش از هوش مصنوعی"},
                    {"command": "search", "description": "جست‌وجوی وب"},
                    {"command": "research", "description": "پژوهش و خلاصه‌سازی"},
                    {"command": "joke", "description": "یک شوخی"},
                    {"command": "challenge", "description": "چالش روز و جدول امتیازها"},
                    {"command": "status", "description": "وضعیت ربات"},
                    {"command": "myid", "description": "نمایش شناسه روبیکا"},
                    {"command": "remember", "description": "ذخیره یادداشت"},
                    {"command": "memory", "description": "نمایش یادداشت‌ها"},
                    {"command": "forget", "description": "پاک‌کردن یادداشت‌ها"},
                    {"command": "clearhistory", "description": "پاک‌کردن تاریخچه"},
                    {"command": "download", "description": "دریافت فایل پیام ریپلای‌شده"},
                    {"command": "install", "description": "راهنمای نصب گروه"},
                    {"command": "forcejoin", "description": "مدیریت عضویت اجباری (مالک)"},
                    {"command": "admin", "description": "راهنمای مدیریت گروه"},
                ],
            )
        except Exception as exc:
            logger.info("Rubika command menu could not be registered (%s)", type(exc).__name__)
        return self._bot_username or self._bot_id or "verified"

    async def get_chat(self, chat_id: str) -> dict[str, Any]:
        now = time.monotonic()
        cached = self._chat_cache.get(str(chat_id))
        if cached and cached[0] > now:
            return dict(cached[1])
        result = await self.call("getChat", chat_id=str(chat_id))
        chat = result.get("chat", result)
        if not isinstance(chat, dict):
            raise RuntimeError("RUBIKA_INVALID_CHAT")
        self._chat_cache[str(chat_id)] = (now + 180.0, dict(chat))
        return chat

    async def chat_type(self, chat_id: str, sender_id: str | None) -> str:
        try:
            chat = await self.get_chat(chat_id)
            chat_type = str(chat.get("chat_type") or "")
            if chat_type:
                return chat_type
        except Exception as exc:
            logger.info("Rubika getChat unavailable (%s)", type(exc).__name__)
        if sender_id and str(chat_id) == str(sender_id):
            return "User"
        return "Unknown"

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_to_message_id: str | None = None,
        *,
        chat_keypad: dict[str, Any] | None = None,
        inline_keypad: dict[str, Any] | None = None,
    ) -> str | None:
        chunks = [text[i:i + _MAX_TEXT] for i in range(0, len(text or ""), _MAX_TEXT)] or ["پاسخی برای نمایش وجود ندارد."]
        last_id = None
        for index, chunk in enumerate(chunks):
            payload: dict[str, Any] = {"chat_id": str(chat_id), "text": chunk}
            if index == 0 and reply_to_message_id:
                payload["reply_to_message_id"] = str(reply_to_message_id)
            if index == 0 and chat_keypad:
                payload["chat_keypad_type"] = "New"
                payload["chat_keypad"] = chat_keypad
            if index == 0 and inline_keypad:
                payload["inline_keypad"] = inline_keypad
            result = await self.call("sendMessage", **payload)
            last_id = str(result.get("message_id") or "") or None
            if last_id:
                _remember_message(
                    str(chat_id),
                    {"message_id": last_id, "text": chunk, "sender_id": self._bot_id, "sender_type": "Bot"},
                    is_bot=True,
                )
        return last_id

    async def check_required_membership(
        self,
        user_id: str,
    ) -> tuple[bool, list[dict[str, str]], bool]:
        """Check all configured Rubika channels. Any API uncertainty fails closed."""
        if not _forcejoin_enabled() or _is_owner(user_id):
            return True, [], False
        channels = _forcejoin_channels()
        if not channels:
            return False, [], True

        missing: list[dict[str, str]] = []
        unavailable = False
        now = time.monotonic()
        accepted = {"member", "administrator", "creator", "restricted", "owner"}

        for channel in channels:
            channel_id = channel["chat_id"]
            cache_key = (str(user_id), channel_id)
            cached = self._membership_cache.get(cache_key)
            if cached and cached[0] > now:
                joined = cached[1]
            else:
                try:
                    result = await self.call(
                        "getChatMember",
                        chat_id=channel_id,
                        user_id=str(user_id),
                    )
                    member = result.get("member") or result.get("chat_member") or result
                    if not isinstance(member, dict):
                        raise RuntimeError("RUBIKA_MEMBER_RESPONSE_INVALID")
                    status = str(member.get("status") or "").strip().casefold()
                    if not status:
                        raise RuntimeError("RUBIKA_MEMBER_STATUS_MISSING")
                    if status in accepted:
                        joined = True
                    elif status in {"left", "kicked", "banned", "not_member"}:
                        joined = False
                    else:
                        raise RuntimeError("RUBIKA_MEMBER_STATUS_UNKNOWN")
                    ttl = _FORCEJOIN_CACHE_TTL if joined else 5.0
                    self._membership_cache[cache_key] = (time.monotonic() + ttl, joined)
                except Exception as exc:
                    logger.warning(
                        "Rubika required-channel membership check failed for channel=%s (%s)",
                        channel_id,
                        type(exc).__name__,
                    )
                    unavailable = True
                    missing.append(channel)
                    continue
            if not joined:
                missing.append(channel)

        return not missing and not unavailable, missing, unavailable

    async def send_forcejoin_prompt(
        self,
        chat_id: str,
        *,
        reply_to_message_id: str | None = None,
        group_mode: bool = False,
        channels: list[dict[str, str]] | None = None,
        check_unavailable: bool = False,
    ) -> None:
        channels = channels if channels is not None else _forcejoin_channels()
        if check_unavailable:
            intro = (
                "⚠️ فعلاً نتوانستم عضویت را از روبیکا تأیید کنم. "
                "تا زمانی که بررسی معتبر انجام نشود، دسترسی باز نمی‌شود. "
                "مدیر ربات باید دسترسی ربات به کانال‌ها را بررسی کند.\n\n"
            )
        else:
            intro = (
                "🔒 **عضویت اجباری FOXY AI**\n\n"
                "برای استفاده از امکانات FOXY، ابتدا باید در همه کانال‌های زیر عضو شوی. "
                "بعد از عضویت در کانال‌ها، یک پیام جدید برای فاکسی بفرست؛ عضویت خودکار بررسی می‌شود.\n\n"
            )
        if not channels:
            intro += "هنوز کانال عضویت در تنظیمات ثبت نشده است. لطفاً بعداً دوباره امتحان کن."
            await self.send_message(chat_id, intro, reply_to_message_id)
            return

        rows = []
        lines = [intro]
        for index, channel in enumerate(channels, 1):
            title = channel.get("title") or f"کانال {index}"
            lines.append(f"{index}. {title}")
            rows.append({
                "buttons": [{
                    "id": f"forcejoin_channel_{index}",
                    "type": "Link",
                    "button_text": f"عضویت در {title[:28]}",
                    "button_link": {"type": "url", "link_url": channel["link"]},
                }]
            })
        inline_keypad = {"rows": rows}
        chat_keypad = None
        lines.append("\nپس از عضویت در همه کانال‌ها، یک پیام جدید بفرست تا عضویت خودکار بررسی شود.")
        await self.send_message(
            chat_id,
            "\n".join(lines),
            reply_to_message_id,
            chat_keypad=chat_keypad,
            inline_keypad=inline_keypad,
        )

    async def verify_required_membership(
        self,
        chat_id: str,
        user_id: str,
        message_id: str | None = None,
        *,
        group_mode: bool = False,
    ) -> bool:
        if not _forcejoin_enabled():
            await self.send_message(chat_id, "ℹ️ عضویت اجباری روبیکا در حال حاضر غیرفعال است.", message_id)
            return True
        joined, missing, unavailable = await self.check_required_membership(user_id)
        if joined:
            self._membership_cache = {
                key: value for key, value in self._membership_cache.items()
                if key[0] != str(user_id)
            }
            await self.send_message(chat_id, "✅ عضویت شما در تمام کانال‌های اجباری تأیید شد. دسترسی FOXY فعال است! 🦊", message_id)
            if not group_mode:
                await self._private_command("/start", chat_id, user_id, "", "")
            return True
        await self.send_forcejoin_prompt(
            chat_id,
            reply_to_message_id=message_id,
            group_mode=group_mode,
            channels=missing or _forcejoin_channels(),
            check_unavailable=unavailable,
        )
        return False

    async def guard_forcejoin_access(
        self,
        chat_id: str,
        user_id: str,
        message_id: str | None = None,
        *,
        group_mode: bool = False,
    ) -> bool:
        """Block all Rubika bot features until all required channels are joined."""
        if not _forcejoin_enabled() or _is_owner(user_id):
            return True
        joined, missing, unavailable = await self.check_required_membership(user_id)
        if joined:
            return True
        await self.send_forcejoin_prompt(
            chat_id,
            reply_to_message_id=message_id,
            group_mode=group_mode,
            channels=missing or _forcejoin_channels(),
            check_unavailable=unavailable,
        )
        return False

    async def manage_forcejoin(
        self,
        chat_id: str,
        user_id: str,
        message_id: str,
        args: str,
    ) -> None:
        if not _is_owner(user_id):
            await self.send_message(
                chat_id,
                "⛔ این تنظیم فقط برای مالک روبیکا فعال است. ابتدا /myid را بزن و شناسه را در RUBIKA_OWNER_IDS در Render ثبت کن.",
                message_id,
            )
            return

        parts = (args or "").split(maxsplit=3)
        action = parts[0].lower() if parts else "list"

        if action in {"list", "status"}:
            channels = _forcejoin_channels()
            state = "روشن ✅" if _forcejoin_enabled() else "خاموش"
            lines = [f"🛡 عضویت اجباری روبیکا: {state}", f"تعداد کانال‌ها: {len(channels)}"]
            for index, channel in enumerate(channels, 1):
                lines.append(f"{index}. {channel['title']}\nشناسه: {channel['chat_id']}\n{channel['link']}")
            lines.append(
                "\nدستورات مالک:\n"
                "/forcejoin add شناسه‌کانال لینک‌عضویت نام‌کانال\n"
                "/forcejoin remove شناسه‌کانال\n"
                "/forcejoin on یا /forcejoin off"
            )
            await self._reply_long(chat_id, "\n".join(lines), message_id)
            return

        if action == "on":
            channels = _forcejoin_channels()
            if not channels:
                await self.send_message(chat_id, "ابتدا حداقل یک کانال اضافه کن: /forcejoin add شناسه‌کانال لینک‌عضویت نام‌کانال", message_id)
                return
            set_bot_setting("rubika_forcejoin_enabled", "1")
            self._membership_cache.clear()
            await self.send_message(chat_id, "✅ عضویت اجباری روشن شد. همه کاربران روبیکا باید عضو تمام کانال‌های ثبت‌شده باشند.", message_id)
            return

        if action == "off":
            set_bot_setting("rubika_forcejoin_enabled", "0")
            self._membership_cache.clear()
            await self.send_message(chat_id, "✅ عضویت اجباری روبیکا خاموش شد.", message_id)
            return

        if action == "add":
            if len(parts) < 3:
                await self.send_message(
                    chat_id,
                    "استفاده: /forcejoin add شناسه‌کانال لینک‌عضویت نام‌کانال\n"
                    "نمونه: /forcejoin add c0XXXXXXXX https://rubika.ir/mychannel کانال من",
                    message_id,
                )
                return
            channel_id = parts[1].strip()
            link = parts[2].strip()
            requested_title = (parts[3].strip() if len(parts) > 3 else "")[:60]
            if not re.fullmatch(r"[A-Za-z0-9_@.\-]{4,128}", channel_id):
                await self.send_message(chat_id, "شناسه کانال معتبر نیست؛ شناسه روبیکا را بدون فاصله وارد کن.", message_id)
                return
            parsed = urlsplit(link)
            if parsed.scheme != "https" or parsed.netloc.casefold() not in {"rubika.ir", "www.rubika.ir"} or not parsed.path.strip("/"):
                await self.send_message(chat_id, "لینک باید یک آدرس HTTPS معتبر از rubika.ir باشد.", message_id)
                return
            try:
                channel = await self.get_chat(channel_id)
                chat_type = str(channel.get("chat_type") or "").casefold()
                if chat_type and chat_type != "channel":
                    await self.send_message(chat_id, "شناسه واردشده متعلق به کانال نیست؛ شناسه کانال را وارد کن.", message_id)
                    return
                if not self._bot_id:
                    raise RuntimeError("RUBIKA_BOT_ID_UNKNOWN")
                bot_member = await self.call(
                    "getChatMember",
                    chat_id=channel_id,
                    user_id=self._bot_id,
                )
                member = bot_member.get("member") or bot_member.get("chat_member") or bot_member
                status = str(member.get("status") or "").casefold() if isinstance(member, dict) else ""
                if status not in {"administrator", "creator", "admin", "owner"}:
                    raise RuntimeError("RUBIKA_BOT_NOT_CHANNEL_ADMIN")
            except Exception as exc:
                logger.warning("Force-join channel validation failed (%s)", type(exc).__name__)
                await self.send_message(
                    chat_id,
                    "کانال اضافه نشد. شناسه را بررسی کن و مطمئن شو FOXY AI در همان کانال مدیر است و اجازه مشاهده اعضا دارد.",
                    message_id,
                )
                return

            channels = _forcejoin_channels()
            existing = next((item for item in channels if item["chat_id"] == channel_id), None)
            item = {
                "chat_id": channel_id,
                "link": link,
                "title": requested_title or str(channel.get("title") or channel_id),
            }
            if existing:
                channels = [item if entry["chat_id"] == channel_id else entry for entry in channels]
            else:
                if len(channels) >= _MAX_FORCEJOIN_CHANNELS:
                    await self.send_message(chat_id, f"حداکثر {_MAX_FORCEJOIN_CHANNELS} کانال قابل ثبت است.", message_id)
                    return
                channels.append(item)
            set_bot_setting("rubika_forcejoin_channels", json.dumps(channels, ensure_ascii=False))
            set_bot_setting("rubika_forcejoin_enabled", "1")
            self._membership_cache.clear()
            await self.send_message(
                chat_id,
                f"✅ کانال «{item['title']}» اضافه شد و عضویت اجباری روشن است.\n"
                "کاربران باید در همه کانال‌های ثبت‌شده عضو شوند.",
                message_id,
            )
            return

        if action == "remove":
            if len(parts) < 2:
                await self.send_message(chat_id, "استفاده: /forcejoin remove شناسه‌کانال", message_id)
                return
            channel_id = parts[1].strip()
            channels = [item for item in _forcejoin_channels() if item["chat_id"] != channel_id]
            if len(channels) == len(_forcejoin_channels()):
                await self.send_message(chat_id, "این شناسه در فهرست عضویت اجباری نیست.", message_id)
                return
            set_bot_setting("rubika_forcejoin_channels", json.dumps(channels, ensure_ascii=False))
            if not channels:
                set_bot_setting("rubika_forcejoin_enabled", "0")
            self._membership_cache.clear()
            await self.send_message(chat_id, "✅ کانال از فهرست عضویت اجباری حذف شد.", message_id)
            return

        await self.send_message(
            chat_id,
            "دستور نامعتبر است. /forcejoin list، /forcejoin add، /forcejoin remove، /forcejoin on یا /forcejoin off را استفاده کن.",
            message_id,
        )

    async def edit_message(self, chat_id: str, message_id: str, text: str) -> None:
        await self.call(
            "editMessageText",
            chat_id=str(chat_id),
            message_id=str(message_id),
            text=(text or "")[:_MAX_TEXT],
        )

    async def delete_message(self, chat_id: str, message_id: str) -> None:
        await self.call("deleteMessage", chat_id=str(chat_id), message_id=str(message_id))
        _RECENT_MESSAGES.pop((str(chat_id), str(message_id)), None)

    async def ban_user(self, chat_id: str, user_id: str) -> None:
        await self.call("banChatMember", chat_id=str(chat_id), user_id=str(user_id))

    async def unban_user(self, chat_id: str, user_id: str) -> None:
        await self.call("unbanChatMember", chat_id=str(chat_id), user_id=str(user_id))

    async def download_file(self, file_id: str) -> tuple[bytes, str]:
        info = await self.call("getFile", file_id=str(file_id))
        download_url = str(info.get("download_url") or "")
        if not download_url.startswith("https://"):
            raise RuntimeError("RUBIKA_FILE_URL_MISSING")
        try:
            response = await self._http.get(download_url)
            response.raise_for_status()
        except httpx.RequestError as exc:
            raise RuntimeError(f"RUBIKA_FILE_DOWNLOAD_{type(exc).__name__}") from None
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"RUBIKA_FILE_DOWNLOAD_HTTP_{exc.response.status_code}") from None
        if len(response.content) > _MAX_FILE_BYTES:
            raise RuntimeError("RUBIKA_FILE_TOO_LARGE")
        return response.content, download_url

    async def upload_file(
        self,
        chat_id: str,
        filename: str,
        content: bytes,
        caption: str = "",
        reply_to_message_id: str | None = None,
    ) -> str | None:
        if len(content) > _MAX_FILE_BYTES:
            raise RuntimeError("RUBIKA_FILE_TOO_LARGE")
        extension = Path(filename).suffix.lower()
        if extension in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            file_type = "Image" if extension != ".gif" else "Gif"
        elif extension in {".mp4", ".mov", ".m4v"}:
            file_type = "Video"
        elif extension in {".mp3", ".m4a", ".wav", ".ogg"}:
            file_type = "Music"
        else:
            file_type = "File"

        info = await self.call("requestSendFile", type=file_type)
        upload_url = str(info.get("upload_url") or "")
        if not upload_url.startswith("https://"):
            raise RuntimeError("RUBIKA_UPLOAD_URL_MISSING")
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        try:
            response = await self._http.post(
                upload_url,
                files={"file": (Path(filename).name, content, mime)},
                timeout=httpx.Timeout(60.0, connect=15.0),
            )
            response.raise_for_status()
            body = response.json()
        except httpx.RequestError as exc:
            raise RuntimeError(f"RUBIKA_FILE_UPLOAD_{type(exc).__name__}") from None
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"RUBIKA_FILE_UPLOAD_HTTP_{exc.response.status_code}") from None
        except ValueError:
            raise RuntimeError("RUBIKA_FILE_UPLOAD_INVALID_JSON") from None

        file_data = body.get("data", body) if isinstance(body, dict) else {}
        file_id = str(file_data.get("file_id") or "") if isinstance(file_data, dict) else ""
        if not file_id:
            raise RuntimeError("RUBIKA_FILE_ID_MISSING")
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "file_id": file_id,
            "text": (caption or "")[:1000],
        }
        if reply_to_message_id:
            payload["reply_to_message_id"] = str(reply_to_message_id)
        result = await self.call("sendFile", **payload)
        message_id = str(result.get("message_id") or "") or None
        if message_id:
            _remember_message(
                str(chat_id),
                {"message_id": message_id, "text": caption, "sender_id": self._bot_id, "sender_type": "Bot"},
                is_bot=True,
            )
        return message_id

    async def _reply_long(self, chat_id: str, text: str, reply_to: str | None = None) -> None:
        await self.send_message(chat_id, text, reply_to)

    async def _run_ai(
        self,
        chat_id: str,
        sender_id: str,
        message_id: str | None,
        prompt: str,
        *,
        search_context: str = "",
        group_mode: bool = False,
    ) -> None:
        if not prompt.strip():
            await self.send_message(chat_id, "سؤالت را بعد از دستور بنویس. مثال: /ask چرا آسمان آبی است؟", message_id)
            return
        started = time.monotonic()
        status_id = None
        try:
            status_id = await self.send_message(chat_id, "🤔 در حال فکر کردن...", message_id)
        except Exception as exc:
            logger.info("Rubika progress message unavailable (%s); continuing", type(exc).__name__)
        try:
            final = await ai_answer(
                _group_key(chat_id),
                _stable_user_id(sender_id),
                prompt,
                search_context=search_context,
                group_mode=group_mode,
            )
        except RuntimeError as exc:
            if str(exc) == "AI_NOT_CONFIGURED":
                final = "قابلیت هوش مصنوعی هنوز تنظیم نشده است. مدیر باید AI_API_KEY و AI_MODEL را در تنظیمات سرور وارد کند."
            else:
                logger.warning("Rubika AI error (%s)", str(exc)[:100])
                final = "ارتباط با سرویس هوش مصنوعی برقرار نشد. کمی بعد دوباره امتحان کن."
        except Exception as exc:
            logger.exception("Unexpected Rubika AI error (%s)", type(exc).__name__)
            final = "⚠️ پردازش پیام کامل نشد. لطفاً دوباره تلاش کن."
        final = (final or "پاسخی از سرویس هوش مصنوعی دریافت نشد.").strip()
        edited = False
        if status_id:
            try:
                first_chunk = final[:_MAX_TEXT]
                await self.edit_message(chat_id, status_id, first_chunk)
                edited = True
            except Exception as exc:
                logger.info("Rubika AI status edit unavailable (%s)", type(exc).__name__)
                try:
                    await self.delete_message(chat_id, status_id)
                except Exception:
                    pass
        if not edited:
            await self._reply_long(chat_id, final, message_id)
        elif len(final) > _MAX_TEXT:
            await self._reply_long(chat_id, final[_MAX_TEXT:], message_id)
        logger.info(
            "Rubika AI response completed: group_mode=%s elapsed_seconds=%.2f",
            group_mode, time.monotonic() - started,
        )

    async def _search(self, chat_id: str, message_id: str, query: str, *, research: bool = False, group_mode: bool = False, sender_id: str = "") -> None:
        if not query:
            example = "/research تازه‌ترین قابلیت‌های پایتون" if research else "/search جدیدترین اخبار فناوری"
            await self.send_message(chat_id, "مثال: " + example, message_id)
            return
        status_id = await self.send_message(chat_id, "🔎 دارم در وب جست‌وجو می‌کنم...", message_id)
        try:
            results = await web_search(query)
            if not results:
                text = "نتیجه‌ای پیدا نکردم. عبارت دیگری امتحان کن."
            elif research:
                context_text = "\n\n".join(
                    f"عنوان: {item['title']}\nخلاصه: {item['body']}\nپیوند: {item['url']}"
                    for item in results[:5]
                )
                if not sender_id:
                    text = "برای پژوهش، شناسه فرستنده در پیام موجود نبود."
                else:
                    await self._run_ai(
                        chat_id,
                        sender_id,
                        message_id,
                        "با استفاده از نتایج وب، این موضوع را خلاصه و منبع‌ها را ذکر کن: " + query,
                        search_context=context_text,
                        group_mode=group_mode,
                    )
                    text = ""
            else:
                parts = ["🔎 نتایج جست‌وجو:"]
                for index, item in enumerate(results[:5], 1):
                    parts.append(f"{index}. {item['title']}\n{item['body']}\n{item['url']}")
                text = "\n\n".join(parts)
            if status_id:
                try:
                    await self.delete_message(chat_id, status_id)
                except Exception:
                    pass
            if text:
                await self._reply_long(chat_id, text, message_id)
        except Exception as exc:
            logger.warning("Rubika web search failed (%s)", type(exc).__name__)
            notice = "جست‌وجوی وب فعلاً در دسترس نیست. کمی بعد دوباره تلاش کن."
            if status_id:
                try:
                    await self.edit_message(chat_id, status_id, notice)
                    return
                except Exception:
                    pass
            await self.send_message(chat_id, notice, message_id)

    async def _is_private(self, chat_id: str, sender_id: str, chat_type: str) -> bool:
        return chat_type.casefold() == "user" or (
            chat_type == "Unknown" and bool(sender_id) and str(chat_id) == str(sender_id)
        )

    async def _group_setup(self, chat_id: str, message_id: str | None = None) -> None:
        """Prepare per-group storage silently; explicit «نصب» activates the bot."""
        try:
            get_group_settings(_group_key(chat_id))
        except Exception as exc:
            logger.exception("Rubika group settings initialization failed (%s)", type(exc).__name__)

    async def _activate_group(self, chat_id: str, sender_id: str, message_id: str) -> None:
        installed, owner_id = claim_group_install(_group_key(chat_id), sender_id)
        if not installed:
            if str(owner_id) == str(sender_id):
                await self.send_message(
                    chat_id,
                    "✅ FOXY قبلاً در این گروه نصب شده و مدیریت اصلی همین‌جا برای تو محفوظ است.",
                    message_id,
                )
            return
        set_group_setting(_group_key(chat_id), "speaker_enabled", 1)
        set_group_setting(_group_key(chat_id), "welcome_enabled", 1)
        await self.send_message(
            chat_id,
            "🦊 FOXY AI با موفقیت در این گروه نصب شد!\n\n"
            "👑 تو به‌عنوان مالک اصلی FOXY در این گروه ثبت شدی؛ این نقش فقط برای همین گروه است.\n"
            "🛡 برای مدیرکردن یک نفر، روی پیام او ریپلای کن و «ادمین کردن» را بفرست؛ برای لغو، «حذف ادمین» را بفرست.\n"
            "🤖 هوش مصنوعی گروه روشن است و به پیام‌های عادی پاسخ می‌دهد. برای کنترلش بنویس «هوش مصنوعی خاموش» یا «هوش مصنوعی روشن».\n"
            "🎮 بازی‌های تازه: «بازی حدس عدد» و «بازی کلمات».\n"
            "برای راهنما بنویس «راهنما».",
            message_id,
        )

    async def _report_to_owners(self, report: str) -> int:
        delivered = 0
        for owner_id in RUBIKA_OWNER_IDS:
            try:
                await self.send_message(owner_id, report[:3500])
                delivered += 1
            except Exception as exc:
                logger.info("Rubika report delivery to owner failed (%s)", type(exc).__name__)
        return delivered

    async def _status_text(self, chat_id: str, is_group: bool) -> str:
        lines = [
            "🦊 وضعیت FOXY AI",
            "ربات روبیکا: ✅ فعال",
            f"هوش مصنوعی: {'✅ تنظیم شده' if AI_API_KEY and AI_MODEL else '⚠️ تنظیم نشده'}",
        ]
        try:
            backend = await asyncio.to_thread(
                lambda: (check_storage_connection(), get_storage_backend())[1]
            )
            lines.append(f"پایگاه داده: ✅ متصل ({backend})")
        except Exception as exc:
            logger.warning("Rubika storage status failed (%s)", type(exc).__name__)
            lines.append("پایگاه داده: ❌ در دسترس نیست")
        if is_group:
            group_settings = get_group_settings(_group_key(chat_id))
            # Stay silent and inactive until the first member explicitly sends «نصب».
            if not int(group_settings.get("group_installed") or 0):
                if command in {"/install", "/installgroup"}:
                    await self._activate_group(chat_id, sender_id, message_id)
                return
            if command in {"/install", "/installgroup"}:
                await self._activate_group(chat_id, sender_id, message_id)
                return
            if await self._moderate_group_message(chat_id, sender_id, message, record_stats=not edited):
                return
            if command:
                if not await self.guard_forcejoin_access(chat_id, sender_id, message_id, group_mode=True):
                    return
                await self._handle_group_command(command, chat_id, sender_id, message, args)
                return
            if edited or not text:
                return
            if has_pending_challenge(_group_key(chat_id)):
                sender_name = str(message.get("sender_name") or message.get("first_name") or sender_id)
                reply = handle_challenge_answer(
                    _group_key(chat_id), str(_stable_user_id(sender_id)), sender_name, text
                )
                await self.send_message(chat_id, reply, message_id)
                return
            settings = _safe_json_settings(_group_key(chat_id))
            if has_active_group_game(_group_key(chat_id)):
                game_reply = answer_group_game(
                    _group_key(chat_id),
                    str(_stable_user_id(sender_id)),
                    str(message.get("sender_name") or message.get("first_name") or sender_id),
                    text,
                )
                if game_reply:
                    await self.send_message(chat_id, game_reply, message_id)
                    return
            if not settings.get("speaker_enabled", 1):
                return
            # Proactive AI: all ordinary member messages reach FOXY after installation.
            if not await self.guard_forcejoin_access(chat_id, sender_id, message_id, group_mode=True):
                return
            if await self._natural_admin_intent(chat_id, sender_id, message, text):
                return
            await self._run_ai(chat_id, sender_id, message_id, text, group_mode=True)
            return

        if command == "/verify":
            await self.verify_required_membership(
                chat_id, sender_id, message_id, group_mode=is_group
            )
            return

        if is_private and command == "/forcejoin":
            await self.manage_forcejoin(chat_id, sender_id, message_id, args)
            return
        if is_private and command == "/myid":
            await self._private_command(command, chat_id, sender_id, message_id, args)
            return
        if is_private and not await self.guard_forcejoin_access(chat_id, sender_id, message_id):
            return

        if is_private and not edited and text in {"راهنما", "وضعیت", "پرسش از فاکسی", "جست‌وجو"}:
            button_actions = {
                "راهنما": "/help",
                "وضعیت": "/status",
                "پرسش از فاکسی": "/ask",
                "جست‌وجو": "/search",
            }
            selected = button_actions[text]
            if selected == "/ask":
                await self.send_message(chat_id, "سؤالت رو مستقیم بنویس یا از دستور /ask متن سؤال استفاده کن.", message_id)
            elif selected == "/search":
                await self.send_message(chat_id, "برای جست‌وجو از این دستور استفاده کن: /search موضوع موردنظر", message_id)
            else:
                await self._private_command(selected, chat_id, sender_id, message_id, "")
            return

        if not edited and not command and text and has_pending_challenge(_group_key(chat_id)):
            reply = handle_challenge_answer(_group_key(chat_id), str(_stable_user_id(sender_id)), sender_id, text)
            await self.send_message(chat_id, reply, message_id)
            return

        if command:
            handled = await self._handle_private_command(command, chat_id, sender_id, message_id, args)
            if handled:
                return
            if command not in {"/ask", "/ai"}:
                await self.send_message(chat_id, "این دستور شناخته‌شده نیست. برای راهنما /help را بفرست.", message_id)
                return
            await self._run_ai(chat_id, sender_id, message_id, args, group_mode=False)
            return
        if not edited and text:
            await self._run_ai(chat_id, sender_id, message_id, text, group_mode=False)

    async def _handle_private_command(
        self,
        command: str,
        chat_id: str,
        sender_id: str,
        message_id: str,
        args: str,
    ) -> bool:
        command = command.lower()
        if command in {"/start", "/help", "/commands", "/about", "/myid", "/status", "/joke"}:
            return await self._private_command(command, chat_id, sender_id, message_id, args)
        if command == "/forcejoin":
            await self.manage_forcejoin(chat_id, sender_id, message_id, args)
            return True
        if command in {"/ask", "/ai", "/search", "/research", "/remember", "/memory", "/forget", "/clearhistory", "/challenge", "/suggest", "/idea", "/ideas", "/ideadone"}:
            if command == "/ai":
                command = "/ask"
            return await self._private_command(command, chat_id, sender_id, message_id, args)
        if await self._owner_command(command, chat_id, sender_id, message_id, args):
            return True
        if command in {"/install", "/installgroup"}:
            info = f"ربات را در جست‌وجوی روبیکا با نام @{self._bot_username} پیدا کن، به گروه اضافه کن و از مدیر گروه بخواه آن را مدیر کند."
            if self._share_url:
                info += "\nلینک ربات: " + self._share_url
            await self.send_message(chat_id, info, message_id)
            return True
        if command == "/download":
            await self.send_message(chat_id, "دستور دانلود فقط داخل گروه و با ریپلای به پیام فایل‌دار قابل استفاده است.", message_id)
            return True
        return False

    async def _handle_group_command(
        self,
        command: str,
        chat_id: str,
        sender_id: str,
        message: dict[str, Any],
        args: str,
    ) -> None:
        if command == "/challenge":
            sender_name = str(message.get("sender_name") or message.get("first_name") or sender_id)
            reply = handle_challenge(_group_key(chat_id), str(_stable_user_id(sender_id)), sender_name, args)
            await self.send_message(chat_id, reply, str(message.get("message_id") or ""))
            return
        if command == "/numbergame":
            await self.send_message(
                chat_id, start_group_number_game(_group_key(chat_id)),
                str(message.get("message_id") or ""),
            )
            return
        if command == "/wordgame":
            await self.send_message(
                chat_id, start_group_word_game(_group_key(chat_id)),
                str(message.get("message_id") or ""),
            )
            return
        if command == "/speaker":
            if await self._require_group_admin(chat_id, sender_id, str(message.get("message_id") or "")):
                value = args.strip().lower()
                if value not in {"on", "off", "روشن", "خاموش"}:
                    await self.send_message(chat_id, "بنویس «هوش مصنوعی روشن» یا «هوش مصنوعی خاموش».", str(message.get("message_id") or ""))
                else:
                    enabled = value in {"on", "روشن"}
                    set_group_setting(_group_key(chat_id), "speaker_enabled", 1 if enabled else 0)
                    await self.send_message(
                        chat_id,
                        "🤖 پاسخ‌گویی هوشمند گروه روشن شد." if enabled else "🔕 پاسخ‌گویی هوشمند گروه خاموش شد.",
                        str(message.get("message_id") or ""),
                    )
            return
        if command == "/welcome":
            if await self._require_group_admin(chat_id, sender_id, str(message.get("message_id") or "")):
                value = args.strip().lower()
                if value not in {"on", "off", "روشن", "خاموش"}:
                    await self.send_message(chat_id, "بنویس «خوشامدگویی روشن» یا «خوشامدگویی خاموش».", str(message.get("message_id") or ""))
                else:
                    enabled = value in {"on", "روشن"}
                    set_group_setting(_group_key(chat_id), "welcome_enabled", 1 if enabled else 0)
                    await self.send_message(
                        chat_id,
                        "✅ خوشامدگویی روشن شد." if enabled else "خوشامدگویی خاموش شد.",
                        str(message.get("message_id") or ""),
                    )
            return
        if command == "/groupadmin":
            settings = get_group_settings(_group_key(chat_id))
            if str(settings.get("group_owner_id") or "") != str(sender_id):
                await self.send_message(chat_id, "فقط مالک اصلی گروه می‌تواند مدیرهای FOXY را تعیین کند.", str(message.get("message_id") or ""))
                return
            target_id = _target_user_id(chat_id, message)
            if not target_id:
                await self.send_message(chat_id, "برای تغییر مدیر، روی پیام عضو موردنظر ریپلای کن.", str(message.get("message_id") or ""))
                return
            enabled = args.strip().lower().startswith("add")
            ok, reason = set_group_admin(_group_key(chat_id), sender_id, target_id, enabled)
            if ok:
                await self.send_message(
                    chat_id,
                    f"✅ دسترسی مدیر FOXY برای {target_id} " + ("فعال شد." if enabled else "برداشته شد."),
                    str(message.get("message_id") or ""),
                )
            elif reason == "unchanged":
                await self.send_message(chat_id, "وضعیت این عضو از قبل همین‌طور است.", str(message.get("message_id") or ""))
            else:
                await self.send_message(chat_id, "تغییر نقش انجام نشد.", str(message.get("message_id") or ""))
            return
        if command in {"/start", "/install", "/installgroup"}:
            if command in {"/install", "/installgroup"}:
                await self._activate_group(chat_id, sender_id, str(message.get("message_id") or ""))
            return
        if command in {"/help", "/commands", "/about"}:
            await self.send_message(
                chat_id,
                "🦊 FOXY AI در روبیکا\n"
                "فرمان‌های روزمره را هم می‌توانی بدون اسلش و با عبارت فارسی بفرستی؛ مثل «راهنما»، «جستجو فناوری» و «چالش راهنما».\n"
                "گفتگو: فاکسی متن یا /ask متن\n"
                "چالش روز: /challenge، پاسخ: /challenge جواب پاسخ، جدول: /challenge رتبه\n"
                "دستورات: /help ، /status ، /ask ، /search ، /research ، /download\n"
                "مدیریت: /admin یا /grouphelp\n"
                "حافظه شخصی: /remember، /memory، /forget، /clearhistory\n"
                "دستورات مالک: /ownerpanel، /teachprompt، /teach، /knowledge، /unlearn، /forcejoin",
                str(message.get("message_id") or ""),
            )
            return
        if command == "/status":
            await self.send_message(chat_id, await self._status_text(chat_id, True), str(message.get("message_id") or ""))
            return
        if command in {"/ask", "/ai"}:
            await self._run_ai(chat_id, sender_id, str(message.get("message_id") or ""), args, group_mode=True)
            return
        if command == "/search":
            await self._search(chat_id, str(message.get("message_id") or ""), args, sender_id=sender_id, group_mode=True)
            return
        if command == "/research":
            await self._search(chat_id, str(message.get("message_id") or ""), args, research=True, sender_id=sender_id, group_mode=True)
            return
        if command == "/joke":
            await self.send_message(chat_id, get_joke(), str(message.get("message_id") or ""))
            return
        if command == "/download":
            await self._download_replied_file(chat_id, message, sender_id)
            return
        if command in {
            "/admin", "/grouphelp", "/warn", "/warnings", "/clearwarns",
            "/ban", "/kick", "/unban", "/mute", "/unmute", "/del",
            "/pin", "/unpin", "/lock", "/unlock", "/antilink",
            "/antispam", "/antirepeat", "/badwords", "/setrules",
            "/rules", "/welcome", "/setwelcome", "/report", "/announce",
            "/modlog", "/groupstats", "/groupinfo", "/invite",
            "/poll", "/vote", "/pollresults", "/pollclose", "/profile",
            "/suggest", "/suggestions", "/approve", "/reject", "/showprompt",
            "/idea", "/ideas", "/ideadone",
        }:
            await self._group_command(command, chat_id, sender_id, message, args)
            return
        if command in {"/remember", "/memory", "/forget", "/clearhistory"}:
            await self._private_command(command, chat_id, sender_id, str(message.get("message_id") or ""), args)
            return
        if command in {"/ownerpanel", "/teachprompt", "/showprompt", "/teach", "/knowledge", "/unlearn", "/dbstatus", "/suggestions", "/approve", "/reject"}:
            await self._owner_command(command, chat_id, sender_id, str(message.get("message_id") or ""), args)
            return
        if command == "/myid":
            state = "دسترسی مالک روبیکا فعال است." if _is_owner(sender_id) else (
                "برای مالک‌کردن این حساب، شناسه را در RUBIKA_OWNER_IDS در Render قرار بده."
            )
            await self.send_message(chat_id, f"شناسه روبیکا شما:\n{sender_id}\n{state}", str(message.get("message_id") or ""))
            return

    async def process_update(self, payload: dict[str, Any]) -> None:
        update = payload.get("update", payload)
        if not isinstance(update, dict):
            return
        update_type = str(update.get("type") or "")
        if update_type == "StartedBot":
            chat_id = str(update.get("chat_id") or "")
            if chat_id:
                if await self.guard_forcejoin_access(chat_id, chat_id, None):
                    await self._private_command("/start", chat_id, chat_id, "", "")
            return
        if update_type == "EventData":
            chat_id = str(update.get("chat_id") or "")
            event = update.get("event_data") or {}
            event_type = str(event.get("type") or "") if isinstance(event, dict) else ""
            if chat_id and event_type == "BotJoined":
                await self._group_setup(chat_id)
            elif chat_id and event_type == "BotRemoved":
                logger.info("Rubika bot removed from chat %s", chat_id)
            elif chat_id and event_type == "BotPermissionsChanged":
                logger.info("Rubika bot permissions changed in chat %s", chat_id)
            return
        if update_type == "NewMessage":
            message = update.get("new_message") or {}
            if isinstance(message, dict):
                await self._process_message(update, message, edited=False)
            return
        if update_type == "UpdatedMessage":
            message = update.get("updated_message") or {}
            if isinstance(message, dict):
                await self._process_message(update, message, edited=True)
            return
        # RemovedMessage and other service events are not new user prompts.
        return
