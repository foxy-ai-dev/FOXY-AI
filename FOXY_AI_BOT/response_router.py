"""Fast local routing for common chat messages.

The router deliberately uses lightweight rules instead of calling an LLM to
decide whether an LLM is needed. This keeps small-talk replies near-instant
and reserves model calls for messages that need actual reasoning.
"""
from __future__ import annotations

import random
import re
import unicodedata

_READY_RESPONSES = {
    "greeting": (
        "سلام! 🦊 من FOXY AI هستم. برای شروع لازم نیست دستوری بزنی؛ هر سؤال یا درخواستی داری همین‌جا بنویس. می‌تونم گفت‌وگو کنم، جست‌وجو انجام بدم، شوخی و بازی اجرا کنم و به پرسش‌هات جواب بدم. برای راهنما بنویس «راهنما».",
        "درود! 🦊 من فاکسی‌ام. از همین پیام می‌تونی هر چیزی بپرسی؛ به دستور خاصی نیازی نیست. برای دیدن قابلیت‌ها بنویس «راهنما».",
    ),
    "wellbeing": (
        "خوبم و آماده‌ام کمک کنم 🦊 تو چطوری؟",
        "همه‌چی روبه‌راهه! تو خوبی؟ 😄",
    ),
    "thanks": (
        "قابلی نداشت! 🦊",
        "خواهش می‌کنم، خوشحالم که کمک کردم 😄",
        "هر وقت کمکی خواستی، من هستم! 🦊",
    ),
    "goodbye": (
        "فعلاً! هر وقت کاری داشتی، من اینجام 🦊",
        "خداحافظ! روز خوبی داشته باشی 😄",
    ),
    "identity": (
        "من FOXY AI هستم؛ دستیار هوشمندی که می‌تونه گفت‌وگو کنه، به سؤال‌ها جواب بده و بعضی کارهای گروه رو انجام بده. 🦊",
    ),
    "capabilities": (
        "می‌تونم به سؤال‌ها جواب بدم، گفت‌وگو کنم، بازی‌های گروهی اجرا کنم و در حد دسترسی‌های ربات به مدیریت گروه کمک کنم. سؤال‌های پیچیده رو هم برای تحلیل به هوش مصنوعی می‌فرستم. 🦊",
    ),
    "laughter": (
        "😄 خوشحالم که خندیدی!",
        "😂",
    ),
    "apology": (
        "اشکالی نداره! 😊",
        "مهم نیست، بگو چطور کمکت کنم. 🦊",
    ),
}

_ALIASES = {
    "greeting": {
        "سلام", "سلام فاکسی", "سلام فاکسی جان", "درود", "درود بر شما",
        "درود فاکسی", "hi", "hello", "hey", "صبح بخیر", "صبح بخیر فاکسی",
        "عصر بخیر", "عصر بخیر فاکسی", "شب بخیر", "وقت بخیر",
    },
    "wellbeing": {
        "خوبی", "خوبی فاکسی", "فاکسی خوبی", "چطوری", "چطوری فاکسی",
        "حالت چطوره", "حالت چطوره فاکسی", "چه خبر", "چه خبرا", "چخبر",
        "اوضاع چطوره",
    },
    "thanks": {
        "مرسی", "مرسی فاکسی", "ممنون", "ممنونم", "خیلی ممنون",
        "متشکرم", "تشکر", "دستت درد نکنه", "دمت گرم",
    },
    "goodbye": {
        "خداحافظ", "فعلا", "فعلاً", "بای", "خدانگهدار",
    },
    "identity": {
        "تو کی هستی", "تو چی هستی", "اسمت چیه", "اسم تو چیه",
        "فاکسی کیه", "کیه", "خودتو معرفی کن",
    },
    "capabilities": {
        "چه کارهایی بلدی", "چه کارایی بلدی", "چه قابلیت هایی داری", "چه قابلیتهایی داری",
        "قابلیت هات چیه", "چه کمکی می کنی", "چه کمکی میکنی",
        "چیکار میکنی", "چه کار میکنی",
    },
    "apology": {
        "ببخشید", "معذرت", "معذرت میخوام", "ببخشید فاکسی",
    },
}

def _normalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).translate(
        str.maketrans({
            "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
            "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی", "ـ": "",
        })
    )
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    value = re.sub(r"[\u200c\u200d\u200e\u200f]", "", value)
    value = value.casefold()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    value = " ".join(value.split())
    # «فاکسی سلام» and «فاکسی جان، سلام» are the same intent as «سلام».
    value = re.sub(r"^(?:فاکسی(?:\s+جان)?|@?foxy)\s*", "", value)
    return " ".join(value.split())


