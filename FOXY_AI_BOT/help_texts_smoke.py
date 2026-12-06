"""Smoke tests for Persian FOXY AI help guides."""
import re

from help_texts import general_help_text, group_help_text


PLATFORMS = ("سروش‌پلاس", "تلگرام", "روبیکا")

for platform in PLATFORMS:
    for guide in (general_help_text(platform), group_help_text(platform)):
        assert "🦊" in guide
        assert "🌐" in guide
        assert not re.search(r"/[A-Za-z][A-Za-z0-9_]*", guide), "English slash commands leaked into the Persian guide"
        assert not re.search(r"(?m)^\s*[A-Za-z][A-Za-z0-9_]*\s*[—:]", guide), "English command label leaked into the Persian guide"

general = general_help_text("تلگرام")
for phrase in ("جستجو [موضوع]", "پرسش از فاکسی", "ذخیره یادداشت", "دستورات مدیریت گروه"):
    assert phrase in general, f"missing guide entry: {phrase}"

admin = group_help_text("سروش‌پلاس")
for phrase in ("بن", "آن‌بن", "اخطار", "ضدلینک روشن", "لیست قفل", "گزارش مدیریت"):
    assert phrase in admin, f"missing admin entry: {phrase}"

print("Persian-first, icon-led help guides for all messengers: passed")
