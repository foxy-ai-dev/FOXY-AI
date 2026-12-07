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

from ai_service import answer as ai_answer, allow_ai_request, classify_group_admin_request, invalidate_training_context_cache
from jokes import get_joke
from entertainment_features import get_entertainment_reply
from quran_service import (
    QuranServiceError, prayer_ayah, render_ayah_request,
    render_surah_request, render_surah_list, random_ayah, format_ayah,
)
from challenge_game import handle_challenge, handle_challenge_answer, has_pending_challenge
from mini_game import start_group_number_game, start_group_word_game, answer_group_game, has_active_group_game
from persian_commands import resolve_persian_command
from response_router import extract_wake_prompt, route_message, process_ai_activation, should_auto_answer
from search_service import search as web_search
from group_controls import (
    LOCK_LABELS, LOCK_ALIASES, match_locked_message, parse_lock_instruction,
    normalize_group_text, is_suspicious_hang_code, persian_date_text, tehran_time_text,
)
from community_features import (
    create_group_poll, vote_group_poll, show_group_poll, close_group_poll,
    submit_group_idea, owner_ideas_text, mark_idea_done, member_profile,
)
from help_texts import general_help_text, group_help_text
from learning_mode import is_learning_mode_enabled, set_learning_mode_enabled, learning_mode_label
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
    suggest_knowledge,
    get_knowledge_suggestions,
    maybe_capture_knowledge_suggestion, record_platform_event,
    approve_knowledge_suggestion,
    reject_knowledge_suggestion,
    claim_group_install, is_group_manager, set_group_admin,
    set_pending_ai, clear_pending_ai, disable_ai_mode,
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
_GROUP_INSTALL_NOTICE_SENT: set[str] = set()
_PENDING_GROUP_OWNER_TRANSFERS: dict[str, tuple[str, float]] = {}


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
                    {"command": "dua", "description": "آیهٔ تصادفی یا موضوعی از قرآن"},
                    {"command": "quran", "description": "خواندن سوره با ترجمهٔ فارسی"},
                    {"command": "ayah", "description": "نمایش آیه با ترجمهٔ فارسی"},
                    {"command": "surahs", "description": "فهرست ۱۱۴ سورهٔ قرآن"},
                    {"command": "randomayah", "description": "آیهٔ تصادفی از قرآن"},
                    {"command": "install", "description": "راهنمای نصب گروه"},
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

    async def _reply_prepared_with_thinking(
        self, chat_id: str, message_id: str | None, final_text: str
    ) -> None:
        """Send an instant local response without a temporary progress bubble."""
        await self._reply_long(chat_id, final_text, message_id)

    async def _run_ai(
        self,
        chat_id: str,
        sender_id: str,
        message_id: str | None,
        prompt: str,
        *,
        search_context: str = "",
        group_mode: bool = False,
        rate_checked: bool = False,
    ) -> None:
        if not prompt.strip():
            await self.send_message(chat_id, "سؤالت را بعد از دستور بنویس. مثال: /ask چرا آسمان آبی است؟", message_id)
            return
        started = time.monotonic()
        status_id = None
        try:
            status_id = await self.send_message(chat_id, "🧠✨ فاکسی داره فکر می‌کنه...", message_id)
        except Exception as exc:
            logger.info("Rubika progress message unavailable (%s); continuing", type(exc).__name__)
        try:
            final = await ai_answer(
                _group_key(chat_id),
                _stable_user_id(sender_id),
                prompt,
                search_context=search_context,
                group_mode=group_mode,
                rate_checked=rate_checked,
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
        final = (final or "").strip()
        if not final:
            if status_id:
                try:
                    await self.delete_message(chat_id, status_id)
                except Exception:
                    pass
            return
        edited = False
        if status_id:
            try:
                await self.delete_message(chat_id, status_id)
            except Exception as exc:
                logger.info("Rubika thinking-message deletion unavailable (%s); replacing it", type(exc).__name__)
                try:
                    await self.edit_message(chat_id, status_id, final[:_MAX_TEXT])
                    edited = True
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

    async def _activate_group(
        self, chat_id: str, sender_id: str, message_id: str, owner_name: str = ""
    ) -> None:
        group_key = _group_key(chat_id)
        installed, owner_id = claim_group_install(group_key, sender_id)
        if not installed:
            if str(owner_id) == str(sender_id):
                set_group_setting(group_key, "speaker_enabled", 1)
                await self.send_message(
                    chat_id,
                    "✅ FOXY از قبل در این گروه نصب شده بود؛ پاسخ‌گویی هوشمند دوباره روشن شد. 🦊",
                    message_id,
                )
            else:
                await self.send_message(
                    chat_id,
                    "ℹ️ FOXY قبلاً در این گروه نصب شده است؛ مالک داخلی گروه تغییر نکرده.",
                    message_id,
                )
            return

        set_group_setting(group_key, "speaker_enabled", 1)
        set_group_setting(group_key, "welcome_enabled", 1)
        owner_name = (owner_name or sender_id).strip()[:80]
        welcome = (
            "🦊 سلام! من FOXY AI هستم و با موفقیت در این گروه نصب شدم.\n\n"
            f"👑 رئیست کیه؟ «{owner_name}»؛ چون اولین نفر «نصب» را فرستاد، مالک داخلی FOXY در این گروه ثبت شد.\n"
            "🛡 این نقش فقط برای تنظیمات داخلی FOXY است و مدیر واقعی پیام‌رسان را تغییر نمی‌دهد.\n"
            "🤖 پاسخ‌گویی هوشمند روشن شد و متن و کپشن پیام‌های دریافتی گروه را پردازش می‌کنم.\n"
            "🔐 اطلاع به اعضا: متن و کپشن پیام‌هایی که FOXY دریافت می‌کند برای تولید پاسخ به سرویس هوش مصنوعی متصل ارسال و در تاریخچه گفتگو نگهداری می‌شود؛ اطلاعات خصوصی نفرستید.\n"
            "📎 رسانه‌های بدون کپشن دریافت می‌شوند، اما موتور متنی فعلی محتوای عکس، صدا و ویدئو را تحلیل نمی‌کند.\n"
            "🎮 بازی‌های گروهی: «بازی حدس عدد» و «بازی کلمات».\n"
            "برای راهنما بنویس «راهنما». 🦊✨"
        )
        await self.send_message(chat_id, welcome, message_id)
        gif_path = Path(__file__).resolve().parent / "assets" / "foxy_installed.gif"
        try:
            if gif_path.is_file():
                await self.upload_file(
                    chat_id, gif_path.name, gif_path.read_bytes(),
                    caption="🦊✨ من نصب شدم! FOXY AI آماده‌ست.",
                    reply_to_message_id=message_id or None,
                )
            else:
                logger.warning("Rubika installation GIF asset is missing")
        except Exception as exc:
            logger.warning("Rubika installation GIF send failed (%s)", type(exc).__name__)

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
        if command in {"/ownerpanel", "/learning", "/teachprompt", "/showprompt", "/teach", "/knowledge", "/unlearn"}:
            if not _is_owner(sender_id):
                await self.send_message(chat_id, "این بخش فقط برای مالک اصلی فعال است.", message_id)
            else:
                await self.send_message(
                    chat_id,
                    "🧠 بخش «یادگرفتن فاکسی» به پنل امن مدیر منتقل شده است.\n"
                    "برای ورود و مدیریت آموزش از این نشانی استفاده کن: https://foxy-ai-arzd.onrender.com/soroush-login",
                    message_id,
                )
            return True
        if command in {"/dbstatus", "/suggestions", "/approve", "/reject"}:
            if not _is_owner(sender_id):
                await self.send_message(chat_id, "این دستور فقط برای مالک روبیکا FOXY AI فعال است.", message_id)
                return True
        if command == "/learning":
            value = args.strip().casefold()
            if value in {"on", "روشن", "فعال"}:
                set_learning_mode_enabled(True)
                reply = "🧠✅ حالت یادگیری روشن شد. فقط مالک اصلی روبیکا می‌تواند آموزش و دستورالعمل مشترک ثبت کند."
            elif value in {"off", "خاموش", "غیرفعال"}:
                set_learning_mode_enabled(False)
                reply = "🔒 حالت یادگیری خاموش شد. دانش قبلی حفظ می‌شود، اما ثبت آموزش جدید متوقف است."
            elif value in {"status", "وضعیت", ""}:
                reply = f"🧠 وضعیت حالت یادگیری: {learning_mode_label()}\nتغییر این وضعیت فقط برای مالک اصلی مجاز است."
            else:
                reply = "استفاده: حالت یادگیری روشن | حالت یادگیری خاموش | وضعیت یادگیری"
            await self.send_message(chat_id, reply, message_id)
            return True

        if command == "/ownerpanel":
            await self.send_message(
                chat_id,
                "👑 پنل مالک FOXY AI (روبیکا)\n\n"
                f"حالت یادگیری فعلی: {learning_mode_label()}\n"
                "/learning on|off — روشن/خاموش کردن حالت یادگیری\n"
                "/teachprompt متن — تنظیم دستورالعمل مشترک (فقط در حالت یادگیری روشن)\n"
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
            if not is_learning_mode_enabled():
                reply = "🔒 حالت یادگیری خاموش است؛ ابتدا «حالت یادگیری روشن» را بفرست."
            elif not args.isdigit():
                reply = "شناسه پیشنهاد را بنویس؛ مثال: تأیید پیشنهاد ۱۲"
            else:
                ok = approve_knowledge_suggestion(int(args), _stable_user_id(sender_id))
                if ok:
                    invalidate_training_context_cache()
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
            if not is_learning_mode_enabled():
                reply = "🔒 حالت یادگیری خاموش است. ابتدا «حالت یادگیری روشن» را بفرست."
            elif not args:
                reply = "مثال: تنظیم دستورالعمل همیشه فارسی روان و کوتاه جواب بده."
            elif len(args) > 2500:
                reply = "متن آموزشی خیلی طولانی است؛ حداکثر ۲۵۰۰ نویسه."
            else:
                set_training_prompt(args)
                invalidate_training_context_cache()
                reply = "✅ دستورالعمل مشترک ذخیره شد و از گفتگوی بعدی در هر سه پیام‌رسان اعمال می‌شود."
            await self.send_message(chat_id, reply, message_id)
            return True
        if command == "/teach":
            if not is_learning_mode_enabled():
                reply = "🔒 حالت یادگیری خاموش است. ابتدا «حالت یادگیری روشن» را بفرست."
            elif not args:
                reply = "مثال: آموزش نام رسمی سازنده ربات FOXY AI است."
            elif len(args) > 1200:
                reply = "هر مورد دانش حداکثر ۱۲۰۰ نویسه باشد."
            else:
                item_id = add_shared_knowledge(args, user_key)
                invalidate_training_context_cache()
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
                if ok:
                    invalidate_training_context_cache()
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
                    general_help_text("روبیکا"),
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
                await self.send_message(chat_id, get_joke(args, chat_id), message_id)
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

    async def _is_group_local_owner(self, chat_id: str, sender_id: str) -> bool:
        settings = get_group_settings(_group_key(chat_id))
        return _is_owner(sender_id) or str(settings.get("group_owner_id") or "") == str(sender_id)

    async def _update_group_member_list(
        self, command: str, chat_id: str, sender_id: str,
        message: dict[str, Any], args: str,
    ) -> bool:
        if command not in {"/special", "/unspecial", "/exempt", "/unexempt"}:
            return False
        message_id = str(message.get("message_id") or "")
        if command in {"/special", "/unspecial"}:
            if not await self._is_group_local_owner(chat_id, sender_id):
                await self.send_message(chat_id, "فقط مالک داخلی گروه یا مالک اصلی FOXY می‌تواند فهرست ویژه را تغییر دهد.", message_id)
                return True
            key = "special_users"
            enabled = command == "/special"
        else:
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return True
            key = "exempt_users"
            enabled = command == "/exempt"
        target = await self._get_target_for_action(
            chat_id, message, args, allow_explicit_id=True
        )
        if not target:
            await self.send_message(chat_id, "برای این دستور روی پیام عضو ریپلای کن یا شناسهٔ او را بنویس.", message_id)
            return True
        settings = _safe_json_settings(_group_key(chat_id))
        values = {str(item) for item in settings.get(key, [])}
        if enabled:
            values.add(target)
        else:
            values.discard(target)
        set_group_setting(_group_key(chat_id), key, json.dumps(sorted(values), ensure_ascii=False))
        log_action(_group_key(chat_id), _stable_user_id(sender_id), _stable_user_id(target), key, "add" if enabled else "remove")
        label = "ویژه" if key == "special_users" else "معاف"
        await self.send_message(
            chat_id,
            f"✅ شناسهٔ {target} " + (f"به فهرست {label} اضافه شد." if enabled else f"از فهرست {label} حذف شد."),
            message_id,
        )
        return True

    async def _group_profile_setting(
        self, command: str, chat_id: str, sender_id: str,
        message: dict[str, Any], args: str,
    ) -> bool:
        if command not in {
            "/setnickname", "/setoriginal", "/removenickname", "/removeoriginal",
            "/nickname", "/original",
        }:
            return False
        message_id = str(message.get("message_id") or "")
        if command in {"/setnickname", "/setoriginal", "/removenickname", "/removeoriginal"}:
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return True
            target = _target_user_id(chat_id, message)
            if not target:
                await self.send_message(chat_id, "برای این دستور روی پیام عضو موردنظر ریپلای کن.", message_id)
                return True
            key = "nicknames" if "nickname" in command else "originals"
            label = "لقب" if key == "nicknames" else "اصل"
            settings = get_group_settings(_group_key(chat_id))
            mapping = _json_value(settings.get(key), dict, {})
            if command in {"/removenickname", "/removeoriginal"}:
                mapping.pop(target, None)
                response = f"✅ {label} عضو حذف شد."
                action = "removed"
            else:
                value = args.strip()
                if not value or len(value) > 80:
                    await self.send_message(chat_id, f"متن {label} باید ۱ تا ۸۰ نویسه باشد.", message_id)
                    return True
                mapping[target] = value
                response = f"✅ {label} برای عضو ثبت شد."
                action = "updated"
            set_group_setting(_group_key(chat_id), key, json.dumps(mapping, ensure_ascii=False))
            log_action(_group_key(chat_id), _stable_user_id(sender_id), _stable_user_id(target), key, action)
            await self.send_message(chat_id, response, message_id)
            return True

        if command in {"/nickname", "/original"}:
            key = "nicknames" if command == "/nickname" else "originals"
            label = "لقب" if key == "nicknames" else "اصل"
            target = _target_user_id(chat_id, message) or sender_id
            mapping = _json_value(get_group_settings(_group_key(chat_id)).get(key), dict, {})
            value = str(mapping.get(target) or "")
            await self.send_message(
                chat_id,
                f"{label}: {value}" if value else f"برای این عضو {label} ثبت نشده است.",
                message_id,
            )
            return True
        return False

    async def _group_owner_transfer_command(
        self, command: str, chat_id: str, sender_id: str,
        message: dict[str, Any],
    ) -> bool:
        if command not in {"/ownertransfer", "/acceptowner"}:
            return False
        message_id = str(message.get("message_id") or "")
        group_key = _group_key(chat_id)
        if command == "/ownertransfer":
            if not await self._is_group_local_owner(chat_id, sender_id):
                await self.send_message(chat_id, "فقط مالک داخلی همین گروه می‌تواند انتقال مالکیت را شروع کند.", message_id)
                return True
            target = _target_user_id(chat_id, message)
            if not target or target == sender_id:
                await self.send_message(chat_id, "برای انتقال مالکیت، روی پیام عضو جدید ریپلای کن.", message_id)
                return True
            _PENDING_GROUP_OWNER_TRANSFERS[group_key] = (target, time.monotonic() + 300)
            await self.send_message(
                chat_id,
                f"👑 درخواست انتقال مالکیت داخلی برای {target} ثبت شد. حساب مقصد باید تا ۵ دقیقه «تأیید انتقال مالکیت» را بفرستد.",
                message_id,
            )
            return True

        pending = _PENDING_GROUP_OWNER_TRANSFERS.get(group_key)
        if not pending or pending[1] < time.monotonic():
            _PENDING_GROUP_OWNER_TRANSFERS.pop(group_key, None)
            await self.send_message(chat_id, "درخواست انتقال مالکیت فعالی وجود ندارد یا زمان آن تمام شده است.", message_id)
            return True
        if sender_id != pending[0]:
            await self.send_message(chat_id, "فقط عضو انتخاب‌شده می‌تواند انتقال مالکیت را تأیید کند.", message_id)
            return True
        set_group_setting(group_key, "group_owner_id", sender_id)
        _PENDING_GROUP_OWNER_TRANSFERS.pop(group_key, None)
        log_action(group_key, _stable_user_id(sender_id), _stable_user_id(sender_id), "owner-transfer", "confirmed")
        await self.send_message(chat_id, "✅ انتقال مالکیت داخلی FOXY انجام شد؛ مالک جدید مدیریت اصلی همین گروه را دارد.", message_id)
        return True

    async def _run_shared_user_feature(
        self, command: str, chat_id: str, sender_id: str,
        message_id: str, args: str, *, group_mode: bool,
    ) -> bool:
        if command == "/dua":
            try:
                reply = await prayer_ayah(args, _group_key(chat_id))
            except QuranServiceError as exc:
                reply = f"⚠️ {exc}"
            await self.send_message(chat_id, reply, message_id)
            return True

        if command in {"/quran", "/surahs", "/ayah", "/randomayah"}:
            try:
                if command == "/quran":
                    reply = await render_surah_request(args)
                elif command == "/surahs":
                    reply = render_surah_list()
                elif command == "/ayah":
                    reply = await render_ayah_request(args)
                else:
                    record = await random_ayah(_group_key(chat_id))
                    reply = format_ayah(record, "🎲 آیهٔ تصادفی از میان تمام ۶۲۳۶ آیهٔ قرآن")
            except QuranServiceError as exc:
                reply = f"⚠️ {exc}"
            await self.send_message(chat_id, reply, message_id)
            return True

        local_kinds = {
            "/riddle": "riddle", "/motivation": "motivation",
            "/anecdote": "memory", "/pnp": "pnp", "/text": "text", "/sermon": "sermon",
        }
        if command in local_kinds:
            await self.send_message(chat_id, get_entertainment_reply(local_kinds[command], _group_key(chat_id)), message_id)
            return True

        prompts = {
            "/story": f"یک داستان کوتاه، تازه و مناسب همه سنین به فارسی دربارهٔ {args or 'دوستی و همکاری'} بنویس؛ بدون محتوای ترسناک یا خطرناک.",
            "/dialogue": f"یک گفت‌وگوی کوتاه و طبیعی فارسی دربارهٔ {args or 'گفتگوی طنز بین دو دوست'} بنویس؛ مناسب همه سنین.",
            "/fact": f"یک دانستنی علمی دقیق و کوتاه فارسی دربارهٔ {args or 'یک موضوع علمی جالب'} بگو؛ واقعیت را از حدس جدا کن.",
            "/fortune": "یک فال خیالی و مثبت کوتاه به فارسی بساز و روشن بگو فقط برای سرگرمی است، نه پیش‌بینی واقعی آینده.",
            "/bio": f"یک بیوی کوتاه، خلاقانه و محترمانه به فارسی برای این توصیف بنویس: {args}. اطلاعات شخصی جدید اختراع نکن.",
        }
        if command in prompts:
            if command == "/bio" and not args.strip():
                await self.send_message(chat_id, "مثال: بیو یک برنامه‌نویس علاقه‌مند به بازی‌سازی", message_id)
                return True
            await self._run_ai(chat_id, sender_id, message_id, prompts[command], group_mode=group_mode)
            return True

        market_queries = {
            "/currency": "نرخ روز ارز دلار و یورو در بازار ایران همراه منبع؛ فقط اطلاعات، بدون توصیه خرید یا فروش",
            "/gold": "قیمت روز طلای ۱۸ عیار و سکه در بازار ایران همراه منبع؛ فقط اطلاعات، بدون توصیه خرید یا فروش",
            "/stocks": "آخرین شاخص کل و وضعیت بورس تهران امروز همراه منبع؛ فقط اطلاعات، بدون توصیه خرید یا فروش",
        }
        if command in market_queries:
            await self.send_message(
                chat_id,
                "📊 اطلاعات بازار صرفاً برای آگاهی است و پیشنهاد خرید یا فروش محسوب نمی‌شود.",
                message_id,
            )
            await self._search(chat_id, message_id, market_queries[command], group_mode=group_mode, sender_id=sender_id)
            return True

        if command == "/prayer":
            city = args.strip()
            if not city:
                await self.send_message(chat_id, "مثال: اوقات شرعی اهواز", message_id)
                return True
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=7.0)) as client:
                    response = await client.get(
                        "https://api.aladhan.com/v1/timingsByCity",
                        params={"city": city, "country": "Iran", "method": 7},
                    )
                    response.raise_for_status()
                    payload = response.json()
                data = payload.get("data", {})
                timings = data.get("timings", {})
                if payload.get("code") != 200 or not timings:
                    raise ValueError("No prayer-time data")
                labels = (
                    ("Fajr", "اذان صبح"), ("Sunrise", "طلوع آفتاب"),
                    ("Dhuhr", "اذان ظهر"), ("Asr", "عصر"),
                    ("Maghrib", "اذان مغرب"), ("Isha", "عشا"),
                )
                lines = [f"🕌 اوقات شرعی {city}", f"تاریخ: {data.get('date', {}).get('readable', '')}"]
                for key, label in labels:
                    value = str(timings.get(key, "")).split(" ")[0]
                    if value:
                        lines.append(f"{label}: {value}")
                lines.append("روش محاسبه: مؤسسه ژئوفیزیک دانشگاه تهران (روش ۷).")
                lines.append("زمان‌ها ممکن است با جدول رسمی نهاد محلی کمی تفاوت داشته باشند.")
                await self.send_message(chat_id, "\\n".join(lines), message_id)
            except Exception as exc:
                logger.warning("Rubika prayer-time lookup failed (%s)", type(exc).__name__)
                await self.send_message(chat_id, "اوقات شرعی این شهر دریافت نشد؛ نام شهر را دقیق‌تر بنویس.", message_id)
            return True

        if command == "/fontfa":
            if not args.strip():
                await self.send_message(chat_id, "مثال: فونت فارسی سلام دنیا", message_id)
            else:
                await self.send_message(
                    chat_id,
                    "چند مدل نمایشی برای متن فارسی:\\n"
                    f"『 {args} 』\\n𓆩 {args} 𓆪\\n✦ {args} ✦\\n꧁ {args} ꧂\\n"
                    "این‌ها قالب‌های تزئینی‌اند و فونت واقعی دستگاه را تغییر نمی‌دهند.",
                    message_id,
                )
            return True
        if command == "/fonten":
            if not args.strip():
                await self.send_message(chat_id, "مثال: فونت انگلیسی Foxy AI", message_id)
                return True
            chars = []
            for ch in args:
                codepoint = ord(ch)
                if 65 <= codepoint <= 90:
                    chars.append(chr(0x1D400 + codepoint - 65))
                elif 97 <= codepoint <= 122:
                    chars.append(chr(0x1D41A + codepoint - 97))
                elif 48 <= codepoint <= 57:
                    chars.append(chr(0x1D7CE + codepoint - 48))
                else:
                    chars.append(ch)
            await self.send_message(chat_id, "".join(chars), message_id)
            return True
        if command == "/saady":
            await self.send_message(
                chat_id,
                "بنی‌آدم اعضای یکدیگرند\\nکه در آفرینش ز یک گوهرند\\n— سعدی",
                message_id,
            )
            return True
        if command == "/hadith":
            await self.send_message(
                chat_id,
                "📜 إِنَّمَا الْأَعْمَالُ بِالنِّيَّاتِ\\nترجمه: ارزش کارها به نیت‌ها بستگی دارد.\\nمنبع: صحیح بخاری، حدیث ۱؛ صحیح مسلم، حدیث ۱۹۰۷a",
                message_id,
            )
            return True
        return False

    async def _set_group_type_lock(
        self, action: str, lock_key: str, chat_id: str, sender_id: str,
        message: dict[str, Any],
    ) -> bool:
        message_id = str(message.get("message_id") or "")
        if not await self._require_group_admin(chat_id, sender_id, message_id):
            return True
        if lock_key not in LOCK_LABELS:
            await self.send_message(chat_id, "نوع قفل شناخته نشد؛ «لیست قفل» را بفرست.", message_id)
            return True
        chat_key = _group_key(chat_id)
        settings = _safe_json_settings(chat_key)
        locks = {str(item) for item in settings.get("locked_types", [])}
        if action == "lock":
            locks.add(lock_key)
        else:
            locks.discard(lock_key)
        set_group_setting(chat_key, "locked_types", json.dumps(sorted(locks), ensure_ascii=False))
        log_action(chat_key, _stable_user_id(sender_id), None, "typed-lock", f"{action}:{lock_key}")
        label = LOCK_LABELS[lock_key]
        await self.send_message(
            chat_id,
            f"🔒 قفل «{label}» فعال شد؛ پیام‌های منطبق حذف و کاربر متخلف مسدود می‌شود."
            if action == "lock" and lock_key != "all"
            else (
                "🔒 قفل ارسال پیام برای اعضای عادی فعال شد؛ پیام‌ها حذف می‌شوند."
                if action == "lock"
                else f"🔓 قفل «{label}» برداشته شد."
            ),
            message_id,
        )
        return True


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

        if command in {"/learning", "/ownerpanel", "/teachprompt", "/showprompt", "/teach", "/knowledge", "/unlearn"}:
            if _is_owner(sender_id):
                await self.send_message(
                    chat_id,
                    "🧠 بخش «یادگرفتن فاکسی» به پنل امن مدیر منتقل شده است.\n"
                    "https://foxy-ai-arzd.onrender.com/soroush-login",
                    message_id,
                )
            else:
                await self.send_message(chat_id, "این بخش فقط برای مالک اصلی فعال است.", message_id)
            return True

        if await self._update_group_member_list(command, chat_id, sender_id, message, args):
            return True
        if await self._group_profile_setting(command, chat_id, sender_id, message, args):
            return True
        if await self._group_owner_transfer_command(command, chat_id, sender_id, message):
            return True
        if await self._run_shared_user_feature(
            command, chat_id, sender_id, message_id, args, group_mode=True
        ):
            return True
        if command == "/learning":
            await self._owner_command(command, chat_id, sender_id, message_id, args)
            return
        if command in {"/special", "/unspecial", "/exempt", "/unexempt"}:
            await self._update_group_member_list(command, chat_id, sender_id, message, args)
            return
        if command in {
            "/setnickname", "/setoriginal", "/removenickname", "/removeoriginal",
            "/nickname", "/original",
        }:
            await self._group_profile_setting(command, chat_id, sender_id, message, args)
            return
        if command in {"/ownertransfer", "/acceptowner"}:
            await self._group_owner_transfer_command(command, chat_id, sender_id, message)
            return
        if command in {
            "/story", "/dialogue", "/fact", "/fortune", "/bio", "/currency", "/gold",
            "/stocks", "/prayer", "/fontfa", "/fonten", "/saady", "/hadith",
            "/riddle", "/dua", "/motivation", "/anecdote", "/pnp", "/text", "/sermon",
            "/quran", "/surahs", "/ayah", "/randomayah",
        }:
            await self._run_shared_user_feature(
                command, chat_id, sender_id, message_id, args, group_mode=True
            )
            return
        if command == "/rank":
            target_id = _target_user_id(chat_id, message) or sender_id
            target_message = _target_message(chat_id, message) or {}
            target_name = str(
                target_message.get("sender_name") or target_message.get("first_name")
                or (message.get("sender_name") if target_id == sender_id else target_id)
                or target_id
            )
            group_settings = _safe_json_settings(chat_key)
            special_users = {str(item) for item in group_settings.get("special_users", [])}
            exempt_users = {str(item) for item in group_settings.get("exempt_users", [])}
            if _is_owner(target_id):
                role = "👑 مالک اصلی FOXY"
            elif str(group_settings.get("group_owner_id") or "") == str(target_id):
                role = "👑 مالک داخلی همین گروه"
            elif is_group_manager(chat_key, target_id) or _is_admin(target_id):
                role = "🛡 مدیر داخلی یا مدیر مورداعتماد FOXY"
            elif str(target_id) in special_users:
                role = "⭐ کاربر ویژهٔ همین گروه"
            elif str(target_id) in exempt_users:
                role = "🟢 کاربر معاف از فیلترهای همین گروه"
            else:
                role = "👤 کاربر عادی"
            await self.send_message(
                chat_id,
                f"🏅 مقام {target_name} در FOXY:\n{role}\n"
                "این مقام، نقش داخلی FOXY است و رتبهٔ رسمی حساب روبیکا را تغییر نمی‌دهد.",
                message_id,
            )
            return
        if command == "/locklist":
            locks = _safe_json_settings(chat_key).get("locked_types", [])
            labels = [LOCK_LABELS.get(str(key), str(key)) for key in locks]
            reply = "🔓 هیچ قفل نوع پیامی فعال نیست." if not labels else (
                "🔒 قفل‌های فعال گروه:\n" + "\n".join(f"• {label}" for label in labels)
            )
            await self.send_message(chat_id, reply, message_id)
            return
        if command == "/linkwarn":
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return
            value = (args.split() or [""])[0].strip().casefold()
            if value not in {"on", "off", "روشن", "خاموش"}:
                await self.send_message(chat_id, "بنویس «اخطار لینک روشن» یا «اخطار لینک خاموش».", message_id)
                return
            enabled = value in {"on", "روشن"}
            set_group_setting(chat_key, "link_warn", 1 if enabled else 0)
            log_action(chat_key, _stable_user_id(sender_id), None, "link_warn", "on" if enabled else "off")
            await self.send_message(chat_id, "⚠️ اخطار لینک روشن شد." if enabled else "اخطار لینک خاموش شد.", message_id)
            return

        if command == "/date":
            await self.send_message(chat_id, "📅 تاریخ شمسی تهران: " + persian_date_text(), message_id)
            return True
        if command == "/time":
            await self.send_message(chat_id, "🕒 ساعت تهران: " + tehran_time_text(seconds=True), message_id)
            return True
        if command == "/locklist":
            locks = _safe_json_settings(chat_key).get("locked_types", [])
            labels = [LOCK_LABELS.get(str(item), str(item)) for item in locks]
            await self.send_message(
                chat_id,
                "🔒 قفل‌های فعال گروه:\n" + ("\n".join(f"• {item}" for item in labels) if labels else "هیچ قفلی فعال نیست."),
                message_id,
            )
            return True
        if command in {"/locktype", "/unlocktype"}:
            return await self._set_group_type_lock(
                "lock" if command == "/locktype" else "unlock",
                args.strip(), chat_id, sender_id, message,
            )
        if command == "/linkwarn":
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return True
            return_value = (args.split() or [""])[0].strip().casefold()
            await self._set_group_toggle(
                chat_id, sender_id, message_id, "link_warn", "اخطار لینک", return_value
            )
            return True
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
                group_help_text("روبیکا"),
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
            "/antispam", "/antirepeat", "/badwords", "/setrules", "/clearrules",
            "/welcome", "/setwelcome", "/announce", "/modlog", "/groupstats",
            "/pin", "/unpin", "/invite", "/admin", "/grouphelp",
            "/poll", "/vote", "/pollresults", "/pollclose",
        }:
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return True

        if command in {"/pin", "/unpin"}:
            target_message_id = _reply_target_id(message)
            if not target_message_id:
                await self.send_message(chat_id, "برای سنجاق یا برداشتن سنجاق، روی پیام موردنظر ریپلای کن.", message_id)
                return True
            method = "pinChatMessage" if command == "/pin" else "unpinChatMessage"
            payload = {"chat_id": str(chat_id), "message_id": str(target_message_id)}
            if command == "/pin":
                payload["disable_notification"] = True
            try:
                await self.call(method, **payload)
                log_action(chat_key, _stable_user_id(sender_id), None, command[1:], str(target_message_id))
                await self.send_message(
                    chat_id,
                    "📌 پیام سنجاق شد." if command == "/pin" else "📌 سنجاق پیام برداشته شد.",
                    message_id,
                )
            except Exception as exc:
                logger.warning("Rubika %s failed (%s)", command, type(exc).__name__)
                await self.send_message(
                    chat_id,
                    "عملیات انجام نشد؛ ربات باید مدیر گروه و دارای مجوز مدیریت پیام باشد.",
                    message_id,
                )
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
            target = await self._get_target_for_action(chat_id, message, args, allow_explicit_id=True)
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
            target = await self._get_target_for_action(chat_id, message, args, allow_explicit_id=True)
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
            if not await self._require_group_admin(chat_id, sender_id, message_id):
                return True
            settings = _safe_json_settings(chat_key)
            locks = set(str(item) for item in settings.get("locked_types", []))
            if args.strip():
                lock_key = LOCK_ALIASES.get(normalize_group_text(args))
                if not lock_key:
                    await self.send_message(
                        chat_id,
                        "نوع قفل شناخته نشد. مثال: «قفل فیلم» یا «باز عکس». برای دیدن قفل‌ها «لیست قفل» را بفرست.",
                        message_id,
                    )
                    return True
            else:
                lock_key = "all"
            if command == "/lock":
                locks.add(lock_key)
                response = (
                    f"🔒 قفل «{LOCK_LABELS.get(lock_key, lock_key)}» فعال شد؛ "
                    "پیام‌های منطبق حذف و برای مسدودسازی اقدام می‌شود."
                )
                action = "lock"
            else:
                locks.discard(lock_key)
                response = f"🔓 قفل «{LOCK_LABELS.get(lock_key, lock_key)}» برداشته شد."
                action = "unlock"
            set_group_setting(chat_key, "locked_types", json.dumps(sorted(locks), ensure_ascii=False))
            log_action(chat_key, _stable_user_id(sender_id), None, action, lock_key)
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

        if command in {"/setrules", "/clearrules"}:
            if command == "/clearrules":
                set_group_setting(chat_key, "rules", "")
                log_action(chat_key, _stable_user_id(sender_id), None, "clearrules")
                reply = "✅ قوانین گروه حذف شد."
            elif not args:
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
        settings = _safe_json_settings(chat_key)
        special_users = {str(item) for item in settings.get("special_users", [])}
        exempt_users = {str(item) for item in settings.get("exempt_users", [])}
        if (
            _is_admin(sender_id)
            or is_group_manager(chat_key, sender_id)
            or sender_id in special_users
            or sender_id in exempt_users
        ):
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
            elif file_type in {"video", "video_note"} or mime_type.startswith("video/") or ext in {".mp4", ".mov", ".m4v"}:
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
        lock_reason = match_locked_message(
            locked_types,
            raw_text,
            media_types={media_type} if media_type else set(),
            is_reply=bool(message.get("reply_to_message_id")),
            is_forward=bool(message.get("forwarded_from") or message.get("forwarded_message")),
            is_edit=bool(message.get("is_edited") or message.get("edit_date")),
            is_poll=bool(message.get("poll")),
            bad_words=[item.strip() for item in str(settings.get("bad_words") or "").splitlines() if item.strip()],
        )
        if not reason and lock_reason:
            reason = "lock_" + str(lock_reason)
        if not reason and is_suspicious_hang_code(raw_text):
            reason = "hang_code"
        if not reason and settings.get("antilink") and _GROUP_LINK_RE.search(raw_text):
            reason = "antilink"
        if not reason and settings.get("link_warn") and _GROUP_LINK_RE.search(raw_text):
            count = add_warning(chat_key, _stable_user_id(sender_id))
            log_action(chat_key, None, _stable_user_id(sender_id), "link-warning")
            if count >= WARNING_LIMIT:
                reason = "link-warning-limit"
            else:
                warning_text = f"⚠️ لینک مجاز نیست؛ اخطار {count}/{WARNING_LIMIT} ثبت شد."
                try:
                    await self.send_message(chat_id, warning_text, str(message.get("message_id") or ""))
                except Exception:
                    pass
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
        except Exception as exc:
            logger.info("Rubika moderation delete failed for %s (%s)", reason, type(exc).__name__)

        should_ban = (
            (reason.startswith("lock_") and reason != "lock_all")
            or reason in {"antilink", "link-warning-limit", "hang_code"}
        )
        action_taken = "delete"
        if should_ban:
            try:
                await self.ban_user(chat_id, sender_id)
                action_taken = "delete-and-ban"
            except Exception as exc:
                logger.info("Rubika automatic ban unavailable (%s); applying local mute", type(exc).__name__)
                mutes = settings.get("soft_mutes", {})
                if not isinstance(mutes, dict):
                    mutes = {}
                mutes[sender_id] = int(time.time()) + 3600
                set_group_setting(chat_key, "soft_mutes", json.dumps(mutes, ensure_ascii=False))
                action_taken = "delete-and-soft-mute"
        log_action(chat_key, None, _stable_user_id(sender_id), f"{reason}-{action_taken}")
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
        media_present = any(
            message.get(key) not in (None, False, "", [], {})
            for key in ("photo", "video", "document", "file", "voice", "audio", "sticker", "animation")
        )
        logger.info(
            "Rubika incoming update: chat_type=%s has_text=%s has_caption=%s has_media=%s",
            "private" if is_private else "group", bool(message.get("text")),
            bool(message.get("caption")), media_present,
        )
        command, args = _parse_command(text)
        if not command:
            resolved = resolve_persian_command(text)
            if resolved:
                command, args = resolved
        if is_group:
            typed_lock = parse_lock_instruction(text)
            if typed_lock:
                command = "/locktype" if typed_lock[0] == "lock" else "/unlocktype"
                args = typed_lock[1]
        if command:
            try:
                await asyncio.to_thread(
                    record_platform_event, "rubika", "command",
                    command=command, status="received",
                )
            except Exception as exc:
                logger.debug("Rubika diagnostics write failed (%s)", type(exc).__name__)

        if is_group:
            group_settings = get_group_settings(_group_key(chat_id))
            # The bot remains completely silent in this group until someone
            # explicitly types «نصب»; joining alone never activates it.
            if not int(group_settings.get("group_installed") or 0):
                if command in {"/install", "/installgroup"}:
                    await self._activate_group(
                        chat_id, sender_id, message_id,
                        str(message.get("sender_name") or message.get("first_name") or sender_id),
                    )
                else:
                    explicitly_addressed = extract_wake_prompt(text) is not None
                    if text and (chat_id not in _GROUP_INSTALL_NOTICE_SENT or explicitly_addressed):
                        try:
                            await self.send_message(
                                chat_id,
                                "🦊 فاکسی به این گروه اضافه شده، اما هنوز فعال نشده است.\n"
                                "برای راه‌اندازی، فقط عبارت «نصب» را داخل گروه بفرست.",
                                message_id,
                            )
                            _GROUP_INSTALL_NOTICE_SENT.add(chat_id)
                            logger.info(
                                "Rubika group activation notice delivered: explicitly_addressed=%s",
                                explicitly_addressed,
                            )
                        except Exception:
                            logger.exception("Could not send Rubika group activation notice")
                return
            if command in {"/install", "/installgroup"}:
                await self._activate_group(
                    chat_id, sender_id, message_id,
                    str(message.get("sender_name") or message.get("first_name") or sender_id),
                )
                return
            if not command and text:
                try:
                    await asyncio.to_thread(
                        maybe_capture_knowledge_suggestion,
                        text, _stable_user_id(sender_id), "rubika",
                    )
                except Exception as exc:
                    logger.debug("Rubika learning suggestion capture skipped (%s)", type(exc).__name__)
            if await self._moderate_group_message(chat_id, sender_id, message, record_stats=not edited):
                return
            if command:
                await self._handle_group_command(command, chat_id, sender_id, message, args)
                return
            if edited:
                return
            reply_to_id = _reply_target_id(message)
            replied_to_foxy = bool(
                reply_to_id and reply_to_id in _BOT_MESSAGE_IDS.get(chat_id, set())
            )
            wake_prompt = extract_wake_prompt(
                text,
                mention_names=(self._bot_username,) if self._bot_username else (),
                replied_to_bot=replied_to_foxy,
            )
            foxy_addressed = wake_prompt is not None
            logger.info(
                "Rubika group route check: explicitly_addressed=%s speaker_enabled=%s",
                foxy_addressed, bool(_safe_json_settings(_group_key(chat_id)).get("speaker_enabled", 1)),
            )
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
            activation, ai_prompt = process_ai_activation(
                text, "rubika", _group_key(chat_id), _stable_user_id(sender_id)
            )
            if activation == "disabled":
                await self.send_message(chat_id, "🌙 حالت هوش مصنوعی تو خاموش شد؛ تا وقتی دوباره روشنش نکنی، پاسخ خودکار AI برای پیام‌هایت متوقف می‌ماند. 🦊", message_id)
                return
            if activation == "armed":
                await self.send_message(chat_id, "🧠 حالت هوش مصنوعی برای ۵ دقیقه فقط برای خودت فعال شد؛ درخواستت را بفرست. 🦊", message_id)
                return
            if activation == "run":
                # Sender-scoped AI is separate from the group's normal speaker switch.
                allowed, notice = allow_ai_request(
                    _group_key(chat_id), _stable_user_id(sender_id), group_mode=True
                )
                if not allowed:
                    if notice:
                        await self.send_message(chat_id, notice, message_id)
                    return
                await self._run_ai(
                    chat_id, sender_id, message_id, ai_prompt or "", group_mode=True, rate_checked=True
                )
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
            if wake_prompt is None:
                # The group speaker handles normal messages without requiring a mention.
                if not settings.get("speaker_enabled", 1):
                    return
                route, prepared = route_message(text)
                if route == "ready" and prepared:
                    await self._reply_prepared_with_thinking(chat_id, message_id, prepared)
                    logger.info("Rubika fast reply selected: mode=prepared group=true")
                    return
                if activation == "blocked":
                    logger.info("Rubika group AI skipped: sender disabled AI mode")
                    return
                if should_auto_answer(text):
                    allowed, notice = allow_ai_request(
                        _group_key(chat_id), _stable_user_id(sender_id), group_mode=True
                    )
                    if not allowed:
                        if notice:
                            await self.send_message(chat_id, notice, message_id)
                        return
                    await self._run_ai(
                        chat_id, sender_id, message_id, text,
                        group_mode=True, rate_checked=True,
                    )
                return

            prompt = wake_prompt or "سلام"
            # Moderation commands stay available regardless of AI speaker settings.
            if await self._natural_admin_intent(chat_id, sender_id, message, prompt):
                return
            activation, ai_prompt = process_ai_activation(
                "فاکسی " + prompt, "rubika", _group_key(chat_id), _stable_user_id(sender_id)
            )
            if activation == "disabled":
                await self.send_message(chat_id, "🌙 حالت هوش مصنوعی تو خاموش شد؛ تا وقتی دوباره روشنش نکنی، پاسخ خودکار AI برای پیام‌هایت متوقف می‌ماند. 🦊", message_id)
                return
            if activation == "armed":
                await self.send_message(chat_id, "🧠 حالت هوش مصنوعی برای ۵ دقیقه فقط برای خودت فعال شد؛ درخواستت را بفرست. 🦊", message_id)
                return
            if activation == "run":
                allowed, notice = allow_ai_request(
                    _group_key(chat_id), _stable_user_id(sender_id), group_mode=True
                )
                if not allowed:
                    if notice:
                        await self.send_message(chat_id, notice, message_id)
                    return
                await self._run_ai(
                    chat_id, sender_id, message_id, ai_prompt or "", group_mode=True, rate_checked=True
                )
                return
            if not settings.get("speaker_enabled", 1):
                await self.send_message(chat_id, "🔕 سخنگوی عادی این گروه خاموش است. برای روشن‌کردن، مدیر گروه باید «سخنگو روشن» را بفرستد.", message_id)
                return
            route, prepared = route_message(prompt)
            if route == "ready" and prepared:
                await self._reply_prepared_with_thinking(chat_id, message_id, prepared)
                logger.info("Rubika fast reply selected: mode=prepared group=true")
                return
            if should_auto_answer(prompt):
                allowed, notice = allow_ai_request(
                    _group_key(chat_id), _stable_user_id(sender_id), group_mode=True
                )
                if not allowed:
                    if notice:
                        await self.send_message(chat_id, notice, message_id)
                    return
                await self._run_ai(
                    chat_id, sender_id, message_id, prompt,
                    group_mode=True, rate_checked=True,
                )
            return

        if is_private and command == "/myid":
            await self._private_command(command, chat_id, sender_id, message_id, args)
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
            if text.startswith("!"):
                prompt = text[1:].strip()
                if not prompt:
                    await self.send_message(chat_id, "بعد از ! متن سؤال را بنویس.", message_id)
                    return
                await self._run_ai(chat_id, sender_id, message_id, prompt, group_mode=False)
                return
            activation, ai_prompt = process_ai_activation(
                text, "rubika", _group_key(chat_id), _stable_user_id(sender_id)
            )
            if activation == "disabled":
                await self.send_message(chat_id, "🌙 حالت هوش مصنوعی تو خاموش شد؛ تا وقتی دوباره روشنش نکنی، پاسخ خودکار AI برای پیام‌هایت متوقف می‌ماند. 🦊", message_id)
                return
            if activation == "armed":
                await self.send_message(chat_id, "🦊 حالت هوش مصنوعی فعال شد؛ سؤال یا درخواستت را در پیام بعدی بفرست.", message_id)
                return
            if activation == "run":
                await self._run_ai(chat_id, sender_id, message_id, ai_prompt or "", group_mode=False)
                return
            route, prepared = route_message(text)
            if route == "ready" and prepared:
                await self._reply_prepared_with_thinking(chat_id, message_id, prepared)
                logger.info("Rubika fast reply selected: mode=prepared private=true")
                return
            if activation == "blocked":
                return
            if should_auto_answer(text):
                await self._run_ai(chat_id, sender_id, message_id, text, group_mode=False)
            return

    async def _set_ai_mode(self, chat_id: str, sender_id: str, message_id: str, args: str, *, group_mode: bool) -> None:
        """Toggle a five-minute AI session for one Rubika sender and chat."""
        value = str(args or "").strip().casefold()
        if value not in {"on", "off", "روشن", "خاموش"}:
            await self.send_message(chat_id, "استفاده: «فاکسی هوش مصنوعی روشن» یا «فاکسی خاموش».", message_id)
            return
        enabled = value in {"on", "روشن"}
        chat_key = _group_key(chat_id)
        user_key = _stable_user_id(sender_id)
        if enabled:
            set_pending_ai("rubika", chat_key, user_key, ttl_seconds=300)
        else:
            disable_ai_mode("rubika", chat_key, user_key)
        if group_mode:
            log_action(chat_key, user_key, None, "ai-mode", "on" if enabled else "off")
        await self.send_message(
            chat_id,
            "🧠 حالت هوش مصنوعی برای ۵ دقیقه فقط برای خودت فعال شد؛ پیام‌های بعدی‌ات با AI پاسخ داده می‌شوند. 🦊"
            if enabled else
            "🌙 حالت هوش مصنوعی تو خاموش شد؛ پاسخ‌های عادی طبق تنظیمات گروه ادامه دارند. 🦊",
            message_id,
        )


    _GROUP_REPLY_STYLE_LABELS = {
        "polite": "مودب", "casual": "خودمانی", "brief": "کم‌حرف",
        "verbose": "پرحرف", "fun": "شوخ", "default": "پیش‌فرض",
    }

    async def _set_group_reply_style(self, chat_id: str, sender_id: str, message_id: str, args: str) -> None:
        style = str(args or "status").strip().casefold()
        if style == "status":
            current = get_group_settings(_group_key(chat_id)).get("reply_style", "casual")
            await self.send_message(
                chat_id,
                f"✍️ حالت نوشتاری فعلی فاکسی در این گروه: «{self._GROUP_REPLY_STYLE_LABELS.get(str(current), 'خودمانی')}» 🦊",
                message_id,
            )
            return
        if style not in self._GROUP_REPLY_STYLE_LABELS:
            await self.send_message(chat_id, "حالت نامعتبر است؛ یکی از حالت‌های مودب، خودمانی، کم‌حرف، پرحرف، شوخ یا خاموش را انتخاب کن.", message_id)
            return
        if not await self._require_group_admin(chat_id, sender_id, message_id):
            return
        set_group_setting(_group_key(chat_id), "reply_style", style)
        log_action(_group_key(chat_id), _stable_user_id(sender_id), None, "reply-style", style)
        await self.send_message(
            chat_id,
            "🌙 لحن اختصاصی خاموش شد و به پیش‌فرض برگشت؛ سخنگوی گروه همچنان فعال می‌ماند. 🦊"
            if style == "default" else
            f"✍️ لحن پاسخ‌های هوش مصنوعی این گروه روی «{self._GROUP_REPLY_STYLE_LABELS[style]}» ذخیره شد. 🦊",
            message_id,
        )


    async def _handle_private_command(
        self,
        command: str,
        chat_id: str,
        sender_id: str,
        message_id: str,
        args: str,
    ) -> bool:
        command = command.lower()
        if command == "/aimode":
            await self._set_ai_mode(chat_id, sender_id, message_id, args, group_mode=False)
            return True
        if command == "/writerstyle":
            await self.send_message(chat_id, "تنظیم لحن نوشتاری فقط داخل گروه قابل استفاده است.", message_id)
            return True
        if command in {"/start", "/help", "/commands", "/about", "/myid", "/status", "/joke"}:
            return await self._private_command(command, chat_id, sender_id, message_id, args)
        if command in {
            "/ask", "/ai", "/search", "/research", "/remember", "/memory", "/forget",
            "/clearhistory", "/challenge", "/suggest", "/idea", "/ideas", "/ideadone",
            "/story", "/dialogue", "/fact", "/fortune", "/bio", "/currency", "/gold",
            "/stocks", "/prayer", "/fontfa", "/fonten", "/saady", "/hadith",
            "/riddle", "/dua", "/motivation", "/anecdote", "/pnp", "/text", "/sermon",
            "/quran", "/surahs", "/ayah", "/randomayah",
        }:
            if command in {
                "/story", "/dialogue", "/fact", "/fortune", "/bio", "/currency", "/gold",
                "/stocks", "/prayer", "/fontfa", "/fonten", "/saady", "/hadith",
            "/riddle", "/dua", "/motivation", "/anecdote", "/pnp", "/text", "/sermon",
            "/quran", "/surahs", "/ayah", "/randomayah",
            }:
                return await self._run_shared_user_feature(
                    command, chat_id, sender_id, message_id, args, group_mode=False
                )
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
        message_id = str(message.get("message_id") or "")

        if command == "/aimode":
            await self._set_ai_mode(chat_id, sender_id, message_id, args, group_mode=True)
            return
        if command == "/writerstyle":
            await self._set_group_reply_style(chat_id, sender_id, message_id, args)
            return

        if command in {"/special", "/unspecial", "/exempt", "/unexempt"}:
            await self._update_group_member_list(command, chat_id, sender_id, message, args)
            return
        if command in {
            "/setnickname", "/setoriginal", "/removenickname", "/removeoriginal",
            "/nickname", "/original",
        }:
            await self._group_profile_setting(command, chat_id, sender_id, message, args)
            return
        if command in {"/ownertransfer", "/acceptowner"}:
            await self._group_owner_transfer_command(command, chat_id, sender_id, message)
            return
        if command in {
            "/story", "/dialogue", "/fact", "/fortune", "/bio", "/currency", "/gold",
            "/stocks", "/prayer", "/fontfa", "/fonten", "/saady", "/hadith",
            "/riddle", "/dua", "/motivation", "/anecdote", "/pnp", "/text", "/sermon",
            "/quran", "/surahs", "/ayah", "/randomayah",
        }:
            await self._run_shared_user_feature(
                command, chat_id, sender_id, message_id, args, group_mode=True
            )
            return
        if command == "/date":
            await self.send_message(chat_id, "📅 تاریخ شمسی تهران: " + persian_date_text(), message_id)
            return
        if command == "/time":
            await self.send_message(chat_id, "🕒 ساعت تهران: " + tehran_time_text(seconds=True), message_id)
            return
        if command in {"/locktype", "/unlocktype"}:
            await self._set_group_type_lock(
                "lock" if command == "/locktype" else "unlock",
                args.strip(), chat_id, sender_id, message,
            )
            return
        if command == "/locklist":
            locks = _safe_json_settings(_group_key(chat_id)).get("locked_types", [])
            labels = [LOCK_LABELS.get(str(item), str(item)) for item in locks]
            await self.send_message(
                chat_id,
                "🔒 قفل‌های فعال گروه:\\n" + ("\\n".join(f"• {item}" for item in labels) if labels else "هیچ قفلی فعال نیست."),
                message_id,
            )
            return
        if command == "/linkwarn":
            if await self._require_group_admin(chat_id, sender_id, message_id):
                value = (args.split() or [""])[0].strip().casefold()
                await self._set_group_toggle(chat_id, sender_id, message_id, "link_warn", "اخطار لینک", value)
            return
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
        if command in {"/voicecall", "/endvoicecall"}:
            await self.send_message(
                chat_id,
                "ℹ️ Bot API روبیکا در نسخهٔ فعلی امکان شروع یا پایان ویس‌کال گروهی را برای ربات فراهم نمی‌کند؛ تماس را از خود برنامهٔ روبیکا مدیریت کن.",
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
                        "🤖 پاسخ‌گویی هوشمند گروه روشن شد." if enabled else "🔕 سخنگو برای ۶۰ دقیقه خاموش شد و خودکار روشن می‌شود.",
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
                await self._activate_group(
                    chat_id, sender_id, str(message.get("message_id") or ""),
                    str(message.get("sender_name") or message.get("first_name") or sender_id),
                )
            return
        if command in {"/help", "/commands", "/about"}:
            await self.send_message(
                chat_id,
                "🦊 FOXY AI در روبیکا\n"
                "فرمان‌های روزمره را هم می‌توانی بدون اسلش و با عبارت فارسی بفرستی؛ مثل «راهنما»، «جستجو فناوری» و «چالش راهنما».\n"
                "گفتگو: فاکسی متن یا /ask متن\n"
                "چالش روز: /challenge، پاسخ: /challenge جواب پاسخ، جدول: /challenge رتبه\n"
                "دستورات: /help ، /status ، /ask ، /search ، /research ، /download ، /dua ، /quran ، /ayah ، /surahs ، /randomayah\n"
                "قرآن: /quran نام سوره برای خواندن صفحه‌ای؛ /ayah 2:255 برای یک آیه؛ «دعا کن» برای آیهٔ تصادفی و «دعای آرامش» برای آیهٔ موضوعی.\n"
                "مدیریت: /admin یا /grouphelp\n"
                "حافظه شخصی: /remember، /memory، /forget، /clearhistory\n"
                "بخش یادگرفتن فاکسی: https://foxy-ai-arzd.onrender.com/soroush-login",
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
            await self.send_message(chat_id, get_joke(args, chat_id), str(message.get("message_id") or ""))
            return
        if command == "/download":
            await self._download_replied_file(chat_id, message, sender_id)
            return
        if command in {
            "/admin", "/grouphelp", "/warn", "/warnings", "/clearwarns",
            "/ban", "/kick", "/unban", "/mute", "/unmute", "/del",
            "/pin", "/unpin", "/lock", "/unlock", "/locktype", "/unlocktype",
            "/locklist", "/linkwarn", "/antilink", "/antispam", "/antirepeat",
            "/badwords", "/setrules", "/clearrules", "/rules", "/welcome",
            "/setwelcome", "/report", "/announce", "/modlog", "/groupstats",
            "/groupinfo", "/invite", "/date", "/time",
            "/poll", "/vote", "/pollresults", "/pollclose", "/profile", "/rank",
            "/special", "/unspecial", "/exempt", "/unexempt",
            "/ownertransfer", "/acceptowner", "/setnickname", "/setoriginal",
            "/removenickname", "/removeoriginal", "/nickname", "/original",
            "/story", "/dialogue", "/fact", "/fortune", "/bio", "/currency",
            "/gold", "/stocks", "/prayer", "/fontfa", "/fonten", "/saady", "/hadith",
            "/suggest", "/suggestions", "/approve", "/reject",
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
