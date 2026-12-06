"""Hosted, password-protected Soroush personal-account UserBot.

The account session is encrypted with a Fernet key from Render Environment and
stored in PostgreSQL. Never log phone numbers, OTPs, passwords or session data.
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
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from settings import DATABASE_URL, RENDER_EXTERNAL_URL, OWNER_IDS
from storage import list_installed_group_chat_ids, record_platform_event
from update_notifications import notify_release_targets, notify_update_in_progress_targets
from soroush_userbot import DATA_DIR, SESSION_NAME, build_client, register_handlers

logger = logging.getLogger("foxy.hosted_soroush")
PUBLIC_URL = (RENDER_EXTERNAL_URL or "https://foxy-ai-arzd.onrender.com").rstrip("/")
PUBLIC_HOST = urlparse(PUBLIC_URL).netloc.lower()
COOKIE_NAME = "foxy_userbot_admin"
COOKIE_TTL = 12 * 60 * 60
SESSION_FILE = Path(SESSION_NAME + ".session")

PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,nofollow">
<title>FOXY AI | ورود سروش‌پلاس</title>
<style>
:root{color-scheme:dark;--bg:#090912;--panel:#141729;--line:#303653;--purple:#8b5cf6;--blue:#36b9ff;--text:#f4f4ff;--muted:#a4a8c4}
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:radial-gradient(ellipse at 75% 15%,#24204c 0,transparent 35%),radial-gradient(ellipse at 15% 80%,#102b48 0,transparent 32%),var(--bg);color:var(--text);font-family:Tahoma,Arial,sans-serif;display:grid;place-items:center;padding:22px}
.wrap{width:min(100%,520px)}.brand{display:flex;align-items:center;gap:14px;margin-bottom:22px}.logo{height:56px;width:56px;border-radius:17px;background:linear-gradient(145deg,var(--purple),var(--blue));display:grid;place-items:center;font-size:30px}.brand h1{font-size:22px;margin:0 0 5px}.brand p{margin:0;color:var(--muted);font-size:13px}
.card{background:linear-gradient(155deg,#171a2c,#101321);border:1px solid var(--line);border-radius:24px;padding:26px;box-shadow:0 24px 80px #0008}h2{font-size:19px;margin:0 0 9px}.hint{font-size:13px;color:var(--muted);line-height:1.9;margin:0 0 20px}
label{display:block;font-size:13px;margin:15px 0 8px}input{width:100%;padding:14px 15px;border:1px solid #343957;background:#0b0e1b;color:white;border-radius:13px;outline:none;font-size:16px}
button{width:100%;border:0;border-radius:13px;padding:14px;margin-top:16px;background:linear-gradient(100deg,var(--purple),#347fda);color:#fff;font-size:15px;font-weight:bold;cursor:pointer}button:disabled{opacity:.5;cursor:wait}.status{border:1px solid var(--line);background:#0b0e1b;border-radius:14px;padding:14px;margin-top:18px;line-height:1.9;font-size:13px;color:var(--muted);min-height:48px}.status.ok{border-color:#22623f;color:#b9f6cc}.status.err{border-color:#743747;color:#ffc2cb}.hidden{display:none!important}.foot{font-size:11px;color:#898da9;line-height:1.9;margin:17px 4px 0}
.wrap{width:min(100%,900px)}textarea{width:100%;min-height:320px;resize:vertical;padding:16px;border:1px solid #384061;background:#090d1c;color:#f7f5ff;border-radius:14px;outline:none;font:14px/2 Tahoma,Arial,sans-serif}textarea:focus,input:focus{border-color:var(--blue);box-shadow:0 0 0 3px #36b9ff22}.learning{margin-top:22px;border-top:1px solid var(--line);padding-top:22px}.learning h2{margin-bottom:8px}.learning-actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.learning-actions button{margin-top:10px}.learning-actions .secondary{background:#242944;border:1px solid #414a70}.learning-meta,.doc-list{background:#0b0e1b;border:1px solid var(--line);border-radius:13px;padding:12px;margin-top:12px;font-size:12px;line-height:2;color:var(--muted)}.doc-list li{margin:4px 0;overflow-wrap:anywhere}.subhint{font-size:12px;color:var(--muted);line-height:1.9}.connected-title{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.connected-title button{width:auto;margin:8px 0;padding:11px 16px}.file-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.file-row input{flex:1;min-width:190px}.danger{background:linear-gradient(100deg,#8b294d,#64358f)!important}@media(max-width:600px){body{padding:12px}.card{padding:18px}.learning-actions{grid-template-columns:1fr}textarea{min-height:260px}}
</style></head>
<body><div class="wrap">
<div class="brand"><div class="logo">🦊</div><div><h1>FOXY AI</h1><p>اتصال حساب شخصی سروش‌پلاس روی Render</p></div></div>
<main class="card">
<h2>ورود امن به پنل FOXY</h2>
<p class="hint">ابتدا رمز مدیریتی را وارد کن. سپس شماره، کد یک‌بارمصرف و در صورت نیاز رمز دومرحله‌ای حساب خودت را وارد کن. نشست حساب در پایگاه داده با کلید جداگانه رمزگذاری می‌شود.</p>
<section id="admin">
<label for="admin-password">رمز مدیریتی پنل</label><input id="admin-password" type="password" autocomplete="current-password" maxlength="256">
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
<section id="connected-section" class="hidden">
<div class="connected-title"><div><div class="status ok">✅ اتصال سروش برقرار است.</div><p id="account"></p></div><button id="learning-toggle" type="button">🧠 یادگرفتن فاکسی</button></div>
</section>
<section id="learning-section" class="learning hidden">
<h2>🧠 یادگرفتن فاکسی</h2>
<p class="hint">دستورالعمل اصلی فاکسی را اینجا ذخیره کن. متن در پایگاه داده مشترک نگهداری می‌شود و در پاسخ‌های بعدی هر سه پیام‌رسان استفاده خواهد شد.</p>
<label for="training-prompt">پرامپت آموزشی اختصاصی</label>
<textarea id="training-prompt" maxlength="500000" placeholder="دستورالعمل‌های اختصاصی فاکسی را اینجا قرار بده..."></textarea>
<div class="learning-actions">
<button id="training-save" type="button">💾 ذخیره و یادگیری</button>
<button id="training-view" class="secondary" type="button">مشاهده آموزش ذخیره‌شده</button>
<button id="training-update" class="secondary" type="button">به‌روزرسانی آموزش</button>
<button id="training-clear" class="danger" type="button">پاک‌کردن آموزش قبلی</button>
</div>
<div id="training-meta" class="learning-meta">وضعیت آموزش هنوز دریافت نشده است.</div>
<div class="learning" style="margin-top:18px">
<h2>📚 منابع آموزشی (RAG)</h2>
<p class="subhint">فایل متنی، Markdown، CSV، JSON و HTML را بارگذاری کن. محتوا قطعه‌بندی می‌شود تا هنگام پاسخ فقط بخش‌های مرتبط بازیابی شوند. سهمیهٔ منطقی برنامه: ۵۰۰ مگابایت؛ ظرفیت واقعی وابسته به فضای دیتابیس متصل است.</p>
<div class="file-row"><input id="learning-file" type="file" accept=".txt,.md,.csv,.json,.html,.xml,text/plain,text/markdown,application/json"><button id="learning-upload" type="button" style="width:auto">بارگذاری منبع</button></div>
<div id="documents-meta" class="learning-meta">فهرست منابع هنوز دریافت نشده است.</div>
<ul id="documents-list" class="doc-list"></ul>
</div>
</section>
<div id="status" class="status" role="status" aria-live="polite">در انتظار ورود مدیریتی...</div>
</main>
<p class="foot">ورود در این صفحه یعنی اطلاعات احراز هویت برای اتصال به سرور Render فرستاده می‌شوند. فایل نشست رمزگذاری‌شده نگهداری می‌شود. در پلن رایگان ممکن است سرویس بخوابد و UserBot موقتاً از دسترس خارج شود.</p>
</div>
<script>
const $=id=>document.getElementById(id);
function msg(t,k=""){const e=$("status");e.textContent=t;e.className="status "+k}
async function post(path,data){const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},credentials:"same-origin",body:JSON.stringify(data)});let d={};try{d=await r.json()}catch{}if(!r.ok)throw new Error(d.detail||"درخواست انجام نشد");return d}
function showPanel(){ $("admin").classList.add("hidden"); refresh(); }
$("admin-button").onclick=async()=>{const b=$("admin-button");b.disabled=true;try{await post("/api/foxy-userbot/admin",{password:$("admin-password").value});$("admin-password").value="";showPanel();}catch(e){msg(e.message,"err");}finally{b.disabled=false}};
$("start").onclick=async()=>{const b=$("start");b.disabled=true;try{const d=await post("/api/foxy-userbot/login/start",{phone:$("phone").value.trim()});msg(d.message||"درخواست ورود ثبت شد؛ منتظر پاسخ سروش بمان.");await refresh();}catch(e){msg(e.message,"err");}finally{b.disabled=false}};
$("send-code").onclick=async()=>{const b=$("send-code");b.disabled=true;try{await post("/api/foxy-userbot/login/code",{code:$("code").value.trim()});$("code").value="";msg("کد ارسال شد؛ در حال بررسی...");}catch(e){msg(e.message,"err");}finally{b.disabled=false}};
$("send-password").onclick=async()=>{const b=$("send-password");b.disabled=true;try{await post("/api/foxy-userbot/login/password",{password:$("twofa").value});$("twofa").value="";msg("رمز ارسال شد؛ در حال بررسی...");}catch(e){msg(e.message,"err");}finally{b.disabled=false}};
async function refresh(){try{const r=await fetch("/api/foxy-userbot/status",{cache:"no-store",credentials:"same-origin"});if(r.status===401){$("admin").classList.remove("hidden");$("phone-section").classList.add("hidden");$("learning-section").classList.add("hidden");return;}const s=await r.json();$("phone-section").classList.toggle("hidden",!["login_required","error","disconnected","setup_required","storage_unavailable"].includes(s.status));$("code-section").classList.toggle("hidden",s.status!=="code_required");$("password-section").classList.toggle("hidden",s.status!=="password_required");$("connected-section").classList.toggle("hidden",s.status!=="connected");if(s.status!=="connected")$("learning-section").classList.add("hidden");const aiText=s.ai?.configured?"موتور هوش مصنوعی تنظیم شده":"تنظیمات هوش مصنوعی ناقص است";const eventText="پیام‌های دریافتی: "+(s.events_received||0)+" | پردازش موفق: "+(s.events_processed||0);const lastText=s.last_event_at?"آخرین پیام: "+s.last_event_at:"هنوز پیامی از سروش دریافت نشده";msg([s.message||"در حال اجرا...",aiText,eventText,lastText].join(" | "),s.status==="connected"?"ok":s.status==="error"?"err":"");if(s.status==="connected")$("account").textContent="حساب متصل: "+(s.account_name||"سروش‌پلاس")+" | شناسه: "+(s.account_id||"");}catch(e){msg("ارتباط با سرویس برقرار نشد.","err")}}
async function loadTraining(){const r=await fetch("/api/foxy-learning/prompt",{cache:"no-store",credentials:"same-origin"});if(!r.ok)throw new Error(r.status===401?"نشست مدیر منقضی شده؛ دوباره وارد شو.":"دریافت آموزش ناموفق بود.");const d=await r.json();$("training-prompt").value=d.prompt||"";const m=d.meta||{};$("training-meta").textContent=(m.saved?"آموزش ذخیره شده است":"هنوز آموزشی ذخیره نشده است")+" | نسخه: "+(m.version||0)+" | آخرین به‌روزرسانی: "+(m.updated_at||"—")+" | تعداد نویسه: "+(m.length||0);return d}
async function loadDocuments(){const r=await fetch("/api/foxy-learning/documents",{cache:"no-store",credentials:"same-origin"});if(!r.ok)throw new Error("دریافت فهرست منابع ناموفق بود.");const d=await r.json();$("documents-meta").textContent="مصرف‌شده: "+(d.used_mb||0)+" مگابایت از "+(d.quota_mb||500)+" مگابایت سهمیه منطقی";const ul=$("documents-list");ul.replaceChildren();for(const item of d.documents||[]){const li=document.createElement("li");li.textContent=item.filename+" — "+Math.round((item.size_bytes||0)/1024)+" کیلوبایت — "+(item.chunk_count||0)+" بخش ";const b=document.createElement("button");b.type="button";b.className="secondary";b.textContent="حذف";b.style.width="auto";b.style.padding="5px 10px";b.style.margin="4px";b.onclick=async()=>{if(!confirm("این منبع آموزشی حذف شود؟"))return;try{await post("/api/foxy-learning/documents/delete",{id:item.id});await loadDocuments();msg("منبع آموزشی حذف شد.","ok")}catch(e){msg(e.message,"err")}};li.appendChild(b);ul.appendChild(li)}}
$("learning-toggle").onclick=async()=>{$("learning-section").classList.toggle("hidden");if(!$("learning-section").classList.contains("hidden")){try{await Promise.all([loadTraining(),loadDocuments()]);}catch(e){msg(e.message,"err")}}};
$("training-save").onclick=async()=>{const p=$("training-prompt").value;if(!p.trim()){msg("متن آموزش خالی است.","err");return}const b=$("training-save");b.disabled=true;try{const d=await post("/api/foxy-learning/prompt",{prompt:p});await loadTraining();msg(d.message||"آموزش فاکسی با موفقیت ذخیره شد","ok")}catch(e){msg(e.message,"err")}finally{b.disabled=false}};
$("training-view").onclick=async()=>{try{await loadTraining();msg("آموزش ذخیره‌شده بارگذاری شد.","ok")}catch(e){msg(e.message,"err")}};
$("training-update").onclick=async()=>{const p=$("training-prompt").value;if(!p.trim()){msg("متن آموزش خالی است.","err");return}const b=$("training-update");b.disabled=true;try{const d=await post("/api/foxy-learning/prompt",{prompt:p});await loadTraining();msg("آموزش فاکسی با موفقیت به‌روزرسانی شد.","ok")}catch(e){msg(e.message,"err")}finally{b.disabled=false}};
$("training-clear").onclick=async()=>{if(!confirm("آموزش اصلی فاکسی پاک شود؟ این کار روی پاسخ‌های بعدی اثر می‌گذارد."))return;try{const d=await post("/api/foxy-learning/clear",{confirm:"CLEAR"});await loadTraining();msg(d.message||"آموزش پاک شد.","ok")}catch(e){msg(e.message,"err")}};
$("learning-upload").onclick=async()=>{const file=$("learning-file").files[0];if(!file){msg("ابتدا یک فایل متنی انتخاب کن.","err");return}if(file.size>20*1024*1024){msg("حجم هر فایل در این صفحه حداکثر ۲۰ مگابایت است.","err");return}const b=$("learning-upload");b.disabled=true;try{const content=await file.text();await post("/api/foxy-learning/documents",{filename:file.name,content});$("learning-file").value="";await loadDocuments();msg("منبع آموزشی ذخیره و برای بازیابی آماده شد.","ok")}catch(e){msg(e.message,"err")}finally{b.disabled=false}};
setInterval(()=>{if($("admin").classList.contains("hidden"))refresh()},5000);
</script></body></html>"""


