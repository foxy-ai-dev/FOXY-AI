"""Smoke tests for FOXY AI's Persian-first menu and help cards."""
import re

from help_texts import main_menu_text, general_help_text, group_help_text


PLATFORMS = ("سروش‌پلاس", "تلگرام", "روبیکا")

for platform in PLATFORMS:
    menu = main_menu_text(platform, owner=True)
    assert "🦊" in menu and "منوی اصلی" in menu
    assert "راهنما" in menu and "جستجو" in menu
    assert "دسترسی مالک اصلی" in menu
    assert not re.search(r"/[A-Za-z][A-Za-z0-9_]*", menu), "English slash commands leaked into the Persian menu"

    for guide in (general_help_text(platform), group_help_text(platform)):
        assert "🌐" in guide and "✦" in guide
        assert not re.search(r"/[A-Za-z][A-Za-z0-9_]*", guide), "English slash commands leaked into the Persian guide"
        assert not re.search(r"(?m)^\s*[A-Za-z][A-Za-z0-9_]*\s*[—:]", guide), "English command label leaked into the Persian guide"
        assert "Group Manager" not in guide

general = general_help_text("تلگرام")
for phrase in ("جستجو [موضوع]", "پرسش از فاکسی", "ذخیره یادداشت", "راهنمای مدیریت", "فهرست سوره‌ها", "سوره بقره", "سوره بقره صفحه ۲", "آیه ۲:۲۵۵", "آیه تصادفی", "دعا کن", "دعای امتحان", "دعای آرامش", "دانلود", "دریافت فایل", "فایل گرفتن"):
    assert phrase in general, f"missing guide entry: {phrase}"

admin = group_help_text("سروش‌پلاس")
for phrase in ("بن", "آن بن", "اخطار", "ضدلینک روشن", "لیست قفل", "گزارش مدیریت", "هوش مصنوعی روشن"):
    assert phrase in admin, f"missing admin entry: {phrase}"
assert "سخنگو روشن" not in admin

print("Persian-first FOXY menus and icon-led help guides for all messengers: passed")
