"""Quran verses and Persian meanings for FOXY AI.

Persian translation: Rwwad Translation Center, QuranEnc.com, version 1.1.3.
The translation text is displayed verbatim from the source API.
"""
from __future__ import annotations

import random
import re
import time
from collections import defaultdict, deque
from typing import Any

import httpx

API_BASE = "https://quranenc.com/api/v1"
TRANSLATION_KEY = "persian_ih"
TRANSLATION_VERSION = "1.1.3"
TRANSLATION_CREDIT = "ترجمهٔ فارسی مرکز ترجمهٔ روّاد؛ منبع: QuranEnc.com؛ نسخهٔ ۱٫۱٫۳"
_REQUEST_TIMEOUT = httpx.Timeout(20.0, connect=8.0)
_SURAH_CACHE_TTL = 6 * 60 * 60
_SURAH_CACHE: dict[int, tuple[float, list[dict[str, Any]]]] = {}
_RECENT_RANDOM: dict[str, deque[str]] = defaultdict(lambda: deque(maxlen=5))
_RECENT_TOPIC: dict[tuple[str, str], deque[str]] = defaultdict(lambda: deque(maxlen=3))


SURAH_NAMES: tuple[str, ...] = (
    "الفاتحه", "البقره", "آل عمران", "النساء", "المائده", "الانعام",
    "الاعراف", "الانفال", "التوبه", "یونس", "هود", "یوسف", "الرعد",
    "ابراهیم", "الحجر", "النحل", "الاسراء", "الکهف", "مریم", "طه",
    "الانبیاء", "الحج", "المؤمنون", "النور", "الفرقان", "الشعراء",
    "النمل", "القصص", "العنکبوت", "الروم", "لقمان", "السجده", "الاحزاب",
    "سبأ", "فاطر", "یس", "الصافات", "ص", "الزمر", "غافر", "فصلت",
    "الشوری", "الزخرف", "الدخان", "الجاثیه", "الاحقاف", "محمد", "الفتح",
    "الحجرات", "ق", "الذاریات", "الطور", "النجم", "القمر", "الرحمن",
    "الواقعه", "الحدید", "المجادله", "الحشر", "الممتحنه", "الصف",
    "الجمعه", "المنافقون", "التغابن", "الطلاق", "التحریم", "الملک",
    "القلم", "الحاقه", "المعارج", "نوح", "الجن", "المزمل", "المدثر",
    "القیامه", "الانسان", "المرسلات", "النبأ", "النازعات", "عبس",
    "التکویر", "الانفطار", "المطففین", "الانشقاق", "البروج", "الطارق",
    "الاعلی", "الغاشیه", "الفجر", "البلد", "الشمس", "اللیل", "الضحی",
    "الشرح", "التین", "العلق", "القدر", "البینه", "الزلزله",
    "العادیات", "القارعه", "التکاثر", "العصر", "الهمزه", "الفیل",
    "قریش", "الماعون", "الکوثر", "الکافرون", "النصر", "المسد",
    "الاخلاص", "الفلق", "الناس",
)

# Standard Hafs verse counts; their sum is 6,236.
SURAH_AYAH_COUNTS: tuple[int, ...] = (
    7, 286, 200, 176, 120, 165, 206, 75, 129, 109, 123, 111, 43, 52,
    99, 128, 111, 110, 98, 135, 112, 78, 118, 64, 77, 227, 93, 88, 69,
    60, 34, 30, 73, 54, 45, 83, 182, 88, 75, 85, 54, 53, 89, 59, 37,
    35, 38, 29, 18, 45, 60, 49, 62, 55, 78, 96, 29, 22, 24, 13, 14,
    11, 11, 18, 12, 12, 30, 52, 52, 44, 28, 28, 20, 56, 40, 31, 50,
    40, 46, 42, 29, 19, 36, 25, 22, 17, 19, 26, 30, 20, 15, 21, 11,
    8, 8, 19, 5, 8, 8, 11, 11, 8, 3, 9, 5, 4, 7, 3, 6, 3, 5, 4, 5, 6,
)
assert len(SURAH_NAMES) == 114 and len(SURAH_AYAH_COUNTS) == 114
assert sum(SURAH_AYAH_COUNTS) == 6236


