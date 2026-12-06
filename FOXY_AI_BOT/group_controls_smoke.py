"""Smoke tests for Persian group lock parsing and Jalali date formatting."""
from datetime import datetime
from zoneinfo import ZoneInfo

from group_controls import (
    parse_lock_instruction,
    match_locked_message,
    is_suspicious_hang_code,
    persian_date_text,
    tehran_time_text,
)


def main() -> None:
    assert parse_lock_instruction("قفل فیلم") == ("lock", "video")
    assert parse_lock_instruction("باز عکس") == ("unlock", "photo")
    assert parse_lock_instruction("عکس باز") == ("unlock", "photo")
    assert parse_lock_instruction("بن لینک قفل") == ("lock", "link")
    assert parse_lock_instruction("بن لینک باز") == ("unlock", "link")

    assert match_locked_message({"video"}, "", media_types={"video_note"}) == "video"
    assert match_locked_message({"link"}, "https://example.com") == "link"
    assert match_locked_message({"phone"}, "۰۹۱۲۳۴۵۶۷۸۹") == "phone"
    assert match_locked_message({"all"}, "سلام") == "all"
    assert match_locked_message(set(), "سلام") is None
    assert is_suspicious_hang_code("A" * 25000)
    assert not is_suspicious_hang_code("سلام، حالت چطوره؟")

    moment = datetime(2024, 3, 20, 12, 0, tzinfo=ZoneInfo("Asia/Tehran"))
    assert "۱ فروردین ۱۴۰۳" in persian_date_text(moment)
    assert tehran_time_text(moment) == "۱۲:۰۰"
    print("Group-control parser, moderation and Jalali date smoke tests: passed")


if __name__ == "__main__":
    main()
