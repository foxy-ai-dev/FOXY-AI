"""Telegram adapter for FOXY AI.

This adapter uses the same AI service and database as the Soroush Plus bot,
while keeping Telegram-specific user/chat identifiers separate.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Iterable

from telegram import BotCommand, Update
from telegram.constants import ChatType
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from ai_service import answer as ai_answer
from jokes import get_joke
from search_service import search as web_search
from settings import (
    AI_API_KEY,
    AI_MODEL,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_OWNER_IDS,
    TELEGRAM_REQUIRED_CHANNELS,
    TELEGRAM_REQUIRED_CHANNEL_LINKS,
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
)

logger = logging.getLogger("foxy_ai.telegram")
_GROUP_WAKE_SECONDS = 55.0
_GROUP_WAKE_GENERATIONS: dict[int, int] = {}
_GROUP_WAKE_TASKS: dict[int, asyncio.Task] = {}
_FOXY_NAME_RE = re.compile(r"(?:فاکسی\s*(?:AI|ای\s*آی)|FOXY\s*AI|@foxyai(?:_bot|_1bot)?)", re.IGNORECASE)


def _has_foxy_mention(text: str, bot_username: str = "") -> bool:
    normalized = str(text or "").replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").replace("\u200f", "")
    if _FOXY_NAME_RE.search(normalized):
        return True
    username = str(bot_username or "").lstrip("@")
    return bool(username and re.search(r"@" + re.escape(username) + r"\\b", normalized, re.IGNORECASE))


def _strip_foxy_mention(text: str, bot_username: str = "") -> str:
    normalized = str(text or "").replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").replace("\u200f", "")
    cleaned = _FOXY_NAME_RE.sub(" ", normalized)
    username = str(bot_username or "").lstrip("@")
    if username:
        cleaned = re.sub(r"@" + re.escape(username) + r"\\b", " ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"^[\s,:،!؟?؛.\-]+|[\s,:،!؟?؛.\-]+$", "", cleaned).strip()


async def _expire_group_session(chat_id: int, generation: int) -> None:
    try:
        await asyncio.sleep(_GROUP_WAKE_SECONDS)
    except asyncio.CancelledError:
        return
    if _GROUP_WAKE_GENERATIONS.get(chat_id) == generation:
        _GROUP_WAKE_GENERATIONS.pop(chat_id, None)
        _GROUP_WAKE_TASKS.pop(chat_id, None)
        logger.info("FOXY AI returned to sleep in Telegram group")


def _refresh_group_session(chat_id: int) -> bool:
    was_active = chat_id in _GROUP_WAKE_GENERATIONS
    generation = _GROUP_WAKE_GENERATIONS.get(chat_id, 0) + 1
    _GROUP_WAKE_GENERATIONS[chat_id] = generation
    previous = _GROUP_WAKE_TASKS.get(chat_id)
    if previous and not previous.done():
        previous.cancel()
    _GROUP_WAKE_TASKS[chat_id] = asyncio.create_task(_expire_group_session(chat_id, generation))
    return not was_active


def _is_reply_to_foxy(message, bot) -> bool:
    replied = getattr(message, "reply_to_message", None)
    sender = getattr(replied, "from_user", None) if replied else None
    bot_id = getattr(bot, "id", None)
    return bool(sender and bot_id is not None and getattr(sender, "id", None) == bot_id)


def _telegram_user_key(user_id: int) -> int:
    """Use negative IDs so Telegram identities cannot collide with Soroush IDs."""
    return -abs(int(user_id))


def _chat_key(chat_id: int) -> str:
    return f"telegram:{chat_id}"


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


def _required_channel_text() -> str:
    lines = ["🔒 برای استفاده از FOXY AI ابتدا در کانال‌های رسمی تلگرام عضو شو:"]
    links = TELEGRAM_REQUIRED_CHANNEL_LINKS
    for index, channel in enumerate(TELEGRAM_REQUIRED_CHANNELS):
        link = links[index] if index < len(links) else ""
        label = link or channel
        lines.append(f"{index + 1}. {label}")
    lines.append("\nبعد از عضویت، دستور /verify را بفرست.")
    return "\n".join(lines)


async def is_member_of_required_channels(bot, user_id: int) -> bool:
    """Return True when no Telegram gate is configured or user joined all channels."""
    if not TELEGRAM_REQUIRED_CHANNELS or _is_owner(user_id):
        return True
    for channel in TELEGRAM_REQUIRED_CHANNELS:
        try:
            member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
            raw_status = getattr(member, "status", "")
            status = str(getattr(raw_status, "value", raw_status))
            is_restricted_member = status == "restricted" and bool(getattr(member, "is_member", False))
            if status not in {"member", "administrator", "creator"} and not is_restricted_member:
                return False
        except TelegramError as exc:
            logger.warning("Could not check Telegram membership for %s in %s: %s", user_id, channel, exc)
            return False
    return True


async def block_unjoined_telegram_update(update: Update, bot) -> bool:
    """Optional Telegram channel gate. Soroush's manual gate remains independent."""
    if not TELEGRAM_REQUIRED_CHANNELS:
        return False
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not user or not chat or chat.type != ChatType.PRIVATE:
        return False
    if _is_owner(user.id):
        return False
    command = _command(update)
    if command in {"/start", "/verify", "/myid"}:
        return False
    if await is_member_of_required_channels(bot, user.id):
        return False
    await message.reply_text(_required_channel_text(), disable_web_page_preview=True)
    return True


