from __future__ import annotations

import ast
from pathlib import Path

root = Path(__file__).resolve().parent
hosted = (root / "soroush_hosted.py").read_text(encoding="utf-8")
web = (root / "web_app.py").read_text(encoding="utf-8")
soroush = (root / "soroush_userbot.py").read_text(encoding="utf-8")
telegram = (root / "telegram_integration.py").read_text(encoding="utf-8")
rubika = (root / "rubika_integration.py").read_text(encoding="utf-8")
requirements = (root / "requirements.txt").read_text(encoding="utf-8")

ast.parse(hosted, filename="soroush_hosted.py")
ast.parse(web, filename="web_app.py")
ast.parse(soroush, filename="soroush_userbot.py")
ast.parse(telegram, filename="telegram_integration.py")
ast.parse(rubika, filename="rubika_integration.py")

for item in (
    "FOXY_USERBOT_ADMIN_PASSWORD",
    "FOXY_USERBOT_SESSION_KEY",
    "Fernet",
    "foxy_soroush_userbot_session",
    "secure=True",
    "httponly=True",
    'samesite="strict"',
    "require_origin=True",
    "PRAGMA integrity_check",
    "max_attempts=5",
):
    assert item in hosted, f"Missing required security feature: {item}"

for route in (
    "/soroush-login",
    "/api/foxy-userbot/admin",
    "/api/foxy-userbot/status",
    "/api/foxy-userbot/login/start",
    "/api/foxy-userbot/login/code",
    "/api/foxy-userbot/login/password",
):
    assert route in hosted, f"Missing route: {route}"

assert "install_hosted_userbot(app)" in web
assert "hosted_userbot_manager.is_active()" in web
assert "spluslib==2.1.0" in requirements
assert "cryptography>=41.0" in requirements

# Every messenger must use the same AI engine and the same prepared/think/ignore
# routing. Keep the visible "thinking" status consistent across all adapters.
for name, source in (
    ("Soroush", soroush),
    ("Telegram", telegram),
    ("Rubika", rubika),
):
    assert "route_message(" in source, f"{name} adapter is missing the shared response router"
    assert "ai_answer(" in source, f"{name} adapter is missing the shared AI service"
    assert "🤔 در حال فکر کردن..." in source, f"{name} adapter is missing the thinking status"

assert "await status_message.edit(answer[:MAX_REPLY_LENGTH])" in soroush
assert "status_message.edit_text(final_text[:3900]" in telegram
assert "await self.edit_message(chat_id, status_id, first_chunk)" in rubika

print("Hosted UserBot security and cross-messenger AI checks passed.")
