import asyncio
import hmac
import logging
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from telegram import BotCommand, Update
from settings import (
    BOT_MODE, BOT_TOKEN, RENDER_EXTERNAL_URL, WEBHOOK_SECRET, OWNER_IDS,
    TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET,
    RUBIKA_BOT_TOKEN, RUBIKA_WEBHOOK_SECRET,
)
from bot_core import bot
from storage import get_access_status, get_owner_id
from telegram_integration import telegram_application, block_unjoined_telegram_update
from rubika_integration import RubikaClient

logging.basicConfig(level=logging.INFO)

class _SecretRedactionFilter(logging.Filter):
    def filter(self, record):
        try:
            message = record.getMessage()
            for key in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "WEBHOOK_SECRET", "TELEGRAM_WEBHOOK_SECRET", "RUBIKA_BOT_TOKEN", "RUBIKA_WEBHOOK_SECRET"):
                secret = os.environ.get(key)
                if secret:
                    message = message.replace(secret, "[REDACTED]")
            record.msg = message
            record.args = ()
        except Exception:
            pass
        return True

_secret_filter = _SecretRedactionFilter()
for _handler in logging.getLogger().handlers:
    _handler.addFilter(_secret_filter)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger("foxy_ai.web")

# Soroush group AI responses can take longer than a webhook request timeout.
# Keep strong references to background tasks and acknowledge webhooks quickly.
_SOROUSH_UPDATE_TASKS: set[asyncio.Task] = set()
_RUBIKA_UPDATE_TASKS: set[asyncio.Task] = set()
_rubika_client: RubikaClient | None = None


async def _dispatch_soroush_update(update: dict, update_id: object) -> None:
    try:
        await bot.process_update(update)
        logger.info("Soroush update dispatched: update_id=%s", update_id)
    except Exception as exc:
        logger.exception(
            "Soroush update dispatch failed: update_id=%s error_type=%s",
            update_id, type(exc).__name__,
        )


def _track_soroush_task(task: asyncio.Task) -> None:
    _SOROUSH_UPDATE_TASKS.add(task)
    task.add_done_callback(_SOROUSH_UPDATE_TASKS.discard)


async def _dispatch_rubika_update(update: dict, update_kind: str) -> None:
    client = _rubika_client
    if client is None:
        return
    try:
        await client.process_update(update)
        logger.info("Rubika update processed: kind=%s", update_kind)
    except Exception as exc:
        logger.exception("Rubika update failed: kind=%s error_type=%s", update_kind, type(exc).__name__)


def _track_rubika_task(task: asyncio.Task) -> None:
    _RUBIKA_UPDATE_TASKS.add(task)
    task.add_done_callback(_RUBIKA_UPDATE_TASKS.discard)

PRE_APPROVAL_COMMANDS = {
    "/start", "/channels", "/updates", "/myid", "/verify",
    "شروع", "کانال", "کانال‌ها", "بررسی", "شناسه",
}
REQUIRED_CHANNELS_NOTICE = (
    "🔒 دسترسی FOXY AI قفل است و عضویت در هر دو فضای رسمی اجباری است.\n\n"
    "📢 کانال اصلی: https://splus.ir/FOXY_AI\n"
    "💬 فضای گفت‌وگو: https://splus.ir/FOXYAI_Chat\n\n"
    "بعد از عضویت در هر دو فضا، دکمهٔ «بررسی عضویت من» را در کارت لینک‌ها بزن. "
    "FOXY عضویت را خودکار بررسی می‌کند و فقط پس از تأیید واقعی هر دو فضا دسترسی را فعال می‌کند.\n"
    "اگر سرویس بررسی پاسخ قابل‌اعتماد ندهد، دسترسی قفل می‌ماند."
)


def _command_name(text: str) -> str:
    if not text:
        return ""
    first = text.strip().split(maxsplit=1)[0]
    return first.split("@", 1)[0].lower()


