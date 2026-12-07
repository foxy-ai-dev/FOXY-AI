import asyncio
import json
import logging
import random
import re
import secrets
import time
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import httpx
from collections import defaultdict, deque
from typing import Any

from ai_service import answer as ai_answer, allow_ai_request, invalidate_training_context_cache
from jokes import get_joke
from entertainment_features import get_entertainment_reply
from quran_service import (
    QuranServiceError, prayer_ayah, render_ayah_request,
    render_surah_request, render_surah_list, random_ayah, format_ayah,
)
from search_service import search as web_search
from settings import OWNER_IDS, MODERATOR_IDS, WARNING_LIMIT, ANTISPAM_WINDOW_SECONDS, ANTISPAM_MAX_MESSAGES, is_moderator
from mini_game import (
    new_game as new_foxy_game,
    start_group_number_game, start_group_word_game, answer_group_game, has_active_group_game,
)
from challenge_game import handle_challenge, handle_challenge_answer, has_pending_challenge
from persian_commands import resolve_persian_command
from response_router import extract_wake_prompt, route_message, process_ai_activation, should_auto_answer
from help_texts import general_help_text, group_help_text
from learning_mode import is_learning_mode_enabled, set_learning_mode_enabled, learning_mode_label
from group_controls import (
    LOCK_LABELS as _LOCK_LABELS, LOCK_ALIASES as _LOCK_ALIASES,
    match_locked_message, parse_lock_instruction, persian_date_text, tehran_time_text,
    is_suspicious_hang_code,
)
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
    maybe_capture_knowledge_suggestion, record_platform_event,
    reject_knowledge_suggestion, get_storage_backend, check_storage_connection,
    record_group_user_message, get_group_user_stats, get_top_group_users, get_group_message_count, transfer_owner,
    claim_group_install, is_group_manager, set_group_admin,
    set_pending_ai, clear_pending_ai, disable_ai_mode,
)

class _FeatureRegistry:
    """Feature decorators only; Soroush I/O is injected by the personal UserBot."""
    @staticmethod
    def on_message(*args, **kwargs):
        return lambda handler: handler
    @staticmethod
    def on_callback_query(*args, **kwargs):
        return lambda handler: handler
    async def send_message(self, *args, **kwargs):
        raise RuntimeError("Soroush messages must use the personal-account UserBot")
    async def delete_message(self, *args, **kwargs):
        return False
    async def edit_message_text(self, *args, **kwargs):
        return False
    async def get_me(self):
        return {}

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("foxy_ai")
init_db()
logger.info("FOXY AI storage backend: %s", get_storage_backend())
bot = _FeatureRegistry()

_recent: dict[tuple[str, int], deque[float]] = defaultdict(deque)
_recent_texts: dict[tuple[str, int], deque[tuple[float, str]]] = defaultdict(deque)
_LINK_RE = re.compile(r"(?:https?://|www\.|splus\.ir/|rubika\.ir/|t\.me/)", re.IGNORECASE)
_ALLOWED_LINKS = {"splus.ir", "www.splus.ir"}

UPDATE_CHANNELS = (
    ("📢 کانال اصلی FOXY AI", "https://splus.ir/FOXY_AI"),
    ("💬 فضای گفت‌وگوی FOXY AI", "https://splus.ir/FOXYAI_Chat"),
)
UPDATE_CHANNELS_TEXT = (
    "📢 لینک‌های رسمی FOXY AI (عضویت کاملاً اختیاری است):\n"
    "کانال اصلی: https://splus.ir/FOXY_AI\n"
    "فضای گفت‌وگو: https://splus.ir/FOXYAI_Chat\n\n"
    "برای استفاده از ربات، نیازی به عضویت در هیچ کانالی نیست. 🦊"
)
# Personal-account UserBot has no Bot API reply keyboard.
UPDATE_CHANNELS_KEYBOARD = None
MAIN_MENU_KEYBOARD = None

_FOXY_GAME_SESSIONS: dict[tuple[str, int], dict] = {}
_GROUP_INSTALL_NOTICE_SENT: set[str] = set()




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


async def _reply_prepared_with_thinking(message: Any, final_text: str) -> None:
    """Send an already-prepared local answer without creating a progress bubble."""
    await message.reply(final_text)
    logger.info("FOXY prepared reply send call completed")


async def _reply_group_ai(message: Any, prompt: str, chat_id: str, user_id: int) -> None:
    if not prompt:
        return
    # This helper is called only after an explicit AI activation in group chat.
    # Do not route the substantive AI prompt through the fast-reply filter.
    started_at = time.monotonic()
    status_message = None
    try:
        status_message = await message.reply("🧠✨ فاکسی داره فکر می‌کنه...")
    except Exception as exc:
        logger.warning("Could not send group thinking status: %r", exc)
    try:
        answer_text = await ai_answer(chat_id, user_id, prompt, group_mode=True, rate_checked=True)
    except RuntimeError as exc:
        if str(exc) == "AI_NOT_CONFIGURED":
            answer_text = "قابلیت هوش مصنوعی هنوز تنظیم نشده است. مدیر باید AI_API_KEY و AI_MODEL را در تنظیمات سرور وارد کند."
        else:
            logger.warning("Group AI error: %s", exc)
            answer_text = "ارتباط با سرویس هوش مصنوعی برقرار نشد. کمی بعد دوباره امتحان کن."
    except Exception as exc:
        logger.exception("Unexpected group AI error: %r", exc)
        answer_text = "⚠️ پردازش پیام کامل نشد. لطفاً دوباره تلاش کن."

    if not answer_text:
        if status_message is not None:
            await _finish_thinking_message(message, status_message, "")
        return
    answer_text = answer_text[:3800]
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


# Group-local permissions and ownership transfers stay separate from the global owner.
_PENDING_OWNER_TRANSFERS: dict[str, tuple[str, int, int, float]] = {}
_SPLUS_MEMBERSHIP_CACHE: dict[tuple[int, str], tuple[float, bool]] = {}
_SPLUS_REQUIRED_CHANNELS = (
    ("@FOXY_AI", "https://splus.ir/FOXY_AI"),
    ("@FOXYAI_Chat", "https://splus.ir/FOXYAI_Chat"),
)
_SPLUS_MEMBERSHIP_CACHE_TTL = 120.0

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
    """Match the shared list of Soroush group locks against this message."""
    locks = set(str(x) for x in _load_json_setting(settings, "locked_types", list))
    if not locks:
        return None
    raw = _message_payload(message)
    media_types = []
    for key in ("photo", "image", "video", "audio", "voice", "voice_note",
                "sticker", "animation", "gif", "document", "file"):
        if _present_message_field(message, raw, key):
            media_types.append(key)
    is_forward = any(
        _present_message_field(message, raw, field)
        for field in ("forward_from", "forward_from_chat", "forward_origin", "forward_sender_name")
    )
    is_edit = any(
        getattr(message, field, None) not in (None, False, "", [], {})
        for field in ("edit_date", "edited_at", "edit_time")
    )
    is_poll = _present_message_field(message, raw, "poll")
    bad_words = [x for x in str(settings.get("bad_words", "")).splitlines() if x.strip()]
    return match_locked_message(
        locks, text or str(getattr(message, "caption", "") or ""),
        media_types=media_types,
        is_reply=bool(getattr(message, "reply_to_message", None)),
        is_forward=is_forward, is_edit=is_edit, is_poll=is_poll,
        bad_words=bad_words,
    )


