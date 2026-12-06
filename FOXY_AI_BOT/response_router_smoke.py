"""Smoke tests for FOXY's fast/local-vs-AI message router."""
from response_router import route_message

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