async def _block_unapproved_update(update: dict) -> bool:
    """Apply the access gate before dispatching private-chat handlers.

    Access stays blocked until /verify confirms membership in both required
    Soroush spaces through getChat/getChatMember. The verification handler
    fails closed: API errors or uncertain responses never grant access.
    """
    incoming = update.get("message") or update.get("edited_message")
    if not isinstance(incoming, dict):
        return False

    chat = incoming.get("chat") or {}
    user = incoming.get("from") or incoming.get("from_user") or {}
    if not isinstance(chat, dict) or not isinstance(user, dict):
        return False

    try:
        user_id = int(user.get("id"))
    except (TypeError, ValueError):
        return False
    chat_id = chat.get("id")
    raw_chat_type = chat.get("type", "")
    chat_type = str(getattr(raw_chat_type, "value", raw_chat_type)).lower().split(".")[-1]
    command = _command_name(str(incoming.get("text") or ""))

    # The mandatory approval gate applies only to private bot conversations.
    # Any non-private update (including alternate group/supergroup enum formats)
    # must pass through to the group handlers.
    if chat_type not in {"private", "user"}:
        return False

    # Owner IDs configured in Render are always exempt.
    if user_id in OWNER_IDS:
        return False

    try:
        registered_owner = get_owner_id()
        if registered_owner is not None and user_id == int(registered_owner):
            return False
        # Permit the first /start to claim ownership only while no owner exists.
        if registered_owner is None and command == "/start":
            return False
        if get_access_status(user_id) == "approved":
            return False
    except Exception as exc:
        logger.exception("Access-gate database check failed: %r", exc)
        if chat_type == "private" and chat_id is not None:
            try:
                await bot.send_message(
                    chat_id,
                    "⚠️ پایگاه داده بررسی دسترسی موقتاً در دسترس نیست. لطفاً کمی بعد دوباره تلاش کن.",
                )
            except Exception:
                pass
        return True

    # Allow onboarding and the verification-request command only.
    if chat_type == "private" and command in PRE_APPROVAL_COMMANDS:
        return False

    if chat_type == "private" and chat_id is not None:
        try:
            await bot.send_message(chat_id, REQUIRED_CHANNELS_NOTICE)
        except Exception as exc:
            logger.warning("Could not send required-channel notice to %s: %r", user_id, exc)
        return True

    return False


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _rubika_client
    telegram_initialized = False
    telegram_started = False
    try:
        if not BOT_TOKEN:
            raise RuntimeError("BOT_TOKEN is missing")
        if BOT_MODE != "webhook":
            raise RuntimeError("For Render Web Service set BOT_MODE=webhook. For local polling run: python bot.py")
        if len(WEBHOOK_SECRET) < 24:
            raise RuntimeError("WEBHOOK_SECRET must be at least 24 characters")
        if not RENDER_EXTERNAL_URL.startswith("https://"):
            raise RuntimeError("RENDER_EXTERNAL_URL must be the public HTTPS service URL")

        me = await bot.get_me()
        try:
            # Soroush users now use the Persian reply keyboard and inline buttons.
            # Clear the legacy slash-command picker without deleting command handlers.
            await bot.delete_my_commands()
            logger.info("Soroush slash-command menu cleared; Persian menu is active")
        except Exception as exc:
            logger.warning("Could not clear legacy Soroush command menu: %s", type(exc).__name__)
        webhook_url = f"{RENDER_EXTERNAL_URL}/hook/{WEBHOOK_SECRET}"
        await bot.set_webhook(webhook_url, drop_pending_updates=False)
        logger.info("FOXY AI Soroush webhook active. Bot identity verified: %s", bool(me))

        if TELEGRAM_BOT_TOKEN:
            try:
                if telegram_application is None:
                    raise RuntimeError("Telegram application could not be initialized")
                if len(TELEGRAM_WEBHOOK_SECRET) < 24:
                    raise RuntimeError("TELEGRAM_WEBHOOK_SECRET must be at least 24 characters")
                if not re.fullmatch(r"[A-Za-z0-9_-]{24,256}", TELEGRAM_WEBHOOK_SECRET):
                    raise RuntimeError("TELEGRAM_WEBHOOK_SECRET may contain only A-Z, a-z, 0-9, _ and -")

                await telegram_application.initialize()
                telegram_initialized = True

                # Report the Telegram bot identity and its privacy-mode flag.
                # If privacy is enabled, ordinary group messages are delivered
                # only when the bot is an administrator in that group.
                try:
                    telegram_me = await telegram_application.bot.get_me()
                    can_read_all = getattr(telegram_me, "can_read_all_group_messages", None)
                    can_join_groups = getattr(telegram_me, "can_join_groups", None)
                    logger.info(
                        "Telegram bot identity verified: username=%s can_join_groups=%s "
                        "can_read_all_group_messages=%s",
                        telegram_me.username or "unknown", can_join_groups, can_read_all,
                    )
                    if can_join_groups is False:
                        logger.warning(
                            "Telegram group adding is disabled for this bot; enable it with /setjoingroups in BotFather"
                        )
                    if can_read_all is not True:
                        logger.warning(
                            "Telegram privacy mode may filter ordinary group messages unless "
                            "this bot is an administrator in the target group"
                        )
                except Exception as exc:
                    logger.warning("Telegram bot identity details unavailable (%s)", type(exc).__name__)

                # Registering the optional command menu must never take down
                # the Soroush webhook if Telegram's API is temporarily slow.
                try:
                    await telegram_application.bot.set_my_commands([
                        BotCommand("start", "شروع ربات"),
                        BotCommand("help", "راهنمای دستورات"),
                        BotCommand("grouphelp", "راهنمای امکانات گروه"),
                        BotCommand("status", "بررسی وضعیت ربات"),
                        BotCommand("ask", "گفتگو با هوش مصنوعی"),
                        BotCommand("search", "جست‌وجوی وب"),
                        BotCommand("research", "جست‌وجو و خلاصه‌سازی"),
                        BotCommand("joke", "یک شوخی"),
                        BotCommand("challenge", "چالش روز و جدول امتیازها"),
                        BotCommand("download", "دانلود فایل با ریپلای در گروه"),
                        BotCommand("install", "افزودن FOXY AI به گروه"),
                        BotCommand("installgroup", "دریافت لینک افزودن ربات به گروه"),
                        BotCommand("remember", "ذخیره یادداشت شخصی"),
                        BotCommand("memory", "نمایش یادداشت‌ها"),
                        BotCommand("forget", "پاک‌کردن یادداشت‌ها"),
                        BotCommand("clearhistory", "پاک‌کردن تاریخچه"),
                        BotCommand("myid", "نمایش شناسه تلگرام"),
                        BotCommand("verify", "بررسی عضویت کانال‌ها"),
                        BotCommand("admin", "پنل مدیریت گروه"),
                        BotCommand("warn", "اخطار با ریپلای"),
                        BotCommand("warnings", "مشاهده اخطارها"),
                        BotCommand("clearwarns", "پاک‌کردن اخطارها"),
                        BotCommand("ban", "مسدودکردن با ریپلای"),
                        BotCommand("kick", "اخراج با ریپلای"),
                        BotCommand("unban", "رفع مسدودی با شناسه"),
                        BotCommand("mute", "سکوت زمان‌دار با ریپلای"),
                        BotCommand("unmute", "رفع سکوت با ریپلای"),
                        BotCommand("del", "حذف پیام با ریپلای"),
                        BotCommand("pin", "سنجاق پیام با ریپلای"),
                        BotCommand("unpin", "برداشتن سنجاق"),
                        BotCommand("lock", "قفل ارسال پیام گروه"),
                        BotCommand("unlock", "بازیابی مجوزهای گروه"),
                        BotCommand("antilink", "تنظیم ضدلینک"),
                        BotCommand("antispam", "تنظیم ضداسپم"),
                        BotCommand("antirepeat", "تنظیم ضدتکرار"),
                        BotCommand("badwords", "مدیریت فیلتر واژه‌ها"),
                        BotCommand("welcome", "تنظیم خوشامدگویی"),
                        BotCommand("setwelcome", "تغییر متن خوشامدگویی"),
                        BotCommand("setrules", "تنظیم قوانین گروه"),
                        BotCommand("rules", "مشاهده قوانین"),
                        BotCommand("report", "گزارش پیام با ریپلای"),
                        BotCommand("announce", "ارسال اطلاعیه"),
                        BotCommand("modlog", "گزارش اقدامات مدیران"),
                        BotCommand("groupstats", "آمار گروه"),
                        BotCommand("groupinfo", "اطلاعات گروه"),
                        BotCommand("invite", "ساخت لینک دعوت"),
                    ])
                except Exception as exc:
                    logger.warning("Telegram command menu registration failed (%s); continuing startup", type(exc).__name__)

                telegram_webhook_url = f"{RENDER_EXTERNAL_URL}/telegram/hook/{TELEGRAM_WEBHOOK_SECRET}"
                await telegram_application.bot.set_webhook(
                    url=telegram_webhook_url,
                    secret_token=TELEGRAM_WEBHOOK_SECRET,
                    allowed_updates=["message", "my_chat_member"],
                    drop_pending_updates=False,
                )
                # Verify Telegram's actual webhook state without logging its
                # URL (which contains the secret path).
                try:
                    webhook_info = await telegram_application.bot.get_webhook_info()
                    last_error = (webhook_info.last_error_message or "").replace(
                        TELEGRAM_WEBHOOK_SECRET, "[REDACTED]"
                    )[:300]
                    last_error_date = (
                        webhook_info.last_error_date.isoformat()
                        if webhook_info.last_error_date else "none"
                    )
                    expected_webhook = webhook_info.url == telegram_webhook_url
                    logger.info(
                        "Telegram webhook check: url_matches=%s pending=%s "
                        "last_error_date=%s last_error=%s allowed_updates=%s",
                        expected_webhook,
                        webhook_info.pending_update_count,
                        last_error_date,
                        last_error or "none",
                        ",".join(webhook_info.allowed_updates or []),
                    )
                except Exception as exc:
                    logger.warning(
                        "Telegram webhook status verification failed (%s)",
                        type(exc).__name__,
                    )

                await telegram_application.start()
                telegram_started = True
                logger.info("FOXY AI Telegram webhook activated")
            except Exception as exc:
                # Telegram is an optional adapter. Keep the Soroush service
                # online when Telegram API calls time out or are unavailable.
                logger.warning(
                    "Telegram startup did not complete (%s); Soroush remains available",
                    type(exc).__name__,
                )

        if RUBIKA_BOT_TOKEN:
            try:
                if len(RUBIKA_WEBHOOK_SECRET) < 24:
                    raise RuntimeError("RUBIKA_WEBHOOK_SECRET must be at least 24 characters")
                _rubika_client = RubikaClient(RUBIKA_BOT_TOKEN, RUBIKA_WEBHOOK_SECRET)
                rubika_identity = await _rubika_client.activate_webhook(RENDER_EXTERNAL_URL)
                logger.info("FOXY AI Rubika webhook activated; bot identity verified: %s", rubika_identity)
            except Exception as exc:
                logger.warning("Rubika startup did not complete (%s); other platforms remain available", type(exc).__name__)
                if _rubika_client is not None:
                    try:
                        await _rubika_client.close()
                    except Exception:
                        pass
                _rubika_client = None
        yield
    finally:
        if _rubika_client is not None:
            try:
                await _rubika_client.close()
            except Exception as exc:
                logger.warning("Rubika client shutdown failed (%s)", type(exc).__name__)
            _rubika_client = None
        if telegram_application is not None and telegram_started:
            try:
                await telegram_application.stop()
            except Exception as exc:
                logger.warning("Telegram application stop failed: %r", exc)
        if telegram_application is not None and telegram_initialized:
            try:
                await telegram_application.shutdown()
            except Exception as exc:
                logger.warning("Telegram application shutdown failed: %r", exc)
        try:
            await bot.close()
        except Exception:
            pass