def route_message(text: str) -> tuple[str, str | None]:
    """Return ('ready', reply), ('think', None), or ('ignore', None).

    Only predictable small talk gets a prepared answer. Real questions and
    requests are left to the AI. Empty, emoji-only and tiny noise messages are
    ignored to avoid flooding groups with unnecessary bot replies.
    """
    normalized = _normalize(text)
    if not normalized:
        return "ignore", None

    for category, aliases in _ALIASES.items():
        if normalized in aliases:
            return "ready", random.choice(_READY_RESPONSES[category])

    if re.fullmatch(r"(?:خ{2,}|ه{3,}|هه+)", normalized):
        return "ready", random.choice(_READY_RESPONSES["laughter"])

    # These are usually acknowledgements, not requests; replying to them can
    # create endless bot/user response loops in busy group chats.
    if normalized in {"باشه", "اوکی", "اوکیه", "آره", "اره", "نه", "خوبه", "👍"}:
        return "ignore", None

    if len(normalized) <= 1 or re.fullmatch(r"\d+", normalized):
        return "ignore", None

    return "think", None

def extract_wake_prompt(
    text: str,
    *,
    mention_names: tuple[str, ...] | list[str] = (),
    replied_to_bot: bool = False,
) -> str | None:
    """Return original user text minus FOXY's name, preserving the user's wording."""
    original = str(text or "")
    # Translation/casefold are one-codepoint transforms for the characters used
    # here, so match offsets remain applicable to the original message.
    lookup = original.translate(str.maketrans({
        "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
        "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی", "ـ": "",
    })).casefold()

    patterns = [
        re.compile(r"(?<![\w])فاکسی(?:\s+جان)?(?![\w])", re.IGNORECASE),
        re.compile(r"(?<![a-z0-9_])foxy(?:\s+ai)?(?![a-z0-9_])", re.IGNORECASE),
    ]
    for raw_name in mention_names:
        name = str(raw_name or "").strip().lstrip("@")
        if not name:
            continue
        patterns.append(
            re.compile(r"(?<![\w])@?" + re.escape(name) + r"(?![\w])", re.IGNORECASE)
        )

    matches = []
    for pattern in patterns:
        match = pattern.search(lookup)
        if match:
            matches.append(match)
    if matches:
        selected = min(matches, key=lambda item: item.start())
        prompt = (original[:selected.start()] + " " + original[selected.end():]).strip()
        prompt = re.sub(r"\s+([،,:؛.!؟])", r"\1", prompt)
        prompt = re.sub(r"([،,:؛.!؟])\s*([،,:؛.!؟])", r"\1", prompt)
        prompt = re.sub(r"\s+", " ", prompt)
        return prompt.lstrip(" \t\r\n،,:؛.!؟-").rstrip()

    if replied_to_bot:
        return re.sub(r"\s+", " ", original).strip()
    return None




    The wake word can appear anywhere in the message. None means it was not
    addressed; an empty string means FOXY was called by name without a question.
    """
    source = unicodedata.normalize("NFKC", str(text or "")).translate(
        str.maketrans({
            "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
            "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی", "ـ": "",
        })
    )
    source = re.sub(r"[\u064b-\u065f\u0670]", "", source)
    source = re.sub(r"[\u200c\u200d\u200e\u200f]", "", source)
    source = source.casefold()

    patterns = [
        re.compile(r"(?<![\w])فاکسی(?:\s+جان)?(?![\w])", re.IGNORECASE),
        re.compile(r"(?<![a-z0-9_])foxy(?:\s+ai)?(?![a-z0-9_])", re.IGNORECASE),
    ]
    for raw_name in mention_names:
        name = str(raw_name or "").strip().lstrip("@")
        if not name:
            continue
        patterns.append(
            re.compile(r"(?<![\w])@?" + re.escape(name) + r"(?![\w])", re.IGNORECASE)
        )

    matches = []
    for pattern in patterns:
        match = pattern.search(source)
        if match:
            matches.append(match)
    if matches:
        selected = min(matches, key=lambda item: item.start())
        prompt = (source[:selected.start()] + " " + source[selected.end():]).strip()
        prompt = re.sub(r"\s+([،,:؛.!؟])", r"\1", prompt)
        prompt = re.sub(r"([،,:؛.!؟])\s*([،,:؛.!؟])", r"\1", prompt)
        prompt = re.sub(r"\s+", " ", prompt)
        return prompt.lstrip(" \t\r\n،,:؛.!؟-").rstrip()

    if replied_to_bot:
        return re.sub(r"\s+", " ", source).strip()
    return None

