"""Smoke tests for FOXY's fast/local-vs-AI message router."""
from response_router import extract_wake_prompt, route_message

READY_CASES = (
    "سلام",
    "سَلام؟",
    "فاکسی جان، خوبی؟",
    "چه خبر",
    "مرسی",
    "خیلی ممنون",
    "تو کی هستی؟",
    "چه قابلیت‌هایی داری؟",
    "خخخخ",
    "خداحافظ",
)
for phrase in READY_CASES:
    mode, reply = route_message(phrase)
    assert mode == "ready" and isinstance(reply, str) and reply, (phrase, mode, reply)

for greeting in ("سلام", "سَلام؟", "سلام فاکسی", "درود"):
    mode, reply = route_message(greeting)
    assert mode == "ready" and "FOXY AI" in reply or mode == "ready" and "فاکسی" in reply
    assert "راهنما" in reply and "/ask" not in reply

THINK_CASES = (
    "چرا آسمان آبی است؟",
    "یه برنامه پایتون برای مرتب کردن فایل‌ها بنویس",
    "امروز درباره هوش مصنوعی توضیح بده",
    "فاکسی، این مشکل رو مرحله به مرحله حل کن",
)
for phrase in THINK_CASES:
    mode, reply = route_message(phrase)
    assert mode == "think" and reply is None, (phrase, mode, reply)

IGNORE_CASES = ("", "😂😂", "👍", "...", "123", "باشه")
for phrase in IGNORE_CASES:
    mode, reply = route_message(phrase)
    assert mode == "ignore" and reply is None, (phrase, mode, reply)

print(
    f"FOXY response router: {len(READY_CASES)} prepared, "
    f"{len(THINK_CASES)} AI-routed, {len(IGNORE_CASES)} ignored cases passed"
)


WAKE_CASES = (
    ("فاکسی چرا آسمان آبی است؟", "چرا آسمان آبی است؟"),
    ("سلام فاکسی، یه سؤال دارم", "سلام، یه سؤال دارم"),
    ("این رو بررسی کن FOXY AI لطفاً", "این رو بررسی کن لطفاً"),
    ("@foxyai_1bot این عکس چیه؟", "این عکس چیه؟"),
)
for source, expected in WAKE_CASES:
    assert extract_wake_prompt(source, mention_names=("foxyai_1bot",)) == expected

assert extract_wake_prompt("فاکسی", mention_names=("foxyai_1bot",)) == ""
assert extract_wake_prompt("پیام عادی گروه") is None
assert extract_wake_prompt("این هم پاسخ من", replied_to_bot=True) == "این هم پاسخ من"

print(f"FOXY wake-word routing: {len(WAKE_CASES) + 3} cases passed")