async def _enforce_soroush_group_filters(message: Any, settings: dict, text: str) -> bool:
    """Apply configured content locks, real Soroush bans, and warning escalation."""
    user_id = _uid(message)
    chat_id = _chat_id(message)
    if user_id is None or _is_group_privileged(chat_id, user_id) or _is_group_exempt(chat_id, user_id):
        return False

    soft_muted = _group_user_list(settings, "soft_muted_users")
    soft_mutes = _load_json_setting(settings, "soft_mutes", dict)
    expiry = soft_mutes.get(str(user_id))
    if expiry is not None:
        try:
            active_mute = float(expiry) > time.time()
        except (TypeError, ValueError):
            active_mute = False
        if not active_mute:
            soft_mutes.pop(str(user_id), None)
            _save_json_setting(chat_id, "soft_mutes", soft_mutes)
        else:
            soft_muted.add(user_id)

    if user_id in soft_muted:
        reason = "soft_ban"
    else:
        reason = _group_message_lock_reason(message, settings, text)

    has_link = bool(_LINK_RE.search(text or ""))
    if reason is None and is_suspicious_hang_code(text):
        reason = "hang_code"
    if reason is None and settings.get("antilink") and has_link:
        reason = "antilink"
    elif reason is None and settings.get("link_warn") and has_link:
        reason = "link_warning"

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
            "Soroush moderation delete failed: category=%s error_type=%s",
            reason, type(exc).__name__,
        )
        return True

    auto_ban = (
        reason in _LOCK_LABELS and reason != "all"
    ) or reason in {"antilink", "hang_code"}
    if auto_ban and reason != "soft_ban":
        banned, error_type = await _native_soroush_ban(chat_id, user_id)
        if banned:
            try:
                log_action(chat_id, None, user_id, f"auto-ban:{reason}", "Soroush native ban_member succeeded")
            except Exception:
                logger.exception("Could not log native Soroush group ban")
            notice = "⛔ پیام با قفل یا فیلتر امنیتی گروه مطابقت داشت؛ پیام حذف و کاربر با قابلیت رسمی سروش مسدود شد."
        else:
            _save_internal_ban(chat_id, user_id, True)
            notice = (
                "⚠️ پیام حذف شد، اما بن رسمی سروش انجام نشد "
                f"({error_type or 'خطای نامشخص'}). محرومیت داخلی FOXY فعال شد."
            )
        try:
            await bot.send_message(chat_id, notice)
        except Exception:
            pass
    elif reason == "link_warning":
        try:
            count = add_warning(chat_id, user_id)
            if count >= WARNING_LIMIT:
                muted, error_type = await _native_soroush_mute(chat_id, user_id, minutes=24 * 60)
                if muted:
                    notice = f"⛔ اخطار لینک به حد {WARNING_LIMIT} رسید؛ سکوت واقعی ۲۴ ساعته سروش فعال شد."
                    log_action(chat_id, None, user_id, "auto-mute", "Soroush native mute for 24 hours")
                else:
                    soft_mutes[str(user_id)] = int(time.time()) + 24 * 60 * 60
                    _save_json_setting(chat_id, "soft_mutes", soft_mutes)
                    notice = (
                        f"⚠️ اخطار به حد {WARNING_LIMIT} رسید؛ سکوت رسمی انجام نشد "
                        f"({error_type or 'خطای نامشخص'}) و سکوت داخلی ۲۴ ساعته فعال شد."
                    )
            else:
                notice = f"⚠️ پیام لینک‌دار حذف شد و اخطار ثبت شد ({count}/{WARNING_LIMIT})."
            await bot.send_message(chat_id, notice)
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
        log_action(chat_id, None, user_id, f"moderation:{reason}", "پیام طبق تنظیمات گروه حذف شد")
    except Exception:
        logger.exception("Could not log Soroush moderation action")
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
    """Delete only the temporary message created by FOXY; never edit it into an answer."""
    if sent_message is None:
        logger.warning("Thinking message was not returned by message.reply()")
        return "failed"

    chat_id, message_id = _message_ids(source_message, sent_message)
    delete_method = getattr(sent_message, "delete", None)
    if callable(delete_method):
        try:
            result = await delete_method()
            if result is not False and not (isinstance(result, dict) and result.get("ok") is False):
                logger.info("Temporary thinking message deleted through Message.delete()")
                return "deleted"
        except Exception as exc:
            logger.info("Message.delete() failed for temporary message %s (%s)", message_id, type(exc).__name__)

    if chat_id and message_id is not None:
        try:
            result = await bot.delete_message(chat_id, message_id)
            if result is not False and not (isinstance(result, dict) and result.get("ok") is False):
                logger.info("Temporary thinking message deleted through deleteMessage")
                return "deleted"
        except Exception as exc:
            logger.info("deleteMessage failed for temporary message %s (%s)", message_id, type(exc).__name__)

    logger.error(
        "Could not delete temporary thinking message (chat_id_available=%s, message_id=%r)",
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


def _target_id_with_argument(message: Any) -> int | None:
    target_id = _target_id(message)
    if target_id is not None:
        return target_id
    raw = _args(message).strip()
    if not raw:
        return None
    token = raw.split(maxsplit=1)[0].strip().lstrip("@")
    try:
        return int(token)
    except (TypeError, ValueError):
        return None


async def _native_soroush_ban(chat_id: str, user_id: int) -> tuple[bool, str | None]:
    client = getattr(bot, "client", None)
    method = getattr(client, "ban_member", None)
    if not callable(method):
        return False, "native_ban_unavailable"
    try:
        result = await method(chat_id, user_id, permanent=True)
        return result is not False, None
    except Exception as exc:
        return False, type(exc).__name__


async def _native_soroush_unban(chat_id: str, user_id: int) -> tuple[bool, str | None]:
    client = getattr(bot, "client", None)
    method = getattr(client, "unban_member", None)
    if not callable(method):
        return False, "native_unban_unavailable"
    try:
        result = await method(chat_id, user_id)
        return result is not False, None
    except Exception as exc:
        return False, type(exc).__name__


async def _native_soroush_mute(chat_id: str, user_id: int, minutes: int | None = None) -> tuple[bool, str | None]:
    client = getattr(bot, "client", None)
    method = getattr(client, "mute_member", None)
    if not callable(method):
        return False, "native_mute_unavailable"
    try:
        result = await method(chat_id, user_id, minutes=minutes)
        return result is not False, None
    except TypeError:
        # Keep compatibility with builds that expose a seconds-based argument.
        try:
            result = await method(chat_id, user_id, seconds=None if minutes is None else minutes * 60)
            return result is not False, None
        except Exception as exc:
            return False, type(exc).__name__
    except Exception as exc:
        return False, type(exc).__name__


def _save_internal_ban(chat_id: str, user_id: int, enabled: bool) -> None:
    values = _group_user_list(get_group_settings(chat_id), "soft_muted_users")
    if enabled:
        values.add(int(user_id))
    else:
        values.discard(int(user_id))
    _save_json_setting(chat_id, "soft_muted_users", sorted(values))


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
            "تو مالک اصلی FOXY AI هستی.\n"
            "برای مدیریت اتصال سروش و بخش «یادگرفتن فاکسی» وارد پنل امن شو: https://foxy-ai-arzd.onrender.com/soroush-login\n"
            "برای راهنما، گزینهٔ «راهنما» را بزن."
        )
    else:
        text = (
            "سلام! من 🦊 FOXY AI هستم.\n\n"
            "می‌تونم گفتگو کنم، شوخی بگم، در وب جست‌وجو کنم و در گروه‌ها به مدیران کمک کنم.\n"
            "برای گفتگو، پرسش از فاکسی را انتخاب کن؛ برای دیدن لینک‌های اختیاری رسمی، گزینهٔ «کانال‌ها» را بزن.\n"
            "هیچ عضویت اجباری یا محدودیت اشتراکی برای استفاده از ربات وجود ندارد.\n\n"
            "پیشنهاد آموزشی را هم می‌توانی با گزینهٔ «پیشنهاد دانش» ثبت کنی."
        )
    await message.reply(
        f"{text}\n\nنسخه تلگرام FOXY AI: https://t.me/foxyai_1bot\n\n{UPDATE_CHANNELS_TEXT}"
    )
    await message.reply("برای فهرست فرمان‌ها «راهنما» را بنویس. فرمان‌های فارسی بدون اسلش هم پذیرفته می‌شوند.")


@bot.on_message(commands=["channels", "updates"])
async def channels_command(message):
    await message.reply(UPDATE_CHANNELS_TEXT)
    await message.reply("برای اجرای قابلیت‌ها، فرمان فارسی آن‌ها را مستقیم در گفتگو بنویس.")


@bot.on_message(commands=["telegram"])
async def telegram_link(message):
    await message.reply("🦊 نسخه تلگرام FOXY AI: https://t.me/foxyai_1bot")


@bot.on_message(commands=["verify"])
async def verify_access(message):
    await message.reply(
        "✅ عضویت در کانال‌های رسمی برای استفاده از FOXY اجباری نیست. "
        "می‌توانی بدون عضویت، از دستورات و قابلیت‌های ربات استفاده کنی. 🦊"
    )

async def myid(message):
    user_id = _uid(message)
    if user_id is None:
        await message.reply("شناسه کاربری دریافت نشد.")
    else:
        owner_note = "شما مالک اصلی ربات هستی." if _is_owner(user_id) else "مالک اصلی ربات قبلاً انتخاب شده است."
        await message.reply(f"شناسه عددی شما: `{user_id}`\n{owner_note}\nاین شناسه را عمومی منتشر نکن.")


@bot.on_message(commands=["help", "commands"])
async def help_command(message):
    await message.reply(general_help_text("سروش‌پلاس"))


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
    await message.reply(get_joke(_args(message), _chat_id(message)))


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
    thinking_message = await message.reply("🧠✨ فاکسی داره فکر می‌کنه...")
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
        f"حالت یادگیری فعلی: {learning_mode_label()}\n"
        "حالت یادگیری روشن / حالت یادگیری خاموش — فقط مالک اصلی\n"
        "آموزش متن — افزودن دانش مشترک (فقط وقتی حالت یادگیری روشن باشد)\n"
        "دانش — فهرست دانش مشترک\n"
        "حذف دانش شناسه — حذف یک مورد دانش\n"
        "پیشنهادها — بررسی پیشنهاد کاربران\n"
        "تأیید پیشنهاد شناسه — تأیید پیشنهاد\n"
        "رد پیشنهاد شناسه — رد پیشنهاد\n\n"
        "پیشنهاد کاربران خودکار وارد دانش مشترک نمی‌شود؛ فقط موارد بررسی‌شده و تأییدشده ذخیره می‌شوند.\n"
        "وضعیت پایگاه داده — بررسی ذخیره‌سازی\n"
        "انتقال مالکیت — داخل گروه، روی پیام حساب مقصد ریپلای کن و گزینهٔ انتقال مالکیت را بزن؛ مقصد باید آن را تأیید کند."
    )


@bot.on_message(commands=["teachprompt"])
async def teach_prompt(message):
    if not await _need_owner(message):
        return
    if not is_learning_mode_enabled():
        await message.reply("🔒 حالت یادگیری خاموش است. ابتدا «حالت یادگیری روشن» را بفرست.")
        return
    prompt = _args(message)
    if not prompt:
        await message.reply("مثال: تنظیم دستورالعمل همیشه فارسی روان و کوتاه جواب بده؛ هنگام نامطمئن بودن، عدم قطعیت را بگو.")
        return
    if len(prompt) > 2500:
        await message.reply("متن آموزشی خیلی طولانی است؛ حداکثر ۲۵۰۰ نویسه.")
        return
    set_training_prompt(prompt)
    invalidate_training_context_cache()
    await message.reply("✅ دستورالعمل آموزشی مالک ذخیره شد و از گفتگوی بعدی در پاسخ‌های AI اعمال می‌شود. این دستورالعمل نمی‌تواند قوانین ایمنی یا محرمانگی را لغو کند.")


