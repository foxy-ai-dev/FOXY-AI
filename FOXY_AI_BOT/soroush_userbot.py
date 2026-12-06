"""Local FOXY runner for a Soroush Plus personal account (UserBot).

Authentication is handled locally. The SplusLib session is stored under
FOXY_AI_BOT/data and must never be uploaded or shared.
"""
from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

from spluslib import SplusClient, errors  # noqa: E402

from ai_service import answer as ai_answer  # noqa: E402
from challenge_game import (  # noqa: E402
    handle_challenge,
    handle_challenge_answer,
    has_pending_challenge,
)
from mini_game import (  # noqa: E402
    answer_group_game,
    has_active_group_game,
    start_group_number_game,
    start_group_word_game,
)
from response_router import route_message  # noqa: E402
from storage import (  # noqa: E402
    add_memory,
    claim_group_install,
    clear_history,
    clear_memories,
    get_group_settings,
    get_memories,
    increment_group_messages,
    init_db,
    is_group_manager,
    record_group_user_message,
    set_group_admin,
    set_group_setting,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("foxy.soroush_userbot")

DATA_DIR = ROOT / "data"
SESSION_NAME = str(DATA_DIR / "foxy_soroush_personal")
MAX_REPLY_LENGTH = 3800
AI_SEMAPHORE = asyncio.Semaphore(5)


def _normalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).translate(
        str.maketrans({
            "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
            "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی", "ـ": "",
        })
    )
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    value = re.sub(r"[\u200c\u200d\u200e\u200f]", "", value)
    return " ".join(value.casefold().split())


def _sender_id(event: Any) -> int | None:
    try:
        raw = getattr(event, "sender_id", None)
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _sender_name(event: Any, sender_id: int) -> str:
    for key in ("sender_name", "first_name", "name"):
        value = getattr(event, key, None)
        if value:
            return str(value)[:80]
    return f"کاربر {sender_id}"


def _strip_ai_prefix(text: str) -> str:
    raw = text.strip()
    if raw.lower().startswith(("/ask ", "/ai ")):
        return raw.split(maxsplit=1)[1].strip()
    match = re.match(r"^\s*فاکسی(?:\s+جان)?[\s،,:؛.!؟-]*(.*)$", raw)
    return match.group(1).strip() if match else raw


async def _reply(event: Any, text: str) -> None:
    message = (text or "").strip()
    for start in range(0, len(message), MAX_REPLY_LENGTH):
        await event.reply(message[start:start + MAX_REPLY_LENGTH])


async def _answer_message(
    event: Any,
    *,
    chat_id: str,
    user_id: int,
    prompt: str,
    group_mode: bool,
) -> None:
    route, prepared = route_message(prompt)
    if route == "ignore":
        return
    if route == "ready" and prepared:
        await _reply(event, prepared)
        logger.info("Local fast response selected (group=%s)", group_mode)
        return

    started_at = asyncio.get_running_loop().time()
    status_message = None
    # Match the Telegram and Rubika experience: show a progress reply while
    # the shared AI engine is generating the answer. Failure to send/edit this
    # status must never prevent the actual AI response.
    try:
        status_message = await event.reply("🤔 در حال فکر کردن...")
    except Exception as exc:
        logger.info("Soroush progress message unavailable (%s); continuing", type(exc).__name__)

    async with AI_SEMAPHORE:
        try:
            answer = await ai_answer(chat_id, user_id, prompt, group_mode=group_mode)
        except RuntimeError as exc:
            if str(exc) == "AI_NOT_CONFIGURED":
                answer = "هوش مصنوعی تنظیم نشده است. در تنظیمات سرور مقدارهای AI_API_KEY و AI_MODEL را بررسی کن."
            else:
                logger.warning("AI request failed (%s)", str(exc)[:80])
                answer = "فعلاً نتوانستم پاسخ را آماده کنم. کمی بعد دوباره امتحان کن."
        except Exception as exc:
            logger.exception("Unexpected AI response error: %s", type(exc).__name__)
            answer = "پردازش پیام کامل نشد. لطفاً دوباره تلاش کن."

    answer = (answer or "پاسخی از سرویس هوش مصنوعی دریافت نشد.").strip()
    edited = False
    if status_message is not None:
        try:
            await status_message.edit(answer[:MAX_REPLY_LENGTH])
            edited = True
        except Exception as exc:
            logger.info("Soroush progress edit unavailable (%s); sending final reply", type(exc).__name__)
            try:
                await status_message.delete()
            except Exception:
                pass

    if not edited:
        await _reply(event, answer)
    elif len(answer) > MAX_REPLY_LENGTH:
        await _reply(event, answer[MAX_REPLY_LENGTH:])

    elapsed = asyncio.get_running_loop().time() - started_at
    logger.info("Soroush AI response completed (group=%s elapsed_seconds=%.2f)", group_mode, elapsed)


