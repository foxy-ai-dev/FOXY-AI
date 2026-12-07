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
        if platform == "سروش‌پلاس":
            assert "**" in guide and "`" in guide, "Soroush guide must use rich Markdown formatting"
        else:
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

# Soroush Plus renders the Markdown flavor supported by SplusLib.
soroush_general = general_help_text("سروش‌پلاس")
soroush_admin = group_help_text("سروش‌پلاس")
assert "**🦊 راهنمای کامل فاکسی**" in soroush_general
assert "`جستجو [موضوع]`" in soroush_general
assert "`فهرست سوره‌ها`" in soroush_general
assert "**🛡 راهنمای مدیریت گروه فاکسی**" in soroush_admin
assert "`ضدلینک روشن`" in soroush_admin
assert "`تنظیم قوانین [متن]`" in soroush_admin
assert len(soroush_general) < 3800
assert len(soroush_admin) < 3800
for platform in ("تلگرام", "روبیکا"):
    assert "**🦊 راهنمای کامل فاکسی**" not in general_help_text(platform)
    assert "`جستجو [موضوع]`" not in general_help_text(platform)

print("Persian-first FOXY menus and Markdown-styled Soroush help guides: passed")