@bot.on_message(commands=["showprompt"])
async def show_training_prompt(message):
    if not await _need_owner(message):
        return
    prompt = get_training_prompt()
    await message.reply("📘 دستورالعمل آموزشی فعلی:\n" + (prompt or "هنوز تنظیم نشده است."))


@bot.on_message(commands=["learning"])
async def learning_mode_command(message):
    if not await _need_owner(message):
        return
    value = _args(message).strip().casefold()
    if value in {"on", "روشن", "فعال", "روشن کن"}:
        set_learning_mode_enabled(True)
        await message.reply("🧠✅ حالت یادگیری روشن شد. فقط مالک اصلی FOXY می‌تواند آموزش و دستورالعمل مشترک ثبت کند.")
        return
    if value in {"off", "خاموش", "غیرفعال", "خاموش کن"}:
        set_learning_mode_enabled(False)
        await message.reply("🔒 حالت یادگیری خاموش شد. دانش قبلی حفظ می‌شود، اما ثبت آموزش جدید متوقف است.")
        return
    if value in {"status", "وضعیت", "وضعیت یادگیری", ""}:
        await message.reply(f"🧠 وضعیت حالت یادگیری: {learning_mode_label()}\\nتغییر این وضعیت فقط برای مالک اصلی مجاز است.")
        return
    await message.reply("استفاده: حالت یادگیری روشن | حالت یادگیری خاموش | وضعیت یادگیری")


@bot.on_message(commands=["teach"])
async def teach(message):
    if not await _need_owner(message):
        return
    if not is_learning_mode_enabled():
        await message.reply("🔒 حالت یادگیری خاموش است. ابتدا «حالت یادگیری روشن» را بفرست.")
        return
    content = _args(message)
    if not content:
        await message.reply("مثال: آموزش نام رسمی سازنده ربات FOXY AI است.")
        return
    if len(content) > 1200:
        await message.reply("هر مورد دانش حداکثر ۱۲۰۰ نویسه باشد.")
        return
    item_id = add_shared_knowledge(content, _uid(message))
    invalidate_training_context_cache()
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
    if ok:
        invalidate_training_context_cache()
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
    if not is_learning_mode_enabled():
        await message.reply("🔒 حالت یادگیری خاموش است؛ ابتدا «حالت یادگیری روشن» را بفرست.")
        return
    raw = _args(message)
    if not raw.isdigit():
        await message.reply("برای تأیید پیشنهاد بنویس: تأیید پیشنهاد شناسه")
        return
    ok = approve_knowledge_suggestion(int(raw), _uid(message))
    if ok:
        invalidate_training_context_cache()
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
    await message.reply(group_help_text("سروش‌پلاس"))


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
    if count >= WARNING_LIMIT:
        settings = get_group_settings(chat_id)
        mutes = _load_json_setting(settings, "soft_mutes", dict)
        muted, error_type = await _native_soroush_mute(chat_id, target_id, minutes=24 * 60)
        if muted:
            suffix = "\\n⛔ حد اخطار تکمیل شد؛ سکوت واقعی ۲۴ ساعته سروش فعال شد."
            log_action(chat_id, _uid(message), target_id, "auto-mute", "Soroush native mute for 24 hours")
        else:
            mutes[str(target_id)] = int(time.time()) + 24 * 60 * 60
            _save_json_setting(chat_id, "soft_mutes", mutes)
            suffix = (
                "\\n⚠️ سکوت رسمی انجام نشد (" + str(error_type or "خطا") +
                ")؛ سکوت داخلی ۲۴ ساعته فعال شد."
            )
    else:
        suffix = ""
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
    raw_count = _args(message).strip()
    if raw_count:
        try:
            count = max(1, min(100, int(raw_count.split(maxsplit=1)[0])))
        except (TypeError, ValueError):
            await message.reply("برای حذف گروهی تعداد ۱ تا ۱۰۰ را وارد کن؛ مثال: «حذف پیام ۳۰».")
            return
        client = getattr(bot, "client", None)
        get_messages = getattr(client, "get_messages", None)
        delete_messages = getattr(client, "delete_messages", None)
        if not callable(get_messages) or not callable(delete_messages):
            await message.reply("حذف گروهی در نسخهٔ فعلی کتابخانه در دسترس نیست.")
            return
        try:
            recent = await get_messages(_chat_id(message), limit=count + 1)
            message_ids = []
            for item in (recent or []):
                if isinstance(item, dict):
                    item_id = item.get("id") or item.get("message_id")
                else:
                    item_id = getattr(item, "id", None) or getattr(item, "message_id", None)
                if item_id is not None and str(item_id) != str(getattr(message, "message_id", "")):
                    try:
                        message_ids.append(int(item_id))
                    except (TypeError, ValueError):
                        continue
                if len(message_ids) >= count:
                    break
            if not message_ids:
                await message.reply("پیام قابل‌حذفی پیدا نشد.")
                return
            result = await delete_messages(_chat_id(message), message_ids)
            if result is False:
                raise RuntimeError("DELETE_REJECTED")
            log_action(_chat_id(message), _uid(message), None, "bulk-delete", f"deleted={len(message_ids)}")
            await message.reply(f"🧹 {len(message_ids)} پیام حذف شد.")
        except Exception as exc:
            logger.warning("Soroush bulk delete failed (%s)", type(exc).__name__)
            await message.reply("حذف گروهی انجام نشد؛ دسترسی مدیریت پیام را بررسی کن.")
        return
    target = getattr(message, "reply_to_message", None)
    if not target:
        await message.reply("برای حذف یک پیام ریپلای کن؛ برای حذف گروهی بنویس «حذف پیام ۳۰».")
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
    target_message_id = getattr(target, "message_id", None) or getattr(target, "id", None)
    client = getattr(bot, "client", None)
    pin_method = getattr(client, "pin_message", None)
    if target_message_id is None or not callable(pin_method):
        await message.reply("متد سنجاق پیام در نسخهٔ متصل کتابخانه در دسترس نیست.")
        return
    try:
        result = await pin_method(_chat_id(message), int(target_message_id), notify=False)
        if result is False:
            raise RuntimeError("PIN_REJECTED")
        log_action(_chat_id(message), _uid(message), _target_id(message), "pin", str(target_message_id))
        await message.reply("پیام سنجاق شد. 📌")
    except Exception as exc:
        logger.warning("Soroush pin failed (%s)", type(exc).__name__)
        await message.reply("سنجاق‌کردن انجام نشد؛ دسترسی مدیریت پیام را بررسی کن.")


@bot.on_message(commands=["unpin"])
async def unpin_replied(message):
    if not await _need_mod(message):
        return
    target = getattr(message, "reply_to_message", None)
    if not target:
        await message.reply("برای برداشتن سنجاق، روی پیام ریپلای کن و «برداشتن سنجاق» را بفرست.")
        return
    target_message_id = getattr(target, "message_id", None) or getattr(target, "id", None)
    client = getattr(bot, "client", None)
    unpin_method = getattr(client, "unpin_message", None)
    if target_message_id is None or not callable(unpin_method):
        await message.reply("متد برداشتن سنجاق پیام در نسخهٔ متصل کتابخانه در دسترس نیست.")
        return
    try:
        result = await unpin_method(_chat_id(message), int(target_message_id))
        if result is False:
            raise RuntimeError("UNPIN_REJECTED")
        log_action(_chat_id(message), _uid(message), _target_id(message), "unpin", str(target_message_id))
        await message.reply("سنجاق پیام برداشته شد.")
    except Exception as exc:
        logger.warning("Soroush unpin failed (%s)", type(exc).__name__)
        await message.reply("برداشتن سنجاق انجام نشد؛ دسترسی مدیریت پیام را بررسی کن.")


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


def _foxy_question_text(question: dict, round_index: int) -> str:
    choices = "\n".join(f"{index + 1}. {choice}" for index, choice in enumerate(question["options"]))
    return f"مرحلهٔ {round_index + 1} از ۳\n{question['question']}\n\n{choices}\n\nپاسخ را فقط با شمارهٔ گزینه بفرست."


async def _start_foxy_game(message, user_id: int | None = None):
    user_id = int(user_id if user_id is not None else (_uid(message) or 0))
    if user_id <= 0:
        await message.reply("شناسه کاربری دریافت نشد.")
        return
    game = new_foxy_game()
    key = _foxy_game_key(_chat_id(message), user_id)
    _FOXY_GAME_SESSIONS[key] = game
    await message.reply(
        "🎮 چالش سه‌مرحله‌ای فاکسی\n"
        "سه معما، هرکدام چهار گزینه. برای هر پاسخ درست یک امتیاز می‌گیری.\n\n"
        + _foxy_question_text(game["questions"][0], 0)
    )


@bot.on_message(commands=["game", "minigame"])
async def foxy_game_command(message):
    await _start_foxy_game(message)


