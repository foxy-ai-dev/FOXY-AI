"""Human-readable release notes shown to FOXY users after each deployment.

Bump RELEASE_VERSION and update RELEASE_FEATURES whenever a new release is prepared.
Render's RENDER_GIT_COMMIT is used as the durable per-deploy identifier when available.
"""
from __future__ import annotations

import os

RELEASE_VERSION = "1.3.1"
RELEASE_TITLE = "اعلان خودکار به‌روزرسانی فاکسی"

RELEASE_FEATURES = (
    "برای هر گفتگو فقط یک اعلان کوتاه پس از نصب نسخه فرستاده می‌شود؛ پیام‌های تکراری قبل از راه‌اندازی مجدد حذف شده‌اند.",
    "فرمان‌های واردشده و کد خطاهای سروش، تلگرام و روبیکا در پنل مدیریتی قابل بررسی‌اند؛ متن خصوصی پیام‌ها ذخیره نمی‌شود.",
    "حافظهٔ مشترک قابل ویرایش و حذف است و پیشنهادهای دانشی کاربران فقط پس از تأیید مالک به آن منتقل می‌شوند.",
    "سخنگوی خاموش‌شدهٔ گروه پس از ۶۰ دقیقه به‌طور خودکار دوباره فعال می‌شود.",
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
