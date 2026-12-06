"""Shared group moderation vocabulary and Tehran date/time helpers."""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

TEHRAN_TZ = ZoneInfo("Asia/Tehran")
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")

LOCK_LABELS = {
    "text": "متن", "id": "آیدی", "link": "لینک", "sticker": "استیکر",
    "voice": "ویس", "video": "ویدیو", "audio": "آهنگ", "photo": "عکس",
    "animation": "گیف", "document": "فایل", "english": "کلمات انگلیسی",
    "reply": "ریپلای", "forward": "فوروارد", "edit": "ادیت", "emoji": "ایموجی",
    "code": "کد", "hang_code": "کد هنگی", "bad_words": "فحش",
    "poll": "نظرسنجی", "number": "عدد", "phone": "شماره موبایل",
    "hashtag": "هشتگ", "all": "گروه",
}

LOCK_ALIASES = {
    "متن": "text", "ایدی": "id", "آیدی": "id", "شناسه": "id",
    "لینک": "link", "استیکر": "sticker", "ویس": "voice", "صدا": "voice",
    "ویدیو": "video", "ویدئو": "video", "فیلم": "video",
    "آهنگ": "audio", "موزیک": "audio", "صوت": "audio",
    "عکس": "photo", "تصویر": "photo", "گیف": "animation",
    "فایل": "document", "سند": "document",
    "کلمات انگلیسی": "english", "کلمه انگلیسی": "english", "انگلیسی": "english",
    "ریپلای": "reply", "پاسخ": "reply", "فوروارد": "forward",
    "ادیت": "edit", "ویرایش": "edit", "ایموجی": "emoji", "شکلک": "emoji",
    "کد": "code", "کد هنگی": "hang_code", "کد سنگین": "hang_code",
    "فحش": "bad_words", "فحاشی": "bad_words", "کلمات زشت": "bad_words",
    "نظرسنجی": "poll", "رای گیری": "poll", "عدد": "number",
    "شماره موبایل": "phone", "شماره تلفن": "phone", "شماره": "phone",
    "هشتگ": "hashtag", "گروه": "all", "کل گروه": "all",
}

_LINK_RE = re.compile(r"(?:https?://|www\.|t\.me/|telegram\.me/|rubika\.ir/|splus\.ir/)", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?98|0098|0)?9\d{9}(?!\d)")
_ID_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{3,}|(?:آیدی|ایدی|شناسه)\s*[:：]?\s*\d{5,}", re.I)
_ENGLISH_RE = re.compile(r"[A-Za-z]{2,}")
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_HASHTAG_RE = re.compile(r"(?<!\w)#\w+")
_DIGIT_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_group_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = (
        text.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
        .replace("ۀ", "ه").replace("ة", "ه").replace("ـ", "")
        .replace("\u200c", " ").replace("\u200f", "")
    )
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(" \t\r\n،,:؛.!؟")


def parse_lock_instruction(value: str) -> tuple[str, str] | None:
    """Parse both «قفل فیلم» and «فیلم قفل» forms into (lock|unlock, key)."""
    text = normalize_group_text(value)
    if not text:
        return None
    if text in {"بن لینک قفل", "بن لینک باز"}:
        return ("lock" if text.endswith("قفل") else "unlock"), "link"
    for prefix, action in (("قفل ", "lock"), ("باز ", "unlock")):
        if text.startswith(prefix):
            key = LOCK_ALIASES.get(text[len(prefix):].strip())
            return (action, key) if key else None
    for suffix, action in ((" قفل", "lock"), (" باز", "unlock")):
        if text.endswith(suffix):
            key = LOCK_ALIASES.get(text[:-len(suffix)].strip())
            return (action, key) if key else None
    return None


def is_suspicious_hang_code(text: str) -> bool:
    """Conservative anti-flood check; ordinary short snippets are not flagged."""
    value = str(text or "")
    if len(value) >= 24000:
        return True
    zero_width = sum(value.count(ch) for ch in ("\u200b", "\u200c", "\u200d", "\ufeff"))
    if zero_width >= 1200:
        return True
    fence = chr(96) * 3
    looks_like_code = fence in value or bool(
        re.search(r"(?m)^\s*(?:import |from |function |class |const |let |var |def |while |for )", value)
    )
    if len(value) >= 6000 and looks_like_code:
        return True
    if re.search(r"(.)\1{1500,}", value, flags=re.DOTALL):
        return True
    return False