async def answer_foxy_game_text(message, raw_text: str) -> bool:
    """Handle quiz choices as plain text; no callback buttons are required."""
    user_id = _uid(message)
    if user_id is None:
        return False
    key = _foxy_game_key(_chat_id(message), user_id)
    game = _FOXY_GAME_SESSIONS.get(key)
    if not game:
        return False
    normalized = _normalize_menu_text(raw_text).translate(
        str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
    )
    match = re.fullmatch(r"(?:گزینه\s*|جواب\s*|پاسخ\s*)?([1-4])", normalized)
    if not match:
        return False
    round_index = int(game.get("round", -1))
    if round_index not in range(3):
        _FOXY_GAME_SESSIONS.pop(key, None)
        return False
    choice = int(match.group(1)) - 1
    question = game["questions"][round_index]
    correct = choice == int(question["answer"])
    if correct:
        game["score"] += 1
    game["round"] += 1
    feedback = ("✅ درست بود! " if correct else "❌ پاسخ درست نبود. ") + str(question["explanation"])
    if game["round"] >= 3:
        score = int(game["score"])
        _FOXY_GAME_SESSIONS.pop(key, None)
        grade = (
            "🏆 نابغهٔ فاکسی!" if score == 3 else
            "🌟 عالی بود!" if score == 2 else
            "🦊 خوب شروع کردی!" if score == 1 else
            "💡 دفعهٔ بعد بهتر می‌زنی!"
        )
        await message.reply(
            f"{feedback}\n\n🏁 پایان چالش! امتیاز تو: {score} از ۳\n{grade}\n"
            "برای بازی دوباره بنویس «بازی فاکسی»."
        )
        return True
    next_index = int(game["round"])
    await message.reply(feedback + "\n\n" + _foxy_question_text(game["questions"][next_index], next_index))
    return True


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


async def _need_group_owner(message: Any) -> bool:
    settings = get_group_settings(_chat_id(message))
    owner_id = str(settings.get("group_owner_id") or "")
    if _is_owner(_uid(message)) or (owner_id and owner_id == str(_uid(message))):
        return True
    await message.reply("این دستور فقط برای مالک داخلی همین گروه یا مالک اصلی FOXY فعال است.")
    return False


async def _change_special_user(message: Any, enabled: bool) -> None:
    if not _is_group(message) or not await _need_group_owner(message):
        return
    target_id = _target_id(message)
    if target_id is None:
        await message.reply("برای تعیین یا حذف ویژه، روی پیام کاربر موردنظر ریپلای کن.")
        return
    settings = get_group_settings(_chat_id(message))
    values = _group_user_list(settings, "special_users")
    if enabled:
        values.add(int(target_id))
    else:
        values.discard(int(target_id))
    _save_json_setting(_chat_id(message), "special_users", sorted(values))
    log_action(
        _chat_id(message), _uid(message), int(target_id),
        "special_users", "enabled" if enabled else "disabled",
    )
    await message.reply(
        "⭐ کاربر به فهرست ویژهٔ همین گروه اضافه شد."
        if enabled else "دسترسی ویژهٔ کاربر در این گروه حذف شد."
    )


async def add_special_user(message):
    await _change_special_user(message, True)


async def remove_special_user(message):
    await _change_special_user(message, False)


async def add_exempt_user(message):
    await _set_user_group_flag(message, "exempt_users", True, "✅ کاربر از فیلترهای ضداسپم، ضدلینک و قفل‌های نرم این گروه معاف شد.")


async def remove_exempt_user(message):
    await _set_user_group_flag(message, "exempt_users", False, "معافیت کاربر از فیلترهای این گروه برداشته شد.")


async def soft_mute_user(message):
    if not await _need_mod(message):
        return
    target_id = _target_id_with_argument(message)
    if target_id is None:
        await message.reply("برای سکوت، روی پیام کاربر ریپلای کن.")
        return
    muted, error_type = await _native_soroush_mute(_chat_id(message), target_id, minutes=None)
    if muted:
        log_action(_chat_id(message), _uid(message), target_id, "mute", "Soroush native permanent mute")
        await message.reply("🔇 سکوت واقعی سروش برای این کاربر فعال شد.")
        return
    _save_internal_ban(_chat_id(message), target_id, True)
    log_action(_chat_id(message), _uid(message), target_id, "soft-mute", error_type or "native mute unavailable")
    await message.reply("⚠️ سکوت رسمی سروش انجام نشد؛ محرومیت داخلی FOXY فعال شد و پیام‌های بعدی حذف می‌شوند.")


async def soft_unmute_user(message):
    if not await _need_mod(message):
        return
    target_id = _target_id_with_argument(message)
    if target_id is None:
        await message.reply("برای حذف سکوت، روی پیام کاربر ریپلای کن.")
        return
    client = getattr(bot, "client", None)
    if callable(getattr(client, "unban_member", None)):
        ok, error_type = await _native_soroush_unban(_chat_id(message), target_id)
        if not ok:
            await message.reply(
                "رفع سکوت رسمی سروش انجام نشد؛ محدودیت داخلی حفظ شد. "
                f"خطا: {error_type or 'نامشخص'}"
            )
            return
    settings = get_group_settings(_chat_id(message))
    muted = _group_user_list(settings, "soft_muted_users")
    muted.discard(int(target_id))
    _save_json_setting(_chat_id(message), "soft_muted_users", sorted(muted))
    mutes = _load_json_setting(settings, "soft_mutes", dict)
    mutes.pop(str(target_id), None)
    _save_json_setting(_chat_id(message), "soft_mutes", mutes)
    log_action(_chat_id(message), _uid(message), int(target_id), "unmute", "Soroush native unmute")
    await message.reply("🔊 سکوت کاربر برداشته شد.")


async def soft_ban_user(message):
    if not await _need_mod(message):
        return
    target_id = _target_id_with_argument(message)
    if target_id is None:
        await message.reply("برای بن، روی پیام کاربر ریپلای کن یا «بن شناسه» را بفرست.")
        return
    ok, error_type = await _native_soroush_ban(_chat_id(message), target_id)
    if ok:
        settings = get_group_settings(_chat_id(message))
        values = _group_user_list(settings, "soft_muted_users")
        values.discard(int(target_id))
        _save_json_setting(_chat_id(message), "soft_muted_users", sorted(values))
        log_action(_chat_id(message), _uid(message), int(target_id), "ban", "Soroush native ban_member succeeded")
        await message.reply("⛔ کاربر با قابلیت رسمی سروش از گروه مسدود شد.")
        return
    _save_internal_ban(_chat_id(message), target_id, True)
    log_action(_chat_id(message), _uid(message), int(target_id), "soft-ban", error_type or "native ban unavailable")
    await message.reply("⚠️ بن رسمی سروش انجام نشد؛ محرومیت داخلی FOXY فعال شد و پیام‌های بعدی حذف می‌شوند.")


async def soft_unban_user(message):
    if not await _need_mod(message):
        return
    target_id = _target_id_with_argument(message)
    if target_id is None:
        await message.reply("برای آن‌بن، روی پیام کاربر ریپلای کن یا «آن بن شناسه» را بفرست.")
        return
    client = getattr(bot, "client", None)
    if callable(getattr(client, "unban_member", None)):
        ok, error_type = await _native_soroush_unban(_chat_id(message), target_id)
        if not ok:
            await message.reply(f"آن‌بن رسمی سروش ناموفق بود؛ محرومیت داخلی حفظ شد. خطا: {error_type or 'نامشخص'}")
            return
    settings = get_group_settings(_chat_id(message))
    muted = _group_user_list(settings, "soft_muted_users")
    muted.discard(int(target_id))
    _save_json_setting(_chat_id(message), "soft_muted_users", sorted(muted))
    mutes = _load_json_setting(settings, "soft_mutes", dict)
    mutes.pop(str(target_id), None)
    _save_json_setting(_chat_id(message), "soft_mutes", mutes)
    log_action(_chat_id(message), _uid(message), int(target_id), "unban", "Soroush native unban_member")
    await message.reply("✅ مسدودی و محدودیت داخلی کاربر برداشته شد.")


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
    elif str(settings.get("group_owner_id") or "") == str(user_id):
        rank = "👑 مالک داخلی همین گروه"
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


async def _check_soroush_channel_membership(user_id: int, channel: str) -> bool | None:
    """Verify membership, preferring direct permissions and falling back to member listing."""
    key = (int(user_id), channel)
    now = time.monotonic()
    cached = _SPLUS_MEMBERSHIP_CACHE.get(key)
    if cached and now - cached[0] < _SPLUS_MEMBERSHIP_CACHE_TTL:
        return cached[1]

    client = getattr(bot, "client", None)
    if client is None:
        return None

    # Telethon's get_permissions() issues channels.GetParticipantRequest. The
    # Soroush server currently answers NOT_SUPPORTED for that RPC, so retain it
    # as a fast path but fall back to SplusLib's documented member-list method.
    checker = getattr(client, "get_permissions", None)
    if callable(checker):
        try:
            permissions = await asyncio.wait_for(checker(channel, int(user_id)), timeout=3.0)
            if permissions is not None:
                is_member = not bool(
                    getattr(permissions, "has_left", False)
                    or getattr(permissions, "is_banned", False)
                )
                _SPLUS_MEMBERSHIP_CACHE[key] = (now, is_member)
                return is_member
        except Exception as exc:
            error_name = type(exc).__name__.casefold()
            if "notparticipant" in error_name:
                _SPLUS_MEMBERSHIP_CACHE[key] = (now, False)
                return False
            logger.info(
                "Soroush direct membership check unavailable; trying member list: channel=%s error_type=%s",
                channel, type(exc).__name__,
            )

    list_members = getattr(client, "get_chat_members", None)
    if callable(list_members):
        try:
            # SplusLib uses the channel participant-list API here. Cap the scan
            # to avoid an unbounded request for very large public channels.
            members = await asyncio.wait_for(list_members(channel, limit=1000), timeout=3.0)
            if not isinstance(members, (list, tuple)):
                return None
            wanted = str(int(user_id))
            for member in members:
                if isinstance(member, dict) and str(member.get("id") or "") == wanted:
                    _SPLUS_MEMBERSHIP_CACHE[key] = (now, True)
                    return True
            # Only a short result proves absence; a full capped page may omit
            # an older member, so report unknown rather than rejecting them.
            if len(members) < 1000:
                _SPLUS_MEMBERSHIP_CACHE[key] = (now, False)
                return False
            logger.info(
                "Soroush member-list check reached its safety cap: channel=%s",
                channel,
            )
        except Exception as exc:
            logger.info(
                "Soroush member-list membership check unavailable: channel=%s error_type=%s",
                channel, type(exc).__name__,
            )
    return None


