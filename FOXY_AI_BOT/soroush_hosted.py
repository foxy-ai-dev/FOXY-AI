"""Password-protected hosted Soroush Plus UserBot panel for FOXY AI.

The admin password is supplied only through Render Environment. Account session
files are encrypted before being stored in the configured PostgreSQL database.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from settings import DATABASE_URL, RENDER_EXTERNAL_URL
from soroush_userbot import DATA_DIR, SESSION_NAME, build_client, register_handlers

logger = logging.getLogger("foxy.hosted_soroush")
EXTERNAL_URL = (RENDER_EXTERNAL_URL or "https://foxy-ai-arzd.onrender.com").rstrip("/")
EXPECTED_HOST = urlparse(EXTERNAL_URL).netloc.lower()
COOKIE_NAME = "foxy_soroush_admin"
COOKIE_TTL = 12 * 60 * 60
SESSION_FILE = Path(SESSION_NAME + ".session")

PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,nofollow">
<title>FOXY AI | اتصال حساب شخصی سروش‌پلاس</title>
<style>
:root{color-scheme:dark;--bg:#090912;--panel:#141729;--line:#303653;--purple:#8b5cf6;--blue:#36b9ff;--text:#f4f4ff;--muted:#a4a8c4;--ok:#4ade80}
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:radial-gradient(ellipse at 75% 15%,#24204c 0,transparent 35%),radial-gradient(ellipse at 15% 80%,#102b48 0,transparent 32%),var(--bg);color:var(--text);font-family:Tahoma,Arial,sans-serif;display:grid;place-items:center;padding:22px}
.wrap{width:min(100%,540px)}.brand{display:flex;align-items:center;gap:14px;margin-bottom:22px}.logo{height:56px;width:56px;border-radius:17px;background:linear-gradient(145deg,var(--purple),var(--blue));display:grid;place-items:center;font-size:30px}.brand h1{font-size:22px;margin:0 0 5px}.brand p{margin:0;color:var(--muted);font-size:13px}
.card{background:linear-gradient(155deg,#171a2c,#101321);border:1px solid var(--line);border-radius:24px;padding:26px;box-shadow:0 24px 80px #0008}h2{font-size:19px;margin:0 0 9px}.hint{font-size:13px;color:var(--muted);line-height:1.9;margin:0 0 20px}
label{display:block;font-size:13px;margin:15px 0 8px;color:#d9dcf5}input{width:100%;padding:14px 15px;border:1px solid #343957;background:#0b0e1b;color:white;border-radius:13px;outline:none;font-size:16px}input:focus{border-color:var(--blue)}
button{width:100%;border:0;border-radius:13px;padding:14px;margin-top:16px;background:linear-gradient(100deg,var(--purple),#347fda);color:#fff;font-size:15px;font-weight:bold;cursor:pointer}button:disabled{opacity:.5;cursor:wait}.status{border:1px solid var(--line);background:#0b0e1b;border-radius:14px;padding:14px;margin-top:18px;line-height:1.9;font-size:13px;color:var(--muted);min-height:48px}.status.ok{border-color:#22623f;color:#b9f6cc}.status.err{border-color:#743747;color:#ffc2cb}
.hidden{display:none!important}.foot{font-size:11px;color:#898da9;line-height:1.9;margin:17px 4px 0}.pill{display:inline-block;background:#142b2b;color:#9cf4c6;border:1px solid #245c45;border-radius:20px;padding:5px 10px;font-size:11px;margin-bottom:14px}
</style></head>
<body><div class="wrap">
<div class="brand"><div class="logo">🦊</div><div><h1>FOXY AI</h1><p>اتصال حساب شخصی سروش‌پلاس روی Render</p></div></div>
<main class="card"><span class="pill">پنل مدیریت محافظت‌شده</span>
<h2>ورود به حساب سروش‌پلاس</h2>
<p class="hint">ابتدا رمز مدیریتی پنل را وارد کن. شماره و کد ورود فقط برای اتصال حساب استفاده می‌شوند. نشست حساب به‌صورت رمزگذاری‌شده در پایگاه داده ذخیره می‌شود.</p>
<section id="admin">
<label for="admin-password">رمز مدیریتی FOXY</label><input id="admin-password" type="password" autocomplete="current-password" maxlength="256">
<button id="admin-button">ورود به پنل</button>
</section>
<section id="phone-section" class="hidden">
<label for="phone">شماره همراه با کد کشور</label><input id="phone" type="tel" inputmode="tel" autocomplete="tel" placeholder="+989123456789" maxlength="18">
<button id="start">ارسال کد ورود</button>
</section>
<section id="code-section" class="hidden">
<label for="code">کد یک‌بارمصرف سروش‌پلاس</label><input id="code" type="password" inputmode="numeric" autocomplete="one-time-code" maxlength="8">
<button id="send-code">تأیید کد</button>
</section>
<section id="password-section" class="hidden">
<label for="twofa">رمز دومرحله‌ای (در صورت فعال بودن)</label><input id="twofa" type="password" autocomplete="current-password" maxlength="256">
<button id="send-password">تأیید رمز</button>
</section>
<section id="connected-section" class="hidden"><div class="status ok">✅ حساب شخصی متصل است.</div><p id="account"></p></section>
<div id="status" class="status" role="status" aria-live="polite">در انتظار ورود مدیریتی...</div>
</main>
<p class="foot">هشدار: نشست سروش دسترسی حساب را نگه می‌دارد. رمز مدیریتی، کد ورود و فایل نشست را با کسی به اشتراک نگذار. نسخه رایگان Render ممکن است بخوابد یا راه‌اندازی مجدد شود؛ این نسخه همیشه‌فعال نیست.</p>
</div>
<script>
const $=id=>document.getElementById(id);
let lastStatus="";
function msg(t,k=""){const e=$("status");e.textContent=t;e.className="status "+k}
async function post(path,data){const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},credentials:"same-origin",body:JSON.stringify(data)});let d={};try{d=await r.json()}catch{}if(!r.ok)throw new Error(d.detail||"درخواست انجام نشد");return d}
function showPanel(){ $("admin").classList.add("hidden"); $("phone-section").classList.remove("hidden"); refresh(); }
$("admin-button").onclick=async()=>{const b=$("admin-button");b.disabled=true;try{await post("/api/soroush/auth",{password:$("admin-password").value});$("admin-password").value="";showPanel();}catch(e){msg(e.message,"err");}finally{b.disabled=false}};
$("start").onclick=async()=>{const b=$("start");b.disabled=true;try{const d=await post("/api/soroush/login/start",{phone:$("phone").value.trim()});msg(d.message||"درخواست ورود فرستاده شد.");}catch(e){msg(e.message,"err");}finally{b.disabled=false}};
$("send-code").onclick=async()=>{const b=$("send-code");b.disabled=true;try{await post("/api/soroush/login/code",{code:$("code").value.trim()});$("code").value="";msg("کد ارسال شد؛ در حال بررسی...");}catch(e){msg(e.message,"err");}finally{b.disabled=false}};
$("send-password").onclick=async()=>{const b=$("send-password");b.disabled=true;try{await post("/api/soroush/login/password",{password:$("twofa").value});$("twofa").value="";msg("رمز ارسال شد؛ در حال بررسی...");}catch(e){msg(e.message,"err");}finally{b.disabled=false}};
async function refresh(){try{const r=await fetch("/api/soroush/status",{cache:"no-store",credentials:"same-origin"});if(r.status===401){$("admin").classList.remove("hidden");$("phone-section").classList.add("hidden");return;}const s=await r.json();$("phone-section").classList.toggle("hidden",!["login_required","error","disconnected"].includes(s.status));$("code-section").classList.toggle("hidden",s.status!=="code_required");$("password-section").classList.toggle("hidden",s.status!=="password_required");$("connected-section").classList.toggle("hidden",s.status!=="connected");msg(s.message||"در حال اجرا...",s.status==="connected"?"ok":s.status==="error"?"err":"");if(s.status==="connected")$("account").textContent="حساب متصل: "+(s.account_name||"سروش‌پلاس")+" | شناسه: "+(s.account_id||"");}catch(e){msg("ارتباط با سرویس برقرار نشد.","err")}}
setInterval(()=>{if($("admin").classList.contains("hidden"))refresh()},5000);
</script></body></html>"""