def _check_host(request: Request, require_origin: bool = False) -> None:
    host = request.headers.get("host", "").split(":")[0].lower()
    if host != PUBLIC_HOST:
        raise HTTPException(status_code=403, detail="نشانی پنل معتبر نیست.")
    if require_origin and request.headers.get("origin", "").rstrip("/") != PUBLIC_URL:
        raise HTTPException(status_code=403, detail="درخواست از مبدأ مجاز ارسال نشده است.")


_failed_admin_attempts: deque[float] = deque()
_admin_sessions: dict[str, float] = {}


def _admin_password() -> str:
    password = os.getenv("FOXY_USERBOT_ADMIN_PASSWORD", "")
    if len(password) < 12:
        raise HTTPException(status_code=503, detail="رمز مدیریتی پنل در تنظیمات Render تنظیم نشده یا کمتر از ۱۲ نویسه است.")
    return password


def _require_admin(request: Request) -> str:
    _check_host(request)
    token = request.cookies.get(COOKIE_NAME, "")
    expires = _admin_sessions.get(token, 0)
    if not token or expires < time.monotonic():
        _admin_sessions.pop(token, None)
        raise HTTPException(status_code=401, detail="ابتدا وارد پنل شو.")
    _admin_sessions[token] = time.monotonic() + COOKIE_TTL
    return token