async def _soroush_membership_gate(message: Any, text: str) -> bool:
    """Channel membership is optional; never block private or group messages."""
    return True


async def date_feature(message) -> None:
    await message.reply("📅 تاریخ شمسی تهران: " + persian_date_text())


async def time_feature(message) -> None:
    await message.reply("🕒 ساعت تهران: " + tehran_time_text(seconds=True))


async def start_group_voice_call(message) -> None:
    if not await _need_mod(message):
        return
    settings = get_group_settings(_chat_id(message))
    existing = str(settings.get("voice_call_slug") or "").strip()
    if existing:
        await message.reply(
            "📞 یک تماس FOXY از قبل برای این گروه ثبت شده است. "
            f"لینک تماس: https://splus.ir/meet/{existing}\nبرای پایان، «قطع کال» را بفرست."
        )
        return
    client = getattr(bot, "client", None)
    create_call = getattr(client, "create_group_call", None)
    if not callable(create_call):
        await message.reply("ساخت تماس گروهی در نسخهٔ متصل کتابخانه در دسترس نیست.")
        return
    try:
        title = str(getattr(getattr(message, "chat", None), "title", None) or "تماس گروه FOXY")
        call = await create_call(title=f"FOXY | {title}"[:80], chat_id=_chat_id(message))
        if not isinstance(call, dict):
            await message.reply("ساخت تماس گروهی ناموفق بود؛ سرویس تماس اطلاعاتی برنگرداند.")
            return
        slug = str(call.get("slug") or call.get("invite_hash") or "").strip()
        link = str(call.get("meet_link") or call.get("invite_link") or "").strip()
        if not slug or not link.startswith("https://splus.ir/meet/"):
            await message.reply("تماس ساخته شد، اما لینک معتبر تماس دریافت نشد؛ لینک منتشر نشد.")
            return
        set_group_setting(_chat_id(message), "voice_call_slug", slug)
        log_action(_chat_id(message), _uid(message), None, "voice-call-start", slug)
        await message.reply(
            "📞 لینک تماس گروهی FOXY ساخته شد!\n"
            f"برای پیوستن، لینک را باز کن: {link}\n"
            "اعضا باید خودشان لینک را باز کنند و وارد تماس شوند.\n"
            "برای پایان تماس بنویس «قطع کال»."
        )
    except Exception as exc:
        logger.warning("Soroush group call creation failed (%s)", type(exc).__name__)
        await message.reply("ساخت تماس گروهی انجام نشد؛ اتصال حساب یا دسترسی تماس را بررسی کن.")


async def end_group_voice_call(message) -> None:
    if not await _need_mod(message):
        return
    settings = get_group_settings(_chat_id(message))
    slug = str(settings.get("voice_call_slug") or "").strip()
    if not slug:
        await message.reply("برای این گروه تماس فعالی که FOXY ساخته باشد ثبت نشده است.")
        return
    client = getattr(bot, "client", None)
    end_call = getattr(client, "end_group_call", None)
    if not callable(end_call):
        await message.reply("پایان‌دادن تماس از طریق نسخهٔ متصل کتابخانه در دسترس نیست.")
        return
    try:
        result = await end_call(slug=slug)
        if result is False:
            await message.reply("پایان تماس توسط سرویس تأیید نشد؛ تماس همچنان ثبت می‌ماند.")
            return
        set_group_setting(_chat_id(message), "voice_call_slug", "")
        log_action(_chat_id(message), _uid(message), None, "voice-call-end", slug)
        await message.reply("📴 تماس گروهی FOXY پایان یافت.")
    except Exception as exc:
        logger.warning("Soroush group call end failed (%s)", type(exc).__name__)
        await message.reply("پایان تماس گروهی ناموفق بود؛ دوباره امتحان کن.")


async def set_group_speaker(message, enabled: bool) -> None:
    if not await _need_mod(message):
        return
    set_group_setting(_chat_id(message), "speaker_enabled", 1 if enabled else 0)
    log_action(_chat_id(message), _uid(message), None, "speaker", "on" if enabled else "off")
    await message.reply(
        "🗣 سخنگوی هوشمند گروه روشن شد."
        if enabled else
        "🔕 سخنگو برای ۶۰ دقیقه خاموش شد و بعد از آن خودکار روشن می‌شود. فیلترهای مدیریتی همچنان فعال‌اند."
    )


_GROUP_REPLY_STYLES = {
    "polite": "مودب",
    "casual": "خودمانی",
    "brief": "کم‌حرف",
    "verbose": "پرحرف",
    "fun": "شوخ",
    "default": "پیش‌فرض (بدون لحن اختصاصی)",
}


async def set_group_reply_style(message: Any, style: str) -> None:
    """Save a group-local writing style; only authorized group managers can change it."""
    if not await _need_mod(message):
        return
    selected = str(style or "").strip().casefold()
    if selected not in _GROUP_REPLY_STYLES:
        await message.reply("این حالت نوشتاری شناخته‌شده نیست.")
        return
    set_group_setting(_chat_id(message), "reply_style", selected)
    log_action(_chat_id(message), _uid(message), None, "reply-style", selected)
    if selected == "default":
        await message.reply(
            "🌙 لحن اختصاصی فاکسی خاموش شد و به لحن پیش‌فرض برگشت. "
            "این دستور، سخنگوی گروه را خاموش نمی‌کند. 🦊"
        )
    else:
        await message.reply(
            f"✍️ حالت نوشتاری گروه روی «{_GROUP_REPLY_STYLES[selected]}» تنظیم شد. "
            "این تغییر برای پاسخ‌های هوش مصنوعی همین گروه ذخیره شد. 🦊"
        )


async def show_group_reply_style(message: Any) -> None:
    if not _is_group(message):
        await message.reply("این تنظیم فقط داخل گروه معنا دارد.")
        return
    settings = get_group_settings(_chat_id(message))
    selected = str(settings.get("reply_style") or "casual").strip().casefold()
    label = _GROUP_REPLY_STYLES.get(selected, _GROUP_REPLY_STYLES["casual"])
    await message.reply(f"✍️ حالت نوشتاری فعلی فاکسی در این گروه: «{label}» 🦊")


async def set_group_ai_mode(message, enabled: bool) -> None:
    """Toggle a five-minute AI session for this sender without changing group-wide speaker settings."""
    user_id = _uid(message)
    chat_id = _chat_id(message)
    if user_id is None or not chat_id:
        await message.reply("شناسهٔ گفتگو یا کاربر برای تغییر حالت هوش مصنوعی در دسترس نیست.")
        return

    # This setting belongs to one sender, not to the whole group. It is therefore
    # safe for any member to manage their own five-minute AI session.
    if enabled:
        set_pending_ai("soroush", chat_id, user_id, ttl_seconds=300)
        action = "on"
    else:
        disable_ai_mode("soroush", chat_id, user_id)
        action = "off"

    if _is_group(message):
        log_action(chat_id, user_id, None, "ai-mode", action)

    if enabled:
        await message.reply(
            "🧠 حالت هوش مصنوعی برای ۵ دقیقه فقط برای خودت فعال شد. "
            "پیام‌های بعدی‌ات در همین گفتگو با هوش مصنوعی پاسخ داده می‌شوند. "
            "برای برگشت زودتر، بنویس «فاکسی خاموش». 🦊"
        )
    else:
        await message.reply(
            "🌙 حالت هوش مصنوعی تو خاموش شد؛ پاسخ‌های عادی و فرمان‌های فاکسی طبق تنظیمات گروه ادامه دارند. 🦊"
        )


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




async def _send_soroush_install_gif(message: Any) -> bool:
    """Send the bundled FOXY install GIF through the authenticated Soroush account."""
    asset = Path(__file__).resolve().parent / "assets" / "foxy_installed.gif"
    client = getattr(bot, "client", None)
    sender = getattr(client, "send_file", None)
    if not asset.is_file() or not callable(sender):
        logger.warning("Soroush installation GIF is unavailable")
        return False
    try:
        await sender(_chat_id(message), str(asset), progress=False)
        return True
    except Exception as exc:
        logger.warning("Soroush installation GIF upload failed (%s)", type(exc).__name__)
        return False