def _check_origin_and_host(request: Request, *, require_origin: bool = False) -> None:
    host = request.headers.get("host", "").split(":")[0].lower()
    if host != EXPECTED_HOST:
        raise HTTPException(status_code=403, detail="نشانی پنل معتبر نیست.")
    if require_origin and request.headers.get("origin", "").rstrip("/") != EXTERNAL_URL:
        raise HTTPException(status_code=403, detail="درخواست از مبدأ مجاز ارسال نشده است.")


def _trim_failed_attempts() -> None:
    now = time.monotonic()
    while _failed_attempts and now - _failed_attempts[0] > 900:
        _failed_attempts.popleft()


_failed_attempts: list[float] = []
_admin_sessions: dict[str, float] = {}


def _require_admin(request: Request) -> str:
    _check_origin_and_host(request)
    token = request.cookies.get(COOKIE_NAME, "")
    expires = _admin_sessions.get(token, 0)
    if not token or expires < time.monotonic():
        _admin_sessions.pop(token, None)
        raise HTTPException(status_code=401, detail="برای ادامه دوباره وارد پنل شو.")
    _admin_sessions[token] = time.monotonic() + COOKIE_TTL
    return token


def _cipher() -> Fernet:
    key = os.getenv("FOXY_USERBOT_SESSION_KEY", "").strip()
    if not key:
        raise RuntimeError("FOXY_USERBOT_SESSION_KEY is not configured")
    return Fernet(key.encode("ascii"))