def _contains_mobile_number(value: str) -> bool:
    """Recognize common Iranian mobile formats after Persian digit conversion."""
    normalized = str(value or "").translate(_DIGIT_TRANSLATION)
    for token in re.findall(r"\d+", normalized):
        if len(token) == 11 and token.startswith("09"):
            return True
        if len(token) == 10 and token.startswith("9"):
            return True
        if len(token) == 12 and token.startswith("989"):
            return True
        if len(token) == 14 and token.startswith("00989"):
            return True
    return False


def match_locked_message(
    locked_types,
    text: str = "",
    *,
    media_types=(),
    is_reply: bool = False,
    is_forward: bool = False,
    is_edit: bool = False,
    is_poll: bool = False,
    bad_words=(),
) -> str | None:
    locks = {str(item) for item in (locked_types or [])}
    if not locks:
        return None
    value = str(text or "")
    lowered = value.casefold()
    numeric_value = value.translate(_DIGIT_TRANSLATION)
    media = {str(item).casefold() for item in (media_types or [])}
    if locks.intersection({"all", "group"}):
        return "all"
    if "edit" in locks and is_edit:
        return "edit"
    if "poll" in locks and is_poll:
        return "poll"
    if "reply" in locks and is_reply:
        return "reply"
    if "forward" in locks and is_forward:
        return "forward"

    media_checks = (
        ("photo", {"photo", "image"}), ("video", {"video", "video_note"}),
        ("voice", {"voice", "voice_note"}), ("audio", {"audio", "music"}),
        ("sticker", {"sticker"}), ("animation", {"animation", "gif"}),
        ("document", {"document", "file"}),
    )
    for lock_key, candidates in media_checks:
        if lock_key in locks and media.intersection(candidates):
            return lock_key

    if not value:
        return None
    if "text" in locks:
        return "text"
    if "link" in locks and _LINK_RE.search(value):
        return "link"
    if "id" in locks and _ID_RE.search(numeric_value):
        return "id"
    if "english" in locks and _ENGLISH_RE.search(value):
        return "english"
    if "hang_code" in locks and is_suspicious_hang_code(value):
        return "hang_code"
    if "code" in locks and (chr(96) * 3 in value or chr(96) in value):
        return "code"
    if "emoji" in locks and _EMOJI_RE.search(value):
        return "emoji"
    if "phone" in locks and _contains_mobile_number(numeric_value):
        return "phone"
    if "number" in locks and re.search(r"\d", numeric_value):
        return "number"
    if "hashtag" in locks and _HASHTAG_RE.search(value):
        return "hashtag"
    if "bad_words" in locks and any(str(word).strip().casefold() in lowered for word in bad_words if str(word).strip()):
        return "bad_words"
    return None


def _gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Convert a Gregorian date to the Solar Hijri calendar."""
    g_days = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100
        + (gy2 + 399) // 400 - 80 + gd + g_days[gm - 1]
    )
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30
    return jy, jm, jd


def persian_date_text(moment: datetime | None = None) -> str:
    value = (moment or datetime.now(TEHRAN_TZ)).astimezone(TEHRAN_TZ)
    jy, jm, jd = _gregorian_to_jalali(value.year, value.month, value.day)
    months = (
        "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
        "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
    )
    weekdays = ("دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه")
    result = f"{weekdays[value.weekday()]} {jd} {months[jm - 1]} {jy}"
    return result.translate(PERSIAN_DIGITS)


def tehran_time_text(moment: datetime | None = None, *, seconds: bool = False) -> str:
    value = (moment or datetime.now(TEHRAN_TZ)).astimezone(TEHRAN_TZ)
    pattern = "%H:%M:%S" if seconds else "%H:%M"
    return value.strftime(pattern).translate(PERSIAN_DIGITS)


__all__ = [
    "LOCK_LABELS", "LOCK_ALIASES", "normalize_group_text", "parse_lock_instruction",
    "match_locked_message", "is_suspicious_hang_code", "persian_date_text",
    "tehran_time_text",
]
