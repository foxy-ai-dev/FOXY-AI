"""Local Persian FOXY joke bank.

The compressed data file stores 200 distinct joke ideas. Each idea has five
exact writing variants, matching the 1,000 entries supplied in the source pack.
Selection avoids repeating the same idea in a chat's recent jokes.
"""
from __future__ import annotations

import base64
import gzip
import json
import random
import re
import threading
import unicodedata
from collections import defaultdict, deque
from pathlib import Path

_DATA_PATH = Path(__file__).with_name("foxy_jokes_ideas.json.gz.b64")
_FALLBACK_JOKES = (
    "به کامپیوتر گفتم یه کم استراحت کن؛ گفت اول همه پنجره‌هام رو ببند! 😄",
    "چرا برنامه‌نویس‌ها طبیعت رو دوست دارن؟ چون پر از باگ‌های طبیعی‌ه! 🐞",
    "به وای‌فای گفتم چرا قهری؟ گفت رابطه‌مون بی‌سیمه، ولی تو هی قطعش می‌کنی! 😂",
    "فلش به هارد گفت: تو خیلی سنگینی؛ هارد گفت: تجربه‌هام زیاده! 💾",
    "ربات رفت دکتر؛ دکتر پرسید چی شده؟ گفت: احساس می‌کنم شارژم تموم شده! 🤖",
)

_CATEGORY_ALIASES = {
    "فاکسی و شیطنت": ("فاکسی", "روباه", "شیطنت"),
    "هوش مصنوعی": ("هوش مصنوعی", "ai"),
    "اینترنت و وای فای": ("اینترنت", "وای فای", "وایفای", "wifi", "وای فای"),
    "برنامه نویسی و باگ": ("برنامه نویسی", "برنامه‌نویسی", "کدنویسی", "باگ", "پایتون"),
    "چت و گروه": ("چت", "گروه", "گروهی"),
    "بازی و گیم": ("بازی", "گیم", "گیمینگ"),
    "مدرسه و درس": ("مدرسه", "درس", "امتحان"),
    "زندگی روزمره": ("زندگی", "روزمره"),
    "خواب و خوراک": ("خواب", "خوراک", "غذا"),
    "گجت و تکنولوژی": ("گجت", "تکنولوژی", "فناوری", "موبایل", "دستگاه"),
}
_RANDOM_CATEGORY_NAMES = {"", "همه", "همه دسته ها", "تصادفی", "رندوم", "random"}
_CATEGORY_LIST_NAMES = {"دسته ها", "دسته بندی", "دسته بندی ها", "فهرست دسته ها", "categories"}

_RECENT_BASE_IDS: dict[str, deque[str]] = defaultdict(lambda: deque(maxlen=10))
_LOCK = threading.Lock()


def _normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = (
        text.replace("ي", "ی")
        .replace("ى", "ی")
        .replace("ك", "ک")
        .replace("\u200c", " ")
        .replace("\u200f", "")
        .replace("\u0640", "")
    )
    text = re.sub(r"[^\w\s]+", " ", text)
    return " ".join(text.split())


def _load_ideas() -> tuple[list[str], list[dict[str, str]]]:
    try:
        encoded = _DATA_PATH.read_text(encoding="ascii").strip()
        packed = base64.b64decode(encoded, validate=True)
        decoded = gzip.decompress(packed).decode("utf-8")
        data = json.loads(decoded)
        categories = data["categories"]
        ideas = data["jokes"]
        if (
            len(ideas) != 200
            or len(categories) != 10
            or any(not item.get("base_id") or not item.get("category") or not item.get("text") for item in ideas)
        ):
            raise ValueError("Unexpected FOXY joke pack shape")
        return list(categories), list(ideas)
    except Exception:
        # Keep the bot's joke command available if a deployment is missing the data file.
        return [], []


_CATEGORIES, _IDEAS = _load_ideas()
_CATEGORY_LOOKUP: dict[str, str] = {}
for _category in _CATEGORIES:
    _CATEGORY_LOOKUP[_normalize(_category)] = _category
for _canonical, _aliases in _CATEGORY_ALIASES.items():
    if _canonical in _CATEGORIES:
        for _alias in _aliases:
            _CATEGORY_LOOKUP[_normalize(_alias)] = _canonical


def get_joke_categories() -> list[str]:
    """Return the ten source-pack categories in their original order."""
    return list(_CATEGORIES)


def get_joke_idea_count() -> int:
    """Return the number of distinct base joke ideas loaded from the pack."""
    return len(_IDEAS)


def get_joke_variant_count() -> int:
    """Return the number of selectable texts (five styles per base idea)."""
    return len(_IDEAS) * 5


def get_joke_categories_text() -> str:
    if not _CATEGORIES:
        return "فعلاً فهرست دسته‌های جوک در دسترس نیست."
    lines = ["🎭 دسته‌های جوک فاکسی:"]
    lines.extend(f"{index}. {category}" for index, category in enumerate(_CATEGORIES, 1))
    lines.append("")
    lines.append("نمونه: «جوک هوش مصنوعی» یا «شوخی برنامه‌نویسی»")
    return "\n".join(lines)


def _resolve_category(category: str | None) -> str | None:
    key = _normalize(category or "")
    if key in _CATEGORY_LIST_NAMES:
        return "__list__"
    if key in _RANDOM_CATEGORY_NAMES:
        return None
    return _CATEGORY_LOOKUP.get(key)


def _render_variant(text: str, variant: int) -> str:
    """Render one of the five exact styles used in the uploaded 1,000-entry pack."""
    if variant == 1:
        return "🦊 " + text
    if variant == 2:
        return "فاکسی می‌گه: " + text
    if variant == 3:
        return "خبر فوری از لونهٔ روباه: " + text
    if variant == 4:
        return "طبق تحقیقات غیررسمی فاکسی: " + text
    return "اعتراف امروز فاکسی: " + text + " 😂"


def get_joke(category: str | None = None, chat_id: str | int = "global") -> str:
    """Choose a random joke, optionally filtered by category, without recent idea repeats."""
    if not _IDEAS:
        return random.choice(_FALLBACK_JOKES)

    resolved = _resolve_category(category)
    if resolved == "__list__":
        return get_joke_categories_text()

    if category and _normalize(category) not in _RANDOM_CATEGORY_NAMES and resolved is None:
        return (
            f"دستهٔ «{category}» را پیدا نکردم.\n\n"
            + get_joke_categories_text()
        )

    choices = [item for item in _IDEAS if resolved is None or item["category"] == resolved]
    if not choices:
        return random.choice(_FALLBACK_JOKES)

    chat_key = str(chat_id or "global")
    with _LOCK:
        used = set(_RECENT_BASE_IDS[chat_key])
        available = [item for item in choices if item["base_id"] not in used]
        if not available:
            _RECENT_BASE_IDS[chat_key].clear()
            available = choices
        selected = random.choice(available)
        _RECENT_BASE_IDS[chat_key].append(selected["base_id"])

    return _render_variant(selected["text"], random.randint(1, 5))