def _db_connection():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg.connect(DATABASE_URL, connect_timeout=12)


def _ensure_session_table() -> None:
    with _db_connection() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS foxy_soroush_userbot_session (
                slot SMALLINT PRIMARY KEY CHECK (slot = 1),
                encrypted_session BYTEA NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )


def _read_encrypted_session() -> bytes | None:
    with _db_connection() as conn:
        row = conn.execute(
            "SELECT encrypted_session FROM foxy_soroush_userbot_session WHERE slot = 1"
        ).fetchone()
        return bytes(row[0]) if row else None


def _restore_session_file() -> bool:
    encrypted = _read_encrypted_session()
    if not encrypted:
        return False
    try:
        raw = _cipher().decrypt(encrypted)
    except InvalidToken as exc:
        raise RuntimeError("Stored Soroush session could not be decrypted") from exc
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    restore_path = SESSION_FILE.with_name(SESSION_FILE.name + ".restore")
    restore_path.write_bytes(raw)
    try:
        with sqlite3.connect(f"file:{restore_path}?mode=ro", uri=True) as db:
            check = db.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError("Stored Soroush session database is invalid")
        os.chmod(restore_path, 0o600)
        os.replace(restore_path, SESSION_FILE)
    finally:
        try:
            restore_path.unlink(missing_ok=True)
        except OSError:
            pass
    return True


def _snapshot_and_store_session() -> None:
    if not SESSION_FILE.exists():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix="foxy-splus-", suffix=".sqlite3")
    os.close(fd)
    try:
        with sqlite3.connect(str(SESSION_FILE), timeout=8) as source:
            with sqlite3.connect(temp_name, timeout=8) as destination:
                source.backup(destination)
        raw = Path(temp_name).read_bytes()
        encrypted = _cipher().encrypt(raw)
        with _db_connection() as conn:
            conn.execute(
                """INSERT INTO foxy_soroush_userbot_session
                   (slot, encrypted_session, updated_at)
                   VALUES (1, %s, NOW())
                   ON CONFLICT (slot) DO UPDATE SET
                     encrypted_session = EXCLUDED.encrypted_session,
                     updated_at = NOW()""",
                (encrypted,),
            )
    finally:
        try:
            os.unlink(temp_name)
        except OSError:
            pass


