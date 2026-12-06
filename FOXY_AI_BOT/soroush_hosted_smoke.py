from __future__ import annotations

import ast
from pathlib import Path

root = Path(__file__).resolve().parent
hosted = (root / "soroush_hosted.py").read_text(encoding="utf-8")
web = (root / "web_app.py").read_text(encoding="utf-8")
requirements = (root / "requirements.txt").read_text(encoding="utf-8")

ast.parse(hosted, filename="soroush_hosted.py")
ast.parse(web, filename="web_app.py")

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

print("Hosted Soroush UserBot source and safety checks passed.")