TOPIC_REFERENCES: dict[str, tuple[tuple[int, int], ...]] = {
    # Ayat chosen for their clear relationship to each theme; some are
    # supplications and others are verses about reassurance or guidance.
    "آرامش": ((13, 28), (94, 5), (94, 6), (2, 286)),
    "نگرانی": ((13, 28), (94, 5), (94, 6), (39, 53), (2, 286)),
    "استرس": ((13, 28), (94, 5), (94, 6), (2, 286)),
    "امتحان": ((20, 114), (94, 5), (94, 6), (2, 286)),
    "درس": ((20, 114), (2, 286), (94, 5)),
    "تحصیل": ((20, 114), (2, 286), (94, 5)),
    "مدرسه": ((20, 114), (2, 286), (94, 5)),
    "علم": ((20, 114), (58, 11)),
    "سلامتی": ((26, 80), (17, 82), (10, 57)),
    "بیماری": ((26, 80), (17, 82), (10, 57)),
    "شفا": ((26, 80), (17, 82), (10, 57)),
    "خانواده": ((25, 74), (14, 40), (14, 41), (17, 24)),
    "پدر و مادر": ((14, 41), (17, 24)),
    "والدین": ((14, 41), (17, 24)),
    "موفقیت": ((2, 201), (20, 114), (94, 5), (94, 6)),
    "هدف": ((2, 201), (94, 5), (94, 6)),
    "کار": ((2, 201), (28, 24), (65, 2), (65, 3)),
    "روزی": ((65, 2), (65, 3), (28, 24)),
    "رزق": ((65, 2), (65, 3), (28, 24)),
    "صبح": ((30, 17), (3, 41), (33, 42)),
    "شب": ((17, 78), (25, 47), (33, 42)),
    "خواب": ((39, 42), (25, 47), (6, 60)),
    "سفر": ((43, 13), (43, 14)),
    "بخشش": ((7, 23), (3, 193), (39, 53)),
    "توبه": ((7, 23), (39, 53), (3, 193)),
    "گناه": ((39, 53), (7, 23), (3, 193)),
    "محافظت": ((2, 255), (112, 1), (113, 1), (114, 1)),
    "امنیت": ((2, 255), (113, 1), (114, 1)),
    "امید": ((39, 53), (94, 5), (94, 6), (2, 286)),
    "شکر": ((14, 7), (27, 19)),
    "شکرگزاری": ((14, 7), (27, 19)),
}
TOPIC_ALIASES = {
    "دل آرامی": "آرامش", "آرامش قلب": "آرامش", "قلب": "آرامش",
    "دل": "آرامش", "اضطراب": "نگرانی",
    "کنکور": "امتحان", "آزمون": "امتحان", "امتحانات": "امتحان",
    "آزمون ها": "امتحان", "امتحان ها": "امتحان",
    "سلامت": "سلامتی", "شفای بیمار": "سلامتی",
    "پدرمادر": "پدر و مادر", "فرزند": "خانواده", "همسر": "خانواده",
    "پیشرفت": "موفقیت", "شغل": "کار", "پول": "روزی",
    "بیمار": "سلامتی", "مسافرت": "سفر", "حفاظت": "محافظت",
}


class QuranServiceError(RuntimeError):
    """Raised when the QuranEnc service returns unusable Quran content."""


def _digits_to_ascii(value: str) -> str:
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return str(value or "").translate(table)


def _digits_to_persian(value: int | str) -> str:
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def _normalize(value: str) -> str:
    text = _digits_to_ascii(str(value or "").strip().casefold())
    text = (
        text.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
        .replace("ۀ", "ه").replace("ة", "ه").replace("أ", "ا")
        .replace("إ", "ا").replace("ٱ", "ا").replace("\u200c", " ")
    )
    text = re.sub(r"[\u064b-\u065f\u0670\u06d6-\u06ed]", "", text)
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.split()).strip()


_SURAH_LOOKUP: dict[str, int] = {}
for _index, _name in enumerate(SURAH_NAMES, 1):
    _key = _normalize(_name)
    _SURAH_LOOKUP[_key] = _index
    if _key.startswith("ال"):
        _SURAH_LOOKUP[_key[2:]] = _index