class HostedSoroushManager:
    def __init__(self) -> None:
        self.client = None
        self.login_task: asyncio.Task | None = None
        self.runner_task: asyncio.Task | None = None
        self.sync_task: asyncio.Task | None = None
        self.code_future: asyncio.Future | None = None
        self.password_future: asyncio.Future | None = None
        self.save_lock = asyncio.Lock()
        self.stopping = False
        self.state: dict[str, Any] = {
            "status": "setup_required",
            "message": "تنظیمات پایگاه داده و کلید رمزگذاری نشست باید در Render تکمیل شوند.",
            "account_name": "",
            "account_id": "",
        }

    async def set_state(self, status: str, message: str, **extra: Any) -> None:
        self.state.update({"status": status, "message": message, **extra})

    def public_state(self) -> dict[str, str]:
        return {
            "status": str(self.state.get("status", "unknown")),
            "message": str(self.state.get("message", "")),
            "account_name": str(self.state.get("account_name", "")),
            "account_id": str(self.state.get("account_id", "")),
        }

    async def save_session(self) -> None:
        async with self.save_lock:
            await asyncio.to_thread(_snapshot_and_store_session)

    async def startup(self) -> None:
        if not DATABASE_URL or not os.getenv("FOXY_USERBOT_SESSION_KEY"):
            await self.set_state(
                "setup_required",
                "ذخیره‌سازی امن آماده نیست؛ تنظیم DATABASE_URL و FOXY_USERBOT_SESSION_KEY لازم است.",
            )
            return
        try:
            await asyncio.to_thread(_ensure_session_table)
            restored = await asyncio.to_thread(_restore_session_file)
        except Exception as exc:
            logger.warning("Hosted Soroush session storage unavailable (%s)", type(exc).__name__)
            await self.set_state(
                "storage_unavailable",
                "پایگاه داده نشست در دسترس نیست؛ ورود فعلاً غیرفعال است.",
            )
            return
        if not restored:
            await self.set_state("login_required", "ابتدا رمز مدیریتی پنل را وارد کن و سپس حساب را متصل کن.")
            return
        client = build_client()
        self.client = client
        try:
            await client._client.connect()
            authorized = await client._client.is_user_authorized()
            if not authorized:
                await client.stop()
                self.client = None
                await self.set_state("login_required", "نشست ذخیره‌شده دیگر معتبر نیست؛ دوباره وارد شو.")
                return
            client._started = True
            me = await client.get_me()
            if not isinstance(me, dict) or me.get("is_bot") is True:
                raise RuntimeError("Stored session is not a personal account")
            await self.activate(client, me)
            await self.set_state(
                "connected",
                "نشست قبلی بازیابی شد؛ FOXY با حساب شخصی متصل است.",
                account_name=self._account_name(me),
                account_id=str(me.get("id", "")),
            )
        except Exception as exc:
            logger.warning("Could not resume hosted Soroush session (%s)", type(exc).__name__)
            try:
                await client.stop()
            except Exception:
                pass
            self.client = None
            await self.set_state("login_required", "نشست قبلی قابل بازیابی نبود؛ دوباره وارد شو.")

    @staticmethod
    def _account_name(me: dict[str, Any]) -> str:
        return " ".join(
            part for part in (str(me.get("first_name") or ""), str(me.get("last_name") or "")) if part
        ).strip() or "حساب شخصی"

    async def activate(self, client, me: dict[str, Any]) -> None:
        register_handlers(client, int(me["id"]))
        self.client = client
        self.runner_task = asyncio.create_task(client.run_until_disconnected())

        def runner_done(task: asyncio.Task) -> None:
            if self.stopping or task.cancelled():
                return
            try:
                task.exception()
            except Exception:
                pass
            asyncio.create_task(
                self.set_state("disconnected", "اتصال UserBot قطع شد؛ ممکن است Render سرویس را خوابانده یا راه‌اندازی مجدد کرده باشد.")
            )

        self.runner_task.add_done_callback(runner_done)
        self.sync_task = asyncio.create_task(self._sync_loop())

    async def _sync_loop(self) -> None:
        while not self.stopping and self.client is not None:
            await asyncio.sleep(25)
            try:
                await self.save_session()
            except Exception as exc:
                logger.warning("Hosted Soroush session backup failed (%s)", type(exc).__name__)

    async def begin_login(self, phone: str) -> None:
        if self.login_task and not self.login_task.done():
            raise HTTPException(status_code=409, detail="یک فرایند ورود در حال انجام است.")
        if self.client is not None:
            raise HTTPException(status_code=409, detail="یک حساب از قبل متصل است.")
        if self.state.get("status") in {"setup_required", "storage_unavailable"}:
            raise HTTPException(status_code=503, detail=self.state["message"])
        if not re.fullmatch(r"\+[1-9]\d{6,14}", phone):
            raise HTTPException(status_code=400, detail="شماره را با کد کشور و علامت + وارد کن.")
        self.login_task = asyncio.create_task(self._authenticate(phone))

    async def _authenticate(self, phone: str) -> None:
        client = build_client()
        self.client = client
        loop = asyncio.get_running_loop()
        self.code_future = loop.create_future()
        self.password_future = loop.create_future()

        async def get_code() -> str:
            await self.set_state("code_required", "کد ورود ارسال شد؛ آن را همین‌جا وارد کن.")
            return await self.code_future

        async def get_password() -> str:
            await self.set_state("password_required", "رمز دومرحله‌ای حساب را وارد کن.")
            return await self.password_future

        try:
            await client._client.start(
                phone=phone,
                password=get_password,
                code_callback=get_code,
                max_attempts=5,
            )
            client._started = True
            me = await client.get_me()
            if not isinstance(me, dict) or me.get("is_bot") is True:
                raise RuntimeError("Authenticated identity is not a personal account")
            expected = re.sub(r"\D", "", phone)
            actual = re.sub(r"\D", "", str(me.get("phone") or ""))
            if expected and actual and expected.lstrip("0") != actual.lstrip("0"):
                raise RuntimeError("Authorized phone does not match the requested phone")
            await self.save_session()
            await self.activate(client, me)
            await self.set_state(
                "connected",
                "ورود موفق بود؛ FOXY اکنون با حساب شخصی روی Render متصل است.",
                account_name=self._account_name(me),
                account_id=str(me.get("id", "")),
            )
            logger.info("Hosted Soroush personal account connected (id=%s)", me.get("id"))
        except Exception as exc:
            logger.warning("Hosted Soroush login failed (%s)", type(exc).__name__)
            try:
                await client.stop()
            except Exception:
                pass
            self.client = None
            await self.set_state("error", "ورود انجام نشد؛ شماره و کد را بررسی کن و دوباره تلاش کن.")
        finally:
            self.code_future = None
            self.password_future = None

    async def submit_code(self, code: str) -> None:
        if self.state.get("status") != "code_required" or self.code_future is None:
            raise HTTPException(status_code=409, detail="در حال حاضر کد ورود درخواست نشده است.")
        if not re.fullmatch(r"\d{4,8}", code):
            raise HTTPException(status_code=400, detail="کد باید فقط شامل ۴ تا ۸ رقم باشد.")
        if not self.code_future.done():
            self.code_future.set_result(code)

    async def submit_password(self, password: str) -> None:
        if self.state.get("status") != "password_required" or self.password_future is None:
            raise HTTPException(status_code=409, detail="در حال حاضر رمز دومرحله‌ای درخواست نشده است.")
        if not password or len(password) > 256:
            raise HTTPException(status_code=400, detail="رمز واردشده معتبر نیست.")
        if not self.password_future.done():
            self.password_future.set_result(password)

    async def shutdown(self) -> None:
        self.stopping = True
        if self.sync_task:
            self.sync_task.cancel()
            await asyncio.gather(self.sync_task, return_exceptions=True)
        if self.client is not None:
            try:
                await self.save_session()
            except Exception as exc:
                logger.warning("Final hosted Soroush session backup failed (%s)", type(exc).__name__)
            try:
                await self.client.stop()
            except Exception:
                pass
        for task in (self.runner_task, self.login_task):
            if task and not task.done():
                task.cancel()
        pending = [task for task in (self.runner_task, self.login_task) if task]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self.client = None


