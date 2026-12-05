"""Safe daily challenge game shared by FOXY's messaging adapters."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timezone

from storage import (
    add_challenge_score,
    get_challenge_leaderboard,
    get_existing_challenge_round,
    get_or_create_challenge_round,
    mark_challenge_solved,
)

_CHALLENGES = [
    {
        "id": "hole",
        "question": "آن چیست که هرچه بیشتر از آن برداری، بزرگ‌تر می‌شود؟",
        "answers": {"چاله", "گودال", "حفره"},
        "hint": "به زمین مربوط است و می‌توانی داخلش را بکنی.",
    },
    {
        "id": "months",
        "question": "کدام ماه سال ۲۸ روز دارد؟",
        "answers": {"همه ماه ها", "همه ماهها", "تمام ماه ها", "تمام ماهها", "همه"},
        "hint": "به تعداد روزهای ماه‌های دیگر هم دقت کن.",
    },
    {
        "id": "name",
        "question": "چه چیزی مال توست، اما دیگران بیشتر از خودت از آن استفاده می‌کنند؟",
        "answers": {"نام", "اسم", "نامت", "اسمت"},
        "hint": "دیگران برای صدا زدنت از آن استفاده می‌کنند.",
    },
    {
        "id": "sponge",
        "question": "چه چیزی پر از سوراخ است، اما می‌تواند آب را نگه دارد؟",
        "answers": {"اسفنج"},
        "hint": "معمولاً برای شستن ظرف‌ها هم استفاده می‌شود.",
    },
    {
        "id": "overtake",
        "question": "در یک مسابقه از نفر دوم سبقت می‌گیری؛ حالا نفر چندم هستی؟",
        "answers": {"دوم", "نفر دوم"},
        "hint": "جای نفر دوم را می‌گیری، نه نفر اول را.",
    },
    {
        "id": "keyboard",
        "question": "چه چیزی کلیدهای زیادی دارد، اما هیچ قفلی را باز نمی‌کند؟",
        "answers": {"صفحه کلید", "کیبورد"},
        "hint": "برای تایپ‌کردن از آن استفاده می‌کنی.",
    },
    {
        "id": "eggs",
        "question": "اگر پختن یک تخم‌مرغ ۴ دقیقه طول بکشد، پختن ۳ تخم‌مرغ در یک قابلمه چند دقیقه طول می‌کشد؟",
        "answers": {"۴ دقیقه", "4 دقیقه", "چهار دقیقه", "۴", "4", "چهار"},
        "hint": "فرض کن هر سه تخم‌مرغ هم‌زمان داخل قابلمه باشند.",
    },
    {
        "id": "map",
        "question": "چه چیزی شهر و خیابان دارد، اما خانه و ماشین واقعی ندارد؟",
        "answers": {"نقشه", "یک نقشه"},
        "hint": "می‌توانی آن را روی کاغذ یا گوشی ببینی.",
    },
    {
        "id": "shadow",
        "question": "چه چیزی همیشه همراه تو حرکت می‌کند، اما در تاریکی ناپدید می‌شود؟",
        "answers": {"سایه", "سایه ام", "سایه‌ام"},
        "hint": "وقتی نور باشد، روی زمین یا دیوار دیده می‌شود.",
    },
    {
        "id": "clock",
        "question": "چه چیزی صورت و عقربه دارد، اما چشم و دست ندارد؟",
        "answers": {"ساعت"},
        "hint": "زمان را نشان می‌دهد.",
    },
]

_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")


def _normalise_answer(value: str) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    value = value.translate(_PERSIAN_DIGITS).replace("ي", "ی").replace("ك", "ک")
    value = value.replace("ۀ", "ه").replace("ة", "ه").replace("ؤ", "و")
    value = value.replace("\u200c", "").replace("\u200f", "").replace("\u0640", "")
    return re.sub(r"[^a-z0-9\u0600-\u06ff]+", "", value)


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _challenge_for_chat(chat_id: str, today: str) -> dict:
    digest = hashlib.sha256(f"{chat_id}:{today}".encode("utf-8")).digest()
    selected = _CHALLENGES[int.from_bytes(digest[:4], "big") % len(_CHALLENGES)]
    return get_or_create_challenge_round(str(chat_id), today, selected["id"])


def _by_id(challenge_id: str) -> dict:
    return next((item for item in _CHALLENGES if item["id"] == challenge_id), _CHALLENGES[0])


def _leaderboard(chat_id: str) -> str:
    rows = get_challenge_leaderboard(str(chat_id), 10)
    if not rows:
        return "🏆 هنوز امتیازی ثبت نشده است. اولین نفری باش که چالش را حل می‌کند!"
    lines = ["🏆 جدول امتیاز چالش‌های این گفتگو"]
    for index, row in enumerate(rows, 1):
        lines.append(f"{index}. {row['display_name']} — {row['points']} امتیاز")
    return "\n".join(lines)



def has_pending_challenge(chat_id: str) -> bool:
    """True only when this chat explicitly started today's challenge and it is unsolved."""
    state = get_existing_challenge_round(str(chat_id), _today())
    return bool(state and not state.get("solved_by"))