async def install_group(message) -> None:
    """Activate FOXY once per group; the installer becomes this group's internal owner."""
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
            set_group_setting(chat_id, "speaker_enabled", 1)
            await message.reply(
                "✅ FOXY از قبل در این گروه نصب شده بود؛ پاسخ‌گویی هوشمند دوباره روشن شد. 🦊"
            )
        else:
            await message.reply(
                "ℹ️ FOXY قبلاً در این گروه نصب شده است؛ مالک داخلی گروه تغییر نکرده."
            )
        return

    set_group_setting(chat_id, "speaker_enabled", 1)
    set_group_setting(chat_id, "welcome_enabled", 1)
    sender = getattr(message, "from_user", None)
    owner_name = (
        getattr(sender, "full_name", None)
        or getattr(sender, "first_name", None)
        or str(user_id)
    )
    await message.reply(
        "🦊 سلام! من FOXY AI هستم و با موفقیت در این گروه نصب شدم.\n\n"
        f"👑 رئیست کیه؟ «{owner_name}»؛ چون اولین نفر «نصب» را فرستاد، مالک داخلی FOXY در این گروه ثبت شد.\n"
        "🛡 این نقش فقط برای تنظیمات داخلی FOXY است و مدیر واقعی پیام‌رسان را تغییر نمی‌دهد.\n"
        "🤖 پاسخ‌گویی هوشمند روشن شد و متن و کپشن پیام‌های دریافتی گروه را پردازش می‌کنم.\n"
        "🔐 اطلاع به اعضا: متن و کپشن پیام‌هایی که FOXY دریافت می‌کند برای تولید پاسخ به سرویس هوش مصنوعی متصل ارسال و در تاریخچه گفتگو نگهداری می‌شود؛ اطلاعات خصوصی نفرستید.\n"
        "📎 رسانه‌های بدون کپشن دریافت می‌شوند، اما موتور متنی فعلی محتوای عکس، صدا و ویدئو را تحلیل نمی‌کند.\n"
        "🎮 بازی‌های گروهی: «بازی حدس عدد» و «بازی کلمات».\n"
        "برای راهنما بنویس «راهنما». 🦊✨"
    )
    await _send_soroush_install_gif(message)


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
    """Start a five-minute transfer of this group's internal FOXY ownership."""
    current_owner = _uid(message)
    chat_id = str(_chat_id(message))
    settings = get_group_settings(chat_id)
    recorded_owner = str(settings.get("group_owner_id") or "")
    if current_owner is None or (
        not _is_owner(current_owner) and recorded_owner != str(current_owner)
    ):
        await message.reply("فقط مالک داخلی همین گروه یا مالک اصلی FOXY می‌تواند انتقال مالکیت را شروع کند.")
        return
    # When the global owner starts the first local transfer, establish the
    # local owner first so the recipient's later confirmation can be verified.
    if not recorded_owner and _is_owner(current_owner):
        set_group_setting(chat_id, "group_owner_id", str(current_owner))
        recorded_owner = str(current_owner)
    target_id = _target_id_with_argument(message)
    if target_id is None or int(target_id) == int(current_owner):
        await message.reply("برای انتقال مالکیت، روی پیام عضو مقصد ریپلای کن.")
        return
    token = secrets.token_urlsafe(7).replace("-", "").replace("_", "")[:10]
    _PENDING_OWNER_TRANSFERS[token] = (
        chat_id, int(current_owner), int(target_id), time.monotonic() + 300
    )
    await message.reply(
        f"درخواست انتقال مالکیت داخلی این گروه برای شناسهٔ {target_id} ساخته شد.\n"
        "برای تأیید، همان عضو باید در همین گروه بفرستد:\n"
        f"تأیید انتقال مالکیت {token}\n"
        "این کد پس از ۵ دقیقه منقضی می‌شود؛ مالک سراسری ربات تغییر نمی‌کند."
    )


async def confirm_owner_transfer(message) -> None:
    actor_id = _uid(message)
    chat_id = str(_chat_id(message))
    raw_args = _args(message).strip()
    token = raw_args.split(maxsplit=1)[0] if raw_args else ""
    pending = _PENDING_OWNER_TRANSFERS.get(token)
    if not pending:
        await message.reply("درخواست انتقال منقضی یا نامعتبر است.")
        return
    pending_chat, old_owner, new_owner, expires_at = pending
    if pending_chat != chat_id:
        await message.reply("این درخواست فقط در همان گروهی که ساخته شده قابل تأیید است.")
        return
    if time.monotonic() > expires_at:
        _PENDING_OWNER_TRANSFERS.pop(token, None)
        await message.reply("مهلت این درخواست تمام شده است.")
        return
    if actor_id is None or int(actor_id) != new_owner:
        await message.reply("فقط عضو انتخاب‌شده می‌تواند انتقال مالکیت را تأیید کند.")
        return
    settings = get_group_settings(chat_id)
    if str(settings.get("group_owner_id") or "") != str(old_owner):
        _PENDING_OWNER_TRANSFERS.pop(token, None)
        await message.reply("مالک فعلی گروه تغییر کرده؛ درخواست انتقال لغو شد.")
        return
    set_group_setting(chat_id, "group_owner_id", str(new_owner))
    _PENDING_OWNER_TRANSFERS.pop(token, None)
    log_action(chat_id, actor_id, new_owner, "group-owner-transfer", "confirmed")
    await message.reply(
        f"👑 مالکیت داخلی FOXY در این گروه به شناسهٔ {new_owner} منتقل شد. مالک سراسری ربات دست‌نخورده ماند."
    )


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


async def local_entertainment_feature(message, kind: str) -> None:
    """Serve short Persian entertainment replies locally, without AI or repeated recent picks."""
    if kind == "dua":
        try:
            reply = await prayer_ayah(_args(message), _chat_id(message))
        except QuranServiceError as exc:
            reply = f"⚠️ {exc}"
        await message.reply(reply)
        return
    await message.reply(get_entertainment_reply(kind, _chat_id(message)))


async def quran_surah_feature(message) -> None:
    try:
        reply = await render_surah_request(_args(message))
    except QuranServiceError as exc:
        reply = f"⚠️ {exc}"
    await message.reply(reply)


async def quran_surahs_feature(message) -> None:
    await message.reply(render_surah_list())


async def quran_ayah_feature(message) -> None:
    try:
        reply = await render_ayah_request(_args(message))
    except QuranServiceError as exc:
        reply = f"⚠️ {exc}"
    await message.reply(reply)


async def quran_random_ayah_feature(message) -> None:
    try:
        record = await random_ayah(_chat_id(message))
        reply = format_ayah(record, "🎲 آیهٔ تصادفی از میان تمام ۶۲۳۶ آیهٔ قرآن")
    except QuranServiceError as exc:
        reply = f"⚠️ {exc}"
    await message.reply(reply)


async def download_replied_file(message) -> None:
    """Download a replied-to Soroush media message and resend it safely."""
    reply_proxy = getattr(message, "reply_to_message", None)
    source = getattr(reply_proxy, "raw", reply_proxy)
    client = getattr(message, "client", None)
    if source is None:
        await message.reply("📥 برای دریافت فایل، روی پیامِ دارای عکس، ویدئو، صدا یا فایل پاسخ بده و «دانلود» را بفرست.")
        return
    if client is None or not callable(getattr(client, "download_media", None)) or not callable(getattr(client, "send_file", None)):
        await message.reply("⚠️ دریافت فایل در این اتصال سروش در دسترس نیست؛ اتصال حساب و دسترسی فایل را بررسی کن.")
        return

    media = getattr(source, "media", None)
    file_info = getattr(source, "file", None)
    media_fields = ("photo", "video", "document", "audio", "voice", "animation", "sticker", "file")
    has_media = bool(media or file_info) or any(
        getattr(source, key, None) not in (None, False, "", [], {}) for key in media_fields
    )
    if not has_media:
        await message.reply("پیام انتخاب‌شده فایل یا رسانهٔ قابل دریافت ندارد.")
        return

    known_size = getattr(file_info, "size", None) or getattr(source, "file_size", None)
    max_bytes = 50 * 1024 * 1024
    try:
        if known_size is not None and int(known_size) > max_bytes:
            await message.reply("حجم این فایل از سقف ۵۰ مگابایت بیشتر است.")
            return
    except (TypeError, ValueError):
        pass

    filename = (
        getattr(file_info, "name", None)
        or getattr(source, "file_name", None)
        or getattr(source, "filename", None)
        or "foxy_download.bin"
    )
    filename = Path(str(filename).replace(chr(92), "/")).name
    filename = re.sub(r"[\x00-\x1f]", "_", filename).strip(". ")[:120] or "foxy_download.bin"
    status_message = None
    try:
        status_message = await message.reply("⬇️ فاکسی در حال دریافت فایل است...")
        chat_id = getattr(message, "chat_id", None) or _chat_id(message)
        reply_to_id = getattr(message, "message_id", None) or getattr(message, "id", None)
        with tempfile.TemporaryDirectory(prefix="foxy-soroush-download-") as folder:
            destination = Path(folder) / filename
            downloaded = await client.download_media(source, file_path=str(destination))
            downloaded_path = Path(str(downloaded)) if downloaded else destination
            if not downloaded_path.is_file():
                downloaded_path = destination
            if not downloaded_path.is_file():
                raise FileNotFoundError("Soroush media download produced no file")
            actual_size = downloaded_path.stat().st_size
            if actual_size > max_bytes:
                await message.reply("حجم فایل از سقف ۵۰ مگابایت بیشتر است؛ فایل ارسال نشد.")
                return
            await client.send_file(
                chat_id,
                str(downloaded_path),
                caption="📥 نسخهٔ دریافت‌شده از پیام",
                reply_to=reply_to_id,
                progress=False,
            )
        logger.info("Soroush replied-file download completed: bytes=%s", actual_size)
        if status_message is not None:
            try:
                await status_message.delete()
            except Exception:
                pass
    except Exception as exc:
        logger.warning("Soroush replied-file download failed (%s)", type(exc).__name__)
        notice = "❌ دریافت یا ارسال فایل ناموفق بود. ممکن است رسانه در دسترس نباشد یا نوع آن پشتیبانی نشود."
        if status_message is not None:
            try:
                await status_message.edit_text(notice)
                return
            except Exception:
                pass
        await message.reply(notice)


