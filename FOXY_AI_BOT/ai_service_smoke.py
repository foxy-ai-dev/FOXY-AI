"""Offline checks for full AI mode, identity prompt and per-chat spam protection."""
import asyncio
import time

import ai_service as ai
from settings import FOXY_IDENTITY_PROMPT

assert 1 <= ai._AI_MAX_CONCURRENT <= 6

ai._REQUEST_HISTORY.clear()
allowed, notice = ai.allow_ai_request("group-smoke", "user-smoke", group_mode=True)
assert allowed and notice is None
allowed, _ = ai.allow_ai_request("group-smoke", "user-smoke", group_mode=True)
assert not allowed, "Rapid repeated wake requests must be throttled"

key = ("group-limit-smoke", "user-limit-smoke")
now = time.monotonic()
ai._REQUEST_HISTORY[key].extend((now - 11.0, now - 8.0, now - 5.0, now - 2.0))
allowed, notice = ai.allow_ai_request(*key, group_mode=True)
assert not allowed and notice and "چند ثانیه مکث کن" in notice

originals = {
    "_chat_completion": ai._chat_completion,
    "_local_light_reply": ai._local_light_reply,
    "get_memories": ai.get_memories,
    "get_history": ai.get_history,
    "_get_shared_context_cached": ai._get_shared_context_cached,
    "_save_exchange": ai._save_exchange,
}
captured = []

async def fake_completion(messages):
    captured.extend(messages)
    return "پاسخ کامل از سرویس هوش مصنوعی"

def forbidden_light_reply(*_args, **_kwargs):
    raise AssertionError("lightweight fallback must never be used")

try:
    ai._chat_completion = fake_completion
    ai._local_light_reply = forbidden_light_reply
    ai.get_memories = lambda _user_id: []
    ai.get_history = lambda _chat_id, _user_id: []
    ai._get_shared_context_cached = lambda: ("", [])
    ai._save_exchange = lambda *_args: None

    response = asyncio.run(ai.answer("private-smoke", 741, "سلام", rate_checked=True))
    assert response == "پاسخ کامل از سرویس هوش مصنوعی"
    assert any(
        item.get("role") == "system" and item.get("content") == FOXY_IDENTITY_PROMPT
        for item in captured
    )
    assert any(item.get("role") == "user" and item.get("content") == "سلام" for item in captured)

    async def failing_completion(_messages):
        raise RuntimeError("AI_REQUEST_FAILED: ReadTimeout")

    ai._chat_completion = failing_completion
    failure_reply = asyncio.run(ai.answer("private-smoke", 742, "یک سؤال", rate_checked=True))
    assert "در زمان مقرر پاسخ نداد" in failure_reply
finally:
    for name, value in originals.items():
        setattr(ai, name, value)

assert "Nevrox Studio" in FOXY_IDENTITY_PROMPT
assert "Mr Foxy" in FOXY_IDENTITY_PROMPT
assert "https://nevroxstudio.ir/" in FOXY_IDENTITY_PROMPT

print("FOXY full-AI-only mode, provider-error reply, owner-spam guard and fixed creator identity: passed")
