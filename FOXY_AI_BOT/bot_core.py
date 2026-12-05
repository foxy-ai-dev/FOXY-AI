import json
import logging
import random
import re
import secrets
import time
from datetime import datetime, timezone

import httpx
from collections import defaultdict, deque
from typing import Any

from attapy import Robot, Button
from ai_service import answer as ai_answer
from jokes import get_joke
from search_service import search as web_search
from settings import BOT_TOKEN, OWNER_IDS, MODERATOR_IDS, WARNING_LIMIT, ANTISPAM_WINDOW_SECONDS, ANTISPAM_MAX_MESSAGES, is_moderator
from mini_game import (
    new_game as new_foxy_game,
    start_group_number_game, start_group_word_game, answer_group_game, has_active_group_game,
)
from challenge_game import handle_challenge, handle_challenge_answer, has_pending_challenge
from persian_commands import resolve_persian_command
from response_router import route_message
from community_features import (
    create_group_poll, vote_group_poll, show_group_poll, close_group_poll,
    submit_group_idea, owner_ideas_text, mark_idea_done, member_profile,
)
from storage import (
    init_db, add_memory, get_memories, clear_memories, clear_history,
    get_group_settings, set_group_setting, add_warning, get_warnings,
    clear_warnings, log_action, get_modlog, increment_group_messages,
    get_owner_id, claim_first_owner, set_training_prompt, get_training_prompt,
    add_shared_knowledge, get_shared_knowledge, delete_shared_knowledge,
    suggest_knowledge, get_knowledge_suggestions, approve_knowledge_suggestion,
    reject_knowledge_suggestion, get_storage_backend, check_storage_connection,
    get_access_status, request_access, get_pending_access_users,
    approve_access_user, auto_approve_access_user, reject_access_user, revoke_access_user,
    record_group_user_message, get_group_user_stats, get_top_group_users, get_group_message_count, transfer_owner,
    claim_group_install, is_group_manager, set_group_admin,
)

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN تنظیم نشده است. آن را در Environment Variables قرار بده.")

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("foxy_ai")
init_db()
logger.info("FOXY AI storage backend: %s", get_storage_backend())
bot = Robot(BOT_TOKEN, timeout=45)

_recent: dict[tuple[str, int], deque[float]] = defaultdict(deque)
_recent_texts: dict[tuple[str, int], deque[tuple[float, str]]] = defaultdict(deque)
_LINK_RE = re.compile(r"(?:https?://|www\.|splus\.ir/|rubika\.ir/|t\.me/)", re.IGNORECASE)
_ALLOWED_LINKS = {"splus.ir", "www.splus.ir"}

UPDATE_CHANNELS = (
    ("📢 کانال اصلی FOXY AI", "https://splus.ir/FOXY_AI"),
    ("💬 فضای گفت‌وگوی FOXY AI", "https://splus.ir/FOXYAI_Chat"),
)
UPDATE_CHANNELS_TEXT = (
    "🔒 عضویت اجباری FOXY AI\n\n"
    "برای استفاده از امکانات ربات، باید در هر دو فضای رسمی زیر عضو باشی:\n"
    "۱) کانال اصلی FOXY AI\n"
    "۲) فضای گفت‌وگوی FOXY AI\n\n"
    "بعد از عضویت در هر دو فضا، دکمهٔ «بررسی عضویت من» را بزن. FOXY عضویتت را به‌صورت خودکار بررسی می‌کند.\n"
    "فقط پس از تأیید واقعی هر دو عضویت، دسترسی فعال می‌شود.\n\n"
    "از همراهی‌ات ممنونیم! 🦊"
)
UPDATE_CHANNELS_KEYBOARD = Button.inline_markup([
    [Button.inline(UPDATE_CHANNELS[0][0], url=UPDATE_CHANNELS[0][1])],
    [Button.inline(UPDATE_CHANNELS[1][0], url=UPDATE_CHANNELS[1][1])],
    [Button.inline("✅ بررسی عضویت من", callback_data="access:verify")],
])
MAIN_MENU_KEYBOARD = Button.keyboard_markup([
    [Button.keyboard("راهنما"), Button.keyboard("کانال‌ها")],
    [Button.keyboard("بررسی عضویت"), Button.keyboard("بازی فاکسی"), Button.keyboard("چالش")],
    [Button.keyboard("پرسش از فاکسی"), Button.keyboard("جستجو")],
    [Button.keyboard("پژوهش"), Button.keyboard("شوخی")],
    [Button.keyboard("شناسه من"), Button.keyboard("یادداشت‌ها")],
], resize_keyboard=True, one_time_keyboard=False, input_field_placeholder="یک گزینه را انتخاب کن")

_FOXY_GAME_SESSIONS: dict[tuple[str, int], dict] = {}




async def _soroush_api_call(client: httpx.AsyncClient, method: str, **payload):
    """Call one Soroush Plus Bot API method without logging token-bearing URLs."""
    url = f"https://api.splus.ir/bot{BOT_TOKEN}/{method}"
    response = await client.post(url, json=payload)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("ok") is False or "result" not in data:
        raise RuntimeError(f"SOROUSH_{method.upper()}_FAILED")
    return data["result"]


