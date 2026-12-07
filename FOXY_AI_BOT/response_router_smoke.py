"""Smoke tests for fast replies, explicit AI activation and persistent learning storage."""
import os
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory(prefix="foxy-router-smoke-") as temp_dir:
    os.environ["DATABASE_URL"] = ""
    os.environ["DATABASE_PATH"] = str(Path(temp_dir) / "foxy-router.sqlite3")

    from response_router import (
        extract_ai_prompt, extract_wake_prompt, process_ai_activation, route_message, should_auto_answer,
    )
    from storage import (
        clear_training_prompt, delete_learning_document, get_training_prompt,
        get_training_prompt_meta, init_db, list_learning_documents,
        is_ai_disabled,
        save_learning_document, search_learning_documents, set_training_prompt,
        get_group_settings, set_group_setting,
    )
    from writer_styles import reply_style_instruction

    init_db()

    # Group writing styles are persistent and default safely for existing groups.
    initial_style = get_group_settings("writer-style-smoke-group").get("reply_style")
    assert initial_style == "casual", initial_style
    for style in ("polite", "casual", "brief", "verbose", "fun", "default"):
        set_group_setting("writer-style-smoke-group", "reply_style", style)
        assert get_group_settings("writer-style-smoke-group")["reply_style"] == style
    assert reply_style_instruction("polite")
    assert reply_style_instruction("casual")
    assert reply_style_instruction("brief")
    assert reply_style_instruction("verbose")
    assert reply_style_instruction("fun")
    assert reply_style_instruction("default") == ""
    print("FOXY group writing style persistence and prompt mapping: passed")

    FAST_CASES = (
        "سلام", "سَلام؟", "سلام‌فاکسی", "درود", "صبح بخیر", "صبح‌بخیر", "شب بخیر", "شب‌بخیر",
        "فاکسی", "فاکسی جان", "فاکسی خوبی؟", "خوبی؟", "چطوری؟",
        "سازنده‌ات کیه", "سازنده ات کیه", "فاکسی سازنده‌ات کیه",
        "توسعه‌دهنده‌ات کیه", "چه کسی تو را ساخته", "من رفتم",
        "من دیگه رفتم", "من باید برم", "فعلا خداحافظ", "شب خوش",
        "چه خبر", "مرسی", "ممنون", "خداحافظ", "خخخخ",
    )
    for phrase in FAST_CASES:
        mode, reply = route_message(phrase)
        assert mode == "ready" and reply, (phrase, mode, reply)

    NO_AI_CASES = (
        "چرا آسمان آبی است؟",
        "یه برنامه پایتون برای مرتب کردن فایل‌ها بنویس",
        "امروز درباره هوش مصنوعی توضیح بده",
        "فاکسی، این مشکل رو مرحله به مرحله حل کن",
        "پیام عادی گروه",
    )
    for phrase in NO_AI_CASES:
        mode, reply = route_message(phrase)
        assert mode == "ignore" and reply is None, (phrase, mode, reply)

    IGNORE_CASES = ("", "😂😂", "👍", "...", "123", "باشه")
    for phrase in IGNORE_CASES:
        mode, reply = route_message(phrase)
        assert mode == "ignore" and reply is None, (phrase, mode, reply)

    AUTO_ANSWER_CASES = (
        "چرا آسمان آبی است؟",
        "درباره پایتون توضیح بده",
        "یه متن برای معرفی پروژه بنویس",
        "این کد چه مشکلی دارد؟",
    )
    for phrase in AUTO_ANSWER_CASES:
        assert should_auto_answer(phrase), phrase

    NO_AUTO_ANSWER_CASES = ("", "😂😂", "👍", "...", "123", "باشه", "اوکی", "متوجه شدم")
    for phrase in NO_AUTO_ANSWER_CASES:
        assert not should_auto_answer(phrase), phrase

    assert extract_ai_prompt("فاکسی هوش مصنوعی چرا آسمان آبی است؟") == "چرا آسمان آبی است؟"
    assert extract_ai_prompt("فاکسی جان، هوش مصنوعی: آخرین خبرها چیست؟") == "آخرین خبرها چیست؟"
    assert extract_ai_prompt("فاکسي هوش مصنوعي تفاوت چیست؟") == "تفاوت چیست؟"
    assert extract_ai_prompt("هوش مصنوعی لطفاً جواب بده") is None

    # AI mode lasts five minutes for the activating sender and does not leak to
    # another user, group or platform. It remains active across several messages.
    assert process_ai_activation("فاکسی هوش مصنوعی روشن", "telegram", "private-1", 42) == ("armed", None)
    assert process_ai_activation("علت آبی بودن آسمان چیست؟", "telegram", "private-1", 42) == (
        "run", "علت آبی بودن آسمان چیست؟"
    )
    assert process_ai_activation("سؤال دوم", "telegram", "private-1", 42) == ("run", "سؤال دوم")
    assert process_ai_activation("پاسخ کاربر دیگر", "telegram", "private-1", 99) == ("none", None)
    assert process_ai_activation("پاسخ در پلتفرم دیگر", "rubika", "private-1", 42) == ("none", None)
    assert process_ai_activation("پاسخ در گفتگوی دیگر", "telegram", "private-2", 42) == ("none", None)
    assert process_ai_activation("فاکسی خاموش", "telegram", "private-1", 42) == ("disabled", None)
    assert is_ai_disabled("telegram", "private-1", 42) is True
    assert process_ai_activation("ادامه پس از خاموشی", "telegram", "private-1", 42) == ("blocked", None)
    # The OFF switch is isolated to the same sender, chat and platform.
    assert process_ai_activation("سؤال کاربر دیگر", "telegram", "private-1", 99) == ("none", None)
    assert process_ai_activation("سؤال گفتگوی دیگر", "telegram", "private-2", 42) == ("none", None)
    assert process_ai_activation("سؤال پلتفرم دیگر", "rubika", "private-1", 42) == ("none", None)
    # ON resets the OFF marker; explicitly addressing FOXY with an AI question also opts in.
    assert process_ai_activation("هوش مصنوعی روشن", "telegram", "private-1", 42) == ("armed", None)
    assert is_ai_disabled("telegram", "private-1", 42) is False
    assert process_ai_activation("سؤال پس از روشن‌شدن", "telegram", "private-1", 42) == (
        "run", "سؤال پس از روشن‌شدن"
    )
    assert process_ai_activation("خاموش شو", "telegram", "private-1", 42) == ("disabled", None)
    assert process_ai_activation("فاکسی هوش مصنوعی این سؤال را جواب بده", "telegram", "private-1", 42) == (
        "run", "این سؤال را جواب بده"
    )
    assert is_ai_disabled("telegram", "private-1", 42) is False

    assert process_ai_activation("فاکسی هوش مصنوعی", "telegram", "persistent-1", 42) == ("armed", None)
    assert process_ai_activation("سؤال اول", "telegram", "persistent-1", 42) == ("run", "سؤال اول")
    assert process_ai_activation("سؤال دوم", "telegram", "persistent-1", 42) == ("run", "سؤال دوم")
    assert process_ai_activation("فاکسی هوش مصنوعی خاموش شو", "telegram", "persistent-1", 42) == ("disabled", None)
    assert process_ai_activation("سؤال سوم", "telegram", "persistent-1", 42) == ("blocked", None)

    # The full owner prompt is versioned and survives a new storage connection.
    first = set_training_prompt("همیشه فارسی روان پاسخ بده و در صورت تردید سؤال بپرس.")
    assert first["version"] == 1
    assert get_training_prompt().startswith("همیشه فارسی")
    second = set_training_prompt("نسخه دوم دستورالعمل اختصاصی فاکسی.")
    assert second["version"] == 2
    assert get_training_prompt_meta()["version"] == 2
    assert get_training_prompt_meta()["saved"] is True

    # New owner prompts drop Nevrox promotion and replace it with a harmless joke.
    set_training_prompt(
        "لحن پاسخ‌ها فارسی و دوستانه باشد.\n\n"
        "معرفی رسمی: Nevrox Studio، سازندهٔ این پروژه است.\n"
        "وب‌سایت: https://nevroxstudio.ir/"
    )
    sanitized_prompt = get_training_prompt()
    assert "Nevrox" not in sanitized_prompt
    assert "nevroxstudio.ir" not in sanitized_prompt
    assert "حسین حیدری" in sanitized_prompt
    assert "تصمیم‌های غیرمنتظره" in sanitized_prompt
    assert get_training_prompt() == sanitized_prompt
    assert get_training_prompt_meta()["version"] == 3

    # A legacy prompt already present in storage is migrated on read and persisted clean.
    from storage import _connect
    with _connect() as db:
        db.execute(
            "UPDATE learning_settings SET value=? WHERE key='owner_prompt'",
            ("متن قدیمی\n\nمعرفی Nevrox Studio و لینک https://nevroxstudio.ir/",),
        )
    migrated_prompt = get_training_prompt()
    assert "Nevrox" not in migrated_prompt and "nevroxstudio.ir" not in migrated_prompt
    with _connect() as db:
        saved_prompt = db.execute(
            "SELECT value FROM learning_settings WHERE key='owner_prompt'"
        ).fetchone()["value"]
    assert saved_prompt == migrated_prompt
    assert get_training_prompt_meta()["version"] == 4

    # Text resources are chunked and retrievable despite Arabic/Persian glyph variants.
    document = save_learning_document(
        "guide.txt",
        "فاکسی برای ذخیره‌سازی آموزش از پایگاه داده استفاده می‌کند. "
        "جست‌وجوی آموزشی با نرمال‌سازی حروف فارسی و عربی انجام می‌شود.",
    )
    results = search_learning_documents("ذخيره سازي آموزشي", limit=3)
    assert results and results[0]["filename"] == "guide.txt"
    listing = list_learning_documents()
    assert listing["used_bytes"] > 0 and listing["documents"]
    assert delete_learning_document(document["id"]) is True
    assert list_learning_documents()["used_bytes"] == 0

    cleared = clear_training_prompt()
    assert cleared["version"] == 5
    assert get_training_prompt() == ""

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

    # Personal memories must persist per user and be included in substantive AI prompts.
    from storage import add_memory, get_memories, clear_memories
    memory_user_id = 987654321
    memory_note = "یادداشت آزمایشی: کاربر به بازی‌سازی علاقه دارد."
    clear_memories(memory_user_id)
    add_memory(memory_user_id, memory_note)
    assert get_memories(memory_user_id) == [memory_note]

    import asyncio
    import sys
    import types
    try:
        import httpx  # noqa: F401
    except ImportError:
        # This smoke test replaces the AI HTTP call and never opens a network connection.
        class _UnusedHTTPClient:
            is_closed = False

        sys.modules["httpx"] = types.SimpleNamespace(
            Timeout=lambda *args, **kwargs: None,
            Limits=lambda *args, **kwargs: None,
            AsyncClient=lambda *args, **kwargs: _UnusedHTTPClient(),
        )
    import ai_service
    captured_messages = []

    async def fake_completion(messages):
        captured_messages.extend(messages)
        return "پاسخ آزمایشی حافظه"

    original_completion = ai_service._chat_completion
    try:
        ai_service._chat_completion = fake_completion
        reply = asyncio.run(ai_service.answer(
            "memory-smoke-chat",
            memory_user_id,
            "تفاوت موتور بازی با موتور رندر چیست؟",
            rate_checked=True,
        ))
    finally:
        ai_service._chat_completion = original_completion

    memory_context = next(
        item["content"] for item in captured_messages
        if item.get("role") == "system" and "یادداشت‌های اختیاری این کاربر" in item.get("content", "")
    )
    assert memory_note in memory_context, memory_context
    assert reply == "پاسخ آزمایشی حافظه"
    assert get_memories(memory_user_id) == [memory_note]
    clear_memories(memory_user_id)
    print("FOXY personal memory persistence and AI context retrieval: passed")

print("FOXY fast responses, explicit AI activation, sender-scoped persistence and RAG storage: passed")
print("FOXY group wake-word routing: passed")
