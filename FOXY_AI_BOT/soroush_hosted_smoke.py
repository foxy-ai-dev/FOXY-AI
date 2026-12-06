from __future__ import annotations

import ast
from pathlib import Path

root = Path(__file__).resolve().parent
hosted = (root / "soroush_hosted.py").read_text(encoding="utf-8")
web = (root / "web_app.py").read_text(encoding="utf-8")
soroush = (root / "soroush_userbot.py").read_text(encoding="utf-8")
core = (root / "bot_core.py").read_text(encoding="utf-8")
telegram = (root / "telegram_integration.py").read_text(encoding="utf-8")
rubika = (root / "rubika_integration.py").read_text(encoding="utf-8")
requirements = (root / "requirements.txt").read_text(encoding="utf-8")
settings = (root / "settings.py").read_text(encoding="utf-8")
release_info = (root / "release_info.py").read_text(encoding="utf-8")
update_notifications = (root / "update_notifications.py").read_text(encoding="utf-8")

for filename, source in (
    ("soroush_hosted.py", hosted), ("web_app.py", web),
    ("soroush_userbot.py", soroush), ("bot_core.py", core),
    ("telegram_integration.py", telegram), ("rubika_integration.py", rubika),
):
    ast.parse(source, filename=filename)

for item in (
    "FOXY_USERBOT_ADMIN_PASSWORD", "FOXY_USERBOT_SESSION_KEY", "Fernet",
    "foxy_soroush_userbot_session", "secure=True", "httponly=True",
    'samesite="strict"', "require_origin=True", "PRAGMA integrity_check",
    "max_attempts=5", "_connection_supervisor", "encrypt_and_save_session",
    "await client._client.start(", "await client._client.is_user_authorized()",
    "reconnect_count", "last_event_at",
):
    assert item in hosted, f"Missing required security feature: {item}"

for route in (
    "/soroush-login", "/api/foxy-userbot/admin", "/api/foxy-userbot/status",
    "/api/foxy-userbot/login/start", "/api/foxy-userbot/login/code",
    "/api/foxy-userbot/login/password",
):
    assert route in hosted, f"Missing route: {route}"

assert "install_hosted_userbot(app)" in web
assert "hosted_userbot_manager.public_status()" in web
assert "ai_health_status()" in web
assert "await close_http_client()" in web

# Initialize the shared database once before platform adapters and release tasks.
web_lifespan = web[web.index("async def lifespan(app: FastAPI):"):]
known_targets = web[web.index("def _known_release_targets("):web.index("async def _telegram_send_notice(")]
assert "init_db()" in web_lifespan
assert web_lifespan.index("init_db()") < web_lifespan.index("if TELEGRAM_BOT_TOKEN:")
assert "init_db()" not in known_targets, "Per-adapter concurrent DB initialization can race"
assert "_remove_legacy_soroush_webhook" not in web
assert 'os.getenv("BOT_TOKEN"' not in web
assert "attapy" not in web
assert '@app.post("/hook/{secret}")' not in web
assert "_dispatch_soroush_update" not in web
assert "from bot_core import bot" not in web
setting_names = {
    line.split("=", 1)[0].strip()
    for line in settings.splitlines()
    if "=" in line and not line.lstrip().startswith("#")
}
assert "BOT_TOKEN" not in setting_names
assert "BOT_MODE" not in setting_names and "WEBHOOK_SECRET" not in setting_names

for item in (
    "import bot_core as core", "core.bot = _SoroushBotBridge",
    "await core.catch_all(message)", "class _SoroushMessage",
    "class _SoroushBotBridge",
):
    assert item in soroush, f"Missing UserBot feature bridge: {item}"

for item in (
    "async def _dispatch_persian_menu", "async def answer_foxy_game_text",
    "async def confirm_owner_transfer", "async def owner_panel",
    "async def admin_panel", "async def report_message",
    "async def groupstats", "🧠✨ فاکسی داره فکر می‌کنه...",
):
    assert item in core, f"Missing shared FOXY feature: {item}"

