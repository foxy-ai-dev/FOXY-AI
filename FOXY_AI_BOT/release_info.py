"""Human-readable release notes shown to FOXY users after each deployment.

Bump RELEASE_VERSION and add a categorized CHANGELOG.md section whenever a
new release is prepared. GitHub Actions publishes a matching GitHub Release.
"""
from __future__ import annotations

import os

RELEASE_VERSION = "2.3.3"
RELEASE_TITLE = "پاک‌سازی معرفی سازنده از پرامپ هوش مصنوعی"

RELEASE_FEATURES = (
    "پاسخ‌گویی عادی در گفت‌وگوهای خصوصی و گروه‌های فعال، مطابق تنظیم سخنگوی هر گروه، به مسیر هوش مصنوعی متصل شد.",
    "پیام‌های کوتاه و کم‌اطلاعات مانند تأییدها و ایموجی‌های تنها همچنان بی‌پاسخ می‌مانند تا گروه شلوغ نشود.",
    "معرفی تبلیغاتی Nevrox Studio و لینک آن از هویت ثابت فاکسی حذف شد.",
    "پرامپ‌های اختصاصی قدیمی نیز به‌صورت خودکار پاک‌سازی می‌شوند تا معرفی قبلی دوباره به مدل فرستاده نشود.",
    "شوخی دربارهٔ حسین حیدری به شکل دوستانه و بدون توهین یا تحقیر تنظیم شد.",
    "تست‌های رگرسیون حذف معرفی تبلیغاتی از پرامپ‌های تازه و ذخیره‌شده را تأیید می‌کنند.",
    "فرمان خاموش‌کردن AI برای همان فرستنده و گفتگو به‌صورت پایدار در پایگاه داده ذخیره می‌شود.",
    "پس از خاموش‌شدن، پیام‌های عادی دیگر به مدل هوش مصنوعی فرستاده نمی‌شوند تا کاربر دوباره AI را روشن کند یا صریحاً آن را صدا بزند.",
    "خاموش‌کردن شخصی یک عضو، پاسخ‌گویی هوشمند سایر اعضای گروه را تغییر نمی‌دهد.",
    "در خطاهای موقت 429 و 5xx ارائه‌دهندهٔ هوش مصنوعی، یک تلاش مجدد کنترل‌شده انجام می‌شود.",
    "زمان انتظار سرویس هوش مصنوعی روی Render به ۶۰ ثانیه افزایش یافت تا پاسخ‌های دیرتر زود قطع نشوند.",
    "محدودکنندهٔ درخواست‌های هوش مصنوعی و فرمان‌ها، بازی‌ها و دسترسی‌های مدیریتی پیش از پاسخ‌گویی اجرا می‌شوند.",
    "راهنمای اصلی مخزن بازنویسی و انتشار نسخه‌ها با GitHub Actions و دسته‌بندی تغییرات خودکار شد.",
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