async def _reply_long(message, text: str) -> None:
    text = (text or "").strip() or "پاسخی برای نمایش وجود ندارد."
    # Stay comfortably below Telegram's 4096-character text limit.
    for start in range(0, len(text), 3900):
        await message.reply_text(text[start:start + 3900], disable_web_page_preview=True)


async def _run_ai(update: Update, prompt: str, *, search_context: str = "") -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not user or not chat:
        return
    if not prompt:
        await message.reply_text("سؤالت را بعد از دستور بنویس. مثال: /ask چرا آسمان آبی است؟")
        return

    status_message = await message.reply_text("🤔 در حال فکر کردن...")
    final_text = ""
    try:
        final_text = await ai_answer(
            _chat_key(chat.id),
            _telegram_user_key(user.id),
            prompt,
            search_context=search_context,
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

    final_text = final_text[:15000]
    edited = False
    try:
        await status_message.edit_text(final_text[:3900], disable_web_page_preview=True)
        edited = True
    except TelegramError:
        try:
            await status_message.delete()
        except TelegramError:
            pass
    if not edited:
        await _reply_long(message, final_text)
    elif len(final_text) > 3900:
        await _reply_long(message, final_text[3900:])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return
    if TELEGRAM_REQUIRED_CHANNELS and not await is_member_of_required_channels(context.bot, user.id):
        await message.reply_text(_required_channel_text(), disable_web_page_preview=True)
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
    user = update.effective_user
    if not message or not user:
        return
    if not TELEGRAM_REQUIRED_CHANNELS:
        await message.reply_text(
            "✅ بررسی عضویت اجباری تلگرام فعال نیست. می‌توانی مستقیماً از ربات استفاده کنی. "
            "عضویت اجباری سروش‌پلاس طبق فرایند جداگانه خودش بررسی می‌شود."
        )
        return
    if await is_member_of_required_channels(context.bot, user.id):
        await message.reply_text("✅ عضویت شما در کانال‌های موردنیاز تلگرام تأیید شد. خوش آمدی! 🦊")
    else:
        await message.reply_text(_required_channel_text(), disable_web_page_preview=True)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🦊 راهنمای FOXY AI در تلگرام\n\n"
        "/ask سؤال — گفتگو با هوش مصنوعی\n"
        "/search موضوع — جست‌وجوی وب\n"
        "/research موضوع — جست‌وجو و خلاصه‌سازی\n"
        "/joke — یک شوخی\n"
        "/remember متن — ذخیره یادداشت شخصی\n"
        "/memory — نمایش یادداشت‌ها\n"
        "/forget — پاک‌کردن یادداشت‌ها\n"
        "/clearhistory — پاک‌کردن تاریخچه گفتگو\n"
        "/myid — نمایش شناسه عددی تلگرام\n"
        "/verify — بررسی عضویت کانال‌های تلگرام\n"
        "/about — درباره ربات\n\n"
        "دستورات مالک تلگرام: /teachprompt، /teach، /knowledge، /unlearn، /ownerpanel"
    )


