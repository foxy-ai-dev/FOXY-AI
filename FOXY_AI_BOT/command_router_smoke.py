"""Fast smoke checks for Persian, no-slash command routing."""
from persian_commands import resolve_persian_command
from entertainment_features import get_entertainment_reply

CASES = {
    "راهنما": ("/help", ""),
    "فهرست دستورات مدیریت گروه": ("/admin", ""),
    "لیست دستورات مدیریت گروه": ("/admin", ""),
    "دستورات مدیریت گروه": ("/admin", ""),
    "لیست دستورات گروه": ("/admin", ""),
    "فهرست مدیریت گروه": ("/admin", ""),
    "مدیریت گروه": ("/admin", ""),
    "هوش مصنوعی روشن": ("/aimode", "on"),
    "هوش مصنوعی خاموش": ("/aimode", "off"),
    "فاکسی هوش مصنوعی روشن": ("/aimode", "on"),
    "فاکسی هوش مصنوعی خاموش": ("/aimode", "off"),
    "فاکسی خاموش": ("/aimode", "off"),
    "حالت کنونی": ("/writerstyle", "status"),
    "حالت مودب": ("/writerstyle", "polite"),
    "حالت خودمانی": ("/writerstyle", "casual"),
    "حالت کم‌حرف": ("/writerstyle", "brief"),
    "حالت پرحرف": ("/writerstyle", "verbose"),
    "حالت شوخ": ("/writerstyle", "fun"),
    "حالت خاموش": ("/writerstyle", "default"),
    "چیستان": ("/riddle", ""),
    "دعا": ("/dua", ""),
    "انگیزشی": ("/motivation", ""),
    "خاطره": ("/memory", ""),
    "پ ن پ": ("/pnp", ""),
    "تکست": ("/text", ""),
    "خطبه": ("/sermon", ""),
    "حالت یادگیری روشن": ("/learning", "on"),
    "حالت یادگیری خاموش": ("/learning", "off"),
    "وضعیت یادگیری": ("/learning", "status"),
    "جستجو اخبار فناوری": ("/search", "اخبار فناوری"),
    "جست‌وجو اخبار فناوری": ("/search", "اخبار فناوری"),
    "جست و جو اخبار فناوری": ("/search", "اخبار فناوری"),
    "جستجو: اخبار فناوری": ("/search", "اخبار فناوری"),
    "از فاکسی بپرس چرا آسمان آبی است؟": ("/ask", "چرا آسمان آبی است؟"),
    "دستورات": ("/help", ""),
    "وضعیت ربات": ("/status", ""),
    "چالش روز": ("/challenge", ""),
    "فعال کردن ضدلینک": ("/antilink", "on"),
    "ضدلینک رو خاموش کن": ("/antilink", "off"),
    "ثبت قوانین گروه": ("/setrules", "گروه"),
    "ایجاد نظرسنجی برنامه هفته | جمعه | شنبه": ("/poll", "برنامه هفته | جمعه | شنبه"),
    "آمار پیام های گروه": ("/groupstats", ""),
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
assert resolve_persian_command("جست‌وجو") == ("/search", "")
assert resolve_persian_command("راهنما!") == ("/help", "")

for phrase in (
    "لطفاً درباره جستجو و پژوهش توضیح بده",
    "امروز در گروه درباره ضدلینک صحبت کردیم",
    "",
):
    assert resolve_persian_command(phrase) is None, phrase

# Local entertainment content stays deterministic in shape (not exact wording) and
# avoids repeating the last three choices for the same category/chat.
for kind in ("riddle", "dua", "motivation", "memory", "pnp", "text", "sermon"):
    picks = [get_entertainment_reply(kind, "entertainment-smoke-chat") for _ in range(3)]
    assert len(set(picks)) == 3, (kind, picks)
    fourth = get_entertainment_reply(kind, "entertainment-smoke-chat")
    assert fourth != picks[-1], (kind, picks, fourth)
    assert get_entertainment_reply(kind, "entertainment-other-chat")

print(f"Persian no-slash command router: {len(CASES)} aliases, entertainment variation and non-command fallbacks passed")
