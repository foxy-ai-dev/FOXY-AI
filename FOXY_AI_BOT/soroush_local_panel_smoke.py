"""Static safety checks for the local-only Soroush login panel."""
from pathlib import Path
import ast

root = Path(__file__).resolve().parent
panel_path = root / "soroush_local_panel.py"
runner_path = root / "soroush_userbot.py"

panel_source = panel_path.read_text(encoding="utf-8")
runner_source = runner_path.read_text(encoding="utf-8")

# Both entry points must be syntactically valid without importing private sessions.
ast.parse(panel_source)
ast.parse(runner_source)

assert 'HOST = "127.0.0.1"' in panel_source
assert "uvicorn.run(app, host=HOST" in panel_source
assert "request.client.host" in panel_source
assert 'request.headers.get("origin"' in panel_source
assert 'request.headers.get("host"' in panel_source
assert "client._client.start(" in panel_source
assert "code_callback=get_login_code" in panel_source
assert "password=get_2fa_password" in panel_source
assert "register_handlers(client, account_id)" in panel_source
assert "logger.info(\"Personal Soroush account connected" in panel_source
assert "logger.info(\"Local Soroush login failed (%s).\", type(exc).__name__)" in panel_source
assert "127.0.0.1" in panel_source and "0.0.0.0" not in panel_source
assert "FOXY_AI_BOT/data/" in (root / ".gitignore").read_text(encoding="utf-8")
assert "*.session" in (root / ".gitignore").read_text(encoding="utf-8")

print("Local Soroush browser-login panel: loopback-only, origin-checked, and session files ignored.")