async def about(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🦊 FOXY AI | دستیار هوشمند\n"
        "گفتگو، جست‌وجوی وب، آموزش، کمک در برنامه‌نویسی، شوخی و حافظه شخصی اختیاری.\n\n"
        "موتور AI و دانش مشترک تأییدشده میان نسخه تلگرام و سروش مشترک است.\n"
        "کانال سروش: https://splus.ir/FOXY_AI\n"
        "فضای گفت‌وگو: https://splus.ir/FOXYAI_Chat",
        disable_web_page_preview=True,
    )


async def ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    prompt = _args(context)
    chat = update.effective_chat
    if chat and chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        if _has_foxy_mention(prompt, getattr(context.bot, "username", "")):
            is_new_session = _refresh_group_session(chat.id)
            prompt = _strip_foxy_mention(prompt, getattr(context.bot, "username", ""))
            if is_new_session:
                await update.effective_message.reply_text("بله، چی کارم داری؟ 🦊")
        elif chat.id not in _GROUP_WAKE_GENERATIONS:
            return
    await _run_ai(update, prompt)


async def text_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not message.text or not chat or not user or user.is_bot:
        return

    text = message.text.strip()
    if chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        username = getattr(context.bot, "username", "")
        mentioned = _has_foxy_mention(text, username) or _is_reply_to_foxy(message, context.bot)
        was_active = chat.id in _GROUP_WAKE_GENERATIONS
        if mentioned:
            is_new_session = _refresh_group_session(chat.id)
            prompt = _strip_foxy_mention(text, username) if _has_foxy_mention(text, username) else text
            if is_new_session:
                await message.reply_text("بله، چی کارم داری؟ 🦊")
            if prompt:
                await _run_ai(update, prompt)
            return
        if not was_active or text.startswith("/"):
            return
        await _run_ai(update, text)
        return

    if chat.type == ChatType.PRIVATE:
        await _run_ai(update, text)


async def joke(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(get_joke())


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
        await _run_ai(update, "با استفاده از نتایج وب، این موضوع را خلاصه و منبع‌ها را ذکر کن: " + query,
                      search_context=context_text)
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
        "/teachprompt متن — تنظیم دستورالعمل مشترک\n"
        "/teach متن — افزودن دانش مشترک\n"
        "/knowledge — نمایش دانش مشترک\n"
        "/unlearn شناسه — حذف دانش\n"
        "/dbstatus — بررسی دیتابیس"
    )


async def teachprompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    prompt = _args(context)
    if not prompt:
        await update.effective_message.reply_text("مثال: /teachprompt همیشه فارسی روان و کوتاه جواب بده.")
    elif len(prompt) > 2500:
        await update.effective_message.reply_text("متن آموزشی خیلی طولانی است؛ حداکثر ۲۵۰۰ نویسه.")
    else:
        set_training_prompt(prompt)
        await update.effective_message.reply_text("✅ دستورالعمل مشترک ذخیره شد و از گفتگوی بعدی در هر دو پیام‌رسان اعمال می‌شود.")


async def teach(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await owner_only(update):
        return
    content = _args(context)
    if not content:
        await update.effective_message.reply_text("مثال: /teach نام رسمی سازنده ربات FOXY AI است.")
    elif len(content) > 1200:
        await update.effective_message.reply_text("هر مورد دانش حداکثر ۱۲۰۰ نویسه باشد.")
    else:
        item_id = add_shared_knowledge(content, _telegram_user_key(update.effective_user.id))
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


def build_telegram_application() -> Application | None:
    if not TELEGRAM_BOT_TOKEN:
        return None
    application = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    commands: Iterable[tuple[str, object]] = [
        ("start", start),
        ("verify", verify),
        ("help", help_command),
        ("commands", help_command),
        ("about", about),
        ("ask", ask),
        ("ai", ask),
        ("joke", joke),
        ("search", search_command),
        ("research", research_command),
        ("remember", remember),
        ("memory", memory),
        ("forget", forget),
        ("clearhistory", clearhistory),
        ("myid", myid),
        ("ownerpanel", ownerpanel),
        ("teachprompt", teachprompt),
        ("teach", teach),
        ("knowledge", knowledge),
        ("unlearn", unlearn),
        ("dbstatus", dbstatus),
    ]
    for name, handler in commands:
        application.add_handler(CommandHandler(name, handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_chat))
    return application


telegram_application = build_telegram_application()