async def _handle_private_message(event: Any, chat_id: str, user_id: int, text: str) -> None:
    normalized = _normalize(text)
    if normalized in {"/start", "/help", "راهنما", "شروع"}:
        await _reply(
            event,
            "سلام! 🦊 من FOXY AI هستم و با حساب شخصی سروش‌پلاس تو کار می‌کنم.\n\n"
            "سؤال را مستقیم بنویس یا از /ask استفاده کن.\n"
            "/remember متن — ذخیره یادداشت شخصی\n"
            "/memory — نمایش یادداشت‌ها\n"
            "/forget — پاک‌کردن یادداشت‌ها\n"
            "/clearhistory — پاک‌کردن تاریخچه گفتگو\n"
            "در گروه‌ها بعد از اضافه‌کردن حساب به گروه، یک بار «نصب» بفرست.",
        )
        return
    if normalized.startswith("/remember "):
        note = text.split(maxsplit=1)[1].strip()
        if len(note) > 500:
            await _reply(event, "یادداشت حداکثر ۵۰۰ نویسه باشد.")
        else:
            add_memory(user_id, note)
            await _reply(event, "یادداشت فقط برای همین حساب ذخیره شد. ✅")
        return
    if normalized == "/memory":
        items = get_memories(user_id)
        await _reply(
            event,
            "🧠 یادداشت‌ها:\n" + "\n".join(
                f"{index}. {item}" for index, item in enumerate(items, 1)
            ) if items else "هنوز یادداشتی ذخیره نکرده‌ای.",
        )
        return
    if normalized == "/forget":
        clear_memories(user_id)
        await _reply(event, "یادداشت‌های شخصی پاک شدند. ✅")
        return
    if normalized == "/clearhistory":
        clear_history(chat_id, user_id)
        await _reply(event, "تاریخچه این گفتگو پاک شد. ✅")
        return

    prompt = _strip_ai_prefix(text)
    if not prompt:
        await _reply(event, "سؤالت را هم بنویس تا بررسی کنم. 🦊")
        return
    await _answer_message(
        event, chat_id=chat_id, user_id=user_id, prompt=prompt, group_mode=False
    )


async def _install_group(event: Any, chat_id: str, user_id: int) -> None:
    claimed, _owner_id = claim_group_install(chat_id, user_id)
    if claimed:
        set_group_setting(chat_id, "speaker_enabled", 1)
        set_group_setting(chat_id, "welcome_enabled", 1)
        await _reply(
            event,
            "🦊 FOXY AI روی حساب شخصی نصب شد!\n"
            "اولین نفری که «نصب» را فرستاد، مالک FOXY در این گروه است.\n"
            "از این به بعد می‌توانم به پیام‌های معمولی گروه پاسخ بدهم.\n"
            "برای خاموش‌کردن پاسخ‌گویی: «هوش مصنوعی خاموش»",
        )
    else:
        await _reply(event, "FOXY قبلاً در این گروه نصب شده است.")


async def _handle_group_message(event: Any, chat_id: str, user_id: int, text: str) -> None:
    normalized = _normalize(text)
    settings = get_group_settings(chat_id)

    # No activity until a group member explicitly installs FOXY.
    if not int(settings.get("group_installed") or 0):
        if normalized in {"نصب", "نصب فاکسی"}:
            await _install_group(event, chat_id, user_id)
        return

    if normalized in {"/install", "نصب"}:
        await _reply(event, "FOXY قبلاً در این گروه نصب شده است.")
        return

    if normalized in {"هوش مصنوعی روشن", "هوش مصنوعی خاموش"}:
        if not is_group_manager(chat_id, user_id):
            return
        enabled = normalized == "هوش مصنوعی روشن"
        set_group_setting(chat_id, "speaker_enabled", 1 if enabled else 0)
        await _reply(event, "✅ پاسخ‌گویی هوشمند روشن شد." if enabled else "پاسخ‌گویی هوشمند خاموش شد.")
        return

    if normalized in {"ادمین کردن", "حذف ادمین"}:
        group_settings = get_group_settings(chat_id)
        if str(group_settings.get("group_owner_id") or "") != str(user_id):
            return
        try:
            target_message = await event.get_reply_message()
            target_id = getattr(target_message, "sender_id", None)
            if target_id is None:
                await _reply(event, "برای تغییر مدیر، روی پیام عضو موردنظر ریپلای کن.")
                return
            enabled = normalized == "ادمین کردن"
            ok, reason = set_group_admin(chat_id, user_id, target_id, enabled)
            if ok:
                await _reply(
                    event,
                    f"✅ دسترسی مدیر FOXY برای {target_id} " + ("فعال شد." if enabled else "برداشته شد."),
                )
            elif reason == "unchanged":
                await _reply(event, "وضعیت این عضو از قبل همین‌طور است.")
            else:
                await _reply(event, "تغییر نقش انجام نشد.")
        except Exception as exc:
            logger.info("Could not update internal group role (%s)", type(exc).__name__)
        return

    if normalized == "بازی حدس عدد":
        await _reply(event, start_group_number_game(chat_id))
        return
    if normalized == "بازی کلمات":
        await _reply(event, start_group_word_game(chat_id))
        return

    if has_active_group_game(chat_id):
        game_reply = answer_group_game(chat_id, str(user_id), _sender_name(event, user_id), text)
        if game_reply:
            await _reply(event, game_reply)
            return

    if normalized == "چالش روز" or normalized.startswith("/challenge"):
        parts = text.split(maxsplit=1)
        args = parts[1] if len(parts) > 1 else ""
        await _reply(
            event,
            handle_challenge(chat_id, str(user_id), _sender_name(event, user_id), args),
        )
        return
    if has_pending_challenge(chat_id):
        challenge_reply = handle_challenge_answer(
            chat_id, str(user_id), _sender_name(event, user_id), text
        )
        await _reply(event, challenge_reply)
        return

    if not int(settings.get("speaker_enabled", 1)):
        return
    prompt = _strip_ai_prefix(text)
    if not prompt:
        await _reply(event, "جانم؟ 🦊 بگو چه کمکی از دستم برمی‌آید.")
        return
    await _answer_message(
        event, chat_id=chat_id, user_id=user_id, prompt=prompt, group_mode=True
    )