async def _dispatch_persian_menu(message, raw_text: str) -> bool:
    """Route old slash commands and Persian labels to the same guarded handlers."""
    raw = str(raw_text or "").strip()
    if raw.startswith("/"):
        parts = raw.split(maxsplit=1)
        command = parts[0].split("@", 1)[0].casefold()
        args = parts[1] if len(parts) > 1 else ""
        proxy = _LocalizedMessageProxy(message, args)
        slash_handlers = {
            "/start": start, "/channels": channels_command, "/updates": channels_command,
            "/telegram": telegram_link, "/verify": verify_access, "/myid": myid,
            "/help": help_command, "/commands": help_command, "/about": about,
            "/dbstatus": db_status, "/joke": joke, "/poll": poll_command,
            "/vote": vote_command, "/pollresults": poll_results_command,
            "/pollclose": poll_close_command, "/profile": profile_command,
            "/idea": idea_command, "/ideas": ideas_command, "/ideadone": idea_done_command,
            "/challenge": challenge_command, "/ask": ask, "/ai": ask,
            "/search": search_command, "/research": research_command,
            "/remember": remember, "/memory": memory, "/forget": forget,
            "/anecdote": lambda m: local_entertainment_feature(m, "memory"),
            "/dua": lambda m: local_entertainment_feature(m, "dua"),
            "/quran": quran_surah_feature, "/surahs": quran_surahs_feature,
            "/ayah": quran_ayah_feature, "/randomayah": quran_random_ayah_feature,
            "/download": download_replied_file,
            "/clearhistory": clearhistory,
            "/suggest": suggest, "/suggestions": suggestions, "/approve": approve_suggestion,
            "/reject": reject_suggestion, "/admin": admin_panel, "/grouphelp": admin_panel,
            "/antilink": antilink, "/antispam": antispam, "/antirepeat": antirepeat,
            "/badwords": badwords, "/report": report_message, "/announce": announce,
            "/setrules": setrules, "/rules": rules, "/warn": warn, "/warnings": warnings,
            "/clearwarns": clearwarns, "/del": delete_replied, "/pin": pin_replied,
            "/unpin": unpin_replied, "/modlog": modlog, "/groupstats": groupstats,
            "/status": status, "/game": foxy_game_command, "/minigame": foxy_game_command,
            "/install": install_group, "/installgroup": install_group,
            "/numbergame": group_number_game, "/wordgame": group_word_game,
            "/date": date_feature, "/time": time_feature,
            "/ban": soft_ban_user, "/unban": soft_unban_user,
            "/voicecall": start_group_voice_call, "/endvoicecall": end_group_voice_call,
            "/groupstats": group_stats_top,
            "/ownertransfer": transfer_group_owner, "/acceptowner": confirm_owner_transfer,
            "/confirmowner": confirm_owner_transfer,
        }
        handler = slash_handlers.get(command)
        if handler is not None:
            await handler(proxy)
            return True
        if command == "/aimode":
            value = args.strip().casefold()
            if value in {"on", "1", "روشن", "فعال"}:
                await set_group_ai_mode(proxy, True)
            elif value in {"off", "0", "خاموش", "غیرفعال"}:
                await set_group_ai_mode(proxy, False)
            else:
                await message.reply("استفاده: /aimode on یا /aimode off")
            return True
        if command in {"/speaker", "/groupadmin"}:
            value = args.strip().casefold()
            if command == "/speaker":
                await set_group_speaker(proxy, value in {"on", "1", "روشن", "فعال"})
            elif value in {"add", "on", "افزودن"}:
                await manage_group_admin(proxy, True)
            elif value in {"remove", "off", "حذف"}:
                await manage_group_admin(proxy, False)
            else:
                await message.reply("استفاده: /groupadmin add یا /groupadmin remove")
            return True
        if command in {"/lock", "/unlock"}:
            key = args.strip()
            lock_key = _LOCK_ALIASES.get(key, key)
            await group_lock_control(proxy, "lock" if command == "/lock" else "unlock", lock_key)
            return True
        return False
    text = _normalize_menu_text(raw)

    # Accept both «قفل فیلم» and «فیلم قفل» forms.
    lock_instruction = parse_lock_instruction(raw)
    if lock_instruction:
        action, lock_key = lock_instruction
        await group_lock_control(message, action, lock_key)
        return True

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
        ("چیستان", lambda m: local_entertainment_feature(m, "riddle"), "none"),
        ("معما", lambda m: local_entertainment_feature(m, "riddle"), "none"),
        ("برای من دعا کن", lambda m: local_entertainment_feature(m, "dua"), "none"),
        ("یه دعا بگو", lambda m: local_entertainment_feature(m, "dua"), "none"),
        ("دعا کن", lambda m: local_entertainment_feature(m, "dua"), "none"),
        ("دعا", lambda m: local_entertainment_feature(m, "dua"), "args"),
        ("انگیزشی", lambda m: local_entertainment_feature(m, "motivation"), "none"),
        ("متن انگیزشی", lambda m: local_entertainment_feature(m, "motivation"), "none"),
        ("خاطره", lambda m: local_entertainment_feature(m, "memory"), "none"),
        ("پ ن پ", lambda m: local_entertainment_feature(m, "pnp"), "none"),
        ("تکست", lambda m: local_entertainment_feature(m, "text"), "none"),
        ("خطبه", lambda m: local_entertainment_feature(m, "sermon"), "none"),
        ("حالت کنونی", show_group_reply_style, "none"),
        ("حالت مودب", lambda m: set_group_reply_style(m, "polite"), "none"),
        ("حالت خودمانی", lambda m: set_group_reply_style(m, "casual"), "none"),
        ("حالت کم حرف", lambda m: set_group_reply_style(m, "brief"), "none"),
        ("حالت کم‌حرف", lambda m: set_group_reply_style(m, "brief"), "none"),
        ("حالت پرحرف", lambda m: set_group_reply_style(m, "verbose"), "none"),
        ("حالت شوخ", lambda m: set_group_reply_style(m, "fun"), "none"),
        ("حالت شوخ و سرگرم کننده", lambda m: set_group_reply_style(m, "fun"), "none"),
        ("حالت خاموش", lambda m: set_group_reply_style(m, "default"), "none"),
        ("فاکسی هوش مصنوعی روشن", lambda m: set_group_ai_mode(m, True), "none"),
        ("فاکسی هوش مصنوعی خاموش", lambda m: set_group_ai_mode(m, False), "none"),
        ("فاکسی خاموش", lambda m: set_group_ai_mode(m, False), "none"),
        ("هوش مصنوعی روشن", lambda m: set_group_ai_mode(m, True), "none"),
        ("هوش مصنوعی خاموش", lambda m: set_group_ai_mode(m, False), "none"),
        ("بازی حدس عدد", group_number_game, "none"),
        ("بازی کلمات", group_word_game, "none"),
        ("ادمین کردن", lambda m: manage_group_admin(m, True), "none"),
        ("حذف ادمین", lambda m: manage_group_admin(m, False), "none"),

        ("خوشامدگویی روشن", lambda m: set_group_welcome(m, True), "none"),
        ("خوشامدگویی خاموش", lambda m: set_group_welcome(m, False), "none"),
        ("نصب", install_group, "none"),
        ("ادمین کردن", lambda m: manage_group_admin(m, True), "none"),
        ("حذف ادمین", lambda m: manage_group_admin(m, False), "none"),
        ("بازی حدس عدد", group_number_game, "none"),
        ("بازی کلمات", group_word_game, "none"),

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
        ("شوخی", joke, "args"),
        ("شناسه من", myid, "none"),
        ("وضعیت پایگاه داده", db_status, "none"),
        ("یادداشت ها", memory, "none"),
        ("ذخیره یادداشت", remember, "args"),
        ("فراموشی", forget, "none"),
        ("پاک کردن تاریخچه", clearhistory, "none"),
        ("پیشنهاد دانش", suggest, "args"),
        ("تأیید پیشنهاد", approve_suggestion, "args"),
        ("رد پیشنهاد", reject_suggestion, "args"),
        ("پیشنهادها", suggestions, "none"),
        ("پنل مدیریت", admin_panel, "none"),
        ("قوانین", rules, "none"),
        ("تنظیم قوانین", setrules, "args"),
        ("اخطار", warn, "none"),
        ("تعداد اخطار", warnings, "none"),
        ("حذف اخطار", clearwarns, "none"),
        ("پاک کردن اخطار", clearwarns, "none"),
        ("پاک کردن اخطارها", clearwarns, "none"),
        ("بن", soft_ban_user, "none"),
        ("آن بن", soft_unban_user, "none"),
        ("آنبن", soft_unban_user, "none"),
        ("تاریخ", date_feature, "none"),
        ("زمان", time_feature, "none"),
        ("ساعت", time_feature, "none"),
        ("کال", start_group_voice_call, "none"),
        ("قطع کال", end_group_voice_call, "none"),
        ("حذف پیام", delete_replied, "none"),
        ("سنجاق پیام", pin_replied, "none"),
        ("برداشتن سنجاق", unpin_replied, "none"),
        ("گزارش مدیریت", modlog, "none"),
        ("آمار گروه", group_stats_top, "none"),
        ("آمار گپ", group_stats_top, "none"),
        ("مقام", group_rank, "none"),
        ("آمارم", group_stats_person, "none"),
        ("جوک", joke, "args"),
        ("آمار", group_stats_person, "none"),
        ("لقبم", lambda m: show_group_profile(m, "nicknames", "لقب"), "none"),
        ("اصلم", lambda m: show_group_profile(m, "originals", "اصل"), "none"),
        ("انتقال مالکیت", transfer_group_owner, "none"),
        ("تأیید انتقال مالکیت", confirm_owner_transfer, "args"),
        ("تایید انتقال مالکیت", confirm_owner_transfer, "args"),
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
        ("سخنگو روشن", lambda m: set_group_speaker(m, True), "none"),
        ("سخنگو خاموش", lambda m: set_group_speaker(m, False), "none"),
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
            "/anecdote": lambda m: local_entertainment_feature(m, "memory"),
            "/dua": lambda m: local_entertainment_feature(m, "dua"),
            "/quran": quran_surah_feature, "/surahs": quran_surahs_feature,
            "/ayah": quran_ayah_feature, "/randomayah": quran_random_ayah_feature,
            "/download": download_replied_file,
            "/forget": forget,
            "/clearhistory": clearhistory,
            "/suggest": suggest,
            "/suggestions": suggestions,
            "/approve": approve_suggestion,
            "/reject": reject_suggestion,
            "/dbstatus": db_status,
            "/admin": admin_panel,
            "/rules": rules,
            "/date": date_feature,
            "/time": time_feature,
            "/ban": soft_ban_user,
            "/unban": soft_unban_user,
            "/voicecall": start_group_voice_call,
            "/endvoicecall": end_group_voice_call,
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
    # Record only command names, never the message body or account identifiers.
    resolved_command = resolve_persian_command(text) if text else None
    slash_command = (
        text.split(maxsplit=1)[0].split("@", 1)[0].casefold()
        if text.startswith("/") else ""
    )
    entered_command = slash_command or (resolved_command[0] if resolved_command else "")
    if entered_command:
        try:
            await asyncio.to_thread(
                record_platform_event, "soroush", "command",
                command=entered_command, status="received",
            )
        except Exception as exc:
            logger.debug("FOXY diagnostics write failed (%s)", type(exc).__name__)
    # Mandatory channel membership was explicitly disabled by the owner.
    # Do not block private or group messages on channel membership checks.
    if _is_group(message):
        sender = getattr(message, "from_user", None)
        if user_id is None or bool(getattr(sender, "is_bot", False)):
            return
        group_settings = get_group_settings(chat_id)
        if not int(group_settings.get("group_installed") or 0):
            resolved_install = resolve_persian_command(text)
            slash_name = text.split(maxsplit=1)[0].split("@", 1)[0].casefold() if text.startswith("/") else ""
            if slash_name in {"/install", "/installgroup"} or (resolved_install and resolved_install[0] == "/install"):
                await install_group(message)
            else:
                explicitly_addressed = bool(
                    text and extract_wake_prompt(text, mention_names=("foxy",)) is not None
                )
                if text and (chat_id not in _GROUP_INSTALL_NOTICE_SENT or explicitly_addressed):
                    try:
                        await message.reply(
                            "🦊 من به این گروه دسترسی دارم، اما هنوز در آن فعال نشده‌ام.\n"
                            "برای راه‌اندازی، فقط عبارت «نصب» را داخل گروه بفرست؛ "
                            "بعد از پیام تأیید، پاسخ‌گویی هوشمند فعال می‌شود."
                        )
                        _GROUP_INSTALL_NOTICE_SENT.add(chat_id)
                        logger.info(
                            "Soroush group activation notice delivered: explicitly_addressed=%s",
                            explicitly_addressed,
                        )
                    except Exception:
                        logger.exception("Could not send Soroush group activation notice")
            return
        if resolved_command and resolved_command[0] == "/install":
            await install_group(message)
            return
        if text and not entered_command and user_id is not None:
            try:
                await asyncio.to_thread(
                    maybe_capture_knowledge_suggestion, text, int(user_id), "soroush"
                )
            except Exception as exc:
                logger.debug("Soroush learning suggestion capture skipped (%s)", type(exc).__name__)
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
        if text.startswith("/") and await _dispatch_persian_menu(message, text):
            return
        if not text.startswith("/"):
            if text and await _dispatch_persian_menu(message, text):
                return
        if text and await answer_foxy_game_text(message, text):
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
        replied = getattr(message, "reply_to_message", None)
        replied_user = getattr(replied, "from_user", None) if replied is not None else None
        account_id = getattr(message, "account_id", None)
        replied_to_foxy = bool(
            replied_user is not None
            and account_id is not None
            and str(getattr(replied_user, "id", "")) == str(account_id)
        )
        prompt = extract_wake_prompt(
            text,
            mention_names=("foxy",),
            replied_to_bot=replied_to_foxy,
        )
        explicitly_addressed = prompt is not None
        activation, ai_prompt = process_ai_activation(
            text, "soroush", chat_id, user_id
        )
        logger.info(
            "Soroush group route check: explicitly_addressed=%s activation=%s speaker_enabled=%s",
            prompt is not None, activation, bool(settings.get("speaker_enabled", 1)),
        )
        if activation == "disabled":
            await message.reply("🌙 حالت هوش مصنوعی خاموش شد؛ فاکسی به حالت عادی برگشت. 🦊")
            return
        if activation == "armed":
            await message.reply("🧠 حالت هوش مصنوعی برای ۵ دقیقه فقط برای خودت فعال شد؛ درخواستت را بفرست. 🦊")
            return
        if activation == "run":
            # A sender-scoped AI session remains independent from the group speaker switch.
            prompt = ai_prompt or ""
        else:
            if not bool(settings.get("speaker_enabled", 1)):
                if prompt is not None:
                    await message.reply("🔕 سخنگوی عادی این گروه خاموش است. برای روشن‌کردن، مدیر گروه باید «سخنگو روشن» را بفرستد.")
                else:
                    logger.info("Soroush group message ignored: speaker_enabled=false")
                return
            # Ordinary group messages are handled when the group speaker is on.
            prompt = (prompt if prompt is not None else text).strip() or "سلام"
            route, prepared = route_message(prompt)
            if route == "ready" and prepared:
                await _reply_prepared_with_thinking(message, prepared)
                logger.info("Soroush fast reply selected: mode=prepared group=true")
                return
            if not should_auto_answer(prompt):
                logger.info("Soroush group message skipped: low-information text")
                return
            if activation == "blocked" and not explicitly_addressed:
                logger.info("Soroush group AI skipped: sender disabled AI mode")
                return

        allowed, notice = allow_ai_request(chat_id, user_id, group_mode=True)
        if not allowed:
            if notice:
                await message.reply(notice)
            return
        await _reply_group_ai(message, prompt, chat_id, user_id)
        return
    # Persian menu labels are available in private chat too; all slash commands
    # remain as compatibility aliases but are no longer needed by users.
    if user_id is None:
        return
    # Private conversations receive the release note once after a deploy.
    if text.startswith("/"):
        await _dispatch_persian_menu(message, text)
        return
    if text and await _dispatch_persian_menu(message, text):
        return
    if text and await answer_foxy_game_text(message, text):
        return
    if text and not text.startswith("چالش") and has_pending_challenge(chat_id):
        sender = getattr(message, "from_user", None)
        display_name = getattr(sender, "full_name", None) or getattr(sender, "first_name", None) or str(user_id)
        await message.reply(handle_challenge_answer(chat_id, str(user_id), str(display_name), text))
        return
    if text.startswith("!"):
        explicit_prompt = text[1:].strip()
        if not explicit_prompt:
            await message.reply("بعد از ! متن سؤال را بنویس.")
            return
        await _run_private_ai(message, explicit_prompt, chat_id, user_id)
        return
    activation, ai_prompt = process_ai_activation(text, "soroush", chat_id, user_id)
    if activation == "disabled":
        await message.reply("🌙 حالت هوش مصنوعی خاموش شد؛ فاکسی به حالت عادی برگشت. 🦊")
        return
    if activation == "armed":
        await message.reply("🧠 حالت هوش مصنوعی برای ۵ دقیقه فعال شد؛ سؤال یا درخواستت را بفرست. 🦊")
        return
    if activation == "run":
        await _run_private_ai(message, ai_prompt or "", chat_id, user_id)
        return
    route, prepared = route_message(text)
    if route == "ready" and prepared:
        await _reply_prepared_with_thinking(message, prepared)
        logger.info("Soroush fast reply selected: mode=prepared private=true")
        return
    if activation == "blocked":
        return
    if should_auto_answer(text):
        await _run_private_ai(message, text, chat_id, user_id)
    return