def _fernet() -> Fernet:
    """Load and validate the session encryption key without exposing its value."""
    key = os.getenv("FOXY_USERBOT_SESSION_KEY", "").strip()
    if not key:
        raise RuntimeError("FOXY_USERBOT_SESSION_KEY is not configured")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError(
            "FOXY_USERBOT_SESSION_KEY is invalid; generate a Fernet key and set it in Render"
        ) from exc


def _connect_db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg.connect(DATABASE_URL, connect_timeout=12)


def _ensure_table() -> None:
    with _connect_db() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS foxy_soroush_userbot_session (
                slot SMALLINT PRIMARY KEY CHECK (slot = 1),
                encrypted_session BYTEA NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )


def _read_session() -> bytes | None:
    with _connect_db() as conn:
        row = conn.execute(
            "SELECT encrypted_session FROM foxy_soroush_userbot_session WHERE slot = 1"
        ).fetchone()
        return bytes(row[0]) if row else None


def _restore_session() -> bool:
    encrypted = _read_session()
    if encrypted is None:
        return False
    raw = _fernet().decrypt(encrypted)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    restore_file = SESSION_FILE.with_name(SESSION_FILE.name + ".restore")
    try:
        restore_file.write_bytes(raw)
        with sqlite3.connect(f"file:{restore_file}?mode=ro", uri=True) as db:
            result = db.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError("Stored Soroush session is corrupt")
        os.chmod(restore_file, 0o600)
        os.replace(restore_file, SESSION_FILE)
    finally:
        restore_file.unlink(missing_ok=True)
    return True


