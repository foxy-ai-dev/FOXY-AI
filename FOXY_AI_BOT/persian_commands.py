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
    ("فهرست دستورات مدیریت گروه", "/admin", ""),
    ("لیست دستورات مدیریت گروه", "/admin", ""),
    ("دستورات مدیریت گروه", "/admin", ""),
    ("لیست دستورات گروه", "/admin", ""),
    ("فهرست مدیریت گروه", "/admin", ""),
    ("مدیریت گروه", "/admin", ""),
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
    ("پرسش از فاکسی", "/ask", ""),
    ("سوال از فاکسی", "/ask", ""),
    ("سؤال از فاکسی", "/ask", ""),
    ("پژوهش", "/research", ""),
    ("جستجو", "/search", ""),
    ("جست و جو", "/search", ""),
    ("جست‌وجو", "/search", ""),
    ("دسته های جوک", "/joke", "دسته ها"),
    ("دسته‌های جوک", "/joke", "دسته‌ها"),
    ("جوک تصادفی", "/joke", ""),
    ("جوک", "/joke", ""),
    ("شوخی", "/joke", ""),
    ("چیستان", "/riddle", ""),
    ("معما", "/riddle", ""),
    ("فهرست سوره‌های قرآن", "/surahs", ""),
    ("فهرست سوره های قرآن", "/surahs", ""),
    ("فهرست سوره‌ها", "/surahs", ""),
    ("فهرست سوره ها", "/surahs", ""),
    ("سوره‌های قرآن", "/surahs", ""),
    ("سوره های قرآن", "/surahs", ""),
    ("سوره‌ها", "/surahs", ""),
    ("سوره ها", "/surahs", ""),
    ("قرآن کریم", "/surahs", ""),
    ("آیه تصادفی", "/randomayah", ""),
    ("آیه شانسی", "/randomayah", ""),
    ("آیه", "/ayah", ""),
    ("قرآن سوره", "/quran", ""),
    ("سوره", "/quran", ""),
    ("برای من دعا کن", "/dua", ""),
    ("یه دعا بگو", "/dua", ""),
    ("دعا کن", "/dua", ""),
    ("دعای امروز", "/dua", ""),
    ("دعای قبل از خواب", "/dua", "شب"),
    ("دعای نگرانی", "/dua", "نگرانی"),
    ("دعای استرس", "/dua", "استرس"),
    ("دعای شفا", "/dua", "شفا"),
    ("دعای بخشش", "/dua", "بخشش"),
    ("دعای توبه", "/dua", "توبه"),
    ("دعای روزی", "/dua", "روزی"),
    ("دعای محافظت", "/dua", "محافظت"),
    ("دعای امید", "/dua", "امید"),
    ("دعای قبل از امتحان", "/dua", "امتحان"),
    ("دعای امتحان", "/dua", "امتحان"),
    ("دعا برای امتحان", "/dua", "امتحان"),
    ("دعای درس", "/dua", "درس"),
    ("دعای آرامش", "/dua", "آرامش"),
    ("دعای سلامتی", "/dua", "سلامتی"),
    ("دعای خانواده", "/dua", "خانواده"),
    ("دعای موفقیت", "/dua", "موفقیت"),
    ("دعای صبح", "/dua", "صبح"),
    ("دعای شب", "/dua", "شب"),
    ("دعای سفر", "/dua", "سفر"),
    ("دعا برای", "/dua", ""),
    ("دعا", "/dua", ""),
    ("انگیزشی", "/motivation", ""),
    ("متن انگیزشی", "/motivation", ""),
    ("خاطره", "/anecdote", ""),
    ("خاطره داستانی", "/anecdote", ""),
    ("پ ن پ", "/pnp", ""),
    ("تکست", "/text", ""),
    ("خطبه", "/sermon", ""),
    ("حالت یادگیری روشن", "/learning", "on"),
    ("حالت یادگیری خاموش", "/learning", "off"),
    ("وضعیت یادگیری", "/learning", "status"),
    ("راهنما", "/help", ""),
    ("شروع", "/start", ""),
    ("وضعیت", "/status", ""),
    ("چالش راهنمایی", "/challenge", "راهنما"),
    ("راهنمای چالش", "/challenge", "راهنما"),
    ("چالش راهنما", "/challenge", "راهنما"),
    ("چالش رتبه", "/challenge", "رتبه"),
    ("جدول چالش", "/challenge", "رتبه"),
    ("چالش جواب", "/challenge", "جواب"),
    ("چالش پاسخ", "/challenge", "پاسخ"),
    ("چالش", "/challenge", ""),
    ("تعداد اخطار", "/warnings", ""),
    ("پاک کردن اخطارها", "/clearwarns", ""),
    ("گزارش مدیریت", "/modlog", ""),
    ("آمار گروه", "/groupstats", ""),
    ("اطلاعات گروه", "/groupinfo", ""),
    ("تنظیم قوانین", "/setrules", ""),
    ("حذف قوانین", "/clearrules", ""),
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
    ("بررسی ایده ها", "/ideas", ""),
    ("بررسی ایده‌ها", "/ideas", ""),
    ("ایده های کاربران", "/ideas", ""),
    ("تکمیل ایده", "/ideadone", ""),
    ("پیشنهاد قابلیت", "/idea", ""),
    ("ایده", "/idea", ""),
    ("پیشنهاد دانش", "/suggest", ""),
    ("پیشنهادها", "/suggestions", ""),
    ("تأیید پیشنهاد", "/approve", ""),
    ("تایید پیشنهاد", "/approve", ""),
    ("رد پیشنهاد", "/reject", ""),
    ("حذف دانش", "/unlearn", ""),
    ("دانش مشترک", "/knowledge", ""),
    ("آموزش", "/teach", ""),
    ("آمار کاربر", "/profile", ""),
    ("آمار من", "/profile", ""),
    ("آمارم", "/profile", ""),
    ("فایل گرفتن", "/download", ""),
    ("دریافت فایل", "/download", ""),
    ("گرفتن فایل", "/download", ""),
    ("دانلود فایل", "/download", ""),
    ("دانلود", "/download", ""),
    ("نصب گروه", "/install", ""),
    ("راهنمای نصب گروه", "/installgroup", ""),
    # Common Persian equivalents. The resolver still matches only at message start.
    ("دستورات", "/help", ""),
    ("فرمان ها", "/help", ""),
    ("فرمان‌ها", "/help", ""),
    ("فهرست دستورها", "/help", ""),
    ("وضعیت ربات", "/status", ""),
    ("از فاکسی بپرس", "/ask", ""),
    ("از فاکسی سوال کن", "/ask", ""),
    ("از فاکسی سؤال کن", "/ask", ""),
    ("تحقیق", "/research", ""),
    ("چالش روز", "/challenge", ""),
    ("معمای روز", "/challenge", ""),
    ("فهرست اخطارها", "/warnings", ""),
    ("پاکسازی اخطارها", "/clearwarns", ""),
    ("نمایش قوانین", "/rules", ""),
    ("ثبت قوانین", "/setrules", ""),
    ("آمار پیام های گروه", "/groupstats", ""),
    ("آمار پیام‌های گروه", "/groupstats", ""),
    ("پنل مدیر", "/admin", ""),
    ("پنل مدیریت گروه", "/admin", ""),
    ("فعال کردن ضدلینک", "/antilink", "on"),
    ("غیرفعال کردن ضدلینک", "/antilink", "off"),
    ("فعال سازی ضدلینک", "/antilink", "on"),
    ("غیرفعال سازی ضدلینک", "/antilink", "off"),
    ("ضدلینک رو روشن کن", "/antilink", "on"),
    ("ضدلینک رو خاموش کن", "/antilink", "off"),
    ("فعال کردن ضداسپم", "/antispam", "on"),
    ("غیرفعال کردن ضداسپم", "/antispam", "off"),
    ("فعال سازی ضداسپم", "/antispam", "on"),
    ("غیرفعال سازی ضداسپم", "/antispam", "off"),
    ("ضداسپم رو روشن کن", "/antispam", "on"),
    ("ضداسپم رو خاموش کن", "/antispam", "off"),
    ("فعال کردن ضدتکرار", "/antirepeat", "on"),
    ("غیرفعال کردن ضدتکرار", "/antirepeat", "off"),
    ("ضدتکرار رو روشن کن", "/antirepeat", "on"),
    ("ضدتکرار رو خاموش کن", "/antirepeat", "off"),
    ("ایجاد نظرسنجی", "/poll", ""),
    ("نتایج نظرسنجی", "/pollresults", ""),
    ("ثبت رای", "/vote", ""),
    ("ثبت رأی", "/vote", ""),
    ("ارسال اطلاعیه", "/announce", ""),
    ("گزارش پیام", "/report", ""),
    ("افزودن دانش", "/teach", ""),
    ("آموزش به فاکسی", "/teach", ""),
    ("نمایش دانش", "/knowledge", ""),
    ("دانش فاکسی", "/knowledge", ""),
    ("فهرست پیشنهادها", "/suggestions", ""),
    ("لیست پیشنهادها", "/suggestions", ""),
    ("تأیید کردن پیشنهاد", "/approve", ""),
    ("تایید کردن پیشنهاد", "/approve", ""),
    ("رد کردن پیشنهاد", "/reject", ""),
    ("درباره فاکسی", "/about", ""),
    ("نصب فاکسی", "/install", ""),
    ("نصب", "/install", ""),
    ("بازی حدس عدد", "/numbergame", ""),
    ("بازی عدد", "/numbergame", ""),
    ("بازی کلمات", "/wordgame", ""),
    ("بازی کلمه", "/wordgame", ""),
    ("بازی ها", "/help", ""),
    ("بازی‌ها", "/help", ""),
    ("حالت کنونی", "/writerstyle", "status"),
    ("حالت مودب", "/writerstyle", "polite"),
    ("حالت خودمانی", "/writerstyle", "casual"),
    ("حالت کم‌حرف", "/writerstyle", "brief"),
    ("حالت کم حرف", "/writerstyle", "brief"),
    ("حالت پرحرف", "/writerstyle", "verbose"),
    ("حالت شوخ و سرگرم کننده", "/writerstyle", "fun"),
    ("حالت شوخ", "/writerstyle", "fun"),
    ("حالت خاموش", "/writerstyle", "default"),
    ("فاکسی هوش مصنوعی روشن", "/aimode", "on"),
    ("فاکسی هوش مصنوعی خاموش", "/aimode", "off"),
    ("فاکسی خاموش", "/aimode", "off"),
    ("هوش مصنوعی روشن", "/aimode", "on"),
    ("هوش مصنوعی خاموش", "/aimode", "off"),
    ("سخنگوی هوشمند روشن", "/speaker", "on"),
    ("سخنگوی هوشمند خاموش", "/speaker", "off"),
    ("ادمین کردن", "/groupadmin", "add"),
    ("مدیر کردن", "/groupadmin", "add"),
    ("حذف ادمین", "/groupadmin", "remove"),
    ("حذف مدیر", "/groupadmin", "remove"),
    ("گیفت خوشامدگویی روشن", "/welcome", "on"),
    ("گیفت خوشامدگویی خاموش", "/welcome", "off"),
    ("تنظیم گیفت خوشامدگویی", "/setwelcomegif", ""),
    ("تأیید انتقال مالکیت", "/acceptowner", ""),
    ("تایید انتقال مالکیت", "/acceptowner", ""),
    ("انتقال مالکیت", "/ownertransfer", ""),
    ("آمار گپ", "/groupstats", ""),
    ("حذف اخطار", "/clearwarns", ""),
    ("پاک کردن اخطار", "/clearwarns", ""),
    ("تعداد اخطار", "/warnings", ""),
    ("قطع کال", "/endvoicecall", ""),
    ("پایان کال", "/endvoicecall", ""),
    ("شروع کال", "/voicecall", ""),
    ("ویس کال", "/voicecall", ""),
    ("زمان", "/time", ""),
    ("ساعت", "/time", ""),
    ("تاریخ", "/date", ""),
    ("آنبن", "/unban", ""),
    ("آن بن", "/unban", ""),
    ("رفع بن", "/unban", ""),
    ("بن", "/ban", ""),
    ("قفل", "/lock", ""),
    ("باز", "/unlock", ""),
    ("فهرست قفل ها", "/locklist", ""),
    ("لیست قفل ها", "/locklist", ""),
    ("لیست قفل", "/locklist", ""),
    ("اخطار لینک روشن", "/linkwarn", "on"),
    ("اخطار لینک خاموش", "/linkwarn", "off"),
    ("سخنگو روشن", "/speaker", "on"),
    ("سخنگو خاموش", "/speaker", "off"),
    ("حذف ویژه", "/unspecial", ""),
    ("ویژه", "/special", ""),
    ("حذف معاف", "/unexempt", ""),
    ("معاف", "/exempt", ""),
    ("حذف سکوت", "/unmute", ""),
    ("سکوت", "/mute", ""),
    ("تنظیم لقب", "/setnickname", ""),
    ("تنظیم اصل", "/setoriginal", ""),
    ("حذف لقب", "/removenickname", ""),
    ("حذف اصل", "/removeoriginal", ""),
    ("لقبم", "/nickname", ""),
    ("اصلم", "/original", ""),
    ("مقام", "/rank", ""),
    ("آمار", "/profile", ""),
    ("آمار گپ", "/groupstats", ""),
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


