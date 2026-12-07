"""Telegram adapter for FOXY AI.

This adapter uses the same AI service and database as the Soroush Plus bot,
while keeping Telegram-specific user/chat identifiers separate.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import httpx
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Iterable

from telegram import BotCommand, BotCommandScopeChat, ChatPermissions, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus, ChatType
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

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
    normalize_group_text, persian_date_text, tehran_time_text, is_suspicious_hang_code,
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
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_OWNER_IDS,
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
    record_group_user_message,
    suggest_knowledge, get_knowledge_suggestions,
    approve_knowledge_suggestion, reject_knowledge_suggestion,
    maybe_capture_knowledge_suggestion, record_platform_event,
    claim_group_install, is_group_manager, set_group_admin,
    set_pending_ai, clear_pending_ai, disable_ai_mode,
)

logger = logging.getLogger("foxy_ai.telegram")
_GROUP_INSTALL_NOTICE_SENT: set[str] = set()

# Native copy-to-clipboard buttons are supported by Telegram Bot API 7.11+.
# Keep the copied payload exact: labels are only visual hints.
_GENERAL_COPY_COMMANDS = (
    "پرسش از فاکسی [سؤال]", "جستجو [موضوع]", "پژوهش [موضوع]", "راهنما",
    "بازی حدس عدد", "بازی کلمات", "چالش روز", "چالش راهنما",
    "چالش جواب [پاسخ]", "چالش رتبه", "جوک", "شوخی",
    "جوک هوش مصنوعی", "شوخی برنامه‌نویسی", "دسته‌های جوک",
    "داستان", "دیالوگ", "دانستنی", "فال", "بیو", "چیستان",
    "انگیزشی", "خاطره", "پ ن پ", "تکست", "خطبه",
    "فهرست سوره‌ها", "سوره [نام]", "سوره [نام] صفحه [شماره]",
    "آیه [شماره سوره]:[شماره آیه]", "آیه تصادفی", "دعا کن",
    "دعای آرامش", "دعای امتحان", "دعای سلامتی", "دعای خانواده",
    "دعای موفقیت", "دعای سفر", "فونت فارسی", "فونت انگلیسی",
    "سعدی", "حدیث", "ارز [نام]", "ارز طلا", "بورس",
    "اوقات شرعی [شهر]", "ذخیره یادداشت [متن]", "یادداشت‌ها",
    "فراموشی یادداشت‌ها", "پاک کردن تاریخچه", "نظرسنجی [پرسش]",
    "رأی [شماره]", "نتیجه نظرسنجی", "بستن نظرسنجی", "پروفایل",
    "آمار من", "راهنمای مدیریت", "نصب",
)

_GROUP_COPY_COMMANDS = (
    "بن", "آن بن", "اخطار", "تعداد اخطار", "حذف اخطار",
    "سکوت", "حذف سکوت", "اخراج", "ویژه", "حذف ویژه", "معاف",
    "حذف معاف", "حذف پیام", "سنجاق پیام", "برداشتن سنجاق", "گزارش",
    "هوش مصنوعی روشن", "هوش مصنوعی خاموش", "حالت مودب",
    "حالت خودمانی", "حالت کم‌حرف", "حالت پرحرف", "حالت شوخ",
    "حالت خاموش", "حالت کنونی", "ضدلینک روشن", "ضدلینک خاموش",
    "ضداسپم روشن", "ضداسپم خاموش", "ضدتکرار روشن",
    "ضدتکرار خاموش", "خوشامدگویی روشن", "خوشامدگویی خاموش",
    "تنظیم پیام خوشامدگویی [متن]", "قفل گروه", "بازکردن قفل گروه",
    "عکس قفل", "لینک قفل", "عکس باز", "لیست قفل",
    "اخطار لینک روشن", "اخطار لینک خاموش", "تنظیم قوانین [متن]",
    "قوانین", "فیلتر واژه اضافه [عبارت]", "فیلتر واژه حذف [عبارت]",
    "فیلتر واژه نمایش", "اطلاعیه [متن]", "گزارش مدیریت",
    "آمار گروه", "اطلاعات گروه", "نظرسنجی [پرسش]", "رأی [شماره]",
    "نتیجه نظرسنجی", "بستن نظرسنجی",
)


def _copy_command_keyboard(commands: Iterable[str]) -> InlineKeyboardMarkup:
    """Create native Telegram buttons that copy each exact Persian command."""
    values = tuple(command for command in commands if command and len(command) <= 256)
    if len(values) > 100:
        raise ValueError("Telegram inline keyboards support at most 100 copy buttons")
    rows = []
    for index in range(0, len(values), 2):
        rows.append([
            InlineKeyboardButton(
                text=f"📋 {command}",
                copy_text=CopyTextButton(text=command),
            )
            for command in values[index:index + 2]
        ])
    return InlineKeyboardMarkup(rows)


# Hosted Telegram Bot API download limit for bots.
MAX_TELEGRAM_DOWNLOAD_BYTES = 20 * 1024 * 1024
_GROUP_LINK_RE = re.compile(r"(?:https?://|www\.|t\.me/|telegram\.me/)", re.IGNORECASE)
_GROUP_RECENT: dict[tuple[int, int], deque[tuple[float, str]]] = defaultdict(deque)
_ADMIN_CACHE: dict[tuple[int, int], tuple[float, bool]] = {}
_ADMIN_CACHE_TTL = 12.0
_PENDING_GROUP_OWNER_TRANSFERS: dict[int, tuple[int, float]] = {}


def _telegram_user_key(user_id: int) -> int:
    """Use negative IDs so Telegram identities cannot collide with Soroush IDs."""
    return -abs(int(user_id))


def _chat_key(chat_id: int) -> str:
    return f"telegram:{chat_id}"


def _group_json_list(settings: dict, key: str) -> list:
    raw = settings.get(key) or "[]"
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return value if isinstance(value, list) else []


def _group_json_map(settings: dict, key: str) -> dict:
    raw = settings.get(key) or "{}"
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _is_owner(user_id: int | None) -> bool:
    return user_id is not None and int(user_id) in TELEGRAM_OWNER_IDS


def _command(update: Update) -> str:
    message = update.effective_message
    if not message or not message.text:
        return ""
    first = message.text.strip().split(maxsplit=1)[0]
    return first.split("@", 1)[0].lower()


def _args(context: ContextTypes.DEFAULT_TYPE) -> str:
    return " ".join(context.args or []).strip()


async def _reply_long(message, text: str) -> None:
    text = (text or "").strip() or "پاسخی برای نمایش وجود ندارد."
    # Stay comfortably below Telegram's 4096-character text limit.
    for start in range(0, len(text), 3900):
        await message.reply_text(text[start:start + 3900], disable_web_page_preview=True)


async def _reply_prepared_with_thinking(message, final_text: str) -> None:
    """Send an instant local response without a temporary thinking bubble."""
    await message.reply_text(final_text)


async def _run_ai(update: Update, prompt: str, *, search_context: str = "", group_mode: bool = False, rate_checked: bool = False) -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not user or not chat:
        return
    if not prompt:
        await message.reply_text("سؤالت را بعد از دستور بنویس. مثال: /ask چرا آسمان آبی است؟")
        return

    started_at = time.monotonic()
    status_message = None
    # A missing send permission must not prevent AI processing. Try the
    # progress message, but always continue to the final-answer attempt.
    try:
        status_message = await message.reply_text("🧠✨ فاکسی داره فکر می‌کنه...")
    except TelegramError as exc:
        logger.warning(
            "Telegram progress message could not be sent (chat_type=%s, error=%s); continuing",
            chat.type, type(exc).__name__,
        )

    final_text = ""
    try:
        final_text = await ai_answer(
            _chat_key(chat.id),
            _telegram_user_key(user.id),
            prompt,
            search_context=search_context,
            group_mode=group_mode,
            rate_checked=rate_checked,
        )
    except RuntimeError as exc:
        if str(exc) == "AI_NOT_CONFIGURED":
            final_text = "قابلیت هوش مصنوعی هنوز تنظیم نشده است. مدیر باید AI_API_KEY و AI_MODEL را در تنظیمات سرور وارد کند."
        else:
            logger.warning("Telegram AI error: %s", exc)
            final_text = "ارتباط با سرویس هوش مصنوعی برقرار نشد. کمی بعد دوباره امتحان کن."
    except Exception:
        logger.exception("Unexpected Telegram AI error")
        final_text = "⚠️ پردازش پیام کامل نشد. لطفاً دوباره تلاش کن."

    final_text = (final_text or "پاسخی از سرویس هوش مصنوعی دریافت نشد.").strip()[:15000]
    if not final_text:
        if status_message is not None:
            try:
                await status_message.delete()
            except TelegramError:
                pass
        return

    edited = False
    if status_message is not None:
        try:
            await status_message.delete()
        except TelegramError as exc:
            logger.info("Telegram thinking message deletion failed (%s); replacing it with the answer", type(exc).__name__)
            try:
                await status_message.edit_text(final_text[:3900], disable_web_page_preview=True)
                edited = True
            except TelegramError:
                pass

    if not edited:
        try:
            await _reply_long(message, final_text)
        except TelegramError:
            logger.exception("Telegram final AI reply could not be sent (chat_type=%s)", chat.type)
            raise
    elif len(final_text) > 3900:
        try:
            await _reply_long(message, final_text[3900:])
        except TelegramError:
            logger.exception("Telegram remaining AI reply could not be sent (chat_type=%s)", chat.type)
            raise

    logger.info(
        "Telegram AI response completed: chat_type=%s group_mode=%s elapsed_seconds=%.2f",
        chat.type, group_mode, time.monotonic() - started_at,
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return
    chat = update.effective_chat
    if chat and chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        # Merely adding the bot does not activate it or send a group message.
        await _setup_group_chat(context.bot, chat)
        return

    owner_text = "\n\n👑 دسترسی مدیر تلگرام برای این حساب فعال است. شناسه مدیران از TELEGRAM_OWNER_IDS تنظیم می‌شود." if _is_owner(user.id) else ""
    await message.reply_text(
        "سلام! من 🦊 FOXY AI هستم.\n\n"
        "می‌توانی همین‌جا با من گفتگو کنی، سؤال بپرسی، جست‌وجو کنی و از ابزارهای آموزشی استفاده کنی.\n"
        "موتور هوش مصنوعی و دانش تأییدشده با نسخه سروش مشترک است؛ تاریخچه هر پیام‌رسان جدا نگه داشته می‌شود.\n\n"
        "برای راهنما /help را بفرست.\n"
        "کانال سروش: https://splus.ir/FOXY_AI\n"
        "فضای گفت‌وگوی سروش: https://splus.ir/FOXYAI_Chat"
        + owner_text,
        disable_web_page_preview=True,
    )


async def verify(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message:
        await message.reply_text(
            "✅ عضویت اجباری از FOXY حذف شده است؛ بدون عضویت در هیچ کانالی می‌توانی از ربات استفاده کنی. 🦊"
        )


async def download_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Download a Telegram media attachment from a replied-to group message and repost it."""
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return
    if chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        await message.reply_text("این دستور فقط داخل گروه‌های تلگرام فعال است.")
        return

    source_message = message.reply_to_message
    if source_message is None:
        await message.reply_text("برای دانلود، روی پیام دارای عکس، ویدئو، فایل یا صدا ریپلای کن و دستور /download را بفرست.\nمثال: /download@foxyai_1bot")
        return

    attachment = source_message.effective_attachment
    if isinstance(attachment, (list, tuple)):
        # Telegram photos contain several sizes; use the largest available one.
        attachment = attachment[-1] if attachment else None
    file_id = getattr(attachment, 'file_id', None) if attachment is not None else None
    if not file_id:
        await message.reply_text("پیام انتخاب‌شده فایل قابل دانلودی ندارد.")
        return

    known_size = getattr(attachment, 'file_size', None)
    if known_size is not None and known_size > MAX_TELEGRAM_DOWNLOAD_BYTES:
        await message.reply_text("حجم این فایل از سقف دانلود ربات در Telegram Bot API (۲۰ مگابایت) بیشتر است.")
        return

    status_message = None
    try:
        status_message = await message.reply_text("⬇️ فایل در حال دریافت است...")
    except TelegramError:
        logger.info("Could not send Telegram download progress message")

    try:
        telegram_file = await context.bot.get_file(file_id)
        remote_size = getattr(telegram_file, 'file_size', None)
        if remote_size is not None and remote_size > MAX_TELEGRAM_DOWNLOAD_BYTES:
            notice = "حجم فایل بیشتر از سقف دانلود ۲۰ مگابایتی ربات است."
            if status_message:
                await status_message.edit_text(notice)
            else:
                await message.reply_text(notice)
            return

        filename = getattr(attachment, 'file_name', None)
        if not filename and getattr(telegram_file, 'file_path', None):
            filename = Path(str(telegram_file.file_path)).name
        if not filename:
            suffix = '.jpg' if getattr(source_message, 'photo', None) else '.bin'
            filename = f'foxy_download_{source_message.message_id}{suffix}'
        # Strip directory components and control characters from remote names.
        filename = Path(str(filename).replace(chr(92), '/')).name
        filename = re.sub(r'[\x00-\x1f]', '_', filename).strip('. ')[:120]
        if not filename:
            filename = 'foxy_download.bin'

        with tempfile.TemporaryDirectory(prefix='foxy-telegram-download-') as folder:
            destination = Path(folder) / filename
            await telegram_file.download_to_drive(
                custom_path=destination,
                read_timeout=60,
                write_timeout=60,
                connect_timeout=15,
                pool_timeout=15,
            )
            actual_size = destination.stat().st_size
            if actual_size > MAX_TELEGRAM_DOWNLOAD_BYTES:
                notice = "حجم فایل از سقف دانلود ۲۰ مگابایتی ربات بیشتر است."
                if status_message:
                    await status_message.edit_text(notice)
                else:
                    await message.reply_text(notice)
                return

            await message.reply_document(
                document=destination,
                filename=filename,
                caption="📥 نسخهٔ دانلودشده از پیام گروه",
                read_timeout=60,
                write_timeout=60,
                connect_timeout=15,
                pool_timeout=15,
            )

        logger.info("Telegram group download completed: bytes=%s file_type=%s", actual_size, type(attachment).__name__)
        if status_message:
            try:
                await status_message.delete()
            except TelegramError:
                pass
    except TelegramError as exc:
        logger.warning("Telegram group download failed: error_type=%s", type(exc).__name__)
        notice = "دانلود فایل ناموفق بود. ممکن است نوع فایل پشتیبانی نشود، فایل در دسترس نباشد یا حجم آن از محدودیت تلگرام بیشتر باشد."
        if status_message:
            try:
                await status_message.edit_text(notice)
            except TelegramError:
                await message.reply_text(notice)
        else:
            await message.reply_text(notice)
    except (OSError, ValueError):
        logger.exception("Telegram group download file handling failed")
        notice = "ذخیره یا ارسال فایل با خطا روبه‌رو شد."
        if status_message:
            try:
                await status_message.edit_text(notice)
            except TelegramError:
                await message.reply_text(notice)
        else:
            await message.reply_text(notice)

_GROUP_SETUP_NOTICE_LAST: dict[int, float] = {}

