from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent
hosted_path = ROOT / "soroush_hosted.py"
web_path = ROOT / "web_app.py"
requirements_path = ROOT / "requirements.txt"

hosted_source = hosted_path.read_text(encoding="utf-8")
web_source = web_path.read_text(encoding="utf-8")
requirements = requirements_path.read_text(encoding="utf-8")

ast.parse(hosted_source, filename=str(hosted_path))
ast.parse(web_source, filename=str(web_path))

required = (
    "FOXY_USERBOT_ADMIN_PASSWORD",
    "FOXY_USERBOT_SESSION_KEY",
    "Fernet",
    "foxy_soroush_userbot_session",
    "secure=True",
    "httponly=True",
    'samesite="strict"',
    "require_origin=True",
    "PRAGMA integrity_check",
)
for item in required:
    assert item in hosted_source, f"Missing hosted security control: {item}"

for route in (
    "/soroush-login",
    "/api/soroush/auth",
    "/api/soroush/login/start",
    "/api/soroush/login/code",
    "/api/soroush/login/password",
):
    assert route in hosted_source, f"Missing route: {route}"

assert "install_hosted_soroush(app)" in web_source
assert "spluslib==2.1.0" in requirements
assert "cryptography>=41.0" in requirements

print("Hosted Soroush static security checks passed.")
