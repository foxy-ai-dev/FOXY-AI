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


# Group games (one active round per chat). These are lightweight, non-gambling games.
_GROUP_GAMES: dict[str, dict] = {}

_GROUP_WORDS = (
    ("کتابخانه", "جایی که کتاب‌ها را می‌توان خواند یا امانت گرفت"),
    ("باران", "از ابرها می‌بارد و زمین را خیس می‌کند"),
    ("پنجره", "از آن نور و هوا وارد اتاق می‌شود"),
    ("رایانه", "برای کار، یادگیری و بازی از آن استفاده می‌کنیم"),
    ("دوچرخه", "وسیله‌ای دوچرخ که با رکاب حرکت می‌کند"),
    ("باغچه", "جایی کوچک برای پرورش گل و گیاه"),
)


def _fa_digits(value: str) -> str:
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return str(value or "").translate(table)


def _fa_answer(value: str) -> str:
    import re
    import unicodedata

    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = text.replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    text = re.sub(r"[\s،,:؛.!؟]+", " ", text)
    return text.strip()


def start_group_number_game(chat_id: str) -> str:
    """Start a shared group guessing round."""
    target = random.randint(1, 30)
    _GROUP_GAMES[str(chat_id)] = {"type": "number", "target": target, "tries": 0}
    return (
        "🔢 بازی حدس عدد شروع شد!\n"
        "من یک عدد بین ۱ تا ۳۰ انتخاب کردم. عددت را بفرست تا راهنمایی‌ات کنم."
    )


def start_group_word_game(chat_id: str) -> str:
    """Start a shared group word puzzle."""
    word, clue = random.choice(_GROUP_WORDS)
    letters = list(word.replace(" ", ""))
    shuffled = letters[:]
    for _ in range(5):
        random.shuffle(shuffled)
        if shuffled != letters:
            break
    _GROUP_GAMES[str(chat_id)] = {
        "type": "word",
        "answer": _fa_answer(word),
        "scrambled": " ".join(shuffled),
    }
    return (
        "🔤 بازی کلمهٔ به‌هم‌ریخته شروع شد!\n"
        f"راهنما: {clue}\n"
        f"حروف به‌هم‌ریخته: «{' '.join(shuffled)}»\n"
        "کلمهٔ درست را در گروه بفرست."
    )


def answer_group_game(
    chat_id: str,
    user_id: str | int,
    display_name: str,
    text: str,
) -> str | None:
    """Check a natural group answer; return None if this message is not a game attempt."""
    import re

    game = _GROUP_GAMES.get(str(chat_id))
    if not game:
        return None

    if game.get("type") == "number":
        digits = _fa_digits(text).strip()
        if not re.fullmatch(r"\d{1,2}", digits):
            return None
        guess = int(digits)
        if not 1 <= guess <= 30:
            return "عدد باید بین ۱ تا ۳۰ باشد."
        game["tries"] = int(game.get("tries", 0)) + 1
        target = int(game["target"])
        if guess == target:
            _GROUP_GAMES.pop(str(chat_id), None)
            return f"🏆 آفرین {display_name}! عدد درست {target} بود. در {game['tries']} تلاش پیدا شد!"
        return "⬆️ بزرگ‌تره! یک عدد بالاتر امتحان کن." if guess < target else "⬇️ کوچک‌تره! یک عدد پایین‌تر امتحان کن."

    if game.get("type") == "word":
        answer = _fa_answer(text)
        if not answer or len(answer) > 40:
            return None
        if answer == game.get("answer"):
            _GROUP_GAMES.pop(str(chat_id), None)
            return f"🏆 درست حدس زدی {display_name}! کلمهٔ درست «{answer}» بود."
    return None


def has_active_group_game(chat_id: str) -> bool:
    return str(chat_id) in _GROUP_GAMES
