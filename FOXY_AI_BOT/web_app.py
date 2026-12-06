import asyncio
import hmac
import logging
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from telegram import BotCommand, Update
from settings import (
    RENDER_EXTERNAL_URL,
    TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET, TELEGRAM_OWNER_IDS,
    RUBIKA_BOT_TOKEN, RUBIKA_WEBHOOK_SECRET, RUBIKA_OWNER_IDS,
)
from storage import init_db, list_installed_group_chat_ids
from update_notifications import notify_release_targets, notify_update_in_progress_targets
from telegram_integration import telegram_application
from ai_service import close_http_client, health_status as ai_health_status
from rubika_integration import RubikaClient
from soroush_hosted import manager as hosted_userbot_manager, install_hosted_userbot

logging.basicConfig(level=logging.INFO)


def _known_release_targets(platform: str, owner_ids) -> list[str]:
    try:
        groups = list_installed_group_chat_ids(platform, limit=20)
    except Exception as exc:
        logger.warning(
            "Could not load installed groups for release notice: platform=%s error_type=%s",
            platform, type(exc).__name__,
        )
        groups = []
    return list(dict.fromkeys([*groups, *(str(item) for item in owner_ids)]))


async def _telegram_send_notice(chat_id: str, text: str):
    return await telegram_application.bot.send_message(
        chat_id=int(chat_id), text=text, disable_web_page_preview=True
    )


async def _rubika_send_notice(chat_id: str, text: str):
    if _rubika_client is None:
        raise RuntimeError("Rubika adapter is unavailable")
    return await _rubika_client.send_message(chat_id, text)


async def _announce_telegram_release(*, in_progress: bool = False) -> None:
    if telegram_application is None:
        return
    targets = _known_release_targets("telegram", TELEGRAM_OWNER_IDS)
    notifier = notify_update_in_progress_targets if in_progress else notify_release_targets
    sent, failed = await notifier("telegram", targets, _telegram_send_notice)
    logger.info(
        "FOXY Telegram deployment notice: stage=%s sent=%s failed=%s",
        "in_progress" if in_progress else "complete", sent, failed,
    )


async def _announce_rubika_release(*, in_progress: bool = False) -> None:
    if _rubika_client is None:
        return
    # Rubika's Bot API rejects proactively addressing raw owner user IDs in
    # deployments where no private chat_id has been established. Group IDs
    # come from persisted, successfully-used chat IDs; private chats receive
    # their release note on the first message after the service returns.
    targets = _known_release_targets("rubika", ())
    notifier = notify_update_in_progress_targets if in_progress else notify_release_targets
    sent, failed = await notifier("rubika", targets, _rubika_send_notice)
    logger.info(
        "FOXY Rubika deployment notice: stage=%s sent=%s failed=%s",
        "in_progress" if in_progress else "complete", sent, failed,
    )


class _SecretRedactionFilter(logging.Filter):
    def filter(self, record):
        try:
            message = record.getMessage()
            for key in ("BOT_TOKEN", "FOXY_USERBOT_ADMIN_PASSWORD", "FOXY_USERBOT_SESSION_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET", "RUBIKA_BOT_TOKEN", "RUBIKA_WEBHOOK_SECRET"):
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

# Soroush is handled only by the authenticated personal-account UserBot.
_RUBIKA_UPDATE_TASKS: set[asyncio.Task] = set()
_RELEASE_NOTICE_TASKS: set[asyncio.Task] = set()
_rubika_client: RubikaClient | None = None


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


def _schedule_release_notice(coro, label: str) -> None:
    task = asyncio.create_task(coro, name=f"foxy-release-notice-{label}")
    _RELEASE_NOTICE_TASKS.add(task)

    def _finished(done: asyncio.Task) -> None:
        _RELEASE_NOTICE_TASKS.discard(done)
        if not done.cancelled():
            try:
                error = done.exception()
            except Exception:
                error = None
            if error is not None:
                logger.warning(
                    "Background release announcement failed: platform=%s error_type=%s",
                    label, type(error).__name__,
                )

    task.add_done_callback(_finished)