app = FastAPI(
    title="FOXY AI Multi-Platform Bot",
    version="1.3.0",
    lifespan=lifespan,
    # The hosted platform currently injects an OpenTelemetry logger provider
    # whose get_logger signature is incompatible with FastAPI's native ASGI
    # telemetry middleware. The bot does not export telemetry, so disable the
    # unused instrumentation instead of allowing every webhook request to 500.
    telemetry={"tracing": False, "metrics": False, "logs": False},
)


@app.get("/")
async def home():
    return {"service": "FOXY AI", "status": "running", "mode": "webhook"}


@app.get("/health")
async def health():
    return {
        "ok": True,
        "service": "FOXY AI",
        "telegram_enabled": bool(TELEGRAM_BOT_TOKEN),
        "rubika_enabled": _rubika_client is not None,
    }


@app.post("/hook/{secret}")
async def webhook(secret: str, request: Request):
    if secret != WEBHOOK_SECRET:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        update = await request.json()
        if not isinstance(update, dict):
            raise HTTPException(status_code=400, detail="Invalid update payload")

        incoming = update.get("message") or update.get("edited_message") or {}
        incoming_chat = incoming.get("chat") or {}
        update_id = update.get("update_id")
        chat_type = incoming_chat.get("type", "unknown")
        logger.info(
            "Soroush update received: update_id=%s chat_type=%s has_text=%s has_caption=%s",
            update_id, chat_type, bool(incoming.get("text")), bool(incoming.get("caption")),
        )

        if await _block_unapproved_update(update):
            logger.info("Soroush update blocked by private-chat membership gate: update_id=%s", update_id)
            return {"ok": True, "blocked": True}

        # Acknowledge the platform immediately. AI generation and message
        # delivery continue in the background so slow providers cannot cause
        # webhook timeouts/502 responses.
        task = asyncio.create_task(
            _dispatch_soroush_update(update, update_id),
            name=f"soroush-update-{update_id}",
        )
        _track_soroush_task(task)
        logger.info("Soroush update queued: update_id=%s", update_id)
        return {"ok": True, "queued": True}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Webhook processing failed: %r", exc)
        raise HTTPException(status_code=500, detail="Update processing failed") from exc


