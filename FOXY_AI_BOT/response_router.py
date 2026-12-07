"""Route greetings locally and send AI requests only after the explicit FOXY trigger."""
from __future__ import annotations

import random
import re
import unicodedata

_READY_RESPONSES = {
    "greeting": (
        "سلام! 🦊 من FOXY AI هستم. برای سؤال‌های ساده همین‌جا گپ می‌زنیم؛ برای سؤال‌های تخصصی و جست‌وجو بنویس «فاکسی هوش مصنوعی» و سپس سؤالت را بفرست.",
        "درود! 🦊 من فاکسی‌ام. برای گفت‌وگوی سریع آماده‌ام؛ برای تحلیل و جست‌وجوی هوشمند، عبارت «فاکسی هوش مصنوعی» را بفرست.",
    ),
    "wellbeing": (
        "خوبم، ممنون که پرسیدی! 🦊 تو چطوری؟",
        "همه‌چی روبه‌راهه! تو خوبی؟ 😄",
    ),
    "thanks": (
        "قابلی نداشت! 🦊",
        "خواهش می‌کنم، خوشحالم که کمک کردم 😄",
        "خواهش می‌کنم! هر وقت به کمک نیاز داشتی صدام کن 🦊",
    ),
    "goodbye": (
        "شب خوش! استراحت خوبی داشته باشی 🦊",
        "خداحافظ! روز خوبی داشته باشی 😄",
    ),
    "identity": (
        "من FOXY AI هستم؛ دستیار هوشمندی که می‌تونه گفت‌وگو کنه، به سؤال‌ها جواب بده و بعضی کارهای گروه رو انجام بده. 🦊",
        "من فاکسی هستم؛ دستیار هوشمندی ساخته‌شده توسط Nevrox Studio و Mr Foxy. 🦊 سایت سازنده: https://nevroxstudio.ir/",
        "سازنده من Nevrox Studio است و Mr Foxy از سازندگان من محسوب می‌شود. 🦊",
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
    "ai_off": (
        "🌙 حالت هوش مصنوعی برای این گفت‌وگو خاموش شد. هر وقت خواستی دوباره «فاکسی هوش مصنوعی» را بفرست. 🦊",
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
        "خداحافظ", "فعلا", "فعلاً", "بای", "خدانگهدار", "شب بخیر",
        "من رفتم", "من دیگه رفتم", "من باید برم", "فعلا خداحافظ",
        "خداحافظ فاکسی", "شب خوش", "روز خوش", "تا بعد", "میبینمت",
    },
    "identity": {
        "فاکسی", "فاکسی جان", "foxy", "foxy ai",
        "تو کی هستی", "تو چی هستی", "اسمت چیه", "اسم تو چیه",
        "فاکسی کیه", "کیه", "خودتو معرفی کن",
        "فاکسی سازنده ات کیه", "سازنده ات کیه", "سازنده تو کیه",
        "سازنده فاکسی کیه", "فاکسی رو کی ساخته", "چه کسی تو رو ساخته",
        "چه کسی فاکسی رو ساخته", "توسعه دهنده ات کیه", "توسعه دهنده تو کیه",
        "سازنده هوش مصنوعی فاکسی کیه", "سازندگان تو کیا هستن",
        "چه کسی تو را ساخته", "چه کسی شما را ساخته", "تو را چه کسی ساخته",
        "فاکسی را چه کسی ساخته", "چه کسی تو رو ساخته",
    },
    "capabilities": {
        "چه کارهایی بلدی", "چه کارایی بلدی", "چه قابلیت هایی داری", "چه قابلیتهایی داری",
        "قابلیت هات چیه", "چه کمکی می کنی", "چه کمکی میکنی",
        "چیکار میکنی", "چه کار میکنی",
    },
    "apology": {
        "ببخشید", "معذرت", "معذرت میخوام", "ببخشید فاکسی",
    },
    "ai_off": {
        "هوش مصنوعی خاموش شو", "خاموش شو", "حالت عادی",
        "غیرفعال کن", "غیر فعال کن", "خروج از حالت هوش مصنوعی",
        "فاکسی هوش مصنوعی خاموش شو",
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
    value = re.sub(r"[\u200c\u200d\u200e\u200f]", " ", value)
    value = value.casefold()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    value = " ".join(value.split())
    if value in {"فاکسی", "فاکسی جان", "foxy", "foxy ai"}:
        return "فاکسی"
    # «فاکسی سلام» and «فاکسی جان، سلام» are the same intent as «سلام».
    value = re.sub(r"^(?:فاکسی(?:\s+جان)?|@?foxy)\s*", "", value)
    return " ".join(value.split())


def route_message(text: str) -> tuple[str, str | None]:
    """Return a prepared reply for small talk; ignore untriggered substantive messages."""
    normalized = _normalize(text)
    if not normalized:
        return "ignore", None

    for category, aliases in _ALIASES.items():
        if normalized in aliases:
            return "ready", random.choice(_READY_RESPONSES.get(category, ("سلام! 🦊",)))

    if re.fullmatch(r"(?:خ{2,}|ه{3,}|هه+)", normalized):
        return "ready", random.choice(_READY_RESPONSES["laughter"])

    # These are usually acknowledgements, not requests; replying to them can
    # create endless bot/user response loops in busy group chats.
    if normalized in {"باشه", "اوکی", "اوکیه", "آره", "اره", "نه", "خوبه", "👍"}:
        return "ignore", None

    if len(normalized) <= 1 or re.fullmatch(r"\d+", normalized):
        return "ignore", None

    return "ignore", None


def should_auto_answer(text: str) -> bool:
    """Return whether a normal message is substantial enough for an AI reply."""
    normalized = _normalize(text)
    if not normalized:
        return False
    if normalized in {
        "باشه", "اوکی", "اوکیه", "آره", "اره", "نه", "خوبه",
        "چشم", "متوجه شدم", "ممنون", "مرسی",
    }:
        return False
    if len(normalized) <= 1 or re.fullmatch(r"\d+", normalized):
        return False
    return True


def extract_ai_prompt(text: str) -> str | None:
    """Return a question after «فاکسی هوش مصنوعی», or None when not triggered."""
    original = str(text or "")
    lookup = original.translate(str.maketrans({
        "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
        "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی", "ـ": "",
    })).replace("\u200c", " ").casefold()
    pattern = re.compile(
        r"^\s*فاکسی(?:\s+جان)?[\s،,:؛.!؟-]*هوش[\s]+مصنوعی"
        r"(?=$|[\s:،؛.!؟-])(?:[\s:،؛.!؟-]+)?",
        re.IGNORECASE,
    )
    match = pattern.match(lookup)
    if not match:
        return None
    return original[match.end():].lstrip(" \t\r\n،,:؛.!؟-").strip()


def process_ai_activation(text: str, platform: str, chat_id: str, user_id: str | int) -> tuple[str, str | None]:
    """Arm AI, run an explicit request, or persistently disable auto-replies."""
    from storage import (
        consume_pending_ai, disable_ai_mode, is_ai_disabled, set_pending_ai,
    )

    normalized = _normalize(text)
    raw_normalized = unicodedata.normalize("NFKC", str(text or "")).translate(
        str.maketrans({
            "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
            "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی", "ـ": "",
        })
    )
    raw_normalized = re.sub(r"[\u200c\u200d\u200e\u200f]", " ", raw_normalized)
    raw_normalized = re.sub(r"[^\w\s]", " ", raw_normalized, flags=re.UNICODE)
    raw_normalized = " ".join(raw_normalized.casefold().split())

    off_phrases = {
        "هوش مصنوعی خاموش", "هوش مصنوعی خاموش شو",
        "هوش مصنوعی خاموش کن", "هوش مصنوعی رو خاموش کن",
        "هوش مصنوعی را خاموش کن", "خروج از حالت هوش مصنوعی",
        "حالت عادی", "غیرفعال شو", "غیرفعال کن", "غیر فعال کن",
        "خاموش کن", "خاموشش کن", "خاموش شو",
    }
    raw_off_phrases = {
        "فاکسی خاموش", "فاکسی خاموش شو", "فاکسی خاموش کن",
        "فاکسی جان خاموش", "فاکسی جان خاموش شو",
        "فاکسی هوش مصنوعی خاموش", "فاکسی هوش مصنوعی خاموش شو",
        "فاکسی هوش مصنوعی خاموش کن", "فاکسی جان هوش مصنوعی خاموش",
    }
    if normalized in off_phrases or raw_normalized in raw_off_phrases:
        disable_ai_mode(platform, chat_id, user_id)
        return "disabled", None

    on_phrases = {
        "هوش مصنوعی روشن", "هوش مصنوعی روشن شو",
        "حالت هوش مصنوعی روشن", "فعال سازی هوش مصنوعی",
        "فعال سازی حالت هوش مصنوعی", "فعال کن", "روشن شو",
    }
    if normalized in on_phrases:
        set_pending_ai(platform, chat_id, user_id, ttl_seconds=300)
        return "armed", None

    prompt = extract_ai_prompt(text)
    if prompt is not None:
        prompt_mode = _normalize(prompt)
        if prompt_mode in {"روشن", "روشن شو", "فعال", "فعال شو", "فعال کن", "حالت هوش مصنوعی"}:
            set_pending_ai(platform, chat_id, user_id, ttl_seconds=300)
            return "armed", None
        if prompt_mode in {
            "خاموش", "خاموش شو", "خاموش کن", "غیرفعال",
            "غیرفعال کن", "غیر فعال کن", "حالت عادی",
        }:
            disable_ai_mode(platform, chat_id, user_id)
            return "disabled", None
        if prompt.strip():
            # Explicitly addressing FOXY with an AI question is an opt-in.
            set_pending_ai(platform, chat_id, user_id, ttl_seconds=300)
            return "run", prompt.strip()
        set_pending_ai(platform, chat_id, user_id, ttl_seconds=300)
        return "armed", None

    if is_ai_disabled(platform, chat_id, user_id):
        return "blocked", None

    if consume_pending_ai(platform, chat_id, user_id):
        follow_up = str(text or "").strip()
        if follow_up:
            return "run", follow_up
    return "none", None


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