manager = HostedSoroushManager()


def _check_admin_password_ready() -> str:
    password = os.getenv("FOXY_USERBOT_ADMIN_PASSWORD", "")
    if len(password) < 24:
        raise HTTPException(
            status_code=503,
            detail="ابتدا در Render مقدار FOXY_USERBOT_ADMIN_PASSWORD را با یک رمز تصادفی حداقل ۲۴ نویسه‌ای تنظیم کن.",
        )
    return password


def install_hosted_soroush(app: FastAPI) -> None:
    @app.get("/soroush-login", response_class=HTMLResponse)
    async def hosted_login_page(request: Request):
        _check_origin_and_host(request)
        return HTMLResponse(
            PAGE,
            headers={
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            },
        )

    @app.post("/api/soroush/auth")
    async def hosted_admin_auth(request: Request):
        _check_origin_and_host(request, require_origin=True)
        expected = _check_admin_password_ready()
        _trim_failed_attempts()
        if len(_failed_attempts) >= 8:
            raise HTTPException(status_code=429, detail="تلاش‌های ورود زیاد است؛ ۱۵ دقیقه بعد دوباره امتحان کن.")
        body = await request.json()
        supplied = str(body.get("password") or "")
        if len(supplied) > 256 or not hmac.compare_digest(supplied, expected):
            _failed_attempts.append(time.monotonic())
            raise HTTPException(status_code=401, detail="رمز مدیریتی نادرست است.")
        _failed_attempts.clear()
        _admin_sessions.clear()
        token = secrets.token_urlsafe(32)
        _admin_sessions[token] = time.monotonic() + COOKIE_TTL
        response = JSONResponse({"ok": True})
        response.set_cookie(
            COOKIE_NAME, token, max_age=COOKIE_TTL, httponly=True,
            secure=True, samesite="strict", path="/",
        )
        return response

    @app.get("/api/soroush/status")
    async def hosted_status(request: Request):
        _require_admin(request)
        return JSONResponse(manager.public_state(), headers={"Cache-Control": "no-store"})

    @app.post("/api/soroush/login/start")
    async def hosted_login_start(request: Request):
        _require_admin(request)
        _check_origin_and_host(request, require_origin=True)
        body = await request.json()
        await manager.begin_login(str(body.get("phone") or "").strip())
        return {"ok": True, "message": "درخواست ورود آغاز شد."}

    @app.post("/api/soroush/login/code")
    async def hosted_login_code(request: Request):
        _require_admin(request)
        _check_origin_and_host(request, require_origin=True)
        body = await request.json()
        await manager.submit_code(str(body.get("code") or "").strip())
        return {"ok": True}

    @app.post("/api/soroush/login/password")
    async def hosted_login_password(request: Request):
        _require_admin(request)
        _check_origin_and_host(request, require_origin=True)
        body = await request.json()
        await manager.submit_password(str(body.get("password") or ""))
        return {"ok": True}

    @app.post("/api/soroush/logout")
    async def hosted_admin_logout(request: Request):
        token = _require_admin(request)
        _admin_sessions.pop(token, None)
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE_NAME, path="/", secure=True, httponly=True, samesite="strict")
        return response

    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def hosted_lifespan(application: FastAPI):
        async with original_lifespan(application):
            try:
                await manager.startup()
            except Exception as exc:
                logger.warning("Hosted Soroush startup skipped (%s)", type(exc).__name__)
            try:
                yield
            finally:
                await manager.shutdown()

    app.router.lifespan_context = hosted_lifespan