async def _run_private_ai(message: Any, prompt: str, chat_id: str, user_id: int) -> None:
    if not prompt.strip():
        await message.reply("سؤالت را بعد از دستور «فاکسی هوش مصنوعی» بنویس.")
        return
    thinking_message = await message.reply("🧠✨ فاکسی داره فکر می‌کنه...")
    final_text = ""
    try:
        final_text = (await ai_answer(chat_id, user_id, prompt))[:3800]
    except RuntimeError as exc:
        if str(exc) == "AI_NOT_CONFIGURED":
            final_text = "قابلیت هوش مصنوعی هنوز تنظیم نشده است. مدیر باید AI_API_KEY و AI_MODEL را در تنظیمات سرور وارد کند."
        else:
            logger.warning("AI chat failed: %s", exc)
            final_text = "⚠️ ارتباط با سرویس هوش مصنوعی برقرار نشد؛ کمی بعد دوباره امتحان کن."
    except Exception as exc:
        logger.exception("Unexpected AI chat error: %r", exc)
        final_text = "⚠️ پردازش این پیام کامل نشد. لطفاً دوباره تلاش کن."
    finish_mode = await _finish_thinking_message(message, thinking_message, final_text)
    if final_text and finish_mode != "edited":
        await message.reply(final_text)


if __name__ == "__main__":
    raise SystemExit("ربات توکنی قدیمی سروش غیرفعال است؛ از UserBot حساب شخصی استفاده کن.")
