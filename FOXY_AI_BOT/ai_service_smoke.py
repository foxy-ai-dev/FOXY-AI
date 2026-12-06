"""Offline checks for FOXY's local fast path and per-chat spam guard."""
import time

from ai_service import (
    _AI_MAX_CONCURRENT,
    _REQUEST_HISTORY,
    _local_calculation,
    _local_knowledge_reply,
    _local_light_reply,
    allow_ai_request,
)

assert 1 <= _AI_MAX_CONCURRENT <= 6

calculated = _local_calculation("حاصل ۱۲ + ۵")
assert calculated and "۱۷" in calculated, calculated
assert _local_calculation("۹ ** ۹") is None

knowledge = [{"content": "قوانین بازی گروهی FOXY: هر بازیکن باید نوبت دیگران را رعایت کند."}]
local = _local_knowledge_reply("قوانین بازی گروهی چیست؟", knowledge)
assert local and "نوبت دیگران" in local
assert _local_light_reply("فاکسی ۱۲ + ۵") and "۱۷" in _local_light_reply("فاکسی ۱۲ + ۵")

_REQUEST_HISTORY.clear()
allowed, notice = allow_ai_request("group-smoke", "user-smoke", group_mode=True)
assert allowed and notice is None
allowed, _ = allow_ai_request("group-smoke", "user-smoke", group_mode=True)
assert not allowed, "Rapid repeated wake requests must be throttled"

key = ("group-limit-smoke", "user-limit-smoke")
now = time.monotonic()
_REQUEST_HISTORY[key].extend((now - 11.0, now - 8.0, now - 5.0, now - 2.0))
allowed, notice = allow_ai_request(*key, group_mode=True)
assert not allowed and notice and "چند ثانیه مکث کن" in notice

print("FOXY local calculation, approved-knowledge fallback, bounded concurrency and anti-spam guard: passed")