async def _setup_group_chat(
    bot,
    chat,
    *,
    message=None,
    download_help: bool = False,
) -> None:
    """Persist group defaults, install a group-scoped command menu, and announce setup."""
    # Used by /install, group /start, and Telegram MY_CHAT_MEMBER events.
    if not chat or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return

    chat_id = _chat_key(chat.id)
    settings_ready = False
    try:
        # This creates the per-group settings row on first install and keeps
        # moderation/rules state isolated from every other group.
        get_group_settings(chat_id)
        settings_ready = True
    except Exception:
        logger.exception("Telegram group settings initialization failed")

    menu_ready = False
    try:
        await bot.set_my_commands(
            [
                BotCommand("start", "معرفی و راه‌اندازی گروه"),
                BotCommand("grouphelp", "راهنمای امکانات گروه"),
                BotCommand("status", "بررسی وضعیت ربات"),
                BotCommand("admin", "پنل مدیریت گروه"),
                BotCommand("ask", "پرسش از هوش مصنوعی"),
                BotCommand("search", "جست‌وجوی وب"),
                BotCommand("research", "پژوهش و خلاصه‌سازی"),
                BotCommand("rules", "قوانین گروه"),
                BotCommand("groupinfo", "اطلاعات گروه"),
                BotCommand("download", "دانلود فایل با ریپلای"),
                BotCommand("dua", "آیهٔ تصادفی یا موضوعی از قرآن"),
                BotCommand("quran", "خواندن سوره با ترجمهٔ فارسی"),
                BotCommand("ayah", "نمایش آیه با ترجمهٔ فارسی"),
                BotCommand("surahs", "فهرست ۱۱۴ سورهٔ قرآن"),
                BotCommand("randomayah", "آیهٔ تصادفی از قرآن"),
                BotCommand("install", "نصب و نمایش راهنمای گروه"),
            ],
            scope=BotCommandScopeChat(chat_id=chat.id),
        )
        menu_ready = True
    except Exception as exc:
        logger.warning("Could not install Telegram group command menu (error=%s)", type(exc).__name__)

    bot_admin = False
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat.id, me.id)
        status = getattr(member.status, "value", member.status)
        bot_admin = status in {"administrator", "creator"}
    except TelegramError as exc:
        logger.info("Could not inspect FOXY AI group permissions (error=%s)", type(exc).__name__)

    # Adding the bot only prepares the private command menu. The group remains
    # silent and inactive until a member explicitly sends «نصب».
    if message is None:
        return

    # Telegram may send both my_chat_member and /start when a bot is added
    # through a startgroup link. Avoid sending duplicate setup cards.
    now = time.monotonic()
    previous = _GROUP_SETUP_NOTICE_LAST.get(int(chat.id), 0.0)
    if now - previous < 12:
        return
    _GROUP_SETUP_NOTICE_LAST[int(chat.id)] = now

    lines = [
        f"🦊 FOXY AI روی گروه «{chat.title or 'گروه شما'}» راه‌اندازی شد.",
        "✅ تنظیمات اختصاصی این گروه آماده شد؛ قوانین و تنظیمات مدیریتی گروه‌های دیگر جدا هستند.",
    ]
    if menu_ready:
        lines.append("✅ فهرست دستورات اختصاصی گروه هم نصب شد؛ از منوی دستورات کنار کادر پیام استفاده کن.")
    else:
        lines.append("ℹ️ منوی اختصاصی نصب نشد؛ دستور /grouphelp را دستی بفرست.")
    if settings_ready:
        lines.append("✅ اطلاعات پایه و محل ذخیره تنظیمات گروه ثبت شد.")
    if bot_admin:
        lines.append("🛡 ربات مدیر گروه است و می‌تواند امکانات مدیریتی مجاز را اجرا کند.")
    else:
        lines.append("ℹ️ برای قابلیت‌هایی مثل حذف پیام، سنجاق و مدیریت اعضا، ربات را از تنظیمات گروه مدیر کن و فقط مجوزهای لازم را بده.")
    lines.append("💬 «فاکسی [متن]» دقیقاً معادل /ask [متن] است؛ متن بعد از فاکسی مثل سؤال /ask پردازش می‌شود.")
    lines.append("📚 راهنمای کامل: /grouphelp")
    if download_help:
        lines.append("📥 برای دانلود، روی پیام دارای فایل ریپلای کن و /download را بفرست (حداکثر ۲۰ مگابایت).")
    lines.append("برای راه‌اندازی دوباره و نمایش این راهنما: /install")

    text = "\n".join(lines)
    try:
        if message is not None:
            await message.reply_text(text, disable_web_page_preview=True)
        else:
            await bot.send_message(chat_id=chat.id, text=text, disable_web_page_preview=True)
        logger.info(
            "Telegram group setup completed: chat_id=%s settings=%s command_menu=%s bot_admin=%s",
            chat.id, settings_ready, menu_ready, bot_admin,
        )
    except TelegramError as exc:
        _GROUP_SETUP_NOTICE_LAST.pop(int(chat.id), None)
        logger.warning("Telegram group setup notice could not be sent (error=%s)", type(exc).__name__)


