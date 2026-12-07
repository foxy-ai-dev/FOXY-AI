"""Offline checks for full AI mode, identity prompt and per-chat spam protection."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import ai_service as ai
from settings import FOXY_IDENTITY_PROMPT

# Provider responses must never stringify JSON null into the visible word "None".
assert ai._extract_completion_text({
    "choices": [{"message": {"content": "  پاسخ فارسی  "}}]
}) == "پاسخ فارسی"
assert ai._extract_completion_text({
    "choices": [{"message": {"content": [
        {"type": "text", "text": "بخش اول"},
        {"type": "output_text", "text": "بخش دوم"},
    ]}}]
}) == "بخش اول\\nبخش دوم"
for invalid_payload in (
    {"choices": [{"message": {"content": None}}]},
    {"choices": [{"message": {"content": ""}}]},
    {"choices": [{"message": {"content": "None"}}]},
    {"choices": [{"message": {"content": "null"}}]},
):
    try:
        ai._extract_completion_text(invalid_payload)
    except RuntimeError as exc:
        assert str(exc) == "AI_EMPTY_RESPONSE"
    else:
        raise AssertionError("Empty provider response must not be sent to users")
try:
    ai._extract_completion_text({"choices": []})
except RuntimeError as exc:
    assert str(exc) == "AI_INVALID_RESPONSE"
else:
    raise AssertionError("Invalid provider response must be rejected")


assert 1 <= ai._AI_MAX_CONCURRENT <= 6

# A transient provider overload is retried once; permanent client errors are not retried.
original_http_client = ai._http_client
try:
    first_response = SimpleNamespace(status_code=503, headers={"Retry-After": "0"})
    second_response = SimpleNamespace(status_code=200, headers={})
    fake_client = SimpleNamespace(post=AsyncMock(side_effect=[first_response, second_response]))
    ai._http_client = lambda: fake_client
    response = asyncio.run(ai._post_ai_request({"model": "smoke-test"}))
    assert response is second_response
    fake_client.post.assert_awaited()
    assert fake_client.post.await_count == 2

    permanent_error = SimpleNamespace(status_code=401, headers={})
    non_retrying_client = SimpleNamespace(post=AsyncMock(return_value=permanent_error))
    ai._http_client = lambda: non_retrying_client
    response = asyncio.run(ai._post_ai_request({"model": "smoke-test"}))
    assert response is permanent_error
    non_retrying_client.post.assert_awaited_once()
finally:
    ai._http_client = original_http_client

ai._REQUEST_HISTORY.clear()
assert ai._AI_QUEUE_WAIT_SECONDS >= 2.0, "AI should tolerate a short burst of provider work"

# A complete model turn is persisted using one transaction while preserving order.
from storage import add_history_exchange, get_history, clear_history, init_db

init_db()
history_chat = "foxy-history-exchange-smoke"
history_user = 987654321
try:
    add_history_exchange(history_chat, history_user, "پرسش آزمایشی", "پاسخ آزمایشی")
    stored_turn = get_history(history_chat, history_user)
    assert stored_turn[-2:] == [
        {"role": "user", "content": "پرسش آزمایشی"},
        {"role": "assistant", "content": "پاسخ آزمایشی"},
    ]
finally:
    clear_history(history_chat, history_user)

# The old 4-per-12s and 1s-gap gate silently ignored normal follow-up messages.
for index in range(8):
    allowed, notice = ai.allow_ai_request("group-smoke", "user-smoke", group_mode=True)
    assert allowed and notice is None, f"group request {index + 1} was unexpectedly throttled"
allowed, notice = ai.allow_ai_request("group-smoke", "user-smoke", group_mode=True)
assert not allowed and notice and "فاکسی قفل نکرده" in notice, "Rate limits must explain why a message was rejected"

# Private chats have a larger allowance and also return a visible notice at the limit.
for index in range(12):
    allowed, _ = ai.allow_ai_request("private-limit-smoke", "user-private-smoke", group_mode=False)
    assert allowed, f"private request {index + 1} was unexpectedly throttled"
allowed, notice = ai.allow_ai_request("private-limit-smoke", "user-private-smoke", group_mode=False)
assert not allowed and notice and notice.strip(), "Private rate limits must never be silent"

# answer() must surface the notice instead of returning an empty string after
# the thinking indicator is removed by a platform adapter.
blocked_key = ("blocked-answer-smoke", "user-blocked-smoke")
ai._REQUEST_HISTORY[blocked_key].extend(time.monotonic() - offset for offset in (1, 2, 3, 4, 5, 6, 7, 8))
blocked_reply = asyncio.run(ai.answer(*blocked_key, "سؤال", group_mode=True))
assert blocked_reply and "ضداسپم" in blocked_reply, "Blocked AI requests must produce a visible explanation"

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

    substantive_prompt = "لطفاً درباره کاربرد DNS توضیح بده"
    response = asyncio.run(ai.answer("private-smoke", 741, substantive_prompt, rate_checked=True))
    assert response == "پاسخ کامل از سرویس هوش مصنوعی"
    assert any(
        item.get("role") == "system" and item.get("content") == FOXY_IDENTITY_PROMPT
        for item in captured
    )
    assert any(
        item.get("role") == "user" and item.get("content") == substantive_prompt
        for item in captured
    )

    async def failing_completion(_messages):
        raise RuntimeError("AI_REQUEST_FAILED: ReadTimeout")

    ai._chat_completion = failing_completion
    failure_reply = asyncio.run(ai.answer("private-smoke", 742, "یک سؤال", rate_checked=True))
    assert "در زمان مقرر پاسخ نداد" in failure_reply
finally:
    for name, value in originals.items():
        setattr(ai, name, value)

assert "Nevrox Studio" not in FOXY_IDENTITY_PROMPT
assert "nevroxstudio.ir" not in FOXY_IDENTITY_PROMPT
assert "حسین حیدری" in FOXY_IDENTITY_PROMPT
assert "تصمیم‌های غیرمنتظره" in FOXY_IDENTITY_PROMPT

print("FOXY full-AI-only mode, provider-error reply, owner-spam guard and cleaned creator identity: passed")
