"""Shared, database-backed group polls, suggestions, and member profiles."""
from __future__ import annotations

import json
from typing import Any

from storage import (
    cast_poll_vote,
    close_poll,
    create_poll,
    get_active_poll,
    get_challenge_points,
    get_group_user_rank,
    get_group_user_stats,
    get_latest_poll,
    get_poll_vote_counts,
    get_warnings,
    list_community_ideas,
    resolve_community_idea,
    submit_community_idea,
)

def _parse_options(raw: str) -> tuple[str, list[str]] | None:
    parts = [part.strip() for part in (raw or "").split("|")]
    if len(parts) < 3 or len(parts) > 7:
        return None
    question, options = parts[0][:220], [part[:80] for part in parts[1:]]
    if not question or any(not item for item in options):
        return None
    if len({item.casefold() for item in options}) != len(options):
        return None
    return question, options


def create_group_poll(chat_id: str, user_id: str, display_name: str, raw: str) -> str:
    parsed = _parse_options(raw)
    if not parsed:
        return (
            "فرمت درست:\n"
            "/poll سؤال | گزینه اول | گزینه دوم [| گزینه سوم ...]\n"
            "حداقل ۲ و حداکثر ۶ گزینه."
        )
    question, options = parsed
    poll_id = create_poll(
        str(chat_id), str(user_id), str(display_name),
        question, json.dumps(options, ensure_ascii=False),
    )
    lines = [f"📊 نظرسنجی #{poll_id}", question, ""]
    lines.extend(f"{i}. {option}" for i, option in enumerate(options, 1))
    lines.extend(["", "برای رأی دادن: /vote شماره گزینه", "برای دیدن نتیجه: /pollresults"])
    return "\n".join(lines)


def _get_options(poll: dict[str, Any]) -> list[str]:
    try:
        options = json.loads(str(poll.get("options") or "[]"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return [str(item)[:80] for item in options] if isinstance(options, list) else []


def show_group_poll(chat_id: str, *, latest: bool = False) -> str:
    poll = get_latest_poll(chat_id) if latest else get_active_poll(chat_id)
    if not poll:
        return "در این گفتگو نظرسنجی فعالی وجود ندارد."
    options = _get_options(poll)
    counts = get_poll_vote_counts(int(poll["id"]))
    total = sum(counts.values())
    state = "پایان‌یافته" if poll["status"] != "active" else "در حال رأی‌گیری"
    lines = [f"📊 نظرسنجی #{poll['id']} — {state}", str(poll["question"]), ""]
    for index, option in enumerate(options):
        votes = counts.get(index, 0)
        percent = round(votes * 100 / total) if total else 0
        lines.append(f"{index + 1}. {option} — {votes} رأی ({percent}٪)")
    lines.append(f"\nمجموع رأی‌ها: {total}")
    if poll["status"] == "active":
        lines.append("رأی یا تغییر رأی: /vote شماره گزینه")
    return "\n".join(lines)


def vote_group_poll(chat_id: str, user_id: str, raw_choice: str) -> str:
    poll = get_active_poll(chat_id)
    if not poll:
        return "نظرسنجی فعالی وجود ندارد."
    try:
        choice = int((raw_choice or "").strip()) - 1
    except ValueError:
        return "برای رأی دادن بنویس: /vote شماره گزینه"
    options = _get_options(poll)
    if choice < 0 or choice >= len(options):
        return f"شماره گزینه باید بین ۱ تا {len(options)} باشد."
    if not cast_poll_vote(int(poll["id"]), str(user_id), choice):
        return "این نظرسنجی بسته شده است."
    return f"✅ رأی تو برای «{options[choice]}» ثبت شد.\nبرای دیدن نتیجه: /pollresults"


def close_group_poll(chat_id: str) -> str:
    poll = get_active_poll(chat_id)
    if not poll:
        return "نظرسنجی فعالی برای بستن وجود ندارد."
    if not close_poll(int(poll["id"])):
        return "بستن نظرسنجی انجام نشد؛ دوباره تلاش کن."
    return "🔒 نظرسنجی بسته شد.\n\n" + show_group_poll(chat_id, latest=True)


def submit_group_idea(chat_id: str, user_id: str, display_name: str, raw: str) -> str:
    content = (raw or "").strip()
    if not content:
        return "مثال: /idea قابلیت جدیدی برای گروه اضافه کن"
    if len(content) > 600:
        return "پیشنهاد حداکثر ۶۰۰ نویسه باشد."
    try:
        item_id = submit_community_idea(str(chat_id), str(user_id), str(display_name), content)
    except ValueError as exc:
        if str(exc) == "TOO_MANY_PENDING_IDEAS":
            return "حداکثر ۵ پیشنهاد در انتظار بررسی برای هر کاربر مجاز است."
        raise
    return f"💡 پیشنهادت با شناسهٔ #{item_id} برای بررسی مالک ثبت شد. ممنون!"


def owner_ideas_text(limit: int = 20) -> str:
    items = list_community_ideas(limit)
    if not items:
        return "پیشنهاد تازه‌ای برای بررسی وجود ندارد."
    lines = ["📥 پیشنهادهای جامعه FOXY"]
    for item in items:
        lines.append(
            f"\n#{item['id']} | {item['display_name']} | گفتگو: {item['chat_id']}\n"
            f"{item['content']}\nبرای بستن: /ideadone {item['id']}"
        )
    return "\n".join(lines)


def mark_idea_done(raw_id: str) -> str:
    value = (raw_id or "").strip()
    if not value.isdigit():
        return "استفاده: /ideadone شناسه"
    return "✅ پیشنهاد به‌عنوان بررسی‌شده علامت خورد." if resolve_community_idea(int(value)) else "پیشنهاد پیدا نشد یا قبلاً بررسی شده است."


def member_profile(chat_id: str, user_id: int, display_name: str, *, platform_user_id: str | int | None = None) -> str:
    stats = get_group_user_stats(str(chat_id), int(user_id))
    if not stats:
        return "هنوز آماری برای این عضو در این گروه ثبت نشده است."
    points = get_challenge_points(str(chat_id), str(platform_user_id if platform_user_id is not None else user_id))
    rank = get_group_user_rank(str(chat_id), int(user_id))
    warnings = get_warnings(str(chat_id), int(user_id))
    return (
        f"👤 پروفایل گروهی: {str(display_name or user_id)[:80]}\n"
        f"🏅 رتبه فعالیت: {rank}\n"
        f"💬 پیام‌های ثبت‌شده: {stats['message_count']}\n"
        f"🧩 امتیاز چالش: {points}\n"
        f"⚠️ اخطارها: {warnings}\n"
        f"📅 اولین حضور ثبت‌شده: {stats['first_seen']}"
    )