_SURAH_LOOKUP.update({
    "فاتحه": 1, "الفاتحه": 1, "بقره": 2, "البقره": 2,
    "آل عمران": 3, "عمران": 3, "اسرا": 17, "بنی اسرائیل": 17,
    "کهف": 18, "طه": 20, "یس": 36, "یاسین": 36, "ص": 38,
    "ق": 50, "الرحمن": 55, "رحمن": 55, "واقعه": 56,
    "ملک": 67, "تبارک": 67, "نبأ": 78, "عم": 78,
    "شرح": 94, "انشراح": 94, "توحید": 112, "اخلاص": 112,
    "فلق": 113, "ناس": 114,
})


def resolve_surah(value: str | int) -> int | None:
    raw = _digits_to_ascii(str(value or "").strip())
    if raw.isdigit():
        number = int(raw)
        return number if 1 <= number <= 114 else None
    key = _normalize(raw)
    for prefix in ("سوره مبارکه ", "سوره ", "سورهٔ ", "سوره‌ی "):
        if key.startswith(_normalize(prefix)):
            key = key[len(_normalize(prefix)):].strip()
            break
    return _SURAH_LOOKUP.get(key)


def parse_surah_request(args: str) -> tuple[int | None, int, str | None]:
    """Return (surah number, page, problem)."""
    raw = _digits_to_ascii(str(args or "").strip())
    if not raw:
        return None, 1, "empty"
    page_match = re.search(r"(?:صفحه(?:ٔ| ی)?|صفحه)\s*(\d+)", raw)
    page = int(page_match.group(1)) if page_match else 1
    if page < 1:
        return None, page, "page"
    if page_match:
        raw = (raw[:page_match.start()] + " " + raw[page_match.end():]).strip()
    raw = re.sub(r"^(?:قرآن\s+)?سوره(?:\s+مبارکه)?\s*", "", raw).strip()
    surah = resolve_surah(raw)
    if surah is None:
        return None, page, "surah"
    return surah, page, None


def parse_ayah_reference(args: str) -> tuple[int | None, int | None]:
    raw = _digits_to_ascii(str(args or "").strip())
    raw = re.sub(r"^(?:آیه|آیهٔ|آیه‌ی)\s*", "", raw)
    match = re.fullmatch(r"\s*(\d{1,3})\s*[:：،/]\s*(\d{1,3})\s*", raw)
    if not match:
        match = re.fullmatch(r"\s*(\d{1,3})\s+(\d{1,3})\s*", raw)
    if not match:
        return None, None
    surah, ayah = int(match.group(1)), int(match.group(2))
    if not (1 <= surah <= 114 and 1 <= ayah <= SURAH_AYAH_COUNTS[surah - 1]):
        return None, None
    return surah, ayah


