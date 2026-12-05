"""Resolve plain Persian phrases to FOXY's existing slash-command handlers.

The router deliberately matches command phrases at the beginning of a message,
not arbitrary words inside ordinary conversation. Permission checks remain in
the platform-specific handlers.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Final


def normalize_command_text(value: str) -> str:
    """Normalize Persian/Arabic spelling and spacing for predictable matching."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = (
        text.replace("ي", "ی")
        .replace("ى", "ی")
        .replace("ك", "ک")
        .replace("ۀ", "ه")
        .replace("ة", "ه")
        .replace("\u200c", " ")
        .replace("\u200f", "")
        .replace("\u0640", "")
    )
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(" \t\r\n،,:؛.!؟؟")


# Longer labels are tried first so "راهنمای مدیریت" never becomes "راهنما".
_ALIAS_ITEMS: Final[tuple[tuple[str, str, str], ...]] = (
    ("راهنمای مدیریت", "/admin", ""),
    ("پنل مدیریت", "/admin", ""),
    ("پنل مدیران", "/admin", ""),
    ("پنل مالک", "/ownerpanel", ""),
    ("درباره فاکسی", "/about", ""),
    ("درباره ربات", "/about", ""),
    ("وضعیت پایگاه داده", "/dbstatus", ""),
    ("بررسی پایگاه داده", "/dbstatus", ""),
    ("تنظیم دستورالعمل", "/teachprompt", ""),
    ("نمایش دستورالعمل", "/showprompt", ""),
    ("یادداشت های من", "/memory", ""),
    ("یادداشت‌ها", "/memory", ""),
    ("یادداشت ها", "/memory", ""),
    ("ذخیره یادداشت", "/remember", ""),
    ("پاک کردن تاریخچه", "/clearhistory", ""),
    ("فراموشی یادداشت ها", "/forget", ""),
    ("فراموشی یادداشت‌ها", "/forget", ""),
    ("بررسی عضویت", "/verify", ""),
    ("شناسه کاربری من", "/myid", ""),
    ("شناسه من", "/myid", ""),
    ("نسخه تلگرام", "/telegram", ""),
    ("کانال های رسمی", "/channels", ""),
    ("کانال‌ها", "/channels", ""),
    ("کانال ها", "/channels", ""),
    ("پرسش از فاکسی", "/ask", ""),
    ("سوال از فاکسی", "/ask", ""),
    ("سؤال از فاکسی", "/ask", ""),
    ("پژوهش", "/research", ""),
    ("جستجو", "/search", ""),
    ("جست‌وجو", "/search", ""),
    ("شوخی", "/joke", ""),
    ("راهنما", "/help", ""),
    ("شروع", "/start", ""),
    ("وضعیت", "/status", ""),
    ("فاکسی", "/ask", ""),
    ("چالش راهنمایی", "/challenge", "راهنما"),
    ("راهنمای چالش", "/challenge", "راهنما"),
    ("چالش راهنما", "/challenge", "راهنما"),
    ("چالش رتبه", "/challenge", "رتبه"),
    ("جدول چالش", "/challenge", "رتبه"),
    ("چالش جواب", "/challenge", "جواب"),
    ("چالش پاسخ", "/challenge", "پاسخ"),
    ("چالش", "/challenge", ""),
    ("بازی فاکسی", "/game", ""),
    ("بازی", "/game", ""),
    ("تعداد اخطار", "/warnings", ""),
    ("پاک کردن اخطارها", "/clearwarns", ""),
    ("گزارش مدیریت", "/modlog", ""),
    ("آمار گروه", "/groupstats", ""),
    ("اطلاعات گروه", "/groupinfo", ""),
    ("تنظیم قوانین", "/setrules", ""),
    ("قوانین", "/rules", ""),
    ("حذف پیام", "/del", ""),
    ("سنجاق پیام", "/pin", ""),
    ("برداشتن سنجاق", "/unpin", ""),
    ("رفع مسدودی", "/unban", ""),
    ("مسدود کردن", "/ban", ""),
    ("مسدودسازی", "/ban", ""),
    ("اخراج کاربر", "/kick", ""),
    ("اخراج", "/kick", ""),
    ("رفع سکوت", "/unmute", ""),
    ("سکوت", "/mute", ""),
    ("بازکردن قفل گروه", "/unlock", ""),
    ("برداشتن قفل گروه", "/unlock", ""),
    ("قفل گروه", "/lock", ""),
    ("فیلتر واژه نمایش", "/badwords", "list"),
    ("نمایش فیلتر واژه", "/badwords", "list"),
    ("فیلتر واژه پاک", "/badwords", "clear"),
    ("پاک کردن فیلتر واژه", "/badwords", "clear"),
    ("فیلتر واژه اضافه", "/badwords", "add"),
    ("افزودن فیلتر واژه", "/badwords", "add"),
    ("فیلتر واژه حذف", "/badwords", "remove"),
    ("حذف فیلتر واژه", "/badwords", "remove"),
    ("فیلتر واژه", "/badwords", "list"),
    ("تنظیم پیام خوشامدگویی", "/setwelcome", ""),
    ("متن خوشامدگویی", "/setwelcome", ""),
    ("خوشامدگویی روشن", "/welcome", "on"),
    ("خوشامدگویی خاموش", "/welcome", "off"),
    ("اعلان", "/announce", ""),
    ("اطلاعیه", "/announce", ""),
    ("گزارش", "/report", ""),
    ("ضدلینک روشن", "/antilink", "on"),
    ("ضدلینک خاموش", "/antilink", "off"),
    ("ضد لینک روشن", "/antilink", "on"),
    ("ضد لینک خاموش", "/antilink", "off"),
    ("ضداسپم روشن", "/antispam", "on"),
    ("ضداسپم خاموش", "/antispam", "off"),
    ("ضد اسپم روشن", "/antispam", "on"),
    ("ضد اسپم خاموش", "/antispam", "off"),
    ("ضدتکرار روشن", "/antirepeat", "on"),
    ("ضدتکرار خاموش", "/antirepeat", "off"),
    ("ضد تکرار روشن", "/antirepeat", "on"),
    ("ضد تکرار خاموش", "/antirepeat", "off"),
    ("ضدلینک", "/antilink", ""),
    ("ضد لینک", "/antilink", ""),
    ("ضداسپم", "/antispam", ""),
    ("ضد اسپم", "/antispam", ""),
    ("ضدتکرار", "/antirepeat", ""),
    ("ضد تکرار", "/antirepeat", ""),
    ("نظرسنجی", "/poll", ""),
    ("نتیجه نظرسنجی", "/pollresults", ""),
    ("بستن نظرسنجی", "/pollclose", ""),
    ("رأی", "/vote", ""),
    ("رای", "/vote", ""),
    ("پروفایل", "/profile", ""),
    ("بررسی پیشنهادها", "/suggestions", ""),
    ("پیشنهادهای کاربران", "/suggestions", ""),
    ("تکمیل ایده", "/ideadone", ""),
    ("پیشنهاد قابلیت", "/idea", ""),
    ("ایده", "/idea", ""),
    ("پیشنهاد دانش", "/suggest", ""),
    ("پیشنهادها", "/suggestions", ""),
    ("تأیید پیشنهاد", "/approve", ""),
    ("تایید پیشنهاد", "/approve", ""),
    ("رد پیشنهاد", "/reject", ""),
    ("درخواست های عضویت", "/accesspending", ""),
    ("تأیید درخواست عضویت", "/accessapprove", ""),
    ("تایید درخواست عضویت", "/accessapprove", ""),
    ("رد درخواست عضویت", "/accessdeny", ""),
    ("لغو دسترسی", "/accessrevoke", ""),
    ("حذف دانش", "/unlearn", ""),
    ("دانش مشترک", "/knowledge", ""),
    ("آموزش", "/teach", ""),
    ("آمار کاربر", "/profilestats", ""),
    ("آمار من", "/profilestats", ""),
    ("آمارم", "/profilestats", ""),
    ("مقام", "/rank", ""),
    ("لقب من", "/nickname", ""),
    ("لقبم", "/nickname", ""),
    ("اصل من", "/original", ""),
    ("اصلم", "/original", ""),
    ("حذف لقب", "/removenickname", ""),
    ("حذف اصل", "/removeoriginal", ""),
    ("ویژه", "/special", ""),
    ("حذف ویژه", "/unspecial", ""),
    ("معاف", "/exempt", ""),
    ("حذف معاف", "/unexempt", ""),
    ("سخنگو روشن", "/speaker", "on"),
    ("سخنگو خاموش", "/speaker", "off"),
    ("اخطار لینک روشن", "/linkwarning", "on"),
    ("اخطار لینک خاموش", "/linkwarning", "off"),
    ("دانلود", "/download", ""),
    ("نصب گروه", "/install", ""),
    ("راهنمای نصب گروه", "/installgroup", ""),
    ("داستان", "/story", ""),
    ("دیالوگ", "/dialogue", ""),
    ("دانستنی", "/fact", ""),
    ("فال", "/fortune", ""),
    ("بیو", "/bio", ""),
    ("ارز طلا", "/gold", ""),
    ("ارز", "/currency", ""),
    ("بورس", "/stocks", ""),
    ("اوقات شرعی", "/prayer", ""),
    ("فونت فارسی", "/fontfa", ""),
    ("فونت انگلیسی", "/fonten", ""),
    ("سعدی", "/saady", ""),
    ("حدیث", "/hadith", ""),
)

_ALIASES = tuple(
    sorted(
        ((normalize_command_text(alias), command, fixed_args) for alias, command, fixed_args in _ALIAS_ITEMS),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


def resolve_persian_command(value: str) -> tuple[str, str] | None:
    """Return (slash-style internal command, arguments), or None for normal text."""
    raw = str(value or "").strip()
    normalized = normalize_command_text(raw)
    if not normalized:
        return None

    for alias, command, fixed_args in _ALIASES:
        if normalized == alias:
            return command, fixed_args

        if not normalized.startswith(alias):
            continue

        # A command must end at a word boundary. Punctuation is accepted
        # between the command label and its arguments.
        remainder_norm = normalized[len(alias):]
        if remainder_norm and not (remainder_norm[0].isspace() or remainder_norm[0] in ":،؛"):
            continue

        # Preserve the user's original argument spelling and punctuation.
        raw_normalized = normalize_command_text(raw)
        cut = len(alias)
        remainder = raw[cut:].lstrip(" \t\r\n:،؛")
        if fixed_args:
            remainder = (fixed_args + " " + remainder).strip()
        return command, remainder

    return None