async def _get_missing_required_channels(user_id: int) -> list[str]:
    """Return required spaces the user has not joined; raise on unverifiable API errors."""
    missing: list[str] = []
    timeout = httpx.Timeout(15.0, connect=7.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        for label, public_url in UPDATE_CHANNELS:
            handle = public_url.rstrip("/").rsplit("/", 1)[-1]
            if not handle:
                raise RuntimeError("SOROUSH_CHAT_HANDLE_MISSING")

            chat = await _soroush_api_call(client, "getChat", chat_id=f"@{handle}")
            if not isinstance(chat, dict):
                raise RuntimeError("SOROUSH_GETCHAT_INVALID_RESPONSE")
            chat_id = chat.get("id")
            if chat_id is None:
                raise RuntimeError("SOROUSH_GETCHAT_MISSING_ID")

            member = await _soroush_api_call(
                client,
                "getChatMember",
                chat_id=chat_id,
                user_id=int(user_id),
            )
            if not isinstance(member, dict):
                raise RuntimeError("SOROUSH_GETCHATMEMBER_INVALID_RESPONSE")

            raw_status = member.get("status", "")
            status = str(getattr(raw_status, "value", raw_status)).casefold().split(".")[-1]
            member_flag = member.get("is_member")
            if member_flag is False:
                missing.append(label)
                continue
            if member_flag is True or status in {"member", "administrator", "creator"}:
                continue
            missing.append(label)

    return missing


def _uid(message: Any) -> int | None:
    user = getattr(message, "from_user", None)
    uid = getattr(user, "id", None) if user else None
    try:
        return int(uid) if uid is not None else None
    except (TypeError, ValueError):
        return None


def _chat_id(message: Any) -> str:
    chat = getattr(message, "chat", None)
    return str(getattr(chat, "id", ""))


def _is_group(message: Any) -> bool:
    chat = getattr(message, "chat", None)
    raw_type = getattr(chat, "type", "")
    chat_type = getattr(raw_type, "value", raw_type)
    return str(chat_type).lower() in {"group", "supergroup"}


async def _reply_group_ai(message: Any, prompt: str, chat_id: str, user_id: int) -> None:
    if not prompt:
        return
    route, prepared = route_message(prompt)
    if route == "ignore":
        return
    if route == "ready" and prepared:
        await message.reply(prepared)
        logger.info("Soroush fast reply selected: mode=prepared")
        return
    started_at = time.monotonic()
    status_message = None
    try:
        status_message = await message.reply("🤔 پیام رسید؛ دارم پاسخ را آماده می‌کنم...")
    except Exception as exc:
        logger.warning("Could not send group thinking status: %r", exc)
    try:
        answer_text = await ai_answer(chat_id, user_id, prompt, group_mode=True)
    except RuntimeError as exc:
        if str(exc) == "AI_NOT_CONFIGURED":
            answer_text = "قابلیت هوش مصنوعی هنوز تنظیم نشده است. مدیر باید AI_API_KEY و AI_MODEL را در تنظیمات سرور وارد کند."
        else:
            logger.warning("Group AI error: %s", exc)
            answer_text = "ارتباط با سرویس هوش مصنوعی برقرار نشد. کمی بعد دوباره امتحان کن."
    except Exception as exc:
        logger.exception("Unexpected group AI error: %r", exc)
        answer_text = "⚠️ پردازش پیام کامل نشد. لطفاً دوباره تلاش کن."

    answer_text = (answer_text or "پاسخی برای نمایش وجود ندارد.")[:3800]
    if status_message is not None:
        try:
            finish_mode = await _finish_thinking_message(message, status_message, answer_text)
            if finish_mode == "edited":
                logger.info(
                    "Soroush group AI response delivered: mode=edited elapsed_seconds=%.2f",
                    time.monotonic() - started_at,
                )
                return
        except Exception as exc:
            logger.warning("Could not update group thinking status: %r", exc)
    try:
        await message.reply(answer_text)
        logger.info(
            "Soroush group AI response delivered: mode=new_message elapsed_seconds=%.2f",
            time.monotonic() - started_at,
        )
    except Exception as exc:
        logger.exception("Could not send final group AI reply: %r", exc)


def _args(message: Any) -> str:
    return str(getattr(message, "command_args", "") or "").strip()


def _is_private(message: Any) -> bool:
    chat = getattr(message, "chat", None)
    chat_type = getattr(chat, "type", "")
    chat_type = getattr(chat_type, "value", chat_type)
    return str(chat_type).lower() in {"private", "user"}


def _is_owner(user_id: int | None) -> bool:
    if user_id is None:
        return False
    current_owner = get_owner_id()
    if current_owner is not None:
        return int(user_id) == int(current_owner)
    return int(user_id) in OWNER_IDS


def _is_moderator(user_id: int | None) -> bool:
    return _is_owner(user_id) or (user_id is not None and is_moderator(user_id))


# Group-local permissions are stored separately from real Soroush roles.
_PENDING_OWNER_TRANSFERS: dict[str, tuple[int, int, float]] = {}
_LOCK_LABELS = {
    "text": "متن", "id": "آیدی", "link": "لینک", "sticker": "استیکر",
    "voice": "ویس", "video": "ویدیو", "audio": "آهنگ", "photo": "عکس",
    "animation": "گیف", "document": "فایل", "english": "کلمات انگلیسی",
    "reply": "ریپلای", "forward": "فوروارد", "emoji": "ایموجی", "code": "کد",
    "bad_words": "فحش و واژه‌های فیلترشده", "poll": "نظرسنجی",
    "number": "عدد", "phone": "شماره موبایل", "hashtag": "هشتگ", "all": "کل گروه",
}
_LOCK_ALIASES = {
    "متن": "text", "ایدی": "id", "آیدی": "id", "شناسه": "id",
    "لینک": "link", "استیکر": "sticker", "ویس": "voice",
    "ویدیو": "video", "فیلم": "video", "آهنگ": "audio", "موزیک": "audio",
    "عکس": "photo", "تصویر": "photo", "گیف": "animation", "فایل": "document",
    "کلمات انگلیسی": "english", "انگلیسی": "english", "ریپلای": "reply",
    "پاسخ": "reply", "فوروارد": "forward", "ایموجی": "emoji", "کد": "code",
    "فحش": "bad_words", "فحاشی": "bad_words", "نظرسنجی": "poll",
    "عدد": "number", "شماره موبایل": "phone", "شماره": "phone",
    "هشتگ": "hashtag", "گروه": "all", "کل گروه": "all",
}


def _load_json_setting(settings: dict, key: str, expected_type):
    raw = settings.get(key, "")
    try:
        value = json.loads(raw) if isinstance(raw, str) and raw else raw
    except (TypeError, ValueError):
        value = None
    return value if isinstance(value, expected_type) else expected_type()


def _save_json_setting(chat_id: str, key: str, value) -> None:
    set_group_setting(chat_id, key, json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _group_user_list(settings: dict, key: str) -> set[int]:
    values = _load_json_setting(settings, key, list)
    result: set[int] = set()
    for value in values:
        try:
            result.add(int(value))
        except (TypeError, ValueError):
            continue
    return result


def _group_user_map(settings: dict, key: str) -> dict[str, str]:
    values = _load_json_setting(settings, key, dict)
    return {str(k): str(v) for k, v in values.items() if str(v).strip()}


def _is_group_special(chat_id: str, user_id: int | None) -> bool:
    if user_id is None:
        return False
    try:
        return int(user_id) in _group_user_list(get_group_settings(chat_id), "special_users")
    except Exception:
        logger.exception("Could not read group special users")
        return False


def _is_group_privileged(chat_id: str, user_id: int | None) -> bool:
    return _is_moderator(user_id) or _is_group_special(chat_id, user_id) or is_group_manager(chat_id, user_id)


def _is_group_exempt(chat_id: str, user_id: int | None) -> bool:
    if user_id is None:
        return False
    try:
        return int(user_id) in _group_user_list(get_group_settings(chat_id), "exempt_users")
    except Exception:
        logger.exception("Could not read group exempt users")
        return False


def _message_payload(message: Any) -> dict:
    try:
        raw = message.to_dict()
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _present_message_field(message: Any, raw: dict, *names: str) -> bool:
    for name in names:
        value = getattr(message, name, None)
        if value is None:
            value = raw.get(name)
        if value not in (None, False, "", [], {}):
            return True
    return False


def _group_message_lock_reason(message: Any, settings: dict, text: str) -> str | None:
    """Return one enabled soft-lock category matched by this Soroush message."""
    locks = set(str(x) for x in _load_json_setting(settings, "locked_types", list))
    if not locks:
        return None
    raw = _message_payload(message)
    if "all" in locks:
        return "all"

    checks = [
        ("photo", ("photo",)),
        ("video", ("video",)),
        ("audio", ("audio",)),
        ("voice", ("voice",)),
        ("sticker", ("sticker",)),
        ("animation", ("animation", "gif")),
        ("document", ("document", "file")),
        ("poll", ("poll",)),
    ]
    for key, fields in checks:
        if key in locks and _present_message_field(message, raw, *fields):
            return key

    if "reply" in locks and getattr(message, "reply_to_message", None):
        return "reply"
    if "forward" in locks and any(
        _present_message_field(message, raw, field)
        for field in ("forward_from", "forward_from_chat", "forward_origin", "forward_sender_name")
    ):
        return "forward"

    content = text or str(getattr(message, "caption", "") or "")
    if not content:
        return None
    if "text" in locks:
        return "text"
    if "link" in locks and _LINK_RE.search(content):
        return "link"
    if "id" in locks and re.search(r"(?<!\w)@[A-Za-z0-9_]{3,}|(?:آیدی|ایدی|شناسه)\s*[:：]?\s*\d{5,}", content, re.I):
        return "id"
    if "english" in locks and re.search(r"[A-Za-z]{2,}", content):
        return "english"
    if "code" in locks and (chr(96) * 3 in content or re.search(r"(?m)^\s{4,}\S", content)):
        return "code"
    if "emoji" in locks and re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", content):
        return "emoji"
    if "phone" in locks and re.search(r"(?<!\d)(?:\+98|0098|0)9\d{9}(?!\d)", content):
        return "phone"
    if "number" in locks and re.search(r"\d", content):
        return "number"
    if "hashtag" in locks and re.search(r"(?<!\w)#\w+", content):
        return "hashtag"
    if "bad_words" in locks:
        words = [x.casefold() for x in str(settings.get("bad_words", "")).splitlines() if x.strip()]
        if any(word in content.casefold() for word in words):
            return "bad_words"
    return None


async def _enforce_soroush_group_filters(message: Any, settings: dict, text: str) -> bool:
    """Delete a message when a configured soft lock/filter matches; never claim native bans."""
    user_id = _uid(message)
    chat_id = _chat_id(message)
    if user_id is None or _is_group_privileged(chat_id, user_id) or _is_group_exempt(chat_id, user_id):
        return False

    soft_muted = _group_user_list(settings, "soft_muted_users")
    if user_id in soft_muted:
        reason = "سکوت داخلی"
    else:
        reason = _group_message_lock_reason(message, settings, text)

    if reason is None and (settings.get("antilink") or settings.get("link_warn")) and _LINK_RE.search(text or ""):
        reason = "link"

    if reason is None and settings.get("antispam"):
        key = (chat_id, user_id)
        now = time.monotonic()
        window = _recent[key]
        while window and now - window[0] > ANTISPAM_WINDOW_SECONDS:
            window.popleft()
        window.append(now)
        if len(window) > ANTISPAM_MAX_MESSAGES:
            reason = "spam"
            window.clear()

    if reason is None and settings.get("antirepeat") and text:
        key = (chat_id, user_id)
        now = time.monotonic()
        repeated = _recent_texts[key]
        while repeated and now - repeated[0][0] > 45:
            repeated.popleft()
        normalized = " ".join(text.casefold().split())
        if any(old_text == normalized for _, old_text in repeated):
            reason = "repeat"
        else:
            repeated.append((now, normalized))
            while len(repeated) > 6:
                repeated.popleft()

    if reason is None:
        bad_words = [x.casefold() for x in str(settings.get("bad_words", "")).splitlines() if x.strip()]
        if text and any(word in text.casefold() for word in bad_words):
            reason = "bad_words"

    if reason is None:
        return False

    try:
        await message.delete()
    except Exception as exc:
        logger.warning(
            "Soroush soft moderation could not delete message: category=%s error_type=%s",
            reason, type(exc).__name__,
        )
        return True

    if reason == "link" and bool(settings.get("link_warn")):
        try:
            count = add_warning(chat_id, user_id)
            await bot.send_message(chat_id, f"⚠️ پیام حاوی لینک حذف شد؛ اخطار ثبت شد ({count}/{WARNING_LIMIT}).")
        except Exception:
            logger.exception("Could not record warning for locked link")
    elif reason == "spam":
        try:
            await bot.send_message(chat_id, "⏳ لطفاً پیام‌ها را با فاصله ارسال کن.")
        except Exception:
            pass
    elif reason == "all":
        try:
            await bot.send_message(chat_id, "🔒 ارسال پیام برای کاربران عادی موقتاً قفل شده است.")
        except Exception:
            pass

    try:
        log_action(chat_id, None, user_id, f"soft-lock:{reason}", "پیام بر اساس تنظیمات مدیریت حذف شد")
    except Exception:
        logger.exception("Could not log Soroush soft moderation action")
    return True


def _message_ids(source_message: Any, sent_message: Any) -> tuple[str, int | None]:
    """Return the chat/message identifiers for the bot's temporary status message."""
    chat_id = getattr(sent_message, "chat_id", None)
    if chat_id is None:
        sent_chat = getattr(sent_message, "chat", None)
        chat_id = getattr(sent_chat, "id", None) if sent_chat else None
    if chat_id is None:
        chat_id = getattr(source_message, "chat_id", None)
    if chat_id is None:
        source_chat = getattr(source_message, "chat", None)
        chat_id = getattr(source_chat, "id", None) if source_chat else None

    message_id = getattr(sent_message, "id", None)
    if message_id is None:
        message_id = getattr(sent_message, "message_id", None)
    if message_id is None and isinstance(sent_message, dict):
        message_id = sent_message.get("message_id", sent_message.get("id"))
    if message_id is None:
        to_dict = getattr(sent_message, "to_dict", None)
        if callable(to_dict):
            try:
                raw = to_dict()
                if isinstance(raw, dict):
                    message_id = raw.get("message_id", raw.get("id"))
            except Exception as exc:
                logger.warning("Could not read temporary message identifiers: %r", exc)

    try:
        message_id = int(message_id) if message_id is not None else None
    except (TypeError, ValueError):
        message_id = None
    return str(chat_id or ""), message_id


async def _finish_thinking_message(source_message: Any, sent_message: Any, final_text: str) -> str:
    """Remove the temporary status. If deletion is rejected, edit it into the final answer.

    This is deliberately limited to the message returned by our own reply() call.
    The user's original message is never modified or deleted.
    """
    if sent_message is None:
        logger.warning("Thinking message was not returned by message.reply()")
        return "failed"

    chat_id, message_id = _message_ids(source_message, sent_message)
    logger.info(
        "Finishing temporary status message (chat_id_available=%s, message_id=%s)",
        bool(chat_id), message_id,
    )

    # First try the documented Bot API deleteMessage endpoint.
    if chat_id and message_id is not None:
        try:
            result = await bot.delete_message(chat_id, message_id)
            if result is not False and not (isinstance(result, dict) and result.get("ok") is False):
                logger.info("Temporary thinking message deleted through deleteMessage")
                return "deleted"
            logger.warning("deleteMessage returned an unsuccessful result: %r", result)
        except Exception as exc:
            logger.warning("deleteMessage failed for temporary message %s: %r", message_id, exc)
    else:
        logger.warning(
            "Cannot call deleteMessage: chat_id_available=%s, message_id=%r",
            bool(chat_id), message_id,
        )

    # Try the Message object's documented delete() method as a compatibility fallback.
    delete_method = getattr(sent_message, "delete", None)
    if callable(delete_method):
        try:
            result = await delete_method()
            if result is not False and not (isinstance(result, dict) and result.get("ok") is False):
                logger.info("Temporary thinking message deleted through Message.delete()")
                return "deleted"
            logger.warning("Message.delete() returned an unsuccessful result: %r", result)
        except Exception as exc:
            logger.warning("Message.delete() failed for temporary message %s: %r", message_id, exc)

    # Some Soroush Plus deployments may reject deletion of a bot message in a chat.
    # Editing it removes the visible 'thinking' text without leaving an extra bubble.
    edit_method = getattr(sent_message, "edit_text", None)
    if callable(edit_method):
        try:
            result = await edit_method(final_text)
            if result is not False and not (isinstance(result, dict) and result.get("ok") is False):
                logger.info("Temporary thinking message replaced with final answer via Message.edit_text()")
                return "edited"
            logger.warning("Message.edit_text() returned an unsuccessful result: %r", result)
        except Exception as exc:
            logger.warning("Message.edit_text() fallback failed: %r", exc)

    if chat_id and message_id is not None:
        try:
            result = await bot.edit_message_text(final_text, chat_id=chat_id, message_id=message_id)
            if result is not False and not (isinstance(result, dict) and result.get("ok") is False):
                logger.info("Temporary thinking message replaced through editMessageText")
                return "edited"
            logger.warning("editMessageText returned an unsuccessful result: %r", result)
        except Exception as exc:
            logger.warning("editMessageText fallback failed for message %s: %r", message_id, exc)

    logger.error(
        "Could not delete or replace temporary thinking message (chat_id_available=%s, message_id=%r). "
        "The caller will send the final answer separately.",
        bool(chat_id), message_id,
    )
    return "failed"


async def _need_owner(message: Any) -> bool:
    if not _is_owner(_uid(message)):
        await message.reply("این دستور فقط برای مالک اصلی FOXY AI فعال است.")
        return False
    return True


async def _need_mod(message: Any) -> bool:
    if not _is_group(message):
        await message.reply("این دستور فقط داخل گروه قابل استفاده است.")
        return False
    if not _is_group_privileged(_chat_id(message), _uid(message)):
        await message.reply("این دستور فقط برای مدیران مجاز یا کاربران ویژهٔ گروه فعال است.")
        return False
    return True


def _target_id(message: Any) -> int | None:
    target = getattr(message, "reply_to_message", None)
    user = getattr(target, "from_user", None) if target else None
    target_id = getattr(user, "id", None) if user else None
    try:
        return int(target_id) if target_id is not None else None
    except (TypeError, ValueError):
        return None


def _target_name(message: Any) -> str:
    target = getattr(message, "reply_to_message", None)
    user = getattr(target, "from_user", None) if target else None
    return getattr(user, "full_name", "کاربر") if user else "کاربر"


@bot.on_message(commands=["start"])
async def start(message):
    user_id = _uid(message)
    if user_id is None:
        await message.reply("شناسه کاربر دریافت نشد؛ لطفاً دوباره تلاش کن.")
        return
    if not _is_private(message):
        await message.reply("برای راه‌اندازی اولیه، ربات را در گفتگوی خصوصی باز کن و گزینهٔ «شروع» را بزن.")
        return

    # First private-chat /start claims the owner slot atomically. Keep the bot
    # private until the real owner has completed this first start.
    claim_first_owner(user_id, OWNER_IDS)
    owner_now = get_owner_id()
    if owner_now == user_id:
        text = (
            "سلام مدیر! 🦊\n\n"
            "تو مالک اصلی FOXY AI هستی. از منوی فارسی می‌توانی پنل مالک را باز کنی.\n"
            "در پنل مالک، تنظیم دستورالعمل، آموزش دانش، بررسی پیشنهادها و مدیریت دسترسی‌ها را انجام بده.\n"
            "برای راهنما، گزینهٔ «راهنما» را بزن."
        )
    else:
        text = (
            "سلام! من 🦊 FOXY AI هستم.\n\n"
            "می‌تونم گفتگو کنم، شوخی بگم، در وب جست‌وجو کنم و در گروه‌ها به مدیران کمک کنم.\n"
            "برای استفاده از امکانات ربات، ابتدا در کانال اصلی و فضای گفت‌وگوی FOXY AI عضو شو. "
            "بعد از عضویت، دکمهٔ «بررسی عضویت من» را در کارت لینک‌ها بزن تا FOXY هر دو فضا را بررسی کند.\n"
            "برای گفتگو، «پرسش از فاکسی» را انتخاب کن؛ برای دیدن لینک‌ها، گزینهٔ «کانال‌ها» را بزن.\n\n"
            "پیشنهاد آموزشی را هم می‌توانی با گزینهٔ «پیشنهاد دانش» ثبت کنی."
        )
    await message.reply(
        f"{text}\n\nنسخه تلگرام FOXY AI: https://t.me/foxyai_1bot\n\n{UPDATE_CHANNELS_TEXT}",
        reply_markup=UPDATE_CHANNELS_KEYBOARD,
    )
    await message.reply("🎛 منوی فارسی FOXY؛ بدون نیاز به دستورهای اسلش:", reply_markup=MAIN_MENU_KEYBOARD)


@bot.on_message(commands=["channels", "updates"])
async def channels_command(message):
    await message.reply(UPDATE_CHANNELS_TEXT, reply_markup=UPDATE_CHANNELS_KEYBOARD)
    await message.reply("از منوی فارسی هم می‌توانی بقیه قابلیت‌ها را اجرا کنی:", reply_markup=MAIN_MENU_KEYBOARD)


@bot.on_message(commands=["telegram"])
async def telegram_link(message):
    await message.reply("🦊 نسخه تلگرام FOXY AI: https://t.me/foxyai_1bot")


@bot.on_message(commands=["verify"])
async def verify_access(message):
    """Check membership in both required spaces using the same flow as the inline button."""
    if not _is_private(message):
        await message.reply("بررسی عضویت را در گفتگوی خصوصی FOXY انجام بده.")
        return
    user_id = _uid(message)
    if user_id is None:
        await message.reply("شناسه کاربری دریافت نشد؛ دوباره تلاش کن.")
        return
    result, approved = await _verify_membership_user(user_id)
    await message.reply(
        result,
        reply_markup=MAIN_MENU_KEYBOARD if approved else UPDATE_CHANNELS_KEYBOARD,
    )





async def _verify_membership_user(user_id: int) -> tuple[str, bool]:
    """Check both required Soroush spaces; never approve on API uncertainty."""
    if _is_owner(user_id):
        return "✅ دسترسی مالک همیشه فعال است.", True

    try:
        missing = await _get_missing_required_channels(user_id)
    except Exception as exc:
        logger.warning(
            "Automatic Soroush membership verification unavailable: error_type=%s",
            type(exc).__name__,
        )
        return (
            "⚠️ سرویس بررسی عضویت فعلاً پاسخ قابل‌اعتماد نداد؛ دسترسی تغییر نکرد. "
            "چند لحظه بعد دوباره امتحان کن.",
            False,
        )

    current_status = get_access_status(user_id)
    if not missing:
        if current_status != "approved":
            auto_approve_access_user(user_id)
            return "✅ عضویتت در هر دو فضای رسمی تأیید شد و دسترسی FOXY AI فعال شد. خوش آمدی! 🦊", True
        return "✅ عضویتت در هر دو فضا تأیید شد؛ دسترسی FOXY AI فعال است. 🦊", True

    if current_status == "approved":
        revoke_access_user(user_id)
    request_access(user_id)
    missing_text = "\n".join(f"• {name}" for name in missing)
    return (
        "❌ هنوز عضویتت در همهٔ فضاهای موردنیاز تأیید نشده است.\n\n"
        f"فضاهای باقی‌مانده:\n{missing_text}\n\n"
        "از دکمه‌های بالای پیام وارد فضاها شو و پس از عضویت در هر دو، دوباره «بررسی عضویت من» را بزن.",
        False,
    )


@bot.on_callback_query(data="access:verify")
async def verify_access_callback(callback):
    user = getattr(callback, "from_user", None)
    user_id = getattr(user, "id", None) if user else None
    if user_id is None:
        await callback.answer("شناسه کاربری دریافت نشد.", show_alert=True)
        return
    await callback.answer("در حال بررسی عضویت در هر دو فضای رسمی…")
    result, approved = await _verify_membership_user(int(user_id))
    try:
        await bot.send_message(
            int(user_id),
            result,
            reply_markup=MAIN_MENU_KEYBOARD if approved else UPDATE_CHANNELS_KEYBOARD,
        )
    except Exception as exc:
        logger.warning("Could not send Soroush verification result to user: %s", type(exc).__name__)
        try:
            await callback.answer("نتیجه آماده شد، اما ارسال پیام خصوصی ممکن نشد. ربات را در گفتگوی خصوصی باز کن.", show_alert=True)
        except Exception:
            pass


@bot.on_message(commands=["accesspending"])
async def access_pending(message):
    if not await _need_owner(message):
        return
    items = get_pending_access_users(50)
    if not items:
        await message.reply("درخواست عضویت در انتظار بررسی وجود ندارد.")
        return
    lines = ["📥 درخواست‌های عضویت اجباری در انتظار بررسی:"]
    for item in items:
        lines.append(
            f"\nشناسه: {item['user_id']} | زمان: {item['requested_at']}\n"
            f"/accessapprove {item['user_id']} — تأیید پس از بررسی کانال اصلی و فضای گفت‌وگو\n"
            f"/accessdeny {item['user_id']} — رد درخواست"
        )
    await message.reply("\n".join(lines)[:3800])


@bot.on_message(commands=["accessapprove"])
async def access_approve(message):
    if not await _need_owner(message):
        return
    raw = _args(message)
    if not raw.isdigit():
        await message.reply("برای تأیید عضویت بنویس: تأیید عضویت شناسه کاربر")
        return
    target_id = int(raw)
    approve_access_user(target_id, _uid(message))
    try:
        await bot.send_message(target_id, "✅ دسترسی FOXY AI برای شما فعال شد. خوش آمدی! 🦊")
    except Exception as exc:
        logger.info("Could not send access approval notice to %s: %r", target_id, exc)
    await message.reply(f"✅ دسترسی کاربر {target_id} فعال شد.")


@bot.on_message(commands=["accessdeny"])
async def access_deny(message):
    if not await _need_owner(message):
        return
    raw = _args(message)
    if not raw.isdigit():
        await message.reply("برای رد درخواست بنویس: رد عضویت شناسه کاربر")
        return
    ok = reject_access_user(int(raw))
    await message.reply("درخواست رد شد." if ok else "درخواست در انتظار بررسی برای این شناسه پیدا نشد.")


@bot.on_message(commands=["accessrevoke"])
async def access_revoke(message):
    if not await _need_owner(message):
        return
    raw = _args(message)
    if not raw.isdigit():
        await message.reply("برای لغو دسترسی بنویس: لغو دسترسی شناسه کاربر")
        return
    ok = revoke_access_user(int(raw))
    await message.reply("دسترسی کاربر لغو شد." if ok else "دسترسی فعال برای این شناسه پیدا نشد.")


@bot.on_message(commands=["myid"])
async def myid(message):
    user_id = _uid(message)
    if user_id is None:
        await message.reply("شناسه کاربری دریافت نشد.")
    else:
        owner_note = "شما مالک اصلی ربات هستی." if _is_owner(user_id) else "مالک اصلی ربات قبلاً انتخاب شده است."
        await message.reply(f"شناسه عددی شما: `{user_id}`\n{owner_note}\nاین شناسه را عمومی منتشر نکن.")


@bot.on_message(commands=["help", "commands"])
async def help_command(message):
    await message.reply(
        "🦊 راهنمای FOXY AI\n\n"
        "عمومی:\n"
        "🎛 منوی فارسی FOXY\n\n"
        "🎮 بازی فاکسی — بازی سه‌مرحله‌ای معما\n"
        "🧩 چالش روز — معمای گروهی، پاسخ و جدول امتیازها\n"
        "📊 نظرسنجی: /poll سؤال | گزینه اول | گزینه دوم\n"
        "👤 پروفایل: /profile یا با ریپلای /profile\n"
        "💡 پیشنهاد قابلیت: /idea متن پیشنهاد\n"
        "پرسش از فاکسی — گفتگوی هوشمند\n"
        "جستجو — جست‌وجوی وب\n"
        "پژوهش — جست‌وجو و خلاصه‌سازی\n"
        "شوخی — دریافت یک شوخی\n"
        "کانال‌ها — لینک‌های رسمی\n"
        "بررسی عضویت — بررسی خودکار هر دو فضای رسمی\n"
        "شناسه من — نمایش شناسه کاربری\n"
        "یادداشت‌ها — نمایش یادداشت‌های شخصی\n"
        "ذخیره یادداشت متن — ذخیره یادداشت\n"
        "فراموشی — پاک‌کردن یادداشت‌ها\n"
        "پاک کردن تاریخچه — پاک‌کردن تاریخچه گفتگو\n\n"
        "سرگرمی: داستان، دیالوگ، دانستنی، فال سرگرمی، بیو، چالش، فونت فارسی/انگلیسی، سعدی و حدیث\n"
        "اطلاعات عمومی: ارز، ارز طلا، بورس و اوقات شرعی + نام شهر\n\n"
        "در گروه: از پنل مدیریت استفاده کن. قفل‌های رسانه‌ای، سکوت و قفل کل گروه در سروش «نرم» هستند؛ ربات پیام را پس از دریافت حذف می‌کند و مجوز واقعی گروه را تغییر نمی‌دهد.\n"
        "دستورهای قدیمی برای سازگاری در کد باقی مانده‌اند، اما استفادهٔ روزمره به اسلش نیاز ندارد."
    )


@bot.on_message(commands=["about"])
async def about(message):
    await message.reply(
        "🦊 FOXY AI | دستیار هوشمند سروش‌پلاس\n"
        "گفتگو، جست‌وجوی وب، شوخی، حافظه اختیاری و ابزارهای مدیریت گروه.\n\n"
        "حافظه شخصی با /remember و دانش مشترک با تأیید مالک ذخیره می‌شود. "
        "این ربات وزن‌های مدل را دوباره آموزش نمی‌دهد؛ از دستورالعمل و دانش تأییدشده برای بهتر پاسخ‌دادن استفاده می‌کند."
    )


@bot.on_message(commands=["dbstatus"])
async def db_status(message):
    if not await _need_owner(message):
        return
    try:
        check_storage_connection()
        backend = get_storage_backend()
        if backend == "postgresql":
            await message.reply("✅ پایگاه داده PostgreSQL متصل است. حافظه، آموزش‌ها، تاریخچه و تنظیمات در دیتابیس خارجی ذخیره می‌شوند و با Deploy مجدد Render پاک نمی‌شوند.")
        else:
            await message.reply("⚠️ پایگاه داده فعلی SQLite محلی است. روی Render Free فایل‌های محلی با Deploy یا restart پاک می‌شوند. برای ماندگاری، DATABASE_URL را به یک PostgreSQL خارجی وصل کن.")
    except Exception as exc:
        logger.warning("Database health check failed: %r", exc)
        await message.reply("❌ اتصال پایگاه داده برقرار نشد. مقدار DATABASE_URL و دسترسی دیتابیس را در Environment بررسی کن.")


@bot.on_message(commands=["joke"])
async def joke(message):
    await message.reply(get_joke())


@bot.on_message(commands=["poll"])
async def poll_command(message):
    if not await _need_mod(message):
        return
    sender = getattr(message, "from_user", None)
    name = getattr(sender, "full_name", None) or getattr(sender, "username", None) or str(_uid(message))
    await message.reply(create_group_poll(_chat_id(message), str(_uid(message)), name, _args(message)))


@bot.on_message(commands=["vote"])
async def vote_command(message):
    if not _is_group(message):
        await message.reply("رأی‌گیری فقط داخل گروه فعال است.")
        return
    await message.reply(vote_group_poll(_chat_id(message), str(_uid(message)), _args(message)))


@bot.on_message(commands=["pollresults"])
async def poll_results_command(message):
    await message.reply(show_group_poll(_chat_id(message)))


@bot.on_message(commands=["pollclose"])
async def poll_close_command(message):
    if not await _need_mod(message):
        return
    await message.reply(close_group_poll(_chat_id(message)))


@bot.on_message(commands=["profile"])
async def profile_command(message):
    if not _is_group(message):
        await message.reply("پروفایل فعالیت در گروه قابل نمایش است.")
        return
    target_id = _target_id(message) or _uid(message)
    if target_id is None:
        await message.reply("شناسه کاربر دریافت نشد.")
        return
    reply_target = _target_id(message)
    name = _target_name(message) if reply_target else (
        getattr(getattr(message, "from_user", None), "full_name", None) or str(target_id)
    )
    await message.reply(member_profile(_chat_id(message), target_id, name, platform_user_id=target_id))


@bot.on_message(commands=["idea"])
async def idea_command(message):
    user_id = _uid(message)
    if user_id is None:
        await message.reply("شناسه کاربر دریافت نشد.")
        return
    sender = getattr(message, "from_user", None)
    name = getattr(sender, "full_name", None) or getattr(sender, "username", None) or str(user_id)
    await message.reply(submit_group_idea(_chat_id(message), str(user_id), name, _args(message)))


@bot.on_message(commands=["ideas"])
async def ideas_command(message):
    if not await _need_owner(message):
        return
    await message.reply(owner_ideas_text())


@bot.on_message(commands=["ideadone"])
async def idea_done_command(message):
    if not await _need_owner(message):
        return
    await message.reply(mark_idea_done(_args(message)))


@bot.on_message(commands=["challenge"])
async def challenge_command(message):
    user_id = _uid(message)
    if user_id is None:
        await message.reply("شناسه کاربر دریافت نشد.")
        return
    sender = getattr(message, "from_user", None)
    display_name = (
        getattr(sender, "full_name", None)
        or getattr(sender, "first_name", None)
        or getattr(sender, "username", None)
        or str(user_id)
    )
    reply = handle_challenge(_chat_id(message), str(user_id), str(display_name), _args(message))
    await message.reply(reply)


@bot.on_message(commands=["ask", "ai"])
async def ask(message):
    prompt = _args(message)
    if not prompt:
        await message.reply("مثال: پرسش از فاکسی چرا آسمان آبی است؟")
        return
    user_id = _uid(message)
    if user_id is None:
        await message.reply("شناسه کاربر دریافت نشد.")
        return
    thinking_message = await message.reply("🤔 در حال فکر کردن...")
    final_text = None
    try:
        result = await ai_answer(_chat_id(message), user_id, prompt, group_mode=_is_group(message))
        final_text = result[:3800]
    except RuntimeError as exc:
        if str(exc) == "AI_NOT_CONFIGURED":
            final_text = "قابلیت AI هنوز فعال نشده است. مدیر باید AI_API_KEY و AI_MODEL را در تنظیمات سرور وارد کند."
        else:
            logger.warning("AI error: %s", exc)
            final_text = "ارتباط با سرویس هوش مصنوعی برقرار نشد. کمی بعد دوباره امتحان کن."
    except Exception as exc:
        logger.exception("Unexpected AI error: %r", exc)
        final_text = "⚠️ پردازش این پیام کامل نشد. لطفاً پرسشت رو کوتاه‌تر و دوباره ارسال کن."
    finally:
        finish_mode = await _finish_thinking_message(message, thinking_message, final_text or "")

    # If the status was deleted, send the answer as a new message. If editing
    # succeeded, the answer is already visible in the former status bubble.
    if final_text and finish_mode != "edited":
        await message.reply(final_text)


@bot.on_message(commands=["search"])
async def search_command(message):
    query = _args(message)
    if not query:
        await message.reply("مثال: جستجو جدیدترین اخبار فناوری")
        return
    await message.reply("🔎 دارم در وب جست‌وجو می‌کنم...")
    try:
        results = await web_search(query)
        if not results:
            await message.reply("نتیجه‌ای پیدا نکردم. عبارت دیگری امتحان کن.")
            return
        lines = [f"نتایج جست‌وجو برای: {query}"]
        for i, item in enumerate(results, 1):
            lines.append(f"\n{i}. {item['title']}\n{item['body']}\n{item['url']}")
        await message.reply("\n".join(lines)[:3900])
    except Exception as exc:
        logger.warning("Search error: %r", exc)
        await message.reply("جست‌وجوی وب فعلاً در دسترس نیست. کمی بعد دوباره تلاش کن.")


@bot.on_message(commands=["research"])
async def research_command(message):
    query = _args(message)
    user_id = _uid(message)
    if not query or user_id is None:
        await message.reply("مثال: پژوهش تازه‌ترین قابلیت‌های پایتون")
        return
    await message.reply("🔎 در وب می‌گردم و نتایج را خلاصه می‌کنم...")
    try:
        results = await web_search(query)
        if not results:
            await message.reply("نتیجه‌ای پیدا نکردم؛ عبارت دیگری امتحان کن.")
            return
        source_text = "\n".join(
            f"عنوان: {item['title']}\nخلاصه: {item['body']}\nپیوند: {item['url']}"
            for item in results
        )
        response = await ai_answer(
            _chat_id(message), user_id,
            "با توجه به نتایج جست‌وجوی زیر، یک خلاصهٔ فارسی دقیق تهیه کن. تاریخ/قطعیت را حدس نزن و در پایان منابع را با لینک بیاور. پرسش: " + query,
            search_context=source_text,
            group_mode=_is_group(message),
        )
        await message.reply(response[:3800])
    except RuntimeError as exc:
        if str(exc) == "AI_NOT_CONFIGURED":
            await message.reply("برای خلاصه‌سازی هوشمند، AI_API_KEY و AI_MODEL را تنظیم کن؛ فعلاً گزینهٔ «جستجو» را انتخاب کن.")
        else:
            logger.warning("Research AI error: %s", exc)
            await message.reply("نتونستم خلاصه تحقیق رو آماده کنم؛ می‌توانی نتایج خام را با گزینهٔ «جستجو» ببینی.")
    except Exception as exc:
        logger.warning("Research search error: %r", exc)
        await message.reply("جست‌وجو ناموفق بود؛ بعداً دوباره امتحان کن.")


@bot.on_message(commands=["remember"])
async def remember(message):
    user_id = _uid(message)
    note = _args(message)
    if user_id is None or not note:
        await message.reply("مثال: ذخیره یادداشت من به بازی‌سازی علاقه دارم")
        return
    if len(note) > 500:
        await message.reply("یادداشت خیلی طولانی است؛ حداکثر ۵۰۰ نویسه.")
        return
    add_memory(user_id, note)
    await message.reply("یادداشت فقط برای همین حساب ذخیره شد. برای دیدنش گزینهٔ «یادداشت‌ها» و برای پاک‌کردنش گزینهٔ «فراموشی» را بزن. اطلاعات حساس ذخیره نکن.")


@bot.on_message(commands=["memory"])
async def memory(message):
    user_id = _uid(message)
    if user_id is None:
        return
    items = get_memories(user_id)
    if not items:
        await message.reply("هنوز یادداشتی ذخیره نکرده‌ای.")
        return
    await message.reply("🧠 یادداشت‌های ذخیره‌شده:\n" + "\n".join(f"{i}. {item}" for i, item in enumerate(items, 1)))


@bot.on_message(commands=["forget"])
async def forget(message):
    user_id = _uid(message)
    if user_id is not None:
        clear_memories(user_id)
        await message.reply("یادداشت‌های ذخیره‌شده پاک شدند. ✅")


@bot.on_message(commands=["clearhistory"])
async def clearhistory(message):
    user_id = _uid(message)
    if user_id is not None:
        clear_history(_chat_id(message), user_id)
        await message.reply("تاریخچه کوتاه گفتگو پاک شد. ✅")


@bot.on_message(commands=["ownerpanel"])
async def owner_panel(message):
    if not await _need_owner(message):
        return
    suggestions = get_knowledge_suggestions(50)
    knowledge = get_shared_knowledge(50)
    await message.reply(
        "🦊 پنل مالک FOXY AI\n\n"
        f"مالک اصلی: {get_owner_id()}\n"
        f"دانش تأییدشده: {len(knowledge)} مورد\n"
        f"پیشنهادهای در انتظار: {len(suggestions)} مورد\n\n"
        "تنظیم دستورالعمل متن — تعیین شیوه پاسخ‌گویی\n"
        "نمایش دستورالعمل — دیدن دستورالعمل فعلی\n"
        "آموزش متن — افزودن دانش مشترک\n"
        "دانش — فهرست دانش مشترک\n"
        "حذف دانش شناسه — حذف یک مورد دانش\n"
        "پیشنهادها — بررسی پیشنهاد کاربران\n"
        "تأیید پیشنهاد شناسه — تأیید پیشنهاد\n"
        "رد پیشنهاد شناسه — رد پیشنهاد\n\n"
        "پیشنهاد کاربران خودکار وارد دانش مشترک نمی‌شود؛ فقط موارد بررسی‌شده و تأییدشده ذخیره می‌شوند.\n"
        "وضعیت پایگاه داده — بررسی ذخیره‌سازی\n"
        "درخواست‌های عضویت — مشاهده درخواست‌ها\n"
        "تأیید عضویت شناسه، رد عضویت شناسه یا لغو دسترسی شناسه — مدیریت دسترسی کاربران\n"
        "انتقال مالکیت — داخل گروه، روی پیام حساب مقصد ریپلای کن و گزینهٔ انتقال مالکیت را بزن؛ مقصد باید آن را تأیید کند."
    )


@bot.on_message(commands=["teachprompt"])
async def teach_prompt(message):
    if not await _need_owner(message):
        return
    prompt = _args(message)
    if not prompt:
        await message.reply("مثال: تنظیم دستورالعمل همیشه فارسی روان و کوتاه جواب بده؛ هنگام نامطمئن بودن، عدم قطعیت را بگو.")
        return
    if len(prompt) > 2500:
        await message.reply("متن آموزشی خیلی طولانی است؛ حداکثر ۲۵۰۰ نویسه.")
        return
    set_training_prompt(prompt)
    await message.reply("✅ دستورالعمل آموزشی مالک ذخیره شد و از گفتگوی بعدی در پاسخ‌های AI اعمال می‌شود. این دستورالعمل نمی‌تواند قوانین ایمنی یا محرمانگی را لغو کند.")


@bot.on_message(commands=["showprompt"])
async def show_training_prompt(message):
    if not await _need_owner(message):
        return
    prompt = get_training_prompt()
    await message.reply("📘 دستورالعمل آموزشی فعلی:\n" + (prompt or "هنوز تنظیم نشده است."))


@bot.on_message(commands=["teach"])
async def teach(message):
    if not await _need_owner(message):
        return
    content = _args(message)
    if not content:
        await message.reply("مثال: آموزش نام رسمی سازنده ربات FOXY AI است.")
        return
    if len(content) > 1200:
        await message.reply("هر مورد دانش حداکثر ۱۲۰۰ نویسه باشد.")
        return
    item_id = add_shared_knowledge(content, _uid(message))
    await message.reply(f"✅ این مورد به دانش مشترک اضافه شد. شناسه: {item_id}")


@bot.on_message(commands=["knowledge"])
async def knowledge(message):
    if not await _need_owner(message):
        return
    items = get_shared_knowledge(30)
    if not items:
        await message.reply("هنوز دانش مشترکی ثبت نشده است. با گزینهٔ «آموزش» متن آن را اضافه کن.")
        return
    lines = ["🧠 دانش مشترک تأییدشده:"]
    lines.extend(f"{item['id']}. {item['content']}" for item in items)
    await message.reply("\n\n".join(lines)[:3800])


@bot.on_message(commands=["unlearn"])
async def unlearn(message):
    if not await _need_owner(message):
        return
    raw = _args(message)
    if not raw.isdigit():
        await message.reply("برای حذف دانش بنویس: حذف دانش شناسه")
        return
    ok = delete_shared_knowledge(int(raw))
    await message.reply("مورد دانش حذف شد. ✅" if ok else "چنین شناسه‌ای پیدا نشد.")


@bot.on_message(commands=["suggest"])
async def suggest(message):
    user_id = _uid(message)
    content = _args(message)
    if user_id is None or not content:
        await message.reply("مثال: پیشنهاد دانش واژه X در این گروه به معنی Y استفاده می‌شود.")
        return
    if len(content) > 1200:
        await message.reply("پیشنهاد حداکثر ۱۲۰۰ نویسه باشد.")
        return
    item_id = suggest_knowledge(content, user_id)
    await message.reply(f"پیشنهادت برای بررسی مالک ثبت شد. شناسه: {item_id}\nتا زمان تأیید، وارد دانش مشترک ربات نمی‌شود.")


@bot.on_message(commands=["suggestions"])
async def suggestions(message):
    if not await _need_owner(message):
        return
    items = get_knowledge_suggestions(30)
    if not items:
        await message.reply("پیشنهاد در انتظاری وجود ندارد.")
        return
    lines = ["📥 پیشنهادهای کاربران:"]
    for item in items:
        lines.append(f"\nشناسه: {item['id']} | فرستنده: {item['suggested_by']}\n{item['content']}\n/approve {item['id']} یا /reject {item['id']}")
    await message.reply("\n".join(lines)[:3800])


@bot.on_message(commands=["approve"])
async def approve_suggestion(message):
    if not await _need_owner(message):
        return
    raw = _args(message)
    if not raw.isdigit():
        await message.reply("برای تأیید پیشنهاد بنویس: تأیید پیشنهاد شناسه")
        return
    ok = approve_knowledge_suggestion(int(raw), _uid(message))
    await message.reply("✅ پیشنهاد تأیید و به دانش مشترک اضافه شد." if ok else "پیشنهاد پیدا نشد یا قبلاً بررسی شده است.")


@bot.on_message(commands=["reject"])
async def reject_suggestion(message):
    if not await _need_owner(message):
        return
    raw = _args(message)
    if not raw.isdigit():
        await message.reply("برای رد پیشنهاد بنویس: رد پیشنهاد شناسه")
        return
    ok = reject_knowledge_suggestion(int(raw))
    await message.reply("پیشنهاد رد و حذف شد." if ok else "پیشنهاد پیدا نشد یا قبلاً بررسی شده است.")


@bot.on_message(commands=["admin", "grouphelp"])
async def admin_panel(message):
    if not await _need_mod(message):
        return
    await message.reply(
        "🛡 پنل مدیریت گروه FOXY AI\n\n"
        "نقش‌ها (با ریپلای): ویژه، حذف ویژه، معاف، حذف معاف\n"
        "انتقال مالکیت — فقط مالک فعلی؛ کاربر مقصد باید دکمهٔ تأیید را بزند\n"
        "سکوت و حذف سکوت — سکوت داخلی FOXY، نه سکوت واقعی پیام‌رسان\n"
        "تنظیم لقب متن / تنظیم اصل متن — اطلاعات محلی همین گروه\n"
        "حذف لقب / حذف اصل — پاک‌کردن اطلاعات محلی کاربر\n"
        "سخنگو روشن / سخنگو خاموش — فعال یا غیرفعال‌کردن پاسخ هوشمند گروه\n"
        "ادمین کردن / حذف ادمین — با ریپلای؛ فقط مالک اصلی همین گروه می‌تواند مدیرهای FOXY را تعیین کند\n"
        "نصب — اولین فرستنده، مالک FOXY در همان گروه می‌شود\n"
        "بازی حدس عدد / بازی کلمات — بازی‌های گروهی جدید\n"
        "اخطار لینک روشن / اخطار لینک خاموش — اخطار خودکار برای لینک‌های حذف‌شده\n\n"
        "قفل محتوا (نرم): متن، آیدی، لینک، استیکر، ویس، ویدیو، آهنگ، عکس، گیف، فایل، کلمات انگلیسی، ریپلای، فوروارد، ایموجی، کد، فحش، نظرسنجی، عدد، شماره موبایل، هشتگ و گروه\n"
        "مثال: «لینک قفل»، «لینک باز»، «گروه قفل»، «گروه باز»، «لیست قفل»\n"
        "بن لینک قفل / بن لینک باز — حذف پیام‌های لینک‌دار\n\n"
        "با ریپلای: اخطار، تعداد اخطار، پاک کردن اخطارها، حذف پیام، سنجاق پیام، برداشتن سنجاق، گزارش، ویژه، معاف، سکوت\n"
        "تنظیم قوانین متن / حذف قوانین / قوانین\n"
        "اطلاعیه متن / گزارش مدیریت / آمار گپ / آمارم\n\n"
        "محدودیت سروش‌پلاس: این‌ها قفل نرم‌اند؛ Bot API فعلی متد مستندی برای بن، سکوت واقعی، ارتقای مقام یا قفل مجوزهای خود گروه ندارد. حذف و سنجاق پیام به مجوز کافی ربات نیاز دارد. «ویرایش قفل» هم از مسیر آپدیت فعلی قابل‌اعمال نیست."
    )


@bot.on_message(commands=["antilink"])
async def antilink(message):
    if not await _need_mod(message):
        return
    value = _args(message).lower()
    if value not in {"on", "off"}:
        await message.reply("بنویس: ضدلینک روشن یا ضدلینک خاموش")
        return
    chat_id = _chat_id(message)
    set_group_setting(chat_id, "antilink", 1 if value == "on" else 0)
    log_action(chat_id, _uid(message), None, "antilink", value)
    await message.reply("ضدلینک روشن شد ✅" if value == "on" else "ضدلینک خاموش شد.")


@bot.on_message(commands=["antispam"])
async def antispam(message):
    if not await _need_mod(message):
        return
    value = _args(message).lower()
    if value not in {"on", "off"}:
        await message.reply("بنویس: ضداسپم روشن یا ضداسپم خاموش")
        return
    chat_id = _chat_id(message)
    set_group_setting(chat_id, "antispam", 1 if value == "on" else 0)
    log_action(chat_id, _uid(message), None, "antispam", value)
    await message.reply("ضداسپم روشن شد ✅" if value == "on" else "ضداسپم خاموش شد.")


@bot.on_message(commands=["antirepeat"])
async def antirepeat(message):
    if not await _need_mod(message):
        return
    value = _args(message).lower()
    if value not in {"on", "off"}:
        await message.reply("بنویس: ضدتکرار روشن یا ضدتکرار خاموش")
        return
    set_group_setting(_chat_id(message), "antirepeat", 1 if value == "on" else 0)
    log_action(_chat_id(message), _uid(message), None, "antirepeat", value)
    await message.reply("ضدتکرار روشن شد ✅" if value == "on" else "ضدتکرار خاموش شد.")


@bot.on_message(commands=["badwords"])
async def badwords(message):
    if not await _need_mod(message):
        return
    parts = _args(message).split(maxsplit=1)
    action = parts[0].lower() if parts else "list"
    value = parts[1].strip() if len(parts) > 1 else ""
    chat_id = _chat_id(message)
    settings = get_group_settings(chat_id)
    words = [x.strip() for x in str(settings.get("bad_words", "")).splitlines() if x.strip()]
    if action == "list":
        await message.reply("📋 واژه‌های فیلترشده:\n" + ("\n".join(f"• {x}" for x in words) or "فهرست خالی است."))
        return
    if action == "clear":
        words = []
    elif action == "add" and value:
        if len(value) > 60:
            await message.reply("هر عبارت باید حداکثر ۶۰ نویسه باشد.")
            return
        if value.casefold() not in {x.casefold() for x in words}:
            words.append(value)
    elif action == "remove" and value:
        words = [x for x in words if x.casefold() != value.casefold()]
    else:
        await message.reply("برای فیلتر واژه بنویس: فیلتر واژه اضافه عبارت، فیلتر واژه حذف عبارت، فیلتر واژه نمایش یا فیلتر واژه پاک")
        return
    set_group_setting(chat_id, "bad_words", "\n".join(words[:40]))
    log_action(chat_id, _uid(message), None, "badwords", action)
    await message.reply("✅ فهرست فیلتر به‌روزرسانی شد.")


@bot.on_message(commands=["report"])
async def report_message(message):
    if not _is_group(message):
        await message.reply("گزارش را داخل گروه و با ریپلای به پیام موردنظر بفرست.")
        return
    target = getattr(message, "reply_to_message", None)
    if not target:
        await message.reply("برای گزارش، روی پیام موردنظر ریپلای کن و بعد «گزارش» را بفرست.")
        return
    reporter_id = _uid(message)
    target_id = _target_id(message)
    reason = _args(message)[:300] or "بدون توضیح"
    report_text = (
        "🚨 گزارش گروه FOXY AI\n"
        f"گروه: {getattr(getattr(message, 'chat', None), 'title', 'گروه')} ({_chat_id(message)})\n"
        f"گزارش‌دهنده: {reporter_id}\n"
        f"کاربر گزارش‌شده: {target_id}\n"
        f"دلیل: {reason}\n"
        f"متن پیام: {(getattr(target, 'text', '') or getattr(target, 'caption', '') or '[پیام غیرمتنی]')[:700]}"
    )
    log_action(_chat_id(message), reporter_id, target_id, "report", reason)
    delivered = 0
    for admin_id in sorted(OWNER_IDS | MODERATOR_IDS):
        try:
            await bot.send_message(admin_id, report_text[:3500])
            delivered += 1
        except Exception as exc:
            logger.info("Could not deliver group report to configured admin: %s", type(exc).__name__)
    await message.reply("✅ گزارش ثبت شد و برای مدیران ارسال شد." if delivered else "✅ گزارش ثبت شد؛ فعلاً پیام‌رسانی خصوصی به مدیران ممکن نشد.")


@bot.on_message(commands=["announce"])
async def announce(message):
    if not await _need_mod(message):
        return
    text = _args(message)
    if not text:
        await message.reply("مثال: اطلاعیه جلسه امروز ساعت ۸ برگزار می‌شود.")
        return
    await bot.send_message(_chat_id(message), "📢 اطلاعیه مدیران\n\n" + text[:2500])
    log_action(_chat_id(message), _uid(message), None, "announce", text[:300])


@bot.on_message(commands=["setrules"])
async def setrules(message):
    if not await _need_mod(message):
        return
    rules = _args(message)
    if not rules:
        await message.reply("مثال: تنظیم قوانین احترام به اعضا الزامی است.")
        return
    set_group_setting(_chat_id(message), "rules", rules[:1500])
    log_action(_chat_id(message), _uid(message), None, "setrules", "قوانین تغییر کرد")
    await message.reply("قوانین گروه ذخیره شد. ✅")


@bot.on_message(commands=["rules"])
async def rules(message):
    rules_text = get_group_settings(_chat_id(message)).get("rules", "")
    await message.reply("📜 قوانین گروه:\n" + (rules_text or "هنوز قانونی ثبت نشده است."))


@bot.on_message(commands=["warn"])
async def warn(message):
    if not await _need_mod(message):
        return
    target_id = _target_id(message)
    if target_id is None:
        await message.reply("برای اخطار، روی پیام کاربر ریپلای کن و «اخطار» را بفرست.")
        return
    if _is_owner(target_id):
        await message.reply("برای حساب مالک ربات اخطار ثبت نمی‌شود.")
        return
    chat_id = _chat_id(message)
    count = add_warning(chat_id, target_id)
    log_action(chat_id, _uid(message), target_id, "warn", f"count={count}")
    suffix = "\nتعداد اخطار به حد تعیین‌شده رسید؛ مدیران گروه باید بررسی کنند." if count >= WARNING_LIMIT else ""
    await message.reply(f"⚠️ برای {_target_name(message)} اخطار ثبت شد. تعداد: {count}/{WARNING_LIMIT}{suffix}")


@bot.on_message(commands=["warnings"])
async def warnings(message):
    if not await _need_mod(message):
        return
    target_id = _target_id(message)
    if target_id is None:
        await message.reply("برای مشاهده اخطارها روی پیام کاربر ریپلای کن.")
        return
    await message.reply(f"تعداد اخطارهای {_target_name(message)}: {get_warnings(_chat_id(message), target_id)}")


@bot.on_message(commands=["clearwarns"])
async def clearwarns(message):
    if not await _need_mod(message):
        return
    target_id = _target_id(message)
    if target_id is None:
        await message.reply("برای پاک‌کردن اخطارها روی پیام کاربر ریپلای کن.")
        return
    clear_warnings(_chat_id(message), target_id)
    log_action(_chat_id(message), _uid(message), target_id, "clearwarns", "اخطارها پاک شد")
    await message.reply("اخطارهای این کاربر پاک شد. ✅")


@bot.on_message(commands=["del"])
async def delete_replied(message):
    if not await _need_mod(message):
        return
    target = getattr(message, "reply_to_message", None)
    if not target:
        await message.reply("برای حذف، روی پیام موردنظر ریپلای کن و «حذف پیام» را بفرست.")
        return
    try:
        await target.delete()
        try:
            await message.delete()
        except Exception:
            pass
        log_action(_chat_id(message), _uid(message), _target_id(message), "delete", "پیام حذف شد")
    except Exception as exc:
        logger.warning("Delete failed: %r", exc)
        await message.reply("حذف پیام انجام نشد. دسترسی مدیریت پیام را برای ربات فعال کن.")


@bot.on_message(commands=["pin"])
async def pin_replied(message):
    if not await _need_mod(message):
        return
    target = getattr(message, "reply_to_message", None)
    if not target:
        await message.reply("برای سنجاق‌کردن، روی پیام موردنظر ریپلای کن و «سنجاق پیام» را بفرست.")
        return
    try:
        await target.pin()
        log_action(_chat_id(message), _uid(message), _target_id(message), "pin", "پیام سنجاق شد")
        await message.reply("پیام سنجاق شد. 📌")
    except Exception as exc:
        logger.warning("Pin failed: %r", exc)
        await message.reply("سنجاق‌کردن ممکن نشد؛ دسترسی ربات را بررسی کن.")


@bot.on_message(commands=["unpin"])
async def unpin_replied(message):
    if not await _need_mod(message):
        return
    target = getattr(message, "reply_to_message", None)
    if not target:
        await message.reply("برای برداشتن سنجاق، روی پیام ریپلای کن و «برداشتن سنجاق» را بفرست.")
        return
    try:
        await target.unpin()
        log_action(_chat_id(message), _uid(message), _target_id(message), "unpin", "سنجاق برداشته شد")
        await message.reply("سنجاق پیام برداشته شد.")
    except Exception as exc:
        logger.warning("Unpin failed: %r", exc)
        await message.reply("برداشتن سنجاق ممکن نشد؛ دسترسی ربات را بررسی کن.")


@bot.on_message(commands=["modlog"])
async def modlog(message):
    if not await _need_mod(message):
        return
    entries = get_modlog(_chat_id(message))
    if not entries:
        await message.reply("هنوز اقدامی ثبت نشده است.")
        return
    lines = ["🧾 آخرین اقدامات مدیریتی:"]
    for item in entries:
        lines.append(f"• {item['action']} | مدیر: {item['actor_id']} | هدف: {item['target_id']} | {item['created_at']}")
    await message.reply("\n".join(lines)[:3800])


@bot.on_message(commands=["groupstats"])
async def groupstats(message):
    if not await _need_mod(message):
        return
    count = increment_group_messages(_chat_id(message))
    settings = get_group_settings(_chat_id(message))
    await message.reply(
        f"📊 وضعیت گروه\nتعداد پیام‌های دیده‌شده: {count}\n"
        f"ضدلینک: {'روشن' if settings['antilink'] else 'خاموش'}\n"
        f"ضداسپم: {'روشن' if settings['antispam'] else 'خاموش'}"
    )


@bot.on_message(commands=["status"])
async def status(message):
    try:
        me = await bot.get_me()
        name = me.get("first_name", "FOXY AI") if isinstance(me, dict) else "FOXY AI"
        await message.reply(f"🟢 FOXY AI فعال است.\nBot: {name}\nAI: {'فعال' if __import__('settings').AI_API_KEY and __import__('settings').AI_MODEL else 'نیازمند تنظیم کلید'}")
    except Exception:
        await message.reply("ربات در حال اجراست، اما بررسی API با خطا روبه‌رو شد.")




def _foxy_game_key(chat_id: str, user_id: int) -> tuple[str, int]:
    return (str(chat_id), int(user_id))


def _foxy_game_markup(user_id: int, round_index: int, question: dict):
    options = question["options"]
    return Button.inline_markup([
        [
            Button.inline(options[index], f"foxyquiz:answer:{user_id}:{round_index}:{index}")
            for index in range(2)
        ],
        [
            Button.inline(options[index], f"foxyquiz:answer:{user_id}:{round_index}:{index}")
            for index in range(2, 4)
        ],
    ])


async def _start_foxy_game(message, user_id: int | None = None):
    user_id = int(user_id if user_id is not None else (_uid(message) or 0))
    if user_id <= 0:
        await message.reply("شناسه کاربری دریافت نشد.")
        return
    game = new_foxy_game()
    key = _foxy_game_key(_chat_id(message), user_id)
    _FOXY_GAME_SESSIONS[key] = game
    question = game["questions"][0]
    await message.reply(
        "🎮 چالش سه‌مرحله‌ای فاکسی\n"
        "سه معما، هرکدام چهار گزینه. برای هر پاسخ درست یک امتیاز می‌گیری.\n\n"
        f"مرحلهٔ ۱ از ۳\n{question['question']}",
        reply_markup=_foxy_game_markup(user_id, 0, question),
    )


@bot.on_message(commands=["game", "minigame"])
async def foxy_game_command(message):
    await _start_foxy_game(message)


@bot.on_callback_query(data="foxyquiz:*")
async def foxy_game_callback(callback):
    user = getattr(callback, "from_user", None)
    user_id = int(getattr(user, "id", 0) or 0)
    message = getattr(callback, "message", None)
    if user_id <= 0 or message is None:
        await callback.answer("اطلاعات بازی کامل نیست.", show_alert=True)
        return

    parts = str(getattr(callback, "data", "") or "").split(":")
    if len(parts) < 3 or parts[0] != "foxyquiz":
        await callback.answer("این دکمه معتبر نیست.", show_alert=True)
        return

    if parts[1] == "restart":
        if int(parts[2]) != user_id:
            await callback.answer("این بازی برای شخص دیگری ساخته شده است.", show_alert=True)
            return
        await callback.answer("بازی تازه شروع شد!")
        await _start_foxy_game(message, user_id)
        return

    if len(parts) != 5 or parts[1] != "answer":
        await callback.answer("این مرحله معتبر نیست.", show_alert=True)
        return

    try:
        owner_id, round_index, choice = map(int, parts[2:])
    except ValueError:
        await callback.answer("اطلاعات این مرحله معتبر نیست.", show_alert=True)
        return
    if owner_id != user_id:
        await callback.answer("این بازی برای شخص دیگری است؛ از منوی فارسی بازی خودت را شروع کن.", show_alert=True)
        return

    key = _foxy_game_key(str(getattr(getattr(message, "chat", None), "id", "")), user_id)
    game = _FOXY_GAME_SESSIONS.get(key)
    if not game or int(game.get("round", -1)) != round_index:
        await callback.answer("این مرحله تمام شده یا منقضی شده است. یک بازی تازه شروع کن.", show_alert=True)
        return

    question = game["questions"][round_index]
    if choice not in range(len(question["options"])):
        await callback.answer("گزینه معتبر نیست.", show_alert=True)
        return

    correct = choice == int(question["answer"])
    if correct:
        game["score"] += 1
    explanation = question["explanation"]
    game["round"] += 1
    await callback.answer("✅ درست بود!" if correct else "پاسخ درست را ببین!")

    if game["round"] >= 3:
        score = int(game["score"])
        _FOXY_GAME_SESSIONS.pop(key, None)
        if score == 3:
            grade = "🏆 نابغهٔ فاکسی!"
        elif score == 2:
            grade = "🌟 عالی بود!"
        elif score == 1:
            grade = "🦊 خوب شروع کردی!"
        else:
            grade = "💡 دفعهٔ بعد بهتر می‌زنی!"
        restart = Button.inline_markup([[
            Button.inline("🔁 بازی دوباره", f"foxyquiz:restart:{user_id}")
        ]])
        await message.edit_text(
            f"{'✅ آفرین!' if correct else '❌ این یکی درست نبود.'} {explanation}\n\n"
            f"🏁 پایان چالش! امتیاز تو: {score} از ۳\n{grade}",
            reply_markup=restart,
        )
        return

    next_index = int(game["round"])
    next_question = game["questions"][next_index]
    await message.edit_text(
        f"{'✅ درست بود!' if correct else '❌ درستش این بود.'} {explanation}\n\n"
        f"مرحلهٔ {next_index + 1} از ۳\n{next_question['question']}",
        reply_markup=_foxy_game_markup(user_id, next_index, next_question),
    )




class _LocalizedMessageProxy:
    """Expose the original message while supplying command arguments for Persian menu aliases."""
    def __init__(self, message, command_args: str = ""):
        self._message = message
        self.command_args = command_args

    def __getattr__(self, name):
        return getattr(self._message, name)


def _normalize_menu_text(value: str) -> str:
    value = str(value or "").replace("ي", "ی").replace("ك", "ک").replace("‌", " ")
    value = re.sub(r"\s+", " ", value).strip().casefold()
    return value


async def _set_user_group_flag(message: Any, setting_key: str, enabled: bool, success_text: str) -> None:
    if not await _need_mod(message):
        return
    target_id = _target_id(message)
    if target_id is None:
        await message.reply("برای این کار روی پیام کاربر موردنظر پاسخ بده.")
        return
    settings = get_group_settings(_chat_id(message))
    values = _group_user_list(settings, setting_key)
    if enabled:
        values.add(target_id)
    else:
        values.discard(target_id)
    _save_json_setting(_chat_id(message), setting_key, sorted(values))
    log_action(_chat_id(message), _uid(message), target_id, setting_key, "enabled" if enabled else "disabled")
    await message.reply(success_text)


async def add_special_user(message):
    if not _is_group(message) or not _is_owner(_uid(message)):
        await message.reply("فقط مالک اصلی FOXY می‌تواند کاربر ویژه تعیین کند.")
        return
    await _set_user_group_flag(message, "special_users", True, "⭐ کاربر به فهرست ویژهٔ همین گروه اضافه شد.")


async def remove_special_user(message):
    if not _is_group(message) or not _is_owner(_uid(message)):
        await message.reply("فقط مالک اصلی FOXY می‌تواند دسترسی ویژه را حذف کند.")
        return
    await _set_user_group_flag(message, "special_users", False, "دسترسی ویژهٔ کاربر در این گروه حذف شد.")


async def add_exempt_user(message):
    await _set_user_group_flag(message, "exempt_users", True, "✅ کاربر از فیلترهای ضداسپم، ضدلینک و قفل‌های نرم این گروه معاف شد.")


async def remove_exempt_user(message):
    await _set_user_group_flag(message, "exempt_users", False, "معافیت کاربر از فیلترهای این گروه برداشته شد.")


async def soft_mute_user(message):
    await _set_user_group_flag(message, "soft_muted_users", True, "🔇 سکوت داخلی برای کاربر ثبت شد؛ پیام‌های بعدی او توسط FOXY حذف می‌شوند، مشروط به مجوز حذف پیام.")


async def soft_unmute_user(message):
    await _set_user_group_flag(message, "soft_muted_users", False, "🔊 سکوت داخلی کاربر برداشته شد.")


async def _set_group_profile_value(message, key: str, value: str, label: str) -> None:
    if not await _need_mod(message):
        return
    target_id = _target_id(message)
    if target_id is None:
        await message.reply("برای تنظیم این مورد، روی پیام کاربر ریپلای کن.")
        return
    if not value.strip() or len(value) > 80:
        await message.reply("متن باید بین ۱ تا ۸۰ نویسه باشد.")
        return
    settings = get_group_settings(_chat_id(message))
    mapping = _group_user_map(settings, key)
    mapping[str(target_id)] = value.strip()
    _save_json_setting(_chat_id(message), key, mapping)
    log_action(_chat_id(message), _uid(message), target_id, key, "updated")
    await message.reply(f"✅ {label} کاربر در همین گروه ثبت شد.")


async def set_group_nickname(message):
    await _set_group_profile_value(message, "nicknames", _args(message), "لقب")


async def set_group_original(message):
    await _set_group_profile_value(message, "originals", _args(message), "اصل")


async def _remove_group_profile_value(message, key: str, label: str) -> None:
    if not await _need_mod(message):
        return
    target_id = _target_id(message)
    if target_id is None:
        await message.reply("برای حذف این مورد، روی پیام کاربر ریپلای کن.")
        return
    settings = get_group_settings(_chat_id(message))
    mapping = _group_user_map(settings, key)
    mapping.pop(str(target_id), None)
    _save_json_setting(_chat_id(message), key, mapping)
    log_action(_chat_id(message), _uid(message), target_id, key, "removed")
    await message.reply(f"✅ {label} کاربر از پروفایل گروه حذف شد.")


async def remove_group_nickname(message):
    await _remove_group_profile_value(message, "nicknames", "لقب")


async def remove_group_original(message):
    await _remove_group_profile_value(message, "originals", "اصل")


async def show_group_profile(message, key: str, label: str) -> None:
    user_id = _target_id(message) or _uid(message)
    if user_id is None:
        return
    settings = get_group_settings(_chat_id(message))
    value = _group_user_map(settings, key).get(str(user_id))
    await message.reply(f"{label}: {value}" if value else f"برای این کاربر هنوز {label} در این گروه ثبت نشده است.")


async def group_rank(message) -> None:
    user_id = _uid(message)
    if user_id is None:
        return
    chat_id = _chat_id(message)
    settings = get_group_settings(chat_id)
    if _is_owner(user_id):
        rank = "👑 مالک اصلی FOXY"
    elif is_moderator(user_id):
        rank = "🛡 مدیر مورداعتماد FOXY"
    elif _is_group_special(chat_id, user_id):
        rank = "⭐ کاربر ویژهٔ همین گروه"
    elif _is_group_exempt(chat_id, user_id):
        rank = "🟢 کاربر معاف از فیلترهای همین گروه"
    else:
        rank = "👤 کاربر عادی"
    profile = _group_user_map(settings, "nicknames").get(str(user_id))
    await message.reply(
        "🏅 مقام شما در FOXY برای این گروه:\n"
        f"{rank}"
        + (f"\nلقب گروهی: {profile}" if profile else "")
        + "\nاین مقام، نقش داخلی FOXY است و رتبهٔ رسمی حساب شما در پیام‌رسان را تغییر نمی‌دهد."
    )


async def group_stats_person(message) -> None:
    user_id = _target_id(message) or _uid(message)
    if user_id is None:
        return
    chat_id = _chat_id(message)
    stats = get_group_user_stats(chat_id, user_id)
    if not stats:
        await message.reply("هنوز آماری برای این کاربر در این گروه ثبت نشده است.")
        return
    warnings_count = get_warnings(chat_id, user_id)
    settings = get_group_settings(chat_id)
    nickname = _group_user_map(settings, "nicknames").get(str(user_id), "ثبت نشده")
    await message.reply(
        "📊 آمار کاربر در این گروه\n"
        f"شناسه: {user_id}\n"
        f"تعداد پیام‌های ثبت‌شده: {stats['message_count']}\n"
        f"اخطارها: {warnings_count}/{WARNING_LIMIT}\n"
        f"لقب گروهی: {nickname}\n"
        f"اولین پیام ثبت‌شده: {stats['first_seen']}"
    )


async def group_stats_top(message) -> None:
    if not _is_group(message):
        await message.reply("این آمار فقط داخل گروه قابل مشاهده است.")
        return
    chat_id = _chat_id(message)
    settings = get_group_settings(chat_id)
    total = get_group_message_count(chat_id)
    top = get_top_group_users(chat_id, 5)
    lines = ["📊 آمار گروه FOXY", f"تعداد پیام‌های دریافت‌شده توسط FOXY: {total}", "کاربران فعال:"]
    lines.extend(
        f"{index}. شناسه {row['user_id']} — {row['message_count']} پیام"
        for index, row in enumerate(top, 1)
    )
    if not top:
        lines.append("هنوز آمار کاربری ثبت نشده است.")
    locked = _load_json_setting(settings, "locked_types", list)
    lines.append(f"قفل‌های فعال: {len(locked)}")
    await message.reply("\n".join(lines))


async def clear_group_rules(message):
    if not await _need_mod(message):
        return
    set_group_setting(_chat_id(message), "rules", "")
    log_action(_chat_id(message), _uid(message), None, "rules", "cleared")
    await message.reply("قوانین گروه پاک شد.")


async def set_group_speaker(message, enabled: bool) -> None:
    if not await _need_mod(message):
        return
    set_group_setting(_chat_id(message), "speaker_enabled", 1 if enabled else 0)
    log_action(_chat_id(message), _uid(message), None, "speaker", "on" if enabled else "off")
    await message.reply("🗣 سخنگوی هوشمند گروه روشن شد." if enabled else "🔕 سخنگوی هوشمند گروه خاموش شد. فیلترهای مدیریتی همچنان فعال می‌مانند.")


async def set_group_welcome(message, enabled: bool) -> None:
    if not await _need_mod(message):
        return
    set_group_setting(_chat_id(message), "welcome_enabled", 1 if enabled else 0)
    log_action(_chat_id(message), _uid(message), None, "welcome", "on" if enabled else "off")
    await message.reply(
        "✅ پیام خوشامدگویی اعضای جدید روشن شد."
        if enabled else "🔕 پیام خوشامدگویی اعضای جدید خاموش شد."
    )


async def set_link_warning(message, enabled: bool) -> None:
    if not await _need_mod(message):
        return
    set_group_setting(_chat_id(message), "link_warn", 1 if enabled else 0)
    await message.reply("برای پیام لینک‌دار، علاوه بر حذف، اخطار هم ثبت می‌شود." if enabled else "ثبت اخطار خودکار برای لینک خاموش شد.")


async def group_lock_control(message, action: str, lock_key: str) -> None:
    if not await _need_mod(message):
        return
    if lock_key not in _LOCK_LABELS:
        await message.reply("نوع قفل شناخته نشد.")
        return
    settings = get_group_settings(_chat_id(message))
    locks = set(str(x) for x in _load_json_setting(settings, "locked_types", list))
    if action == "lock":
        locks.add(lock_key)
    else:
        locks.discard(lock_key)
    _save_json_setting(_chat_id(message), "locked_types", sorted(locks))
    log_action(_chat_id(message), _uid(message), None, "lock", f"{action}:{lock_key}")
    label = _LOCK_LABELS[lock_key]
    await message.reply(f"🔒 قفل نرم «{label}» فعال شد." if action == "lock" else f"🔓 قفل نرم «{label}» برداشته شد.")




async def install_group(message) -> None:
    """The first member to type «نصب» becomes this group's internal FOXY owner."""
    if not _is_group(message):
        await message.reply("برای فعال‌کردن FOXY، عبارت «نصب» را داخل گروه بفرست.")
        return
    user_id = _uid(message)
    if user_id is None:
        return
    chat_id = _chat_id(message)
    installed, owner_id = claim_group_install(chat_id, user_id)
    if not installed:
        if str(owner_id) == str(user_id):
            await message.reply("✅ FOXY قبلاً در این گروه نصب شده و مدیریت اصلی همین‌جا برای تو محفوظ است.")
        return
    set_group_setting(chat_id, "speaker_enabled", 1)
    set_group_setting(chat_id, "welcome_enabled", 1)
    await message.reply(
        "🦊 FOXY AI با موفقیت در این گروه نصب شد!\n\n"
        "👑 تو به‌عنوان مالک اصلی FOXY در این گروه ثبت شدی. این نقش فقط برای همین گروه است.\n"
        "🛡 برای مدیرکردن یک نفر، روی پیام او ریپلای کن و «ادمین کردن» را بفرست؛ برای حذف دسترسی «حذف ادمین» را بفرست.\n"
        "🤖 هوش مصنوعی گروه روشن است و به پیام‌های عادی پاسخ می‌دهد. برای کنترل آن بنویس «هوش مصنوعی خاموش» یا «هوش مصنوعی روشن».\n"
        "🎮 بازی‌های تازه: «بازی حدس عدد» و «بازی کلمات».\n"
        "برای راهنما بنویس «راهنما»."
    )


async def manage_group_admin(message, enabled: bool) -> None:
    if not _is_group(message):
        await message.reply("این قابلیت فقط داخل گروه قابل استفاده است.")
        return
    actor_id = _uid(message)
    if actor_id is None:
        return
    chat_id = _chat_id(message)
    settings = get_group_settings(chat_id)
    if str(settings.get("group_owner_id") or "") != str(actor_id):
        await message.reply("فقط کسی که اولین بار «نصب» را در این گروه فرستاده می‌تواند مدیرهای FOXY را تعیین کند.")
        return
    target_id = _target_id(message)
    if target_id is None:
        await message.reply("برای این کار روی پیام عضو موردنظر ریپلای کن و دوباره عبارت را بفرست.")
        return
    ok, reason = set_group_admin(chat_id, actor_id, target_id, enabled)
    if ok:
        await message.reply(
            f"✅ دسترسی مدیر FOXY برای شناسهٔ {target_id} " +
            ("فعال شد." if enabled else "برداشته شد.")
        )
    elif reason == "unchanged":
        await message.reply("وضعیت مدیر این کاربر از قبل همین‌طور است.")
    else:
        await message.reply("تغییر نقش انجام نشد؛ فقط مالک اصلی گروه می‌تواند این کار را انجام دهد.")


async def group_number_game(message) -> None:
    if not _is_group(message):
        await message.reply("بازی حدس عدد را داخل گروه اجرا کن.")
        return
    await message.reply(start_group_number_game(_chat_id(message)))


async def group_word_game(message) -> None:
    if not _is_group(message):
        await message.reply("بازی کلمات را داخل گروه اجرا کن.")
        return
    await message.reply(start_group_word_game(_chat_id(message)))


async def show_group_locks(message) -> None:
    settings = get_group_settings(_chat_id(message))
    locks = [str(x) for x in _load_json_setting(settings, "locked_types", list)]
    if not locks:
        await message.reply("هیچ قفل محتوایی فعالی وجود ندارد.")
        return
    await message.reply("🔒 قفل‌های نرم فعال:\n" + "\n".join(f"• {_LOCK_LABELS.get(key, key)}" for key in locks))


async def transfer_group_owner(message) -> None:
    """Start a two-person, expiring confirmation for global FOXY ownership transfer."""
    current_owner = _uid(message)
    if current_owner is None or not _is_owner(current_owner):
        await message.reply("فقط مالک اصلی FOXY می‌تواند انتقال مالکیت را شروع کند.")
        return
    target_id = _target_id(message)
    if target_id is None or target_id == current_owner:
        await message.reply("برای انتقال مالکیت، روی پیام حساب کاربری جدید ریپلای کن.")
        return
    token = secrets.token_urlsafe(7).replace("-", "").replace("_", "")[:10]
    _PENDING_OWNER_TRANSFERS[token] = (int(current_owner), int(target_id), time.monotonic() + 300)
    buttons = Button.inline_markup([[
        Button.inline("✅ قبول انتقال مالکیت", f"ownertransfer:{token}")
    ]])
    await message.reply(
        f"درخواست انتقال مالکیت برای شناسهٔ {target_id} ساخته شد. "
        "انتقال فقط وقتی انجام می‌شود که همان کاربر دکمهٔ زیر را بزند؛ این درخواست ۵ دقیقه اعتبار دارد.",
        reply_markup=buttons,
    )


@bot.on_callback_query(data="ownertransfer:*")
async def owner_transfer_callback(callback):
    user = getattr(callback, "from_user", None)
    user_id = getattr(user, "id", None) if user else None
    data = str(getattr(callback, "data", "") or "")
    token = data.split(":", 1)[1] if ":" in data else ""
    pending = _PENDING_OWNER_TRANSFERS.get(token)
    if not pending:
        await callback.answer("درخواست انتقال منقضی یا نامعتبر است.", show_alert=True)
        return
    old_owner, new_owner, expires_at = pending
    if time.monotonic() > expires_at:
        _PENDING_OWNER_TRANSFERS.pop(token, None)
        await callback.answer("مهلت این درخواست تمام شده است.", show_alert=True)
        return
    if user_id is None or int(user_id) != new_owner:
        await callback.answer("فقط حسابی که مالک فعلی انتخاب کرده می‌تواند این انتقال را بپذیرد.", show_alert=True)
        return
    if not transfer_owner(old_owner, new_owner):
        _PENDING_OWNER_TRANSFERS.pop(token, None)
        await callback.answer("مالکیت تغییر نکرد؛ مالک فعلی دیگر معتبر نیست.", show_alert=True)
        return
    _PENDING_OWNER_TRANSFERS.pop(token, None)
    await callback.answer("مالکیت FOXY منتقل شد.")
    try:
        await callback.message.edit_text(
            f"👑 انتقال مالکیت تأیید شد. مالک جدید FOXY AI با شناسهٔ {new_owner} است."
        )
    except Exception:
        pass
    logger.info("FOXY ownership transferred after target acceptance")


async def generate_ai_feature(message, instruction: str) -> None:
    user_id = _uid(message)
    if user_id is None:
        return
    try:
        result = await ai_answer(
            _chat_id(message),
            user_id,
            instruction,
            group_mode=_is_group(message),
        )
        await message.reply((result or "پاسخی آماده نشد.")[:3800])
    except RuntimeError as exc:
        if str(exc) == "AI_NOT_CONFIGURED":
            await message.reply("سرویس هوش مصنوعی هنوز برای این قابلیت تنظیم نشده است.")
        else:
            await message.reply("سرویس هوش مصنوعی فعلاً پاسخ نداد؛ دوباره امتحان کن.")
    except Exception as exc:
        logger.warning("FOXY content feature failed: error_type=%s", type(exc).__name__)
        await message.reply("این قابلیت فعلاً در دسترس نیست؛ کمی بعد دوباره امتحان کن.")


async def story_feature(message) -> None:
    topic = _args(message) or "یک ماجرای کوتاه، بامزه و مناسب همهٔ سنین"
    await generate_ai_feature(message, f"یک داستان کوتاه فارسی و تازه دربارهٔ این موضوع بنویس: {topic}. مناسب نوجوانان و بدون محتوای ترسناک یا خطرناک.")


async def dialogue_feature(message) -> None:
    topic = _args(message) or "گفتگوی طنز بین دو دوست"
    await generate_ai_feature(message, f"یک گفتگوی کوتاه و طبیعی فارسی دربارهٔ {topic} بنویس. مناسب همهٔ سنین باشد.")


async def fact_feature(message) -> None:
    topic = _args(message) or "یک دانستنی علمی کوتاه و قابل‌اعتماد"
    await generate_ai_feature(message, f"یک دانستنی دقیق و کوتاه فارسی دربارهٔ {topic} بگو. واقعیت را از حدس جدا کن و اگر مطمئن نیستی، ادعای قطعی نساز.")


async def fortune_feature(message) -> None:
    await generate_ai_feature(message, "یک فال کاملاً سرگرمی و خیالی، مثبت و کوتاه به فارسی بساز. صریح بگو صرفاً برای سرگرمی است و پیش‌بینی واقعی آینده نیست.")


async def bio_feature(message) -> None:
    topic = _args(message)
    if not topic:
        await message.reply("مثال: بیو یک برنامه‌نویس علاقه‌مند به بازی‌سازی")
        return
    await generate_ai_feature(message, f"یک بیوی کوتاه، خلاقانه و محترمانه به فارسی برای این توصیف بنویس: {topic}. اطلاعات شخصی جدیدی اختراع نکن.")


async def market_feature(message, kind: str) -> None:
    query_by_kind = {
        "currency": "نرخ روز ارز دلار و یورو در بازار ایران همراه منبع",
        "gold": "قیمت روز طلای ۱۸ عیار و سکه در بازار ایران همراه منبع",
        "stocks": "آخرین شاخص کل و وضعیت بورس تهران امروز همراه منبع",
    }
    query = query_by_kind[kind]
    try:
        results = await web_search(query)
    except Exception as exc:
        logger.warning("FOXY market lookup failed: error_type=%s", type(exc).__name__)
        await message.reply("دریافت اطلاعات بازار فعلاً ممکن نشد.")
        return
    if not results:
        await message.reply("منبع به‌روز قابل‌استفاده‌ای پیدا نشد؛ بعداً دوباره امتحان کن.")
        return
    labels = {"currency": "ارز", "gold": "طلا و سکه", "stocks": "بورس"}
    lines = [f"📈 اطلاعات عمومی بازار — {labels[kind]}", "این نتایج صرفاً اطلاع‌رسانی‌اند و توصیهٔ خرید یا فروش نیستند."]
    for index, item in enumerate(results[:4], 1):
        title = str(item.get("title", "نتیجه"))[:180]
        body = str(item.get("body", ""))[:350]
        url = str(item.get("url", ""))[:500]
        lines.append(f"\n{index}. {title}\n{body}\n{url}")
    await message.reply("\n".join(lines)[:3900])


async def prayer_times_feature(message) -> None:
    city = _args(message).strip()
    if not city:
        await message.reply("نام شهر را هم بنویس؛ مثال: اوقات شرعی تهران")
        return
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
        readable = data.get("date", {}).get("readable", "")
        labels = [
            ("Fajr", "اذان صبح"), ("Sunrise", "طلوع آفتاب"),
            ("Dhuhr", "اذان ظهر"), ("Asr", "عصر"),
            ("Maghrib", "اذان مغرب"), ("Isha", "عشا"),
        ]
        lines = [f"🕌 اوقات شرعی {city}", f"تاریخ: {readable}"]
        for key, label in labels:
            value = str(timings.get(key, "")).split(" ")[0]
            if value:
                lines.append(f"{label}: {value}")
        lines.append("روش محاسبه: مؤسسه ژئوفیزیک دانشگاه تهران (روش ۷).")
        lines.append("ممکن است زمان‌ها با جدول رسمی مسجد یا نهاد محلی کمی تفاوت داشته باشند.")
        await message.reply("\n".join(lines))
    except Exception as exc:
        logger.warning("Prayer time lookup failed: error_type=%s", type(exc).__name__)
        await message.reply("اوقات شرعی این شهر از سرویس زمان‌بندی دریافت نشد؛ نام شهر را دقیق‌تر بنویس.")


async def font_persian_feature(message) -> None:
    value = _args(message)
    if not value:
        await message.reply("مثال: فونت فارسی سلام دنیا")
        return
    await message.reply(
        "چند مدل نمایشی برای متن فارسی:\n"
        f"『 {value} 』\n"
        f"𓆩 {value} 𓆪\n"
        f"✦ {value} ✦\n"
        f"꧁ {value} ꧂\n"
        "نکته: حروف فارسی در این پیام‌رسان فونت یونیکد جداگانهٔ یکسانی برای همهٔ دستگاه‌ها ندارند؛ این‌ها قالب‌های تزئینی‌اند."
    )


def _bold_english_unicode(value: str) -> str:
    output = []
    for char in value:
        code = ord(char)
        if 65 <= code <= 90:
            output.append(chr(0x1D400 + code - 65))
        elif 97 <= code <= 122:
            output.append(chr(0x1D41A + code - 97))
        elif 48 <= code <= 57:
            output.append(chr(0x1D7CE + code - 48))
        else:
            output.append(char)
    return "".join(output)


async def font_english_feature(message) -> None:
    value = _args(message)
    if not value:
        await message.reply("مثال: فونت انگلیسی Foxy AI")
        return
    await message.reply(_bold_english_unicode(value))


_SAADY_LINES = (
    "بنی‌آدم اعضای یکدیگرند / که در آفرینش ز یک گوهرند",
    "تو نیکی می‌کن و در دجله انداز / که ایزد در بیابانت دهد باز",
    "به جهان خرم از آنم که جهان خرم از اوست / عاشقم بر همه عالم که همه عالم از اوست",
)


_HADITH_ITEMS = (
    ("إِنَّمَا الْأَعْمَالُ بِالنِّيَّاتِ", "ارزش کارها به نیت‌ها بستگی دارد.", "صحیح بخاری، حدیث ۱؛ صحیح مسلم، حدیث ۱۹۰۷a"),
    ("الدِّينُ النَّصِيحَةُ", "دین، خیرخواهی و نصیحت دلسوزانه است.", "صحیح مسلم، حدیث ۵۵a"),
    ("مَنْ لَا يَرْحَمُ لَا يُرْحَمُ", "کسی که رحم نکند، مورد رحمت قرار نمی‌گیرد.", "صحیح بخاری، حدیث ۵۹۹۷؛ صحیح مسلم، حدیث ۲۳۱۸a"),
)


async def saady_feature(message) -> None:
    await message.reply(random.choice(_SAADY_LINES) + "\n— سعدی")


async def hadith_feature(message) -> None:
    arabic, translation, source = random.choice(_HADITH_ITEMS)
    await message.reply(f"📜 حدیث کوتاه\n{arabic}\n\nترجمه: {translation}\nمنبع: {source}")


async def _dispatch_persian_menu(message, raw_text: str) -> bool:
    """Route visible Persian menu labels to the existing, permission-checked handlers."""
    text = _normalize_menu_text(raw_text)

    # Content locks use the same labels as the Soroush group-management menu.
    for label, lock_key in sorted(_LOCK_ALIASES.items(), key=lambda item: len(item[0]), reverse=True):
        if text == f"{label} قفل":
            await group_lock_control(message, "lock", lock_key)
            return True
        if text == f"{label} باز":
            await group_lock_control(message, "unlock", lock_key)
            return True
    if text == "لیست قفل":
        await show_group_locks(message)
        return True
    if text == "بن لینک قفل":
        await group_lock_control(message, "lock", "link")
        return True
    if text == "بن لینک باز":
        await group_lock_control(message, "unlock", "link")
        return True
    if text == "سخنگو روشن":
        await set_group_speaker(message, True)
        return True
    if text == "سخنگو خاموش":
        await set_group_speaker(message, False)
        return True
    if text == "اخطار لینک روشن":
        await set_link_warning(message, True)
        return True
    if text == "اخطار لینک خاموش":
        await set_link_warning(message, False)
        return True

    aliases = [
        ("بازی حدس عدد", group_number_game, "none"),
        ("بازی کلمات", group_word_game, "none"),
        ("ادمین کردن", lambda m: manage_group_admin(m, True), "none"),
        ("حذف ادمین", lambda m: manage_group_admin(m, False), "none"),
        ("هوش مصنوعی روشن", lambda m: set_group_speaker(m, True), "none"),
        ("هوش مصنوعی خاموش", lambda m: set_group_speaker(m, False), "none"),
        ("خوشامدگویی روشن", lambda m: set_group_welcome(m, True), "none"),
        ("خوشامدگویی خاموش", lambda m: set_group_welcome(m, False), "none"),
        ("بررسی عضویت", verify_access, "none"),
        ("نصب", install_group, "none"),
        ("ادمین کردن", lambda m: manage_group_admin(m, True), "none"),
        ("حذف ادمین", lambda m: manage_group_admin(m, False), "none"),
        ("بازی حدس عدد", group_number_game, "none"),
        ("بازی کلمات", group_word_game, "none"),
        ("هوش مصنوعی روشن", lambda m: set_group_speaker(m, True), "none"),
        ("هوش مصنوعی خاموش", lambda m: set_group_speaker(m, False), "none"),
        ("بازی فاکسی", foxy_game_command, "none"),
        ("بازی", foxy_game_command, "none"),
        ("کانال ها", channels_command, "none"),
        ("کانال", channels_command, "none"),
        ("راهنمای مدیریت", admin_panel, "none"),
        ("درباره فاکسی", about, "none"),
        ("راهنما", help_command, "none"),
        ("وضعیت", status, "none"),
        ("شروع", start, "none"),
        ("نسخه تلگرام", telegram_link, "none"),
        ("پرسش از فاکسی", ask, "args"),
        ("پرسش", ask, "args"),
        ("جستجو", search_command, "args"),
        ("پژوهش", research_command, "args"),
        ("شوخی", joke, "none"),
        ("شناسه من", myid, "none"),
        ("وضعیت پایگاه داده", db_status, "none"),
        ("پنل مالک", owner_panel, "none"),
        ("یادداشت ها", memory, "none"),
        ("ذخیره یادداشت", remember, "args"),
        ("فراموشی", forget, "none"),
        ("پاک کردن تاریخچه", clearhistory, "none"),
        ("تنظیم دستورالعمل", teach_prompt, "args"),
        ("نمایش دستورالعمل", show_training_prompt, "none"),
        ("آموزش", teach, "args"),
        ("حذف دانش", unlearn, "args"),
        ("پیشنهاد دانش", suggest, "args"),
        ("تأیید پیشنهاد", approve_suggestion, "args"),
        ("رد پیشنهاد", reject_suggestion, "args"),
        ("پیشنهادها", suggestions, "none"),
        ("درخواست های عضویت", access_pending, "none"),
        ("تأیید عضویت", access_approve, "args"),
        ("رد عضویت", access_deny, "args"),
        ("لغو دسترسی", access_revoke, "args"),
        ("پنل مدیریت", admin_panel, "none"),
        ("قوانین", rules, "none"),
        ("تنظیم قوانین", setrules, "args"),
        ("اخطار", warn, "none"),
        ("تعداد اخطار", warnings, "none"),
        ("پاک کردن اخطارها", clearwarns, "none"),
        ("حذف پیام", delete_replied, "none"),
        ("سنجاق پیام", pin_replied, "none"),
        ("برداشتن سنجاق", unpin_replied, "none"),
        ("گزارش مدیریت", modlog, "none"),
        ("آمار گروه", group_stats_top, "none"),
        ("آمار گپ", group_stats_top, "none"),
        ("مقام", group_rank, "none"),
        ("آمارم", group_stats_person, "none"),
        ("جوک", joke, "none"),
        ("آمار", group_stats_person, "none"),
        ("لقبم", lambda m: show_group_profile(m, "nicknames", "لقب"), "none"),
        ("اصلم", lambda m: show_group_profile(m, "originals", "اصل"), "none"),
        ("انتقال مالکیت", transfer_group_owner, "none"),
        ("ویژه", add_special_user, "none"),
        ("حذف ویژه", remove_special_user, "none"),
        ("معاف", add_exempt_user, "none"),
        ("حذف معاف", remove_exempt_user, "none"),
        ("سکوت", soft_mute_user, "none"),
        ("حذف سکوت", soft_unmute_user, "none"),
        ("تنظیم لقب", set_group_nickname, "args"),
        ("تنظیم اصل", set_group_original, "args"),
        ("حذف لقب", remove_group_nickname, "none"),
        ("حذف اصل", remove_group_original, "none"),
        ("حذف قوانین", clear_group_rules, "none"),
        ("داستان", story_feature, "args"),
        ("دیالوگ", dialogue_feature, "args"),
        ("دانستنی", fact_feature, "args"),
        ("فال", fortune_feature, "none"),
        ("بیو", bio_feature, "args"),
        ("ارز طلا", lambda m: market_feature(m, "gold"), "none"),
        ("ارز", lambda m: market_feature(m, "currency"), "none"),
        ("بورس", lambda m: market_feature(m, "stocks"), "none"),
        ("اوقات شرعی", prayer_times_feature, "args"),
        ("فونت فارسی", font_persian_feature, "args"),
        ("فونت انگلیسی", font_english_feature, "args"),
        ("سعدی", saady_feature, "none"),
        ("حدیث", hadith_feature, "none"),
        ("چالش", challenge_command, "args"),
        ("نظرسنجی", poll_command, "args"),
        ("رأی", vote_command, "args"),
        ("نتیجه نظرسنجی", poll_results_command, "none"),
        ("بستن نظرسنجی", poll_close_command, "none"),
        ("پروفایل", profile_command, "none"),
        ("پیشنهاد قابلیت", idea_command, "args"),
        ("ایده", idea_command, "args"),
        ("ایده های کاربران", ideas_command, "none"),
        ("ایده‌های کاربران", ideas_command, "none"),
        ("تکمیل ایده", idea_done_command, "args"),
        ("گزارش", report_message, "args"),
        ("اطلاعیه", announce, "args"),
        ("فیلتر واژه", badwords, "badwords"),
        ("فیلتر واژه ها", badwords, "badwords"),
        ("ضدلینک", antilink, "toggle"),
        ("ضد لینک", antilink, "toggle"),
        ("ضداسپم", antispam, "toggle"),
        ("ضد اسپم", antispam, "toggle"),
        ("ضدتکرار", antirepeat, "toggle"),
        ("ضد تکرار", antirepeat, "toggle"),
    ]
    for alias, handler, mode in sorted(aliases, key=lambda item: len(item[0]), reverse=True):
        if text != alias and not text.startswith(alias + " "):
            continue
        rest = text[len(alias):].strip()
        if mode == "none" and rest:
            continue
        if mode == "badwords":
            if rest.startswith("نمایش"):
                args = "list"
            elif rest.startswith("پاک"):
                args = "clear"
            elif rest.startswith("اضافه "):
                args = "add " + rest[len("اضافه "):]
            elif rest.startswith("حذف "):
                args = "remove " + rest[len("حذف "):]
            else:
                await message.reply("برای فیلتر واژه بنویس: نمایش، اضافه عبارت، حذف عبارت یا پاک.")
                return True
        elif mode == "toggle":
            if rest in {"روشن", "فعال", "فعال کن"}:
                args = "on"
            elif rest in {"خاموش", "غیرفعال", "غیر فعال", "خاموش کن"}:
                args = "off"
            else:
                await message.reply("برای این گزینه بنویس «روشن» یا «خاموش».")
                return True
        elif mode != "badwords":
            args = rest if mode == "args" else ""
        await handler(_LocalizedMessageProxy(message, args))
        return True

    # Shared resolver catches additional supported Persian aliases while
    # preserving the same handlers and their permission checks.
    resolved = resolve_persian_command(raw_text)
    if resolved:
        command, args = resolved
        shared_handlers = {
            "/help": help_command,
            "/about": about,
            "/status": status,
            "/ask": ask,
            "/search": search_command,
            "/research": research_command,
            "/joke": joke,
            "/myid": myid,
            "/channels": channels_command,
            "/verify": verify_access,
            "/challenge": challenge_command,
            "/remember": remember,
            "/memory": memory,
            "/forget": forget,
            "/clearhistory": clearhistory,
            "/ownerpanel": owner_panel,
            "/teachprompt": teach_prompt,
            "/showprompt": show_training_prompt,
            "/teach": teach,
            "/knowledge": knowledge,
            "/unlearn": unlearn,
            "/suggest": suggest,
            "/suggestions": suggestions,
            "/approve": approve_suggestion,
            "/reject": reject_suggestion,
            "/dbstatus": db_status,
            "/admin": admin_panel,
            "/rules": rules,
            "/setrules": setrules,
            "/warn": warn,
            "/warnings": warnings,
            "/clearwarns": clearwarns,
            "/del": delete_replied,
            "/pin": pin_replied,
            "/unpin": unpin_replied,
            "/modlog": modlog,
            "/groupstats": group_stats_top,
            "/profile": profile_command,
            "/idea": idea_command,
            "/ideas": ideas_command,
            "/ideadone": idea_done_command,
            "/report": report_message,
            "/announce": announce,
            "/badwords": badwords,
            "/antilink": antilink,
            "/antispam": antispam,
            "/antirepeat": antirepeat,
            "/poll": poll_command,
            "/vote": vote_command,
            "/pollresults": poll_results_command,
            "/pollclose": poll_close_command,
        }
        shared_handler = shared_handlers.get(command)
        if shared_handler is not None:
            await shared_handler(_LocalizedMessageProxy(message, args))
            return True
    return False


@bot.on_message()  # این هندلر باید آخر ثبت شود.
async def catch_all(message):
    text = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    user_id = _uid(message)
    chat_id = _chat_id(message)
    if not text and not _is_group(message):
        return
    if _is_group(message):
        sender = getattr(message, "from_user", None)
        if user_id is None or bool(getattr(sender, "is_bot", False)):
            return
        group_settings = get_group_settings(chat_id)
        if not int(group_settings.get("group_installed") or 0):
            resolved_install = resolve_persian_command(text)
            if resolved_install and resolved_install[0] == "/install":
                await install_group(message)
            return
        if resolve_persian_command(text) and resolve_persian_command(text)[0] == "/install":
            await install_group(message)
            return
        # Welcome new members only after the group owner has explicitly installed FOXY.
        member_list = (
            getattr(message, "new_chat_members", None)
            or getattr(message, "new_members", None)
            or []
        )
        welcome_settings = get_group_settings(chat_id)
        if member_list and int(welcome_settings.get("welcome_enabled") or 0):
            template = str(welcome_settings.get("welcome_text") or "سلام {name}، به گروه {title} خوش آمدی! 🦊")
            group_title = str(getattr(getattr(message, "chat", None), "title", None) or "گروه")
            for member in list(member_list)[:10]:
                if bool(getattr(member, "is_bot", False)):
                    continue
                member_name = str(
                    getattr(member, "full_name", None)
                    or getattr(member, "first_name", None)
                    or "دوست جدید"
                )
                greeting = template.replace("{name}", member_name).replace("{title}", group_title)
                await message.reply(greeting[:1000])

        raw_chat = getattr(message, "chat", None)
        raw_chat_type = getattr(raw_chat, "type", "unknown")
        raw_chat_type = getattr(raw_chat_type, "value", raw_chat_type)
        logger.info(
            "Soroush group message handler matched: chat_type=%s has_text=%s user_present=%s",
            str(raw_chat_type), bool(text), user_id is not None,
        )
        try:
            increment_group_messages(chat_id)
            settings = get_group_settings(chat_id)
            if user_id is not None:
                record_group_user_message(chat_id, user_id)
        except Exception:
            logger.exception("Group settings or user statistics unavailable")
            settings = {}
        if user_id is not None and await _enforce_soroush_group_filters(message, settings, text):
            return
        # Persian menu labels run without slash commands; protected handlers still
        # enforce ownership and group-admin permissions.
        sender = getattr(message, "from_user", None)
        if user_id is None or bool(getattr(sender, "is_bot", False)):
            return
        if not text.startswith("/"):
            if text and await _dispatch_persian_menu(message, text):
                return
        if text and not text.startswith("/") and has_active_group_game(chat_id):
            game_reply = answer_group_game(
                chat_id, user_id,
                str(getattr(sender, "full_name", None) or getattr(sender, "first_name", None) or user_id),
                text,
            )
            if game_reply:
                await message.reply(game_reply)
                return
        if text and not text.startswith("/") and not text.startswith("چالش") and not re.match(r"^\s*فاکسی(?:\s+جان)?(?=$|[\s،,:؛.!؟-])", _normalize_menu_text(text)) and has_pending_challenge(chat_id):
            await message.reply(handle_challenge_answer(chat_id, str(user_id), str(getattr(sender, "full_name", None) or getattr(sender, "first_name", None) or user_id), text))
            return
        if text.startswith("/") or not text:
            return
        if not bool(settings.get("speaker_enabled", 1)):
            return
        await _reply_group_ai(message, text, chat_id, user_id)
        return
    # Persian menu labels are available in private chat too; all slash commands
    # remain as compatibility aliases but are no longer needed by users.
    if user_id is None or text.startswith("/"):
        return
    if await _dispatch_persian_menu(message, text):
        return
    if text and not text.startswith("چالش") and has_pending_challenge(chat_id):
        sender = getattr(message, "from_user", None)
        display_name = getattr(sender, "full_name", None) or getattr(sender, "first_name", None) or str(user_id)
        await message.reply(handle_challenge_answer(chat_id, str(user_id), str(display_name), text))
        return
    route, prepared = route_message(text)
    if route == "ignore":
        return
    if route == "ready" and prepared:
        await message.reply(prepared)
        return
    # Show a temporary thinking message, then remove it before sending the
    # final response. The user's original message is never deleted.
    thinking_message = await message.reply("🤔 در حال فکر کردن...")
    final_text = None
    try:
        reply = await ai_answer(chat_id, user_id, text)
        final_text = reply[:3800]
    except RuntimeError as exc:
        if str(exc) == "AI_NOT_CONFIGURED":
            final_text = "برای فعال‌شدن چت هوشمند، مدیر باید AI_API_KEY و AI_MODEL را در Environment تنظیم کند. فعلاً /joke و /search هم قابل استفاده‌اند."
        else:
            logger.warning("AI chat failed: %s", exc)
            final_text = "⚠️ پاسخ این درخواست آماده نشد. برای جست‌وجوی اینترنتی می‌تونی از دستور /search استفاده کنی."
    except Exception as exc:
        logger.exception("Unexpected AI chat error: %r", exc)
        final_text = "⚠️ پردازش این پیام کامل نشد. لطفاً پرسشت رو کوتاه‌تر و دوباره ارسال کن."
    finally:
        finish_mode = await _finish_thinking_message(message, thinking_message, final_text or "")

    # If the status was deleted, send the answer as a new message. If editing
    # succeeded, the answer is already visible in the former status bubble.
    if final_text and finish_mode != "edited":
        await message.reply(final_text)


if __name__ == "__main__":
    logger.info("FOXY AI polling bot starting")
    bot.run()