async def group_bot_membership(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Automatically initialize a group when Telegram reports that FOXY AI joined."""
    membership_update = getattr(update, "my_chat_member", None)
    if membership_update is None:
        return
    chat = membership_update.chat
    if not chat or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return
    new_member = membership_update.new_chat_member
    new_user = getattr(new_member, "user", None)
    status = getattr(getattr(new_member, "status", None), "value", getattr(new_member, "status", None))
    if not new_user or not getattr(new_user, "is_bot", False):
        return
    if status not in {"member", "administrator", "creator"}:
        logger.info("FOXY AI is no longer a member of Telegram group %s (status=%s)", chat.id, status)
        return
    await _setup_group_chat(context.bot, chat)


async def _telegram_group_read_access_notice(bot, chat) -> str:
    """Explain Telegram's actual group-privacy state using getMe and membership status."""
    try:
        bot_user = await bot.get_me()
        member = await bot.get_chat_member(chat.id, bot_user.id)
        status = getattr(getattr(member, "status", None), "value", getattr(member, "status", None))
        is_admin = status in {"administrator", "creator"}
        can_read_all = getattr(bot_user, "can_read_all_group_messages", None)
        if is_admin or can_read_all is True:
            return ""
        if can_read_all is False:
            return (
                "\n\n⚠️ تلگرام هنوز همه پیام‌های عادی این گروه را به FOXY نمی‌فرستد. "
                "برای فعال‌کردن دریافت کامل، در BotFather به تنظیمات ربات برو و "
                "Group Privacy را خاموش کن؛ سپس FOXY را از گروه حذف و دوباره اضافه کن. "
                "راه دیگر، مدیرکردن ربات در همین گروه است."
            )
        return (
            "\n\nℹ️ وضعیت دریافت همه پیام‌های گروه از تلگرام قابل تشخیص نبود. "
            "برای اطمینان، ربات باید مدیر گروه باشد یا Group Privacy آن در BotFather خاموش شود."
        )
    except Exception as exc:
        logger.info("Telegram group privacy diagnostics unavailable (%s)", type(exc).__name__)
        return (
            "\n\nℹ️ دسترسی خواندن پیام‌های گروه به‌طور خودکار تأیید نشد؛ "
            "وضعیت مدیر بودن ربات و Group Privacy را بررسی کن."
        )


async def _send_default_install_animation(context: ContextTypes.DEFAULT_TYPE, chat_id: int, gif_id: str = "") -> bool:
    """Send the group's saved GIF, or FOXY's bundled install animation."""
    asset = Path(__file__).resolve().parent / "assets" / "foxy_installed.gif"
    try:
        if gif_id:
            await context.bot.send_animation(
                chat_id=chat_id, animation=gif_id, caption="🦊✨ من نصب شدم! FOXY آماده‌ست."
            )
        elif asset.is_file():
            with asset.open("rb") as media:
                await context.bot.send_animation(
                    chat_id=chat_id, animation=media, caption="🦊✨ من نصب شدم! FOXY آماده‌ست."
                )
        else:
            logger.warning("Telegram installation GIF asset is missing")
            return False
        return True
    except Exception as exc:
        logger.warning("Telegram installation GIF send failed (%s)", type(exc).__name__)
        return False


async def installgroup_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Install FOXY in the current group or show the private add link."""
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return
    if chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        user = update.effective_user
        if not user:
            return
        group_key = _chat_key(chat.id)
        installed, owner_id = claim_group_install(group_key, user.id)
        if not installed:
            if str(owner_id) == str(user.id):
                set_group_setting(group_key, "speaker_enabled", 1)
                await message.reply_text(
                    "✅ FOXY از قبل در این گروه نصب شده بود؛ پاسخ‌گویی هوشمند دوباره روشن شد. 🦊"
                )
            else:
                await message.reply_text(
                    "ℹ️ FOXY قبلاً در این گروه نصب شده است؛ مالک داخلی گروه تغییر نکرده."
                )
            return

        set_group_setting(group_key, "speaker_enabled", 1)
        set_group_setting(group_key, "welcome_enabled", 1)
        await _setup_group_chat(context.bot, chat)
        privacy_notice = await _telegram_group_read_access_notice(context.bot, chat)
        owner_name = user.full_name or user.username or str(user.id)
        welcome = (
            f"🦊 سلام! من FOXY AI هستم و در گروه «{chat.title or 'گروه شما'}» نصب شدم.\n\n"
            f"👑 رئیست کیه؟ «{owner_name}»؛ چون اولین نفر «نصب» را فرستاد، مالک داخلی FOXY در این گروه ثبت شد.\n"
            "🛡 این نقش فقط برای تنظیمات داخلی FOXY است و مدیر واقعی تلگرام را تغییر نمی‌دهد.\n"
            "🤖 پاسخ‌گویی هوشمند روشن است و پیام‌های متنی دریافتی گروه را پردازش می‌کنم.\n"
            "🔐 اطلاع به اعضا: متن و کپشن پیام‌هایی که برای FOXY قابل‌دسترسی باشند، برای تولید پاسخ به سرویس هوش مصنوعی متصل ارسال و در تاریخچه گفتگو نگهداری می‌شوند؛ اطلاعات خصوصی نفرستید.\n"
            "🎮 بازی‌های گروهی: «بازی حدس عدد» و «بازی کلمات».\n"
            "برای راهنما بنویسید «راهنما». 🦊✨"
            + privacy_notice
        )
        await message.reply_text(welcome, disable_web_page_preview=True)
        gif_id = str(get_group_settings(group_key).get("welcome_gif_id") or "")
        await _send_default_install_animation(context, chat.id, gif_id)
        return
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("➕ افزودن FOXY AI به گروه", url="https://t.me/foxyai_1bot?startgroup=download")
    ]])
    await message.reply_text(
        "برای نصب FOXY AI در گروه، دکمهٔ زیر را بزن، گروه را انتخاب کن و افزودن ربات را تأیید کن. "
        "بعد از اضافه‌شدن، ربات خودش پیام راه‌اندازی و فهرست دستورات همان گروه را می‌فرستد.",
        reply_markup=keyboard,
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        general_help_text("تلگرام") + "\n\n📋 برای کپی خودکار هر دستور، دکمهٔ همان دستور را بزن.",
        reply_markup=_copy_command_keyboard(_GENERAL_COPY_COMMANDS),
    )


async def about(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🦊 FOXY AI | دستیار هوشمند\n"
        "گفتگو با فعال‌سازی اختصاصی هوش مصنوعی، جست‌وجوی وب، کمک در برنامه‌نویسی، شوخی و حافظه شخصی اختیاری.\n\n"
        "موتور AI و دانش مشترک تأییدشده میان نسخه تلگرام و سروش مشترک است.\n"
        "کانال سروش: https://splus.ir/FOXY_AI\n"
        "فضای گفت‌وگو: https://splus.ir/FOXYAI_Chat",
        disable_web_page_preview=True,
    )


async def ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    prompt = _args(context)
    chat = update.effective_chat
    group_mode = bool(chat and chat.type in {ChatType.GROUP, ChatType.SUPERGROUP})
    await _run_ai(update, prompt, group_mode=group_mode)


def _normalize_fa_text(value: str) -> str:
    """Normalize common Persian/Arabic spelling differences for command matching."""
    return (
        (value or "")
        .strip()
        .casefold()
        .replace("ي", "ی")
        .replace("ك", "ک")
        .replace("\u200c", " ")
        .replace("ۀ", "ه")
    )


def _extract_foxy_wake_prompt(text: str, message, context) -> str | None:
    """Extract a request only when FOXY is explicitly addressed in a group."""
    username = getattr(context.bot, "username", None)
    replied = getattr(message, "reply_to_message", None)
    replied_user = getattr(replied, "from_user", None) if replied is not None else None
    bot_id = getattr(context.bot, "id", None)
    replied_to_bot = bool(
        replied_user is not None
        and bot_id is not None
        and getattr(replied_user, "id", None) == bot_id
    )
    names = tuple(name for name in (username, "foxyai_1bot") if name)
    return extract_wake_prompt(text, mention_names=names, replied_to_bot=replied_to_bot)


async def _run_group_admin_intent(update: Update, context: ContextTypes.DEFAULT_TYPE, request: str) -> bool:
    """Map Persian natural-language admin requests onto the existing guarded group handlers."""
    text = _normalize_fa_text(request)
    if not text:
        return False

    handler = None
    args: list[str] = []

    toggle_rules = (
        (("ضدلینک", "ضد لینک", "لینک ممنوع"), group_antilink, "ضدلینک"),
        (("ضداسپم", "ضد اسپم", "اسپم"), group_antispam, "ضداسپم"),
        (("ضدتکرار", "ضد تکرار", "پیام تکراری"), group_antirepeat, "ضدتکرار"),
        (("خوشامدگویی", "خوش آمدگویی", "پیام خوشامد"), group_welcome_toggle, "خوشامدگویی"),
    )
    for terms, candidate, label in toggle_rules:
        if candidate is group_welcome_toggle and "متن" in text and re.search(r"(بذار|قرار بده|تنظیم|بنویس|این باشه)", text):
            continue
        if any(term in text for term in terms):
            if re.search(r"(خاموش|غیرفعال|غیر فعال|ببند|قطع کن)", text):
                args = ["off"]
            elif re.search(r"(روشن|فعال|راه بنداز|فعال کن)", text):
                args = ["on"]
            else:
                await update.effective_message.reply_text(
                    f"برای {label} بگو روشنش کنم یا خاموشش کنم."
                )
                return True
            handler = candidate
            break

    if handler is None:
        if re.search(r"(اخطار|هشدار)", text) and re.search(r"(پاک|حذف|صفر)", text):
            handler = group_clearwarns
        elif re.search(r"(اخطارها|تعداد اخطار|اخطار)", text) and re.search(r"(چند|نمایش|نشون|بگو|وضعیت)", text):
            handler = group_warnings
        elif re.search(r"(اخطار|هشدار)", text) and re.search(r"(بده|ثبت|بزن|ارسال کن)", text):
            handler = group_warn
        elif re.search(r"(رفع سکوت|آنمیوت|از سکوت خارج|ساکتش رو بردار)", text):
            handler = group_unmute
        elif re.search(r"(ساکت|میوت|بی صدا|محدودیت پیام)", text) and re.search(r"(کن|بکن|برای)", text):
            handler = group_mute
            duration = re.search(r"(\d{1,5})\s*(دقیقه|ساعت)", text)
            minutes = 60
            if duration:
                minutes = int(duration.group(1)) * (60 if duration.group(2) == "ساعت" else 1)
            args = [str(max(1, min(10080, minutes)))]
        elif re.search(r"(اخراج|بنداز بیرون|بیرونش کن)", text):
            handler = group_kick
        elif re.search(r"(بن کن|مسدود کن|از گروه محروم کن)", text):
            handler = group_ban
        elif re.search(r"(رفع بن|رفع مسدودی|از مسدودی دربیار)", text):
            handler = group_unban
            user_id = re.search(r"\b(\d{5,})\b", text)
            args = [user_id.group(1)] if user_id else []
        elif re.search(r"(حذف|پاک کن|پاکش کن)", text) and (
            re.search(r"(پیام|این)", text) or getattr(update.effective_message, "reply_to_message", None)
        ):
            handler = group_delete
        elif re.search(r"(برداشتن|لغو|حذف).*(سنجاق|پین)|(سنجاق|پین).*(بردار|لغو)", text):
            handler = group_unpin
        elif re.search(r"(سنجاق|پین).*(کن|بکن|بذار)", text):
            handler = group_pin
        elif re.search(r"(باز کن|بازگشایی|قفل.*باز)", text) and re.search(r"(گروه|چت|قفل)", text):
            handler = group_unlock
        elif re.search(r"(قفل|ببند).*(گروه|چت)", text):
            handler = group_lock
        elif "قوانین" in text and re.search(r"(نمایش|نشون|بگو|چیه|چی هست)", text):
            handler = group_rules
        elif "قوانین" in text and re.search(r"(ثبت|تنظیم|بذار|قرار بده)", text):
            match = re.search(r"(?:قوانین|قانون)(?: گروه)?\s*(?:رو|را|:)?\s*(.+?)\s*(?:ثبت|تنظیم|بذار|قرار بده)(?:\s*کن)?$", text)
            if match:
                handler, args = group_setrules, match.group(1).strip().split()
            else:
                await update.effective_message.reply_text("متن قوانین را هم بنویس؛ مثلاً: فاکسی قوانین گروه را احترام به همدیگر ثبت کن.")
                return True
        elif "فیلتر" in text and re.search(r"(نمایش|نشون|لیست)", text):
            handler, args = group_badwords, ["list"]
        elif "فیلتر" in text and re.search(r"(پاک|خالی|حذف همه)", text):
            handler, args = group_badwords, ["clear"]
        elif "فیلتر" in text and re.search(r"(اضافه|افزودن|ثبت)", text):
            match = re.search(r"(?:کلمه|عبارت)\s+(.+?)\s+(?:رو|را)\s+(?:به فیلتر|به لیست ممنوعه)\s+(?:اضافه|ثبت)", text)
            if match:
                handler, args = group_badwords, ["add", *match.group(1).strip().split()]
            else:
                await update.effective_message.reply_text("عبارت را مشخص کن؛ مثلاً: فاکسی عبارت تبلیغ را به فیلتر اضافه کن.")
                return True
        elif "فیلتر" in text and re.search(r"(حذف|بردار|پاک)", text):
            match = re.search(r"(?:کلمه|عبارت)\s+(.+?)\s+(?:رو|را)\s+(?:از فیلتر|از لیست ممنوعه)\s+(?:حذف|بردار)", text)
            if match:
                handler, args = group_badwords, ["remove", *match.group(1).strip().split()]
            else:
                await update.effective_message.reply_text("عبارت موردنظر برای حذف از فیلتر را مشخص کن.")
                return True
        elif re.search(r"(اطلاعیه|اعلام کن)", text):
            match = re.search(r"(?:اطلاعیه|اعلام کن)\s*[:：]?\s*(.+)$", text)
            if match:
                handler, args = group_announce, match.group(1).strip().split()
            else:
                await update.effective_message.reply_text("متن اطلاعیه را هم بنویس.")
                return True
        elif "خوشامد" in text and "متن" in text and re.search(r"(بذار|قرار بده|تنظیم|بنویس|این باشه)", text):
            match = re.search(r"(?:متن خوشامد(?:گویی)?|خوشامدگویی)\s*(?:رو|را)?\s*(?:بذار|تنظیم کن|این باشه|قرار بده|:)?\s*(.+)$", text)
            if match:
                handler, args = group_setwelcome, match.group(1).strip().split()
            else:
                await update.effective_message.reply_text("متن خوشامدگویی را بعد از دستور بنویس.")
                return True
        elif re.search(r"(گزارش کن|گزارش بده|این پیام رو گزارش)", text):
            handler = group_report
        elif re.search(r"(گزارش مدیریت|سابقه مدیریت|مدیرها چه کار)", text):
            handler = group_modlog
        elif re.search(r"(آمار گروه|آمار این گروه)", text):
            handler = group_stats
        elif re.search(r"(اطلاعات گروه|چند نفر توی گروه|اعضای گروه چند)", text):
            handler = group_info
        elif re.search(r"(لینک دعوت|لینک گروه)", text):
            handler = group_invite
        elif re.search(r"(پنل مدیریت|مدیریت گروه|دستورات مدیریتی)", text):
            handler = group_admin_panel

    if handler is None and re.search(
        r"(اخطار|هشدار|بن|مسدود|اخراج|ساکت|میوت|حذف|پاک|سنجاق|پین|قفل|باز کن|"
        r"ضدلینک|ضد لینک|ضداسپم|ضد اسپم|ضدتکرار|فیلتر|قانون|خوشامد|اطلاعیه|"
        r"گزارش|مدیریت|آمار|اطلاعات گروه|دعوت|لینک)",
        text,
    ):
        # Let the language model interpret less common Persian phrasings.
        # It only returns an allow-listed action; existing handlers still enforce
        # group-admin status, reply-to-target requirements, and Telegram rights.
        classified = await classify_group_admin_request(request)
        if classified:
            action = classified.get("action", "none")
            payload_text = str(classified.get("text", "")).strip()
            action_handlers = {
                "warn": group_warn,
                "warnings": group_warnings,
                "clear_warnings": group_clearwarns,
                "ban": group_ban,
                "kick": group_kick,
                "unban": group_unban,
                "mute": group_mute,
                "unmute": group_unmute,
                "delete_message": group_delete,
                "pin_message": group_pin,
                "unpin_message": group_unpin,
                "lock_group": group_lock,
                "unlock_group": group_unlock,
                "toggle_antilink": group_antilink,
                "toggle_antispam": group_antispam,
                "toggle_antirepeat": group_antirepeat,
                "toggle_welcome": group_welcome_toggle,
                "add_badword": group_badwords,
                "remove_badword": group_badwords,
                "list_badwords": group_badwords,
                "clear_badwords": group_badwords,
                "set_rules": group_setrules,
                "show_rules": group_rules,
                "set_welcome_text": group_setwelcome,
                "report_message": group_report,
                "announce": group_announce,
                "modlog": group_modlog,
                "group_stats": group_stats,
                "group_info": group_info,
                "invite_link": group_invite,
                "admin_panel": group_admin_panel,
            }
            handler = action_handlers.get(action)
            if action in {"toggle_antilink", "toggle_antispam", "toggle_antirepeat", "toggle_welcome"}:
                args = ["on" if classified.get("enabled", True) else "off"]
            elif action == "mute":
                args = [str(classified.get("duration_minutes", 60))]
            elif action == "unban":
                args = [payload_text] if payload_text.isdigit() else []
            elif action in {"add_badword", "remove_badword"}:
                args = (["add"] if action == "add_badword" else ["remove"]) + payload_text.split()
            elif action == "list_badwords":
                args = ["list"]
            elif action == "clear_badwords":
                args = ["clear"]
            elif action in {"set_rules", "set_welcome_text", "announce"}:
                args = payload_text.split()

    if handler is None:
        return False

    proxy_context = SimpleNamespace(bot=context.bot, args=args)
    await handler(update, proxy_context)
    return True



class _PersianCommandContext:
    """Expose parsed arguments while delegating the normal Telegram context."""
    def __init__(self, source, args: str) -> None:
        self._source = source
        self.args = args.split() if args else []

    def __getattr__(self, name):
        return getattr(self._source, name)


async def _run_shared_persian_feature(
    update: Update, context: ContextTypes.DEFAULT_TYPE, command: str, args: str
) -> bool:
    """Shared lightweight Persian user features for Telegram text aliases."""
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return True
    group_mode = chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}

    if command == "/dua":
        try:
            reply = await prayer_ayah(args, _chat_key(chat.id))
        except QuranServiceError as exc:
            reply = f"⚠️ {exc}"
        await _reply_long(message, reply)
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
                record = await random_ayah(_chat_key(chat.id))
                reply = format_ayah(record, "🎲 آیهٔ تصادفی از میان تمام ۶۲۳۶ آیهٔ قرآن")
        except QuranServiceError as exc:
            reply = f"⚠️ {exc}"
        await _reply_long(message, reply)
        return True

    local_kinds = {
        "/riddle": "riddle", "/motivation": "motivation",
        "/anecdote": "memory", "/pnp": "pnp", "/text": "text", "/sermon": "sermon",
    }
    if command in local_kinds:
        await message.reply_text(get_entertainment_reply(local_kinds[command], _chat_key(chat.id)))
        return True

    prompts = {
        "/story": f"یک داستان کوتاه، تازه و مناسب همه سنین به فارسی دربارهٔ {args or 'دوستی و همکاری'} بنویس؛ بدون محتوای ترسناک یا خطرناک.",
        "/dialogue": f"یک گفت‌وگوی کوتاه و طبیعی فارسی دربارهٔ {args or 'دو گفتگوی طنز بین دو دوست'} بنویس؛ مناسب همه سنین.",
        "/fact": f"یک دانستنی علمی دقیق و کوتاه فارسی دربارهٔ {args or 'یک موضوع علمی جالب'} بگو؛ واقعیت را از حدس جدا کن.",
        "/fortune": "یک فال خیالی و مثبت کوتاه به فارسی بساز و روشن بگو فقط برای سرگرمی است، نه پیش‌بینی واقعی آینده.",
        "/bio": f"یک بیوی کوتاه، خلاقانه و محترمانه به فارسی برای این توصیف بنویس: {args}. اطلاعات شخصی جدید اختراع نکن.",
    }
    if command in prompts:
        if command == "/bio" and not args.strip():
            await message.reply_text("مثال: بیو یک برنامه‌نویس علاقه‌مند به بازی‌سازی")
            return True
        await _run_ai(update, prompts[command], group_mode=group_mode)
        return True

    market_queries = {
        "/currency": "نرخ روز ارز دلار و یورو در بازار ایران همراه منبع؛ فقط اطلاعات، بدون توصیه خرید یا فروش",
        "/gold": "قیمت روز طلای ۱۸ عیار و سکه در بازار ایران همراه منبع؛ فقط اطلاعات، بدون توصیه خرید یا فروش",
        "/stocks": "آخرین شاخص کل و وضعیت بورس تهران امروز همراه منبع؛ فقط اطلاعات، بدون توصیه خرید یا فروش",
    }
    if command in market_queries:
        await message.reply_text("📊 اطلاعات بازار صرفاً برای آگاهی است و پیشنهاد خرید یا فروش محسوب نمی‌شود.")
        await search_command(update, _PersianCommandContext(context, market_queries[command]))
        return True

    if command == "/prayer":
        city = args.strip()
        if not city:
            await message.reply_text("مثال: اوقات شرعی اهواز")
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
            await _reply_long(message, "\n".join(lines))
        except Exception as exc:
            logger.warning("Telegram prayer-time lookup failed (%s)", type(exc).__name__)
            await message.reply_text("اوقات شرعی این شهر دریافت نشد؛ نام شهر را دقیق‌تر بنویس.")
        return True

    if command == "/fontfa":
        if not args.strip():
            await message.reply_text("مثال: فونت فارسی سلام دنیا")
        else:
            await message.reply_text(
                "چند مدل نمایشی برای متن فارسی:\n"
                f"『 {args} 』\n𓆩 {args} 𓆪\n✦ {args} ✦\n꧁ {args} ꧂\n"
                "این‌ها قالب‌های تزئینی‌اند و فونت واقعی دستگاه را تغییر نمی‌دهند."
            )
        return True
    if command == "/fonten":
        if not args.strip():
            await message.reply_text("مثال: فونت انگلیسی Foxy AI")
            return True
        chars = []
        for char in args:
            value = ord(char)
            if 65 <= value <= 90:
                chars.append(chr(0x1D400 + value - 65))
            elif 97 <= value <= 122:
                chars.append(chr(0x1D41A + value - 97))
            elif 48 <= value <= 57:
                chars.append(chr(0x1D7CE + value - 48))
            else:
                chars.append(char)
        await message.reply_text("".join(chars))
        return True
    if command == "/saady":
        await message.reply_text("بنی‌آدم اعضای یکدیگرند\nکه در آفرینش ز یک گوهرند\n— سعدی")
        return True
    if command == "/hadith":
        await message.reply_text(
            "📜 إِنَّمَا الْأَعْمَالُ بِالنِّيَّاتِ\n"
            "ترجمه: ارزش کارها به نیت‌ها بستگی دارد.\n"
            "منبع: صحیح بخاری، حدیث ۱؛ صحیح مسلم، حدیث ۱۹۰۷a"
        )
        return True
    return False


async def group_clear_rules(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    chat_id = _chat_key(update.effective_chat.id)
    set_group_setting(chat_id, "rules", "")
    log_action(chat_id, update.effective_user.id, None, "clearrules")
    await update.effective_message.reply_text("✅ قوانین گروه حذف شد.")


async def dua_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Telegram slash-command entry point for Quran-based random or topical ayat."""
    await _run_shared_persian_feature(update, context, "/dua", _args(context))


async def quran_text_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Telegram slash-command entry point for Quran surahs and ayat."""
    command = _command(update).split("@", 1)[0]
    await _run_shared_persian_feature(update, context, command, _args(context))


async def _dispatch_persian_command(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> bool:
    """Run an existing guarded handler when a message starts with a Persian command label."""
    resolved = resolve_persian_command(text)
    if not resolved:
        return False
    command, args = resolved
    feature_commands = {
        "/story", "/dialogue", "/fact", "/fortune", "/bio", "/currency", "/gold",
        "/stocks", "/prayer", "/fontfa", "/fonten", "/saady", "/hadith",
        "/riddle", "/dua", "/motivation", "/anecdote", "/pnp", "/text", "/sermon",
        "/quran", "/surahs", "/ayah", "/randomayah",
    }
    if command in feature_commands:
        return await _run_shared_persian_feature(update, context, command, args)
    if command == "/rank":
        await group_rank(update, context)
        return True
    handlers = {
        "/start": start, "/help": help_command, "/about": about, "/ask": ask,
        "/joke": joke, "/challenge": challenge_command, "/download": download_command,
        "/install": installgroup_command, "/installgroup": installgroup_command,
        "/numbergame": group_number_game, "/wordgame": group_word_game,
        "/groupadmin": group_admin_role, "/speaker": group_speaker,
        "/aimode": group_ai_mode, "/writerstyle": group_reply_style,
        "/search": search_command, "/research": research_command,
        "/remember": remember, "/memory": memory, "/forget": forget,
        "/clearhistory": clearhistory, "/myid": myid, "/verify": verify,
        "/suggest": suggest, "/suggestions": suggestions,
        "/approve": approve_suggestion, "/reject": reject_suggestion,
        "/dbstatus": dbstatus,
        "/status": status_command, "/admin": group_admin_panel, "/grouphelp": group_admin_panel,
        "/warn": group_warn, "/warnings": group_warnings, "/clearwarns": group_clearwarns,
        "/ban": group_ban, "/kick": group_kick, "/unban": group_unban,
        "/mute": group_mute, "/unmute": group_unmute, "/del": group_delete,
        "/pin": group_pin, "/unpin": group_unpin, "/lock": group_lock, "/unlock": group_unlock,
        "/antilink": group_antilink, "/antispam": group_antispam, "/antirepeat": group_antirepeat,
        "/badwords": group_badwords, "/setrules": group_setrules, "/clearrules": group_clear_rules, "/rules": group_rules,
        "/welcome": group_welcome_toggle, "/setwelcome": group_setwelcome,
        "/report": group_report, "/announce": group_announce, "/modlog": group_modlog,
        "/groupstats": group_stats, "/groupinfo": group_info, "/invite": group_invite,
        "/date": group_date_command, "/time": group_time_command,
        "/voicecall": group_voice_call_unavailable, "/endvoicecall": group_voice_call_unavailable,
        "/ownertransfer": group_owner_transfer, "/acceptowner": group_owner_accept,
        "/special": group_special_add, "/unspecial": group_special_remove,
        "/exempt": group_exempt_add, "/unexempt": group_exempt_remove,
        "/setnickname": group_set_nickname, "/setoriginal": group_set_original,
        "/removenickname": group_remove_nickname, "/removeoriginal": group_remove_original,
        "/nickname": group_show_nickname, "/original": group_show_original,
        "/linkwarn": group_link_warning, "/locklist": group_show_locks,
        "/poll": group_poll_command, "/vote": group_vote_command,
        "/pollresults": group_poll_results, "/pollclose": group_poll_close,
        "/profile": group_profile_command, "/idea": group_idea_command,
        "/ideas": group_ideas_command, "/ideadone": group_idea_done_command,
    }
    handler = handlers.get(command)
    if handler is None:
        return False
    await handler(update, _PersianCommandContext(context, args))
    return True


async def text_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not chat or not user or user.is_bot:
        return
    if getattr(message, "animation", None) and (message.caption or "").strip().casefold() in {
        "ثبت گیفت", "تنظیم گیفت", "گیفت خوشامدگویی"
    }:
        await capture_welcome_gif(update, context)
        return
    raw_text = message.text or message.caption or ""
    if not raw_text:
        return

    text = raw_text.strip()
    resolved_input = resolve_persian_command(text)
    if resolved_input:
        try:
            await asyncio.to_thread(
                record_platform_event, "telegram", "command",
                command=resolved_input[0], status="received",
            )
        except Exception as exc:
            logger.debug("Telegram diagnostics write failed (%s)", type(exc).__name__)
    if chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        # Before explicit «نصب», the bot must not answer, moderate, or expose commands.
        group_settings = get_group_settings(_chat_key(chat.id))
        if not int(group_settings.get("group_installed") or 0):
            resolved = resolve_persian_command(text)
            if resolved and resolved[0] in {"/install", "/installgroup"}:
                await installgroup_command(update, context)
            else:
                explicitly_addressed = _extract_foxy_wake_prompt(text, message, context) is not None
                group_key = _chat_key(chat.id)
                if text and (group_key not in _GROUP_INSTALL_NOTICE_SENT or explicitly_addressed):
                    try:
                        await message.reply_text(
                            "🦊 من به این گروه اضافه شده‌ام، اما هنوز فعال نشده‌ام.\n"
                            "برای راه‌اندازی، فقط عبارت «نصب» را بفرست تا پاسخ‌گویی هوشمند فعال شود."
                        )
                        _GROUP_INSTALL_NOTICE_SENT.add(group_key)
                        logger.info(
                            "Telegram group activation notice delivered: explicitly_addressed=%s",
                            explicitly_addressed,
                        )
                    except TelegramError:
                        logger.exception("Could not send Telegram group activation notice")
            return
        if not resolved_input and text:
            try:
                await asyncio.to_thread(
                    maybe_capture_knowledge_suggestion, text,
                    _telegram_user_key(user.id), "telegram",
                )
            except Exception as exc:
                logger.debug("Telegram learning suggestion capture skipped (%s)", type(exc).__name__)
        logger.info(
            "Telegram group text handler matched: has_text=%s has_caption=%s",
            bool(message.text), bool(message.caption),
        )
        # Automatic filters run for every member message, regardless of whether
        # the user wakes FOXY. AI replies only after the Persian wake word,
        # a direct bot mention, or a reply to the bot.
        try:
            if await _moderate_group_message(update, context):
                logger.info("Telegram group message removed by an enabled moderation filter")
                return
        except Exception:
            logger.exception("Telegram group moderation check failed; continuing")
        if getattr(update, "edited_message", None) is not None:
            # Edits are moderation-only; do not generate a fresh AI reply for edited text.
            return

        lock_instruction = parse_lock_instruction(text)
        if lock_instruction:
            lock_action, lock_key = lock_instruction
            await _set_group_type_lock(update, context, lock_action, lock_key)
            return
        normalized = normalize_group_text(text)
        if normalized == "لیست قفل":
            await group_show_locks(update, context)
            return
        if normalized in {"اخطار لینک روشن", "اخطار لینک خاموش"}:
            warning_value = "on" if normalized.endswith("روشن") else "off"
            await group_link_warning(update, _PersianCommandContext(context, [warning_value]))
            return

        if await _dispatch_persian_command(update, context, text):
            return

        if text.startswith("/"):
            return
        wake_prompt = _extract_foxy_wake_prompt(text, message, context)
        logger.info(
            "Telegram group route check: explicitly_addressed=%s",
            wake_prompt is not None,
        )
        if wake_prompt is None:
            activation, ai_prompt = process_ai_activation(
                text, "telegram", _chat_key(chat.id), _telegram_user_key(user.id)
            )
            if activation != "none":
                logger.info("Telegram personal AI session matched: source=followup activation=%s", activation)
            if activation == "disabled":
                await message.reply_text("🌙 حالت هوش مصنوعی تو خاموش شد؛ تا وقتی دوباره روشنش نکنی، پاسخ خودکار AI برای پیام‌هایت متوقف می‌ماند. 🦊")
                return
            if activation == "armed":
                await message.reply_text("🧠 حالت هوش مصنوعی برای ۵ دقیقه فقط برای خودت فعال شد؛ درخواستت را در پیام بعدی بفرست تا با AI پاسخ بدهم. 🦊")
                return
            if activation == "run":
                # A personal AI session is independent from the group-wide normal speaker switch.
                allowed, notice = allow_ai_request(_chat_key(chat.id), _telegram_user_key(user.id), group_mode=True)
                if not allowed:
                    if notice:
                        await message.reply_text(notice)
                    return
                await _run_ai(update, ai_prompt or "", group_mode=True, rate_checked=True)
                return
            # Challenges and games get first chance to consume normal group messages.
            if has_pending_challenge(_chat_key(chat.id)):
                await message.reply_text(handle_challenge_answer(
                    _chat_key(chat.id), str(_telegram_user_key(user.id)),
                    user.full_name or user.username or str(user.id), text
                ))
                return
            if has_active_group_game(_chat_key(chat.id)):
                game_reply = answer_group_game(
                    _chat_key(chat.id), user.id, user.full_name or user.username or str(user.id), text
                )
                if game_reply:
                    await message.reply_text(game_reply)
                return

            # With the group speaker enabled, messages do not need a wake word.
            if not int(group_settings.get("speaker_enabled", 1)):
                return
            route, prepared = route_message(text)
            if route == "ready" and prepared:
                await _reply_prepared_with_thinking(message, prepared)
                logger.info("Telegram fast reply selected: mode=prepared group=true")
                return
            if activation == "blocked":
                logger.info("Telegram group AI skipped: sender disabled AI mode")
                return
            if not should_auto_answer(text):
                return
            allowed, notice = allow_ai_request(
                _chat_key(chat.id), _telegram_user_key(user.id), group_mode=True
            )
            if not allowed:
                if notice:
                    await message.reply_text(notice)
                return
            await _run_ai(update, text, group_mode=True, rate_checked=True)
            return

        prompt = wake_prompt or "سلام"
        settings = get_group_settings(_chat_key(chat.id))

        # Explicit moderation requests must keep working even when the AI speaker
        # is disabled; the speaker setting controls chat replies, not admin tools.
        try:
            if await _run_group_admin_intent(update, context, prompt):
                return
        except Exception:
            logger.exception("FOXY natural-language group admin action failed")
            await message.reply_text("⚠️ اجرای درخواست مدیریتی با خطا روبه‌رو شد؛ دسترسی ربات و پیام ریپلای‌شده را بررسی کن.")
            return

        activation, ai_prompt = process_ai_activation(
            "فاکسی " + prompt, "telegram", _chat_key(chat.id), _telegram_user_key(user.id)
        )
        logger.info("Telegram personal AI session matched: source=explicit-wake activation=%s", activation)
        if activation == "disabled":
            await message.reply_text("🌙 حالت هوش مصنوعی تو خاموش شد؛ فاکسی به حالت عادی برگشت. 🦊")
            return
        if activation == "armed":
            await message.reply_text("🧠 حالت هوش مصنوعی برای ۵ دقیقه فقط برای خودت فعال شد؛ درخواستت را در پیام بعدی بفرست تا با AI پاسخ بدهم. 🦊")
            return
        if activation == "run":
            prompt = ai_prompt or ""
            allowed, notice = allow_ai_request(_chat_key(chat.id), _telegram_user_key(user.id), group_mode=True)
            if not allowed:
                if notice:
                    await message.reply_text(notice)
                return
            await _run_ai(update, prompt, group_mode=True, rate_checked=True)
            return

        if not int(settings.get("speaker_enabled", 1)):
            await message.reply_text("🔕 سخنگوی هوشمند این گروه خاموش است. برای روشن‌کردن سخنگوی عادی، مدیر گروه باید «سخنگو روشن» را بفرستد.")
            return

        route, prepared = route_message(prompt)
        if route == "ready" and prepared:
            await _reply_prepared_with_thinking(message, prepared)
            logger.info("Telegram fast reply selected: mode=prepared group=true")
            return
        if should_auto_answer(prompt):
            allowed, notice = allow_ai_request(
                _chat_key(chat.id), _telegram_user_key(user.id), group_mode=True
            )
            if not allowed:
                if notice:
                    await message.reply_text(notice)
                return
            await _run_ai(update, prompt, group_mode=True, rate_checked=True)
        return

    if chat.type == ChatType.PRIVATE:
        if await _dispatch_persian_command(update, context, text):
            return
        if has_pending_challenge(_chat_key(chat.id)):
            await message.reply_text(handle_challenge_answer(
                _chat_key(chat.id), str(_telegram_user_key(user.id)),
                user.full_name or user.username or str(user.id), text
            ))
            return
        # Legacy explicit ! remains an AI shortcut; plain messages never call the model.
        if text.startswith("!"):
            prompt = text[1:].strip()
            if not prompt:
                await message.reply_text("بعد از ! متن سؤال را بنویس.")
                return
            await _run_ai(update, prompt)
            return
        activation, ai_prompt = process_ai_activation(
            text, "telegram", _chat_key(chat.id), _telegram_user_key(user.id)
        )
        if activation == "disabled":
            await message.reply_text("🌙 حالت هوش مصنوعی تو خاموش شد؛ تا وقتی دوباره روشنش نکنی، پاسخ خودکار AI برای پیام‌هایت متوقف می‌ماند. 🦊")
            return
        if activation == "armed":
            await message.reply_text("🦊 حالت هوش مصنوعی فعال شد؛ سؤال یا درخواستت را در پیام بعدی بفرست.")
            return
        if activation == "run":
            await _run_ai(update, ai_prompt or "")
            return
        route, prepared = route_message(text)
        if route == "ready" and prepared:
            await _reply_prepared_with_thinking(message, prepared)
            logger.info("Telegram fast reply selected: mode=prepared private=true")
            return
        if activation == "blocked":
            return
        if should_auto_answer(text):
            await _run_ai(update, text)
        return



async def group_poll_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    if chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        await message.reply_text("نظرسنجی را داخل گروه ایجاد کن.")
        return
    if not await _require_group_admin(update, context):
        return
    reply = create_group_poll(
        _chat_key(chat.id), str(_telegram_user_key(user.id)),
        user.full_name or user.username or str(user.id), _args(context),
    )
    await message.reply_text(reply)


async def group_vote_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    reply = vote_group_poll(
        _chat_key(chat.id), str(_telegram_user_key(user.id)), _args(context)
    )
    await message.reply_text(reply)


async def group_poll_results(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat:
        return
    await update.effective_message.reply_text(show_group_poll(_chat_key(chat.id)))


async def group_poll_close(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    chat = update.effective_chat
    if not chat:
        return
    await update.effective_message.reply_text(close_group_poll(_chat_key(chat.id)))


async def group_date_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("📅 تاریخ شمسی تهران: " + persian_date_text())


async def group_time_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("🕒 ساعت تهران: " + tehran_time_text(seconds=True))


async def group_voice_call_unavailable(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "ℹ️ Telegram Bot API در نسخهٔ فعلی امکان شروع یا پایان ویس‌چت گروه را برای ربات فراهم نمی‌کند؛ "
        "تماس صوتی را از خود برنامهٔ تلگرام شروع یا متوقف کن."
    )


async def group_show_locks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat:
        return
    settings = get_group_settings(_chat_key(chat.id))
    locks = _group_json_list(settings, "locked_types")
    if not locks:
        await update.effective_message.reply_text("🔓 هیچ قفل نوع پیامی فعال نیست.")
        return
    labels = [LOCK_LABELS.get(str(key), str(key)) for key in locks]
    await update.effective_message.reply_text("🔒 قفل‌های فعال گروه:\n" + "\n".join(f"• {label}" for label in labels))


async def group_link_warning(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    value = (context.args or [""])[0].strip().casefold()
    if value not in {"on", "off", "روشن", "خاموش"}:
        await update.effective_message.reply_text("استفاده: «اخطار لینک روشن» یا «اخطار لینک خاموش»")
        return
    enabled = value in {"on", "روشن"}
    set_group_setting(_chat_key(update.effective_chat.id), "link_warn", 1 if enabled else 0)
    log_action(_chat_key(update.effective_chat.id), update.effective_user.id, None, "link_warn", value)
    await update.effective_message.reply_text(
        "⚠️ اخطار خودکار لینک روشن شد." if enabled else "اخطار خودکار لینک خاموش شد."
    )


async def group_profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    target = getattr(message, "reply_to_message", None)
    target_user = getattr(target, "from_user", None) if target else None
    selected = target_user or user
    display_name = getattr(selected, "full_name", None) or getattr(selected, "username", None) or str(selected.id)
    await message.reply_text(member_profile(
        _chat_key(chat.id), int(selected.id), display_name,
        platform_user_id=_telegram_user_key(selected.id),
    ))


async def group_rank(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, actor = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not actor:
        return
    target_message = getattr(message, "reply_to_message", None)
    selected = getattr(target_message, "from_user", None) if target_message else actor
    if selected is None:
        await message.reply_text("کاربر موردنظر قابل شناسایی نیست.")
        return

    selected_id = int(selected.id)
    rank = "👤 کاربر عادی"
    if _is_owner(selected_id):
        rank = "👑 مالک اصلی FOXY"
    elif chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        settings = get_group_settings(_chat_key(chat.id))
        if str(settings.get("group_owner_id") or "") == str(selected_id):
            rank = "👑 مالک داخلی همین گروه"
        elif is_group_manager(_chat_key(chat.id), selected_id):
            rank = "🛡 مدیر داخلی FOXY"
        elif str(selected_id) in {str(item) for item in _group_json_list(settings, "special_users")}:
            rank = "⭐ کاربر ویژهٔ همین گروه"
        elif str(selected_id) in {str(item) for item in _group_json_list(settings, "exempt_users")}:
            rank = "🟢 کاربر معاف از فیلترهای همین گروه"
        else:
            try:
                member = await context.bot.get_chat_member(chat.id, selected_id)
                if member.status in {ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR}:
                    rank = "🔰 مدیر رسمی گروه در تلگرام"
            except TelegramError:
                pass
    display_name = getattr(selected, "full_name", None) or getattr(selected, "username", None) or str(selected_id)
    await message.reply_text(
        f"🏅 مقام {display_name} در FOXY:\n{rank}\n"
        "این مقام، نقش داخلی FOXY است و رتبهٔ رسمی حساب را تغییر نمی‌دهد."
    )


async def _is_group_local_owner(update: Update) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return False
    settings = get_group_settings(_chat_key(chat.id))
    return _is_owner(user.id) or str(settings.get("group_owner_id") or "") == str(user.id)


async def _update_group_user_list_owner(
    update: Update, key: str, enabled: bool
) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    target = _reply_target(update)
    if not target:
        await message.reply_text("برای این دستور روی پیام کاربر موردنظر ریپلای کن.")
        return
    if target.is_bot or target.id == user.id:
        await message.reply_text("این تغییر روی حساب خودت یا ربات انجام نمی‌شود.")
        return
    settings = get_group_settings(_chat_key(chat.id))
    values = {str(item) for item in _group_json_list(settings, key)}
    if enabled:
        values.add(str(target.id))
    else:
        values.discard(str(target.id))
    set_group_setting(_chat_key(chat.id), key, json.dumps(sorted(values), ensure_ascii=False))
    log_action(_chat_key(chat.id), user.id, target.id, key, "enabled" if enabled else "disabled")
    await message.reply_text(
        f"✅ {target.full_name} " + ("به فهرست اضافه شد." if enabled else "از فهرست حذف شد.")
    )


async def group_special_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _is_group_local_owner(update):
        await update.effective_message.reply_text("فقط مالک داخلی همین گروه یا مالک اصلی FOXY می‌تواند کاربر ویژه تعیین کند.")
        return
    await _update_group_user_list_owner(update, "special_users", True)


async def group_special_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _is_group_local_owner(update):
        await update.effective_message.reply_text("فقط مالک داخلی همین گروه یا مالک اصلی FOXY می‌تواند ویژه را حذف کند.")
        return
    await _update_group_user_list_owner(update, "special_users", False)


async def group_exempt_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    await _update_group_user_list_with_context(update, context, "exempt_users", True)


async def group_exempt_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    await _update_group_user_list_with_context(update, context, "exempt_users", False)


async def _update_group_user_list_with_context(update, context, key: str, enabled: bool) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    target = _reply_target(update)
    if not target:
        await message.reply_text("برای این دستور روی پیام کاربر موردنظر ریپلای کن.")
        return
    settings = get_group_settings(_chat_key(chat.id))
    values = {str(item) for item in _group_json_list(settings, key)}
    if enabled:
        values.add(str(target.id))
    else:
        values.discard(str(target.id))
    set_group_setting(_chat_key(chat.id), key, json.dumps(sorted(values), ensure_ascii=False))
    log_action(_chat_key(chat.id), user.id, target.id, key, "enabled" if enabled else "disabled")
    await message.reply_text(
        f"✅ {target.full_name} " + ("از فیلترهای خودکار معاف شد." if enabled else "از فهرست معاف‌ها حذف شد.")
    )


async def group_set_nickname(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_group_profile_map_value(update, context, "nicknames", "لقب")


async def group_set_original(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_group_profile_map_value(update, context, "originals", "اصل")


async def _set_group_profile_map_value(update, context, key: str, label: str) -> None:
    if not await _require_group_admin(update, context):
        return
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    target = _reply_target(update)
    value = _args(context)
    if not target:
        await message.reply_text("برای تنظیم، روی پیام کاربر ریپلای کن.")
        return
    if not value or len(value) > 80:
        await message.reply_text(f"متن {label} باید ۱ تا ۸۰ نویسه باشد.")
        return
    settings = get_group_settings(_chat_key(chat.id))
    mapping = _group_json_map(settings, key)
    mapping[str(target.id)] = value
    set_group_setting(_chat_key(chat.id), key, json.dumps(mapping, ensure_ascii=False))
    log_action(_chat_key(chat.id), user.id, target.id, key, "updated")
    await message.reply_text(f"✅ {label} {target.full_name} در همین گروه ثبت شد.")


async def group_remove_nickname(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _remove_group_profile_map_value(update, context, "nicknames", "لقب")


async def group_remove_original(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _remove_group_profile_map_value(update, context, "originals", "اصل")


async def _remove_group_profile_map_value(update, context, key: str, label: str) -> None:
    if not await _require_group_admin(update, context):
        return
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    target = _reply_target(update)
    if not target:
        await message.reply_text(f"برای حذف {label} روی پیام کاربر ریپلای کن.")
        return
    settings = get_group_settings(_chat_key(chat.id))
    mapping = _group_json_map(settings, key)
    mapping.pop(str(target.id), None)
    set_group_setting(_chat_key(chat.id), key, json.dumps(mapping, ensure_ascii=False))
    log_action(_chat_key(chat.id), user.id, target.id, key, "removed")
    await message.reply_text(f"✅ {label} {target.full_name} حذف شد.")


async def group_show_nickname(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _show_group_profile_map_value(update, "nicknames", "لقب")


async def group_show_original(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _show_group_profile_map_value(update, "originals", "اصل")


async def _show_group_profile_map_value(update, key: str, label: str) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    target = _reply_target(update) or user
    mapping = _group_json_map(get_group_settings(_chat_key(chat.id)), key)
    value = mapping.get(str(target.id))
    await message.reply_text(f"{label}: {value}" if value else f"برای این عضو {label} ثبت نشده است.")


async def group_owner_transfer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user or not await _is_group_local_owner(update):
        if message:
            await message.reply_text("فقط مالک داخلی همین گروه می‌تواند انتقال مالکیت را شروع کند.")
        return
    target = _reply_target(update)
    if not target or target.is_bot or target.id == user.id:
        await message.reply_text("برای انتقال مالکیت، روی پیام عضو جدید ریپلای کن.")
        return
    _PENDING_GROUP_OWNER_TRANSFERS[int(chat.id)] = (int(target.id), time.monotonic() + 300)
    await message.reply_text(
        f"👑 درخواست انتقال مالکیت برای {target.full_name} ثبت شد. "
        "عضو مقصد باید تا ۵ دقیقه عبارت «تأیید انتقال مالکیت» را در همین گروه بفرستد."
    )


async def group_owner_accept(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    pending = _PENDING_GROUP_OWNER_TRANSFERS.get(int(chat.id))
    if not pending or pending[1] < time.monotonic():
        _PENDING_GROUP_OWNER_TRANSFERS.pop(int(chat.id), None)
        await message.reply_text("درخواست انتقال مالکیت فعالی وجود ندارد یا زمان آن تمام شده است.")
        return
    if int(user.id) != pending[0]:
        await message.reply_text("فقط عضو انتخاب‌شده می‌تواند انتقال مالکیت را تأیید کند.")
        return
    set_group_setting(_chat_key(chat.id), "group_owner_id", str(user.id))
    _PENDING_GROUP_OWNER_TRANSFERS.pop(int(chat.id), None)
    log_action(_chat_key(chat.id), user.id, user.id, "owner-transfer", "confirmed")
    await message.reply_text("✅ انتقال مالکیت داخلی FOXY انجام شد. مالک جدید اکنون مدیریت اصلی همین گروه را دارد.")


async def group_idea_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    display_name = user.full_name or user.username or str(user.id)
    await message.reply_text(submit_group_idea(
        _chat_key(chat.id), str(_telegram_user_key(user.id)), display_name, _args(context)
    ))


async def group_ideas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    await _reply_long(update.effective_message, owner_ideas_text())


async def group_idea_done_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    await update.effective_message.reply_text(mark_idea_done(_args(context)))


async def challenge_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not user or not chat:
        return
    reply = handle_challenge(
        _chat_key(chat.id),
        str(_telegram_user_key(user.id)),
        user.full_name or user.username or str(user.id),
        _args(context),
    )
    await message.reply_text(reply)


async def joke(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return
    await message.reply_text(get_joke(_args(context), _chat_key(chat.id)))


async def search_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    query = _args(context)
    if not query:
        await message.reply_text("مثال: /search جدیدترین اخبار فناوری")
        return
    status = await message.reply_text("🔎 دارم در وب جست‌وجو می‌کنم...")
    try:
        results = await web_search(query)
        if not results:
            text = "نتیجه‌ای پیدا نکردم. عبارت دیگری امتحان کن."
        else:
            parts = ["🔎 نتایج جست‌وجو:"]
            for i, item in enumerate(results[:5], 1):
                parts.append(f"{i}. {item['title']}\n{item['body']}\n{item['url']}")
            text = "\n\n".join(parts)
        try:
            await status.delete()
        except TelegramError:
            pass
        await _reply_long(message, text)
    except Exception:
        logger.exception("Telegram web search failed")
        try:
            await status.edit_text("جست‌وجوی وب فعلاً در دسترس نیست. کمی بعد دوباره تلاش کن.")
        except TelegramError:
            await message.reply_text("جست‌وجوی وب فعلاً در دسترس نیست. کمی بعد دوباره تلاش کن.")


async def research_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    query = _args(context)
    if not query:
        await message.reply_text("مثال: /research تازه‌ترین قابلیت‌های پایتون")
        return
    try:
        results = await web_search(query)
        if not results:
            await message.reply_text("نتیجه‌ای پیدا نکردم؛ عبارت دیگری امتحان کن.")
            return
        context_text = "\n\n".join(
            f"عنوان: {x['title']}\nخلاصه: {x['body']}\nپیوند: {x['url']}" for x in results
        )
        group_mode = bool(update.effective_chat and update.effective_chat.type in {ChatType.GROUP, ChatType.SUPERGROUP})
        await _run_ai(update, "با استفاده از نتایج وب، این موضوع را خلاصه و منبع‌ها را ذکر کن: " + query,
                      search_context=context_text, group_mode=group_mode)
    except Exception:
        logger.exception("Telegram research failed")
        await message.reply_text("جست‌وجو ناموفق بود؛ بعداً دوباره امتحان کن.")


async def remember(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    note = _args(context)
    if not note:
        await update.effective_message.reply_text("مثال: /remember من به بازی‌سازی علاقه دارم")
        return
    if len(note) > 500:
        await update.effective_message.reply_text("یادداشت خیلی طولانی است؛ حداکثر ۵۰۰ نویسه.")
        return
    add_memory(_telegram_user_key(user.id), note)
    await update.effective_message.reply_text("یادداشت فقط برای همین حساب تلگرام ذخیره شد. برای دیدنش /memory و برای پاک‌کردنش /forget را بزن.")


async def memory(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    items = get_memories(_telegram_user_key(user.id))
    if not items:
        await update.effective_message.reply_text("هنوز یادداشتی ذخیره نکرده‌ای.")
        return
    await _reply_long(update.effective_message, "🧠 یادداشت‌های ذخیره‌شده:\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(items, 1)))


async def forget(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    clear_memories(_telegram_user_key(update.effective_user.id))
    await update.effective_message.reply_text("یادداشت‌های حساب تلگرام پاک شدند. ✅")


async def clearhistory(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    clear_history(_chat_key(update.effective_chat.id), _telegram_user_key(update.effective_user.id))
    await update.effective_message.reply_text("تاریخچه گفتگوی تلگرام پاک شد. ✅")


async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    owner_note = "این شناسه را در TELEGRAM_OWNER_IDS در Render بگذار تا دسترسی مالک فعال شود." if not _is_owner(user.id) else "دسترسی مالک تلگرام فعال است."
    await update.effective_message.reply_text(f"شناسه عددی تلگرام شما: {user.id}\n{owner_note}")


async def owner_only(update: Update) -> bool:
    user = update.effective_user
    if user and _is_owner(user.id):
        return True
    await update.effective_message.reply_text("این دستور فقط برای مالک تلگرام FOXY AI فعال است.")
    return False


async def ownerpanel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    await update.effective_message.reply_text(
        "👑 پنل مالک FOXY AI (تلگرام)\n\n"
        f"حالت یادگیری فعلی: {learning_mode_label()}\n"
        "حالت یادگیری روشن/خاموش: /learning on|off\n"
        "/teachprompt متن — تنظیم دستورالعمل مشترک (فقط با حالت یادگیری روشن)\n"
        "/teach متن — افزودن دانش مشترک (فقط با حالت یادگیری روشن)\n"
        "/knowledge — نمایش دانش مشترک\n"
        "/unlearn شناسه — حذف دانش\n"
        "/dbstatus — بررسی دیتابیس"
    )



async def showprompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    prompt = get_training_prompt()
    await _reply_long(update.effective_message, prompt or "هنوز دستورالعمل اختصاصی مالک ثبت نشده است.")


async def suggest(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    content = _args(context)
    if not user or not content:
        await update.effective_message.reply_text("مثال: پیشنهاد دانش اطلاعات درست و مفید برای FOXY")
        return
    if len(content) > 1200:
        await update.effective_message.reply_text("پیشنهاد حداکثر ۱۲۰۰ نویسه باشد.")
        return
    item_id = suggest_knowledge(content, _telegram_user_key(user.id))
    await update.effective_message.reply_text(
        f"✅ پیشنهادت برای بررسی مالک ثبت شد. شناسه: {item_id}\n"
        "تا زمان تأیید مالک وارد دانش مشترک نمی‌شود."
    )


async def suggestions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    items = get_knowledge_suggestions(30)
    if not items:
        await update.effective_message.reply_text("پیشنهاد دانشی در انتظار بررسی وجود ندارد.")
        return
    lines = ["📥 پیشنهادهای دانشی کاربران:"]
    lines.extend(
        f"\n#{item['id']} | فرستنده: {item['suggested_by']}\n{item['content']}\n"
        f"برای تأیید: تأیید پیشنهاد {item['id']} | برای رد: رد پیشنهاد {item['id']}"
        for item in items
    )
    await _reply_long(update.effective_message, "\n".join(lines))


async def approve_suggestion(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    if not is_learning_mode_enabled():
        await update.effective_message.reply_text("🔒 حالت یادگیری خاموش است؛ ابتدا «حالت یادگیری روشن» را بفرست.")
        return
    raw = _args(context)
    if not raw.isdigit():
        await update.effective_message.reply_text("شناسه پیشنهاد را بنویس؛ مثال: تأیید پیشنهاد ۱۲")
        return
    ok = approve_knowledge_suggestion(int(raw), int(update.effective_user.id))
    if ok:
        invalidate_training_context_cache()
    await update.effective_message.reply_text(
        "✅ پیشنهاد تأیید شد و به دانش مشترک اضافه شد." if ok else "پیشنهاد پیدا نشد یا قبلاً بررسی شده است."
    )


async def reject_suggestion(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    raw = _args(context)
    if not raw.isdigit():
        await update.effective_message.reply_text("شناسه پیشنهاد را بنویس؛ مثال: رد پیشنهاد ۱۲")
        return
    ok = reject_knowledge_suggestion(int(raw))
    await update.effective_message.reply_text(
        "پیشنهاد رد شد." if ok else "پیشنهاد پیدا نشد یا قبلاً بررسی شده است."
    )


async def learning_mode_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    action = _args(context).strip().casefold()
    if action in {"on", "روشن", "فعال"}:
        set_learning_mode_enabled(True)
        reply = "🧠✅ حالت یادگیری روشن شد. فقط مالک اصلی تلگرام می‌تواند آموزش و دستورالعمل مشترک ثبت کند."
    elif action in {"off", "خاموش", "غیرفعال"}:
        set_learning_mode_enabled(False)
        reply = "🔒 حالت یادگیری خاموش شد. دانش قبلی حفظ می‌شود، اما ثبت آموزش جدید متوقف است."
    elif action in {"status", "وضعیت", ""}:
        reply = f"🧠 وضعیت حالت یادگیری: {learning_mode_label()}\nتغییر این وضعیت فقط برای مالک اصلی مجاز است."
    else:
        reply = "استفاده: حالت یادگیری روشن | حالت یادگیری خاموش | وضعیت یادگیری"
    await update.effective_message.reply_text(reply)



async def teachprompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    if not is_learning_mode_enabled():
        await update.effective_message.reply_text("🔒 حالت یادگیری خاموش است. ابتدا «حالت یادگیری روشن» را بفرست.")
        return
    prompt = _args(context)
    if not prompt:
        await update.effective_message.reply_text("مثال: /teachprompt همیشه فارسی روان و کوتاه جواب بده.")
    elif len(prompt) > 2500:
        await update.effective_message.reply_text("متن آموزشی خیلی طولانی است؛ حداکثر ۲۵۰۰ نویسه.")
    else:
        set_training_prompt(prompt)
        invalidate_training_context_cache()
        await update.effective_message.reply_text("✅ دستورالعمل مشترک ذخیره شد و از گفتگوی بعدی در هر سه پیام‌رسان اعمال می‌شود.")

async def teach(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    if not is_learning_mode_enabled():
        await update.effective_message.reply_text("🔒 حالت یادگیری خاموش است. ابتدا «حالت یادگیری روشن» را بفرست.")
        return
    content = _args(context)
    if not content:
        await update.effective_message.reply_text("مثال: /teach نام رسمی سازنده ربات FOXY AI است.")
    elif len(content) > 1200:
        await update.effective_message.reply_text("هر مورد دانش حداکثر ۱۲۰۰ نویسه باشد.")
    else:
        item_id = add_shared_knowledge(content, _telegram_user_key(update.effective_user.id))
        invalidate_training_context_cache()
        await update.effective_message.reply_text(f"✅ این مورد به دانش مشترک هر دو ربات اضافه شد. شناسه: {item_id}")


async def knowledge(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    items = get_shared_knowledge(30)
    if not items:
        await update.effective_message.reply_text("هنوز دانش مشترکی ثبت نشده است.")
        return
    lines = [f"#{x['id']} — {x['content']}" for x in items]
    await _reply_long(update.effective_message, "📚 دانش مشترک FOXY AI:\n\n" + "\n\n".join(lines))


async def unlearn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    raw = _args(context)
    if not raw.isdigit():
        await update.effective_message.reply_text("استفاده: /unlearn شناسه")
    else:
        ok = delete_shared_knowledge(int(raw))
        if ok:
            invalidate_training_context_cache()
        await update.effective_message.reply_text("مورد دانش حذف شد. ✅" if ok else "چنین شناسه‌ای پیدا نشد.")


async def dbstatus(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    try:
        check_storage_connection()
        await update.effective_message.reply_text(f"✅ پایگاه داده متصل است. نوع ذخیره‌سازی: {get_storage_backend()}.")
    except Exception:
        logger.exception("Telegram database check failed")
        await update.effective_message.reply_text("❌ اتصال پایگاه داده برقرار نشد. تنظیم DATABASE_URL را بررسی کن.")


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show safe, user-facing health information without exposing server secrets."""
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return

    lines = [
        "🦊 وضعیت FOXY AI",
        "ربات: ✅ فعال و آنلاین",
        f"هوش مصنوعی: {'✅ تنظیم شده' if AI_API_KEY and AI_MODEL else '⚠️ تنظیم نشده'}",
    ]

    def _storage_status() -> str:
        check_storage_connection()
        return get_storage_backend()

    try:
        backend = await asyncio.to_thread(_storage_status)
        lines.append(f"پایگاه داده: ✅ متصل ({backend})")
    except Exception:
        logger.exception("Telegram public status database check failed")
        lines.append("پایگاه داده: ❌ در دسترس نیست")

    if chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        try:
            me = await context.bot.get_me()
            member = await context.bot.get_chat_member(chat.id, me.id)
            raw_status = getattr(member, "status", "")
            member_status = str(getattr(raw_status, "value", raw_status))
            if member_status in {"administrator", "creator"}:
                lines.append("دسترسی گروه: ✅ ربات مدیر گروه است")
            else:
                lines.append("دسترسی گروه: ⚠️ ربات مدیر گروه نیست؛ ابزارهای مدیریتی محدودند")
        except Exception as exc:
            logger.info("Telegram group status check failed: %s", type(exc).__name__)
            lines.append("دسترسی گروه: ⚠️ وضعیت ادمین قابل بررسی نبود")

    await message.reply_text("\n".join(lines))



async def _is_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    if not chat or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP} or not user:
        return False
    settings = get_group_settings(_chat_key(chat.id))
    special_users = {str(item) for item in _group_json_list(settings, "special_users")}
    if _is_owner(user.id) or is_group_manager(_chat_key(chat.id), user.id) or str(user.id) in special_users:
        return True
    key = (chat.id, user.id)
    now = time.monotonic()
    cached = _ADMIN_CACHE.get(key)
    if cached and now - cached[0] < _ADMIN_CACHE_TTL:
        return cached[1]
    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        is_admin = member.status in {ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR}
    except TelegramError:
        is_admin = False
    _ADMIN_CACHE[key] = (now, is_admin)
    return is_admin


