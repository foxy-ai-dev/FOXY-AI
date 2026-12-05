"""Original, non-gambling mini-game content shared by FOXY adapters."""

import random

QUESTIONS = (
    {
        "question": "🧠 دنباله را کامل کن: ۲، ۴، ۸، ۱۶، ؟",
        "options": ("۲۰", "۲۴", "۳۲", "۳۶"),
        "answer": 2,
        "explanation": "هر عدد دو برابر قبلی است؛ پاسخ ۳۲ است.",
    },
    {
        "question": "🦊 چه چیزی هرچه بیشتر از آن برداری، بزرگ‌تر می‌شود؟",
        "options": ("سوراخ", "جعبه", "سایه", "کتاب"),
        "answer": 0,
        "explanation": "هرچه از یک سوراخ خاک برداری، بزرگ‌تر می‌شود.",
    },
    {
        "question": "🏁 در مسابقه از نفر دوم سبقت می‌گیری. حالا چندمی؟",
        "options": ("اول", "دوم", "سوم", "چهارم"),
        "answer": 1,
        "explanation": "جای نفر دوم را می‌گیری؛ پس دوم هستی.",
    },
    {
        "question": "📅 کدام ماه حداقل ۲۸ روز دارد؟",
        "options": ("فقط فوریه", "فقط فروردین", "همهٔ ماه‌ها", "هیچ‌کدام"),
        "answer": 2,
        "explanation": "همهٔ ماه‌ها دست‌کم ۲۸ روز دارند.",
    },
    {
        "question": "🎹 چه چیزی کلیدهای زیادی دارد، اما هیچ دری را باز نمی‌کند؟",
        "options": ("قفل", "پیانو", "در", "نقشه"),
        "answer": 1,
        "explanation": "پیانو کلیدهای موسیقی دارد، نه کلید در!",
    },
    {
        "question": "🔍 اگر ۳ سیب داشته باشی و ۲ سیب را برداری، چند سیب داری؟",
        "options": ("۱", "۲", "۳", "۵"),
        "answer": 1,
        "explanation": "دو سیبی که برداشته‌ای، پیش خودت هستند.",
    },
)


def new_game() -> dict:
    """Create a fresh three-question round for one player."""
    return {
        "questions": random.sample(QUESTIONS, k=3),
        "round": 0,
        "score": 0,
    }