async def _cancel_release_notice_tasks() -> None:
    tasks = list(_RELEASE_NOTICE_TASKS)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _rubika_client
    telegram_initialized = False
    telegram_started = False
    try:
        if (TELEGRAM_BOT_TOKEN or RUBIKA_BOT_TOKEN) and not RENDER_EXTERNAL_URL.startswith("https://"):
            raise RuntimeError("RENDER_EXTERNAL_URL must be the public HTTPS service URL")
        # Initialize shared storage once before any platform adapter or
        # background release-announcement task starts.
        try:
            init_db()
            logger.info("FOXY persistent storage initialized before adapter startup")
        except Exception as exc:
            logger.exception(
                "FOXY persistent storage initialization failed (%s)",
                type(exc).__name__,
            )
            raise

        logger.info("FOXY Soroush uses only the authenticated personal-account UserBot")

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
                # the Soroush UserBot panel if Telegram's API is temporarily slow.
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
                    BotCommand("date", "تاریخ شمسی تهران"),
                    BotCommand("time", "ساعت تهران"),
                    BotCommand("voicecall", "وضعیت پشتیبانی ویس‌کال"),
                        BotCommand("remember", "ذخیره یادداشت شخصی"),
                        BotCommand("memory", "نمایش یادداشت‌ها"),
                        BotCommand("forget", "پاک‌کردن یادداشت‌ها"),
                        BotCommand("clearhistory", "پاک‌کردن تاریخچه"),
                        BotCommand("myid", "نمایش شناسه تلگرام"),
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
                    allowed_updates=["message", "edited_message", "my_chat_member"],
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
                _schedule_release_notice(_announce_telegram_release(), "telegram")
            except Exception as exc:
                # Telegram is an optional adapter. Keep the Soroush service
                # online when Telegram API calls time out or are unavailable.
                logger.warning(
                    "Telegram startup did not complete (%s); Soroush UserBot remains available",
                    type(exc).__name__,
                )

        if RUBIKA_BOT_TOKEN:
            try:
                if len(RUBIKA_WEBHOOK_SECRET) < 24:
                    raise RuntimeError("RUBIKA_WEBHOOK_SECRET must be at least 24 characters")
                _rubika_client = RubikaClient(RUBIKA_BOT_TOKEN, RUBIKA_WEBHOOK_SECRET)
                rubika_identity = await _rubika_client.activate_webhook(RENDER_EXTERNAL_URL)
                logger.info("FOXY AI Rubika webhook activated; bot identity verified: %s", rubika_identity)
                _schedule_release_notice(_announce_rubika_release(), "rubika")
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
        # Stop any still-running "update complete" fan-out before announcing
        # the restart, so an older completion message cannot arrive afterward.
        await _cancel_release_notice_tasks()
        progress_notices = []
        if telegram_started:
            progress_notices.append(_announce_telegram_release(in_progress=True))
        if _rubika_client is not None:
            progress_notices.append(_announce_rubika_release(in_progress=True))
        if progress_notices:
            await asyncio.gather(*progress_notices, return_exceptions=True)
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
            await close_http_client()
        except Exception as exc:
            logger.warning("AI HTTP client shutdown failed (%s)", type(exc).__name__)



app = FastAPI(
    title="FOXY AI Multi-Platform Bot",
    version="1.3.1",
    lifespan=lifespan,
    # The hosted platform currently injects an OpenTelemetry logger provider
    # whose get_logger signature is incompatible with FastAPI's native ASGI
    # telemetry middleware. The bot does not export telemetry, so disable the
    # unused instrumentation instead of allowing every webhook request to 500.
    telemetry={"tracing": False, "metrics": False, "logs": False},
)


@app.get("/")
async def home():
    # Make the public service URL open the Soroush login panel directly.
    return RedirectResponse(url="/soroush-login", status_code=307)


@app.get("/health")
async def health():
    return {
        "ok": True,
        "service": "FOXY AI",
        "telegram_enabled": bool(TELEGRAM_BOT_TOKEN),
        "rubika_enabled": _rubika_client is not None,
        "soroush_userbot": hosted_userbot_manager.public_status(),
        "ai": ai_health_status(),
    }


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



# Password-protected personal-account UserBot panel on the same Render site.
install_hosted_userbot(app)