@app.post("/rubika/hook/{secret}")
async def rubika_webhook(secret: str, request: Request):
    if _rubika_client is None or not RUBIKA_BOT_TOKEN:
        raise HTTPException(status_code=404, detail="Rubika webhook is not enabled")
    if not hmac.compare_digest(secret, RUBIKA_WEBHOOK_SECRET):
        raise HTTPException(status_code=404, detail="Not found")
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Invalid update payload")
        update = payload.get("update") or payload
        if not isinstance(update, dict):
            raise HTTPException(status_code=400, detail="Invalid Rubika update")
        update_kind = str(update.get("type") or "unknown")
        task = asyncio.create_task(
            _dispatch_rubika_update(payload, update_kind),
            name=f"rubika-update-{update_kind.lower()}",
        )
        _track_rubika_task(task)
        logger.info("Rubika update queued: kind=%s", update_kind)
        return {"ok": True, "queued": True}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Rubika webhook processing failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Rubika update processing failed") from exc


@app.post("/telegram/hook/{secret}")
async def telegram_webhook(secret: str, request: Request):
    if not TELEGRAM_BOT_TOKEN or telegram_application is None:
        raise HTTPException(status_code=404, detail="Telegram webhook is not enabled")
    if secret != TELEGRAM_WEBHOOK_SECRET:
        raise HTTPException(status_code=404, detail="Not found")
    received_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if received_secret != TELEGRAM_WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Invalid update payload")
        incoming = payload.get("message") or {}
        incoming_chat = incoming.get("chat") or {}
        update_id = payload.get("update_id")
        update_kind = "message" if payload.get("message") else "other"
        chat_type = incoming_chat.get("type", "unknown")
        logger.info(
            "Telegram update received: update_id=%s kind=%s chat_type=%s",
            update_id, update_kind, chat_type,
        )
        update = Update.de_json(payload, telegram_application.bot)
        if await block_unjoined_telegram_update(update, telegram_application.bot):
            logger.info("Telegram update blocked by private-chat membership gate: update_id=%s", update_id)
            return {"ok": True, "blocked": True}

        # A webhook must acknowledge Telegram immediately. Running the AI
        # handler inside this HTTP request can take several seconds and cause
        # Telegram/Render 502 timeouts. Queue the update for PTB's running
        # dispatcher instead; the dispatcher processes it asynchronously.
        telegram_application.update_queue.put_nowait(update)
        logger.info("Telegram update queued: update_id=%s", update_id)
        return {"ok": True}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Telegram webhook processing failed: %r", exc)
        raise HTTPException(status_code=500, detail="Telegram update processing failed") from exc
