"""Human-readable release notes shown to FOXY users after each deployment.

Bump RELEASE_VERSION and update RELEASE_FEATURES whenever a new release is prepared.
Render's RENDER_GIT_COMMIT is used as the durable per-deploy identifier when available.
"""
from __future__ import annotations

import os

RELEASE_VERSION = "1.3.1"
RELEASE_TITLE = "اعلان خودکار به‌روزرسانی فاکسی"

RELEASE_FEATURES = (
    "پیش از راه‌اندازی مجدد، پیام «فاکسی در حال به‌روزرسانی است» برای گفتگوهای فعال ارسال می‌شود.",
    "پس از برگشت سرویس، دانلود و نصب نسخهٔ جدید به همراه فهرست قابلیت‌های تازه اعلام می‌شود.",
    "هر گفتگو اعلان هر نسخه را فقط یک‌بار دریافت می‌کند؛ پیام‌های رسیده هنگام قطعی هم پس از برگشت با اطلاع‌رسانی پاسخ می‌گیرند.",
    "اعلان‌های به‌روزرسانی در سروش، تلگرام و روبیکا هماهنگ شده‌اند.",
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
    "🦊 فاکسی: در حال به‌روزرسانی یا راه‌اندازی مجدد هستم.\n"
    "ممکن است برای چند لحظه پاسخ‌گویی متوقف شود؛ بعد از برگشت، نسخهٔ جدید و تغییراتش را اعلام می‌کنم."
)


def build_release_announcement() -> str:
    features = "\n".join(f"• {item}" for item in RELEASE_FEATURES)
    return (
        "🦊✅ آپدیت جدید FOXY AI با موفقیت دانلود و نصب شد!\n"
        f"نسخه: {current_release_label()}\n\n"
        "قابلیت‌های جدید این آپدیت:\n"
        f"{features}\n\n"
        "فاکسی دوباره آمادهٔ پاسخ‌گویی است."
    )


UPDATE_COMPLETE_MESSAGE = build_release_announcement()