assert "Button." not in core and "reply_markup=" not in core
assert "spluslib==2.1.0" in requirements
assert "cryptography>=41.0" in requirements

for name, source in (("Telegram", telegram), ("Rubika", rubika)):
    assert "route_message(" in source, f"{name} adapter is missing the shared response router"
    assert "ai_answer(" in source, f"{name} adapter is missing the shared AI service"
    assert "🧠✨ فاکسی داره فکر می‌کنه..." in source, f"{name} adapter is missing the thinking status"

assert "await status_message.delete()" in telegram and "status_message.edit_text(final_text[:3900]" in telegram
assert "def health_status()" in (root / "ai_service.py").read_text(encoding="utf-8")
assert "async def close_http_client()" in (root / "ai_service.py").read_text(encoding="utf-8")
assert "FOXY AI هستم" in (root / "response_router.py").read_text(encoding="utf-8")
assert "await self.delete_message(chat_id, status_id)" in rubika

# Deployment lifecycle messaging must be connected to all three live adapters.
assert 'RELEASE_VERSION = "1.3.1"' in release_info
assert "RENDER_GIT_COMMIT" in release_info
assert "UPDATE_IN_PROGRESS_MESSAGE" in update_notifications
assert "UPDATE_COMPLETE_MESSAGE" in update_notifications
assert "claim_release_notice" in update_notifications
for name, source in (
    ("Soroush", core), ("Telegram", telegram), ("Rubika", rubika),
):
    assert "send_release_notice_once" in source, f"{name} adapter is missing post-deploy chat notice"
assert "notify_release_targets" in web and "notify_update_in_progress_targets" in web
assert "_announce_telegram_release(in_progress=True)" in web
assert "_announce_rubika_release(in_progress=True)" in web
assert "notify_release_targets" in hosted and "notify_update_in_progress_targets" in hosted
assert "_announce_soroush_release(in_progress=True)" in hosted
assert "await asyncio.sleep(1.5)" in hosted
assert '_known_release_targets("rubika", ())' in web
assert "list_installed_group_chat_ids" in (root / "storage.py").read_text(encoding="utf-8")
assert "SUBSTR(CAST(chat_id AS TEXT),1,9)" in (root / "storage.py").read_text(encoding="utf-8")

# The owner learning interface is part of the authenticated web dashboard only.
for route in (
    "/api/foxy-learning/prompt", "/api/foxy-learning/clear",
    "/api/foxy-learning/documents",
):
    assert route in hosted, f"Missing owner-only learning route: {route}"
for item in (
    "def learning_prompt_get", "def learning_prompt_save",
    "def learning_prompt_clear", "def learning_documents_get",
    "def learning_documents_save", "def learning_documents_delete",
    "_require_admin(request)", "require_origin=True",
    "آموزش فاکسی با موفقیت ذخیره شد", "یادگرفتن فاکسی",
):
    assert item in hosted, f"Missing admin learning feature/security check: {item}"
assert 'maxlength="500000"' in hosted
assert "500 * 1024 * 1024" in (root / "storage.py").read_text(encoding="utf-8")
assert "def set_training_prompt(" in (root / "storage.py").read_text(encoding="utf-8")
assert "def search_learning_documents(" in (root / "storage.py").read_text(encoding="utf-8")
assert "search_learning_documents" in (root / "ai_service.py").read_text(encoding="utf-8")
for name, source in (
    ("Soroush", core), ("Telegram", telegram), ("Rubika", rubika),
):
    assert "process_ai_activation" in source, f"{name} adapter is missing explicit AI activation"
    assert "route_message(" in source, f"{name} adapter is missing fast response routing"

print("Soroush UserBot feature bridge and legacy webhook removal checks passed.")
print("Owner-only training dashboard, persistent storage, RAG and explicit AI routing checks passed.")
print("Telegram/Rubika Bot API adapters remain enabled.")