def _store_session() -> None:
    if not SESSION_FILE.exists():
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix="foxy-session-", suffix=".sqlite3")
    os.close(fd)
    try:
        with sqlite3.connect(str(SESSION_FILE), timeout=10) as src:
            with sqlite3.connect(temp_path, timeout=10) as dst:
                src.backup(dst)
        encrypted = _fernet().encrypt(Path(temp_path).read_bytes())
        with _connect_db() as conn:
            conn.execute(
                """INSERT INTO foxy_soroush_userbot_session
                   (slot, encrypted_session, updated_at) VALUES (1, %s, NOW())
                   ON CONFLICT (slot) DO UPDATE SET
                   encrypted_session=EXCLUDED.encrypted_session, updated_at=NOW()""",
                (encrypted,),
            )
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass


class HostedUserBot:
    def __init__(self) -> None:
        self.client = None
        self.login_task: asyncio.Task | None = None
        self.runner_task: asyncio.Task | None = None
        self.sync_task: asyncio.Task | None = None
        self.release_notice_task: asyncio.Task | None = None
        self.code_future: asyncio.Future | None = None
        self.password_future: asyncio.Future | None = None
        self.save_lock = asyncio.Lock()
        self.stopping = False
        self.events_received = 0
        self.events_processed = 0
        self.events_failed = 0
        self.last_event_at = ""
        self.last_error = ""
        self.reconnect_count = 0
        self.state: dict[str, Any] = {
            "status": "setup_required",
            "message": "اتصال PostgreSQL و کلید رمزگذاری نشست باید در Render آماده باشند.",
            "account_name": "",
            "account_id": "",
        }

    def is_active(self) -> bool:
        return (
            self.client is not None
            and self.runner_task is not None
            and not self.runner_task.done()
        )

    def is_connected(self) -> bool:
        if not self.is_active():
            return False
        try:
            return bool(self.client._client.is_connected())
        except Exception:
            return False

    def status(self) -> dict[str, Any]:
        return {
            **{
                key: str(self.state.get(key, ""))
                for key in ("status", "message", "account_name", "account_id")
            },
            "connected": self.is_connected(),
            "events_received": self.events_received,
            "events_processed": self.events_processed,
            "events_failed": self.events_failed,
            "last_event_at": self.last_event_at,
            "last_error": self.last_error,
            "reconnect_count": self.reconnect_count,
        }

    def public_status(self) -> dict[str, Any]:
        """A reduced health summary; never expose account IDs or names publicly."""
        return {
            "status": str(self.state.get("status", "unknown")),
            "connected": self.is_connected(),
            "events_received": self.events_received,
            "last_event_at": self.last_event_at,
        }

    def record_event(self, stage: str, error_type: str | None = None) -> None:
        if stage == "received":
            self.events_received += 1
            self.last_event_at = datetime.now(timezone.utc).isoformat()
        elif stage == "processed":
            self.events_processed += 1
        elif stage == "error":
            self.events_failed += 1
            self.last_error = str(error_type or "MessageHandlerError")[:80]
            try:
                asyncio.get_running_loop().create_task(
                    asyncio.to_thread(
                        record_platform_event, "soroush", "error",
                        status="error", error_code=self.last_error,
                    )
                )
            except RuntimeError:
                pass

    async def set_state(self, status: str, message: str, **extra: Any) -> None:
        self.state.update({"status": status, "message": message, **extra})

    async def save_session(self) -> None:
        async with self.save_lock:
            await asyncio.to_thread(_store_session)

    async def _safe_stop(self, client) -> None:
        if client is None:
            return
        try:
            if getattr(client, "_started", False):
                await client.stop()
            else:
                low_level = getattr(client, "_client", None)
                if low_level is not None and low_level.is_connected():
                    await low_level.disconnect()
        except Exception as exc:
            logger.debug("UserBot disconnect cleanup failed (%s)", type(exc).__name__)

    async def startup(self) -> None:
        if not DATABASE_URL:
            await self.set_state("setup_required", "اتصال DATABASE_URL برای ذخیره امن نشست لازم است.")
            return
        try:
            # Validate encryption before trying to restore or accepting a phone/OTP.
            _fernet()
            await asyncio.to_thread(_ensure_table)
            restored = await asyncio.to_thread(_restore_session)
        except InvalidToken:
            logger.warning("Stored UserBot session cannot be decrypted with the configured key")
            await self.set_state(
                "login_required",
                "نشست قبلی با کلید فعلی باز نشد؛ حساب را دوباره از پنل متصل کن.",
            )
            return
        except Exception as exc:
            logger.warning("Hosted UserBot storage setup failed (%s)", type(exc).__name__)
            if "FOXY_USERBOT_SESSION_KEY is invalid" in str(exc):
                await self.set_state(
                    "setup_required",
                    "کلید رمزگذاری نشست معتبر نیست؛ یک Fernet key معتبر در Render تنظیم کن.",
                )
            else:
                await self.set_state(
                    "storage_unavailable",
                    "پایگاه داده یا کلید رمزگذاری در دسترس نیست؛ تنظیمات Render را بررسی کن.",
                )
            return

        if not restored:
            await self.set_state("login_required", "رمز مدیریتی پنل را وارد کن و سپس حساب را متصل کن.")
            return

        client = build_client()
        self.client = client
        try:
            await client._client.connect()
            if not await client._client.is_user_authorized():
                await self._safe_stop(client)
                self.client = None
                await self.set_state("login_required", "نشست قبلی معتبر نیست؛ دوباره وارد شو.")
                return
            client._started = True
            me = await client.get_me()
            if not isinstance(me, dict) or me.get("is_bot") is True:
                raise RuntimeError("Stored identity is not a personal account")
            await self.activate(client, me)
            await self.set_state(
                "connected",
                "نشست ذخیره‌شده بازیابی شد؛ FOXY به حساب شخصی متصل است.",
                account_name=self._name(me),
                account_id=str(me.get("id", "")),
            )
            logger.info("Hosted UserBot session restored and handlers registered")
        except Exception as exc:
            logger.warning("Could not resume hosted UserBot session (%s)", type(exc).__name__)
            await self._safe_stop(client)
            self.client = None
            await self.set_state("login_required", "نشست قبلی بازیابی نشد؛ دوباره وارد شو.")

    @staticmethod
    def _name(me: dict[str, Any]) -> str:
        return " ".join(
            x for x in (str(me.get("first_name") or ""), str(me.get("last_name") or "")) if x
        ).strip() or "حساب شخصی"

    async def activate(self, client, me: dict[str, Any]) -> None:
        # Attach once. The same handlers remain registered across socket reconnects.
        register_handlers(client, int(me["id"]), me, on_event=self.record_event)
        self.client = client
        if self.runner_task is None or self.runner_task.done():
            self.runner_task = asyncio.create_task(
                self._connection_supervisor(client, me),
                name="foxy-soroush-connection-supervisor",
            )
        if self.sync_task is None or self.sync_task.done():
            self.sync_task = asyncio.create_task(
                self._sync_loop(),
                name="foxy-soroush-session-snapshot",
            )

    async def _connection_supervisor(self, client, me: dict[str, Any]) -> None:
        """Watch the Soroush socket and reconnect after transient network failures."""
        low_level = client._client
        attempt = 0
        while not self.stopping and self.client is client:
            watch_task: asyncio.Task | None = None
            try:
                if not low_level.is_connected():
                    await low_level.connect()

                if not await low_level.is_user_authorized():
                    await self.set_state(
                        "login_required",
                        "نشست سروش دیگر مجاز نیست؛ لازم است دوباره وارد حساب شوی.",
                    )
                    await self._safe_stop(client)
                    self.client = None
                    return

                client._started = True
                attempt = 0
                self.last_error = ""
                await self.set_state(
                    "connected",
                    "اتصال سروش برقرار است؛ FOXY پیام‌های این حساب را بررسی می‌کند.",
                    account_name=self._name(me),
                    account_id=str(me.get("id", "")),
                )
                logger.info("Soroush UserBot socket connected; event handler is active")
                if self.release_notice_task is None or self.release_notice_task.done():
                    self.release_notice_task = asyncio.create_task(
                        _announce_soroush_release(),
                        name="foxy-soroush-release-announcement",
                    )

                # run_until_disconnected is the library's documented event loop.
                # A periodic get_me check detects half-open sockets without reading
                # chat content or collecting messages outside this account.
                watch_task = asyncio.create_task(client.run_until_disconnected())
                while not self.stopping and not watch_task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(watch_task), timeout=45)
                    except asyncio.TimeoutError:
                        if not low_level.is_connected():
                            break
                        await asyncio.wait_for(client.get_me(), timeout=15)

                if self.stopping:
                    return
                if watch_task.done():
                    # Propagate a socket exception to the reconnect handler.
                    await watch_task
                raise ConnectionError("Soroush connection ended")

            except asyncio.CancelledError:
                if watch_task is not None and not watch_task.done():
                    watch_task.cancel()
                    await asyncio.gather(watch_task, return_exceptions=True)
                raise
            except Exception as exc:
                if watch_task is not None and not watch_task.done():
                    watch_task.cancel()
                    await asyncio.gather(watch_task, return_exceptions=True)
                if self.stopping or self.client is not client:
                    return

                attempt += 1
                self.reconnect_count += 1
                self.last_error = type(exc).__name__
                delay = min(60, 2 ** min(attempt, 6))
                try:
                    await asyncio.to_thread(
                        record_platform_event, "soroush", "error",
                        status="reconnecting", error_code=type(exc).__name__,
                    )
                except Exception:
                    pass
                logger.warning(
                    "Soroush UserBot connection lost; reconnect attempt=%s delay=%ss error=%s",
                    attempt,
                    delay,
                    type(exc).__name__,
                )
                await self.set_state(
                    "reconnecting",
                    f"اتصال سروش قطع شد؛ تلاش مجدد خودکار در {delay} ثانیه انجام می‌شود.",
                    account_name=self._name(me),
                    account_id=str(me.get("id", "")),
                )
                await asyncio.sleep(delay)

    async def _sync_loop(self) -> None:
        while not self.stopping and self.client is not None:
            await asyncio.sleep(90)
            try:
                await self.save_session()
            except Exception as exc:
                self.last_error = type(exc).__name__
                logger.warning("Session snapshot failed (%s)", type(exc).__name__)

    async def begin_login(self, phone: str) -> None:
        if self.login_task and not self.login_task.done():
            raise HTTPException(status_code=409, detail="یک فرایند ورود در حال انجام است.")
        if self.is_active():
            raise HTTPException(status_code=409, detail="حسابی از قبل متصل یا در حال بازیابی است.")
        if self.state["status"] in {"setup_required", "storage_unavailable"}:
            raise HTTPException(status_code=503, detail=self.state["message"])
        if not re.fullmatch(r"\+[1-9]\d{6,14}", phone):
            raise HTTPException(status_code=400, detail="شماره را با کد کشور و علامت + وارد کن.")
        try:
            _fernet()
        except Exception as exc:
            await self.set_state(
                "setup_required",
                "کلید رمزگذاری نشست معتبر نیست؛ در Render یک Fernet key معتبر تنظیم کن.",
            )
            raise HTTPException(
                status_code=503,
                detail="کلید رمزگذاری نشست در Render معتبر نیست؛ ورود را تا اصلاح آن شروع نکن.",
            ) from exc
        self.stopping = False
        await self.set_state(
            "login_starting",
            "در حال آماده‌سازی اتصال به سروش؛ لطفاً صفحه را باز نگه دار.",
        )
        self.login_task = asyncio.create_task(self._authenticate(phone))

    async def _authenticate(self, phone: str) -> None:
        client = None
        self.client = None
        loop = asyncio.get_running_loop()
        self.code_future = loop.create_future()
        self.password_future = loop.create_future()
        stage = "create_client"

        async def get_code() -> str:
            await self.set_state("code_required", "کد ورود ارسال شد؛ آن را فقط در همین پنل وارد کن.")
            if self.code_future is None:
                raise RuntimeError("Login code callback is no longer active")
            return await self.code_future

        async def get_password() -> str:
            await self.set_state("password_required", "رمز دومرحله‌ای را فقط در همین پنل وارد کن.")
            if self.password_future is None:
                raise RuntimeError("Login password callback is no longer active")
            return await self.password_future

        try:
            stage = "create_client"
            client = build_client()
            self.client = client

            stage = "validate_encryption_key"
            _fernet()

            stage = "authenticate_account"
            # SplusLib 2.1.0's wrapper returns is_user_authorized() without
            # awaiting it. Call the underlying documented start coroutine and
            # explicitly await the authorization check to avoid a false-positive
            # "connected" state.
            await client._client.start(
                phone=phone,
                password=get_password,
                code_callback=get_code,
                max_attempts=5,
            )
            if not await client._client.is_user_authorized():
                raise RuntimeError("Soroush did not authorize the personal account")
            client._started = True

            stage = "read_account_identity"
            me = await client.get_me()
            if not isinstance(me, dict) or me.get("is_bot") is True:
                raise RuntimeError("Authenticated identity is not a personal account")
            expected = re.sub(r"\D", "", phone)
            actual = re.sub(r"\D", "", str(me.get("phone") or ""))
            if expected and actual and expected.lstrip("0") != actual.lstrip("0"):
                raise RuntimeError("Authenticated account does not match phone")

            stage = "encrypt_and_save_session"
            if not SESSION_FILE.exists():
                raise RuntimeError("Soroush session file was not created")
            await self.save_session()

            stage = "register_message_handler"
            await self.activate(client, me)
            await self.set_state(
                "connected",
                "ورود موفق بود؛ حساب شخصی متصل شد و دریافت پیام فعال است.",
                account_name=self._name(me),
                account_id=str(me.get("id", "")),
            )
            logger.info("Hosted Soroush UserBot authenticated; handlers registered")
        except Exception as exc:
            logger.warning(
                "Hosted UserBot login failed at stage=%s exception_type=%s",
                stage,
                type(exc).__name__,
            )
            await self._safe_stop(client)
            self.client = None
            self.runner_task = None
            if self.sync_task is not None:
                self.sync_task.cancel()
                await asyncio.gather(self.sync_task, return_exceptions=True)
                self.sync_task = None

            if stage == "encrypt_and_save_session":
                await self.set_state(
                    "storage_unavailable",
                    "ورود انجام شد، اما ذخیره امن نشست در PostgreSQL کامل نشد؛ تنظیمات DATABASE_URL و کلید Fernet را بررسی کن.",
                )
            elif stage == "validate_encryption_key":
                await self.set_state(
                    "setup_required",
                    "کلید رمزگذاری نشست معتبر نیست؛ یک Fernet key معتبر در Render تنظیم کن.",
                )
            else:
                await self.set_state(
                    "error",
                    "اتصال کامل نشد. مرحله خطا در گزارش سرور ثبت شده؛ وضعیت پنل را بررسی کن و دوباره وارد شو.",
                )
        finally:
            self.code_future = None
            self.password_future = None

    async def submit_code(self, code: str) -> None:
        if self.state["status"] != "code_required" or self.code_future is None:
            raise HTTPException(status_code=409, detail="در حال حاضر کد ورود درخواست نشده است.")
        if not re.fullmatch(r"\d{4,8}", code):
            raise HTTPException(status_code=400, detail="کد باید ۴ تا ۸ رقم باشد.")
        if not self.code_future.done():
            self.code_future.set_result(code)

    async def submit_password(self, password: str) -> None:
        if self.state["status"] != "password_required" or self.password_future is None:
            raise HTTPException(status_code=409, detail="در حال حاضر رمز دومرحله‌ای درخواست نشده است.")
        if not password or len(password) > 256:
            raise HTTPException(status_code=400, detail="رمز واردشده معتبر نیست.")
        if not self.password_future.done():
            self.password_future.set_result(password)

    async def cancel_release_announcement(self) -> None:
        task = self.release_notice_task
        self.release_notice_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def shutdown(self) -> None:
        self.stopping = True
        if self.client is not None:
            try:
                await self.save_session()
            except Exception as exc:
                logger.warning("Final session snapshot failed (%s)", type(exc).__name__)
            await self._safe_stop(self.client)

        tasks = [
            task for task in (
                self.sync_task, self.runner_task, self.login_task, self.release_notice_task
            ) if task and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.client = None
        self.runner_task = None
        self.sync_task = None
        self.release_notice_task = None


manager = HostedUserBot()


def _soroush_release_targets() -> list[str]:
    try:
        groups = list_installed_group_chat_ids("soroush", limit=20)
    except Exception as exc:
        logger.warning("Could not load Soroush groups for release notice (%s)", type(exc).__name__)
        groups = []
    return list(dict.fromkeys([*groups, *(str(item) for item in OWNER_IDS)]))


async def _soroush_send_notice(chat_id: str, text: str):
    client = manager.client
    if client is None or not manager.is_connected():
        raise RuntimeError("Soroush UserBot is not connected")
    destination = int(chat_id) if chat_id.lstrip("-").isdigit() else chat_id
    return await client.send_message(destination, text)


async def _announce_soroush_release(*, in_progress: bool = False) -> None:
    # Let the UserBot's receive loop finish attaching after a fresh reconnect
    # before the first outbound release fan-out begins.
    if not in_progress:
        await asyncio.sleep(1.5)
    if manager.client is None or not manager.is_connected():
        return
    targets = _soroush_release_targets()
    notifier = notify_update_in_progress_targets if in_progress else notify_release_targets
    sent, failed = await notifier("soroush", targets, _soroush_send_notice)
    logger.info(
        "FOXY Soroush deployment notice: stage=%s sent=%s failed=%s",
        "in_progress" if in_progress else "complete", sent, failed,
    )


def install_hosted_userbot(app: FastAPI) -> None:
    @app.get("/soroush-login", response_class=HTMLResponse)
    async def userbot_page(request: Request):
        _check_host(request)
        return HTMLResponse(PAGE, headers={
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })

    @app.post("/api/foxy-userbot/admin")
    async def admin_login(request: Request):
        _check_host(request, require_origin=True)
        password = _admin_password()
        now = time.monotonic()
        while _failed_admin_attempts and now - _failed_admin_attempts[0] > 900:
            _failed_admin_attempts.popleft()
        if len(_failed_admin_attempts) >= 8:
            raise HTTPException(status_code=429, detail="تلاش‌های زیاد؛ ۱۵ دقیقه بعد دوباره امتحان کن.")
        body = await request.json()
        supplied = str(body.get("password") or "")
        if len(supplied) > 256 or not hmac.compare_digest(supplied, password):
            _failed_admin_attempts.append(now)
            raise HTTPException(status_code=401, detail="رمز مدیریتی نادرست است.")
        _failed_admin_attempts.clear()
        _admin_sessions.clear()
        token = secrets.token_urlsafe(32)
        _admin_sessions[token] = time.monotonic() + COOKIE_TTL
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE_NAME, token, max_age=COOKIE_TTL, httponly=True,
                            secure=True, samesite="strict", path="/")
        return response

    @app.get("/api/foxy-userbot/status")
    async def userbot_status(request: Request):
        _require_admin(request)
        from ai_service import health_status as ai_health_status
        return JSONResponse(
            {**manager.status(), "ai": ai_health_status()},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/foxy-userbot/login/start")
    async def login_start(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        await manager.begin_login(str(body.get("phone") or "").strip())
        return {"ok": True, "message": "درخواست ورود ثبت شد؛ در حال آماده‌سازی اتصال به سروش..."}

    @app.post("/api/foxy-userbot/login/code")
    async def login_code(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        await manager.submit_code(str(body.get("code") or "").strip())
        return {"ok": True}

    @app.post("/api/foxy-userbot/login/password")
    async def login_password(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        await manager.submit_password(str(body.get("password") or ""))
        return {"ok": True}

    @app.get("/api/foxy-learning/prompt")
    async def learning_prompt_get(request: Request):
        _require_admin(request)
        from storage import get_training_prompt, get_training_prompt_meta
        prompt, meta = await asyncio.gather(
            asyncio.to_thread(get_training_prompt),
            asyncio.to_thread(get_training_prompt_meta),
        )
        return JSONResponse(
            {"prompt": prompt, "meta": meta},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/foxy-learning/prompt")
    async def learning_prompt_save(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import set_training_prompt
        from ai_service import invalidate_training_context_cache
        body = await request.json()
        prompt = str(body.get("prompt") or "")
        try:
            meta = await asyncio.to_thread(set_training_prompt, prompt)
        except ValueError as exc:
            code = str(exc)
            detail = {
                "TRAINING_PROMPT_EMPTY": "متن آموزش نمی‌تواند خالی باشد.",
                "TRAINING_PROMPT_TOO_LARGE": "متن آموزش بیش از سقف مجاز ۵۰۰ هزار نویسه است.",
            }.get(code, "اعتبارسنجی آموزش ناموفق بود.")
            raise HTTPException(status_code=400, detail=detail) from exc
        invalidate_training_context_cache()
        return JSONResponse(
            {"ok": True, "message": "آموزش فاکسی با موفقیت ذخیره شد", "meta": meta},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/foxy-learning/clear")
    async def learning_prompt_clear(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        if body.get("confirm") != "CLEAR":
            raise HTTPException(status_code=400, detail="تأیید پاک‌کردن معتبر نیست.")
        from storage import clear_training_prompt
        from ai_service import invalidate_training_context_cache
        meta = await asyncio.to_thread(clear_training_prompt)
        invalidate_training_context_cache()
        return {"ok": True, "message": "آموزش قبلی پاک شد.", "meta": meta}

    @app.get("/api/foxy-learning/documents")
    async def learning_documents_get(request: Request):
        _require_admin(request)
        from storage import list_learning_documents
        data = await asyncio.to_thread(list_learning_documents)
        used = int(data.get("used_bytes", 0))
        quota = int(data.get("quota_bytes", 500 * 1024 * 1024))
        return JSONResponse({
            "documents": data.get("documents", []),
            "used_mb": round(used / (1024 * 1024), 2),
            "quota_mb": round(quota / (1024 * 1024), 2),
        }, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/documents")
    async def learning_documents_save(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import save_learning_document
        body = await request.json()
        filename = Path(str(body.get("filename") or "document.txt")).name
        suffix = Path(filename).suffix.casefold()
        if suffix not in {".txt", ".md", ".csv", ".json", ".html", ".xml"}:
            raise HTTPException(status_code=415, detail="این نوع فایل پشتیبانی نمی‌شود؛ فایل متنی، MD، CSV، JSON یا HTML انتخاب کن.")
        content = str(body.get("content") or "")
        if len(content.encode("utf-8")) > 20 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="حجم فایل در این پنل حداکثر ۲۰ مگابایت است.")
        try:
            result = await asyncio.to_thread(save_learning_document, filename, content, created_by=0)
        except ValueError as exc:
            code = str(exc)
            detail = {
                "LEARNING_DOCUMENT_EMPTY": "فایل یا متن خالی است.",
                "LEARNING_DOCUMENT_TOO_LARGE": "حجم فایل بیش از حد مجاز است.",
                "LEARNING_STORAGE_QUOTA_EXCEEDED": "سهمیهٔ ذخیره‌سازی آموزشی پر شده است.",
            }.get(code, "ذخیرهٔ منبع آموزشی ناموفق بود.")
            raise HTTPException(status_code=400, detail=detail) from exc
        return JSONResponse({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/documents/delete")
    async def learning_documents_delete(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        body = await request.json()
        from storage import delete_learning_document
        try:
            document_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ منبع معتبر نیست.")
        if not await asyncio.to_thread(delete_learning_document, document_id):
            raise HTTPException(status_code=404, detail="منبع آموزشی پیدا نشد.")
        return {"ok": True}

    @app.get("/api/foxy-userbot/diagnostics")
    async def userbot_diagnostics(request: Request):
        _require_admin(request)
        from storage import list_platform_events, get_platform_event_counts
        events, counts = await asyncio.gather(
            asyncio.to_thread(list_platform_events, 120),
            asyncio.to_thread(get_platform_event_counts),
        )
        return JSONResponse({
            "platforms": counts,
            "soroush": manager.status(),
            "events": events,
        }, headers={"Cache-Control": "no-store"})

    @app.get("/api/foxy-learning/auto-suggest")
    async def learning_auto_suggest_get(request: Request):
        _require_admin(request)
        from storage import is_auto_suggest_enabled
        enabled = await asyncio.to_thread(is_auto_suggest_enabled)
        return JSONResponse({"enabled": enabled}, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/auto-suggest")
    async def learning_auto_suggest_set(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import set_auto_suggest_enabled
        body = await request.json()
        enabled = bool(body.get("enabled"))
        await asyncio.to_thread(set_auto_suggest_enabled, enabled)
        return {"ok": True, "enabled": enabled,
                "message": "پیشنهادگیری هوشمند روشن شد؛ موارد ابتدا برای بررسی مالک ذخیره می‌شوند."
                if enabled else "پیشنهادگیری هوشمند خاموش شد."}

    @app.get("/api/foxy-learning/knowledge")
    async def learning_knowledge_get(request: Request):
        _require_admin(request)
        from storage import get_shared_knowledge
        items = await asyncio.to_thread(get_shared_knowledge, 50)
        return JSONResponse({"items": items}, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/knowledge/update")
    async def learning_knowledge_update(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import update_shared_knowledge
        body = await request.json()
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ حافظه معتبر نیست.")
        content = str(body.get("content") or "").strip()
        try:
            updated = await asyncio.to_thread(update_shared_knowledge, item_id, content)
        except ValueError as exc:
            detail = {
                "SHARED_KNOWLEDGE_EMPTY": "متن حافظه نمی‌تواند خالی باشد.",
                "SHARED_KNOWLEDGE_TOO_LARGE": "هر مورد حافظه حداکثر ۱۲۰۰ نویسه است.",
            }.get(str(exc), "ویرایش حافظه ناموفق بود.")
            raise HTTPException(status_code=400, detail=detail) from exc
        if not updated:
            raise HTTPException(status_code=404, detail="مورد حافظه پیدا نشد.")
        return {"ok": True, "message": "حافظه با موفقیت ویرایش شد."}

    @app.post("/api/foxy-learning/knowledge/delete")
    async def learning_knowledge_delete(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import delete_shared_knowledge
        body = await request.json()
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ حافظه معتبر نیست.")
        deleted = await asyncio.to_thread(delete_shared_knowledge, item_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="مورد حافظه پیدا نشد.")
        return {"ok": True}

    @app.get("/api/foxy-learning/suggestions")
    async def learning_suggestions_get(request: Request):
        _require_admin(request)
        from storage import get_knowledge_suggestions
        items = await asyncio.to_thread(get_knowledge_suggestions, 50)
        return JSONResponse({"items": items}, headers={"Cache-Control": "no-store"})

    @app.post("/api/foxy-learning/suggestions/approve")
    async def learning_suggestion_approve(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import approve_knowledge_suggestion
        body = await request.json()
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ پیشنهاد معتبر نیست.")
        owner_id = int(OWNER_IDS[0]) if OWNER_IDS else 0
        approved = await asyncio.to_thread(approve_knowledge_suggestion, item_id, owner_id)
        if not approved:
            raise HTTPException(status_code=404, detail="پیشنهاد پیدا نشد یا قبلاً بررسی شده است.")
        return {"ok": True, "message": "پیشنهاد تأیید و به حافظهٔ اصلی منتقل شد."}

    @app.post("/api/foxy-learning/suggestions/reject")
    async def learning_suggestion_reject(request: Request):
        _require_admin(request)
        _check_host(request, require_origin=True)
        from storage import reject_knowledge_suggestion
        body = await request.json()
        try:
            item_id = int(body.get("id"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="شناسهٔ پیشنهاد معتبر نیست.")
        rejected = await asyncio.to_thread(reject_knowledge_suggestion, item_id)
        if not rejected:
            raise HTTPException(status_code=404, detail="پیشنهاد پیدا نشد یا قبلاً بررسی شده است.")
        return {"ok": True}

    @asynccontextmanager
    async def lifespan_with_userbot(application: FastAPI):
        await manager.startup()
        try:
            yield
        finally:
            await manager.cancel_release_announcement()
            await manager.shutdown()

    previous = app.router.lifespan_context

    @asynccontextmanager
    async def combined_lifespan(application: FastAPI):
        async with previous(application):
            async with lifespan_with_userbot(application):
                yield

    app.router.lifespan_context = combined_lifespan
