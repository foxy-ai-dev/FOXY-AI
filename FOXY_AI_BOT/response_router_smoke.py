"""Smoke tests for full-AI routing and explicit FOXY wake detection."""
from response_router import extract_wake_prompt, route_message

AI_CASES = (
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
    "چرا آسمان آبی است؟",
    "یه برنامه پایتون برای مرتب کردن فایل‌ها بنویس",
    "امروز درباره هوش مصنوعی توضیح بده",
    "فاکسی، این مشکل رو مرحله به مرحله حل کن",
)
for phrase in AI_CASES:
    mode, reply = route_message(phrase)
    assert mode == "think" and reply is None, (phrase, mode, reply)

IGNORE_CASES = ("", "😂😂", "👍", "...", "123", "باشه")
for phrase in IGNORE_CASES:
    mode, reply = route_message(phrase)
    assert mode == "ignore" and reply is None, (phrase, mode, reply)

print(f"FOXY full-AI router: {len(AI_CASES)} AI-routed and {len(IGNORE_CASES)} ignored cases passed")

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