async def _require_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    if not chat or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        await message.reply_text("این دستور فقط داخل گروه قابل استفاده است.")
        return False
    if not await _is_group_admin(update, context):
        await message.reply_text("این فرمان فقط برای مدیران گروه یا مدیرهای ثبت‌شدهٔ FOXY فعال است.")
        return False
    return True


def _reply_target(update: Update):
    message = update.effective_message
    target_message = getattr(message, "reply_to_message", None) if message else None
    target = getattr(target_message, "from_user", None) if target_message else None
    return target


async def _safe_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = _reply_target(update)
    if not target:
        await update.effective_message.reply_text("برای این فرمان باید روی پیام عضو موردنظر ریپلای کنی.")
        return None
    user = update.effective_user
    if user and target.id == user.id:
        await update.effective_message.reply_text("نمی‌توانی این عملیات را روی حساب خودت اجرا کنی.")
        return None
    if _is_owner(target.id):
        await update.effective_message.reply_text("این عملیات روی مالک ثبت‌شدهٔ ربات اجرا نمی‌شود.")
        return None
    try:
        member = await context.bot.get_chat_member(update.effective_chat.id, target.id)
        if member.status in {ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR}:
            await update.effective_message.reply_text("این عملیات روی مدیران گروه اجرا نمی‌شود.")
            return None
    except TelegramError:
        pass
    return target



