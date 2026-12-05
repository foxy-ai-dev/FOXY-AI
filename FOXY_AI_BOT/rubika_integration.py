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
from response_router import route_message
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
            "🎮 بازی‌های گروهی: «بازی حدس عدد» و «بازی کلمات».\n"
            "برای راهنما بنویس «راهنما»."
            " برای دریافت پیام‌های همه اعضا، گزینه دریافت همه پیام‌های گروه را در تنظیمات BotFather روبیکا فعال کن.",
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
            lines.append(
                "مدیریت گروه: شناسه‌های مجاز از RUBIKA_OWNER_IDS و RUBIKA_MODERATOR_IDS خوانده می‌شوند."
            )
        return "\n".join(lines)

    async def _download_replied_file(
        self,
        chat_id: str,
        message: dict[str, Any],
        sender_id: str,
    ) -> None:
        reply_id = _reply_target_id(message)
        if not reply_id:
            await self.send_message(
                chat_id,
                "برای دانلود، روی پیام دارای فایل، عکس، ویدئو یا صدا ریپلای کن و /download بفرست.",
                str(message.get("message_id") or ""),
            )
            return
        source = _RECENT_MESSAGES.get((chat_id, reply_id))
        file_info = source.get("file") if isinstance(source, dict) else None
        if not isinstance(file_info, dict) or not file_info.get("file_id"):
            await self.send_message(
                chat_id,
                "فایل پیام انتخاب‌شده در حافظه موقت ربات پیدا نشد. برای ذخیره پیام‌ها، قابلیت دریافت همه پیام‌های گروه را در BotFather روشن کن.",
                str(message.get("message_id") or ""),
            )
            return
        status_id = await self.send_message(chat_id, "⬇️ فایل در حال دریافت است...", str(message.get("message_id") or ""))
        try:
            file_bytes, _ = await self.download_file(str(file_info["file_id"]))
            filename = str(file_info.get("file_name") or f"foxy_file_{reply_id}.bin")
            filename = Path(filename.replace("\\", "/")).name
            filename = re.sub(r"[\x00-\x1f]", "_", filename).strip(". ")[:120] or "foxy_file.bin"
            if status_id:
                try:
                    await self.edit_message(chat_id, status_id, "⬆️ فایل دریافت شد؛ در حال ارسال...")
                except Exception:
                    pass
            await self.upload_file(
                chat_id,
                filename,
                file_bytes,
                caption="📥 نسخهٔ دریافت‌شده از پیام گروه",
                reply_to_message_id=str(message.get("message_id") or "") or None,
            )
            if status_id:
                try:
                    await self.delete_message(chat_id, status_id)
                except Exception:
                    pass
        except Exception as exc:
            logger.warning("Rubika download/repost failed (%s)", type(exc).__name__)
            notice = "دانلود یا ارسال فایل ناموفق بود. ممکن است فایل در دسترس نباشد یا از سقف ۵۰ مگابایت بیشتر باشد."
            if status_id:
                try:
                    await self.edit_message(chat_id, status_id, notice)
                    return
                except Exception:
                    pass
            await self.send_message(chat_id, notice, str(message.get("message_id") or ""))

    async def _owner_command(self, command: str, chat_id: str, sender_id: str, message_id: str, args: str) -> bool:
        user_key = _stable_user_id(sender_id)
        if command in {"/ownerpanel", "/teachprompt", "/showprompt", "/teach", "/knowledge", "/unlearn", "/dbstatus", "/suggestions", "/approve", "/reject"}:
            if not _is_owner(sender_id):
                await self.send_message(chat_id, "این دستور فقط برای مالک روبیکا FOXY AI فعال است.", message_id)
                return True
        if command == "/ownerpanel":
            await self.send_message(
                chat_id,
                "👑 پنل مالک FOXY AI (روبیکا)\n\n"
                "/teachprompt متن — تنظیم دستورالعمل مشترک\n"
                "/teach متن — افزودن دانش مشترک\n"
                "/knowledge — نمایش دانش مشترک\n"
                "/unlearn شناسه — حذف دانش\n"
                "/dbstatus — بررسی دیتابیس",
                message_id,
            )
            return True
        if command == "/showprompt":
            prompt = get_training_prompt()
            reply = prompt or "هنوز دستورالعمل اختصاصی مالک ثبت نشده است."
            await self._reply_long(chat_id, reply, message_id)
            return True
        if command == "/suggestions":
            items = get_knowledge_suggestions(30)
            if not items:
                reply = "پیشنهاد دانشی در انتظار بررسی وجود ندارد."
            else:
                lines = ["📥 پیشنهادهای دانشی کاربران:"]
                for item in items:
                    lines.append(
                        f"\n#{item['id']} | فرستنده: {item['suggested_by']}\n{item['content']}\n"
                        f"تأیید پیشنهاد {item['id']} | رد پیشنهاد {item['id']}"
                    )
                reply = "\n".join(lines)
            await self._reply_long(chat_id, reply, message_id)
            return True
        if command == "/approve":
            if not args.isdigit():
                reply = "شناسه پیشنهاد را بنویس؛ مثال: تأیید پیشنهاد ۱۲"
            else:
                ok = approve_knowledge_suggestion(int(args), _stable_user_id(sender_id))
                reply = "✅ پیشنهاد تأیید شد و به دانش مشترک اضافه شد." if ok else "پیشنهاد پیدا نشد یا قبلاً بررسی شده است."
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/reject":
            if not args.isdigit():
                reply = "شناسه پیشنهاد را بنویس؛ مثال: رد پیشنهاد ۱۲"
            else:
                ok = reject_knowledge_suggestion(int(args))
                reply = "پیشنهاد رد شد." if ok else "پیشنهاد پیدا نشد یا قبلاً بررسی شده است."
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/teachprompt":
            if not args:
                reply = "مثال: /teachprompt همیشه فارسی روان و کوتاه جواب بده."
            elif len(args) > 2500:
                reply = "متن آموزشی خیلی طولانی است؛ حداکثر ۲۵۰۰ نویسه."
            else:
                set_training_prompt(args)
                reply = "✅ دستورالعمل مشترک ذخیره شد و از گفتگوی بعدی در هر سه پیام‌رسان اعمال می‌شود."
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/teach":
            if not args:
                reply = "مثال: /teach نام رسمی سازنده ربات FOXY AI است."
            elif len(args) > 1200:
                reply = "هر مورد دانش حداکثر ۱۲۰۰ نویسه باشد."
            else:
                item_id = add_shared_knowledge(args, user_key)
                reply = f"✅ این مورد به دانش مشترک FOXY AI اضافه شد. شناسه: {item_id}"
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/knowledge":
            items = get_shared_knowledge(30)
            if not items:
                reply = "هنوز دانش مشترکی ثبت نشده است."
            else:
                reply = "📚 دانش مشترک FOXY AI:\n\n" + "\n\n".join(
                    f"#{item['id']} — {item['content']}" for item in items
                )
            await self._reply_long(chat_id, reply, message_id)
            return True
        if command == "/unlearn":
            if not args.isdigit():
                reply = "استفاده: /unlearn شناسه"
            else:
                ok = delete_shared_knowledge(int(args))
                reply = "مورد دانش حذف شد. ✅" if ok else "چنین شناسه‌ای پیدا نشد."
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/dbstatus":
            try:
                await asyncio.to_thread(check_storage_connection)
                reply = f"✅ پایگاه داده متصل است. نوع ذخیره‌سازی: {get_storage_backend()}."
            except Exception as exc:
                logger.warning("Rubika database check failed (%s)", type(exc).__name__)
                reply = "❌ اتصال پایگاه داده برقرار نشد. تنظیم DATABASE_URL را بررسی کن."
            await self.send_message(chat_id, reply, message_id)
            return True
        return False

    async def _private_command(
        self,
        command: str,
        chat_id: str,
        sender_id: str,
        message_id: str,
        args: str,
    ) -> bool:
        user_key = _stable_user_id(sender_id)
        if command == "/challenge":
            reply = handle_challenge(_group_key(chat_id), str(_stable_user_id(sender_id)), sender_id, args)
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/suggest":
            if not args:
                reply = "مثال: پیشنهاد دانش اطلاعات مفید برای FOXY"
            elif len(args) > 1200:
                reply = "پیشنهاد حداکثر ۱۲۰۰ نویسه باشد."
            else:
                item_id = suggest_knowledge(args, user_key)
                reply = f"✅ پیشنهادت برای بررسی مالک ثبت شد. شناسه: {item_id}"
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/idea":
            reply = submit_group_idea(_group_key(chat_id), str(user_key), sender_id, args)
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/ideas":
            if not _is_owner(sender_id):
                await self.send_message(chat_id, "این بخش فقط برای مالک اصلی FOXY فعال است.", message_id)
            else:
                await self._reply_long(chat_id, owner_ideas_text(), message_id)
            return True
        if command == "/ideadone":
            if not _is_owner(sender_id):
                await self.send_message(chat_id, "این بخش فقط برای مالک اصلی FOXY فعال است.", message_id)
            else:
                await self.send_message(chat_id, mark_idea_done(args), message_id)
            return True
        if command in {"/start", "/help", "/commands", "/about", "/myid", "/status", "/joke"}:
            if command == "/start":
                owner_text = "\n\n👑 دسترسی مالک روبیکا برای این حساب فعال است." if _is_owner(sender_id) else ""
                keypad = {
                    "rows": [
                        {"buttons": [{"id": "fx_help", "type": "Simple", "button_text": "راهنما"}, {"id": "fx_status", "type": "Simple", "button_text": "وضعیت"}]},
                        {"buttons": [{"id": "fx_ask", "type": "Simple", "button_text": "پرسش از فاکسی"}, {"id": "fx_search", "type": "Simple", "button_text": "جست‌وجو"}]},
                    ],
                    "resize_keyboard": True,
                    "one_time_keyboard": False,
                }
                await self.send_message(
                    chat_id,
                    "سلام! من 🦊 FOXY AI هستم.\n\n"
                    "می‌توانی همین‌جا با من گفتگو کنی، سؤال بپرسی، جست‌وجو کنی و یادداشت ذخیره کنی.\n"
                    "موتور هوش مصنوعی و دانش تأییدشده با نسخه‌های سروش و تلگرام مشترک است؛ تاریخچه هر پیام‌رسان جداست.\n\n"
                    "برای راهنما /help را بفرست."
                    + owner_text,
                    message_id,
                    chat_keypad=keypad,
                )
            elif command in {"/help", "/commands"}:
                await self.send_message(
                    chat_id,
                    "🦊 راهنمای FOXY AI در روبیکا\n\n"
                    "بیشتر فرمان‌ها را می‌توانی فقط با عبارت فارسی و بدون اسلش بفرستی؛ مثل «راهنما»، «جستجو فناوری»، «چالش راهنما» و «ضدلینک روشن».\n"
                    "فرمان‌های مدیریتی و مالک همچنان مجوزهای قبلی را بررسی می‌کنند.\n\n"
                    "/status — وضعیت ربات، هوش مصنوعی و پایگاه داده\n"
                    "/ask سؤال — گفتگو با هوش مصنوعی\n"
                "/challenge — چالش روز؛ /challenge جواب پاسخ؛ /challenge رتبه\n"
                    "در چت خصوصی، ارسال متن عادی هم به فاکسی می‌رسد.\n"
                    "/search موضوع — جست‌وجوی وب\n"
                    "/research موضوع — جست‌وجو و خلاصه‌سازی\n"
                    "/joke — یک شوخی\n"
                    "/remember متن — ذخیره یادداشت شخصی\n"
                    "/memory — نمایش یادداشت‌ها\n"
                    "/forget — پاک‌کردن یادداشت‌ها\n"
                    "/clearhistory — پاک‌کردن تاریخچه گفتگو\n"
                    "/myid — نمایش شناسه روبیکا\n"
                    "/about — درباره ربات\n"
                    "/install — راهنمای افزودن به گروه\n\n"
                    "دستورات مالک: /teachprompt، /teach، /knowledge، /unlearn، /ownerpanel، /forcejoin",
                    message_id,
                )
            elif command == "/about":
                await self.send_message(
                    chat_id,
                    "🦊 FOXY AI | دستیار هوشمند\n"
                    "گفتگو، جست‌وجوی وب، آموزش، کمک برنامه‌نویسی، شوخی و حافظه شخصی اختیاری.\n\n"
                    "موتور هوش مصنوعی و دانش مشترک میان روبیکا، تلگرام و سروش مشترک است.",
                    message_id,
                )
            elif command == "/myid":
                state = "دسترسی مالک روبیکا فعال است." if _is_owner(sender_id) else (
                    "برای فعال‌کردن دسترسی مالک، این شناسه را در RUBIKA_OWNER_IDS در Environment رندر قرار بده."
                )
                await self.send_message(chat_id, f"شناسه روبیکا شما:\n{sender_id}\n\n{state}", message_id)
            elif command == "/status":
                await self.send_message(chat_id, await self._status_text(chat_id, False), message_id)
            elif command == "/joke":
                await self.send_message(chat_id, get_joke(), message_id)
            return True

        if command == "/ask":
            await self._run_ai(chat_id, sender_id, message_id, args, group_mode=False)
            return True
        if command == "/search":
            await self._search(chat_id, message_id, args, sender_id=sender_id)
            return True
        if command == "/research":
            await self._search(chat_id, message_id, args, research=True, sender_id=sender_id)
            return True
        if command == "/remember":
            if not args:
                reply = "مثال: /remember من به بازی‌سازی علاقه دارم"
            elif len(args) > 500:
                reply = "یادداشت خیلی طولانی است؛ حداکثر ۵۰۰ نویسه."
            else:
                add_memory(user_key, args)
                reply = "یادداشت فقط برای همین حساب روبیکا ذخیره شد. برای دیدنش /memory و برای پاک‌کردنش /forget را بزن."
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/memory":
            items = get_memories(user_key)
            reply = "هنوز یادداشتی ذخیره نکرده‌ای." if not items else (
                "🧠 یادداشت‌های ذخیره‌شده:\n" + "\n".join(f"{i}. {item}" for i, item in enumerate(items, 1))
            )
            await self._reply_long(chat_id, reply, message_id)
            return True
        if command == "/forget":
            clear_memories(user_key)
            await self.send_message(chat_id, "یادداشت‌های حساب روبیکا پاک شدند. ✅", message_id)
            return True
        if command == "/clearhistory":
            clear_history(_group_key(chat_id), user_key)
            await self.send_message(chat_id, "تاریخچه گفتگوی روبیکا پاک شد. ✅", message_id)
            return True
        if await self._owner_command(command, chat_id, sender_id, message_id, args):
            return True
        return False

    async def _require_group_admin(self, chat_id: str, sender_id: str, message_id: str) -> bool:
        # Internal FOXY group managers are allowed to use the bot's guarded
        # moderation commands; the Rubika Bot API still enforces the bot's own
        # platform permissions for each native operation.
        if _is_admin(sender_id) or is_group_manager(_group_key(chat_id), sender_id):
            return True
        await self.send_message(
            chat_id,
            "این دستور فقط برای مدیرهای ثبت‌شدهٔ FOXY یا مدیران سراسری ربات فعال است.",
            message_id,
        )
        return False

    async def _get_target_for_action(
        self,
        chat_id: str,
        message: dict[str, Any],
        args: str,
        *,
        allow_explicit_id: bool = False,
    ) -> str | None:
        target_id = _target_user_id(chat_id, message)
        if target_id:
            return target_id
        if allow_explicit_id and args.strip():
            candidate = args.strip().split()[0]
            if re.fullmatch(r"[A-Za-z0-9_\-:.]{4,128}", candidate):
                return candidate
        return None

    async def _set_group_toggle(
        self,
        chat_id: str,
        actor_id: str,
        message_id: str,
        key: str,
        label: str,
        value: str,
    ) -> None:
        if value not in {"on", "off", "روشن", "خاموش"}:
            await self.send_message(chat_id, f"استفاده: /{key} on یا /{key} off", message_id)
            return
        enabled = value in {"on", "روشن"}
        set_group_setting(_group_key(chat_id), key, 1 if enabled else 0)
        log_action(_group_key(chat_id), _stable_user_id(actor_id), None, key, value)
        await self.send_message(chat_id, f"{label} " + ("روشن شد ✅" if enabled else "خاموش شد."), message_id)

    async def _group_command(
        self,
        command: str,
        chat_id: str,
        sender_id: str,
        message: dict[str, Any],
        args: str,
    ) -> bool:
        message_id = str(message.get("message_id") or "")
        chat_key = _group_key(chat_id)
        display_name = str(message.get("sender_name") or message.get("first_name") or sender_id)
        stable_user_id = str(_stable_user_id(sender_id))

        if command == "/poll":
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return True
            await self.send_message(chat_id, create_group_poll(chat_key, stable_user_id, display_name, args), message_id)
            return True
        if command == "/vote":
            await self.send_message(chat_id, vote_group_poll(chat_key, stable_user_id, args), message_id)
            return True
        if command == "/pollresults":
            await self.send_message(chat_id, show_group_poll(chat_key), message_id)
            return True
        if command == "/pollclose":
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return True
            await self.send_message(chat_id, close_group_poll(chat_key), message_id)
            return True
        if command == "/profile":
            target_id = _target_user_id(chat_id, message) or sender_id
            target_name = display_name
            if target_id != sender_id:
                target_message = _target_message(chat_id, message) or {}
                target_name = str(target_message.get("sender_name") or target_message.get("first_name") or target_id)
            target_key = _stable_user_id(target_id)
            await self.send_message(
                chat_id,
                member_profile(chat_key, target_key, target_name, platform_user_id=target_key),
                message_id,
            )
            return True
        if command == "/suggest":
            if not args:
                reply = "مثال: پیشنهاد دانش اطلاعات مفید برای FOXY"
            elif len(args) > 1200:
                reply = "پیشنهاد حداکثر ۱۲۰۰ نویسه باشد."
            else:
                item_id = suggest_knowledge(args, _stable_user_id(sender_id))
                reply = f"✅ پیشنهادت برای بررسی مالک ثبت شد. شناسه: {item_id}"
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/idea":
            await self.send_message(
                chat_id, submit_group_idea(chat_key, stable_user_id, display_name, args), message_id
            )
            return True
        if command == "/ideas":
            if not _is_owner(sender_id):
                await self.send_message(chat_id, "این بخش فقط برای مالک اصلی FOXY فعال است.", message_id)
                return True
            await self._reply_long(chat_id, owner_ideas_text(), message_id)
            return True
        if command == "/ideadone":
            if not _is_owner(sender_id):
                await self.send_message(chat_id, "این بخش فقط برای مالک اصلی FOXY فعال است.", message_id)
                return True
            await self.send_message(chat_id, mark_idea_done(args), message_id)
            return True

        if command in {"/help", "/commands", "/admin", "/grouphelp"}:
            if command in {"/admin", "/grouphelp"} and not await self._require_group_admin(chat_id, sender_id, message_id):
                return True
            await self.send_message(
                chat_id,
                "🛡 راهنمای مدیریت FOXY AI در روبیکا\n\n"
                "/warn دلیل — اخطار با ریپلای\n"
                "/warnings — تعداد اخطار کاربرِ ریپلای‌شده\n"
                "/clearwarns — پاک‌کردن اخطار با ریپلای\n"
                "/ban — مسدودکردن کاربر با ریپلای\n"
                "/kick — حذف کاربر با ریپلای (مسدودسازی و رفع فوری)\n"
                "/unban شناسه — رفع مسدودی\n"
                "/mute دقیقه — سکوت نرم با ریپلای؛ پیام‌های بعدی حذف می‌شوند\n"
                "/unmute — رفع سکوت با ریپلای\n"
                "/del — حذف پیام ریپلای‌شده\n"
                "/lock و /unlock — قفل نرم گروه با حذف پیام اعضا\n"
                "/antilink on|off — ضدلینک\n"
                "/antispam on|off — ضداسپم\n"
                "/antirepeat on|off — ضدتکرار\n"
                "/badwords add|remove|list|clear — فیلتر واژه‌ها\n"
                "/setrules متن و /rules — قوانین\n"
                "/welcome on|off و /setwelcome متن — ذخیره تنظیم خوشامدگویی\n"
                "/report دلیل — گزارش پیام ریپلای‌شده\n"
                "/announce متن — اطلاعیه\n"
                "/modlog — گزارش اقدامات\n"
                "/groupstats — آمار پیام‌ها\n"
                "/groupinfo — اطلاعات گروه\n\n"
                "محدودیت‌های Bot API روبیکا: سنجاق/برداشتن سنجاق، لینک دعوت، سکوت واقعی زمان‌دار و تشخیص ادمینِ فرستنده از API عمومی قابل اتکا نیست. "
                "سکوت و قفل گروه در FOXY نرم است و با حذف پیام‌های دریافتی انجام می‌شود.\n"
                "برای دریافت همه پیام‌های گروه، گزینه دریافت همه پیام‌ها را در BotFather فعال کن.",
                message_id,
            )
            return True

        if command == "/rules":
            settings = get_group_settings(chat_key)
            await self.send_message(chat_id, "📜 قوانین گروه:\n" + (settings.get("rules") or "هنوز قانونی ثبت نشده است."), message_id)
            return True

        if command == "/groupinfo":
            try:
                chat = await self.get_chat(chat_id)
                title = chat.get("title") or "بدون نام"
                chat_type = chat.get("chat_type") or "نامشخص"
                username = chat.get("username") or "ثبت نشده"
                text = (
                    f"👥 اطلاعات گروه\nنام: {title}\nشناسه: {chat_id}\n"
                    f"نوع: {chat_type}\nنام کاربری: {username}\n"
                    "تعداد اعضا: در متد رسمی getChat ارائه نشده است."
                )
            except Exception as exc:
                logger.warning("Rubika group info failed (%s)", type(exc).__name__)
                text = "دریافت اطلاعات گروه ناموفق بود."
            await self.send_message(chat_id, text, message_id)
            return True

        if command in {
            "/warn", "/warnings", "/clearwarns", "/ban", "/kick", "/unban",
            "/mute", "/unmute", "/del", "/lock", "/unlock", "/antilink",
            "/antispam", "/antirepeat", "/badwords", "/setrules",
            "/welcome", "/setwelcome", "/announce", "/modlog", "/groupstats",
            "/pin", "/unpin", "/invite", "/admin", "/grouphelp",
            "/poll", "/vote", "/pollresults", "/pollclose", "/profile",
            "/suggest", "/idea",
        }:
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return True

        if command in {"/pin", "/unpin"}:
            await self.send_message(chat_id, "این عملیات در فهرست متدهای رسمی فعلی Bot API روبیکا موجود نیست؛ پیام را می‌توان با قابلیت‌های خود روبیکا سنجاق کرد.", message_id)
            return True

        if command == "/invite":
            await self.send_message(chat_id, "ساخت لینک دعوت گروه از طریق Bot API رسمی در دسترس نیست. لینک را از تنظیمات خود گروه کپی کن.", message_id)
            return True

        if command == "/warn":
            target = await self._get_target_for_action(chat_id, message, args)
            if not target:
                await self.send_message(chat_id, "برای اخطار، روی پیام کاربر ریپلای کن و /warn دلیل را بفرست.", message_id)
                return True
            warning_count = add_warning(chat_key, _stable_user_id(target))
            log_action(chat_key, _stable_user_id(sender_id), _stable_user_id(target), "warn", args[:250])
            await self.send_message(chat_id, f"⚠️ اخطار ثبت شد. تعداد اخطارهای این کاربر: {warning_count}/{WARNING_LIMIT}", message_id)
            return True

        if command in {"/warnings", "/clearwarns"}:
            target = await self._get_target_for_action(chat_id, message, args)
            if not target:
                await self.send_message(chat_id, "برای این دستور، روی پیام کاربر ریپلای کن.", message_id)
                return True
            target_key = _stable_user_id(target)
            if command == "/warnings":
                count = get_warnings(chat_key, target_key)
                await self.send_message(chat_id, f"تعداد اخطارهای کاربر: {count}/{WARNING_LIMIT}", message_id)
            else:
                clear_warnings(chat_key, target_key)
                log_action(chat_key, _stable_user_id(sender_id), target_key, "clearwarns")
                await self.send_message(chat_id, "✅ اخطارهای کاربر پاک شد.", message_id)
            return True

        if command in {"/ban", "/kick"}:
            target = await self._get_target_for_action(chat_id, message, args)
            if not target:
                await self.send_message(chat_id, "برای این دستور، روی پیام کاربر ریپلای کن.", message_id)
                return True
            try:
                await self.ban_user(chat_id, target)
                if command == "/kick":
                    await self.unban_user(chat_id, target)
                    result = "✅ کاربر از گروه خارج شد؛ امکان پیوستن دوباره دارد."
                else:
                    result = "⛔ کاربر از گروه مسدود شد."
                log_action(chat_key, _stable_user_id(sender_id), _stable_user_id(target), command[1:])
            except Exception as exc:
                logger.warning("Rubika %s failed (%s)", command, type(exc).__name__)
                result = "عملیات ناموفق بود؛ مطمئن شو ربات در گروه مدیر است و مجوز مسدودسازی دارد."
            await self.send_message(chat_id, result, message_id)
            return True

        if command == "/unban":
            target = await self._get_target_for_action(chat_id, message, args, allow_explicit_id=True)
            if not target:
                await self.send_message(chat_id, "استفاده: /unban شناسه کاربر", message_id)
                return True
            try:
                await self.unban_user(chat_id, target)
                log_action(chat_key, _stable_user_id(sender_id), _stable_user_id(target), "unban")
                reply = "✅ مسدودیت کاربر برداشته شد."
            except Exception as exc:
                logger.warning("Rubika unban failed (%s)", type(exc).__name__)
                reply = "رفع مسدودی ناموفق بود؛ مجوز مدیریت ربات را بررسی کن."
            await self.send_message(chat_id, reply, message_id)
            return True

        if command in {"/mute", "/unmute"}:
            target = await self._get_target_for_action(chat_id, message, args)
            if not target:
                await self.send_message(chat_id, "برای این دستور، روی پیام کاربر ریپلای کن.", message_id)
                return True
            settings = _safe_json_settings(chat_key)
            mutes = settings.get("soft_mutes", {})
            legacy = {str(item): 0 for item in settings.get("soft_muted_users", [])}
            mutes.update(legacy)
            if command == "/mute":
                parts = args.split()
                minutes = 60
                if parts and parts[0].isdigit():
                    minutes = max(1, min(10080, int(parts[0])))
                mutes[target] = int(time.time()) + minutes * 60
                reply = f"🔇 سکوت نرم برای {minutes} دقیقه فعال شد؛ پیام‌های بعدی این کاربر حذف می‌شوند."
                action = "soft_mute"
            else:
                mutes.pop(target, None)
                legacy.pop(target, None)
                reply = "✅ سکوت نرم کاربر برداشته شد."
                action = "soft_unmute"
            set_group_setting(chat_key, "soft_mutes", json.dumps(mutes, ensure_ascii=False))
            set_group_setting(chat_key, "soft_muted_users", json.dumps(list(legacy), ensure_ascii=False))
            log_action(chat_key, _stable_user_id(sender_id), _stable_user_id(target), action)
            await self.send_message(chat_id, reply, message_id)
            return True

        if command == "/del":
            target_message_id = _reply_target_id(message)
            if not target_message_id and args:
                target_message_id = args.split()[0]
            if not target_message_id:
                await self.send_message(chat_id, "برای حذف پیام، روی پیام موردنظر ریپلای کن و /del بزن.", message_id)
                return True
            try:
                await self.delete_message(chat_id, target_message_id)
                log_action(chat_key, _stable_user_id(sender_id), None, "delete", target_message_id)
                await self.send_message(chat_id, "✅ پیام حذف شد.", message_id)
            except Exception as exc:
                logger.warning("Rubika delete message failed (%s)", type(exc).__name__)
                await self.send_message(chat_id, "حذف نشد؛ ربات باید مدیر گروه و دارای مجوز حذف پیام باشد.", message_id)
            return True

        if command in {"/lock", "/unlock"}:
            settings = _safe_json_settings(chat_key)
            locks = set(str(item) for item in settings.get("locked_types", []))
            if command == "/lock":
                locks.add("all")
                response = "🔒 قفل نرم گروه فعال شد؛ پیام‌های اعضای عادی پس از دریافت حذف می‌شوند."
                action = "soft_lock"
            else:
                locks.discard("all")
                response = "🔓 قفل نرم گروه برداشته شد."
                action = "soft_unlock"
            set_group_setting(chat_key, "locked_types", json.dumps(sorted(locks), ensure_ascii=False))
            log_action(chat_key, _stable_user_id(sender_id), None, action)
            await self.send_message(chat_id, response, message_id)
            return True

        if command in {"/antilink", "/antispam", "/antirepeat"}:
            label = {"/antilink": "ضدلینک", "/antispam": "ضداسپم", "/antirepeat": "ضدتکرار"}[command]
            await self._set_group_toggle(chat_id, sender_id, message_id, command[1:], label, (args.split() or [""])[0].lower())
            return True

        if command == "/badwords":
            parts = args.split()
            action = parts[0].lower() if parts else "list"
            phrase = " ".join(parts[1:]).strip()
            settings = get_group_settings(chat_key)
            words = [item.strip() for item in str(settings.get("bad_words") or "").splitlines() if item.strip()]
            if action == "list":
                reply = "📋 فهرست فیلتر:\n" + ("\n".join(f"• {item}" for item in words) or "خالی است.")
            elif action == "clear":
                words = []
                reply = "✅ فهرست فیلتر پاک شد."
            elif action == "add" and phrase:
                if len(phrase) > 60:
                    reply = "هر عبارت باید حداکثر ۶۰ نویسه باشد."
                else:
                    if phrase.casefold() not in {item.casefold() for item in words}:
                        words.append(phrase)
                    reply = "✅ عبارت به فهرست فیلتر اضافه شد."
            elif action == "remove" and phrase:
                words = [item for item in words if item.casefold() != phrase.casefold()]
                reply = "✅ عبارت از فهرست فیلتر حذف شد."
            else:
                reply = "استفاده: /badwords add عبارت | /badwords remove عبارت | /badwords list | /badwords clear"
                await self.send_message(chat_id, reply, message_id)
                return True
            set_group_setting(chat_key, "bad_words", "\n".join(words[:40]))
            log_action(chat_key, _stable_user_id(sender_id), None, "badwords", action)
            await self._reply_long(chat_id, reply, message_id)
            return True

        if command == "/setrules":
            if not args:
                reply = "استفاده: /setrules متن قوانین"
            else:
                set_group_setting(chat_key, "rules", args[:1500])
                log_action(chat_key, _stable_user_id(sender_id), None, "setrules")
                reply = "✅ قوانین گروه ذخیره شد."
            await self.send_message(chat_id, reply, message_id)
            return True

        if command == "/welcome":
            value = (args.split() or [""])[0].lower()
            if value not in {"on", "off"}:
                reply = "استفاده: /welcome on یا /welcome off"
            else:
                set_group_setting(chat_key, "welcome_enabled", 1 if value == "on" else 0)
                reply = (
                    "✅ تنظیم خوشامدگویی ذخیره شد؛ اما Bot API روبیکا رویداد ورود اعضای عادی را ارسال نمی‌کند، "
                    "پس ارسال خودکار پیام هنگام ورود فعلاً فعال نیست."
                )
            await self.send_message(chat_id, reply, message_id)
            return True

        if command == "/setwelcome":
            if not args:
                reply = "استفاده: /setwelcome متن؛ متغیرهای {name} و {title} ذخیره می‌شوند."
            else:
                set_group_setting(chat_key, "welcome_text", args[:800])
                reply = "✅ متن خوشامدگویی ذخیره شد؛ رویداد ورود اعضای عادی از API روبیکا در دسترس نیست."
            await self.send_message(chat_id, reply, message_id)
            return True

        if command == "/report":
            target = _target_message(chat_id, message)
            if not target:
                await self.send_message(chat_id, "برای گزارش، روی پیام موردنظر ریپلای کن و /report دلیل را بفرست.", message_id)
                return True
            target_user = str(target.get("sender_id") or "")
            reason = args[:250] or "بدون توضیح"
            target_text = str(target.get("text") or "[پیام رسانه‌ای]")[:700]
            log_action(
                chat_key,
                _stable_user_id(sender_id),
                _stable_user_id(target_user) if target_user else None,
                "report",
                reason,
            )
            report_text = (
                "🚨 گزارش گروه FOXY AI\n"
                f"گروه: {chat_id}\n"
                f"گزارش‌دهنده: {sender_id}\n"
                f"کاربر گزارش‌شده: {target_user or 'نامشخص'}\n"
                f"دلیل: {reason}\n"
                f"متن: {target_text}"
            )
            delivered = await self._report_to_owners(report_text)
            reply = "✅ گزارش ثبت شد و برای مالک ارسال شد." if delivered else "✅ گزارش ثبت شد؛ پیام خصوصی به مالک تحویل نشد."
            await self.send_message(chat_id, reply, message_id)
            return True

        if command == "/announce":
            if not args:
                reply = "استفاده: /announce متن اطلاعیه"
            else:
                await self.send_message(chat_id, "📢 اطلاعیه مدیران\n\n" + args[:2500], message_id)
                log_action(chat_key, _stable_user_id(sender_id), None, "announce")
                return True
            await self.send_message(chat_id, reply, message_id)
            return True

        if command == "/modlog":
            entries = get_modlog(chat_key, 15)
            if not entries:
                reply = "هنوز اقدامی ثبت نشده است."
            else:
                lines = ["🧾 آخرین اقدامات مدیریتی:"]
                for item in entries:
                    lines.append(
                        f"• {item['action']} | مدیر: {item['actor_id']} | هدف: {item['target_id']} | {item['created_at']}"
                    )
                reply = "\n".join(lines)
            await self._reply_long(chat_id, reply, message_id)
            return True

        if command == "/groupstats":
            count = get_group_message_count(chat_key)
            settings = get_group_settings(chat_key)
            reply = (
                f"📊 آمار گروه\nپیام‌های ثبت‌شده: {count}\n"
                f"ضدلینک: {'روشن' if settings.get('antilink') else 'خاموش'} | "
                f"ضداسپم: {'روشن' if settings.get('antispam') else 'خاموش'} | "
                f"ضدتکرار: {'روشن' if settings.get('antirepeat') else 'خاموش'}"
            )
            await self.send_message(chat_id, reply, message_id)
            return True

        return False

    async def _moderate_group_message(
        self,
        chat_id: str,
        sender_id: str,
        message: dict[str, Any],
        *,
        record_stats: bool = True,
    ) -> bool:
        if not sender_id:
            return False
        chat_key = _group_key(chat_id)
        if record_stats:
            try:
                increment_group_messages(chat_key)
                record_group_user_message(chat_key, _stable_user_id(sender_id))
            except Exception as exc:
                logger.warning("Rubika group stats update failed (%s)", type(exc).__name__)
        if _is_admin(sender_id):
            return False
        settings = _safe_json_settings(chat_key)
        if sender_id in {str(item) for item in settings.get("exempt_users", [])}:
            return False

        raw_text = str(message.get("text") or message.get("caption") or "").strip()
        file_obj = message.get("file") if isinstance(message.get("file"), dict) else {}
        sticker = message.get("sticker") if isinstance(message.get("sticker"), dict) else {}
        media_type = ""
        if sticker:
            media_type = "sticker"
        elif file_obj:
            file_name = str(file_obj.get("file_name") or "").lower()
            file_type = str(file_obj.get("type") or file_obj.get("file_type") or "").casefold()
            mime_type = str(file_obj.get("mime_type") or "").casefold()
            ext = Path(file_name).suffix
            if file_type in {"photo", "image"} or mime_type.startswith("image/") or ext in {".jpg", ".jpeg", ".png", ".webp"}:
                media_type = "photo"
            elif file_type == "gif" or ext == ".gif":
                media_type = "gif"
            elif file_type == "video" or mime_type.startswith("video/") or ext in {".mp4", ".mov", ".m4v"}:
                media_type = "video"
            elif file_type in {"voice", "audio", "music"} or mime_type.startswith("audio/") or ext in {".mp3", ".wav", ".ogg", ".m4a"}:
                media_type = "voice" if file_type == "voice" else "audio"
            else:
                media_type = "file"

        reason = ""
        soft_mutes = settings.get("soft_mutes", {})
        if not isinstance(soft_mutes, dict):
            soft_mutes = {}
        legacy_muted = {str(item) for item in settings.get("soft_muted_users", [])}
        expires = soft_mutes.get(sender_id)
        if sender_id in legacy_muted:
            reason = "soft_mute"
        elif expires is not None:
            try:
                expiry = float(expires)
            except (TypeError, ValueError):
                expiry = 0
            if expiry > time.time():
                reason = "soft_mute"
            else:
                soft_mutes.pop(sender_id, None)
                set_group_setting(chat_key, "soft_mutes", json.dumps(soft_mutes, ensure_ascii=False))

        locked_types = {str(item) for item in settings.get("locked_types", [])}
        if not reason and locked_types.intersection({"all", "group"}):
            reason = "soft_group_lock"
        if not reason and "text" in locked_types and raw_text:
            reason = "lock_text"
        if not reason and media_type and media_type in locked_types:
            reason = f"lock_{media_type}"
        if not reason and "link" in locked_types and _GROUP_LINK_RE.search(raw_text):
            reason = "lock_link"
        if not reason and "english" in locked_types and _ENGLISH_RE.search(raw_text):
            reason = "lock_english"
        if not reason and "phone" in locked_types and _PHONE_RE.search(raw_text):
            reason = "lock_phone"
        if not reason and "hashtag" in locked_types and "#" in raw_text:
            reason = "lock_hashtag"
        if not reason and "numbers" in locked_types and re.search(r"(?<!\w)\d+(?!\w)", raw_text):
            reason = "lock_numbers"
        if not reason and "forward" in locked_types and message.get("forwarded_from"):
            reason = "lock_forward"
        if not reason and "reply" in locked_types and message.get("reply_to_message_id"):
            reason = "lock_reply"
        if not reason and "poll" in locked_types and message.get("poll"):
            reason = "lock_poll"
        if not reason and "code" in locked_types and ("```" in raw_text or "`" in raw_text):
            reason = "lock_code"
        if not reason and "emoji" in locked_types and re.search(r"[\U0001F300-\U0001FAFF]", raw_text):
            reason = "lock_emoji"
        if not reason and settings.get("antilink") and _GROUP_LINK_RE.search(raw_text):
            reason = "antilink"
        if not reason and settings.get("antispam"):
            key = (chat_id, sender_id)
            now = time.monotonic()
            window = _GROUP_RECENT[key]
            while window and now - window[0][0] > ANTISPAM_WINDOW_SECONDS:
                window.popleft()
            window.append((now, raw_text.casefold()))
            if len(window) > ANTISPAM_MAX_MESSAGES:
                reason = "antispam"
                window.clear()
        if not reason and settings.get("antirepeat"):
            key = (chat_id, sender_id)
            now = time.monotonic()
            window = _GROUP_RECENT[key]
            while window and now - window[0][0] > 45:
                window.popleft()
            normalized = " ".join(raw_text.casefold().split())
            if normalized and any(old == normalized for _, old in list(window)[:-1]):
                reason = "antirepeat"
        if not reason:
            words = [item.casefold() for item in str(settings.get("bad_words") or "").splitlines() if item.strip()]
            lowered = raw_text.casefold()
            if any(word in lowered for word in words):
                reason = "badword"

        if not reason:
            return False
        message_id = str(message.get("message_id") or "")
        try:
            if message_id:
                await self.delete_message(chat_id, message_id)
            log_action(chat_key, None, _stable_user_id(sender_id), f"{reason}-delete")
        except Exception as exc:
            logger.info("Rubika moderation delete failed for %s (%s)", reason, type(exc).__name__)
        return True

    async def _natural_admin_intent(
        self,
        chat_id: str,
        sender_id: str,
        message: dict[str, Any],
        prompt: str,
    ) -> bool:
        normal = _normalise_text(prompt)
        admin_words = (
            "اخطار", "هشدار", "بن", "مسدود", "اخراج", "ساکت", "میوت",
            "حذف پیام", "پاک کن", "قفل گروه", "بازگشایی", "ضدلینک",
            "ضداسپم", "ضدتکرار", "فیلتر", "قوانین گروه", "خوشامد",
            "اطلاعیه", "گزارش مدیریت", "آمار گروه", "اطلاعات گروه",
        )
        if not any(term in normal for term in admin_words):
            return False
        classified = await classify_group_admin_request(prompt)
        if not classified or classified.get("action") in {None, "none"}:
            return False
        if not await self._require_group_admin(chat_id, sender_id, str(message.get("message_id") or "")):
            return True

        action = str(classified.get("action") or "none")
        text = str(classified.get("text") or "").strip()
        enabled = bool(classified.get("enabled", True))
        duration = max(1, min(10080, int(classified.get("duration_minutes", 60) or 60)))
        mapping = {
            "warn": ("/warn", ""),
            "warnings": ("/warnings", ""),
            "clear_warnings": ("/clearwarns", ""),
            "ban": ("/ban", ""),
            "kick": ("/kick", ""),
            "unban": ("/unban", text),
            "mute": ("/mute", str(duration)),
            "unmute": ("/unmute", ""),
            "delete_message": ("/del", ""),
            "pin_message": ("/pin", ""),
            "unpin_message": ("/unpin", ""),
            "lock_group": ("/lock", ""),
            "unlock_group": ("/unlock", ""),
            "toggle_antilink": ("/antilink", "on" if enabled else "off"),
            "toggle_antispam": ("/antispam", "on" if enabled else "off"),
            "toggle_antirepeat": ("/antirepeat", "on" if enabled else "off"),
            "toggle_welcome": ("/welcome", "on" if enabled else "off"),
            "add_badword": ("/badwords", "add " + text),
            "remove_badword": ("/badwords", "remove " + text),
            "list_badwords": ("/badwords", "list"),
            "clear_badwords": ("/badwords", "clear"),
            "set_rules": ("/setrules", text),
            "show_rules": ("/rules", ""),
            "set_welcome_text": ("/setwelcome", text),
            "report_message": ("/report", text),
            "announce": ("/announce", text),
            "modlog": ("/modlog", ""),
            "group_stats": ("/groupstats", ""),
            "group_info": ("/groupinfo", ""),
            "invite_link": ("/invite", ""),
            "admin_panel": ("/admin", ""),
        }
        selected = mapping.get(action)
        if not selected:
            return False
        await self._group_command(selected[0], chat_id, sender_id, message, selected[1])
        return True

    async def _process_message(
        self,
        update: dict[str, Any],
        message: dict[str, Any],
        *,
        edited: bool = False,
    ) -> None:
        chat_id = str(update.get("chat_id") or "")
        sender_id = str(message.get("sender_id") or "")
        message_id = str(message.get("message_id") or "")
        if not chat_id or not sender_id:
            return
        if str(message.get("sender_type") or "").casefold() == "bot" or sender_id == self._bot_id:
            return
        _remember_message(chat_id, message)
        chat_type = await self.chat_type(chat_id, sender_id)
        if chat_type.casefold() == "channel" or chat_type.casefold() == "bot":
            return
        is_private = await self._is_private(chat_id, sender_id, chat_type)
        is_group = not is_private

        text = str(message.get("text") or message.get("caption") or "").strip()
        command, args = _parse_command(text)
        if not command:
            resolved = resolve_persian_command(text)
            if resolved:
                command, args = resolved

        if is_group:
            group_settings = get_group_settings(_group_key(chat_id))
            # The bot remains completely silent in this group until someone
            # explicitly types «نصب»; joining alone never activates it.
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
            if edited:
                return
            foxy_addressed = bool(re.match(
                r"^\s*فاکسی(?:\s+جان)?(?=$|[\s،,:؛.!؟-])",
                _normalise_text(text),
            )) or bool(self._bot_username and "@" + self._bot_username in text)
            reply_to_id = _reply_target_id(message)
            if reply_to_id and reply_to_id in _BOT_MESSAGE_IDS.get(chat_id, set()):
                foxy_addressed = True
            if text and not foxy_addressed and has_pending_challenge(_group_key(chat_id)):
                sender_name = str(message.get("sender_name") or message.get("first_name") or sender_id)
                reply = handle_challenge_answer(_group_key(chat_id), str(_stable_user_id(sender_id)), sender_name, text)
                await self.send_message(chat_id, reply, message_id)
                return
            settings = _safe_json_settings(_group_key(chat_id))
            new_members = (
                message.get("new_chat_members")
                or message.get("new_members")
                or message.get("members_joined")
                or []
            )
            if new_members and settings.get("welcome_enabled", 0):
                group_settings = get_group_settings(_group_key(chat_id))
                template = str(
                    group_settings.get("welcome_text")
                    or "سلام {name}، به گروه {title} خوش آمدی! 🦊"
                )
                try:
                    group_title = str((await self.get_chat(chat_id)).get("title") or "گروه")
                except Exception:
                    group_title = "گروه"
                for member in list(new_members)[:10]:
                    if not isinstance(member, dict):
                        continue
                    if str(member.get("type") or "").casefold() == "bot" or member.get("is_bot"):
                        continue
                    member_name = str(
                        member.get("first_name")
                        or member.get("name")
                        or member.get("username")
                        or member.get("user_id")
                        or "دوست جدید"
                    )
                    greeting = template.replace("{name}", member_name).replace("{title}", group_title)
                    await self.send_message(chat_id, greeting[:1000], message_id)
            if not text:
                return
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
            prompt = text
            normal = _normalise_text(text)
            foxy_prefix = re.match(r"^\s*فاکسی(?:\s+جان)?(?=$|[\s،,:؛.!؟-])\s*[,،:؛.!؟-]*", normal)
            if foxy_prefix:
                prompt = normal[foxy_prefix.end():].strip()
            elif self._bot_username:
                mention = re.match(r"^\s*@" + re.escape(self._bot_username) + r"(?=$|\s|[,:،])\s*[,،:؛.!؟-]*", text, flags=re.IGNORECASE)
                if mention:
                    prompt = text[mention.end():].strip()
            reply_to_id = _reply_target_id(message)
            if not prompt and reply_to_id and reply_to_id in _BOT_MESSAGE_IDS.get(chat_id, set()):
                prompt = text
            if prompt is None:
                return
            if not await self.guard_forcejoin_access(chat_id, sender_id, message_id, group_mode=True):
                return
            if not prompt:
                await self.send_message(chat_id, "جانم؟ 🦊 بگو چه کمکی از دستم برمی‌آید.", message_id)
                return
            if await self._natural_admin_intent(chat_id, sender_id, message, prompt):
                return
            route, prepared = route_message(prompt)
            if route == "ignore":
                return
            if route == "ready" and prepared:
                await self.send_message(chat_id, prepared, message_id)
                logger.info("Rubika fast reply selected: mode=prepared group=true")
                return
            await self._run_ai(chat_id, sender_id, message_id, prompt, group_mode=True)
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
            route, prepared = route_message(text)
            if route == "ignore":
                return
            if route == "ready" and prepared:
                await self.send_message(chat_id, prepared, message_id)
                logger.info("Rubika fast reply selected: mode=prepared group=false")
                return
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
        if command in {"/numbergame", "/wordgame"}:
            reply = (
                start_group_number_game(_group_key(chat_id))
                if command == "/numbergame"
                else start_group_word_game(_group_key(chat_id))
            )
            await self.send_message(chat_id, reply, str(message.get("message_id") or ""))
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