def build_client() -> SplusClient:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return SplusClient(
        SESSION_NAME,
        device_model="FOXY AI - Personal Account",
        flood_sleep_threshold=30,
    )


def register_handlers(client: SplusClient, account_id: int):
    """Attach the FOXY message pipeline to an already-authorized personal account."""

    @client.on_message(incoming=True)
    async def on_message(event: Any) -> None:
        if getattr(event, "is_me", False) or getattr(event, "is_channel", False):
            return
        sender_id = _sender_id(event)
        if sender_id is None or sender_id == account_id:
            return
        text = str(getattr(event, "raw_text", "") or "").strip()
        chat_id = str(getattr(event, "chat_id", "") or "")
        if not text or not chat_id:
            return

        try:
            if getattr(event, "is_group", False):
                increment_group_messages(chat_id)
                record_group_user_message(chat_id, sender_id)
                await _handle_group_message(event, chat_id, sender_id, text)
            elif getattr(event, "is_private", False):
                await _handle_private_message(event, chat_id, sender_id, text)
        except errors.FloodWaitError as exc:
            logger.warning("Soroush rate limit: wait %s seconds.", exc.seconds)
        except errors.SplusError as exc:
            logger.warning("Soroush message handling failed: %s", type(exc).__name__)
        except Exception as exc:
            logger.exception("Unexpected Soroush message error: %s", type(exc).__name__)

    return on_message


async def main() -> None:
    init_db()
    client = build_client()
    try:
        print("\nFOXY Soroush Personal Account Setup")
        print("شماره را فقط در همین پنجره وارد کن؛ در چت نفرست.")
        phone = input("شماره با کد کشور (مثلاً +98...): ").strip()
        if not re.fullmatch(r"\+[1-9]\d{6,14}", phone):
            raise ValueError("شماره را با کد کشور و علامت + وارد کن.")
        print("کد ورود را فقط در همین پنجره وارد کن؛ ممکن است رمز دومرحله‌ای هم خواسته شود.")
        connected = await client.start(phone)
        if not connected:
            raise RuntimeError("Soroush did not authorize this account.")

        me = await client.get_me()
        if not isinstance(me, dict) or me.get("is_bot") is True:
            raise RuntimeError("نشست فعلی حساب کاربری عادی نیست؛ برای امنیت از آن استفاده نمی‌کنم.")

        account_id = int(me["id"])
        logger.info("FOXY is connected to a personal Soroush account (account id=%s).", account_id)
        logger.info("The local .session file is a credential. Do not share or upload it.")

        register_handlers(client, account_id)
        print("\n✅ ورود موفق بود. FOXY اکنون با حساب شخصی سروش‌پلاس اجرا می‌شود.")
        print("برای توقف برنامه، در همین پنجره Ctrl+C را بزن.")
        await client.run_until_disconnected()
    finally:
        try:
            await client.stop()
        except Exception:
            pass
        try:
            from ai_service import _HTTP_CLIENT
            await _HTTP_CLIENT.aclose()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nFOXY متوقف شد.")
    except errors.SplusError as exc:
        print(f"\nخطای ورود/اتصال سروش: {type(exc).__name__}")
        print("شماره، کد ورود و فایل session را برای هیچ‌کس ارسال نکن.")
    except Exception as exc:
        print(f"\nاجرای FOXY ناموفق بود: {type(exc).__name__}: {exc}")
        print("جزئیات محرمانهٔ ورود را در چت یا GitHub منتشر نکن.")