async def group_admin_role(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, actor = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not actor or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return
    settings = get_group_settings(_chat_key(chat.id))
    if str(settings.get("group_owner_id") or "") != str(actor.id):
        await message.reply_text("فقط اولین نفری که «نصب» را در این گروه فرستاده می‌تواند مدیرهای FOXY را تعیین کند.")
        return
    target = _reply_target(update)
    if not target:
        await message.reply_text("برای مدیرکردن یا حذف مدیر، روی پیام عضو موردنظر ریپلای کن.")
        return
    enabled = bool(context.args and context.args[0].lower() == "add")
    ok, reason = set_group_admin(_chat_key(chat.id), actor.id, target.id, enabled)
    if ok:
        await message.reply_text(
            f"✅ دسترسی مدیر FOXY برای {target.full_name} " +
            ("فعال شد." if enabled else "برداشته شد.")
        )
    elif reason == "unchanged":
        await message.reply_text("وضعیت این عضو از قبل همین‌طور است.")
    else:
        await message.reply_text("تغییر نقش انجام نشد.")


async def group_speaker(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    value = (context.args or [""])[0].lower()
    if value not in {"on", "off"}:
        await update.effective_message.reply_text("بنویس «هوش مصنوعی روشن» یا «هوش مصنوعی خاموش».")
        return
    enabled = value == "on"
    set_group_setting(_chat_key(update.effective_chat.id), "speaker_enabled", 1 if enabled else 0)
    await update.effective_message.reply_text(
        "🤖 پاسخ‌گویی هوشمند گروه روشن شد." if enabled else
        "🔕 پاسخ‌گویی هوشمند گروه خاموش شد؛ فرمان‌های مدیریتی همچنان در دسترس‌اند."
    )


async def group_ai_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Enable or disable a five-minute AI session for the invoking Telegram user only."""
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user:
        return
    value = (context.args or [""])[0].strip().casefold()
    if value not in {"on", "off", "روشن", "خاموش"}:
        await message.reply_text("استفاده: «فاکسی هوش مصنوعی روشن» یا «فاکسی خاموش».")
        return
    enabled = value in {"on", "روشن"}
    chat_key = _chat_key(chat.id)
    user_key = _telegram_user_key(user.id)
    if enabled:
        set_pending_ai("telegram", chat_key, user_key, ttl_seconds=300)
    else:
        disable_ai_mode("telegram", chat_key, user_key)
    if chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        log_action(chat_key, user.id, None, "ai-mode", "on" if enabled else "off")
    await message.reply_text(
        "🧠 حالت هوش مصنوعی برای ۵ دقیقه فقط برای خودت فعال شد؛ درخواستت را در پیام بعدی بفرست تا با AI پاسخ بدهم. 🦊"
        if enabled else
        "🌙 حالت هوش مصنوعی تو خاموش شد؛ پاسخ‌های عادی طبق تنظیمات گروه ادامه دارند. 🦊"
    )


_GROUP_REPLY_STYLE_LABELS = {
    "polite": "مودب", "casual": "خودمانی", "brief": "کم‌حرف",
    "verbose": "پرحرف", "fun": "شوخ", "default": "پیش‌فرض",
}


async def group_reply_style(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, actor = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat:
        return
    style = (context.args or ["status"])[0].strip().casefold()
    if chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        await message.reply_text("تنظیم لحن فقط داخل گروه قابل استفاده است.")
        return
    if style == "status":
        current = get_group_settings(_chat_key(chat.id)).get("reply_style", "casual")
        await message.reply_text(
            f"✍️ حالت نوشتاری فعلی فاکسی در این گروه: «{_GROUP_REPLY_STYLE_LABELS.get(str(current), 'خودمانی')}» 🦊"
        )
        return
    if style not in _GROUP_REPLY_STYLE_LABELS:
        await message.reply_text("حالت نامعتبر است؛ یکی از حالت‌های مودب، خودمانی، کم‌حرف، پرحرف، شوخ یا خاموش را انتخاب کن.")
        return
    if not await _require_group_admin(update, context):
        return
    set_group_setting(_chat_key(chat.id), "reply_style", style)
    log_action(_chat_key(chat.id), actor.id if actor else None, None, "reply-style", style)
    await message.reply_text(
        "🌙 لحن اختصاصی خاموش شد و به پیش‌فرض برگشت؛ سخنگوی گروه همچنان فعال می‌ماند. 🦊"
        if style == "default" else
        f"✍️ لحن پاسخ‌های هوش مصنوعی این گروه روی «{_GROUP_REPLY_STYLE_LABELS[style]}» ذخیره شد. 🦊"
    )


async def group_number_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        await update.effective_message.reply_text("بازی حدس عدد را داخل گروه اجرا کن.")
        return
    await update.effective_message.reply_text(start_group_number_game(_chat_key(chat.id)))


async def group_word_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if not chat or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        await update.effective_message.reply_text("بازی کلمات را داخل گروه اجرا کن.")
        return
    await update.effective_message.reply_text(start_group_word_game(_chat_key(chat.id)))


async def capture_welcome_gif(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, chat, user = update.effective_message, update.effective_chat, update.effective_user
    if not message or not chat or not user or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}:
        return
    caption = (message.caption or "").strip().casefold()
    if caption not in {"ثبت گیفت", "تنظیم گیفت", "گیفت خوشامدگویی"}:
        return
    settings = get_group_settings(_chat_key(chat.id))
    if str(settings.get("group_owner_id") or "") != str(user.id):
        await message.reply_text("فقط مالک اصلی FOXY در این گروه می‌تواند گیفت خوشامدگویی را تغییر دهد.")
        return
    animation = getattr(message, "animation", None)
    file_id = getattr(animation, "file_id", None)
    if not file_id:
        await message.reply_text("فایل گیف دریافت نشد؛ یک GIF همراه کپشن «ثبت گیفت» بفرست.")
        return
    set_group_setting(_chat_key(chat.id), "welcome_gif_id", str(file_id))
    await message.reply_text("✅ گیفت خوشامدگویی ذخیره شد؛ هنگام ورود اعضای جدید استفاده می‌شود.")


async def group_admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    await update.effective_message.reply_text(
        group_help_text("تلگرام") + "\n\n📋 برای کپی خودکار هر دستور مدیریتی، دکمهٔ همان دستور را بزن.",
        reply_markup=_copy_command_keyboard(_GROUP_COPY_COMMANDS),
    )


async def group_warn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    target = await _safe_target(update, context)
    if not target:
        return
    chat_id = _chat_key(update.effective_chat.id)
    count = add_warning(chat_id, target.id)
    log_action(chat_id, update.effective_user.id, target.id, "warn", f"count={count}")
    suffix = ""
    if count >= WARNING_LIMIT:
        until = datetime.now(timezone.utc) + timedelta(hours=24)
        try:
            await context.bot.restrict_chat_member(
                update.effective_chat.id, target.id,
                permissions=ChatPermissions.no_permissions(),
                until_date=until,
            )
            suffix = " ⛔ حد اخطار تکمیل شد؛ سکوت ۲۴ ساعته اعمال شد."
            log_action(chat_id, update.effective_user.id, target.id, "auto-mute", "warning limit reached")
        except TelegramError:
            suffix = " ⚠️ حد اخطار تکمیل شد؛ ولی ربات مجوز سکوت‌کردن عضو را ندارد."
    await update.effective_message.reply_text(f"⚠️ برای {target.full_name} اخطار ثبت شد: {count}/{WARNING_LIMIT}.{suffix}")


async def group_warnings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    target = _reply_target(update)
    if not target:
        await update.effective_message.reply_text("برای مشاهده اخطارها روی پیام عضو ریپلای کن.")
        return
    count = get_warnings(_chat_key(update.effective_chat.id), target.id)
    await update.effective_message.reply_text(f"اخطارهای {target.full_name}: {count}")


async def group_clearwarns(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    target = await _safe_target(update, context)
    if not target:
        return
    chat_id = _chat_key(update.effective_chat.id)
    clear_warnings(chat_id, target.id)
    log_action(chat_id, update.effective_user.id, target.id, "clearwarns")
    await update.effective_message.reply_text("✅ اخطارهای این عضو پاک شد.")


async def group_ban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    target = _reply_target(update)
    reason_parts = list(context.args or [])
    if target is None:
        raw_id = reason_parts.pop(0).strip() if reason_parts else ""
        if not raw_id.isdigit():
            await update.effective_message.reply_text(
                "برای بن، روی پیام کاربر ریپلای کن یا شناسهٔ عددی او را بنویس؛ مثال: بن ۱۲۳۴۵۶"
            )
            return
        target_id = int(raw_id)
        display_name = str(target_id)
        if update.effective_user and target_id == update.effective_user.id:
            await update.effective_message.reply_text("نمی‌توانی خودت را از گروه مسدود کنی.")
            return
        if _is_owner(target_id):
            await update.effective_message.reply_text("این عملیات روی مالک ثبت‌شدهٔ ربات اجرا نمی‌شود.")
            return
    else:
        if target.is_bot or (update.effective_user and target.id == update.effective_user.id):
            await update.effective_message.reply_text("نمی‌توانی این عملیات را روی حساب خودت یا یک ربات اجرا کنی.")
            return
        if _is_owner(target.id):
            await update.effective_message.reply_text("این عملیات روی مالک ثبت‌شدهٔ ربات اجرا نمی‌شود.")
            return
        target_id = int(target.id)
        display_name = target.full_name
    reason = " ".join(reason_parts)[:250] or "بدون دلیل"
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, target_id)
        log_action(_chat_key(update.effective_chat.id), update.effective_user.id, target_id, "ban", reason)
        await update.effective_message.reply_text(f"🚫 {display_name} از گروه مسدود شد.")
    except TelegramError:
        await update.effective_message.reply_text("عملیات انجام نشد؛ شناسه و دسترسی Ban Users ربات را بررسی کن.")


async def group_kick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    target = await _safe_target(update, context)
    if not target:
        return
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, target.id)
        await context.bot.unban_chat_member(update.effective_chat.id, target.id, only_if_banned=True)
        log_action(_chat_key(update.effective_chat.id), update.effective_user.id, target.id, "kick")
        await update.effective_message.reply_text(f"👢 {target.full_name} از گروه خارج شد و امکان ورود دوباره دارد.")
    except TelegramError:
        await update.effective_message.reply_text("اخراج انجام نشد؛ مجوز Ban Users ربات را بررسی کن.")


async def group_unban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    raw = (context.args or [""])[0].strip()
    if not raw.isdigit():
        await update.effective_message.reply_text("استفاده: /unban شناسه_عددی_کاربر")
        return
    user_id = int(raw)
    try:
        await context.bot.unban_chat_member(update.effective_chat.id, user_id, only_if_banned=True)
        log_action(_chat_key(update.effective_chat.id), update.effective_user.id, user_id, "unban")
        await update.effective_message.reply_text("✅ محدودیت ورود این شناسه برداشته شد.")
    except TelegramError:
        await update.effective_message.reply_text("رفع مسدودی انجام نشد؛ شناسه و مجوز ربات را بررسی کن.")


async def group_mute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    target = await _safe_target(update, context)
    if not target:
        return
    raw = (context.args or ["60"])[0]
    try:
        minutes = max(1, min(10080, int(raw)))
    except ValueError:
        await update.effective_message.reply_text("مدت را به دقیقه وارد کن؛ مثال: /mute 30 دلیل")
        return
    reason = " ".join(context.args[1:])[:200] if len(context.args or []) > 1 else "بدون دلیل"
    until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    permissions = ChatPermissions(
        can_send_messages=False, can_send_audios=False, can_send_documents=False,
        can_send_photos=False, can_send_videos=False, can_send_video_notes=False,
        can_send_voice_notes=False, can_send_polls=False, can_send_other_messages=False,
        can_add_web_page_previews=False,
    )
    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id, target.id, permissions=permissions, until_date=until
        )
        log_action(_chat_key(update.effective_chat.id), update.effective_user.id, target.id, "mute", f"{minutes}m: {reason}")
        await update.effective_message.reply_text(f"🔇 {target.full_name} به مدت {minutes} دقیقه محدود شد.")
    except TelegramError:
        await update.effective_message.reply_text("سکوت انجام نشد؛ مجوز Restrict Members ربات را بررسی کن.")


async def group_unmute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    target = await _safe_target(update, context)
    if not target:
        return
    try:
        chat = await context.bot.get_chat(update.effective_chat.id)
        permissions = chat.permissions or ChatPermissions(can_send_messages=True)
        await context.bot.restrict_chat_member(update.effective_chat.id, target.id, permissions=permissions)
        log_action(_chat_key(update.effective_chat.id), update.effective_user.id, target.id, "unmute")
        await update.effective_message.reply_text(f"✅ محدودیت پیام {target.full_name} برداشته شد.")
    except TelegramError:
        await update.effective_message.reply_text("رفع سکوت انجام نشد؛ مجوز Restrict Members ربات را بررسی کن.")


async def group_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    message = update.effective_message
    chat = update.effective_chat
    raw_count = _args(context)
    if raw_count:
        try:
            count = max(1, min(100, int(raw_count.split()[0])))
        except (ValueError, TypeError):
            await message.reply_text("برای حذف گروهی تعداد ۱ تا ۱۰۰ را وارد کن؛ مثال: حذف پیام ۳۰")
            return
        deleted = 0
        # Telegram message IDs are monotonically increasing, but gaps are normal.
        for offset in range(count):
            try:
                await context.bot.delete_message(chat.id, message.message_id - offset)
                deleted += 1
            except TelegramError:
                continue
        log_action(_chat_key(chat.id), update.effective_user.id, None, "bulk-delete", f"deleted={deleted}")
        await context.bot.send_message(chat.id, f"🧹 حذف گروهی پایان یافت؛ {deleted} پیام حذف شد.")
        return
    target_message = getattr(message, "reply_to_message", None)
    if not target_message:
        await message.reply_text("برای حذف یک پیام، روی آن ریپلای کن؛ برای حذف گروهی بنویس «حذف پیام ۳۰».")
        return
    try:
        await target_message.delete()
        log_action(_chat_key(chat.id), update.effective_user.id, getattr(target_message.from_user, "id", None), "delete")
    except TelegramError:
        await message.reply_text("حذف نشد؛ مجوز Delete Messages را بررسی کن.")


async def group_pin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    target_message = getattr(update.effective_message, "reply_to_message", None)
    if not target_message:
        await update.effective_message.reply_text("برای سنجاق، روی پیام ریپلای کن و /pin بزن.")
        return
    try:
        await target_message.pin()
        log_action(_chat_key(update.effective_chat.id), update.effective_user.id, getattr(target_message.from_user, "id", None), "pin")
        await update.effective_message.reply_text("📌 پیام سنجاق شد.")
    except TelegramError:
        await update.effective_message.reply_text("سنجاق نشد؛ مجوز Pin Messages را بررسی کن.")


async def group_unpin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    try:
        target_message = getattr(update.effective_message, "reply_to_message", None)
        if target_message:
            await target_message.unpin()
        else:
            await context.bot.unpin_chat_message(update.effective_chat.id)
        log_action(_chat_key(update.effective_chat.id), update.effective_user.id, None, "unpin")
        await update.effective_message.reply_text("✅ سنجاق برداشته شد.")
    except TelegramError:
        await update.effective_message.reply_text("برداشتن سنجاق نشد؛ مجوز Pin Messages را بررسی کن.")


async def _set_group_type_lock(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str, lock_key: str) -> None:
    if not await _require_group_admin(update, context):
        return
    if lock_key not in LOCK_LABELS:
        await update.effective_message.reply_text("نوع قفل شناخته نشد. برای دیدن انواع قفل، «لیست قفل» را بفرست.")
        return
    chat_id = _chat_key(update.effective_chat.id)
    settings = get_group_settings(chat_id)
    try:
        locks = set(str(item) for item in json.loads(str(settings.get("locked_types") or "[]")))
    except (TypeError, ValueError, json.JSONDecodeError):
        locks = set()
    if action == "lock":
        locks.add(lock_key)
    else:
        locks.discard(lock_key)
    set_group_setting(chat_id, "locked_types", json.dumps(sorted(locks), ensure_ascii=False))
    log_action(chat_id, update.effective_user.id, None, "typed-lock", f"{action}:{lock_key}")
    label = LOCK_LABELS[lock_key]
    await update.effective_message.reply_text(
        f"🔒 قفل «{label}» فعال شد؛ پیام‌های منطبق حذف و کاربر متخلف مسدود می‌شود."
        if action == "lock" else f"🔓 قفل «{label}» برداشته شد."
    )


async def group_lock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = " ".join(context.args or []).strip()
    if args:
        parsed = parse_lock_instruction("قفل " + args)
        if parsed:
            await _set_group_type_lock(update, context, "lock", parsed[1])
            return
    if not await _require_group_admin(update, context):
        return
    chat_id = _chat_key(update.effective_chat.id)
    try:
        settings = get_group_settings(chat_id)
        if not settings.get("previous_permissions"):
            chat = await context.bot.get_chat(update.effective_chat.id)
            original = chat.permissions or ChatPermissions.all_permissions()
            set_group_setting(chat_id, "previous_permissions", json.dumps(original.to_dict()))
        await context.bot.set_chat_permissions(
            update.effective_chat.id,
            ChatPermissions.no_permissions(),
        )
        log_action(chat_id, update.effective_user.id, None, "lock")
        await update.effective_message.reply_text("🔒 ارسال پیام و رسانه برای اعضای عادی قفل شد.")
    except (TelegramError, TypeError, ValueError):
        await update.effective_message.reply_text("قفل گروه انجام نشد؛ مجوز مدیریت مجوزهای گروه را بررسی کن.")


async def group_unlock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = " ".join(context.args or []).strip()
    if args:
        parsed = parse_lock_instruction("باز " + args)
        if parsed:
            await _set_group_type_lock(update, context, "unlock", parsed[1])
            return
    if not await _require_group_admin(update, context):
        return
    chat_id = _chat_key(update.effective_chat.id)
    settings = get_group_settings(chat_id)
    saved = str(settings.get("previous_permissions") or "")
    if not saved:
        await update.effective_message.reply_text("تنظیمات پیش از قفل ذخیره نشده است؛ برای جلوگیری از تغییر ناخواستهٔ مجوزها، آن‌ها را از تنظیمات گروه بازیابی کن.")
        return
    try:
        permissions_data = json.loads(saved)
        permissions = ChatPermissions(**permissions_data)
        await context.bot.set_chat_permissions(update.effective_chat.id, permissions)
        set_group_setting(chat_id, "previous_permissions", "")
        log_action(chat_id, update.effective_user.id, None, "unlock")
        await update.effective_message.reply_text("🔓 مجوزهای قبلی گروه بازیابی شد.")
    except (TelegramError, TypeError, ValueError, json.JSONDecodeError):
        await update.effective_message.reply_text("بازکردن گروه انجام نشد؛ مجوزهای ربات یا دادهٔ ذخیره‌شده را بررسی کن.")


async def _toggle_group_setting(update: Update, context: ContextTypes.DEFAULT_TYPE, key: str, label: str) -> None:
    if not await _require_group_admin(update, context):
        return
    value = (context.args or [""])[0].lower()
    if value not in {"on", "off"}:
        await update.effective_message.reply_text(f"استفاده: /{key} on یا /{key} off")
        return
    set_group_setting(_chat_key(update.effective_chat.id), key, 1 if value == "on" else 0)
    log_action(_chat_key(update.effective_chat.id), update.effective_user.id, None, key, value)
    await update.effective_message.reply_text(f"{label} " + ("روشن شد ✅" if value == "on" else "خاموش شد."))


async def group_antilink(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _toggle_group_setting(update, context, "antilink", "ضدلینک")


async def group_antispam(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _toggle_group_setting(update, context, "antispam", "ضداسپم")


async def group_antirepeat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _toggle_group_setting(update, context, "antirepeat", "ضدتکرار")


async def group_badwords(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    parts = context.args or []
    action = parts[0].lower() if parts else "list"
    phrase = " ".join(parts[1:]).strip()
    chat_id = _chat_key(update.effective_chat.id)
    settings = get_group_settings(chat_id)
    words = [x.strip() for x in str(settings.get("bad_words", "")).splitlines() if x.strip()]
    if action == "list":
        await update.effective_message.reply_text("📋 فهرست فیلتر:\n" + ("\n".join(f"• {x}" for x in words) or "خالی است."))
        return
    if action == "clear":
        words = []
    elif action == "add" and phrase:
        if len(phrase) > 60:
            await update.effective_message.reply_text("هر عبارت باید حداکثر ۶۰ نویسه باشد.")
            return
        if phrase.casefold() not in {x.casefold() for x in words}:
            words.append(phrase)
    elif action == "remove" and phrase:
        words = [x for x in words if x.casefold() != phrase.casefold()]
    else:
        await update.effective_message.reply_text("استفاده: /badwords add عبارت | /badwords remove عبارت | /badwords list | /badwords clear")
        return
    set_group_setting(chat_id, "bad_words", "\n".join(words[:40]))
    log_action(chat_id, update.effective_user.id, None, "badwords", action)
    await update.effective_message.reply_text("✅ فهرست فیلتر به‌روزرسانی شد.")


async def group_setrules(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    text = " ".join(context.args or []).strip()
    if not text:
        await update.effective_message.reply_text("استفاده: /setrules متن قوانین")
        return
    set_group_setting(_chat_key(update.effective_chat.id), "rules", text[:1500])
    log_action(_chat_key(update.effective_chat.id), update.effective_user.id, None, "setrules")
    await update.effective_message.reply_text("✅ قوانین گروه ذخیره شد.")


async def group_rules(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    settings = get_group_settings(_chat_key(chat.id))
    await update.effective_message.reply_text("📜 قوانین گروه:\n" + (settings.get("rules") or "هنوز قانونی ثبت نشده است."))


async def group_welcome_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    value = (context.args or [""])[0].lower()
    if value not in {"on", "off"}:
        await update.effective_message.reply_text("استفاده: /welcome on یا /welcome off")
        return
    set_group_setting(_chat_key(update.effective_chat.id), "welcome_enabled", 1 if value == "on" else 0)
    log_action(_chat_key(update.effective_chat.id), update.effective_user.id, None, "welcome", value)
    await update.effective_message.reply_text("خوشامدگویی روشن شد ✅" if value == "on" else "خوشامدگویی خاموش شد.")


async def group_setwelcome(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    text = " ".join(context.args or []).strip()
    if not text:
        await update.effective_message.reply_text("استفاده: /setwelcome متن؛ متغیرهای {name} و {title} قابل استفاده‌اند.")
        return
    set_group_setting(_chat_key(update.effective_chat.id), "welcome_text", text[:800])
    await update.effective_message.reply_text("✅ متن خوشامدگویی ذخیره شد.")


async def group_welcome(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    settings = get_group_settings(_chat_key(chat.id))
    if not settings.get("welcome_enabled"):
        return
    members = getattr(message, "new_chat_members", []) or []
    template = settings.get("welcome_text") or "سلام {name}، به گروه {title} خوش آمدی! 🦊"
    gif_id = str(settings.get("welcome_gif_id") or "")
    for member in members[:10]:
        if member.is_bot:
            continue
        greeting = template.replace("{name}", member.full_name).replace("{title}", chat.title or "گروه")
        if gif_id:
            try:
                await context.bot.send_animation(chat_id=chat.id, animation=gif_id, caption=greeting[:900])
                continue
            except TelegramError:
                logger.warning("Telegram welcome GIF send failed; using text fallback")
        await message.reply_text(greeting[:1000])


async def group_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    target_message = getattr(message, "reply_to_message", None)
    if not target_message:
        await message.reply_text("برای گزارش، روی پیام موردنظر ریپلای کن و /report دلیل را بفرست.")
        return
    reason = " ".join(context.args or [])[:250] or "بدون توضیح"
    target_user = getattr(target_message, "from_user", None)
    target_id = target_user.id if target_user else None
    chat_id = _chat_key(update.effective_chat.id)
    log_action(chat_id, update.effective_user.id, target_id, "report", reason)
    report_text = (
        "🚨 گزارش گروه FOXY AI\n"
        f"گروه: {update.effective_chat.title or update.effective_chat.id}\n"
        f"گزارش‌دهنده: {update.effective_user.full_name} ({update.effective_user.id})\n"
        f"کاربر گزارش‌شده: {getattr(target_user, 'full_name', 'نامشخص')} ({target_id})\n"
        f"دلیل: {reason}\n"
        f"متن: {(target_message.text or target_message.caption or '[پیام غیرمتنی]')[:700]}"
    )
    delivered = 0
    for owner_id in TELEGRAM_OWNER_IDS:
        try:
            await context.bot.send_message(owner_id, report_text[:3500])
            delivered += 1
        except TelegramError:
            continue
    await message.reply_text("✅ گزارش ثبت شد و برای مالک ارسال شد." if delivered else "✅ گزارش ثبت شد؛ پیام خصوصی به مالک تحویل نشد.")


async def group_announce(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    text = " ".join(context.args or []).strip()
    if not text:
        await update.effective_message.reply_text("استفاده: /announce متن اطلاعیه")
        return
    await context.bot.send_message(update.effective_chat.id, "📢 اطلاعیه مدیران\n\n" + text[:2500])
    log_action(_chat_key(update.effective_chat.id), update.effective_user.id, None, "announce")


async def group_modlog(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    entries = get_modlog(_chat_key(update.effective_chat.id), 15)
    if not entries:
        await update.effective_message.reply_text("هنوز اقدامی ثبت نشده است.")
        return
    lines = ["🧾 آخرین اقدامات مدیریتی:"]
    for item in entries:
        lines.append(f"• {item['action']} | مدیر: {item['actor_id']} | هدف: {item['target_id']} | {item['created_at']}")
    await update.effective_message.reply_text("\n".join(lines)[:3900])


async def group_nontext_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Receive and count non-text group messages; media is not sent to the text-only AI."""
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if (
        not message or not chat or not user or user.is_bot
        or chat.type not in {ChatType.GROUP, ChatType.SUPERGROUP}
    ):
        return
    settings = get_group_settings(_chat_key(chat.id))
    if not int(settings.get("group_installed") or 0):
        return
    media_kinds = [
        name for name, present in (
            ("photo", bool(getattr(message, "photo", None))),
            ("video", bool(getattr(message, "video", None))),
            ("document", bool(getattr(message, "document", None))),
            ("audio", bool(getattr(message, "audio", None))),
            ("voice", bool(getattr(message, "voice", None))),
            ("sticker", bool(getattr(message, "sticker", None))),
            ("animation", bool(getattr(message, "animation", None))),
            ("video_note", bool(getattr(message, "video_note", None))),
            ("location", bool(getattr(message, "location", None))),
        ) if present
    ]
    logger.info("Telegram group non-text message received: media_kinds=%s", ",".join(media_kinds) or "other")
    try:
        await _moderate_group_message(update, context)
    except Exception as exc:
        logger.warning("Telegram non-text group moderation failed (%s)", type(exc).__name__)


async def group_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    count = increment_group_messages(_chat_key(update.effective_chat.id))
    settings = get_group_settings(_chat_key(update.effective_chat.id))
    await update.effective_message.reply_text(
        f"📊 آمار گروه\nپیام‌های ثبت‌شده: {count}\n"
        f"ضدلینک: {'روشن' if settings.get('antilink') else 'خاموش'} | "
        f"ضداسپم: {'روشن' if settings.get('antispam') else 'خاموش'} | "
        f"ضدتکرار: {'روشن' if settings.get('antirepeat') else 'خاموش'}"
    )


async def group_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = await context.bot.get_chat(update.effective_chat.id)
    try:
        member_count = await context.bot.get_chat_member_count(update.effective_chat.id)
    except TelegramError:
        member_count = "نامشخص"
    await update.effective_message.reply_text(
        f"👥 اطلاعات گروه\nنام: {chat.title or 'بدون نام'}\nشناسه: {chat.id}\nتعداد اعضا: {member_count}"
    )


async def group_invite(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update, context):
        return
    try:
        invite = await context.bot.create_chat_invite_link(update.effective_chat.id)
        await update.effective_message.reply_text(f"🔗 لینک دعوت گروه:\n{invite.invite_link}")
    except TelegramError:
        await update.effective_message.reply_text("ساخت لینک دعوت نشد؛ مجوز Invite Users را بررسی کن.")


async def _moderate_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not chat or not user or user.is_bot:
        return False
    chat_key = _chat_key(chat.id)
    increment_group_messages(chat_key)
    record_group_user_message(chat_key, int(user.id))
    if await _is_group_admin(update, context):
        return False
    settings = get_group_settings(chat_key)
    exempt = {str(item) for item in _group_json_list(settings, "exempt_users")}
    if str(user.id) in exempt:
        return False

    text = (message.text or message.caption or "").strip()
    locked_types = _group_json_list(settings, "locked_types")
    bad_words = [x.strip() for x in str(settings.get("bad_words", "")).splitlines() if x.strip()]
    media_types = []
    for field in ("photo", "video", "audio", "voice", "video_note", "document", "sticker", "animation"):
        if getattr(message, field, None):
            media_types.append(field)
    is_forward = bool(
        getattr(message, "forward_origin", None)
        or getattr(message, "forward_date", None)
        or getattr(message, "forward_from", None)
        or getattr(message, "forward_from_chat", None)
    )
    is_edit = bool(getattr(message, "edit_date", None))
    locked_reason = match_locked_message(
        locked_types, text, media_types=media_types,
        is_reply=bool(getattr(message, "reply_to_message", None)),
        is_forward=is_forward, is_edit=is_edit,
        is_poll=bool(getattr(message, "poll", None)), bad_words=bad_words,
    )
    action = ""
    auto_ban = False
    if locked_reason:
        action = "lock:" + locked_reason
        auto_ban = True
    elif is_suspicious_hang_code(text):
        action = "hang_code"
        auto_ban = True
    elif settings.get("antilink") and _GROUP_LINK_RE.search(text):
        action = "antilink"
        auto_ban = True
    elif settings.get("antispam"):
        key = (chat.id, user.id)
        now = time.monotonic()
        window = _GROUP_RECENT[key]
        while window and now - window[0][0] > ANTISPAM_WINDOW_SECONDS:
            window.popleft()
        window.append((now, text.casefold()))
        if len(window) > ANTISPAM_MAX_MESSAGES:
            action = "antispam"
            window.clear()
    if not action and settings.get("antirepeat"):
        key = (chat.id, user.id)
        now = time.monotonic()
        window = _GROUP_RECENT[key]
        while window and now - window[0][0] > 45:
            window.popleft()
        normalized = " ".join(text.casefold().split())
        if normalized and any(old == normalized for _, old in list(window)[:-1]):
            action = "antirepeat"
    if not action and bad_words:
        lowered = text.casefold()
        if any(word.casefold() in lowered for word in bad_words):
            action = "badword"
    if not action:
        muted = {str(item) for item in _group_json_list(settings, "soft_muted_users")}
        if str(user.id) in muted:
            action = "soft_mute"
        else:
            raw_expiry = None
            try:
                mutes = _group_json_map(settings, "soft_mutes")
                raw_expiry = mutes.get(str(user.id))
            except (TypeError, ValueError, json.JSONDecodeError):
                raw_expiry = None
            try:
                if raw_expiry is not None and float(raw_expiry) > time.time():
                    action = "soft_mute"
            except (TypeError, ValueError):
                pass
    if not action:
        return False
    try:
        await message.delete()
    except TelegramError:
        logger.info("Group moderation filter could not delete a message (action=%s)", action)
        return False

    if auto_ban:
        try:
            await context.bot.ban_chat_member(chat.id, user.id)
            log_action(chat_key, None, user.id, f"{action}-ban")
            logger.info("Telegram moderation auto-ban completed: action=%s", action)
        except TelegramError as exc:
            # Do not claim a ban when the API did not accept it. Fall back to a
            # 24-hour restriction where possible, retaining the message deletion.
            try:
                await context.bot.restrict_chat_member(
                    chat.id, user.id,
                    permissions=ChatPermissions.no_permissions(),
                    until_date=datetime.now(timezone.utc) + timedelta(hours=24),
                )
                log_action(chat_key, None, user.id, f"{action}-temp-mute")
                logger.warning("Telegram auto-ban unavailable; temporary mute applied: %s", type(exc).__name__)
            except TelegramError:
                logger.warning("Telegram lock deleted message but could not ban/mute: %s", type(exc).__name__)
                log_action(chat_key, None, user.id, f"{action}-delete-only")
    else:
        log_action(chat_key, None, user.id, f"{action}-delete")
    return True



def build_telegram_application() -> Application | None:
    if not TELEGRAM_BOT_TOKEN:
        return None
    # Process several group messages concurrently so one slow AI response
    # does not block every other incoming update.
    application = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).concurrent_updates(16).build()
    commands: Iterable[tuple[str, object]] = [
        ("start", start),
        ("verify", verify),
        ("help", help_command),
        ("commands", help_command),
        ("about", about),
        ("ask", ask),
        ("ai", ask),
        ("joke", joke),
        ("challenge", challenge_command),
        ("download", download_command),
        ("dua", dua_command),
        ("quran", quran_text_command),
        ("surahs", quran_text_command),
        ("ayah", quran_text_command),
        ("randomayah", quran_text_command),
        ("install", installgroup_command),
        ("installgroup", installgroup_command),
        ("search", search_command),
        ("research", research_command),
        ("remember", remember),
        ("memory", memory),
        ("forget", forget),
        ("clearhistory", clearhistory),
        ("myid", myid),
        ("suggest", suggest),
        ("suggestions", suggestions),
        ("approve", approve_suggestion),
        ("reject", reject_suggestion),
        ("dbstatus", dbstatus),
        ("status", status_command),
        ("admin", group_admin_panel),
        ("grouphelp", group_admin_panel),
        ("warn", group_warn),
        ("warnings", group_warnings),
        ("clearwarns", group_clearwarns),
        ("ban", group_ban),
        ("kick", group_kick),
        ("unban", group_unban),
        ("mute", group_mute),
        ("unmute", group_unmute),
        ("del", group_delete),
        ("pin", group_pin),
        ("unpin", group_unpin),
        ("lock", group_lock),
        ("unlock", group_unlock),
        ("antilink", group_antilink),
        ("antispam", group_antispam),
        ("antirepeat", group_antirepeat),
        ("badwords", group_badwords),
        ("setrules", group_setrules),
        ("clearrules", group_clear_rules),
        ("rules", group_rules),
        ("welcome", group_welcome_toggle),
        ("setwelcome", group_setwelcome),
        ("report", group_report),
        ("announce", group_announce),
        ("modlog", group_modlog),
        ("groupstats", group_stats),
        ("groupinfo", group_info),
        ("invite", group_invite),
        ("poll", group_poll_command),
        ("vote", group_vote_command),
        ("pollresults", group_poll_results),
        ("pollclose", group_poll_close),
        ("profile", group_profile_command),
        ("rank", group_rank),
        ("idea", group_idea_command),
        ("ideas", group_ideas_command),
        ("ideadone", group_idea_done_command),
    ]
    for name, handler in commands:
        application.add_handler(CommandHandler(name, handler))
    application.add_handler(ChatMemberHandler(group_bot_membership, ChatMemberHandler.MY_CHAT_MEMBER))
    application.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, group_welcome))
    application.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, text_chat))
    application.add_handler(
        MessageHandler(
            filters.ALL & ~filters.TEXT & ~filters.CAPTION & ~filters.COMMAND,
            group_nontext_message,
        ),
        group=1,
    )

    async def _handle_telegram_command_log(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        command_name = _command(update)
        if command_name:
            try:
                await asyncio.to_thread(
                    record_platform_event, "telegram", "command",
                    command=command_name, status="received",
                )
            except Exception as exc:
                logger.debug("Telegram command telemetry failed (%s)", type(exc).__name__)

    application.add_handler(
        MessageHandler(filters.COMMAND, _handle_telegram_command_log, block=False),
        group=-1,
    )

    async def _handle_telegram_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        if error is not None:
            try:
                await asyncio.to_thread(
                    record_platform_event, "telegram", "error",
                    status="error", error_code=type(error).__name__,
                )
            except Exception:
                pass
            logger.error(
                "Unhandled Telegram update handler error: %s",
                type(error).__name__,
                exc_info=(type(error), error, error.__traceback__),
            )

    application.add_error_handler(_handle_telegram_error)
    return application


telegram_application = build_telegram_application()