def handle_challenge_answer(chat_id: str, user_id: str | int, display_name: str, answer: str) -> str:
    """Submit a plain-text answer after a challenge has been started."""
    return handle_challenge(chat_id, user_id, display_name, answer)



def handle_challenge(chat_id: str, user_id: str | int, display_name: str, args: str = "") -> str:
    """Return a Persian response for /challenge and its Persian text alias."""
    today = _today()
    round_state = _challenge_for_chat(str(chat_id), today)
    challenge = _by_id(str(round_state["challenge_id"]))
    raw = (args or "").strip()
    folded = raw.casefold()

    if folded in {"رتبه", "جدول", "امتیازها", "امتیاز", "leaderboard", "score"}:
        return _leaderboard(chat_id)
    if folded in {"راهنما", "help", "?"}:
        return (
            "🧩 راهنمای چالش FOXY\n"
            "/challenge — نمایش چالش امروز\n"
            "/challenge جواب پاسخ — ثبت پاسخ\n"
            "/challenge راهنما — دریافت راهنمایی\n"
            "/challenge رتبه — جدول امتیازها\n\n"
            "هر روز یک معما برای هر گفتگو؛ پاسخ درست، یک امتیاز دارد. پاسخ اشتباه امتیاز کم نمی‌کند."
        )
    if folded in {"شروع", "امروز", "روز", "start"} or not raw:
        if round_state.get("solved_by"):
            return (
                "✅ چالش امروز قبلاً حل شده است.\n"
                f"حل‌کننده: {round_state.get('solved_name') or 'یکی از اعضا'}\n"
                "برای دیدن امتیازها: /challenge رتبه"
            )
        return (
            "🧩 چالش امروز FOXY\n\n"
            f"{challenge['question']}\n\n"
            "پاسخ را این‌طور بفرست: /challenge جواب پاسخ شما\n"
            "برای راهنمایی: /challenge راهنما\n"
            "برای جدول امتیازها: /challenge رتبه\n\n"
            "🏅 اولین پاسخ درست در هر گفتگو ۱ امتیاز می‌گیرد."
        )

    if folded in {"راهنمایی", "hint"}:
        if round_state.get("solved_by"):
            return "چالش امروز حل شده است؛ چالش تازه فردا می‌آید."
        return "💡 راهنمایی: " + challenge["hint"]

    answer = raw
    for prefix in ("جواب", "پاسخ", "answer"):
        if folded == prefix:
            return "پاسخت را هم بنویس؛ مثال: /challenge جواب چاله"
        if folded.startswith(prefix + " ") or folded.startswith(prefix + ":"):
            answer = raw[len(prefix):].lstrip(" :：")
            break

    if round_state.get("solved_by"):
        return (
            "این چالش قبلاً حل شده است. ✅\n"
            f"حل‌کننده: {round_state.get('solved_name') or 'یکی از اعضا'}\n"
            "برای دیدن جدول امتیازها /challenge رتبه را بفرست."
        )

    accepted = {_normalise_answer(item) for item in challenge["answers"]}
    if _normalise_answer(answer) not in accepted:
        return "❌ این پاسخ درست نیست؛ دوباره تلاش کن یا /challenge راهنما را بفرست. امتیازی کم نمی‌شود."

    name = (display_name or str(user_id))[:80]
    if mark_challenge_solved(str(chat_id), today, str(user_id), name):
        add_challenge_score(str(chat_id), str(user_id), name, 1)
        return (
            f"🎉 آفرین {name}! پاسخ درست بود و ۱ امتیاز گرفتی.\n"
            "برای دیدن جدول: /challenge رتبه"
        )
    return "این چالش همین الان توسط یکی دیگر حل شد. برای جدول امتیازها /challenge رتبه را بفرست."