async def _api_get(path: str) -> dict[str, Any]:
    url = f"{API_BASE}/{path.lstrip('/')}"
    try:
        async with httpx.AsyncClient(timeout=_REQUEST_TIMEOUT, follow_redirects=True) as client:
            response = await client.get(url, headers={"Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise QuranServiceError("سرویس دریافت متن قرآن فعلاً پاسخ‌گو نیست.") from exc
    if not isinstance(payload, dict):
        raise QuranServiceError("پاسخ سرویس قرآن قابل خواندن نیست.")
    return payload


async def get_ayah(surah: int, ayah: int) -> dict[str, Any]:
    if not (1 <= surah <= 114 and 1 <= ayah <= SURAH_AYAH_COUNTS[surah - 1]):
        raise QuranServiceError("شمارهٔ سوره یا آیه معتبر نیست.")
    payload = await _api_get(f"translation/aya/{TRANSLATION_KEY}/{surah}/{ayah}")
    record = payload.get("result")
    if not isinstance(record, dict) or not record.get("translation") or not record.get("arabic_text"):
        raise QuranServiceError("متن این آیه از منبع ترجمه دریافت نشد.")
    return record


async def get_surah(surah: int) -> list[dict[str, Any]]:
    if not 1 <= surah <= 114:
        raise QuranServiceError("شمارهٔ سوره باید بین ۱ تا ۱۱۴ باشد.")
    cached = _SURAH_CACHE.get(surah)
    now = time.monotonic()
    if cached and cached[0] > now:
        return cached[1]
    payload = await _api_get(f"translation/sura/{TRANSLATION_KEY}/{surah}")
    records = payload.get("result")
    if not isinstance(records, list) or not records:
        raise QuranServiceError("آیه‌های این سوره از منبع ترجمه دریافت نشد.")
    # Check structural completeness before using the data for page navigation.
    expected = SURAH_AYAH_COUNTS[surah - 1]
    if len(records) != expected:
        raise QuranServiceError("تعداد آیه‌های دریافتی با شماره‌گذاری استاندارد این سوره مطابقت ندارد.")
    if any(not isinstance(item, dict) or not item.get("translation") or not item.get("arabic_text") for item in records):
        raise QuranServiceError("بخشی از ترجمهٔ سوره ناقص دریافت شده است.")
    _SURAH_CACHE[surah] = (now + _SURAH_CACHE_TTL, records)
    return records


def format_ayah(record: dict[str, Any], heading: str = "📖 آیه‌ای از قرآن کریم") -> str:
    surah = int(record.get("sura") or 0)
    ayah = int(record.get("aya") or 0)
    if not 1 <= surah <= 114 or not 1 <= ayah <= SURAH_AYAH_COUNTS[surah - 1]:
        raise QuranServiceError("شمارهٔ سوره یا آیه در پاسخ منبع معتبر نیست.")
    arabic = str(record["arabic_text"])
    translation = str(record["translation"])
    return (
        f"{heading}\n"
        f"📚 سورهٔ {SURAH_NAMES[surah - 1]}، آیهٔ {_digits_to_persian(ayah)}\n\n"
        f"{arabic}\n\n"
        f"معنی فارسی:\n{translation}\n\n"
        f"منبع ترجمه: {TRANSLATION_CREDIT}"
    )


async def render_ayah_request(args: str) -> str:
    surah, ayah = parse_ayah_reference(args)
    if surah is None or ayah is None:
        return "برای دیدن یک آیه بنویس: «آیه ۲:۲۵۵»؛ عدد اول شمارهٔ سوره و عدد دوم شمارهٔ آیه است."
    return format_ayah(await get_ayah(surah, ayah))


async def render_surah_request(args: str, page_size: int = 4) -> str:
    surah, page, problem = parse_surah_request(args)
    if problem == "empty":
        return "نام یا شمارهٔ سوره را بنویس؛ مثال: «سوره بقره» یا «سوره ۲ صفحه ۳»."
    if problem:
        return "سوره پیدا نشد. نام یکی از ۱۱۴ سوره یا شمارهٔ آن را بنویس؛ مثال: «سوره یوسف»."
    assert surah is not None
    records = await get_surah(surah)
    pages = (len(records) + page_size - 1) // page_size
    if page > pages:
        return f"این سوره {pages} صفحه دارد. صفحه‌ای بین ۱ تا {pages} را انتخاب کن."
    start = (page - 1) * page_size
    selected = records[start:start + page_size]
    lines = [
        f"📖 سورهٔ {SURAH_NAMES[surah - 1]} ({_digits_to_persian(surah)})",
        f"صفحهٔ {_digits_to_persian(page)} از {_digits_to_persian(pages)} — آیه‌های {_digits_to_persian(start + 1)} تا {_digits_to_persian(start + len(selected))}",
        "",
    ]
    for item in selected:
        ayah_no = int(item["aya"])
        lines.extend((
            f"🔹 آیهٔ {_digits_to_persian(ayah_no)}",
            str(item["arabic_text"]),
            f"معنی فارسی: {item['translation']}",
            "",
        ))
    if page < pages:
        lines.append(f"برای ادامه بنویس: «سوره {_digits_to_persian(surah)} صفحه {_digits_to_persian(page + 1)}»")
    else:
        lines.append("✅ پایان سوره")
    lines.extend(("", f"منبع ترجمه: {TRANSLATION_CREDIT}"))
    return "\n".join(lines)


def render_surah_list() -> str:
    lines = ["📚 فهرست ۱۱۴ سورهٔ قرآن کریم:"]
    for start in range(0, 114, 19):
        lines.append("  |  ".join(
            f"{_digits_to_persian(i + 1)}. {SURAH_NAMES[i]}" for i in range(start, min(start + 19, 114))
        ))
    lines.extend((
        "",
        "برای خواندن یک سوره بنویس: «سوره بقره»",
        "برای دیدن صفحه‌های بعد: «سوره بقره صفحه ۲»",
        "برای دیدن یک آیه: «آیه ۲:۲۵۵»",
        f"ترجمهٔ فارسی: {TRANSLATION_CREDIT}",
    ))
    return "\n".join(lines)


def _global_ayah_reference(chat_key: str) -> tuple[int, int]:
    global_index = random.randrange(6236)
    surah = 1
    for count in SURAH_AYAH_COUNTS:
        if global_index < count:
            ayah = global_index + 1
            reference = f"{surah}:{ayah}"
            recent = _RECENT_RANDOM[str(chat_key)]
            if reference in recent and len(recent) < 5:
                # A second draw is enough to avoid immediate accidental repeats.
                return _global_ayah_reference_retry(str(chat_key), set(recent))
            recent.append(reference)
            return surah, ayah
        global_index -= count
        surah += 1
    raise QuranServiceError("انتخاب آیهٔ تصادفی ممکن نشد.")


def _global_ayah_reference_retry(chat_key: str, used: set[str]) -> tuple[int, int]:
    for _ in range(20):
        global_index = random.randrange(6236)
        surah = 1
        remaining = global_index
        for count in SURAH_AYAH_COUNTS:
            if remaining < count:
                ayah = remaining + 1
                ref = f"{surah}:{ayah}"
                if ref not in used:
                    _RECENT_RANDOM[chat_key].append(ref)
                    return surah, ayah
                break
            remaining -= count
            surah += 1
    return _global_ayah_reference_fresh(chat_key)


def _global_ayah_reference_fresh(chat_key: str) -> tuple[int, int]:
    global_index = random.randrange(6236)
    surah = 1
    for count in SURAH_AYAH_COUNTS:
        if global_index < count:
            ayah = global_index + 1
            _RECENT_RANDOM[chat_key].append(f"{surah}:{ayah}")
            return surah, ayah
        global_index -= count
        surah += 1
    raise QuranServiceError("انتخاب آیهٔ تصادفی ممکن نشد.")


async def random_ayah(chat_key: str = "global") -> dict[str, Any]:
    surah, ayah = _global_ayah_reference(str(chat_key))
    return await get_ayah(surah, ayah)


def resolve_topic(topic: str) -> str | None:
    value = _normalize(topic)
    for prefix in ("برای ", "درباره ", "مربوط به "):
        if value.startswith(_normalize(prefix)):
            value = value[len(_normalize(prefix)):].strip()
            break
    for key in TOPIC_REFERENCES:
        if _normalize(key) == value:
            return key
    for alias, canonical in TOPIC_ALIASES.items():
        if _normalize(alias) == value:
            return canonical
    return None


async def topic_ayah(topic: str, chat_key: str = "global") -> tuple[str, dict[str, Any]]:
    category = resolve_topic(topic)
    if category is None:
        allowed = "، ".join(TOPIC_REFERENCES)
        raise QuranServiceError(f"برای این موضوع دستهٔ آماده ندارم. موضوع‌های موجود: {allowed}؛ یا فقط «دعا کن» را بفرست تا از کل قرآن آیه‌ای تصادفی انتخاب شود.")
    refs = TOPIC_REFERENCES[category]
    recent = _RECENT_TOPIC[(str(chat_key), category)]
    available = [ref for ref in refs if f"{ref[0]}:{ref[1]}" not in recent]
    if not available:
        recent.clear()
        available = list(refs)
    surah, ayah = random.choice(available)
    recent.append(f"{surah}:{ayah}")
    return category, await get_ayah(surah, ayah)


async def prayer_ayah(topic: str = "", chat_key: str = "global") -> str:
    if not str(topic or "").strip():
        record = await random_ayah(chat_key)
        return format_ayah(record, "🤲 یک آیهٔ تصادفی از کل قرآن کریم")
    category, record = await topic_ayah(topic, chat_key)
    return format_ayah(record, f"🤲 آیهٔ مرتبط با «{category}»")
