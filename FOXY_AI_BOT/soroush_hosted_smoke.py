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

# Initialize the shared database once before platform adapters start.
web_lifespan = web[web.index("async def lifespan(app: FastAPI):"):]
assert "init_db()" in web_lifespan
assert web_lifespan.index("init_db()") < web_lifespan.index("if TELEGRAM_BOT_TOKEN:")
assert "def _known_release_targets(" not in web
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

# Deployment notices are intentionally disabled; only the panel owner can send manual group updates.
for name, source in (
    ("Soroush", core), ("Telegram", telegram), ("Rubika", rubika),
):
    assert "send_release_notice_once" not in source, f"{name} must not send automatic release notices"
assert "notify_release_targets" not in web
assert "notify_release_targets" not in hosted
for route in (
    "/api/foxy-admin/broadcast/targets",
    "/api/foxy-admin/broadcast",
):
    assert route in web, f"Missing owner-only broadcast route: {route}"
assert "send_manual_broadcast" in web
assert "_require_admin(request)" in web
assert "_check_host(request, require_origin=True)" in web
assert 'data-tab="broadcast"' in hosted and "📣 گذاشتن آپدیت" in hosted
assert 'maxlength="3500"' in hosted
assert "/api/foxy-admin/broadcast/targets" in hosted
assert 'apiPost("/api/foxy-admin/broadcast"' in hosted
storage = (root / "storage.py").read_text(encoding="utf-8")
assert "list_installed_group_chat_ids" in storage
assert "SUBSTR(CAST(chat_id AS TEXT),1,9)" in storage
assert "platform_events" in storage and "record_platform_event" in storage
assert "set_group_speaker_enabled" in storage and "speaker_reenable_at" in storage
assert "maybe_capture_knowledge_suggestion" in storage
assert "SHARED_KNOWLEDGE_TOO_LARGE" in storage
assert "async def _connection_supervisor" in hosted
assert "timeout=45" in hosted and "timeout=15" in hosted


# The owner learning interface is part of the authenticated web dashboard only.
for route in (
    "/api/foxy-learning/prompt", "/api/foxy-learning/clear",
    "/api/foxy-learning/documents", "/api/foxy-userbot/diagnostics",
    "/api/foxy-learning/auto-suggest", "/api/foxy-learning/knowledge",
    "/api/foxy-learning/knowledge/add",
    "/api/foxy-learning/knowledge/update", "/api/foxy-learning/knowledge/delete",
    "/api/foxy-learning/suggestions", "/api/foxy-learning/suggestions/approve",
    "/api/foxy-learning/suggestions/reject",
):
    assert route in hosted, f"Missing owner-only learning route: {route}"
for item in (
    "def learning_prompt_get", "def learning_prompt_save",
    "def learning_prompt_clear", "def learning_documents_get",
    "def learning_documents_save", "def learning_documents_delete",
    "_require_admin(request)", "require_origin=True",
    "آموزش فاکسی با موفقیت ذخیره شد", "پیشنهادگیری هوشمند",
):
    assert item in hosted, f"Missing admin learning feature/security check: {item}"
assert 'maxlength="500000"' in hosted
assert "500 * 1024 * 1024" in (root / "storage.py").read_text(encoding="utf-8")
assert "def set_training_prompt(" in (root / "storage.py").read_text(encoding="utf-8")
assert "def search_learning_documents(" in (root / "storage.py").read_text(encoding="utf-8")
assert "search_learning_documents" in (root / "ai_service.py").read_text(encoding="utf-8")
assert "update_shared_knowledge" in (root / "storage.py").read_text(encoding="utf-8")
assert "def learning_knowledge_add" in hosted
assert 'apiPost("/api/foxy-learning/knowledge/add"' in hosted
assert "add_shared_knowledge" in hosted
assert "invalidate_training_context_cache()" in hosted
assert 'id="knowledge-new"' in hosted and 'id="knowledge-add"' in hosted
assert "یادداشت‌های خصوصی کاربران" in hosted
assert "get_platform_event_counts" in (root / "storage.py").read_text(encoding="utf-8")
assert "api/foxy-userbot/diagnostics" in hosted
assert "api/foxy-learning/suggestions/approve" in hosted
assert "api/foxy-learning/knowledge/update" in hosted
assert "backdrop-filter:blur" in hosted and "perspective(900px)" in hosted
assert "setInterval(()=>{if(!$(\"panel\").classList.contains(\"hidden\"))refreshStatus()},20000)" in hosted
assert '"login_starting"' in hosted
assert "main.innerHTML=" not in hosted, "Diagnostic commands must be rendered as text, not HTML"
for name, source in (
    ("Soroush", core), ("Telegram", telegram), ("Rubika", rubika),
):
    assert "process_ai_activation" in source, f"{name} adapter is missing explicit AI activation"
    assert "route_message(" in source, f"{name} adapter is missing fast response routing"

print("Soroush UserBot feature bridge and legacy webhook removal checks passed.")
print("Owner-only training dashboard, persistent storage, RAG and explicit AI routing checks passed.")
print("Telegram/Rubika Bot API adapters remain enabled.")