def _raw_alias_end(raw: str, alias: str) -> int | None:
    """Find the matching alias boundary in the original text.

    Normalization may change string length (notably ZWNJ -> a regular space),
    so slicing the original text by the normalized alias length is incorrect.
    """
    for end in range(1, len(raw) + 1):
        if normalize_command_text(raw[:end]) == alias:
            return end
    return None


def resolve_persian_command(value: str) -> tuple[str, str] | None:
    """Return (slash-style internal command, arguments), or None for normal text."""
    raw = str(value or "").strip()
    normalized = normalize_command_text(raw)
    if not normalized or normalized in {"فاکسی", "فاکسی جان"}:
        # The bare wake word is a conversational trigger, not a command with arguments.
        return None

    for alias, command, fixed_args in _ALIASES:
        if normalized == alias:
            return command, fixed_args

        if not normalized.startswith(alias):
            continue

        # A command must end at a word boundary. Punctuation is accepted
        # between the command label and its arguments.
        remainder_norm = normalized[len(alias):]
        if remainder_norm and not (remainder_norm[0].isspace() or remainder_norm[0] in ":،؛.!؟-"):
            continue

        # Preserve arguments from the original message, even when normalization
        # changed the alias length (for example: "جست‌وجو اخبار").
        cut = _raw_alias_end(raw, alias)
        if cut is None:
            continue
        remainder = raw[cut:].lstrip(" \t\r\n:،؛.!؟-")
        if fixed_args:
            remainder = (fixed_args + " " + remainder).strip()
        return command, remainder

    return None
