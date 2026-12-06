"""Human-readable release notes shown to FOXY users after each deployment.

Bump RELEASE_VERSION and update RELEASE_FEATURES whenever a new release is prepared.
Render's RENDER_GIT_COMMIT is used as the durable per-deploy identifier when available.
"""
from __future__ import annotations

import os

RELEASE_VERSION = "2.2"
RELEASE_TITLE = "انتشار FOXY AI نسخه ۲.۲"

RELEASE_FEATURES = (
    "در تلگرام و روبیکا، با خروج یا اخراج ربات، نصب همان گروه باطل می‌شود؛ برای فعال‌سازی دوباره باید فرمان «نصب» اجرا شود.",
    "اطلاع‌رسانی پیش از راه‌اندازی مجدد برای هر گروه با محدودیت ۱۰ دقیقه‌ای و ثبت پایدار در دیتابیس کنترل می‌شود.",
    "اعلان انتشار نسخه برای هر گفتگو فقط یک‌بار ثبت می‌شود و پس از راه‌اندازی مجدد ربات تکرار نخواهد شد.",
    "شماره نسخه از همین فایل مرکزی خوانده می‌شود تا پنل، اعلان و گزارش نسخه مستقل و ناسازگار نداشته باشند.",
    "راهنمای دستورات تلگرام از پاسخ ثابت برنامه ارائه می‌شود و برای نمایش آن فراخوانی هوش مصنوعی انجام نمی‌شود.",
)


def current_release_id() -> str:
    """Return a stable identifier for this deployed build."""
    return (
        os.getenv("RENDER_GIT_COMMIT", "").strip()
        or os.getenv("FOXY_RELEASE_ID", "").strip()
        or RELEASE_VERSION
    )[:160]


def current_release_label() -> str:
    """Show a short unique build suffix when Render provides the commit SHA."""
    release_id = current_release_id()
    if release_id == RELEASE_VERSION:
        return RELEASE_VERSION
    return f"{RELEASE_VERSION}+{release_id[:7]}"


UPDATE_IN_PROGRESS_MESSAGE = (
    "🦊 فاکسی: سرویس برای به‌روزرسانی کوتاه‌مدت در حال راه‌اندازی مجدد است."
)


def build_release_announcement() -> str:
    features = "\n".join(f"• {item}" for item in RELEASE_FEATURES)
    return (
        "🦊✅ FOXY AI به‌روزرسانی شد.\n"
        f"نسخه: {current_release_label()}\n"
        "تغییرات مهم:\n"
        f"{features}\n\n"
        "فاکسی دوباره آمادهٔ پاسخ‌گویی است."
    )


UPDATE_COMPLETE_MESSAGE = build_release_announcement()
