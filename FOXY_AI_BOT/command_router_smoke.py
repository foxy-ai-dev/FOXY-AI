"""Fast smoke checks for Persian, no-slash command routing."""
from persian_commands import resolve_persian_command

CASES = {
    "راهنما": ("/help", ""),
    "جستجو اخبار فناوری": ("/search", "اخبار فناوری"),
    "پژوهش هوش مصنوعی": ("/research", "هوش مصنوعی"),
    "پرسش از فاکسی چرا آسمان آبی است؟": ("/ask", "چرا آسمان آبی است؟"),
    "ذخیره یادداشت من بازی‌سازی را دوست دارم": ("/remember", "من بازی‌سازی را دوست دارم"),
    "چالش راهنما": ("/challenge", "راهنما"),
    "چالش رتبه": ("/challenge", "رتبه"),
    "ضدلینک روشن": ("/antilink", "on"),
    "ضد اسپم خاموش": ("/antispam", "off"),
    "فیلتر واژه اضافه تبلیغ": ("/badwords", "add تبلیغ"),
    "نظرسنجی برنامه هفته | جمعه | شنبه": ("/poll", "برنامه هفته | جمعه | شنبه"),
    "رأی ۲": ("/vote", "۲"),
    "نتیجه نظرسنجی": ("/pollresults", ""),
    "آمار گروه": ("/groupstats", ""),
    "پروفایل": ("/profile", ""),
    "پیشنهاد قابلیت بهبود سرعت پاسخ": ("/idea", "بهبود سرعت پاسخ"),
}

for phrase, expected in CASES.items():
    actual = resolve_persian_command(phrase)
    assert actual == expected, f"{phrase!r}: expected {expected!r}, got {actual!r}"

# Matching is anchored to the beginning: ordinary conversation must not be
# swallowed merely because it contains a command word later in the sentence.
assert resolve_persian_command("فاکسی") is None
assert resolve_persian_command("فاکسی جان") is None

for phrase in (
    "لطفاً درباره جستجو و پژوهش توضیح بده",
    "امروز در گروه درباره ضدلینک صحبت کردیم",
    "",
):
    assert resolve_persian_command(phrase) is None, phrase

print(f"Persian no-slash command router: {len(CASES)} aliases and non-command fallbacks passed")
